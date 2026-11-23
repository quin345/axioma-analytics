"""[data] source = "questdb_binance" (instance ax5m-bn): Binance BTCUSDT signal buckets from QuestDB, cTrader BTCUSD
execution. Bucketing vs a hand-computed reference and vs kql_source.reference_rows semantics, the QuestDB SQL
path (through a fake /exec reader that answers the generated SQL), gates (qdb_stale / qdb_gap / qdb_error),
warm-up sizing and the late data start, the cTrader-venue spread guard, config validation, label ownership
isolation between ax5m and ax5m-bn, the data-check helpers, and an end-to-end run on the fake transport."""
import math
import re
import sqlite3
from datetime import datetime, timezone

import pytest
from twisted.internet import defer

from autotrade import config, datacheck
from shipped import SHIPPED_DIR
from autotrade import qdb_binance_source as qb
from autotrade.clock import TestClock
from autotrade.config import ConfigError, Settings
from autotrade.journal import Journal
from autotrade.kql_source import KqlRequest
from autotrade.kql_source import reference_rows as kql_reference_rows
from autotrade.runner import Bot
from autotrade.timeframe import TF_5M
from autotrade.types import Bucket, ExecMode, ExecReport, IntentKind, Quote, RunMode, Side
from autotrade.venue_spread import VenueSpread
from ctrader_open_api.messages import OpenApiMessages_pb2 as oa
from fake_transport import ACCOUNT_ID, FakeTransport, install_happy
from test_e2e import B0, BASE, HALF_SPREAD, HOURS, path, qi, symbol_res

BTC = 2                                    # cTrader BTCUSD in the fake transport
S2, S3 = B0 + 600_000, B0 + 900_000
BN_HALF_SPREAD = 0.05                      # Binance BTCUSDT: 0.1 spread (cTrader in the fixtures: 8.0)
BASIS = 1.0002                             # USDT vs USD


def iso(ms):
    return qb._iso(ms)


# ---- a QuestDB /exec stand-in that answers the SQL the source generates ----------------------------

class FakeQdb:
    """bn_book_ticker rows (ts_ms, update_id, bid_px, ask_px, visible_ms); run(sql) answers the three queries
    of fetch_blocking (bucket / watermark / first row) and the raw query, from the rows visible now."""

    def __init__(self, clock=None):
        self.clock = clock
        self.rows: list[dict] = []
        self.latency_ms = 300
        self.fail = False
        self.hole: tuple = ()
        self.queries: list = []
        self.uid = 9_000_000_000

    def add(self, ts, mid, n=1, half=BN_HALF_SPREAD):
        if self.hole and self.hole[0] <= ts < self.hole[1]:
            return
        for i in range(n):
            self.uid += 1
            self.rows.append({"ts_ms": ts + i, "update_id": self.uid, "bid_px": round(mid - half, 1),
                              "ask_px": round(mid + half, 1), "visible_ms": ts + i + self.latency_ms})

    def _visible(self):
        now = None if self.clock is None else self.clock.now_ms()
        return [r for r in self.rows if now is None or r["visible_ms"] <= now]

    def run(self, sql, timeout_s=None):
        self.queries.append(((self.clock.now_ms() if self.clock else None), sql))
        if self.fail:
            raise qb.QdbError("QuestDB URLError: connection refused")
        assert "symbol = 'BTCUSDT'" in sql or "symbol='BTCUSDT'" in sql
        ts = [int(datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp() * 1000)
              for x in re.findall(r"'(\d{4}-\d\d-\d\dT[\d:.]+Z)'", sql)]
        rows = self._visible()
        if "timestamp_floor('10s', ts)" in sql:
            a, b = ts
            by: dict = {}
            for r in rows:
                if a <= r["ts_ms"] < b:
                    k = r["ts_ms"] - r["ts_ms"] % 10_000
                    n, last = by.get(k, (0, None))
                    by[k] = (n + 1, r if last is None or r["update_id"] > last["update_id"] else last)
            return [{"bucket": iso(k), "n": n, "update_id": l["update_id"], "last_ts": iso(l["ts_ms"]),
                     "bid_px": l["bid_px"], "ask_px": l["ask_px"]} for k, (n, l) in sorted(by.items())]
        if "max(ts) wm" in sql:
            vals = [r["ts_ms"] for r in rows if r["ts_ms"] >= ts[0]]
            return [{"wm": iso(max(vals)) if vals else None}]
        if sql.endswith("LIMIT 1"):
            return [{"ts": iso(min(r["ts_ms"] for r in rows))}] if rows else []
        if "update_id, bid_px, ask_px FROM bn_book_ticker" in sql:
            a, b = ts
            return [{"ts": iso(r["ts_ms"]), "update_id": r["update_id"], "bid_px": r["bid_px"],
                     "ask_px": r["ask_px"]} for r in rows if a <= r["ts_ms"] < b]
        raise AssertionError(sql)


# ---- bucketing ---------------------------------------------------------------------------------

def test_reference_rows_hand_computed():
    t0 = B0
    ev = [  # ts, update_id, bid, ask
        (t0 + 1_000, 11, 100.1, 100.2),
        (t0 + 9_999, 13, 100.3, 100.4),      # bin 0 last by ts
        (t0 + 9_999, 12, 100.0, 100.5),      # same ms, lower update_id: not the last
        (t0 + 10_000, 14, 101.0, 101.1),     # bin 1 (boundary belongs to the next bin)
        (t0 + 30_500, 15, 99.95, 100.05),    # bin 3 (bin 2 empty)
        (t0 + 40_000, 16, 1.0, 2.0),         # outside [from, to)
    ]
    req = qb.QdbRequest("BTCUSDT", (BTC,), t0, t0 + 40_000)
    got = qb.reference_rows(req, [dict(ts_ms=a, update_id=b, bid_px=c, ask_px=d) for a, b, c, d in ev])
    assert got == [Bucket(BTC, t0, 10_030_000, 10_040_000, 3, "bn"),
                   Bucket(BTC, t0 + 10_000, 10_100_000, 10_110_000, 1, "bn"),
                   Bucket(BTC, t0 + 30_000, 9_995_000, 10_005_000, 1, "bn")]


def test_reference_rows_match_kql_reference_semantics():
    """Same rule as kql_source.reference_rows (last by (ts, seq), count) with seq = update_id."""
    import random
    rnd = random.Random(7)
    ev, uid = [], 0
    for _ in range(3000):
        uid += rnd.randint(1, 3)
        ev.append({"ts_ms": B0 + rnd.randint(0, 600_000), "update_id": uid,
                   "bid_px": round(40000 + rnd.uniform(-50, 50), 1)})
    ev.sort(key=lambda e: (e["ts_ms"], e["update_id"]))
    for e in ev:
        e["ask_px"] = round(e["bid_px"] + 0.1, 1)
    req = qb.QdbRequest("BTCUSDT", (BTC,), B0 + 50_000, B0 + 550_000)
    mine = qb.reference_rows(req, ev)
    kreq = KqlRequest("agg_dom", "1", (BTC,), req.from_ms, req.to_ms)
    kref = [r for r in kql_reference_rows(kreq, [{"symbol_id": BTC, "ts_ms": e["ts_ms"], "seq": e["update_id"],
                                                  "best_bid": qb.to_int_price(e["bid_px"]),
                                                  "best_ask": qb.to_int_price(e["ask_px"])} for e in ev])
            if r["row_kind"] == "b"]
    assert [(b.start_ms, b.best_bid, b.best_ask, b.events) for b in mine] == \
        [(r["ms"], int(r["best_bid"]), int(r["best_ask"]), r["events"]) for r in kref]


def test_sql_path_equals_reference_and_chunks_by_hour():
    f = FakeQdb()
    for ts in range(B0 - 2 * 3600_000 - 7_000, B0 + 600_000, 1_300):
        f.add(ts, 40000 + (ts % 7_777) / 100, n=2)
    req = qb.QdbRequest("BTCUSDT", (BTC,), B0 - 2 * 3600_000 - 30_000, B0 + 600_000)
    assert len(req.chunks()) == 4 and all(b - a <= qb.CHUNK_MS for a, b in req.chunks())
    res = qb.fetch_blocking(f, req)
    ref = qb.reference_rows(req, f.rows)
    assert res.buckets[BTC] == ref and len(ref) > 700
    assert res.watermark[BTC] == max(r["ts_ms"] for r in f.rows)
    assert res.data_start_ms == min(r["ts_ms"] for r in f.rows)
    assert sum(1 for _, q in f.queries if "timestamp_floor" in q) == 4


def test_parse_rejects_misaligned_buckets_and_dedups_join_rows():
    req = qb.QdbRequest("BTCUSDT", (BTC,), B0, B0 + 20_000)
    with pytest.raises(qb.QdbError, match="misaligned"):
        qb.parse_buckets(req, [{"bucket": iso(B0), "n": 3, "update_id": 5, "last_ts": iso(B0 + 10_001),
                                "bid_px": 1.0, "ask_px": 1.1}])
    rows = [{"bucket": iso(B0), "n": 3, "update_id": 5, "last_ts": iso(B0 + 900), "bid_px": 1.0, "ask_px": 1.1},
            {"bucket": iso(B0), "n": 3, "update_id": 5, "last_ts": iso(B0 + 950), "bid_px": 2.0, "ask_px": 2.1}]
    assert qb.parse_buckets(req, rows) == [Bucket(BTC, B0, 200_000, 210_000, 3, "bn")]


def test_query_text_is_safe_and_exact():
    req = qb.QdbRequest("BTCUSDT", (BTC,), B0, B0 + 10_000)
    q = req.bucket_query(B0, B0 + 10_000)
    assert "max(update_id)" in q and "count()" in q and "last(" not in q and "SAMPLE BY" not in q
    with pytest.raises(qb.QdbError):
        qb.QdbRequest("BTC'; drop", (BTC,), B0, B0 + 1).bucket_query(B0, B0 + 1)
    with pytest.raises(qb.QdbError):
        qb.QdbRequest("BTCUSDT", (BTC,), B0 + 1, B0 + 10_000).check()
    assert qb.to_int_price(57715.7) == 5_771_570_000 and qb.to_int_price(None) is None


def test_source_maps_one_symbol_only():
    src = qb.QdbBinanceSource("BTCUSDT", reader=FakeQdb(), defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))
    errs = []
    src.fetch([1, 2], B0, B0 + 10_000).addErrback(lambda f: errs.append(f.value))
    assert isinstance(errs[0], qb.QdbError)


class PerSymbolQdb:
    """One FakeQdb per Binance symbol; run(sql) goes to the one named in the SQL (symbol = '<NAME>')."""

    def __init__(self, **books):
        self.books = books
        self.seen: list = []

    def run(self, sql, timeout_s=None):
        name = re.search(r"symbol = '([A-Z0-9]+)'", sql).group(1)
        self.seen.append(name)
        return self.books[name].run(sql.replace(f"symbol = '{name}'", "symbol = 'BTCUSDT'"), timeout_s)


def _two_symbol_source():
    btc, eth = FakeQdb(), FakeQdb()
    for i in range(6):
        btc.add(B0 + i * 10_000 + 1_000, 60_000.0)
        eth.add(B0 + i * 10_000 + 2_000, 3_000.0, n=2)
    eth.add(B0 + 80_000, 3_001.0)                    # ETH's watermark is newer than BTC's
    rd = PerSymbolQdb(BTCUSDT=btc, ETHUSDT=eth)
    src = qb.QdbBinanceSource(reader=rd, defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a),
                              by_id={BTC: "BTCUSDT", 7: "ETHUSDT"})
    return src, rd


def test_source_routes_each_symbol_id_to_its_binance_symbol():
    src, rd = _two_symbol_source()
    got = []
    src.fetch([7, BTC], B0, B0 + 60_000).addCallback(got.append)
    res = got[0]
    assert set(rd.seen) == {"BTCUSDT", "ETHUSDT"}
    assert sorted(res.buckets) == [BTC, 7] and sorted(res.watermark) == [BTC, 7]
    assert [b.symbol_id for b in res.buckets[BTC]] == [BTC] * 6 and [b.symbol_id for b in res.buckets[7]] == [7] * 6
    assert {b.events for b in res.buckets[BTC]} == {1} and {b.events for b in res.buckets[7]} == {2}
    assert res.buckets[BTC][0].best_bid == qb.to_int_price(59_999.9)
    assert res.buckets[7][0].best_bid == qb.to_int_price(2_999.9)
    assert res.watermark[BTC] == B0 + 51_000 and res.watermark[7] == B0 + 80_000
    assert res.accounts == {BTC: "binance:BTCUSDT", 7: "binance:ETHUSDT"}
    assert res.data_start_ms == B0 + 2_000           # latest of the symbols' starts (BTC B0+1000, ETH B0+2000)


def test_source_multi_symbol_errors_fail_the_deferred():
    src, rd = _two_symbol_source()
    rd.books["ETHUSDT"].fail = True
    errs = []
    src.fetch([BTC, 7], B0, B0 + 60_000).addErrback(lambda f: errs.append(f.value))
    assert isinstance(errs[0], qb.QdbError)
    errs.clear()
    src.fetch([BTC, 99], B0, B0 + 60_000).addErrback(lambda f: errs.append(f.value))   # id without a mapping
    assert isinstance(errs[0], qb.QdbError)


def test_source_from_settings_binds_symbol_names_to_ids():
    s = Settings(symbols=["BTCUSD", "ETHUSD"], data_source="questdb_binance",
                 data_binance_symbols={"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"})
    src = qb.QdbBinanceSource.from_settings(s, names={BTC: "BTCUSD", 7: "ETHUSD"})
    assert src.by_id == {BTC: "BTCUSDT", 7: "ETHUSDT"}
    one = qb.QdbBinanceSource.from_settings(Settings(symbols=["BTCUSD"], data_source="questdb_binance",
                                                     data_binance_symbol="BTCUSDT"), names={BTC: "BTCUSD"})
    assert one.by_id is None and one.symbol == "BTCUSDT"


# ---- spread guard on the execution venue ----------------------------------------------------------

def test_venue_spread_median_of_slot_medians():
    v = VenueSpread(300_000, 3)
    assert math.isnan(v.median_48(BTC))
    for i in range(25):
        v.add(BTC, B0 + i * 1000, 800)                   # 25 samples in slot 0: usable at once
    assert v.median_48(BTC) == 800
    for s, sp in ((1, 1000), (2, 1200), (3, 5000)):
        for i in range(5):
            v.add(BTC, B0 + s * 300_000 + i * 1000, sp)
    v.add(BTC, B0 + 4 * 300_000, 900)                    # closes slot 3
    assert v.slots(BTC) == 3 and v.median_48(BTC) == 1200  # window 3: slots 1..3 -> median(1000, 1200, 5000)
    v.add(BTC, B0, 1)                                    # out-of-order quote: counted in the current slot
    assert v.slots(BTC) == 3


# ---- config ------------------------------------------------------------------------------------

def test_shipped_config_5m_bn(make_env):
    s = config.load(make_env(), SHIPPED_DIR / "config.5m-bn.toml")
    s5 = config.load(make_env(), SHIPPED_DIR / "config.toml")
    assert (s.instance_name, s.instance_timeframe, s.symbols, s.data_source, s.data_binance_symbol) == \
        ("ax5m-bn", "5m", ["BTCUSD"], "questdb_binance", "BTCUSDT")
    assert s.state_path() == config.ROOT / "state" / "ax5m-bn" and s.log_path() == config.ROOT / "logs" / "ax5m-bn"
    assert s.own_labels == {"ax5m-bn"} and not s.owns_label("ax5m") and not s.owns_label(None)
    assert not s5.owns_label("ax5m-bn") and not s.owns_label("axq-poc4h-v1")
    assert (s.kill_enabled, s.kill_max_loss, s.kill_daily_max_loss, s.daily_loss_pct, s.daily_loss_bps) == \
        (True, 500, 0, 0, 0)
    for k in ("entry_z", "vol_shrink_z", "exec", "stop_k", "grace_s", "limit_ttl_s", "rollover_same_side",
              "exit_mode", "base_size_x_min", "spread_guard_x_median", "data_grace_s", "data_deadline_s",
              "data_freshness_s", "data_gap_max_s", "kill_profit_target"):
        assert getattr(s, k) == getattr(s5, k), k


@pytest.mark.parametrize("toml,match", [
    ('symbols = ["BTCUSD", "XAUUSD"]\n[data]\nsource = "questdb_binance"\nbinance_symbol = "BTCUSDT"\n', "exactly one"),
    ('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\n', "binance_symbol"),
    ('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\nbinance_symbol = "btc usdt"\n', "binance_symbol"),
    ('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\nbinance_symbol = "BTCUSDT"\nqdb_url = "file:///x"\n',
     "qdb_url"),
    ('[data]\nsource = "kql"\nbinance_symbol = "BTCUSDT"\n', "only used with"),
    ('[data]\nsource = "questdb_ct"\n', "data.source"),
    ('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\nbinance_symbol = "BTCUSDT"\ngrace_s = 1\n',
     "must be >= strategy grace_s"),
])
def test_config_errors(make_env, make_toml, toml, match):
    with pytest.raises(ConfigError, match=match):
        config.load(make_env(), make_toml(toml))


_BN2 = 'symbols = ["BTCUSD", "ETHUSD"]\n[data]\nsource = "questdb_binance"\n'


def test_config_binance_symbols_two_symbols(make_env, make_toml):
    s = config.load(make_env(), make_toml(_BN2 + 'binance_symbols = {BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT"}\n'))
    assert s.data_binance_symbols == {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"} and s.data_binance_symbol is None
    assert s.binance_map() == {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"}


def test_config_binance_symbol_single_back_compat(make_env, make_toml):
    s = config.load(make_env(), make_toml('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\n'
                                          'binance_symbol = "BTCUSDT"\n'))
    assert s.binance_map() == {"BTCUSD": "BTCUSDT"} and s.data_binance_symbols is None


@pytest.mark.parametrize("toml,match", [
    (_BN2 + 'binance_symbols = {BTCUSD = "BTCUSDT"}\n', "no entry for symbols entry 'ETHUSD'"),
    (_BN2 + 'binance_symbols = {BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT", XAUUSD = "XAUUSDT"}\n', "not in symbols"),
    (_BN2 + 'binance_symbol = "BTCUSDT"\nbinance_symbols = {BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT"}\n',
     "mutually exclusive"),
    (_BN2 + 'binance_symbols = {BTCUSD = "BTCUSDT", ETHUSD = "eth usdt"}\n', "binance_symbols"),
    (_BN2 + 'binance_symbol = "BTCUSDT"\n', "exactly one"),
    ('[data]\nsource = "kql"\nbinance_symbols = {BTCUSD = "BTCUSDT"}\n', "only used with"),
])
def test_config_binance_symbols_errors(make_env, make_toml, toml, match):
    with pytest.raises(ConfigError, match=match):
        config.load(make_env(), make_toml(toml))


def test_datacheck_two_symbols_prints_one_block_each():
    s = Settings(symbols=["BTCUSD", "ETHUSD"], data_source="questdb_binance",
                 data_binance_symbols={"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"})
    lines = []
    datacheck.run(s, 1, out=lines.append, reader=PerSymbolQdb(BTCUSDT=FakeQdb(), ETHUSDT=FakeQdb()),
                  now_ms=B0 + 60_000)
    heads = [x for x in lines if x.startswith("---")]
    assert heads == ["--- BTCUSD <- Binance BTCUSDT ---", "--- ETHUSD <- Binance ETHUSDT ---"]


# ---- label ownership: ax5m and ax5m-bn on one account ---------------------------------------------

def test_ax5m_never_claims_ax5m_bn_and_vice_versa(tmp_path):
    """Regression: the coid prefix test made ax5m ("ax5m-") claim "ax5m-bn-BTCUSD-<s>-E" fills and close
    the other bot's position at once as a late fill."""
    from test_instances import S5, FakeAccount, bot, enter
    SB = Settings(instance_name="ax5m-bn", state_dir="state/ax5m-bn", log_dir="logs/ax5m-bn", symbols=["BTCUSD"])
    from helpers_exec import SPEC
    clock = TestClock((B0 + 2_000))
    acct = FakeAccount(clock)
    om5, omb = bot(tmp_path, acct, S5, clock, "a5"), bot(tmp_path, acct, SB, clock, "ab")
    enter(omb, clock)
    enter(om5, clock)
    clock.advance(0.1)
    clock.advance(2.0)
    assert not [s for s in acct.sent if s[0] == "close"]
    assert acct.by_label() == [("ax5m", SPEC.symbol_id), ("ax5m-bn", SPEC.symbol_id)]
    assert om5.open_count() == 1 and omb.open_count() == 1
    omb.flatten_all("kill")
    clock.advance(0.1)
    assert acct.by_label() == [("ax5m", SPEC.symbol_id)] and om5.open_count() == 1
    # restart reconcile: each adopts only its own label
    p_bn = acct.add_position(SPEC.symbol_id, "ax5m-bn", open_ms=B0 + 1_000)
    om5b = bot(tmp_path, acct, S5, clock, "a5b")
    om5b.startup_reconcile({SPEC.symbol_id: SPEC})
    assert om5b.position_view(SPEC.symbol_id).position_id != p_bn
    assert p_bn in {p.position_id for p in om5b.foreign[0]}


def test_own_coid_is_exact():
    from autotrade.execution import own_coid
    assert own_coid("ax5m-", "ax5m-BTCUSD-1800000000-E")
    assert own_coid("ax5m-", "ax5m-XAUUSD-1800000000-X12") and own_coid("ax5m-", "ax5m-BTCUSD.pro-1-O")
    assert not own_coid("ax5m-", "ax5m-bn-BTCUSD-1800000000-E")
    assert own_coid("ax5m-bn-", "ax5m-bn-BTCUSD-1800000000-E")
    assert not own_coid("ax5m-bn-", "ax5m-BTCUSD-1800000000-E")
    assert not own_coid("ax1m-", "ax1m-") and not own_coid("", "x-1-E") and not own_coid("ax5m-", None)


def test_unlabelled_report_uses_the_exact_coid(tmp_path):
    from helpers_exec import SPEC, rep
    from autotrade.execution import OrderManager
    s5 = Settings()
    j = Journal(tmp_path / "j.db", tmp_path / "j.jsonl")
    j.start_run(RunMode.DEMO, s5)

    class B:
        name, money_digits, account_type = "demo", 2, "HEDGED"
    om = OrderManager(B(), j, TestClock(B0), s5, RunMode.DEMO, ExecMode.TAKER)
    assert not om._own_report(rep("ORDER_FILLED", client_order_id="ax5m-bn-BTCUSD-1-E", label=None))
    assert not om._own_report(rep("ORDER_FILLED", client_order_id="ax5m-BTCUSD-1-E", label="ax5m-bn"))
    assert om._own_report(rep("ORDER_FILLED", client_order_id="ax5m-BTCUSD-1-E", label=None))
    assert om._own_report(rep("ORDER_FILLED", client_order_id=None, label="axq-poc4h-v1"))


# ---- data-check helpers ---------------------------------------------------------------------------

def test_readiness_from_a_late_data_start():
    ds = int(datetime(2026, 11, 21, 8, 39, 43, tzinfo=timezone.utc).timestamp() * 1000)
    r = datacheck.readiness(ds, ds + 600_000, TF_5M, 16.5)
    ms = lambda h, m: int(datetime(2026, 11, 21, h, m, tzinfo=timezone.utc).timestamp() * 1000)
    assert r["vap_full"] == ms(12, 40) and r["z_ready"] == ms(13, 35) and r["z_full"] == ms(16, 35)
    assert datacheck.readiness(None, 0, TF_5M, 16.5)["vap_full"] is None


def test_data_check_run_and_verify(make_env, make_toml):
    s = config.load(make_env(), SHIPPED_DIR / "config.5m-bn.toml")
    f = FakeQdb()
    now = B0 + 3600_000 + 4_000
    for ts in range(B0 - 8 * 3600_000, now - 200, 700):
        f.add(ts, 40000 + (ts % 9_000) / 100)
    lines = []
    code = datacheck.run(s, 30, verify_minutes=5, out=lines.append, reader=f, now_ms=now)
    text = "\n".join(lines)
    assert code == 0, text
    assert "180 of 180 buckets" in text and "gaps > 60s: 0" in text and "0 differ" in text
    assert "tradable now" in text


def test_compare_features_agree_on_identical_input():
    import pandas as pd
    bks = []
    for i in range(0, 20 * 3600_000, 10_000):
        t = B0 - 20 * 3600_000 + i
        m = 40000 * (1 + 0.003 * math.sin(i / 4_000_000) + 0.001 * math.sin(i / 300_000))
        bks.append(Bucket(BTC, t, qi(m - 4), qi(m + 4), 50 + int(30 * abs(math.sin(i / 700_000))), "kql"))
    hist = B0 - 20 * 3600_000
    fa = datacheck.features(BTC, bks, hist + 300_000, B0, hist, TF_5M)
    fb = datacheck.features(BTC, [Bucket(BTC, b.start_ms, int(b.best_bid * BASIS), int(b.best_ask * BASIS),
                                         b.events * 7, "bn") for b in bks], hist + 300_000, B0, hist, TF_5M)
    lo = pd.Timestamp(B0 - 8 * 3600_000, unit="ms", tz="UTC")
    c = datacheck.compare(fa[fa.index >= lo], fb[fb.index >= lo], TF_5M, 1.0)
    assert c["slots"] == 97 and c["z_poc"][1] > 50
    assert c["z_poc"][0] > 0.999 and c["events_z"][0] > 0.999 and c["signal_agree"] == 1.0
    assert abs(c["basis_bp"] - 2.0) < 0.05 and abs(c["vol_ratio"] - 1) < 1e-6


# ---- end to end on the fake transport --------------------------------------------------------------

class BnHarness:
    """ax5m-bn over the fake transport: cTrader BTCUSD spots (spread 8.0) to the bot, Binance BTCUSDT rows
    (spread 0.1, +2 bp basis, 3 rows per 5 s) into the fake QuestDB."""

    def __init__(self, tmp_path, make_env, make_toml, mode=RunMode.DRY_RUN, history_h=7, before_start=None,
                 overrides=None):
        self.settings = config.load(make_env(), make_toml(), overrides={
            "state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs"), "warmup_hours": HOURS,
            "symbols": ["BTCUSD"], "max_positions": 1, "instance": {"name": "ax5m-bn"},
            "data": {"source": "questdb_binance", "binance_symbol": "BTCUSDT"}, **(overrides or {})})
        self.state = self.settings.state_path()
        self.state.mkdir(parents=True, exist_ok=True)
        self.clock = TestClock(BASE)
        self.fake = FakeTransport()
        install_happy(self.fake)
        self.fake.respond(oa.ProtoOASymbolByIdReq, lambda m: symbol_res(list(m.symbolId)))
        self.fake.respond(oa.ProtoOAReconcileReq, oa.ProtoOAReconcileRes())
        self.fake.respond(oa.ProtoOANewOrderReq, oa.ProtoOAExecutionEvent())
        self.qdb = FakeQdb(self.clock)
        if before_start:
            before_start(self.qdb)
        for ts in range(BASE - history_h * 3600_000, BASE, 5_000):
            self.add(ts)
        for r in self.qdb.rows:
            r["visible_ms"] = min(r["visible_ms"], BASE)
        self.source = qb.QdbBinanceSource("BTCUSDT", reader=self.qdb, reactor=self.clock.reactor,
                                          defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))
        self.journal = Journal.from_settings(self.settings)
        self.bot = Bot(self.settings, mode, ExecMode.TAKER, self.clock, self.fake, journal=self.journal,
                       history_slots=30, kql=self.source)
        self.db_path = self.state / "autotrade.db"

    def add(self, ts):
        self.qdb.add(ts, path(BTC, (ts - B0) / 1000) * BASIS, n=3)

    def start(self):
        self.bot.start()
        self.fake.connect()
        self.clock.advance(0.1)

    def feed_until(self, t_rel_s):
        while (self.clock.now_ms() - B0) / 1000 < t_rel_s:
            for _ in range(5):
                self.clock.advance(1)
            now = self.clock.now_ms()
            mid, h = path(BTC, (now - B0) / 1000), HALF_SPREAD[BTC]
            self.fake.push(oa.ProtoOASpotEvent(ctidTraderAccountId=ACCOUNT_ID, symbolId=BTC,
                                               bid=qi(mid - h), ask=qi(mid + h), timestamp=now))
            self.add(now)

    def q(self, sql, *args):
        con = sqlite3.connect(self.db_path)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def signal(self, slot_ms):
        return self.q("SELECT decision, reason FROM signals WHERE slot_end_ms=? AND symbol_id=?", slot_ms, BTC)[0]


@pytest.fixture
def h(tmp_path, make_env, make_toml):
    return lambda **kw: BnHarness(tmp_path, make_env, make_toml, **kw)


def test_e2e_signal_from_binance_order_on_ctrader(h):
    x = h(mode=RunMode.DEMO)
    x.start()
    assert x.bot.initialised and x.bot.trading_ready and x.bot.bn_mode and x.bot.kql_mode
    assert list(x.bot.specs) == [BTC]
    assert not x.fake.sent_of(oa.ProtoOASubscribeDepthQuotesReq) and x.fake.sent_of(oa.ProtoOASubscribeSpotsReq)
    bucket_qs = [q for _, q in x.qdb.queries if "timestamp_floor" in q]
    assert len(bucket_qs) >= x.bot.warmup_hours()          # warm-up chunked by hour
    assert x.q("SELECT MAX(approx_share) FROM bars")[0][0] == 0.0
    # bars carry Binance prices (+2 bp basis), not cTrader's
    mid = x.q("SELECT mid_close FROM bars WHERE symbol_id=? ORDER BY slot_end_ms DESC LIMIT 1", BTC)[0][0]
    assert abs(mid / path(BTC, (B0 - B0) / 1000) - BASIS) < 0.002
    x.feed_until(610)
    assert x.signal(S2) == ("enter", "enter")
    orders = x.fake.sent_of(oa.ProtoOANewOrderReq)
    assert len(orders) == 1 and orders[0].label == "ax5m-bn" and orders[0].symbolId == BTC
    assert orders[0].clientOrderId.startswith("ax5m-bn-BTCUSD-")
    # the spread guard used cTrader's own spread (8.0 = 800000 ints), not the Binance bars' (0.1 = 10000)
    assert x.bot.venue_spread.median_48(BTC) == pytest.approx(qi(2 * HALF_SPREAD[BTC]), rel=1e-6)
    assert x.bot.engine.spread_median_48(BTC) < 20_000 < qi(2 * HALF_SPREAD[BTC])
    kinds = [k for (k,) in x.q("SELECT kind FROM risk_events")]
    assert "qdb_error" not in kinds and "warmup_failed" not in kinds and "entry_blocked" not in kinds
    x.bot.shutdown("test", flatten=False)


def test_e2e_bar_spread_would_have_blocked(h):
    """Without the venue spread history the guard compares cTrader's 8.0 spread with Binance's 0.1."""
    x = h()
    x.start()
    x.bot.venue_spread = None
    x.feed_until(610)
    assert x.signal(S2) == ("none", "spread_guard")


def test_e2e_stale_and_error_gates_are_qdb(h):
    x = h()
    x.start()
    x.feed_until(550)
    x.qdb.latency_ms = 30_000
    x.feed_until(625)
    assert x.signal(S2) == ("none", "qdb_stale")
    ev = x.q("SELECT detail FROM risk_events WHERE kind='data_gate'")
    assert ev and ev[0][0].startswith("ok -> qdb_stale")
    x.qdb.latency_ms = 300
    x.qdb.fail = True
    x.feed_until(925)
    assert x.signal(S3)[0] == "none" and x.bot.om.open_count() == 0     # as kql: no data -> nan_z / qdb_error
    assert "qdb_error" in [k for (k,) in x.q("SELECT kind FROM risk_events")]
    assert not x.bot.done.called


def test_e2e_gap_gate(h):
    hole = (B0 - 3600_000, B0 - 3600_000 + 180_000)
    x = h(before_start=lambda f: setattr(f, "hole", hole))
    x.start()
    x.feed_until(610)
    assert x.signal(S2) == ("none", "qdb_gap")


def test_e2e_late_data_start_no_poc_until_the_vap_window_is_covered(h):
    """Collector started 2 h ago: the 240 min VAP window is not covered, so the POC (and z_poc) is NaN and the
    VAP window gap gates entries; nothing is computed from a truncated window."""
    x = h(history_h=2)
    x.start()
    first = min(r["ts_ms"] for r in x.qdb.rows)
    assert x.bot._warm_start_ms == first - first % 10_000
    assert x.bot.builder.data_start is not None
    bars = x.bot.engine.bars(BTC)
    assert bars and all(b.vap_coverage < 1 for b in bars)      # 2 h of data < 240 min window: POC is NaN
    x.feed_until(610)
    reason = x.signal(S2)[1]
    assert reason in ("qdb_gap", "nan_z")
    assert x.bot.om.open_count() == 0

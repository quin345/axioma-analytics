"""P6: the cTrader buckets from local QuestDB ct_depth (qdb_source.py): [data] source = "questdb" / "auto",
shadow = "questdb" and qdb-check.

A fake QuestDB /exec reader answers the SQL the source generates from the SAME agg_dom-like event list the fake
KQL reader serves (test_kql_e2e.FakeKql), so every test compares the two stores on identical input: the
bucketing (ties on ts go to the greater event_seq, as kql_source), the auto source's split by time and its
per-stream fallback, the shadow parity journal, config validation and the qdb-check report.
"""
import json
import re

import pytest
from twisted.internet import defer

from autotrade import config, qdbcheck
from shipped import SHIPPED_DIR
from autotrade import qdb_source as qs
from autotrade.clock import TestClock
from autotrade.config import ConfigError
from autotrade.journal import Journal
from autotrade.kql_source import KqlRequest, KqlSource, parse_result, reference_rows
from autotrade.runner import Bot
from autotrade.types import Bucket, ExecMode, RunMode
from ctrader_open_api.messages import OpenApiMessages_pb2 as oa
from fake_transport import ACCOUNT_ID, FakeTransport, install_happy
from test_e2e import B0, BASE, HOURS, symbol_res
from test_kql_e2e import FakeKql

S1, S2, S3 = B0 + 300_000, B0 + 600_000, B0 + 900_000
ACCT = str(ACCOUNT_ID)
_TS = re.compile(r"'(\d{4}-\d\d-\d\dT[\d:.]+Z)'")


def iso(ms):
    return qs._iso(ms)


def ms_of(text):
    return qs._ms(text)


class FakeCtQdb:
    """QuestDB ct_depth over an agg_dom-like event list (symbol_id, ts_ms, seq, best_bid, best_ask): answers the
    bucket / watermark / horizon / raw queries of qdb_source. A row is visible from ts + latency_ms (clock
    given) and only at/after horizon_ms (bus start / TTL). hole: (from, to) not written; fail: every query
    raises."""

    def __init__(self, events, clock=None, account=ACCT):
        self.events = events
        self.clock = clock
        self.account = account
        self.latency_ms = 300
        self.horizon_ms = None
        self.hole = ()
        self.fail = False
        self.queries = []

    def _rows(self):
        now = None if self.clock is None else self.clock.now_ms()
        out = []
        for e in self.events:
            if self.horizon_ms is not None and e["ts_ms"] < self.horizon_ms:
                continue
            if self.hole and self.hole[0] <= e["ts_ms"] < self.hole[1]:
                continue
            if now is not None and e["ts_ms"] + self.latency_ms > now:
                continue
            out.append(e)
        return out

    def run(self, sql, timeout_s=None):
        self.queries.append(sql)
        if self.fail:
            raise qs.QdbError("QuestDB URLError: connection refused")
        assert "FROM ct_depth" in sql and f"account = '{self.account}'" in sql, sql
        ids = set(int(x) for x in re.findall(r"'(\d+)'", sql.split("symbol_id IN (")[1].split(")")[0])) \
            if "symbol_id IN (" in sql else None
        ts = [ms_of(x) for x in _TS.findall(sql)]
        rows = [e for e in self._rows() if ids is None or e["symbol_id"] in ids]
        if sql.endswith("LIMIT 1"):
            return [dict(ts=iso(min(e["ts_ms"] for e in rows)))] if rows else []
        if "max(ts) wm" in sql:
            by = dict()
            for e in rows:
                if e["ts_ms"] >= ts[0]:
                    by[e["symbol_id"]] = max(by.get(e["symbol_id"], e["ts_ms"]), e["ts_ms"])
            return [dict(symbol_id=str(s), wm=iso(m)) for s, m in by.items()]
        a, b = ts
        sel = [e for e in rows if a <= e["ts_ms"] < b]
        if "timestamp_floor('10s', ts)" in sql:
            grp = dict()
            for e in sel:
                k = (e["symbol_id"], e["ts_ms"] - e["ts_ms"] % 10_000)
                n, mt = grp.get(k, (0, -1))
                grp[k] = (n + 1, max(mt, e["ts_ms"]))
            at = dict()
            for e in sel:
                at.setdefault((e["symbol_id"], e["ts_ms"]), []).append(e)
            out = []
            for (sid, start), (n, mt) in sorted(grp.items()):
                for e in at[(sid, mt)]:      # every row stamped at the bin's max ts: the JOIN's fan-out on ties
                        out.append(dict(symbol_id=str(sid), bucket=iso(start), n=n, last_ts=iso(mt),
                                        event_seq=e["seq"], best_bid=_f(e["best_bid"]), best_ask=_f(e["best_ask"])))
            return out
        if sql.startswith("SELECT ts, symbol_id, event_seq"):
            return [dict(ts=iso(e["ts_ms"]), symbol_id=str(e["symbol_id"]), event_seq=e["seq"],
                         best_bid=_f(e["best_bid"]), best_ask=_f(e["best_ask"])) for e in sel]
        raise AssertionError(sql)


def _f(v):
    return None if v is None else float(v)


class KqlRows:
    """A KqlSource reader over the same events (reference_rows = what the KQL query returns)."""

    def __init__(self, events, clock=None):
        self.events = events
        self.clock = clock
        self.latency_ms = 500
        self.fail = False
        self.requests = []

    def rows(self, req):
        self.requests.append(req)
        if self.fail:
            raise ConnectionError("kusto unreachable")
        now = None if self.clock is None else self.clock.now_ms()
        return reference_rows(req, (e for e in self.events if now is None or e["ts_ms"] + self.latency_ms <= now))

    def run(self, query):            # qdbcheck's duplicate check
        return []


def make_events(t0, t1, seed=3, ids=(41, 10026), ties=True):
    """agg_dom-like rows: ~1 per 1.3 s per stream, some sharing a ms stamp (ties go to the greater seq),
    a few null prices; seq is wall-clock-like (not 0-based)."""
    import random
    rnd = random.Random(seed)
    ev, seq = [], 1_795_285_161_000_000
    for sid in ids:
        ts = t0
        lvl = 4_000_000_000 if sid == 41 else 6_000_000_000
        while ts < t1:
            seq += 1
            bid = lvl + rnd.randint(-50_000, 50_000) * 10
            ev.append(dict(symbol_id=sid, ts_ms=ts, seq=seq, best_bid=None if rnd.random() < 0.01 else bid,
                           best_ask=bid + 50_000))
            ts += 0 if ties and rnd.random() < 0.08 else rnd.randint(200, 2_400)
    rnd.shuffle(ev)
    return ev


def kql_fetch(events, ids, a, b):
    req = KqlRequest("agg_dom", ACCT, tuple(ids), a, b)
    return parse_result(req, reference_rows(req, events))


def key(bks):
    return [(b.symbol_id, b.start_ms, b.best_bid, b.best_ask, b.events) for b in bks]


# ---- bucketing: QuestDB SQL path == Python reference == KQL rule --------------------------------------

def test_sql_path_equals_kql_buckets_with_ties_and_chunks():
    ev = make_events(B0 - 3 * 3600_000 - 7_000, B0 + 600_000)
    f = FakeCtQdb(ev)
    req = qs.CtRequest(ACCT, (41, 10026), B0 - 3 * 3600_000, B0 + 600_000)
    assert len(req.chunks()) == 4
    res = qs.fetch_blocking(f, req)
    k = kql_fetch(ev, (41, 10026), req.from_ms, req.to_ms)
    ties = sum(1 for q in f.queries if "timestamp_floor" in q)
    assert ties == 4
    for sid in (41, 10026):
        assert key(res.buckets[sid]) == key(k.buckets[sid]) and len(res.buckets[sid]) > 1000
        assert all(b.source == "qdb" for b in res.buckets[sid])
        assert res.watermark[sid] == k.watermark[sid] == max(e["ts_ms"] for e in ev if e["symbol_id"] == sid)
    assert res.horizon_ms == min(e["ts_ms"] for e in ev) and res.data_start_ms is None
    raw = f.run(req.raw_query(req.from_ms, req.to_ms))
    ref = qs.reference_buckets(req, raw)
    assert all(key(ref[s]) == key(res.buckets[s]) for s in (41, 10026))


def test_tie_on_max_ts_takes_the_greater_event_seq():
    t = B0 + 5_000
    ev = [dict(symbol_id=41, ts_ms=t, seq=7, best_bid=100, best_ask=110),
          dict(symbol_id=41, ts_ms=t, seq=9, best_bid=200, best_ask=210),       # same ms, greater seq: wins
          dict(symbol_id=41, ts_ms=t, seq=8, best_bid=300, best_ask=310),
          dict(symbol_id=41, ts_ms=t - 4_000, seq=99, best_bid=1, best_ask=2)]  # greater seq, earlier: loses
    res = qs.fetch_blocking(FakeCtQdb(ev), qs.CtRequest(ACCT, (41,), B0, B0 + 10_000))
    assert res.buckets[41] == [Bucket(41, B0, 200, 210, 4, "qdb")]
    assert key(res.buckets[41]) == key(kql_fetch(ev, (41,), B0, B0 + 10_000).buckets[41])


def test_late_horizon_sets_data_start():
    ev = make_events(B0 - 3600_000, B0)
    f = FakeCtQdb(ev)
    f.horizon_ms = B0 - 1800_000 + 4_321
    res = qs.fetch_blocking(f, qs.CtRequest(ACCT, (41, 10026), B0 - 3600_000, B0))
    assert res.data_start_ms == B0 - 1800_000 + 10_000          # first whole bucket after the horizon
    assert min(b.start_ms for b in res.buckets[41]) >= B0 - 1800_000


def test_parse_rejects_misaligned_and_timestamps_are_exact():
    req = qs.CtRequest(ACCT, (41,), B0, B0 + 20_000)
    with pytest.raises(qs.QdbError, match="misaligned"):
        qs.parse_buckets(req, [dict(symbol_id="41", bucket=iso(B0), n=1, last_ts=iso(B0 + 10_001), event_seq=1,
                                    best_bid=1.0, best_ask=2.0)])
    # ISO text with micros -> exact ms (a float timestamp() * 1000 can land 1 ms early)
    for ms in (1795285169848, 1795285169999, 1795285170000, 1795285161284):
        assert qs._ms(qs._iso(ms)) == ms
    assert qs._ms("2026-11-21T18:19:29.848000Z") == 1795285169848


def test_query_text_is_exact_and_safe():
    req = qs.CtRequest(ACCT, (41, 10026), B0, B0 + 10_000)
    q = req.bucket_query(B0, B0 + 10_000)
    assert "count()" in q and "max(ts)" in q and "last(" not in q and "SAMPLE BY" not in q
    assert "symbol_id IN ('41', '10026')" in q and f"account = '{ACCT}'" in q
    with pytest.raises(qs.QdbError):
        qs.CtRequest("1 OR 1=1", (41,), B0, B0 + 1).bucket_query(B0, B0 + 1)
    with pytest.raises(qs.QdbError):
        qs.CtRequest(ACCT, (41,), B0 + 1, B0 + 10_000).check()
    with pytest.raises(qs.QdbError):
        qs.CtRequest(ACCT, (41,), B0, B0 + 1, table="ct_depth; drop").check()


def test_compare_and_parity_window():
    a = [Bucket(1, B0, 10, 11, 3, "kql"), Bucket(1, B0 + 10_000, 10, 11, 3, "kql"),
         Bucket(1, B0 + 20_000, 10, 11, 4, "kql"), Bucket(1, B0 + 30_000, 12, 13, 1, "kql")]
    b = [Bucket(1, B0, 10, 11, 3, "qdb"), Bucket(1, B0 + 10_000, 10, 12, 3, "qdb"),
         Bucket(1, B0 + 20_000, 10, 11, 3, "qdb"), Bucket(1, B0 + 40_000, 1, 2, 1, "qdb")]
    c = qs.compare(a, b, B0, B0 + 50_000)
    assert c["status"] == "differ" and c["n_equal"] == 1 and c["n_differ"] == 2 and c["n_price_differ"] == 1
    assert c["n_events_only_differ"] == 1 and c["n_only_primary"] == 1 and c["n_only_shadow"] == 1
    assert c["examples"][0]["start_ms"] == B0 + 10_000
    assert qs.compare(a[:1], b[:1], B0, B0 + 10_000)["status"] == "equal"
    assert qs.compare([], [], B0, B0 + 10_000)["status"] == "empty"
    # window: from QuestDB's first whole bucket to where both are complete
    assert qs.parity_window(B0, B0 + 60_000, B0 + 1, B0 + 70_000, B0 + 61_000) == (B0 + 10_000, B0 + 60_000)
    assert qs.parity_window(B0, B0 + 60_000, None, B0 + 45_500, B0 + 70_000) == (B0, B0 + 40_000)
    assert qs.parity_window(B0, B0 + 60_000, None, None, B0 + 70_000) == (B0, B0 + 60_000)


# ---- source = "auto": split by time, per-stream fallback ----------------------------------------------

class AutoRig:
    def __init__(self, ev, horizon=None):
        self.ev = ev
        self.q = FakeCtQdb(ev)
        self.q.horizon_ms = horizon
        self.k = KqlRows(ev)
        self.kql = KqlSource(ACCT, reader=self.k, defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))
        self.qsrc = qs.QdbSource(ACCT, reader=self.q, defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))
        self.src = qs.AutoSource(self.qsrc, self.kql, freshness_s=15, gap_max_s=60,
                                 defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))

    def fetch(self, ids, a, b):
        out = []
        self.src.fetch(ids, a, b).addCallbacks(out.append, lambda f: out.append(f.value))
        return out[0]


def test_auto_live_window_is_questdb_only():
    ev = make_events(B0 - 2 * 3600_000, B0 + 600_000)
    r = AutoRig(ev, horizon=B0 - 3600_000)
    res = r.fetch((41, 10026), S1, S2)
    assert not r.k.requests                                        # KQL not touched
    assert res.used == dict.fromkeys((41, 10026), "qdb") and res.why == dict.fromkeys((41, 10026), "")
    k = kql_fetch(ev, (41, 10026), S1, S2)
    assert all(key(res.buckets[s]) == key(k.buckets[s]) for s in (41, 10026))
    assert res.data_start_ms is None


def test_auto_warm_up_beyond_the_horizon_reads_kql_for_the_older_part():
    ev = make_events(B0 - 18 * 3600_000, B0)
    r = AutoRig(ev, horizon=B0 - 5 * 3600_000 + 2_500)
    res = r.fetch((41, 10026), B0 - 16 * 3600_000 - 1_234, B0)
    split = B0 - 5 * 3600_000 + 10_000
    assert [(q.from_ms, q.to_ms) for q in r.k.requests] == [(B0 - 16 * 3600_000 - 10_000, split)]
    k = kql_fetch(ev, (41, 10026), B0 - 16 * 3600_000 - 10_000, B0)
    for s in (41, 10026):
        assert key(res.buckets[s]) == key(k.buckets[s])            # seamless at the split
        assert set(b.source for b in res.buckets[s] if b.start_ms < split) == set(["kql"])
        assert set(b.source for b in res.buckets[s] if b.start_ms >= split) == set(["qdb"])
        assert res.used[s] == "kql+qdb" and res.watermark[s] == k.watermark[s]
    assert res.data_start_ms is None


def test_auto_ttl_horizon_leaves_the_oldest_hour_to_kql():
    ev = [e for e in make_events(B0 - 48 * 3600_000, B0, ids=(41,)) if e["ts_ms"] % 4 == 0]
    r = AutoRig(ev, horizon=B0 - 47 * 3600_000)                    # TTL regime: H older than RETENTION_H
    r.fetch((41,), B0 - 16 * 3600_000, B0)
    assert not r.k.requests                                        # window inside H + 1 h: QuestDB only
    r.fetch((41,), B0 - 46 * 3600_000 - 600_000, B0)
    h0 = min(e["ts_ms"] for e in ev if e["ts_ms"] >= B0 - 47 * 3600_000)     # oldest row QuestDB holds
    assert r.k.requests[-1].to_ms == qs.ceil_bucket(h0 + qs.TTL_SLACK_MS) > B0 - 46 * 3600_000


def test_auto_questdb_error_falls_back_to_kql():
    ev = make_events(B0 - 3600_000, B0 + 600_000)
    r = AutoRig(ev, horizon=B0 - 3600_000)
    r.q.fail = True
    res = r.fetch((41, 10026), S1, S2)
    k = kql_fetch(ev, (41, 10026), S1, S2)
    assert all(key(res.buckets[s]) == key(k.buckets[s]) for s in (41, 10026))
    assert res.used == dict.fromkeys((41, 10026), "kql") and res.why[41].startswith("qdb_error: QdbError")
    r.k.fail = True                                                # both down: the fetch fails (gate qdb_error)
    err = r.fetch((41, 10026), S1, S2)
    assert isinstance(err, qs.QdbError) and "KQL fallback" in str(err)


def test_auto_stale_or_gapped_stream_uses_kql_for_that_stream_only():
    ev = make_events(B0 - 3600_000, S2 + 5_000)
    r = AutoRig(ev, horizon=B0 - 3600_000)
    r.q.clock = TestClock(S2 + 3_000)
    r.q.latency_ms = 60_000                                        # the writer lags a minute: stale
    r.k.clock = r.q.clock
    res = r.fetch((41, 10026), S1, S2)
    assert res.used == dict.fromkeys((41, 10026), "kql") and res.why[41] == "qdb_stale"
    assert len(r.k.requests) == 1 and (r.k.requests[0].from_ms, r.k.requests[0].to_ms) == (S1, S2)
    r.q.latency_ms = 300
    r.q.hole = (S1 + 60_000, S1 + 180_000)                         # QuestDB lost 2 minutes, KQL has them
    res = r.fetch((41, 10026), S1, S2)
    assert res.used == dict.fromkeys((41, 10026), "kql") and res.why[10026] == "qdb_gap"
    assert key(res.buckets[41]) == key(kql_fetch(ev, (41,), S1, S2).buckets[41])


def test_auto_closed_market_keeps_questdb():
    """XAUUSD on a weekend: no row in either store; KQL is asked, has nothing newer, QuestDB stays."""
    ev = [e for e in make_events(B0 - 3600_000, S2) if e["symbol_id"] == 10026]
    ev += [e for e in make_events(B0 - 30 * 3600_000, B0 - 26 * 3600_000, seed=5) if e["symbol_id"] == 41]
    r = AutoRig(ev, horizon=B0 - 3600_000)
    res = r.fetch((41, 10026), S1, S2)
    assert res.used == dict.fromkeys((41, 10026), "qdb")
    assert res.why[41] == "qdb_stale (KQL has no more)" and res.why[10026] == ""
    assert res.buckets[41] == [] and res.watermark[41] is None


def test_auto_kql_down_during_warm_up_keeps_questdb_and_flags_the_history():
    ev = make_events(B0 - 18 * 3600_000, B0)
    r = AutoRig(ev, horizon=B0 - 5 * 3600_000)
    r.k.fail = True
    res = r.fetch((41, 10026), B0 - 16 * 3600_000, B0)
    h0 = min(e["ts_ms"] for e in ev if e["ts_ms"] >= B0 - 5 * 3600_000)
    assert res.data_start_ms == qs.ceil_bucket(h0) and res.used[41] == "qdb"
    assert "kql_error: history before" in res.why[41]
    assert min(b.start_ms for b in res.buckets[41]) >= B0 - 5 * 3600_000


def test_auto_window_entirely_before_the_horizon_is_kql():
    ev = make_events(B0 - 3600_000, B0 + 900_000)
    r = AutoRig(ev, horizon=S2 + 1)                                # QuestDB just started
    res = r.fetch((41, 10026), S1, S2)
    assert res.used == dict.fromkeys((41, 10026), "kql") and res.why[41] == "before the QuestDB horizon"
    r.q.horizon_ms = None
    r.q.events = []                                                # empty table: KQL, why qdb_error
    res = r.fetch((41, 10026), S1, S2)
    assert res.used[41] == "kql" and "no row for the account" in res.why[41]


# ---- config and journal ------------------------------------------------------------------------------

def test_config_sources_and_shadow(make_env, make_toml):
    s = config.load(make_env(), make_toml('[data]\nsource = "auto"\n'))
    assert s.data_source == "auto" and s.data_shadow is None
    s = config.load(make_env(), make_toml('[data]\nsource = "questdb"\n'))
    assert s.data_source == "questdb"
    s = config.load(make_env(), make_toml('[data]\nsource = "kql"\nshadow = "questdb"\n'))
    assert s.data_shadow == "questdb"
    s = config.load(make_env(), make_toml('[data]\nshadow = ""\n'))
    assert s.data_shadow is None
    for k in ("toml", "15m", "30m", "1h", "1m"):
        name = "config.toml" if k == "toml" else f"config.{k}.toml"
        shipped = config.load(make_env(), SHIPPED_DIR / name)
        # all five: QuestDB (auto) 2026-11-22; QuestDB only, signal from the 48449283 streams 2026-11-23
        assert shipped.data_source == "questdb" and shipped.data_shadow is None
        assert {c: (e["account"], e["symbol_id"]) for c, e in shipped.signal.items()} == \
            {"XAUUSD": ("48449283", 41), "BTCUSD": ("48449283", 114)}


@pytest.mark.parametrize("toml,match", [
    ('[data]\nsource = "auto"\nshadow = "questdb"\n', "needs data.source = 'kql'"),
    ('[data]\nshadow = "kql"\n', "data.shadow must be one of"),
    ('[data]\nsource = "questdb"\nqdb_url = "file:///x"\n', "qdb_url"),
    ('[data]\nshadow = "questdb"\nqdb_url = "nope"\n', "qdb_url"),
    ('[instance]\nname = "ax1h"\ntimeframe = "1h"\n[strategy]\nwarmup_hours = 50\n[data]\nsource = "questdb"\n',
     "use source = 'auto'"),
])
def test_config_errors(make_env, make_toml, toml, match):
    if "ax1h" in toml:
        toml = 'state_dir = "state/ax1h"\nlog_dir = "logs/ax1h"\n' + toml
    with pytest.raises(ConfigError, match=match):
        config.load(make_env(), make_toml(toml))


def test_questdb_source_fits_up_to_46h_warmup(make_env):
    for k in ("1m", "15m", "30m", "1h"):          # ax1h: 34 h fits since QuestDB keeps 47 h
        s = config.load(make_env(), SHIPPED_DIR / f"config.{k}.toml", overrides=dict(data=dict(source="questdb", shadow="")))
        assert s.data_source == "questdb"
    with pytest.raises(ConfigError, match="50 h"):
        config.load(make_env(), SHIPPED_DIR / "config.1h.toml",
                    overrides=dict(data=dict(source="questdb", shadow=""), strategy=dict(warmup_hours=50)))


def test_journal_v2_file_migrates_to_data_parity(tmp_path):
    from autotrade import journal as jmod
    path = tmp_path / "v2.db"
    j = Journal(path, tmp_path / "a.jsonl")
    j.db.execute("DROP TABLE data_parity")
    j.db.execute("DROP VIEW v_data_parity")
    j.db.execute("DELETE FROM schema_version WHERE version=3")
    j.db.commit()
    j.close()
    j = Journal(path, tmp_path / "a.jsonl")
    assert [r[0] for r in j.db.execute("SELECT version FROM schema_version ORDER BY version")] == [2, 3]
    assert jmod.SCHEMA_VERSION == 3
    j.start_run(RunMode.DRY_RUN, config.Settings(instance_name="ax1m"))
    j.record_parity(slot_end_ms=S1, symbol_id=41, primary_source="kql", shadow_source="qdb", from_ms=B0,
                    to_ms=S1, status="equal", n_primary=30, n_shadow=30, n_equal=30, n_differ=0)
    assert j.db.execute("SELECT instance, status, n_equal FROM v_data_parity").fetchone() == ("ax1m", "equal", 30)
    with pytest.raises(ValueError):
        j.record_parity(slot_end_ms=S1, bogus=1)


# ---- end to end: the full Bot on the fake transport, both stores fed with the same rows ---------------

from test_kql_e2e import KqlHarness      # noqa: E402  (its feed / q / signal helpers)


def _sync(fn, *a):
    return defer.maybeDeferred(fn, *a)


class CtHarness(KqlHarness):
    """KqlHarness with the source under test: "kql" | "questdb" | "auto", optionally shadow = "questdb".
    FakeKql and FakeCtQdb share one event list; horizon: QuestDB holds rows from there on."""

    def __init__(self, tmp_path, make_env, make_toml, source="auto", shadow=None, mode=RunMode.DRY_RUN,
                 history_h=7, horizon=None, sub="a"):
        data = dict(source=source)
        if shadow:
            data["shadow"] = shadow
        self.settings = config.load(make_env(), make_toml(), overrides=dict(
            state_dir=str(tmp_path / sub / "state"), log_dir=str(tmp_path / sub / "logs"), warmup_hours=HOURS,
            data=data))
        self.state = self.settings.state_path()
        self.state.mkdir(parents=True, exist_ok=True)
        self.clock = TestClock(BASE)
        self.fake = FakeTransport()
        install_happy(self.fake)
        self.fake.respond(oa.ProtoOASymbolByIdReq, lambda m: symbol_res(list(m.symbolId)))
        self.fake.respond(oa.ProtoOAReconcileReq, oa.ProtoOAReconcileRes())
        self.fake.respond(oa.ProtoOANewOrderReq, oa.ProtoOAExecutionEvent())
        self.kql = FakeKql(self.clock)
        for ts in range(BASE - history_h * 3600_000, BASE, 5_000):
            self.kql.add(ts)
        for e in self.kql.events:
            e["visible_ms"] = min(e["visible_ms"], BASE)
        self.qdb = FakeCtQdb(self.kql.events, self.clock)
        self.qdb.horizon_ms = horizon
        rx = self.clock.reactor
        ksrc = KqlSource(ACCT, reader=self.kql, reactor=rx, defer_fn=_sync)
        qsrc = qs.QdbSource(ACCT, reader=self.qdb, reactor=rx, defer_fn=_sync)
        src = dict(kql=ksrc, questdb=qsrc)
        src["auto"] = qs.AutoSource(qsrc, ksrc, self.settings.data_freshness_s, self.settings.data_gap_max_s,
                                    reactor=rx, defer_fn=_sync)
        self.source = src[source]
        shadow_src = qs.QdbSource(ACCT, reader=self.qdb, reactor=rx, defer_fn=_sync) if shadow else None
        self.journal = Journal.from_settings(self.settings)
        self.bot = Bot(self.settings, mode, ExecMode.TAKER, self.clock, self.fake, journal=self.journal,
                       history_slots=30, kql=self.source, shadow=shadow_src)
        self.db_path = self.state / "autotrade.db"

    def kinds(self):
        return [k for (k,) in self.q("SELECT kind FROM risk_events")]

    def decisions(self):
        return self.q("SELECT slot_end_ms, symbol_id, decision, reason, round(z_poc, 9) FROM signals "
                      "ORDER BY slot_end_ms, symbol_id")

    def bars(self):
        return self.q("SELECT symbol_id, slot_end_ms, has_data, events, mid_close, vap_poc, approx_share FROM bars "
                      "ORDER BY symbol_id, slot_end_ms")


@pytest.fixture
def ch(tmp_path, make_env, make_toml):
    return lambda **kw: CtHarness(tmp_path, make_env, make_toml, **kw)


def test_e2e_auto_equals_kql_and_reads_kql_only_for_the_old_history(ch):
    ref = ch(source="kql", mode=RunMode.DEMO, sub="ref")
    ref.start()
    ref.feed_until(910)
    x = ch(source="auto", mode=RunMode.DEMO, horizon=BASE - 2 * 3600_000)
    x.start()
    assert x.bot.kql_mode and x.bot.ct_qdb_mode and x.bot.data_tag == "qdb"
    assert not x.fake.sent_of(oa.ProtoOASubscribeDepthQuotesReq)
    assert len(x.kql.requests) == 1                              # warm-up: KQL only before QuestDB's horizon
    r = x.kql.requests[0][1]
    assert BASE - r.from_ms >= x.bot.warmup_hours() * 3600_000 and r.to_ms <= BASE - 2 * 3600_000 + 10_000
    x.feed_until(610)
    assert x.signal(S2) == ("enter", "enter") and len(x.fake.sent_of(oa.ProtoOANewOrderReq)) == 2
    x.feed_until(910)
    assert len(x.kql.requests) == 1                              # slots: QuestDB only
    assert x.bars() == ref.bars() and x.decisions() == ref.decisions()
    assert x.q("SELECT DISTINCT source FROM buckets WHERE start_ms>=?", BASE)[0][0] == "qdb"
    assert not set(x.kinds()) & set(["qdb_error", "warmup_failed", "data_source", "data_gate"])
    x.bot.shutdown("test", flatten=False)


def test_e2e_auto_falls_back_to_kql_and_back(ch):
    x = ch(source="auto", horizon=BASE - 2 * 3600_000)
    x.start()
    x.feed_until(550)
    x.qdb.fail = True
    x.feed_until(610)
    assert x.signal(S2) == ("enter", "enter")                    # KQL served the slot
    ev = x.q("SELECT symbol_id, detail FROM risk_events WHERE kind='data_source' ORDER BY id")
    assert [s for s, _ in ev] == [1, 2] and ev[0][1].startswith("qdb -> kql (qdb_error: QdbError")
    x.qdb.fail = False
    x.feed_until(910)
    ev = x.q("SELECT detail FROM risk_events WHERE kind='data_source' AND symbol_id=1 ORDER BY id")
    assert ev[-1][0] == "kql -> qdb"
    assert "qdb_error" not in x.kinds()
    x.kql.fail = True
    x.qdb.fail = True                                            # both down: the gate is qdb_error
    x.feed_until(1225)
    assert x.signal(B0 + 1_200_000)[0] == "none" and "qdb_error" in x.kinds()
    assert x.q("SELECT detail FROM risk_events WHERE kind='data_gate' AND symbol_id=1")[-1][0].startswith(
        "ok -> qdb_error")


def test_e2e_questdb_stale_gate(ch):
    x = ch(source="questdb")
    x.start()
    x.feed_until(550)
    x.qdb.latency_ms = 30_000                                    # the qdb-writer lags 30 s
    x.feed_until(625)
    assert x.signal(S2) == ("none", "qdb_stale") and x.bot.om.open_count() == 0
    assert x.q("SELECT detail FROM risk_events WHERE kind='data_gate' AND symbol_id=1")[0][0].startswith(
        "ok -> qdb_stale")
    assert not x.kql.requests                                    # "questdb" never asks KQL


def test_e2e_shadow_journals_parity_and_never_changes_decisions(ch):
    ref = ch(source="kql", sub="ref")
    ref.start()
    ref.feed_until(910)
    x = ch(source="kql", shadow="questdb", horizon=BASE - 2 * 3600_000)
    x.start()
    x.feed_until(910)
    assert x.decisions() == ref.decisions() and x.bars() == ref.bars()
    assert x.signal(S2) == ("enter", "enter")
    rows = x.q("SELECT slot_end_ms, symbol_id, status, n_primary, n_equal, n_differ, n_only_primary, "
               "n_only_shadow, from_ms, to_ms FROM data_parity ORDER BY slot_end_ms, symbol_id")
    assert [(r[0], r[1]) for r in rows] == [(S1, 1), (S1, 2), (S2, 1), (S2, 2), (S3, 1), (S3, 2)]
    assert all(r[2] == "equal" and r[3] == r[4] > 0 and r[5] == r[6] == r[7] == 0 for r in rows)
    assert all(r[9] == r[0] for r in rows)                       # compared up to the slot end
    assert x.q("SELECT DISTINCT source FROM buckets WHERE start_ms>=?", BASE)[0][0] == "kql"


def test_e2e_shadow_reports_differences_and_errors_only_in_the_journal(ch):
    x = ch(source="kql", shadow="questdb", horizon=BASE - 2 * 3600_000)
    x.qdb.hole = (B0 + 400_000, B0 + 430_000)                    # QuestDB lost 30 s in slot 2
    x.start()
    x.feed_until(610)
    st = dict(((s, sid), (status, n_only)) for s, sid, status, n_only in
              x.q("SELECT slot_end_ms, symbol_id, status, n_only_primary FROM data_parity"))
    assert st[(S1, 1)] == ("equal", 0) and st[(S2, 1)] == ("differ", 3)
    detail = json.loads(x.q("SELECT detail FROM data_parity WHERE slot_end_ms=? AND symbol_id=1", S2)[0][0])
    assert detail[0]["start_ms"] == B0 + 400_000 and detail[0]["shadow"] is None
    assert x.signal(S2) == ("enter", "enter")                    # traded on KQL regardless
    x.qdb.fail = True
    x.feed_until(910)
    assert x.q("SELECT status, detail FROM data_parity WHERE slot_end_ms=? AND symbol_id=2", S3)[0][0] == "error"
    assert x.q("SELECT decision FROM signals WHERE slot_end_ms=? AND symbol_id=1", S3)[0][0] == "exit"
    assert "slot_error" not in x.kinds() and "kql_error" not in x.kinds()


# ---- qdb-check ---------------------------------------------------------------------------------------

class DupKql(KqlRows):
    """KQL with one duplicated row (Kusto is at-least-once); run() answers the duplicate query."""

    def run(self, query):
        assert "summarize raw = sum(n), uniq = count()" in query
        seen, out = dict(), dict()
        for e in self.events:
            k = (e["symbol_id"], e["seq"])
            seen[k] = seen.get(k, 0) + 1
            if seen[k] == 2:
                b = e["ts_ms"] - e["ts_ms"] % 10_000
                out[b] = out.get(b, 0) + 1
        return [dict(ms=b, raw=n + 1, uniq=1) for b, n in out.items()]


def test_qdb_check_reports_parity(make_env):
    s = config.load(make_env(), SHIPPED_DIR / "config.1m.toml")
    now = B0 + 3 * 3600_000 + 45_000
    ev = make_events(B0, now, ids=(10026,))
    q = FakeCtQdb(ev, account=qdbcheck.signal_account(s)[0])    # the shipped config's [signal] account
    q.horizon_ms = B0 + 5400_000 + 1_000
    lines = []
    code = qdbcheck.run(s, [10026], hours=2, verify=True, against_kql=True, out=lines.append, qreader=q,
                        kreader=KqlRows(ev), kql_table="agg_dom", now_ms=now)
    text = "\n".join(lines)
    assert code == 0, text
    assert "verify symbolId 10026" in text and ": 0 differ" in text
    assert "parity symbolId 10026" in text and "EQUAL" in text and "only KQL 0, only QuestDB 0" in text
    # compared from QuestDB's first whole bucket, not the window start
    assert "window compared from" in text
    dup = dict(next(e for e in sorted(ev, key=lambda e: e["ts_ms"]) if e["ts_ms"] > B0 + 2 * 3600_000))
    code = qdbcheck.run(s, [10026], hours=2, against_kql=True, out=lines.append, qreader=q,
                        kreader=DupKql(ev + [dup]), kql_table="agg_dom", now_ms=now)
    text = "\n".join(lines)
    assert code == 1 and "events only 1" in text
    assert "explained by Kusto duplicate rows: 1 of 1" in text


def test_qdb_check_reads_the_signal_account_not_the_execution_account(make_env):
    s = config.load(make_env(), SHIPPED_DIR / "config.1m.toml")
    assert str(s.secrets.account_id) == ACCT
    s.signal = {"XAUUSD": dict(venue="ctrader", account="48664595", symbol_id=10026)}
    now = B0 + 3 * 3600_000 + 45_000
    q = FakeCtQdb(make_events(B0, now, ids=(10026,)), account="48664595")   # asserts account = '48664595'
    lines = []
    code = qdbcheck.run(s, [10026], hours=2, verify=True, out=lines.append, qreader=q, now_ms=now)
    text = "\n".join(lines)
    assert code == 0, text
    assert q.queries and all("account = '48664595'" in x and f"'{ACCT}'" not in x for x in q.queries)
    assert "account 48664595 ([signal] account), symbolIds [10026]" in text
    # no cTrader [signal]: the execution account
    s.signal = None
    q = FakeCtQdb(make_events(B0, now, ids=(10026,)))
    lines = []
    assert qdbcheck.run(s, [10026], hours=2, out=lines.append, qreader=q, now_ms=now) == 0
    assert f"account {ACCT} (execution account" in lines[0]
    # several signal accounts: refuse rather than mix streams
    s.signal = {"A": dict(venue="ctrader", account="1", symbol_id=1), "B": dict(venue="ctrader", account="2", symbol_id=2)}
    with pytest.raises(ValueError, match="several cTrader accounts"):
        qdbcheck.run(s, [1], out=lines.append, qreader=q, now_ms=now)


def test_qdb_check_cli_is_registered():
    from autotrade.__main__ import build_parser
    a = build_parser().parse_args(["qdb-check", "--verify", "--against-kql", "--hours", "3", "--symbol-ids", "10026"])
    assert (a.cmd, a.verify, a.against_kql, a.hours, a.symbol_ids) == ("qdb-check", True, True, 3.0, "10026")

"""End to end with strategy roles (autotrade/roles.py) on the 1-minute bot: the full Bot on a TestClock, the fake
KQL reader, FakeTransport and the sim broker (dry run). Direction reversal_1m, confirm range_reversal_60m (both
computed with research/strategy_factory from the bot's 1m bars), hold_bars 15, Parkinson stop, as the catalog's
BTCUSDT-rev1-rng60 / ETHUSDT-rev1-rng60 strategies (entry_z lowered to 1.5 so the scripted path has a rollover).

Scripted mid path (relative to B0, both symbols): a background that alternates +-0.05 bp minute by minute (a two-valued
series: every z stays near +-1, below entry_z, and the 60-bar range is never empty), +10 bp at 330 s (SELL at the 360 s
close:
the 1-minute move reverses and the close sits at the top of its 60-bar range), +2.5 bp at 630 s (a second SELL at the
660 s close: rollover, exit moves to 660 s + 15 bars), -8 bp at 1350 s (BUY at the 1380 s close: flip), then flat
(time exit 15 bars later, at the 2280 s close). Without the rollover the SELL would have been time-exited at 1260 s.
"""
import json
import sqlite3

import pytest
from twisted.internet import defer

from autotrade import config
from shipped import SHIPPED_DIR
from autotrade.clock import TestClock
from autotrade.journal import Journal
from autotrade.kql_source import KqlSource
from autotrade.runner import Bot
from autotrade.types import ExecMode, Intent, IntentKind, RunMode, Side
from ctrader_open_api.messages import OpenApiMessages_pb2 as oa
from fake_transport import ACCOUNT_ID, FakeTransport, install_happy
from test_e2e import B0, BASE, HALF_SPREAD, LEVEL, qi, symbol_res
from test_kql_e2e import FakeKql

ONE_M_TOML = SHIPPED_DIR / "config.1m.toml"
M = 60_000
ROLES = dict(direction="reversal_1m", confirm="range_reversal_60m", confirm_mode="sign", hold_bars=15,
             stop_sigma="parkinson", entry_z=1.5, journal=["poc_reversion_60m", "momentum_15m"])


def mid(sid, t):
    """Mid at t seconds after B0."""
    j = 0.0
    if t >= 330:
        j += 10e-4
    if t >= 630:
        j += 2.5e-4
    if t >= 1350:
        j -= 8e-4
    zigzag = 0.5e-5 if (t // 60) % 2 else -0.5e-5
    return LEVEL[sid] * (1 + zigzag + j)


class PathKql(FakeKql):
    def add(self, ts):
        for sid in LEVEL:
            m, h = mid(sid, (ts - B0) / 1000), HALF_SPREAD[sid]
            self._seq += 1
            self.events.append(dict(symbol_id=sid, ts_ms=ts, seq=self._seq, best_bid=qi(m - h), best_ask=qi(m + h),
                                    visible_ms=ts + self.latency_ms))


class RolesHarness:
    def __init__(self, tmp_path, make_env, strategy=None, history_h=4):
        st = dict(ROLES)
        st.update(strategy or dict())
        self.settings = config.load(make_env(), ONE_M_TOML, overrides=dict(
            state_dir=str(tmp_path / "state"), log_dir=str(tmp_path / "logs"), data=dict(source="kql"),
            kill_enabled=False, strategy=st))
        self.state = self.settings.state_path()
        self.state.mkdir(parents=True, exist_ok=True)
        self.clock = TestClock(BASE)
        self.fake = FakeTransport()
        install_happy(self.fake)
        self.fake.respond(oa.ProtoOASymbolByIdReq, lambda m: symbol_res(list(m.symbolId)))
        self.fake.respond(oa.ProtoOAReconcileReq, oa.ProtoOAReconcileRes())
        self.fake.respond(oa.ProtoOANewOrderReq, oa.ProtoOAExecutionEvent())
        self.fake.respond(oa.ProtoOAClosePositionReq, oa.ProtoOAExecutionEvent())
        self.kql = PathKql(self.clock)
        for ts in range(BASE - history_h * 3600_000, BASE, 5_000):
            self.kql.add(ts)
        for e in self.kql.events:
            e["visible_ms"] = min(e["visible_ms"], BASE)
        self.source = KqlSource(str(ACCOUNT_ID), reader=self.kql, reactor=self.clock.reactor,
                                defer_fn=lambda fn, *a: defer.maybeDeferred(fn, *a))
        self.journal = Journal.from_settings(self.settings)
        self.bot = Bot(self.settings, RunMode.DRY_RUN, ExecMode.TAKER, self.clock, self.fake, journal=self.journal,
                       kql=self.source)
        self.db_path = self.state / "autotrade.db"

    def start(self):
        self.bot.start()
        self.fake.connect()
        self.clock.advance(0.1)

    def feed_until(self, t_rel_s):
        while (self.clock.now_ms() - B0) / 1000 < t_rel_s:
            for _ in range(5):
                self.clock.advance(1)
            now = self.clock.now_ms()
            for sid in LEVEL:
                m, h = mid(sid, (now - B0) / 1000), HALF_SPREAD[sid]
                self.fake.push(oa.ProtoOASpotEvent(ctidTraderAccountId=ACCOUNT_ID, symbolId=sid,
                                                   bid=qi(m - h), ask=qi(m + h), timestamp=now))
            self.kql.add(now)

    def q(self, sql, *args):
        con = sqlite3.connect(self.db_path)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def signal(self, t_rel_s, sid=1):
        return self.q("SELECT decision, reason FROM signals WHERE slot_end_ms=? AND symbol_id=?",
                      B0 + t_rel_s * 1000, sid)[0]


@pytest.fixture
def h(tmp_path, make_env):
    return lambda **kw: RolesHarness(tmp_path, make_env, **kw)


def trades(x, sid):
    return [(side, (e - B0) // 1000, (xx - B0) // 1000, reason) for side, e, xx, reason in x.q(
        "SELECT side, entry_ms, exit_ms, reason FROM trades WHERE symbol_id=? ORDER BY entry_ms", sid)]


def test_hold_15_bars_rollover_flip_and_time_exit(h):
    x = h()
    assert x.bot.roles.hold_bars == 15 and x.bot.history_slots == 120 and x.bot.engine.roles is not None
    x.start()
    x.feed_until(2350)
    for sid in LEVEL:
        # SELL at 360 s, rolled over at 660 s (exit due 1560 s), flipped at 1380 s; the BUY is time-exited 15 bars on
        assert trades(x, sid) == [("SELL", 362, 1382, "flip"), ("BUY", 1382, 2282, "time")], trades(x, sid)
        assert x.signal(360, sid) == ("enter", "enter")
        for t in range(420, 660, 60):
            assert x.signal(t, sid) == ("hold", "not_due")
        assert x.signal(660, sid) == ("hold", "rollover")
        assert x.signal(1260, sid) == ("hold", "not_due")      # one-bar or no-rollover bots would be flat here
        assert x.signal(1380, sid) == ("flip", "flip")
        assert x.signal(2220, sid) == ("hold", "not_due")
        assert x.signal(2280, sid) == ("exit", "no_signal")
    # the rollover moved the scheduled exit to 660 s + 15 bars + grace, and the journal has it for a restart
    holds = [d for (d,) in x.q("SELECT detail FROM transitions WHERE detail LIKE 'hold:%'")]
    assert holds == [f"hold: exit_at={B0 + 1562_000}"] * 2
    ex = x.q("SELECT symbol_id, client_order_id, exit_at_ms, hold_bars FROM position_exits ORDER BY position_id")
    assert [(r[2] - B0) // 1000 for r in ex] == [1562, 1562, 2282, 2282] and all(r[3] == 15 for r in ex)
    # journal: role z values, the unavailable journal signal with its reason, the Parkinson sigma
    zd, zc, rj = x.q("SELECT z_dir, z_confirm, roles_json FROM signals WHERE slot_end_ms=? AND symbol_id=1",
                     B0 + 360_000)[0]
    payload = json.loads(rj)
    assert zd < -1.5 and zc < 0 and payload["direction"]["key"] == "reversal_1m"
    assert payload["confirm"]["v"] == -1.0                      # the close is the top of its 60-bar range
    assert payload["journal"]["poc_reversion_60m"]["v"] is None
    assert "traded volume" in payload["journal"]["poc_reversion_60m"]["unavailable"]
    assert payload["journal"]["momentum_15m"]["z"] > 2 and payload["sigma_park"] == 0.0
    # flat background: sigma_park 0 -> the 60 bp fallback stop (strategy_factory backtest: FALLBACK_STOP_BP)
    stop = x.q("SELECT stop_rel FROM orders WHERE kind='ENTRY' AND symbol_id=1 ORDER BY ts_ms")[0][0]
    assert stop == pytest.approx(60e-4 * mid(1, 360) * 100_000, rel=0.01)
    it = Intent(IntentKind.ENTER, 1, Side.SELL, 1.0, None, None, 5, "enter", "1-1800000360", -7.5)
    assert x.bot.om.entry_comment(it) == "ax1m reversal_1m z=-7.50 sig=1-1800000360"   # the order comment
    x.bot.shutdown("test", flatten=False)


def test_confirm_sign_gates_the_entry(h):
    x = h(strategy=dict(confirm="momentum_15m"))     # 15-minute momentum is up at 360 s: disagrees with the SELL
    x.start()
    x.feed_until(400)
    assert x.signal(360) == ("none", "confirm") and x.signal(360, 2) == ("none", "confirm")
    assert x.q("SELECT COUNT(*) FROM orders")[0][0] == 0
    x.bot.shutdown("test", flatten=False)


def test_confirm_off_only_journals(h):
    x = h(strategy=dict(confirm="momentum_15m", confirm_mode="off"))
    x.start()
    x.feed_until(400)
    assert x.signal(360) == ("enter", "enter")
    zc = x.q("SELECT z_confirm FROM signals WHERE slot_end_ms=? AND symbol_id=1", B0 + 360_000)[0][0]
    assert zc > 2                                     # the disagreeing confirm z is journalled, not applied
    x.bot.shutdown("test", flatten=False)


def test_one_bar_hold_with_factory_signals(h):
    x = h(strategy=dict(hold_bars=1))
    x.start()
    x.feed_until(800)
    assert trades(x, 1)[0] == ("SELL", 362, 422, "time")    # exit at the next bar (the pre-roles rule)
    assert x.signal(660) == ("enter", "enter")
    assert not x.q("SELECT * FROM position_exits")            # nothing to recover with a one-bar hold
    x.bot.shutdown("test", flatten=False)

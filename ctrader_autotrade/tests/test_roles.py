"""Strategy roles (autotrade/roles.py): the config contract, the defaults (= the pre-roles bot for every shipped
config), validation errors, the multi-bar hold decisions (research/strategy_factory backtest.simulate rules), restart
recovery of the scheduled exit from the journal, and the three catalog strategies rendered as test fixtures."""
import json
from datetime import datetime, timezone

import pytest

from autotrade import config, roles
from shipped import SHIPPED_DIR
from autotrade.config import ConfigError, Settings
from autotrade.execution import BrokerPosition, OrderManager, State
from autotrade.journal import settings_to_json
from autotrade.strategy import decide, signal_side, size_mult, stop_distance
from autotrade.timeframe import TF_1M
from autotrade.types import (ExecMode, FeatureRow, IntentKind, PositionView, Quote, RunMode, Side, SymbolSpec)

from helpers_exec import LABEL, SLOT, SPEC, StubBroker, intent, make, quote, rep

FIXTURES = config.ROOT / "tests" / "fixtures"
CATALOG = ("XAUUSDT-rng60-rev1", "BTCUSDT-rev1-rng60", "ETHUSDT-rev1-rng60")
SHIPPED = ("config.toml", "config.1m.toml", "config.15m.toml", "config.30m.toml", "config.1h.toml",
           "config.1m-bn.toml", "config.5m-bn.toml")
NAN = float("nan")


# ---- contract: defaults -----------------------------------------------------------------------------------

@pytest.mark.parametrize("name", SHIPPED)
def test_every_shipped_config_resolves_to_the_pre_roles_bot(make_env, name):
    s = config.load(make_env(), SHIPPED_DIR / name)
    r = roles.resolve(s)
    tf = roles._tf.of(s)
    assert r.legacy and r.legacy_features
    assert (r.direction, r.confirm, r.zwindow, r.hold_bars, r.size, r.stop_sigma) == \
        (tf.poc_key, tf.range_key, tf.zwindow, 1, "events_z", "realised")
    assert r.history_bars(tf) == tf.history_bars
    assert r.confirm_mode == ("sign" if s.confirm_range == "sign" else "off")
    cfg = json.loads(settings_to_json(s))            # runs.config_json: no new keys for a pre-roles config
    assert not set(config.ROLE_FIELDS) & set(cfg)


def test_defaults_per_timeframe():
    for key, poc, rng, zw in (("5m", "poc_reversion_4h", "range_reversal_1h", 48),
                              ("1m", "poc_reversion_1h", "range_reversal_12m", 60)):
        r = roles.resolve(Settings(instance_timeframe=key))
        assert (r.direction, r.confirm, r.zwindow, r.min_periods) == (poc, rng, zw, zw // 4)


def test_toml_keys_and_renames(make_env, make_toml):
    s = config.load(make_env(), make_toml(
        'state_dir = "state/t1"\nlog_dir = "logs/t1"\nlimit_ttl_s = 45\n[instance]\nname = "t1"\ntimeframe = "1m"\n'
        '[strategy]\ndirection = "reversal_1m"\nconfirm = "range_reversal_60m"\nconfirm_mode = "sign"\n'
        'hold_bars = 15\nzwindow_bars = 90\njournal = ["poc_reversion_60m", "momentum_60m"]\n'
        'size = "momentum_15m"\nfilter = "vol_regime_shift"\nfilter_z = 1.5\nstop_sigma = "parkinson"\n'))
    assert (s.journal_signals, s.size_signal, s.filter_signal) == (
        ["poc_reversion_60m", "momentum_60m"], "momentum_15m", "vol_regime_shift")
    r = roles.resolve(s)
    assert not r.legacy and (r.zwindow, r.min_periods, r.hold_bars, r.filter_z) == (90, 22, 15, 1.5)
    assert r.computed_keys() == ["reversal_1m", "range_reversal_60m", "momentum_15m", "vol_regime_shift",
                                 "poc_reversion_60m", "momentum_60m"]
    assert r.history_bars(TF_1M) == 241 + 90
    cfg = json.loads(settings_to_json(s))
    assert cfg["hold_bars"] == 15 and cfg["direction"] == "reversal_1m" and "stop_sigma" in cfg


def test_one_bar_hold_with_default_roles_stays_legacy_features():
    r = roles.resolve(Settings(instance_timeframe="1m", hold_bars=3))
    assert r.legacy_features and not r.legacy and r.history_bars(TF_1M) == 120


# ---- contract: validation errors -----------------------------------------------------------------------------

@pytest.mark.parametrize("kw,msg", [
    (dict(direction="nope"), "is not a signal key on 1m"),
    (dict(direction="poc_reversion_60m"), "cannot drive a role: needs traded volume"),
    (dict(confirm="depth_imbalance_1pct"), "cannot drive a role"),
    (dict(direction="poc_reversion_4h"), "is not a signal key on 1m"),
    (dict(direction="events_z"), "is not a signal key"),
    (dict(size_signal="taker_flow_1m"), "cannot drive a role"),
    (dict(filter_signal="bogus"), "strategy.filter"),
    (dict(zwindow_bars=4), "zwindow_bars must be an integer 8..1440"),
    (dict(zwindow_bars=60.0), "zwindow_bars must be an integer"),
    (dict(hold_bars=0), "hold_bars must be an integer 1..1440"),
    (dict(hold_bars=True), "hold_bars must be an integer"),
    (dict(confirm_mode="maybe"), "confirm_mode must be 'off' or 'sign'"),
    (dict(confirm_mode="off", confirm_range="sign"), "disagree"),
    (dict(journal_signals="reversal_1m"), "journal must be a list"),
    (dict(journal_signals=["reversal_1m", "reversal_1m"]), "twice"),
    (dict(journal_signals=["nope"]), "strategy.journal: 'nope'"),
    (dict(stop_sigma="atr"), "stop_sigma must be"),
    (dict(filter_z="2"), "filter_z must be a number"),
])
def test_role_validation_errors(kw, msg):
    with pytest.raises(ValueError, match=msg):
        roles.resolve(Settings(instance_timeframe="1m", **kw))


def test_factory_keys_are_one_minute_only():
    with pytest.raises(ValueError, match="defined on 1m bars only"):
        roles.resolve(Settings(instance_timeframe="5m", direction="reversal_1m"))
    with pytest.raises(ValueError, match="defined on 1m bars only"):
        roles.resolve(Settings(instance_timeframe="15m", stop_sigma="parkinson"))
    r = roles.resolve(Settings(instance_timeframe="5m", journal_signals=["depth_imbalance_1pct"]))
    assert r.journal == ("depth_imbalance_1pct",)     # unavailable keys journal null on any timeframe


def test_shipped_configs_are_all_listed():
    assert set(SHIPPED) <= set(p.name for p in SHIPPED_DIR.glob("config*.toml"))


# ---- decisions with roles and a multi-bar hold -----------------------------------------------------------------

END_MS = 1_800_000_000_000
NOW = END_MS + 2000
SPEC1 = SymbolSpec("BTCUSD", 41, 2, 1, 100, 1, 1, 1000, 0, "POINTS", [], "UTC", [])


def rset(**kw):
    d = dict(instance_timeframe="1m", direction="reversal_1m", confirm="range_reversal_60m", confirm_mode="sign",
             hold_bars=15, size_signal="off", stop_sigma="parkinson", entry_z=2.5)
    d.update(kw)
    return Settings(**d)


def rfeat(zd=3.0, zc=1.0, **kw):
    d = dict(symbol_id=41, slot_end=datetime.fromtimestamp(END_MS / 1000, timezone.utc), poc_dist_240=0.0,
             range_pos_12=0.0, events_z=5.0, sig_poc=0.0, z_poc=-9.0, sig_range=0.0, z_range=-9.0,
             realised_vol_pct=10.0, spread_median_48=10.0, approx_share=0.0, events_z_live_only=True,
             z_dir=zd, z_confirm=zc, sigma_park=1e-4, roles=dict())
    d.update(kw)
    return FeatureRow(**d)


def rq():
    return Quote(41, 200_000_000, 200_002_000, NOW)     # 2000.00 / 2000.02


def held(side=Side.SELL, exit_at=NOW + 600_000):
    return PositionView(41, side, 2, 2000.0, END_MS - 300_000, exit_at, None)


def rdecide(f, p=None, approx=True, **kw):
    return decide(f, rq(), p, SPEC1, rset(**kw), NOW, END_MS, approx, [10.0] * 12)


def test_roles_read_the_role_z_not_the_legacy_fields():
    i = rdecide(rfeat(zd=3.0, zc=0.5))
    assert (i.kind, i.side, i.reason, i.z) == (IntentKind.ENTER, Side.BUY, "enter", 3.0)
    assert signal_side(rfeat(zd=2.5), rset())[1] == "no_signal"       # abs(z) > entry_z, strictly
    assert signal_side(rfeat(zd=NAN), rset())[1] == "nan_z"


@pytest.mark.parametrize("zc,mode,ok", [(0.5, "sign", True), (-0.5, "sign", False), (NAN, "sign", False),
                                         (0.0, "sign", False), (-0.5, "off", True)])
def test_confirm_sign_rule(zc, mode, ok):
    side, why = signal_side(rfeat(zd=3.0, zc=zc), rset(confirm_mode=mode))
    assert (side is Side.BUY) is ok and (why == "signal" if ok else why == "confirm")


def test_filter_role():
    s = rset(filter_signal="vol_regime_shift", filter_z=2.0)
    assert signal_side(rfeat(z_filter=2.1), s) == (None, "filter")
    assert signal_side(rfeat(z_filter=2.0), s)[0] is Side.BUY
    assert signal_side(rfeat(z_filter=NAN), s)[0] is Side.BUY        # research: a NaN filter does not block


def test_size_roles():
    assert size_mult(rfeat(), rset()) == 1.0                          # size = "off"
    assert size_mult(rfeat(z_size=2.5), rset(size_signal="momentum_15m")) == 0.5
    assert size_mult(rfeat(z_size=NAN), rset(size_signal="momentum_15m")) == 1.0
    assert size_mult(rfeat(events_z=2.5), rset(size_signal="events_z")) == 0.5


def test_parkinson_stop():
    sp = SPEC1
    assert stop_distance(rq(), sp, rset(), None, 1e-4) == round(4 * 1e-4 * 2000.01 * 100_000)
    assert stop_distance(rq(), sp, rset(), None, None) == round(60e-4 * 2000.01 * 100_000)    # fallback
    assert stop_distance(rq(), sp, rset(), None, 0.0) == round(60e-4 * 2000.01 * 100_000)
    assert stop_distance(rq(), sp, rset(), None, 0.01) == round(200e-4 * 2000.01 * 100_000)   # cap
    assert stop_distance(rq(), sp, rset(), None, 1e-7) == 3 * 2000                             # 3 x spread
    i = rdecide(rfeat(sigma_park=2e-4))
    assert i.stop_rel == round(4 * 2e-4 * 2000.01 * 100_000)


@pytest.mark.parametrize("zd,exit_at,approx,kw,kind,reason", [
    (0.0, NOW + 60_000, True, dict(), IntentKind.NONE, "not_due"),      # no signal, exit not due: hold
    (0.0, NOW, True, dict(), IntentKind.EXIT, "no_signal"),             # due: time exit
    (-3.0, NOW + 60_000, True, dict(), IntentKind.HOLD, "rollover"),    # same side (SELL): rollover at any bar
    (-3.0, NOW, True, dict(), IntentKind.HOLD, "rollover"),
    (3.0, NOW + 60_000, True, dict(), IntentKind.FLIP, "flip"),         # opposite: flip at any bar
    (-3.0, NOW + 60_000, False, dict(), IntentKind.NONE, "not_due"),    # gated signal: no rollover, keep holding
    (-3.0, NOW, False, dict(), IntentKind.EXIT, "approx"),              # gated and due: time exit
    (-3.0, NOW + 60_000, True, dict(rollover_same_side=False), IntentKind.NONE, "not_due"),
    (-3.0, NOW, True, dict(rollover_same_side=False), IntentKind.EXIT, "no_rollover"),
])
def test_multi_bar_hold_decisions(zd, exit_at, approx, kw, kind, reason):
    i = rdecide(rfeat(zd=zd, zc=zd), held(Side.SELL, exit_at), approx, **kw)
    assert (i.kind, i.reason) == (kind, reason)


def test_one_bar_hold_keeps_the_pre_roles_rule_with_factory_signals():
    assert rdecide(rfeat(zd=0.0), held(Side.SELL, NOW + 60_000), hold_bars=1).kind is IntentKind.EXIT


# ---- order manager: entry exit time, rollover, restart recovery --------------------------------------------

def fill(om, clock, pid=7, side=Side.BUY):
    om.on_report(rep("ORDER_FILLED", order_id=11, client_order_id=f"ax5m-XAUUSD-{SLOT}-E", position_id=pid,
                     side=side, filled_volume=200, price=2000.1, ts_ms=clock.now_ms()))


def test_entry_and_rollover_schedule_hold_bars_slots(tmp_path):
    om, b, j, clock = make(tmp_path, hold_bars=15)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill(om, clock)
    pv = om.position_view(41)
    assert pv.exit_at_ms == (SLOT + 15 * 300 + 2) * 1000
    assert j.position_exit(7)["exit_at_ms"] == pv.exit_at_ms
    clock.advance(4 * 300)                                   # a same-side signal 4 slots later: exit 15 slots on
    om.handle(intent(IntentKind.HOLD), SPEC, quote(), clock.now_ms())
    assert om.position_view(41).exit_at_ms == (SLOT + 19 * 300 + 2) * 1000 == j.position_exit(7)["exit_at_ms"]
    clock.advance(14 * 300 + 5)                              # not yet due: the backstop timer must not fire
    assert om.state_of(41) is State.OPEN and not b.of("close")
    clock.advance(300 + 10)
    assert b.of("close") == [("close", 7, 200)]


def restart(j, clock, positions, **settings):
    """A new OrderManager on the same journal (the bot after a crash / restart), DEMO reconcile of positions."""
    b = StubBroker()
    b.recon = (positions, [])
    om = OrderManager(b, j, clock, Settings(**settings), RunMode.DEMO, ExecMode.TAKER)
    om.startup_reconcile({41: SPEC})
    return om, b


def test_restart_recovers_the_scheduled_exit_from_the_journal(tmp_path):
    om, b, j, clock = make(tmp_path, hold_bars=15)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill(om, clock)
    clock.advance(4 * 300)
    om.handle(intent(IntentKind.HOLD), SPEC, quote(), clock.now_ms())
    due = (SLOT + 19 * 300 + 2) * 1000
    clock.advance(600)                                      # crash; restart 2 slots later
    om2, b2 = restart(j, clock, [BrokerPosition(7, 41, Side.BUY, 200, 2000.1, LABEL, (SLOT + 2) * 1000)],
                      hold_bars=15)
    assert om2.state_of(41) is State.OPEN and om2.position_view(41).exit_at_ms == due and not b2.of("close")
    assert om2._syms[41].signal_id == "sig1"
    det = j.db.execute("SELECT detail FROM transitions WHERE detail LIKE 'adopted%' ORDER BY id DESC").fetchone()[0]
    assert "from the journal" in det
    clock.advance((due - clock.now_ms()) / 1000 + 9)        # the strategy decides first; the backstop is at +10 s
    assert not b2.of("close")
    clock.advance(2)
    assert b2.of("close") == [("close", 7, 200)]


def test_restart_without_a_journalled_exit_holds_from_the_open(tmp_path):
    om, b, j, clock = make(tmp_path, hold_bars=15)
    clock.advance(300)
    om2, b2 = restart(j, clock, [BrokerPosition(9, 41, Side.SELL, 100, 2000.0, LABEL, (SLOT + 3) * 1000)],
                      hold_bars=15)
    assert om2.position_view(41).exit_at_ms == (SLOT + 15 * 300 + 2) * 1000 == j.position_exit(9)["exit_at_ms"]
    assert not b2.of("close")


def test_restart_past_the_scheduled_exit_closes_at_once(tmp_path):
    om, b, j, clock = make(tmp_path, hold_bars=2)
    clock.advance(3 * 300)
    om2, b2 = restart(j, clock, [BrokerPosition(9, 41, Side.SELL, 100, 2000.0, LABEL, (SLOT + 3) * 1000)],
                      hold_bars=2)
    assert b2.of("close") == [("close", 9, 100)]


def test_one_bar_hold_restart_is_unchanged(tmp_path):
    om, b, j, clock = make(tmp_path)
    j.enable_roles()
    j.record_position_exit(9, symbol_id=41, exit_at_ms=(SLOT + 99 * 300) * 1000)   # ignored with hold_bars = 1
    om2, b2 = restart(j, clock, [BrokerPosition(9, 41, Side.BUY, 200, 2000.5, LABEL, (SLOT + 1) * 1000)])
    assert om2.position_view(41).exit_at_ms == (SLOT + 300 + 2) * 1000


def test_legacy_journal_gets_no_role_schema(tmp_path):
    om, b, j, clock = make(tmp_path)
    tables = [r[0] for r in j.db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    cols = [r[1] for r in j.db.execute("PRAGMA table_info(signals)")]
    assert "position_exits" not in tables and "z_dir" not in cols
    assert [r[0] for r in j.db.execute("SELECT version FROM schema_version ORDER BY version")] == [2, 3]
    (tmp_path / "h").mkdir()
    om3, *_ = make(tmp_path / "h", hold_bars=15)
    assert [r[0] for r in om3.journal.db.execute("SELECT version FROM schema_version ORDER BY version")] == [2, 3, 4]


# ---- the three catalog strategies as test fixtures ------------------------------------------------------------

@pytest.mark.parametrize("name", CATALOG)
def test_catalog_strategy_fixture_loads_and_matches_its_card(make_env, name, capsys):
    card = json.loads((config.ROOT.parent / "research" / "archive" / "strategy_catalog" / name / "card.json").read_text())
    sp = card["strategy"]
    path = FIXTURES / f"strategy_{name}.toml"
    s = config.load(make_env(), path)
    r = roles.resolve(s)
    assert s.instance_timeframe == sp["timeframe"] == "1m" and s.data_source == "questdb_binance"
    assert (r.direction, r.confirm) == (sp["roles"]["direction"]["name"], sp["roles"]["confirm"]["name"])
    assert r.confirm_mode == sp["confirm_rule"] == "sign"
    assert (r.hold_bars, r.zwindow, r.min_periods) == (sp["hold_bars"], sp["zwindow"], sp["zmin_periods"])
    assert (s.entry_z, s.stop_k, r.size) == (sp["entry_z"], sp["stop_k"], "off") and "size" not in sp["roles"]
    names = dict((h["key"], h["name"]) for h in card["hypotheses"])
    assert list(r.journal) == [names[k] for k in sp["journal"]]
    assert all(roles.signal_def(k, TF_1M).kind == "unavailable" for k in r.journal)
    assert r.stop_sigma == "parkinson" and r.history_bars(TF_1M) == 120
    sym = card["symbol"]
    assert s.binance_map() == dict(((sym[:3] + "USD", sym),))
    from autotrade.__main__ import main
    with pytest.raises(SystemExit) as e:
        main(["--env", str(make_env()), "--config", str(path), "check"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and f"direction {r.direction}; confirm {r.confirm} (sign)" in out
    assert "hold 15 bar(s)" in out and "journal-only:" in out


def test_config_load_turns_role_errors_into_config_errors(make_env, make_toml):
    with pytest.raises(ConfigError, match="strategy.direction"):
        config.load(make_env(), make_toml('[strategy]\ndirection = "reversal_1m"\n'))   # default instance is 5m
    with pytest.raises(ConfigError, match="unknown settings: journal_x"):
        config.load(make_env(), make_toml('[strategy]\njournal_x = 1\n'))

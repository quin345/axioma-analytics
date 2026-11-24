"""[strategy] take_profit_k: optional broker-side take-profit at take_profit_k x the protective stop distance.

Off by default (absent or 0): the order, the journal and every exit are exactly the pre-take-profit bot's."""
import dataclasses
import tomllib
from pathlib import Path

import pytest
from twisted.internet import defer

from autotrade.config import ConfigError, Settings, load
from autotrade.execution import (DemoBroker, State, min_tp_rel, take_profit_rel)
from autotrade.types import ExecMode, IntentKind, Side

from helpers_exec import LABEL, SLOT, SPEC, StubBroker, intent, make, quote, rep
from shipped import SHIPPED_DIR

COID = f"ax5m-XAUUSD-{SLOT}-E"
REPO = Path(__file__).resolve().parents[2]


def trades(j):
    return [r[0] for r in j.db.execute("SELECT reason FROM trades ORDER BY id")]


def fill_entry(om, clock, price=2000.1, pid=7, oid=11):
    om.on_report(rep("ORDER_ACCEPTED", order_id=oid, client_order_id=COID))
    om.on_report(rep("ORDER_FILLED", order_id=oid, client_order_id=COID, position_id=pid, side=Side.BUY,
                     filled_volume=200, price=price, ts_ms=clock.now_ms()))


# --- config validation ------------------------------------------------------------------------------

def test_absent_is_off(make_env, make_toml):
    s = load(make_env(), make_toml("[strategy]\nentry_z = 1.0\n"))
    assert s.take_profit_k == 0 and Settings().take_profit_k == 0


@pytest.mark.parametrize("text,want", [
    ("take_profit_k = 0", 0), ("take_profit_k = 0.0", 0.0), ("take_profit_k = 0.5", 0.5),
    ("take_profit_k = 1.5", 1.5), ("take_profit_k = 2", 2), ("take_profit_k = 10", 10), ("take_profit_k = 10.0", 10.0),
])
def test_valid_values(make_env, make_toml, text, want):
    assert load(make_env(), make_toml(f"[strategy]\n{text}\n")).take_profit_k == want


@pytest.mark.parametrize("value", ["0.49", "0.1", "10.01", "11", "-1", "-0.5"])
def test_out_of_range_refused(make_env, make_toml, value):
    with pytest.raises(ConfigError, match=r"strategy\.take_profit_k must be 0 \(off\) or between 0\.5 and 10"):
        load(make_env(), make_toml(f"[strategy]\ntake_profit_k = {value}\n"))


@pytest.mark.parametrize("value", ['"2"', "true", "false", "nan", "inf", "-inf", "[2]"])
def test_non_number_refused(make_env, make_toml, value):
    with pytest.raises(ConfigError, match=r"strategy\.take_profit_k must be a number"):
        load(make_env(), make_toml(f"[strategy]\ntake_profit_k = {value}\n"))


def test_no_tracked_config_enables_it():
    """No shipped config fixture or strategy artifact sets the key: every existing bot keeps take_profit_k = 0."""
    paths = sorted(SHIPPED_DIR.glob("*.toml")) + sorted((REPO / "research" / "strategy_catalog").glob("*/strategy.toml"))
    assert paths
    for p in paths:
        data = tomllib.loads(p.read_text())
        assert "take_profit_k" not in data and "take_profit_k" not in data.get("strategy", {}), p


# --- order fields -----------------------------------------------------------------------------------

def test_take_profit_rel_arithmetic():
    ref = 200_010_000                                  # 2000.10; SPEC has 2 decimals (tick 1000), slDistance 10
    assert take_profit_rel(SPEC, 50_000, 0, ref) is None
    assert take_profit_rel(SPEC, 50_000, 0.0, ref) is None
    assert take_profit_rel(SPEC, None, 2.0, ref) is None
    assert take_profit_rel(SPEC, 50_000, 2.0, ref) == 100_000           # k x stop_rel
    assert take_profit_rel(SPEC, 50_000, 0.5, ref) == 25_000
    assert take_profit_rel(SPEC, 50_000, 10, ref) == 500_000
    assert take_profit_rel(SPEC, 50_000, 0.75, ref) == 38_000           # 37 500 rounded up to whole ticks
    assert min_tp_rel(SPEC, ref) == 0                                    # no tpDistance from the broker: no floor


def test_take_profit_never_below_broker_minimum():
    ref = 200_010_000
    spec = dataclasses.replace(SPEC, tp_distance=200)                    # 200 points = 2.00 = 200 000 price ints
    assert min_tp_rel(spec, ref) == 200_000
    assert take_profit_rel(spec, 50_000, 0.5, ref) == 200_000           # 25 000 lifted to the minimum
    assert take_profit_rel(spec, 50_000, 2.0, ref) == 200_000
    assert take_profit_rel(spec, 50_000, 6.0, ref) == 300_000           # above the minimum: k x stop_rel
    pct = dataclasses.replace(SPEC, tp_distance=5, distance_set_in="PERCENTAGE")
    assert min_tp_rel(pct, ref) == 100_005                               # same reading as min_stop_rel
    assert take_profit_rel(pct, 50_000, 0.5, ref) == 101_000


def test_order_without_take_profit_is_unchanged(tmp_path):
    om, b, j, clock = make(tmp_path)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    call = b.of("place")[0][1]
    assert call["stop"] == 50000 and "tp" not in call                   # take_profit_rel never passed


@pytest.mark.parametrize("k,want", [(0.5, 25_000), (2.0, 100_000), (3, 150_000)])
def test_order_carries_k_times_stop(tmp_path, k, want):
    om, b, j, clock = make(tmp_path, take_profit_k=k)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    call = b.of("place")[0][1]
    assert call["stop"] == 50000 and call["tp"] == want


def test_order_take_profit_floored_at_broker_minimum(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=0.5)
    spec = dataclasses.replace(SPEC, tp_distance=100)                    # minimum 100 000 > 0.5 x 50 000
    om.handle(intent(), spec, quote(), clock.now_ms())
    assert b.of("place")[0][1]["tp"] == 100_000


def test_exit_orders_never_carry_a_take_profit(tmp_path):
    om, b, j, clock = make(tmp_path, broker=StubBroker("NETTED"), take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    om.handle(intent(IntentKind.EXIT), SPEC, quote(), clock.now_ms())
    exit_call = b.of("place")[-1][1]
    assert exit_call["coid"].endswith("-X") and exit_call["stop"] is None and "tp" not in exit_call


class _Session:
    verified_demo, account_id = True, 123
    trader_info = {"account_type": "HEDGED", "money_digits": 2}

    def __init__(self):
        self.sent = []

    def send(self, msg):
        self.sent.append(msg)
        return defer.succeed(msg)


def test_demo_broker_sets_relative_take_profit_only_when_given():
    s = _Session()
    br = DemoBroker(s)
    br.place_entry(SPEC, Side.BUY, 200, ExecMode.TAKER, None, None, 50000, "c1", LABEL, "x")
    br.place_entry(SPEC, Side.BUY, 200, ExecMode.TAKER, None, None, 50000, "c2", LABEL, "x", take_profit_rel=100000)
    off, on = s.sent
    assert off.relativeStopLoss == 50000 and not off.HasField("relativeTakeProfit")
    assert on.relativeStopLoss == 50000 and on.relativeTakeProfit == 100000


# --- journalling of a broker-side close -------------------------------------------------------------

def _tp_close(om, clock, pid=7):
    om.on_report(rep("ORDER_FILLED", order_id=88, position_id=pid, side=Side.SELL, filled_volume=200,
                     price=2001.1, gross_profit=2000, commission=-2, swap=0, money_digits=2,
                     order_type="STOP_LOSS_TAKE_PROFIT", ts_ms=clock.now_ms()))


def test_broker_close_with_take_profit_is_journalled_broker_close(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    _tp_close(om, clock)
    assert om.state_of(41) is State.IDLE and trades(j) == ["broker_close"]
    detail = j.db.execute("SELECT detail FROM transitions WHERE to_state='EXIT_PENDING'").fetchone()[0]
    assert detail.startswith("closed by server (broker_close)") and "order_type=STOP_LOSS_TAKE_PROFIT" in detail
    assert "px=2001.1" in detail and "entry=2000.1" in detail


def test_broker_close_without_take_profit_is_still_stop(tmp_path):
    om, b, j, clock = make(tmp_path)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    _tp_close(om, clock)
    assert trades(j) == ["stop"]
    detail = j.db.execute("SELECT detail FROM transitions WHERE to_state='EXIT_PENDING'").fetchone()[0]
    assert detail == "closed by server (stop)"


def test_vanished_position_with_take_profit_is_broker_close(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    b.recon = ([], [])
    om.sweep()
    assert om.state_of(41) is State.IDLE and trades(j) == ["broker_close"]


# --- time exit / flip after the take-profit ---------------------------------------------------------

def test_time_exit_after_take_profit_sends_no_second_close(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    _tp_close(om, clock)
    assert om.state_of(41) is State.IDLE and om.position_view(41) is None
    clock.advance(300 + 10 + 60)                     # past exit_at and the order manager's backstop
    om.handle(intent(IntentKind.EXIT, reason="time"), SPEC, quote(), clock.now_ms())   # a late strategy exit too
    assert b.of("close") == [] and len(b.of("place")) == 1 and om.state_of(41) is State.IDLE
    assert trades(j) == ["broker_close"]


def test_netted_time_exit_after_take_profit_sends_no_second_close(tmp_path):
    om, b, j, clock = make(tmp_path, broker=StubBroker("NETTED"), take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    _tp_close(om, clock)
    clock.advance(400)
    om.handle(intent(IntentKind.EXIT, reason="time"), SPEC, quote(), clock.now_ms())
    assert len(b.of("place")) == 1 and b.of("close") == []         # no opposite (closing) order either


def test_flip_after_take_profit_is_a_plain_entry(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    _tp_close(om, clock)
    clock.advance(300)
    om.handle(intent(IntentKind.FLIP, side=Side.SELL, sid="sig2"), SPEC, quote(), clock.now_ms())
    assert b.of("close") == []                                       # nothing to close
    places = b.of("place")
    assert len(places) == 2 and places[1][1]["side"] is Side.SELL and places[1][1]["tp"] == 100_000
    assert om.state_of(41) is State.PENDING_NEW


def test_time_exit_still_works_with_take_profit(tmp_path):
    om, b, j, clock = make(tmp_path, take_profit_k=2.0)
    om.handle(intent(), SPEC, quote(), clock.now_ms())
    fill_entry(om, clock)
    clock.advance(310)                                               # take-profit not hit: backstop time exit
    assert b.of("close") == [("close", 7, 200)]
    om.on_report(rep("ORDER_FILLED", order_id=12, position_id=7, side=Side.SELL, filled_volume=200, price=2000.5,
                     gross_profit=80, commission=-2, swap=0, money_digits=2, ts_ms=clock.now_ms()))
    assert om.state_of(41) is State.IDLE and trades(j) == ["time"]


# --- dry run (SimBroker) ----------------------------------------------------------------------------

def _sim(tmp_path, **settings):
    from autotrade.clock import TestClock
    from autotrade.execution import OrderManager
    from autotrade.journal import Journal
    from autotrade.simbroker import SimBroker
    from autotrade.types import RunMode
    clock = TestClock((SLOT + 2) * 1000)
    sim = SimBroker(clock)
    j = Journal(tmp_path / "s.db", tmp_path / "s.jsonl")
    j.start_run(RunMode.DRY_RUN)
    om = OrderManager(sim, j, clock, Settings(**settings), RunMode.DRY_RUN, ExecMode.TAKER)
    sim.listener = om.on_report
    return om, sim, j, clock


@pytest.mark.parametrize("k,closed", [(0, False), (2.0, True)])
def test_sim_take_profit(tmp_path, k, closed):
    om, sim, j, clock = _sim(tmp_path, take_profit_k=k)
    q = quote(bid=200000000, ask=200010000, ts=clock.now_ms())
    om.on_quote(q)
    sim.on_quote(q)
    om.handle(intent(stop=50000), SPEC, q, clock.now_ms())          # BUY at 2000.10: stop 1999.60, tp 2001.10
    assert om.state_of(41) is State.OPEN
    q2 = quote(bid=200110000, ask=200120000, ts=clock.now_ms())      # bid reaches the take-profit
    om.on_quote(q2)
    sim.on_quote(q2)
    assert (om.state_of(41) is State.IDLE) is closed
    assert trades(j) == (["broker_close"] if closed else [])



def test_run_record_unchanged_when_off():
    import json
    from autotrade.journal import settings_to_json
    assert "take_profit_k" not in json.loads(settings_to_json(Settings()))
    assert "take_profit_k" not in json.loads(settings_to_json(Settings(take_profit_k=0)))
    assert json.loads(settings_to_json(Settings(take_profit_k=1.5)))["take_profit_k"] == 1.5

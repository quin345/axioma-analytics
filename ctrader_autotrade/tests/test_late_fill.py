"""Late fills, multiple own positions at reconcile, and the periodic sweep (DESIGN.md section 3, "Late fills").

Reproduces the 2026-11-20 ax1m BTCUSD incident: after a flip's close filled, cTrader cancelled the closed
position's protective STOP_LOSS_TAKE_PROFIT order; that cancel (own label, old positionId, the stop order's
id) was taken for the new flip entry's cancel (label-only routing), the symbol went IDLE and the entry's real
ORDER_FILLED a second later was "ignored": an untracked open position.
"""
import pytest

from autotrade.execution import BrokerOrder, BrokerPosition, State, to_exec_report
from autotrade.types import IntentKind, Side

from helpers_exec import LABEL, SLOT, SPEC, SPEC2, intent, make, quote, rep

COID = f"ax5m-XAUUSD-{SLOT}-E"


def now(clock):
    return clock.now_ms()


def kinds(j):
    return [r[0] for r in j.db.execute("SELECT kind FROM risk_events ORDER BY id")]


def risk(j, kind):
    return [r[0] for r in j.db.execute("SELECT detail FROM risk_events WHERE kind=? ORDER BY id", (kind,))]


def trades(j):
    return j.db.execute("SELECT reason, position_id, volume, entry_price, exit_price, pnl_net FROM trades "
                        "ORDER BY id").fetchall()


def enter(om, clock, side=Side.BUY, sid="sig1"):
    om.handle(intent(side=side, sid=sid), SPEC, quote(), now(clock))


def fill(om, coid, oid, pid, side=Side.BUY, vol=200, price=2000.0, **kw):
    om.on_report(rep("ORDER_FILLED", client_order_id=coid, order_id=oid, position_id=pid, side=side,
                     filled_volume=vol, price=price, commission=-2, money_digits=2, **kw))


def close_fill(om, pid, side=Side.SELL, vol=200, price=2001.0, gross=200, **kw):
    om.on_report(rep("ORDER_FILLED", position_id=pid, side=side, filled_volume=vol, price=price,
                     gross_profit=gross, commission=-2, swap=0, money_digits=2, **kw))


# --- the incident sequence ------------------------------------------------------------------------

@pytest.mark.parametrize("order_type", ["STOP_LOSS_TAKE_PROFIT", None])
def test_flip_stop_order_cancel_is_not_the_new_entrys_cancel(tmp_path, order_type):
    """Exact 17:19 / 17:28 sequence: close fill -> flip entry sent -> ORDER_CANCELLED of the old position's
    stop order -> ORDER_FILLED of the flip entry. With or without the orderType on the report."""
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    assert om.state_of(41) is State.OPEN
    clock.advance(300)
    om.handle(intent(IntentKind.FLIP, side=Side.SELL, sid="sig2"), SPEC, quote(), now(clock))
    assert om.state_of(41) is State.EXIT_PENDING
    close_fill(om, 7)                                  # flip close fills -> trade, flip entry sent at once
    new = f"ax5m-XAUUSD-{SLOT + 300}-E"
    assert om.state_of(41) is State.PENDING_NEW and b.of("place")[-1][1]["coid"] == new
    # cTrader cancels position 7's protective stop (order 12, created with the entry): own label, no
    # clientOrderId of the new entry, positionId of the CLOSED position
    om.on_report(rep("ORDER_CANCELLED", order_id=12, position_id=7, order_type=order_type))
    assert om.state_of(41) is State.PENDING_NEW
    fill(om, new, 21, 8, side=Side.SELL)
    om.on_report(rep("ORDER_ACCEPTED", client_order_id=new, order_id=21, position_id=8))
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 8
    assert om.position_view(41).side is Side.SELL
    # the new entry's order row carries its own order id, not the stop order's
    assert j.db.execute("SELECT order_id, status FROM orders WHERE client_order_id=?", (new,)).fetchone() == \
        (21, "ORDER_FILLED")
    assert "late_fill" not in kinds(j)


def test_protective_cancel_while_exit_in_flight_does_not_fail_the_exit(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    om.handle(intent(IntentKind.EXIT), SPEC, quote(), now(clock))
    om.on_report(rep("ORDER_CANCELLED", order_id=12, position_id=7, order_type="STOP_LOSS_TAKE_PROFIT"))
    assert om.state_of(41) is State.EXIT_PENDING and "order_reject" not in kinds(j)
    close_fill(om, 7)
    assert om.state_of(41) is State.IDLE and len(trades(j)) == 1


def test_untracked_stop_fill_does_not_close_the_tracked_position(tmp_path):
    """17:35: the orphan's stop fill (positionId 99) was matched by label to the tracked position 7 and
    closed it in the books while 7 stayed open. Now: 7 stays tracked, the close is its own trade."""
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    close_fill(om, 99, order_id=55, price=1990.0, gross=-2000, close_entry_price=2010.0,
               order_type="STOP_LOSS_TAKE_PROFIT")
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 7
    (reason, pid, vol, ep, xp, net), = trades(j)
    assert (reason, pid, vol, ep, xp) == ("untracked", 99, 200, 2010.0, 1990.0)
    assert net == pytest.approx(-20.02)
    assert "untracked_close" in kinds(j)


# --- late fills -------------------------------------------------------------------------------------

def test_cancelled_then_filled_resumes_the_entry(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    assert om.state_of(41) is State.IDLE
    fill(om, COID, 11, 7)
    assert om.state_of(41) is State.OPEN
    pv = om.position_view(41)
    assert pv.position_id == 7 and pv.volume == 200 and pv.exit_at_ms == (SLOT + 302) * 1000
    assert any("entry resumed" in d for d in risk(j, "late_fill"))
    assert j.db.execute("SELECT COUNT(*) FROM fills WHERE client_order_id=?", (COID,)).fetchone()[0] == 1
    clock.advance(310)                                    # time exit of the entry's own slot
    assert b.of("close") == [("close", 7, 200)]
    close_fill(om, 7)
    assert om.state_of(41) is State.IDLE and trades(j)[0][0] == "time"


def test_filled_after_reply_timeout_and_order_lost(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    clock.advance(5)                                      # no reply -> reconcile finds nothing -> IDLE
    assert om.state_of(41) is State.IDLE and "order_lost" in kinds(j)
    fill(om, COID, 11, 7)
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 7
    assert len(b.of("place")) == 1                         # never resent


def test_late_fill_after_flatten_exits_at_once(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    om.flatten_all("kill")
    fill(om, COID, 11, 7)
    assert om.state_of(41) is State.EXIT_PENDING and b.of("close") == [("close", 7, 200)]
    close_fill(om, 7)
    assert trades(j)[0][0] == "kill"


def test_late_fill_while_symbol_busy_is_closed_as_orphan(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    clock.advance(300)
    enter(om, clock, sid="sig2")                          # next slot: a new entry is in flight
    new = b.of("place")[-1][1]["coid"]
    assert om.state_of(41) is State.PENDING_NEW
    fill(om, COID, 11, 7)                                 # the OLD entry fills now
    assert om.state_of(41) is State.PENDING_NEW            # the new entry is untouched
    assert b.of("close") == [("close", 7, 200)] and om.orphans() == [(41, 7, 200, "late_fill")]
    close_fill(om, 7, price=1999.0, gross=-200)
    assert om.orphans() == []
    (reason, pid, vol, ep, xp, net), = trades(j)
    assert (reason, pid, vol, ep, xp) == ("late_fill", 7, 200, 2000.0, 1999.0)
    assert net == pytest.approx(-2.04)                    # gross -2.00, entry -0.02, close -0.02
    fill(om, new, 21, 8)
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 8


def test_orphan_close_retried_until_filled(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    clock.advance(300)
    enter(om, clock, sid="sig2")
    fill(om, COID, 11, 7)
    om.on_report(rep("ORDER_ERROR", label=None, symbol_id=None, position_id=7, error_code="MARKET_CLOSED"))
    assert om.state_of(41) is State.PENDING_NEW            # the error is the orphan's, not the entry's
    assert "orphan_close_failed" in kinds(j)
    clock.advance(5)
    assert len(b.of("close")) == 2


def test_late_partial_then_filled_adds_to_the_resumed_position(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    om.on_report(rep("ORDER_PARTIAL_FILL", client_order_id=COID, order_id=11, position_id=7, side=Side.BUY,
                     filled_volume=100, price=2000.0))
    assert om.position_view(41).volume == 100
    fill(om, COID, 11, 7, vol=100)
    assert om.state_of(41) is State.OPEN and om.position_view(41).volume == 200


def test_late_entry_volume_while_exit_in_flight_closes_the_rest(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    om.on_report(rep("ORDER_PARTIAL_FILL", client_order_id=COID, order_id=11, position_id=7, side=Side.BUY,
                     filled_volume=100, price=2000.0))
    om.on_report(rep("ORDER_CANCELLED", client_order_id=COID, order_id=11))
    om.handle(intent(IntentKind.EXIT), SPEC, quote(), now(clock))
    assert b.of("close") == [("close", 7, 100)]
    fill(om, COID, 11, 7, vol=100)                        # the rest of the entry fills after the cancel
    assert om.state_of(41) is State.EXIT_PENDING
    close_fill(om, 7, vol=100)
    assert om.state_of(41) is State.EXIT_PENDING and b.of("close")[-1] == ("close", 7, 100)
    close_fill(om, 7, vol=100)
    assert om.state_of(41) is State.IDLE
    assert trades(j)[0][2] == 200


def test_foreign_and_unlabelled_fills_still_ignored(tmp_path):
    om, b, j, clock = make(tmp_path)
    fill(om, "other-XAUUSD-1-E", 5, 3, label="manual")
    fill(om, None, 6, 4, label=None)
    assert not b.calls and not trades(j) and om.orphans() == []


# --- reconcile with more than one own position -----------------------------------------------------

def test_reconcile_adopts_one_and_closes_extra_positions(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    t = now(clock)
    b.recon = ([BrokerPosition(5, 41, Side.SELL, 200, 1990.0, LABEL, t - 600_000),   # an earlier orphan
                BrokerPosition(9, 41, Side.BUY, 200, 2000.5, LABEL, t + 100),         # this entry's fill
                BrokerPosition(6, 41, Side.BUY, 100, 1980.0, "someone-else", t)], [])
    clock.advance(5)
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 9
    assert b.of("close") == [("close", 5, 200)]
    assert len(risk(j, "untracked_position")) == 1
    close_fill(om, 5, side=Side.BUY, price=1995.0, gross=-1000)
    assert trades(j)[0][:2] == ("untracked", 5) and om.state_of(41) is State.OPEN


def test_reconcile_exit_pending_closes_extras(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    om.handle(intent(IntentKind.EXIT), SPEC, quote(), now(clock))
    b.recon = ([BrokerPosition(7, 41, Side.BUY, 200, 2000.0, LABEL, 1),
                BrokerPosition(8, 41, Side.BUY, 200, 2000.0, LABEL, 1)], [])
    clock.advance(5)
    assert ("close", 8, 200) in b.of("close") and om.orphans() == [(41, 8, 200, "untracked")]


def test_startup_extra_position_closed_with_trade_row(tmp_path):
    om, b, j, clock = make(tmp_path)
    opened = (SLOT + 1) * 1000
    b.recon = ([BrokerPosition(9, 41, Side.BUY, 200, 2000.5, LABEL, opened),
                BrokerPosition(10, 41, Side.BUY, 200, 2001.5, LABEL, opened)],
               [BrokerOrder(70, 41, Side.SELL, 200, None, LABEL, "STOP_LOSS_TAKE_PROFIT", position_id=9)])
    om.startup_reconcile({41: SPEC})
    assert om.state_of(41) is State.OPEN and b.of("close") == [("close", 10, 200)]
    assert not b.of("cancel")                               # an adopted position's broker stop is kept
    assert "startup_extra_position" in kinds(j)
    close_fill(om, 10, price=2002.5)
    assert trades(j)[0][:2] == ("untracked", 10)


# --- periodic sweep ---------------------------------------------------------------------------------

def test_sweep_closes_untracked_position_and_cancels_untracked_order(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    t = now(clock)
    b.recon = ([BrokerPosition(7, 41, Side.BUY, 200, 2000.0, LABEL, t),                 # tracked
                BrokerPosition(99, 41, Side.SELL, 200, 2001.0, LABEL, t - 60_000),      # orphan
                BrokerPosition(98, 42, Side.BUY, 2, 50.0, LABEL, t - 1000),              # too young
                BrokerPosition(97, 42, Side.BUY, 2, 50.0, "ax1m", t - 60_000)],          # another instance
               [BrokerOrder(70, 41, Side.SELL, 200, None, LABEL, "STOP_LOSS_TAKE_PROFIT", position_id=7),
                BrokerOrder(71, 42, Side.BUY, 2, "ax5m-BTCUSD-1-E", LABEL, "LIMIT"),
                BrokerOrder(72, 42, Side.BUY, 2, "ax1m-BTCUSD-1-E", "ax1m", "LIMIT")])
    om.sweep()
    assert b.of("close") == [("close", 99, 200)] and b.of("cancel") == [("cancel", 71)]
    assert len(risk(j, "untracked_position")) == 1 and len(risk(j, "untracked_order")) == 1
    assert om.state_of(41) is State.OPEN and om.position_view(41).position_id == 7
    close_fill(om, 99, side=Side.BUY, price=2000.0, gross=200)
    assert trades(j)[0][:2] == ("untracked", 99)


def test_sweep_skips_symbols_in_flight(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)                                       # PENDING_NEW
    b.recon = ([BrokerPosition(99, 41, Side.BUY, 200, 2000.0, LABEL, 1)],
               [BrokerOrder(71, 41, Side.BUY, 200, "ax5m-XAUUSD-1-E", LABEL, "LIMIT")])
    om.sweep()
    assert not b.of("close") and not b.of("cancel") and "untracked_position" not in kinds(j)


def test_sweep_skips_symbol_that_moved_during_the_request(tmp_path):
    from twisted.internet import defer
    om, b, j, clock = make(tmp_path)
    pending = defer.Deferred()
    b.reconcile = lambda: pending
    om.sweep()
    enter(om, clock)                                       # an entry is sent while the request is out
    fill(om, COID, 11, 99)
    pending.callback(([BrokerPosition(98, 41, Side.BUY, 200, 2000.0, LABEL, 1)], []))
    assert not b.of("close")


def test_sweep_settles_a_vanished_position(tmp_path):
    om, b, j, clock = make(tmp_path)
    enter(om, clock)
    fill(om, COID, 11, 7)
    b.recon = ([], [])
    om.sweep()
    assert om.state_of(41) is State.IDLE and "position_vanished" in kinds(j)
    assert trades(j)[0][0] == "stop"


# --- normaliser and config ---------------------------------------------------------------------------

def test_to_exec_report_order_type_and_close_entry_price():
    from ctrader_open_api.messages import OpenApiMessages_pb2 as m
    from ctrader_open_api.messages import OpenApiModelMessages_pb2 as mm
    ev = m.ProtoOAExecutionEvent()
    ev.ctidTraderAccountId = 123
    ev.executionType = mm.ORDER_CANCELLED
    ev.order.orderId = 12
    ev.order.orderType = mm.STOP_LOSS_TAKE_PROFIT
    ev.order.orderStatus = mm.ORDER_STATUS_CANCELLED
    ev.order.positionId = 7
    ev.order.tradeData.symbolId = 41
    ev.order.tradeData.volume = 200
    ev.order.tradeData.tradeSide = mm.SELL
    ev.order.tradeData.label = LABEL
    r = to_exec_report(ev)
    assert r.order_type == "STOP_LOSS_TAKE_PROFIT" and r.position_id == 7 and r.client_order_id is None
    ev2 = m.ProtoOAExecutionEvent()
    ev2.ctidTraderAccountId = 123
    ev2.executionType = mm.ORDER_FILLED
    ev2.deal.dealId, ev2.deal.orderId, ev2.deal.positionId = 1, 12, 7
    ev2.deal.volume = ev2.deal.filledVolume = 200
    ev2.deal.symbolId, ev2.deal.executionPrice, ev2.deal.executionTimestamp = 41, 1990.0, 5
    ev2.deal.tradeSide, ev2.deal.dealStatus = mm.SELL, mm.FILLED
    ev2.deal.closePositionDetail.entryPrice = 2010.0
    ev2.deal.closePositionDetail.grossProfit = -2000
    ev2.deal.closePositionDetail.balance = 1
    ev2.deal.closePositionDetail.closedVolume = 200
    ev2.deal.closePositionDetail.moneyDigits = 2
    assert to_exec_report(ev2).close_entry_price == 2010.0


def test_sweep_interval_validation():
    from autotrade.config import ConfigError, Settings, validate
    validate(Settings(sweep_interval_s=0))
    validate(Settings(sweep_interval_s=300))
    with pytest.raises(ConfigError):
        validate(Settings(sweep_interval_s=5))

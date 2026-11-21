"""Execution-quality journal: additive migration, recording from real protobuf events, the daily section."""
import sqlite3
from datetime import datetime, timezone

import pytest

from autotrade import daily
from autotrade import journal as jmod
from autotrade.config import Settings
from autotrade.execution import to_error_report, to_exec_report
from autotrade.journal import Journal
from autotrade.types import RunMode, Side

from helpers_exec import SLOT, SPEC, intent, make, quote

COID = f"ax5m-XAUUSD-{SLOT}-E"
T0 = (SLOT + 2) * 1000


def exec_event(et, *, order_id=11, position_id=7, coid=COID, side="BUY", volume=200, price=0.0, deal=None,
               order_status="ORDER_STATUS_ACCEPTED", broker_ts=0, create_ts=0, update_ts=0, error=None, closing=None):
    from ctrader_open_api.messages import OpenApiMessages_pb2 as m
    from ctrader_open_api.messages import OpenApiModelMessages_pb2 as mm
    ev = m.ProtoOAExecutionEvent()
    ev.ctidTraderAccountId = 1
    ev.executionType = getattr(mm, et)
    ev.order.orderId = order_id
    ev.order.clientOrderId = coid
    ev.order.tradeData.symbolId = 41
    ev.order.tradeData.volume = volume
    ev.order.tradeData.tradeSide = getattr(mm, side)
    ev.order.tradeData.label = "ax5m"
    ev.order.tradeData.openTimestamp = create_ts
    ev.order.utcLastUpdateTimestamp = update_ts
    ev.order.orderStatus = getattr(mm, order_status)
    ev.order.orderType = mm.MARKET
    ev.position.positionId = position_id
    ev.position.tradeData.symbolId = 41
    ev.position.tradeData.volume = volume
    ev.position.tradeData.tradeSide = getattr(mm, side)
    if deal:
        ev.deal.dealId = deal["id"]
        ev.deal.orderId = order_id
        ev.deal.positionId = position_id
        ev.deal.volume = volume
        ev.deal.filledVolume = deal["vol"]
        ev.deal.symbolId = 41
        ev.deal.createTimestamp = broker_ts - 5
        ev.deal.executionTimestamp = broker_ts
        ev.deal.executionPrice = price
        ev.deal.tradeSide = getattr(mm, side)
        ev.deal.dealStatus = mm.FILLED
        ev.deal.commission = -2
        if closing:
            ev.deal.closePositionDetail.grossProfit = closing
            ev.deal.closePositionDetail.commission = -2
            ev.deal.closePositionDetail.swap = 0
            ev.deal.closePositionDetail.moneyDigits = 2
    if error:
        ev.errorCode = error
    return ev


def run_trade(tmp_path):
    om, b, j, clock = make(tmp_path)
    om.on_quote(quote(ts=T0 - 40))
    om.handle(intent(), SPEC, quote(bid=200000000, ask=200010000, ts=T0 - 40), T0)
    clock.advance(0.2)
    om.on_execution_event(exec_event("ORDER_ACCEPTED", broker_ts=0, create_ts=T0 - 900, update_ts=T0 - 800))
    clock.advance(0.1)
    om.on_quote(quote(bid=200005000, ask=200015000, ts=T0 + 250))
    om.on_execution_event(exec_event("ORDER_PARTIAL_FILL", price=2000.15, deal={"id": 91, "vol": 120},
                                     broker_ts=T0 - 500, order_status="ORDER_STATUS_ACCEPTED"))
    clock.advance(0.1)
    om.on_execution_event(exec_event("ORDER_FILLED", price=2000.25, deal={"id": 92, "vol": 80},
                                     broker_ts=T0 - 400, order_status="ORDER_STATUS_FILLED"))
    om.on_quote(quote(bid=200100000, ask=200110000, ts=T0 + 400))
    clock.advance(315)
    om.on_execution_event(exec_event("ORDER_FILLED", order_id=12, coid=f"ax5m-XAUUSD-{SLOT + 300}-X", side="SELL",
                                     price=2001.0, deal={"id": 93, "vol": 200}, broker_ts=clock.now_ms() - 300,
                                     order_status="ORDER_STATUS_FILLED", closing=150))
    return om, j, clock


def test_migration_of_an_old_schema_copy(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(jmod.SCHEMA)               # the original DDL (SCHEMA is unchanged; columns are added after)
    old.execute("INSERT INTO runs (mode, config_json, started_ms) VALUES ('DEMO', '{\"instance_name\": \"ax1m\"}', 5)")
    old.execute("INSERT INTO orders (client_order_id, run_id, ts_ms, symbol_id, status) VALUES ('o1', 1, 9, 41, 'SENT')")
    old.execute("INSERT INTO fills (run_id, ts_ms, price) VALUES (1, 9, 1.5)")
    old.commit()
    old.close()
    before = {t: [c[1] for c in sqlite3.connect(path).execute(f"PRAGMA table_info({t})")] for t in
              ("runs", "orders", "fills", "trades", "risk_events")}
    for _ in range(2):                           # second open: idempotent
        j = Journal(path, tmp_path / "x.jsonl")
        for t, cols in before.items():           # nothing dropped or renamed
            now = [c[1] for c in j.db.execute(f"PRAGMA table_info({t})")]
            assert now[:len(cols)] == cols
        j.close()
    j = Journal(path, tmp_path / "x.jsonl")
    assert j.db.execute("SELECT status FROM orders").fetchone()[0] == "SENT"
    assert j.db.execute("SELECT price FROM fills").fetchone()[0] == 1.5
    assert [r[0] for r in j.db.execute("SELECT version FROM schema_version ORDER BY version")] == [1, 2, 3]
    assert j.db.execute("SELECT instance FROM v_orders").fetchone()[0] is None     # old run: label unknown
    rid = j.start_run(RunMode.DEMO, Settings(instance_name="ax1m"))
    assert j.db.execute("SELECT instance FROM runs WHERE run_id=?", (rid,)).fetchone()[0] == "ax1m"
    j.record_order("o2", ts_ms=1, send_ms=2, dec_bid=1.0, error_desc="x")
    assert j.db.execute("SELECT instance FROM v_orders WHERE client_order_id='o2'").fetchone()[0] == "ax1m"
    # old code (explicit column lists) keeps working on the migrated file
    j.db.execute("INSERT INTO orders (client_order_id, run_id, ts_ms, status) VALUES ('o3', 1, 1, 'SENT')")
    j.close()


def test_fresh_db_has_version_and_instance(tmp_path):
    j = Journal(tmp_path / "n.db", tmp_path / "n.jsonl")
    assert [r[0] for r in j.db.execute("SELECT version FROM schema_version ORDER BY version")] == \
        list(range(2, jmod.SCHEMA_VERSION + 1))
    assert "instance" in [c[1] for c in j.db.execute("PRAGMA table_info(runs)")]


def test_records_execution_fields_from_protobuf_events(tmp_path):
    om, j, clock = run_trade(tmp_path)
    j.db.row_factory = sqlite3.Row
    o = j.db.execute("SELECT * FROM orders WHERE client_order_id=?", (COID,)).fetchone()
    assert (o["slot_end_ms"], o["decision_ms"], o["volume"]) == (SLOT * 1000, T0, 200)
    assert o["send_ms"] == T0
    assert (o["dec_bid"], o["dec_ask"], o["dec_quote_ms"], o["dec_quote_age_ms"]) == (2000.0, 2000.1, T0 - 40, 40)
    assert o["dec_spread"] == pytest.approx(0.1) and o["send_spread"] == pytest.approx(0.1)
    assert o["ack_recv_ms"] == T0 + 200 and o["order_create_ms"] == T0 - 900 and o["order_update_ms"] == T0 - 800
    assert o["first_fill_recv_ms"] == T0 + 300 and o["last_fill_recv_ms"] == T0 + 400
    assert o["first_fill_broker_ms"] == T0 - 500 and o["last_fill_broker_ms"] == T0 - 400
    assert (o["filled_volume"], o["fill_count"]) == (200, 2)
    assert o["vwap"] == pytest.approx((120 * 2000.15 + 80 * 2000.25) / 200) and o["status"] == "ORDER_FILLED"
    f = j.db.execute("SELECT * FROM fills WHERE client_order_id=? ORDER BY id", (COID,)).fetchall()
    assert [(x["deal_id"], x["volume"], x["deal_volume"]) for x in f] == [(91, 120, 200), (92, 80, 200)]
    assert f[0]["recv_ms"] == T0 + 300 and f[0]["broker_ts_ms"] == T0 - 500 and f[0]["broker_create_ms"] == T0 - 505
    assert (f[0]["bid"], f[0]["ask"], f[0]["quote_ms"], f[0]["quote_age_ms"]) == (2000.05, 2000.15, T0 + 250, 50)
    t = j.db.execute("SELECT * FROM trades").fetchone()
    assert t["exit_client_order_id"] == f"ax5m-XAUUSD-{SLOT + 300}-X"
    assert t["entry_send_ms"] == T0 and t["exit_send_ms"] > T0 and t["entry_recv_ms"] == T0 + 400
    assert t["entry_slip_bps"] == pytest.approx((2000.19 - 2000.1) / 2000.1 * 1e4, rel=0.02)   # vs ask at send
    assert t["entry_spread_bps"] == pytest.approx(0.1 / 2000.05 * 1e4, rel=1e-3)
    assert t["exit_spread_bps"] is not None and t["exit_slip_bps"] is not None
    x = j.db.execute("SELECT * FROM orders WHERE kind='EXIT'").fetchone()
    assert x["send_bid"] is not None and x["fill_count"] == 1 and x["first_fill_recv_ms"] is not None


def test_reject_and_error_codes(tmp_path):
    from ctrader_open_api.messages import OpenApiMessages_pb2 as m
    om, b, j, clock = make(tmp_path)
    om.handle(intent(), SPEC, quote(ts=T0), T0)
    err = m.ProtoOAOrderErrorEvent()
    err.ctidTraderAccountId, err.errorCode, err.orderId, err.description = 1, "TRADING_BAD_VOLUME", 0, "bad volume"
    assert to_error_report(err, T0).error_desc == "bad volume"
    om.on_order_error(err)
    j.db.row_factory = sqlite3.Row
    o = j.db.execute("SELECT * FROM orders").fetchone()
    assert (o["error_code"], o["error_desc"]) == ("TRADING_BAD_VOLUME", "bad volume")
    e = j.db.execute("SELECT * FROM risk_events WHERE kind='order_reject'").fetchone()
    assert (e["error_code"], e["error_desc"], e["client_order_id"]) == ("TRADING_BAD_VOLUME", "bad volume", COID)
    # an ORDER_REJECTED execution event for the next slot's entry
    clock.advance(300)
    coid2 = f"ax5m-XAUUSD-{SLOT + 300}-E"
    om.handle(intent(sid="sig2"), SPEC, quote(ts=clock.now_ms()), clock.now_ms())
    om.on_execution_event(exec_event("ORDER_REJECTED", coid=coid2, order_status="ORDER_STATUS_REJECTED",
                                     error="MARKET_CLOSED"))
    o2 = j.db.execute("SELECT * FROM orders WHERE client_order_id=?", (coid2,)).fetchone()
    assert (o2["status"], o2["error_code"]) == ("ORDER_REJECTED", "MARKET_CLOSED")
    assert j.db.execute("SELECT COUNT(*) FROM risk_events WHERE error_code='MARKET_CLOSED'").fetchone()[0] == 1


def test_to_exec_report_carries_broker_clock_and_ids():
    r = to_exec_report(exec_event("ORDER_FILLED", price=2000.0, deal={"id": 5, "vol": 200}, broker_ts=1234,
                                  create_ts=99, update_ts=1300))
    assert (r.ts_ms, r.deal_id, r.deal_create_ms, r.deal_volume, r.order_create_ms, r.order_update_ms) == \
        (1234, 5, 1229, 200, 99, 1300)


def test_daily_report_has_execution_section(tmp_path):
    om, j, clock = run_trade(tmp_path)
    day = datetime.fromtimestamp(T0 / 1000, timezone.utc).date()
    conn = daily.open_ro(tmp_path / "t.db")
    rep_ = daily.compute_day(conn, Settings(), day, now_ms=T0 + 400_000)
    x = rep_["execution"]
    assert x["available"] and x["latency"]["entry"]["orders"] == 1 and x["latency"]["exit"]["orders"] == 1
    assert x["latency"]["entry"]["send_to_ack"] == {"n": 1, "median": 200.0, "p90": 200.0}
    assert x["latency"]["entry"]["send_to_first_fill"]["median"] == 300.0
    assert x["latency"]["entry"]["first_to_last_fill"]["median"] == 100.0
    assert x["latency"]["entry"]["broker_first_to_last_fill"]["median"] == 100.0
    assert x["slippage_vs_send_quote_bp"]["entry"]["n"] == 1 and x["spread_paid_bp"]["entry"]["n"] == 1
    assert x["clock_offset_ms"]["n"] == 3 and x["fills"]["multi_fill_orders"] == 1
    assert "execution_quality" in rep_ and "slippage vs quote at send" in daily.render(rep_)


def test_daily_report_on_a_pre_migration_journal(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(jmod.SCHEMA)
    old.commit()
    old.close()
    conn = daily.open_ro(path)
    r = daily.compute_day(conn, Settings(), datetime(2027, 1, 15, tzinfo=timezone.utc).date(), now_ms=T0 + 10**9)
    assert r["execution"]["available"] is False
    daily.render(r)

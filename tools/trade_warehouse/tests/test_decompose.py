"""The decomposition adds up exactly to the realised net bp, and each leg means what it says."""
import json

import numpy as np
import pandas as pd
import pytest

from tools.trade_warehouse.decompose import COMPONENTS, trade_frame
from tools.trade_warehouse.quotes import NoQuotes

from .fakes import FrameQuotes

SLOT = 60_000
T0 = 1_795_000_020_000 // SLOT * SLOT
SID = 41


def frames(trades, signals, orders, bars=()):
    meta = {"instance": "axT", "timeframe": "1m", "run_mode": "DEMO"}
    runs = pd.DataFrame([{"run_id": 1, "mode": "DEMO", "account_id": 1234,
                          "config_json": json.dumps({"entry_z": 1.0, "instance_timeframe": "1m"}), **meta}])
    mk = lambda rows: pd.DataFrame([{**meta, "run_id": 1, **r} for r in rows])
    return {"runs": runs, "trades": mk(trades), "signals": mk(signals), "orders": mk(orders), "bars": mk(bars),
            "fills": pd.DataFrame(), "risk_events": pd.DataFrame(), "transitions": pd.DataFrame()}


def money(side, E, X, vol, comm):
    units = vol * 0.01
    gross = round(side * (X - E) * units, 2)
    return {"gross": gross, "commission": comm, "swap": 0.0, "pnl_net": round(gross + comm, 2)}


def buy_time_exit():
    E, X = 100.06, 100.18
    sig = {"signal_id": f"{SID}-{T0 // 1000}", "ts_ms": T0 + 2100, "symbol_id": SID, "slot_end_ms": T0, "z_poc": 1.5,
           "spread": 0.10, "taker_entry": 100.05, "taker_exit": 100.20, "decision": "enter"}
    xrow = {"signal_id": f"{SID}-{(T0 + SLOT) // 1000}", "ts_ms": T0 + SLOT + 2100, "symbol_id": SID,
            "slot_end_ms": T0 + SLOT, "z_poc": 0.4, "spread": 0.08, "taker_entry": None, "decision": "exit"}
    orders = [{"client_order_id": "E1", "ts_ms": T0 + 2100, "symbol_id": SID, "kind": "ENTRY", "signal_id": sig["signal_id"],
               "status": "ORDER_FILLED", "stop_rel": 50_000},
              {"client_order_id": "X1", "ts_ms": T0 + SLOT + 2100, "symbol_id": SID, "kind": "EXIT",
               "signal_id": sig["signal_id"], "status": "ORDER_FILLED"}]
    # own quotes: mid at send 100.00, mid at the entry fill 100.01 (adverse +1 bp), mid at the exit fill 100.235
    tr = {"id": 1, "symbol_id": SID, "side": "BUY", "volume": 200, "signal_id": sig["signal_id"], "client_order_id": "E1",
          "entry_ms": T0 + 2700, "exit_ms": T0 + SLOT + 2700, "entry_price": E, "exit_price": X, "reason": "time",
          "adverse_bps": 1.0, "pnl_bps_mid": (100.235 - 100.0) / 100.0 * 1e4, **money(1, E, X, 200, -0.02)}
    bars = [{"symbol_id": SID, "slot_end_ms": T0, "mid_close": 99.98}, {"symbol_id": SID, "slot_end_ms": T0 + SLOT, "mid_close": 100.25}]
    return frames([tr], [sig, xrow], orders, bars)


def quotes_for_buy():
    q = pd.DataFrame({"ms": [T0 - 500, T0 + 2000, T0 + 2600, T0 + SLOT - 300, T0 + SLOT + 2050, T0 + SLOT + 2600],
                      "b": [99.93, 99.96, 99.96, 100.21, 100.18, 100.19],
                      "a": [100.03, 100.06, 100.06, 100.29, 100.26, 100.27]})
    return FrameQuotes({SID: q})


def test_buy_time_exit_legs_with_reference():
    df = trade_frame(buy_time_exit(), quotes_for_buy())
    r = df.iloc[0]
    E = 100.06
    bp = lambda d: d / E * 1e4
    assert r["signal_edge"] == pytest.approx(bp(100.25 - 99.98))            # slot-end mid to slot-end mid
    assert r["entry_delay"] == pytest.approx(bp(99.98 - 100.01))            # ref mid at send 100.01
    assert r["entry_spread"] == pytest.approx(-bp(0.05))
    assert r["entry_slip"] == pytest.approx(bp(100.00 - E) + bp(0.05))
    # own exit-send mid = previous row's taker_exit (bid) + half the exit row spread = 100.24; ref 100.22
    assert r["exit_delay"] == pytest.approx(bp(100.22 - 100.25))
    assert r["exit_spread"] == pytest.approx(-bp(0.04))
    assert r["exit_slip"] == pytest.approx(bp(100.18 - 100.24) + bp(0.04))
    assert r["feed_basis"] == pytest.approx(bp(100.01 - 100.00) + bp(100.24 - 100.22))
    assert r["early_exit"] == 0.0
    assert r["commission"] == pytest.approx(-0.02 / (E * 2) * 1e4)
    assert r["sum_error_bp"] == pytest.approx(0.0, abs=1e-9)
    assert r["lat_decision_ms"] == 2100 and r["lat_entry_fill_ms"] == 600 and r["slots_held"] == 1


def test_journal_only_mode_still_sums_and_uses_bars():
    df = trade_frame(buy_time_exit(), NoQuotes())
    r = df.iloc[0]
    assert r["ref_source"] == "bars"
    assert r["signal_edge"] == pytest.approx((100.25 - 99.98) / 100.06 * 1e4)
    assert r["feed_basis"] == pytest.approx(0.0)
    assert r["sum_error_bp"] == pytest.approx(0.0, abs=1e-9)


def test_sell_stop_uses_counterfactual_time_exit():
    E, X = 200.0, 200.5
    sid = f"{SID}-{T0 // 1000}"
    sigs = [{"signal_id": sid, "ts_ms": T0 + 2000, "symbol_id": SID, "slot_end_ms": T0, "z_poc": -1.5, "spread": 0.2,
             "taker_entry": 199.95, "decision": "enter"},
            {"signal_id": f"{SID}-{(T0 + SLOT) // 1000}", "ts_ms": T0 + SLOT + 2000, "symbol_id": SID,
             "slot_end_ms": T0 + SLOT, "z_poc": -1.2, "spread": 0.2, "taker_entry": 200.4, "decision": "none"},
            {"signal_id": f"{SID}-{(T0 + 2 * SLOT) // 1000}", "ts_ms": T0 + 2 * SLOT + 2000, "symbol_id": SID,
             "slot_end_ms": T0 + 2 * SLOT, "z_poc": -0.3, "spread": 0.2, "decision": "none"}]
    orders = [{"client_order_id": "E1", "ts_ms": T0 + 2000, "symbol_id": SID, "kind": "ENTRY", "signal_id": sid, "status": "ORDER_FILLED"}]
    tr = {"id": 1, "symbol_id": SID, "side": "SELL", "volume": 100, "signal_id": sid, "client_order_id": "E1",
          "entry_ms": T0 + 2600, "exit_ms": T0 + SLOT + 30_000, "entry_price": E, "exit_price": X, "reason": "stop",
          "adverse_bps": 0.5, "pnl_bps_mid": -(200.45 - 200.05) / 200.05 * 1e4, **money(-1, E, X, 100, 0.0)}
    q = pd.DataFrame({"ms": [T0 - 100, T0 + 1900, T0 + SLOT + 29_000, T0 + 2 * SLOT - 100],
                      "b": [199.9, 199.95, 200.35, 200.1], "a": [200.1, 200.15, 200.55, 200.3]})
    df = trade_frame(frames([tr], sigs, orders), FrameQuotes({SID: q}))
    r = df.iloc[0]
    assert r["t1"] == T0 + 2 * SLOT and r["regular_exit"] == False  # noqa: E712
    bp = lambda d: -d / E * 1e4
    assert r["signal_edge"] == pytest.approx(bp(200.2 - 200.0))             # to the counterfactual exit slot
    assert r["early_exit"] == pytest.approx(bp(200.45 - 200.2))             # stop vs holding to the time exit
    assert r["exit_delay"] == 0.0 and r["exit_spread"] == 0.0
    assert r["exit_slip"] == pytest.approx(bp(X - 200.45))
    assert r["sum_error_bp"] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.parametrize("with_quotes", [True, False])
def test_random_trades_always_sum_exactly(with_quotes):
    rng = np.random.default_rng(7)
    trades, sigs, orders, bars = [], [], [], []
    for i in range(300):
        t0 = T0 + i * 10 * SLOT
        s = 1 if rng.random() < 0.5 else -1
        hold = int(rng.integers(1, 4))
        mid0 = 100 + rng.normal(0, 1)
        spread = abs(rng.normal(0.1, 0.03)) + 0.01
        E = mid0 + s * spread / 2 + rng.normal(0, 0.02)
        X = mid0 + rng.normal(0, 0.5) - s * spread / 2
        sid = f"{SID}-{t0 // 1000}"
        reason = rng.choice(["time", "time", "stop", "flip", "shutdown"])
        mk_sig = (rng.random() < 0.9)
        if mk_sig:
            sigs.append({"signal_id": sid, "ts_ms": t0 + 2000, "symbol_id": SID, "slot_end_ms": t0, "z_poc": s * 1.5,
                         "spread": spread, "taker_entry": mid0 + s * spread / 2, "decision": "enter"})
            for k in range(1, hold + 1):
                last = k == hold
                sigs.append({"signal_id": f"{SID}-{(t0 + k * SLOT) // 1000}", "ts_ms": t0 + k * SLOT + 2000,
                             "symbol_id": SID, "slot_end_ms": t0 + k * SLOT, "z_poc": (0.2 if last else 1.3) * s,
                             "spread": spread, "taker_entry": None if last else mid0 + s * spread / 2,
                             "taker_exit": mid0 + rng.normal(0, 0.3)})
            sigs[-hold - 1]["taker_exit"] = mid0 + rng.normal(0, 0.3)
        bars.append({"symbol_id": SID, "slot_end_ms": t0, "mid_close": mid0 + rng.normal(0, 0.01)})
        orders.append({"client_order_id": f"E{i}", "ts_ms": t0 + 2000, "symbol_id": SID, "kind": "ENTRY", "signal_id": sid})
        if reason in ("time", "flip", "shutdown"):
            orders.append({"client_order_id": f"X{i}", "ts_ms": t0 + hold * SLOT + 2000, "symbol_id": SID,
                           "kind": "EXIT", "signal_id": sid})
        vol = int(rng.choice([1, 2, 100, 200]))
        trades.append({"id": i, "symbol_id": SID, "side": "BUY" if s > 0 else "SELL", "volume": vol, "signal_id": sid,
                       "client_order_id": f"E{i}", "entry_ms": t0 + 2600, "exit_ms": t0 + hold * SLOT + 2600,
                       "entry_price": E, "exit_price": X, "reason": reason, "adverse_bps": rng.normal(0, 1),
                       "pnl_bps_mid": rng.normal(0, 20), **money(s, E, X, vol, -round(rng.random(), 2))})
    q = pd.DataFrame({"ms": np.arange(T0 - 10_000, T0 + 3000 * 10 * SLOT, 700)})
    q["b"] = 100 + np.cumsum(rng.normal(0, 0.01, len(q)))
    q["a"] = q["b"] + 0.1
    quotes = FrameQuotes({SID: q}) if with_quotes else NoQuotes()
    df = trade_frame(frames(trades, sigs, orders, bars), quotes)
    assert len(df) == 300
    assert df["sum_error_bp"].abs().max() < 1e-8
    assert np.allclose(df[list(COMPONENTS)].sum(axis=1), df["net_bp"], atol=1e-8)


def test_dry_run_trades_are_excluded():
    d = buy_time_exit()
    d["trades"]["run_mode"] = "DRY_RUN"
    assert trade_frame(d, NoQuotes()).empty


def test_schema_v2_send_snapshot_and_send_time_are_used():
    d = buy_time_exit()
    d["orders"].loc[d["orders"]["client_order_id"] == "E1", ["send_bid", "send_ask", "send_ms"]] = [99.94, 100.04, T0 + 2150]
    d["trades"]["entry_send_ms"] = T0 + 2150
    r = trade_frame(d, quotes_for_buy()).iloc[0]
    assert r["ms_d"] == pytest.approx(99.99) and r["spread_send"] == pytest.approx(0.10)
    assert r["t_send"] == T0 + 2150
    assert r["sum_error_bp"] == pytest.approx(0.0, abs=1e-9)


def test_adopted_trades_are_excluded_but_reported():
    from tools.trade_warehouse.scorecard import integrity
    d = buy_time_exit()
    d["trades"]["signal_id"] = "adopted"
    assert trade_frame(d, NoQuotes()).empty
    assert len(trade_frame(d, NoQuotes(), include_adopted=True)) == 1
    d["transitions"] = pd.DataFrame([{"instance": "axT", "detail": "ignored ORDER_FILLED", "client_order_id": "E9"}])
    probs = integrity(d)["axT"]
    assert any("ignored" in p for p in probs) and any("adopted" in p for p in probs)

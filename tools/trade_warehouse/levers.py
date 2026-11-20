"""Shadow tests of execution levers that can be answered from the journal + the reference feed, without
trading: entry timing (grace), exit timing, stop distance (stop_k), maker vs taker entry, risk-gate misses.

Every function returns a small DataFrame; bp are of the entry fill price, sign-adjusted to the trade side
(+ = better for the trade).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .quotes import path as qpath
from .scorecard import t_ci


def _touch(q: pd.DataFrame, s: np.ndarray, entry: bool) -> np.ndarray:
    """Price a taker pays: entry buy = ask, entry sell = bid; exit is the opposite."""
    buy_side = (s > 0) if entry else (s < 0)
    return np.where(buy_side, q["ask"].to_numpy(), q["bid"].to_numpy())


def entry_timing(tf: pd.DataFrame, quotes, offsets_s=(0.25, 0.5, 1, 1.5, 2, 2.5, 3, 4, 5, 7.5, 10)) -> pd.DataFrame:
    """Taker entry at slot_end + k s (reference touch) vs the actual entry fill: gain_bp = s(E - P_k)/E."""
    rows = []
    for (inst, acct, sid), g in tf.groupby(["instance", "account_id", "symbol_id"]):
        s, E = g["s"].to_numpy(), g["E"].to_numpy()
        for k in offsets_s:
            q = quotes.asof(acct, int(sid), (g["t0"] + k * 1000).to_numpy(dtype="float64"))
            gain = s * (E - _touch(q, s, True)) / E * 1e4
            for v, sym in zip(gain, g["symbol"]):
                rows.append({"instance": inst, "symbol": sym, "k_s": k, "gain_bp": v})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    return _agg(df, ["instance", "k_s"], "gain_bp")


def exit_timing(tf: pd.DataFrame, quotes, offsets_s=(0, 0.5, 1, 2, 3, 5, 10, 30, 60), raw: bool = False) -> pd.DataFrame:
    """Time/flip exits only: taker exit at exit slot end + k s (reference touch) vs the actual exit fill."""
    reg = tf[tf["regular_exit"] & tf["t1"].notna()]
    rows = []
    for (inst, acct, sid), g in reg.groupby(["instance", "account_id", "symbol_id"]):
        s, E, X = g["s"].to_numpy(), g["E"].to_numpy(), g["X"].to_numpy()
        for k in offsets_s:
            q = quotes.asof(acct, int(sid), (g["t1"] + k * 1000).to_numpy(dtype="float64"))
            gain = s * (_touch(q, s, False) - X) / E * 1e4
            rows += [{"instance": inst, "k_s": k, "gain_bp": v} for v in gain]
    df = pd.DataFrame(rows)
    return df if df.empty or raw else _agg(df, ["instance", "k_s"], "gain_bp")


def stop_k(tf: pd.DataFrame, quotes, ks=(2, 3, 4, 6, 8, None), base_k: float = 4.0, raw: bool = False) -> pd.DataFrame:
    """Replay each trade on the reference touch from the entry fill to its time exit (actual t1, or the
    counterfactual t1 for stopped / forced trades), with the stop distance scaled by k / base_k (None = no
    stop). Exit at the stop touch when crossed, else at the time-exit touch. Returns mean bp per k."""
    rows = []
    for r in tf.to_dict("records"):
        if r.get("stop_rel") is None or (isinstance(r.get("stop_rel"), float) and math.isnan(r["stop_rel"])) \
                or not r.get("t1") or not r.get("entry_ms") or (isinstance(r.get("t1"), float) and math.isnan(r["t1"])):
            continue
        p = qpath(quotes, r["account_id"], int(r["symbol_id"]), int(r["entry_ms"]), int(r["t1"]) + 5_000)
        if p.empty:
            continue
        s, E = r["s"], r["E"]
        dist0 = r["stop_rel"] / 1e5
        end = p[p["ms"] <= r["t1"] + (r["lat_exit_decision_ms"] if r.get("lat_exit_decision_ms") == r.get("lat_exit_decision_ms") and r.get("lat_exit_decision_ms") is not None else 0)]
        if end.empty:
            continue
        last = end.iloc[-1]
        x_time = last["b"] if s > 0 else last["a"]
        exit_side = end["b"].to_numpy() if s > 0 else end["a"].to_numpy()
        for k in ks:
            if k is None:
                x = x_time
                hit = False
            else:
                lvl = E - s * dist0 * k / base_k
                cross = np.nonzero(exit_side <= lvl)[0] if s > 0 else np.nonzero(exit_side >= lvl)[0]
                hit = len(cross) > 0
                x = exit_side[cross[0]] if hit else x_time
            rows.append({"instance": r["instance"], "trade_id": r["trade_id"], "symbol": r["symbol"], "k": "none" if k is None else k,
                         "bp": s * (x - E) / E * 1e4, "stopped": hit, "actual_bp": r["price_bp"],
                         "actual_stop": r["reason"] == "stop"})
    df = pd.DataFrame(rows)
    if df.empty or raw:
        return df
    out = df.groupby(["instance", "k"], sort=False).agg(n=("bp", "size"), mean_bp=("bp", "mean"),
                                                        stop_share=("stopped", "mean"),
                                                        actual_mean_bp=("actual_bp", "mean")).reset_index()
    base = df[df["k"] == base_k].set_index(["instance"]).groupby(level=0)["bp"].mean()
    out["vs_k4_bp"] = out.apply(lambda r: r["mean_bp"] - base.get(r["instance"], np.nan), axis=1)
    # paired CI of the difference to k = base_k
    cis = []
    for (inst, k), g in df.groupby(["instance", "k"], sort=False):
        b = df[(df["instance"] == inst) & (df["k"] == base_k)]["bp"].to_numpy()
        d = g["bp"].to_numpy() - b if len(b) == len(g) else np.array([])
        lo, hi = t_ci(d, 0.90) if len(d) else (None, None)
        cis.append((inst, k, lo, hi))
    ci = pd.DataFrame(cis, columns=["instance", "k", "vs_k4_lo90", "vs_k4_hi90"])
    return out.merge(ci, on=["instance", "k"], how="left")


def maker_vs_taker(signals: pd.DataFrame, entry_z: dict) -> pd.DataFrame:
    """All DEMO signal rows above |z| entry_z with a resolved shadow: maker fill rate, maker bp per fill
    (limit at the touch, taker exit one slot later), taker shadow bp, and the one-slot mid move of filled vs
    unfilled signals (adverse selection)."""
    if signals is None or signals.empty:
        return pd.DataFrame()
    sg = signals[signals["run_mode"].astype(str).str.upper() == "DEMO"].copy()
    sg["ez"] = sg["instance"].map(entry_z).fillna(1.0)
    sg = sg[(sg["z_poc"].abs() > sg["ez"]) & sg["maker_outcome"].notna() & sg["taker_exit"].notna()]
    if sg.empty:
        return pd.DataFrame()
    s = np.sign(sg["z_poc"])
    sg["maker_bp"] = np.where(sg["maker_outcome"] == "fill",
                              s * (sg["taker_exit"] - sg["maker_fill_price"]) / sg["maker_fill_price"] * 1e4, np.nan)
    sg["symbol"] = sg["symbol_id"].map({41: "XAUUSD", 10026: "BTCUSD"})
    rows = []
    for (inst, sym), g in sg.groupby(["instance", "symbol"]):
        f = g[g["maker_outcome"] == "fill"]
        u = g[g["maker_outcome"] != "fill"]
        rows.append({"instance": inst, "symbol": sym, "signals": len(g), "maker_fill_rate": len(f) / len(g),
                     "maker_bp_per_fill": f["maker_bp"].mean(), "maker_bp_per_signal": f["maker_bp"].sum() / len(g),
                     "taker_bp": g["taker_pnl_bps"].mean(), "mid_move_filled_bp": f["cf_return_bps"].mean(),
                     "mid_move_unfilled_bp": u["cf_return_bps"].mean()})
    return pd.DataFrame(rows)


def gate_misses(signals: pd.DataFrame, entry_z: dict) -> pd.DataFrame:
    """Signal rows above |z| entry_z that a gate kept out (decision none with a gate reason), with the
    one-slot taker shadow of what they would have made, next to the entered rows' shadow."""
    if signals is None or signals.empty:
        return pd.DataFrame()
    sg = signals[signals["run_mode"].astype(str).str.upper() == "DEMO"].copy()
    sg["ez"] = sg["instance"].map(entry_z).fillna(1.0)
    sg = sg[sg["z_poc"].abs() > sg["ez"]]
    sg["what"] = np.where(sg["decision"] == "enter", "entered",
                          np.where(sg["decision"] == "none", "blocked:" + sg["reason"].astype(str), sg["decision"].astype(str)))
    return (sg.groupby(["instance", "what"]).agg(rows=("signal_id", "size"), shadow_taker_bp=("taker_pnl_bps", "mean"),
                                                 shadow_n=("taker_pnl_bps", "count")).reset_index())


def _agg(df: pd.DataFrame, by: list, col: str) -> pd.DataFrame:
    rows = []
    for k, g in df.groupby(by):
        v = g[col].dropna()
        lo, hi = t_ci(v, 0.90)
        rows.append({**dict(zip(by, k)), "n": len(v), "mean_bp": v.mean() if len(v) else np.nan, "lo90": lo, "hi90": hi})
    return pd.DataFrame(rows)


def maker_exit(tf: pd.DataFrame, quotes, ttls_s=(5, 15, 30)) -> pd.DataFrame:
    """Time / flip exits: instead of the taker close, rest a limit at the far touch (long: sell at the ask)
    from the exit send; filled when the opposite touch trades through it (long: bid >= limit; conservative,
    no queue credit), else a taker exit at the touch when the ttl ends. gain_bp vs the actual exit fill."""
    reg = tf[tf["regular_exit"] & tf["t_exit_send"].notna()]
    rows = []
    for r in reg.to_dict("records"):
        t = int(r["t_exit_send"])
        p = qpath(quotes, r["account_id"], int(r["symbol_id"]), t - 30_000, t + max(ttls_s) * 1000 + 1000)
        if p.empty:
            continue
        before = p[p["ms"] <= t]
        if before.empty:
            continue
        s, E, X = r["s"], r["E"], r["X"]
        lim = before["a"].iloc[-1] if s > 0 else before["b"].iloc[-1]
        after = p[p["ms"] > t]
        for ttl in ttls_s:
            w = after[after["ms"] <= t + ttl * 1000]
            hit = (w["b"] >= lim) if s > 0 else (w["a"] <= lim)
            if hit.any():
                x, filled = lim, True
            else:
                last = p[p["ms"] <= t + ttl * 1000].iloc[-1]
                x, filled = (last["b"] if s > 0 else last["a"]), False
            rows.append({"instance": r["instance"], "ttl_s": ttl, "gain_bp": s * (x - X) / E * 1e4, "filled": filled})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    out = _agg(df, ["instance", "ttl_s"], "gain_bp")
    fr = df.groupby(["instance", "ttl_s"])["filled"].mean().reset_index(name="fill_rate")
    return out.merge(fr, on=["instance", "ttl_s"])

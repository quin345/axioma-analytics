"""Per-trade implementation-shortfall decomposition (bp of the entry fill price).

Reference prices on one chain (s = +1 buy / -1 sell; _d = the bot's own spot quotes from the journal,
_r = the reference feed: agg_dom when available, else the journal bars' mid_close at slot ends):

  E      entry fill (VWAP)                       X      exit fill (VWAP)
  Ms_d   mid when the entry was sent              Mxd_d  mid when the exit was sent (time / flip exits)
  Ms_r   reference mid at entry send              Mxd_r  reference mid at exit send
  M0_r   reference mid at the signal slot end     M1_r   reference mid at the exit slot end
                                                   (stop / forced exits: the slot end at which the strategy
                                                    would have time-exited: the counterfactual exit)
  Mex_d / Mex_r  mid at the exit fill (stop / forced exits)

  s(X-E)/E = edge + entry_delay + entry_cost + exit_delay + exit_cost + early_exit + feed_basis   (exact)

  signal_edge   s(M1_r - M0_r)    what a zero-cost, zero-latency trade earns slot end to slot end
  entry_delay   s(M0_r - Ms_r)    price drift between the slot end and the entry send (cost if negative)
  entry_spread  -spread_at_send/2 half the quoted spread at send
  entry_slip    s(Ms_d - E) + spread/2   fill vs touch at send (send->fill drift + price improvement)
  exit_delay    s(Mxd_r - M1_r)   drift between the exit slot end and the exit send (time / flip exits)
  exit_spread   -spread_at_exit_send/2  (time / flip exits; stop exits have no recorded spread -> in exit_slip)
  exit_slip     s(X - Mxd_d) + spread/2  (stop / forced: s(X - Mex_d))
  early_exit    s(Mex_r - M1_r)   stop / forced exits: actual exit vs the counterfactual time exit (+ = saved)
  feed_basis    s(Ms_r - Ms_d) + s(Mxd_d - Mxd_r)   reference feed vs the bot's own quotes (0 in journal-only mode)

then money: gross_bp - pnl_price_bp = fx_rounding; commission_bp; swap_bp; and
  net_bp = pnl_net / notional = sum of every component above (exact; tests check it).

Pending journal fields (journal-enrichment branch): quotes at fill time and broker send/ack timestamps
split entry_slip into send->ack drift, ack->fill drift and pure price improvement; the spread at a stop
fill splits the stop exit_slip into spread and slippage.
"""
from __future__ import annotations

import json
import math
from typing import Optional

import numpy as np
import pandas as pd

from .quotes import NoQuotes

TF_SLOT_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000}
REGULAR_EXITS = ("time", "flip")
COMPONENTS = ("signal_edge", "entry_delay", "entry_spread", "entry_slip", "exit_delay", "exit_spread",
              "exit_slip", "early_exit", "feed_basis", "fx_rounding", "commission", "swap")
UNITS_PER_VOLUME = 0.01      # cTrader Open API volume is in 1/100 of a unit (200 = 2 oz XAU, 2 = 0.02 BTC)


def _f(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _side(x) -> int:
    return 1 if str(x).upper().endswith("BUY") else -1


def slot_ms_of(tf: str) -> int:
    return TF_SLOT_MS.get(str(tf), 300_000)


def run_configs(runs: pd.DataFrame) -> dict:
    """{(instance, run_id): config dict} plus the account per run."""
    out = {}
    if runs is None or runs.empty:
        return out
    for r in runs.itertuples(index=False):
        try:
            cfg = json.loads(getattr(r, "config_json") or "{}")
        except (TypeError, ValueError):
            cfg = {}
        cfg["_account_id"] = getattr(r, "account_id", None)
        cfg["_mode"] = str(getattr(r, "mode", "") or "").upper()
        out[(r.instance, int(r.run_id))] = cfg
    return out


class _Idx:
    """Lookups over the journal frames of all instances."""

    def __init__(self, data: dict):
        sig = data.get("signals", pd.DataFrame())
        self.sig = {(r["instance"], r["signal_id"]): r for r in sig.to_dict("records")} if not sig.empty else {}
        self.sig_slot = {(r["instance"], int(r["symbol_id"]), int(r["slot_end_ms"])): r
                         for r in sig.to_dict("records")
                         if _f(r.get("slot_end_ms")) is not None and _f(r.get("symbol_id")) is not None} if not sig.empty else {}
        od = data.get("orders", pd.DataFrame())
        self.order = {(r["instance"], r["client_order_id"]): r for r in od.to_dict("records")} if not od.empty else {}
        self.exits: dict = {}
        if not od.empty:
            for r in od[od["kind"].astype(str).str.upper() == "EXIT"].sort_values("ts_ms").to_dict("records"):
                self.exits.setdefault((r["instance"], r["signal_id"]), []).append(r)
        bars = data.get("bars", pd.DataFrame())
        self.bar_mid = {(r["instance"], int(r["symbol_id"]), int(r["slot_end_ms"])): _f(r.get("mid_close"))
                        for r in bars.to_dict("records")} if not bars.empty else {}
        self.cfg = run_configs(data.get("runs", pd.DataFrame()))


def _walk_exit_slot(idx: _Idx, inst: str, sid: int, t0: int, slot: int, s: int, entry_z: float,
                    max_steps: int = 2000) -> Optional[int]:
    """The slot end at which the strategy would have time-exited (first slot after t0 whose signal is not
    the same side, i.e. no rollover). None when the journal has no row for a slot (bot not running)."""
    t = t0
    for _ in range(max_steps):
        t += slot
        row = idx.sig_slot.get((inst, sid, t))
        if row is None:
            return None
        z = _f(row.get("z_poc"))
        if z is None or not abs(z) > entry_z or (1 if z > 0 else -1) != s:
            return t
    return None


def trade_frame(data: dict, quotes=None, include_dry_run: bool = False, include_adopted: bool = False) -> pd.DataFrame:
    """One row per trade with the decomposition (bp), latencies and links. DEMO trades only by default;
    `adopted` trades (a position found at start-up and closed, no signal) are excluded unless asked for,
    because their hold was not the strategy's."""
    trades = data.get("trades", pd.DataFrame())
    if trades is None or trades.empty:
        return pd.DataFrame()
    quotes = quotes or NoQuotes()
    idx = _Idx(data)
    t = trades.copy()
    if not include_dry_run:
        t = t[t["run_mode"].astype(str).str.upper() == "DEMO"]
    rows = [_one(idx, r) for r in t.to_dict("records")]
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    if not include_adopted:
        df = df[~df["adopted"]].reset_index(drop=True)
        if df.empty:
            return df
    df = _attach_reference(df, quotes)
    return _finish(df)


def _one(idx: _Idx, tr: dict) -> dict:
    inst, sid = tr["instance"], int(tr["symbol_id"])
    cfg = idx.cfg.get((inst, int(tr["run_id"])), {}) if _f(tr.get("run_id")) is not None else {}
    tf = tr.get("timeframe") or cfg.get("instance_timeframe") or "5m"
    slot = slot_ms_of(tf)
    s = _side(tr["side"])
    E, X = _f(tr.get("entry_price")), _f(tr.get("exit_price"))
    vol = _f(tr.get("volume")) or 0.0
    units = vol * UNITS_PER_VOLUME
    sig = idx.sig.get((inst, tr.get("signal_id"))) or {}
    t0 = _f(sig.get("slot_end_ms"))
    if t0 is None and isinstance(tr.get("signal_id"), str) and "-" in tr["signal_id"]:
        try:
            t0 = int(tr["signal_id"].split("-")[-1]) * 1000
        except ValueError:
            t0 = None
    t0 = int(t0) if t0 is not None else None
    eo = idx.order.get((inst, tr.get("client_order_id"))) or {}
    xo = idx.order.get((inst, tr.get("exit_client_order_id"))) or {}
    # schema v2 fields first (send time and the quote snapshot at send), else the v1 reconstruction
    t_send = _f(tr.get("entry_send_ms")) or _f(eo.get("send_ms")) or _f(eo.get("ts_ms")) or _f(sig.get("ts_ms"))
    spread_s = _f(sig.get("spread"))
    te = _f(sig.get("taker_entry"))
    zs = _f(sig.get("z_poc"))
    ms_d = te - s * spread_s / 2 if te is not None and spread_s is not None and zs is not None \
        and (1 if zs > 0 else -1) == s else None
    sb, sa = _f(eo.get("send_bid")), _f(eo.get("send_ask"))
    if sb and sa:
        ms_d, spread_s = (sb + sa) / 2, sa - sb
    adverse, pnl_mid = _f(tr.get("adverse_bps")), _f(tr.get("pnl_bps_mid"))
    fill_mid_d = ms_d * (1 + s * adverse / 1e4) if ms_d and adverse is not None else None
    mex_d = ms_d * (1 + s * pnl_mid / 1e4) if ms_d and pnl_mid is not None else None
    reason = str(tr.get("reason") or "time")
    regular = reason in REGULAR_EXITS
    exits = [o for o in idx.exits.get((inst, tr.get("signal_id")), [])
             if _f(o.get("ts_ms")) is not None and (t_send is None or o["ts_ms"] >= t_send)
             and o["ts_ms"] <= (tr.get("exit_ms") or 2 ** 62)]
    t_xs = _f(tr.get("exit_send_ms")) or (_f(exits[0]["ts_ms"]) if exits else None)
    entry_z = _f(cfg.get("entry_z")) or 1.0
    t1_walk = _walk_exit_slot(idx, inst, sid, t0, slot, s, entry_z) if t0 is not None else None
    t1 = None
    mxd_d = spread_x = None
    if regular and t_xs is not None:
        t1 = int(t_xs // slot * slot)
        xrow = idx.sig_slot.get((inst, sid, t1)) or {}
        prow = idx.sig_slot.get((inst, sid, t1 - slot)) or {}
        spread_x = _f(xrow.get("spread"))
        pz, ptx = _f(prow.get("z_poc")), _f(prow.get("taker_exit"))
        if ptx is not None and spread_x is not None and pz is not None and abs(pz) > entry_z \
                and (1 if pz > 0 else -1) == s:
            mxd_d = ptx + s * spread_x / 2
        xb, xa = _f(xo.get("send_bid")), _f(xo.get("send_ask"))
        if xb and xa:
            mxd_d, spread_x = (xb + xa) / 2, xa - xb
    else:
        t1 = t1_walk
    notional = E * units if E and units else None
    gross, comm, swap, net = (_f(tr.get(k)) for k in ("gross", "commission", "swap", "pnl_net"))
    return {
        "instance": inst, "timeframe": tf, "slot_ms": slot, "trade_id": tr.get("id"), "run_id": tr.get("run_id"),
        "account_id": cfg.get("_account_id"), "symbol_id": sid, "side": "BUY" if s > 0 else "SELL", "s": s,
        "volume": vol, "units": units, "notional": notional, "signal_id": tr.get("signal_id"), "reason": reason,
        "regular_exit": regular, "z_poc": zs, "events_z": _f(sig.get("events_z")),
        "t0": t0, "t_decision": _f(sig.get("ts_ms")), "t_send": t_send, "entry_ms": _f(tr.get("entry_ms")),
        "t1": t1, "t1_walk": t1_walk, "t_exit_send": t_xs, "exit_ms": _f(tr.get("exit_ms")),
        "exit_attempts": len(exits), "stop_rel": _f(eo.get("stop_rel")), "entry_status": eo.get("status"),
        "adopted": str(tr.get("signal_id")) == "adopted" or str(tr.get("client_order_id") or "").startswith("adopted"),
        "entry_ack_recv_ms": _f(eo.get("ack_recv_ms")), "entry_fill_recv_ms": _f(eo.get("first_fill_recv_ms")),
        "entry_fill_broker_ms": _f(eo.get("first_fill_broker_ms")), "entry_create_ms": _f(eo.get("order_create_ms")),
        "exit_fill_recv_ms": _f(xo.get("first_fill_recv_ms")) or _f(tr.get("exit_recv_ms")), "E": E, "X": X, "spread_send": spread_s, "spread_exit": spread_x,
        "ms_d": ms_d, "fill_mid_d": fill_mid_d, "mxd_d": mxd_d, "mex_d": mex_d,
        "pnl_bps_price": _f(tr.get("pnl_bps_price")), "pnl_bps_mid": pnl_mid, "adverse_bps": adverse,
        "markout_bps": _f(tr.get("markout_bps")), "gross": gross, "commission_ccy": comm, "swap_ccy": swap,
        "pnl_net": net,
        "maker_outcome": sig.get("maker_outcome"), "maker_fill_price": _f(sig.get("maker_fill_price")),
        "taker_shadow_bps": _f(sig.get("taker_pnl_bps")), "cf_return_bps": _f(sig.get("cf_return_bps")),
        "taker_exit_shadow": _f(sig.get("taker_exit")),
        "bar_m0": idx.bar_mid.get((inst, sid, t0)) if t0 else None,
        "bar_m1": idx.bar_mid.get((inst, sid, t1)) if t1 else None,
    }


def _attach_reference(df: pd.DataFrame, quotes) -> pd.DataFrame:
    """Reference mids from the quote provider at t0, t_send, t1, t_exit_send, exit_ms, entry_ms."""
    cols = {"t0": "r_m0", "t_send": "r_ms", "t1": "r_m1", "t_exit_send": "r_mxd", "exit_ms": "r_mex",
            "entry_ms": "r_mfill"}
    for c in cols.values():
        df[c] = np.nan
    df["r_spread_send"] = np.nan
    df["r_age_send"] = np.nan
    for (acct, sid), g in df.groupby(["account_id", "symbol_id"], dropna=False):
        acct = None if acct is None or (isinstance(acct, float) and math.isnan(acct)) else acct
        for tcol, rcol in cols.items():
            # a slot-end mid is the last quote strictly before the boundary (like the bar's mid_close)
            ts = g[tcol] - (1 if tcol in ("t0", "t1") else 0)
            q = quotes.asof(acct, int(sid), ts.to_numpy(dtype="float64"))
            df.loc[g.index, rcol] = q["mid"].to_numpy()
            if tcol == "t_send":
                df.loc[g.index, "r_spread_send"] = (q["ask"] - q["bid"]).to_numpy()
                df.loc[g.index, "r_age_send"] = q["age_ms"].to_numpy()
    df["ref_source"] = np.where(df["r_ms"].notna(), "aggdom", "bars")
    return df


def _finish(df: pd.DataFrame) -> pd.DataFrame:
    """The components (bp of E), the money legs and the exactness check."""
    out = df.copy()

    def bp(delta):
        return s * delta / E * 1e4

    num = lambda c: pd.to_numeric(out[c], errors="coerce").astype("float64")
    for c in ("E", "X", "ms_d", "mxd_d", "mex_d", "bar_m0", "bar_m1", "r_m0", "r_m1", "r_ms", "r_mxd", "r_mex",
              "spread_send", "spread_exit", "notional", "gross", "pnl_net", "commission_ccy", "swap_ccy"):
        out[c] = num(c)
    s, E, X = out["s"].astype(float), out["E"], out["X"]
    reg = out["regular_exit"].astype(bool)
    # Own-quote anchors, falling back to the reference feed and finally to the fills themselves, so the chain
    # always closes; a fallback makes that leg 0 and is visible in missing_legs.
    ms_d = out["ms_d"].fillna(out["r_ms"]).fillna(E)
    ms_r = out["r_ms"].fillna(ms_d)                       # journal-only: reference = own quotes
    m0 = out["r_m0"].fillna(out["bar_m0"]).fillna(ms_r)
    is_reg_anchor = reg & out["mxd_d"].notna()
    x_anchor_d = out["mxd_d"].where(is_reg_anchor, out["mex_d"]).fillna(out["r_mex"]).fillna(X)
    x_anchor_r = out["r_mxd"].where(is_reg_anchor, out["r_mex"]).fillna(x_anchor_d)
    m1 = out["r_m1"].fillna(out["bar_m1"]).fillna(x_anchor_r)
    out["signal_edge"] = bp(m1 - m0)
    out["entry_delay"] = bp(m0 - ms_r)
    half_s = (out["spread_send"] / 2 / E * 1e4).where(out["ms_d"].notna(), 0.0).fillna(0.0)
    out["entry_spread"] = -half_s
    out["entry_slip"] = bp(ms_d - E) + half_s
    out["exit_delay"] = bp(x_anchor_r - m1).where(is_reg_anchor, 0.0)
    out["early_exit"] = bp(x_anchor_r - m1).where(~is_reg_anchor, 0.0)
    half_x = (out["spread_exit"] / 2 / E * 1e4).where(is_reg_anchor & out["spread_exit"].notna(), 0.0)
    out["exit_spread"] = -half_x
    out["exit_slip"] = bp(X - x_anchor_d) + half_x
    out["feed_basis"] = bp(ms_r - ms_d) + bp(x_anchor_d - x_anchor_r)
    price_bp = bp(X - E)
    out["price_bp"] = price_bp
    notional = out["notional"]
    out["gross_bp"] = out["gross"] / notional * 1e4
    out["fx_rounding"] = (out["gross_bp"] - price_bp).fillna(0.0)
    out["commission"] = (out["commission_ccy"].fillna(0.0) / notional * 1e4)
    out["swap"] = (out["swap_ccy"].fillna(0.0) / notional * 1e4)
    out["net_bp"] = (out["pnl_net"] / notional * 1e4).where(out["pnl_net"].notna(),
                                                            price_bp + out["commission"] + out["swap"])
    out["cost_bp"] = out["net_bp"] - out["signal_edge"]
    out["components_sum"] = out[list(COMPONENTS)].sum(axis=1)
    out["sum_error_bp"] = out["components_sum"] - out["net_bp"]
    out["missing_legs"] = (out["ms_d"].isna().astype(int).astype(str) + out["r_ms"].isna().astype(int).astype(str)
                           + (reg & out["mxd_d"].isna()).astype(int).astype(str))
    # latencies (ms). decision and send are the bot's clock; fills are broker execution timestamps.
    out["lat_decision_ms"] = out["t_decision"] - out["t0"]
    out["lat_entry_fill_ms"] = out["entry_ms"] - out["t_send"]
    out["lat_exit_decision_ms"] = (out["t_exit_send"] - out["t1"]).where(reg)
    out["lat_exit_fill_ms"] = out["exit_ms"] - out["t_exit_send"]
    # schema v2 legs (NaN on older trades): send -> broker order created (bot vs broker clock) and the
    # bot-clock leg send -> fill report received
    out["lat_send_to_create_ms"] = out["entry_create_ms"] - out["t_send"]
    out["lat_send_to_fill_recv_ms"] = out["entry_fill_recv_ms"] - out["t_send"]
    out["lat_fill_report_ms"] = out["entry_fill_recv_ms"] - out["entry_fill_broker_ms"]
    out["hold_s"] = (out["exit_ms"] - out["entry_ms"]) / 1000
    out["slots_held"] = ((out["t1"] - out["t0"]) / out["slot_ms"]).round()
    # maker shadow: a resting limit at the touch, filled when the opposite touch traded through within the ttl,
    # exited at the touch one slot later (runner._shadow_quote); taker shadow = touch to touch one slot later.
    mf = out["maker_fill_price"]
    out["maker_shadow_bps"] = (s * (out["taker_exit_shadow"] - mf) / mf * 1e4).where(out["maker_outcome"] == "fill")
    out["entry_hour"] = (out["t0"] // 3_600_000 % 24).astype("Int64")
    out["session"] = out["entry_hour"].map(session_of)
    out["day"] = pd.to_datetime(out["exit_ms"], unit="ms", utc=True).dt.strftime("%Y-%m-%d")
    out["symbol"] = out["symbol_id"].map({41: "XAUUSD", 10026: "BTCUSD"}).fillna(out["symbol_id"].astype(str))
    return out


def session_of(h) -> str:
    if h is None or (isinstance(h, float) and math.isnan(h)) or h is pd.NA:
        return "?"
    h = int(h)
    if h < 7:
        return "asia 00-07"
    if h < 12:
        return "london 07-12"
    if h < 16:
        return "overlap 12-16"
    if h < 21:
        return "ny 16-21"
    return "late 21-24"

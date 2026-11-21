"""Targets from the bot's real entry time, and the 1-minute bot's execution simulated on CFD ticks.

Execution model of ax1m (ctrader_autotrade/config.1m.toml, autotrade/strategy.py, risk.py), with the
timing measured from its journal (state/ax1m, 2026-11-20: decision at slot_end + 2.1 s median, entry
fill at slot_end + 2.75 s median, 2.6-6.6 s range):

* signal at bar close T: BUY if z_poc > 1, SELL if z_poc < -1 (strategy.signal_side);
* taker entry at the observed CFD touch at T + g (ask to buy, bid to sell);
* entry blocked when the spread at entry > 2 x the median spread_median of the last 60 bars
  (risk spread_guard), when T is within 10 min of the daily close (no_entry_before_close; the
  CFD stops ~21:59 UTC, so T in [21:49, 23:10) UTC), or outside a joint CFD/Binance session;
* protective stop at entry +- max(4 x sigma_bar x mid, 3 x spread) (strategy.stop_distance, cap
  200 bp, 60 bp fallback), triggered by the bid (long) / ask (short) and filled at that tick;
* time exit at the next bar close + g at the touch, unless the next bar signals the same side and
  `rollover` is on (rollover_same_side = true): then the exit moves one bar later; an opposite
  signal flips (exit, then enter the other side if allowed).
P&L in bp of the entry price, at traded prices (spread included). size_mult (events_z > 2 -> 0.5)
is reported but does not change bp per trade.
"""
import numpy as np
import pandas as pd

from leadlag.prep import US, in_intervals, interval_id

MIN_US = 60 * US
STOP_K = 4.0
MAX_STOP_BP = 200.0
FALLBACK_STOP_BP = 60.0
SPREAD_STOP_MULT = 3.0
SPREAD_GUARD_X = 2.0
NO_ENTRY_UTC_MIN = (21 * 60 + 49, 23 * 60 + 10)


# --- targets -----------------------------------------------------------------------------------

def targets(T, ticks, iv, entry_us, horizons=(1, 3, 5)):
    """y_h (bp) from T + entry_us; |y_h|; realised vol (bp) of 10 s mid returns over the hold;
    y0_h from T itself (for reference). NaN when the hold leaves the joint session interval."""
    T = np.asarray(T, dtype="int64")
    E = T + entry_us
    out = {}
    l0 = ticks.at(E)
    lT = ticks.at(T)
    ida = interval_id(T - MIN_US, iv)
    for h in horizons:
        X = E + h * MIN_US
        ok = (ida >= 0) & (ida == interval_id(X, iv))
        y = (ticks.at(X) - l0) * 1e4
        out[f"y_{h}"] = np.where(ok, y, np.nan)
        out[f"absy_{h}"] = np.abs(out[f"y_{h}"])
        out[f"y0_{h}"] = np.where(ok, (ticks.at(T + h * MIN_US) - lT) * 1e4, np.nan)
        steps = np.arange(0, h * 6 + 1) * 10 * US
        P = ticks.at((E[:, None] + steps[None, :]).ravel()).reshape(len(E), -1)
        rv = np.sqrt(np.nansum(np.diff(P, axis=1) ** 2, axis=1)) * 1e4
        out[f"rv_{h}"] = np.where(ok, rv, np.nan)
    return pd.DataFrame(out)


# --- bot simulator -------------------------------------------------------------------------------

def _blocked_by_clock(T):
    m = (np.asarray(T) // MIN_US) % 1440
    return (m >= NO_ENTRY_UTC_MIN[0]) & (m < NO_ENTRY_UTC_MIN[1])


def stop_distance(mid, spread, sigma_bar):
    if np.isfinite(sigma_bar) and sigma_bar > 0:
        vol = min(STOP_K * sigma_bar * mid, MAX_STOP_BP / 1e4 * mid)
    else:
        vol = FALLBACK_STOP_BP / 1e4 * mid
    return max(vol, SPREAD_STOP_MULT * spread)


def _first_stop(ticks, t0, t1, side, level):
    """(time, fill price) of the first tick in (t0, t1] that triggers the stop, or None."""
    a = np.searchsorted(ticks.t, t0, side="right")
    b = np.searchsorted(ticks.t, t1, side="right")
    if b <= a:
        return None
    if side > 0:
        px = ticks.bid[a:b]
        hit = np.flatnonzero(px <= level)
    else:
        px = ticks.ask[a:b]
        hit = np.flatnonzero(px >= level)
    if len(hit) == 0:
        return None
    j = a + hit[0]
    return ticks.t[j], (ticks.bid[j] if side > 0 else ticks.ask[j])


def simulate_bot(bars, ticks, iv, entry_us, allow=None, rollover=True, stops=True, start_T=None, end_T=None,
                 bar_us=MIN_US):
    """Trades of the 1-minute bot on `bars` (sorted, full 1-minute grid with bot_side, sigma_bar,
    spread_med_60, T). `allow`: optional boolean array (entry permitted at this bar for its side), the
    B9 filter; rollover is decided by the raw signal. `bar_us`: bar length (5 * MIN_US for the 5-minute
    bot). Returns one row per trade."""
    T = bars["T"].to_numpy()
    side_a = bars["bot_side"].to_numpy()
    sig_a = bars["sigma_bar"].to_numpy()
    med_a = bars["spread_med_60"].to_numpy()
    allow = np.ones(len(T), bool) if allow is None else np.asarray(allow, bool)
    clock_block = _blocked_by_clock(T)
    trades = []
    pos = None   # dict(side, entry_T, entry_t, entry_px, stop_px, exit_T, bars)

    def close(p, t_exit, px, reason):
        pnl = p["side"] * (px - p["entry_px"]) / p["entry_px"] * 1e4
        mid_x = (ticks.at([t_exit], "bid")[0] + ticks.at([t_exit], "ask")[0]) / 2
        trades.append({"entry_T": p["entry_T"], "side": p["side"], "entry_px": p["entry_px"],
                       "exit_t": t_exit, "exit_px": px, "bars": p["bars"], "reason": reason, "pnl_bp": pnl,
                       "gross_mid_bp": p["side"] * (mid_x - p["mid"]) / p["mid"] * 1e4,
                       "spread_entry_bp": p["spread_bp"]})

    def try_enter(i, s):
        if s == 0 or not allow[i] or clock_block[i]:
            return None
        if start_T is not None and T[i] < start_T or end_T is not None and T[i] >= end_T:
            return None
        e = T[i] + entry_us
        if not (in_intervals(np.array([T[i] - bar_us]), iv)[0] and in_intervals(np.array([e + bar_us]), iv)[0]):
            return None
        if interval_id(np.array([T[i] - bar_us]), iv)[0] != interval_id(np.array([e + bar_us]), iv)[0]:
            return None
        bid, ask = ticks.at([e], "bid")[0], ticks.at([e], "ask")[0]
        if not (np.isfinite(bid) and np.isfinite(ask) and ask >= bid > 0):
            return None
        spread = ask - bid
        if np.isfinite(med_a[i]) and med_a[i] > 0 and spread > SPREAD_GUARD_X * med_a[i]:
            return None
        mid = (bid + ask) / 2
        px = ask if s > 0 else bid
        dist = stop_distance(mid, spread, sig_a[i])
        return {"side": s, "entry_T": T[i], "entry_t": e, "entry_px": px,
                "stop_px": px - dist if s > 0 else px + dist, "exit_T": T[i] + bar_us, "bars": 1,
                "spread_bp": spread / mid * 1e4, "mid": mid}

    i = 0
    n = len(T)
    while i < n:
        if pos is not None and T[i] == pos["exit_T"]:
            t_exit = T[i] + entry_us
            if stops:
                hit = _first_stop(ticks, pos["entry_t"] if pos["bars"] == 1 else pos["last_t"], t_exit,
                                  pos["side"], pos["stop_px"])
                if hit is not None:
                    close(pos, hit[0], hit[1], "stop")
                    pos = None
            if pos is not None:
                s = side_a[i]
                same = rollover and s == pos["side"] and in_intervals(np.array([t_exit + bar_us]), iv)[0] \
                    and not clock_block[i]
                if same:
                    pos["exit_T"] += bar_us
                    pos["bars"] += 1
                    pos["last_t"] = t_exit
                    i += 1
                    continue
                px = ticks.at([t_exit], "bid" if pos["side"] > 0 else "ask")[0]
                close(pos, t_exit, px, "time" if s == 0 else ("flip" if s == -pos["side"] else "time"))
                pos = None
        if pos is None:
            pos = try_enter(i, side_a[i])
            if pos is not None:
                pos["last_t"] = pos["entry_t"]
        i += 1
    return pd.DataFrame(trades)


def summarize(tr, days=None):
    if tr is None or len(tr) == 0:
        return {"trades": 0, "hit": np.nan, "mean_bp": np.nan, "t": np.nan, "total_bp": 0.0,
                "max_dd_bp": 0.0, "stop_share": np.nan, "mean_bars": np.nan}
    p = tr["pnl_bp"].to_numpy(float)
    cum = np.cumsum(p)
    dd = float(np.max(np.maximum.accumulate(np.r_[0, cum]) - np.r_[0, cum]))
    sd = p.std(ddof=1) if len(p) > 1 else np.nan
    return {"trades": len(p), "hit": float((p > 0).mean()), "mean_bp": float(p.mean()),
            "t": float(p.mean() / (sd / np.sqrt(len(p)))) if sd and sd > 0 else np.nan,
            "total_bp": float(p.sum()), "max_dd_bp": dd,
            "stop_share": float((tr["reason"] == "stop").mean()), "mean_bars": float(tr["bars"].mean()),
            "gross_mid_bp": float(tr["gross_mid_bp"].mean()) if "gross_mid_bp" in tr else np.nan}


# --- standalone factor strategy ---------------------------------------------------------------

def factor_strategy(T, z, ticks, iv, entry_us, h, thr=1.0):
    """Trade sign(z) when |z| > thr; enter at the touch at T + g, exit at T + g + h bars; no overlap."""
    T = np.asarray(T, dtype="int64")
    z = np.asarray(z, dtype=float)
    out = []
    busy_until = -1
    for i in np.flatnonzero(np.isfinite(z) & (np.abs(z) > thr)):
        if T[i] < busy_until:
            continue
        e, x = T[i] + entry_us, T[i] + entry_us + h * MIN_US
        if interval_id(np.array([T[i] - MIN_US]), iv)[0] < 0 or \
                interval_id(np.array([T[i] - MIN_US]), iv)[0] != interval_id(np.array([x]), iv)[0]:
            continue
        s = 1 if z[i] > 0 else -1
        bi, ai = ticks.at([e], "bid")[0], ticks.at([e], "ask")[0]
        bx, ax = ticks.at([x], "bid")[0], ticks.at([x], "ask")[0]
        pin, pout = (ai, bx) if s > 0 else (bi, ax)
        mid_in, mid_out = (ai + bi) / 2, (ax + bx) / 2
        out.append({"entry_T": T[i], "side": s, "pnl_bp": s * (pout - pin) / pin * 1e4,
                    "gross_bp": s * (mid_out - mid_in) / mid_in * 1e4, "bars": h, "reason": "time"})
        busy_until = T[i] + h * MIN_US
    return pd.DataFrame(out)


# --- B10: delaying the entry ---------------------------------------------------------------------

def delay_gain(T, side, ticks, entry_us, delays_s=(1, 2, 5, 10)):
    """Gain (bp, at traded prices) from entering D s later than T + g, exit unchanged."""
    T = np.asarray(T, dtype="int64")
    s = np.asarray(side, dtype=float)
    e = T + entry_us
    p0 = np.where(s > 0, ticks.at(e, "ask"), ticks.at(e, "bid"))
    out = {}
    for d in delays_s:
        p1 = np.where(s > 0, ticks.at(e + d * US, "ask"), ticks.at(e + d * US, "bid"))
        out[f"imp_{d}s"] = -s * (p1 - p0) / p0 * 1e4
    return pd.DataFrame(out)

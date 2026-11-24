"""Bar-by-bar backtest of a strategy spec on 1-minute bars, both execution paths (PREREGISTRATION.md 6-7).

Mechanics follow ctrader_autotrade/autotrade/strategy.py: one decision per bar close, taker entry at the
close, abs(z_dir) > entry_z, same-side signal while holding = rollover (exit time moves to now + hold),
opposite signal = flip, otherwise time exit after hold bars; protective stop max(stop_k x sigma_bar x
price, 3 x spread) checked against the next bars' high / low (exit at the stop price); half size when
z_size > size_z; confirm = sign agreement; filter = no entry when z_filter > filter_z.

Paths:
  binance  price = perp close, high / low; cost per round trip = 2 x fee + Binance spread + delay allowance.
  cfd      XAUUSDT: CFD mid / high / low from ct_tick, half the bar spread at entry and exit, commission,
           slippage, delay; entries only while quoting and not within 10 bars before a gap; positions are
           closed on the last bar before a gap. BTCUSDT / ETHUSDT: the perp price path as proxy with the
           journalled CFD spread as a fixed round-trip cost.
"""
import math

import numpy as np
import pandas as pd

from . import registry as R

CLOSE_GUARD = 10     # bars before a CFD gap without entries (bot no_entry_before_close_min)


def path_arrays(F, symbol, path, binance_spread_bp=float("nan"), fee_bp=R.BINANCE_TAKER_FEE_BP):
    """Arrays of one execution path: price, hi, lo, spread_rel (per bar), tradable, force_exit, fixed_rt_bp."""
    n = len(F)
    if path == "binance":
        px, hi, lo = (F[c].to_numpy(float) for c in ("close", "high", "low"))
        med = np.nanmedian(px) if np.isfinite(px).any() else float("nan")
        sp = binance_spread_bp if np.isfinite(binance_spread_bp) else (
            R.BINANCE_TICK[symbol] / med * 1e4 if np.isfinite(med) else 0.0)
        return dict(price=px, hi=hi, lo=lo, spread=np.full(n, sp / 1e4), tradable=np.isfinite(px),
                    force_exit=np.zeros(n, bool), fixed_rt_bp=2 * fee_bp + R.EXEC_DELAY_RT_BP, spread_bp=sp,
                    proxy=False)
    c = R.CFD[symbol]
    fixed = c["commission_rt_bp"] + c["slip_rt_bp"] + R.EXEC_DELAY_RT_BP
    if c["price_path"] == "cfd_tick":
        px, hi, lo = (F[k].to_numpy(float) for k in ("cfd_mid", "cfd_high", "cfd_low"))
        spread = F["cfd_spread_rel"].to_numpy(float)
        live = np.isfinite(px) & np.isfinite(spread)
        dead = pd.Series(np.logical_not(live).astype(float))
        # a gap within the next CLOSE_GUARD bars (bars i+1 .. i+CLOSE_GUARD); the end of data counts as a gap
        ahead = dead.iloc[::-1].rolling(CLOSE_GUARD, min_periods=1).max().iloc[::-1].shift(-1, fill_value=1.0)
        tradable = live & (ahead.to_numpy() == 0)
        force = live & np.r_[np.logical_not(live[1:]), True]
        return dict(price=px, hi=hi, lo=lo, spread=spread, tradable=tradable, force_exit=force, fixed_rt_bp=fixed,
                    spread_bp=float(np.nanmedian(spread) * 1e4) if live.any() else float("nan"), proxy=False)
    px, hi, lo = (F[k].to_numpy(float) for k in ("close", "high", "low"))
    return dict(price=px, hi=hi, lo=lo, spread=np.zeros(n), tradable=np.isfinite(px), force_exit=np.zeros(n, bool),
                fixed_rt_bp=fixed + c["spread_rt_bp"], spread_bp=c["spread_rt_bp"], proxy=True)


def sigma_bar(park, bars=R.VOL_BARS, minp=R.MIN_VOL_BARS):
    return pd.Series(park).rolling(bars, min_periods=minp).median().to_numpy(float)


def _fin(x, alt):
    return x if np.isfinite(x) else alt


TP_MODES = ("hilo", "through", "close")


def simulate(F, sp, pa, entry_z, tp_r=None, tp_mode="hilo", tp_first=False):
    """Trades (one row per round trip) for one contiguous segment frame F (with z columns) and path arrays pa.

    Optional take-profit (research only; not a registered rule, default off = the registered simulation):
    tp_r: exit at entry +/- tp_r x the stop distance (the same distance the stop uses), reason "take_profit".
    tp_mode: "hilo"     touched by the bar high / low, filled at the TP price (as the stop);
             "through"  the bar must pass the TP by half the spread (fill haircut);
             "close"    checked on the bar close only, exit at the close.
    tp_first: when the stop and the TP are both touched in one bar, take the TP (optimistic bound); default the stop.
    The number of such bars is returned in trades.attrs["tp_stop_same_bar"].
    """
    if tp_mode not in TP_MODES:
        raise ValueError("tp_mode " + str(tp_mode))
    zd = F["z_dir"].to_numpy(float)
    zc, zf, zs = (F[c].to_numpy(float) for c in ("z_confirm", "z_filter", "z_size"))
    has_c, has_f, has_s = ("confirm" in sp["roles"]), ("filter" in sp["roles"]), ("size" in sp["roles"])
    px, hi, lo, spr = pa["price"], pa["hi"], pa["lo"], pa["spread"]
    tradable, force = pa["tradable"], pa["force_exit"]
    sig = sigma_bar(F["park"].to_numpy(float), sp["vol_bars"])
    hold = int(sp["hold_bars"])
    days = pd.to_datetime(F["day"]).to_numpy()
    rows = []
    st = dict(pos=0, e_i=0, e_px=0.0, e_sp=0.0, stop=0.0, tp=float("nan"), size=1.0, exit_at=0)
    same_bar = 0

    def tp_touch(i):
        """TP fill price if the TP is reached on bar i (high / low modes), else None."""
        if tp_r is None or st["pos"] == 0 or tp_mode == "close":
            return None
        h = 0.0
        if tp_mode == "through":
            h = pa["spread_bp"] / 2e4 if pa["proxy"] else _fin(spr[i], st["e_sp"]) / 2
        if st["pos"] > 0:
            return st["tp"] if np.isfinite(hi[i]) and hi[i] >= st["tp"] * (1 + h) else None
        return st["tp"] if np.isfinite(lo[i]) and lo[i] <= st["tp"] * (1 - h) else None

    def close(i, price, reason, sp_out):
        g = st["pos"] * (price / st["e_px"] - 1.0) * 1e4
        cost = (st["e_sp"] + sp_out) / 2 * 1e4 + pa["fixed_rt_bp"]
        rows.append((st["e_i"], i, st["pos"], st["size"], g, cost, g - cost, reason, days[i]))
        st["pos"] = 0

    last_ok = -1
    for i in range(len(zd)):
        pos = st["pos"]
        stop_hit = ((pos > 0 and np.isfinite(lo[i]) and lo[i] <= st["stop"])
                    or (pos < 0 and np.isfinite(hi[i]) and hi[i] >= st["stop"]))
        tp_px = tp_touch(i)
        if stop_hit and tp_px is not None:
            same_bar += 1
        if tp_px is not None and (tp_first or not stop_hit):
            close(i, tp_px, "take_profit", _fin(spr[i], st["e_sp"]))
        elif stop_hit:
            close(i, st["stop"], "stop", _fin(spr[i], st["e_sp"]))
        if np.isfinite(px[i]):
            last_ok = i
        if st["pos"] != 0 and (np.isnan(px[i]) or force[i]):
            j = i if np.isfinite(px[i]) else last_ok
            close(i, px[j], "gap", _fin(spr[j], st["e_sp"]))
            continue
        if (tp_r is not None and tp_mode == "close" and st["pos"] != 0
                and (px[i] >= st["tp"] if st["pos"] > 0 else px[i] <= st["tp"])):
            close(i, px[i], "take_profit", _fin(spr[i], st["e_sp"]))
        side = 0
        z = zd[i]
        if tradable[i] and np.isfinite(z) and abs(z) > entry_z:
            side = 1 if z > 0 else -1
            if has_c and (np.isnan(zc[i]) or np.sign(zc[i]) != side):
                side = 0
            if has_f and np.isfinite(zf[i]) and zf[i] > sp["filter_z"]:
                side = 0
        if st["pos"] != 0:
            if side == st["pos"]:
                st["exit_at"] = i + hold
                continue
            if side == -st["pos"]:
                close(i, px[i], "flip", _fin(spr[i], st["e_sp"]))
            elif i >= st["exit_at"]:
                close(i, px[i], "time", _fin(spr[i], st["e_sp"]))
                continue
            else:
                continue
        if side != 0:
            s = sig[i]
            if np.isfinite(s) and s > 0:
                dist = min(sp["stop_k"] * s, sp["max_stop_bp"] / 1e4)
            else:
                dist = sp["fallback_stop_bp"] / 1e4
            e_sp = _fin(spr[i], 0.0)
            dist = max(dist, 3 * e_sp)
            tp_d = (tp_r * dist) if tp_r is not None else float("nan")
            st.update(pos=side, e_i=i, e_px=px[i], e_sp=e_sp, exit_at=i + hold,
                      stop=px[i] * (1 - dist) if side > 0 else px[i] * (1 + dist),
                      tp=px[i] * (1 + tp_d) if side > 0 else px[i] * (1 - tp_d),
                      size=0.5 if (has_s and np.isfinite(zs[i]) and zs[i] > sp["size_z"]) else 1.0)
    if st["pos"] != 0 and last_ok >= 0:
        close(last_ok, px[last_ok], "end", _fin(spr[last_ok], st["e_sp"]))
    cols = ["entry_i", "exit_i", "side", "size", "gross_bp", "cost_bp", "net_bp", "reason", "day"]
    out = pd.DataFrame(rows, columns=cols)
    out.attrs["tp_stop_same_bar"] = same_bar
    return out


def metrics(trades, n_days, ann_days, draws=R.BOOTSTRAP_DRAWS, seed=R.SEED):
    """Per-trade and per-day statistics with a day-block bootstrap of the mean net bp/trade and per day."""
    out = dict(trades=int(len(trades)), days=int(n_days))
    if len(trades) == 0:
        return out
    w = trades["size"].to_numpy(float)
    g, net = trades["gross_bp"].to_numpy(float), trades["net_bp"].to_numpy(float)
    wn = w * net
    sd_t = wn.std(ddof=1) if len(wn) > 1 else 0.0
    out.update(gross_bp=float((w * g).sum() / w.sum()), net_bp=float(wn.sum() / w.sum()),
               cost_bp=float((w * trades["cost_bp"].to_numpy(float)).sum() / w.sum()),
               hit_rate=float((net > 0).mean()), sharpe_trade=float(wn.mean() / sd_t) if sd_t > 0 else None,
               stops_share=float((trades["reason"] == "stop").mean()),
               trades_per_day=float(len(trades) / max(n_days, 1)),
               turnover_rt_per_day=float(w.sum() / max(n_days, 1)),
               avg_hold_bars=float((trades["exit_i"] - trades["entry_i"]).mean()))
    dkey = pd.to_datetime(trades["day"]).to_numpy()
    daily = pd.Series(wn).groupby(dkey).sum()
    out["days_traded"] = int(len(daily))
    out["daily_mean_bp"] = float(daily.sum() / max(n_days, 1))
    sd = float(daily.std(ddof=1)) if len(daily) > 1 else float("nan")
    out["sharpe_daily_ann"] = float(daily.mean() / sd * math.sqrt(ann_days)) if np.isfinite(sd) and sd > 0 else None
    out["positive_days_share"] = float((daily > 0).mean())
    cum = np.r_[0.0, np.cumsum(wn)]
    out["max_drawdown_bp"] = float((np.maximum.accumulate(cum) - cum).max())
    out["total_net_bp"] = float(cum[-1])
    month = pd.to_datetime(trades["day"]).dt.strftime("%Y-%m").to_numpy()
    mon = pd.DataFrame(dict(m=month, wn=wn, w=w)).groupby("m").agg(wn=("wn", "sum"), w=("w", "sum"), n=("w", "size"))
    out["by_month"] = dict((k, dict(trades=int(r.n), net_bp=float(r.wn / r.w))) for k, r in mon.iterrows())
    rng = np.random.default_rng(seed)
    ud, inv = np.unique(dkey, return_inverse=True)
    sum_wn, sum_w = np.bincount(inv, wn), np.bincount(inv, w)
    idx = rng.integers(0, len(ud), size=(draws, len(ud)))
    per_trade = sum_wn[idx].sum(axis=1) / sum_w[idx].sum(axis=1)
    per_day = sum_wn[idx].sum(axis=1) / max(n_days, 1)
    lo_q = 1 - R.CI_LEVEL
    out["boot"] = dict(draws=draws, level=R.CI_LEVEL, net_bp_lo=float(np.quantile(per_trade, lo_q)),
                       net_bp_p05=float(np.quantile(per_trade, 0.05)), net_bp_p95=float(np.quantile(per_trade, 0.95)),
                       daily_lo=float(np.quantile(per_day, lo_q)), daily_p95=float(np.quantile(per_day, 0.95)))
    return out


def run_segment(F, sp, symbol, path, entry_z, binance_spread_bp, fee_bp=R.BINANCE_TAKER_FEE_BP, **tp):
    """tp: optional take-profit keywords of simulate (tp_r, tp_mode, tp_first); none = the registered rules."""
    pa = path_arrays(F, symbol, path, binance_spread_bp, fee_bp)
    tr = simulate(F, sp, pa, entry_z, **tp)
    live_days = pd.Series(pd.to_datetime(F["day"]).to_numpy())[np.isfinite(pa["price"])]
    ann = 252 if symbol == "XAUUSDT" else 365
    m = metrics(tr, int(live_days.nunique()), ann)
    m.update(path=path, entry_z=entry_z, spread_bp=pa["spread_bp"], fixed_rt_bp=pa["fixed_rt_bp"],
             price_proxy=pa["proxy"])
    return m, tr


def choose_entry_z(F_disc, sp, symbol, binance_spread_bp):
    """Discovery only: highest primary-path net bp/trade among grid values with >= MIN_TRADES trades."""
    grid = []
    for z in R.ENTRY_Z_GRID:
        m, _ = run_segment(F_disc, sp, symbol, sp["primary_path"], z, binance_spread_bp)
        grid.append(dict(entry_z=z, trades=m["trades"], net_bp=m.get("net_bp")))
    ok = [g for g in grid if g["trades"] >= R.MIN_TRADES and g["net_bp"] is not None]
    best = max(ok, key=lambda g: (g["net_bp"], -g["entry_z"]))["entry_z"] if ok else R.ENTRY_Z_GRID[0]
    return best, grid

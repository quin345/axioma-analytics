"""F10: Binance-based filters on the two live bots, simulated with the bots' execution
(research/binance1m/econ.simulate_bot; the 5-minute bot with bar_us = 5 min and its own metrics_5m
signal: z of poc_reversion_4h over 48 bars, entry |z| > 1).

Only tiers with real CFD bars can run this (explore, confirm): the bots' signal needs metrics_*m
(SQLite, since 2026-11-05). Tests (registry H54-H59):
  agree/disagree (H54, H56): baseline trades split by sign(feature at entry) == side; one-sided Welch of
      mean pnl(disagree) - mean pnl(agree) > 0, plus the "skip agree" strategy vs the baseline.
  filters (H55, H57, H58, H59): baseline trades split into kept / removed by the filter; one-sided Welch of
      mean pnl(kept) - mean pnl(removed) > 0, plus the filtered strategy (re-simulated) vs the baseline.
"""
import argparse

import numpy as np
import pandas as pd

from binance1m import cfd as C
from binance1m import econ as E
from binance1m import factors as B1F
from binance1m import run as B1R
from binance1m import stats as B1S
from leadlag import prep
from pipeline.features import _rolling_z
from pipeline.timeframe import TF_5M

from . import features as Fx
from .tiers import guard_day_inclusive

US = 1_000_000
MIN_US = 60 * US
ENTRY_US = 2_750_000


def ax1m_build(broker, start, end, db, tier):
    """binance1m frames for the 1-minute bot (archive Binance inputs, Kusto CFD ticks)."""
    guard_day_inclusive(end, tier)
    a = argparse.Namespace(source="archive", broker=broker, start=start, end=end, lag_ms=250, lag_sens_ms=[],
                           entry_s=2.75, metrics_lag_s=60, db=db)
    frames, ticks, iv, meta = B1R.build(a)
    F = frames[250]
    return F[F["in_range"].astype(bool)].reset_index(drop=True), ticks, iv, meta


def bars5_build(broker, start, end, db, ticks, tier):
    """metrics_5m bars with the 5-minute bot's signal and Binance factors at each 5-minute close."""
    guard_day_inclusive(end, tier)
    b = C.load_bars(db, broker, start, end, tf=TF_5M)
    b = b[b["in_range"].astype(bool)].reset_index(drop=True)
    T = b["T"].to_numpy()
    tfi = np.full(len(T), np.nan)
    basis = np.full(len(T), np.nan)
    for d, X in B1R.archive_days(start, end):
        if X is None:
            continue
        d0 = d.value // 1000
        sel = (T >= d0) & (T < d0 + 86400 * US)
        if not sel.any():
            continue
        A = T[sel] - 250_000
        tfi[sel] = B1F.trade_flow(X["trades"], A, windows_s=(300,))["tfi_vol_300s"]
        bn = prep.prev_tick(X["bn_mid"]["t_us"].to_numpy(), X["bn_mid"]["lmid"].to_numpy(), A)
        basis[sel] = (bn - ticks.at(T[sel])) * 1e4
    b["tfi_vol_5m"] = tfi
    b["basis_bp"] = basis
    b["basis_z60"] = _rolling_z(pd.Series(basis), TF_5M.zwindow).to_numpy()
    return b


def release_block(T, minutes=5):
    """True if T is within [release, release + minutes) of a scheduled US release (features.masks)."""
    m = np.asarray(T, "int64") // MIN_US - 1
    out = np.zeros(len(m), bool)
    for k in range(minutes):
        out |= Fx.masks(m - k)["ev_macro_T"]
    return out


def reopen_block(T, ticks, minutes=15, gap_min=20):
    t = ticks.t
    g = np.flatnonzero(np.diff(t) >= gap_min * MIN_US)
    opens = t[g + 1]
    k = np.searchsorted(opens, T, side="right") - 1
    return (k >= 0) & (np.asarray(T) - opens[np.clip(k, 0, None)] < minutes * MIN_US)


def _feature_at(bars, col, T):
    s = pd.Series(bars[col].to_numpy(), index=bars["T"].to_numpy())
    s = s[~s.index.duplicated()]
    return s.reindex(T).to_numpy()


def agree_test(bars, base, col, name, sim):
    f = _feature_at(bars, col, base["entry_T"].to_numpy()) if len(base) else np.array([])
    side = base["side"].to_numpy() if len(base) else np.array([])
    agree, dis = np.sign(f) == side, np.sign(f) == -side
    t, p2 = B1S.welch(base["pnl_bp"][dis], base["pnl_bp"][agree]) if len(base) else (np.nan, np.nan)
    p = p2 / 2 if np.isfinite(t) and t > 0 else (1 - p2 / 2 if np.isfinite(t) else np.nan)
    allow = ~(np.sign(bars[col].to_numpy()) == bars["bot_side"].to_numpy())
    filt = sim(allow)
    sb, sf = E.summarize(base), E.summarize(filt)
    return {"test": name, "feature": col, "n_base": sb["trades"], "base_bp": sb["mean_bp"],
            "n_agree": int(agree.sum()), "agree_bp": float(base["pnl_bp"][agree].mean()) if agree.any() else np.nan,
            "n_disagree": int(dis.sum()), "disagree_bp": float(base["pnl_bp"][dis].mean()) if dis.any() else np.nan,
            "welch_t": t, "p_one_sided": p, "filtered_n": sf["trades"], "filtered_bp": sf["mean_bp"],
            "delta_bp": (sf["mean_bp"] - sb["mean_bp"]) if sf["trades"] else np.nan}


def filter_test(bars, base, allow, name, sim):
    a = pd.Series(allow, index=bars["T"].to_numpy())
    a = a[~a.index.duplicated()]
    keep = a.reindex(base["entry_T"].to_numpy()).fillna(True).to_numpy(bool) if len(base) else np.array([], bool)
    t, p2 = B1S.welch(base["pnl_bp"][keep], base["pnl_bp"][~keep]) if len(base) else (np.nan, np.nan)
    p = p2 / 2 if np.isfinite(t) and t > 0 else (1 - p2 / 2 if np.isfinite(t) else np.nan)
    filt = sim(allow)
    sb, sf = E.summarize(base), E.summarize(filt)
    return {"test": name, "n_base": sb["trades"], "base_bp": sb["mean_bp"], "n_kept": int(keep.sum()),
            "kept_bp": float(base["pnl_bp"][keep].mean()) if keep.any() else np.nan, "n_removed": int((~keep).sum()),
            "removed_bp": float(base["pnl_bp"][~keep].mean()) if (~keep).any() else np.nan,
            "welch_t": t, "p_one_sided": p, "filtered_n": sf["trades"], "filtered_bp": sf["mean_bp"],
            "delta_bp": (sf["mean_bp"] - sb["mean_bp"]) if sf["trades"] else np.nan}


def run_all(broker, start, end, db, tier, log=print):
    F1, ticks, iv, meta = ax1m_build(broker, start, end, db, tier)
    log(f"ax1m bars {len(F1)}, valid {int(F1['valid'].sum())}")
    end_T1 = int(F1["T"].max()) + MIN_US
    sim1 = lambda allow: E.simulate_bot(F1, ticks, iv, ENTRY_US, allow=allow, end_T=end_T1)   # noqa: E731
    base1 = sim1(None)
    rows = [agree_test(F1, base1, "tfi_vol_60s", "H54 ax1m agree vs disagree (60 s TFI)", sim1),
            filter_test(F1, base1, ~(F1["bn_act_vol_z"].to_numpy() > 2), "H55 ax1m skip bn_act_vol_z > 2", sim1),
            filter_test(F1, base1, ~release_block(F1["T"].to_numpy()), "H58 ax1m block 5 min after releases", sim1),
            filter_test(F1, base1, ~reopen_block(F1["T"].to_numpy(), ticks), "H59 ax1m block 15 min after reopen", sim1)]
    out = {"ax1m": base1}
    try:
        B5 = bars5_build(broker, start, end, db, ticks, tier)
        log(f"5m bars {len(B5)}, signals {int((B5['bot_side'] != 0).sum())}")
        end_T5 = int(B5["T"].max()) + 5 * MIN_US
        sim5 = lambda allow: E.simulate_bot(B5, ticks, iv, ENTRY_US, allow=allow, end_T=end_T5,   # noqa: E731
                                            bar_us=5 * MIN_US)
        base5 = sim5(None)
        rows += [agree_test(B5, base5, "tfi_vol_5m", "H56 5m bot agree vs disagree (5 min TFI)", sim5),
                 filter_test(B5, base5, np.sign(B5["basis_z60"].to_numpy()) == B5["bot_side"].to_numpy(),
                             "H57 5m bot enter only if basis z agrees", sim5),
                 filter_test(B5, base5, ~release_block(B5["T"].to_numpy()), "H58 5m bot block 5 min after releases", sim5),
                 filter_test(B5, base5, ~reopen_block(B5["T"].to_numpy(), ticks), "H59 5m bot block 15 min after reopen", sim5)]
        out["bot5m"] = base5
    except Exception as e:            # 5m bars missing for a broker: report, do not fail the 1m tests
        log(f"5m bot overlays skipped: {e}")
    return pd.DataFrame(rows), out, (F1, ticks, iv)

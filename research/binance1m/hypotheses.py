"""Pre-registered hypotheses: Binance XAUUSDT factors for the 1-minute XAUUSD CFD autotrader.

PRE-REGISTRATION. Fixed 2026-11-20 (UTC), before any factor in this package was scored. Data
looked at beforehand: file layouts and units only (column names, timestamp units, row counts,
metrics_1m coverage per day), the bot's live journal for its execution timing (entry fill at
slot_end + 2.75 s median, holds extended by same-side rollover, 7 of 23 exits by stop), and the
reports of the earlier lead-lag study (research/leadlag/INTERPRETATION.md). Edits after the first
scoring run are listed in CHANGES at the bottom, with the reason; none may re-sign a factor.

Notation
--------
T   slot_end of a CFD 1-minute bar (the bar the bot decides on).
L   availability lag, 250 ms by default (`--lag-ms`): a Binance observation is usable at T only if
    its Binance timestamp is <= T - L. This covers the measured broker-clock offsets (acgmarkets
    stamps ~150-200 ms early, icmarketssc ~0 ms; research/leadlag/INTERPRETATION.md). Sensitivity:
    1 s and 2 s.  A = T - L is the information cut-off.
g   entry delay after T, 2.75 s by default (`--entry-s`): the median fill time of the live 1-minute
    bot (account 48664595, ax1m journal 2026-11-20). Sensitivity 2.0 s and 3.5 s.
Targets  y_h = 1e4 * (log mid_CFD(T + g + h*60 s) - log mid_CFD(T + g)), h = 1, 3, 5 bars, CFD mid by
    previous tick on the broker stamp. Volatility target (B8): |y_h| and the realised volatility of
    10 s CFD mid returns over (T+g, T+g+h*60 s].
Controls (every regression and every partial IC): the CFD's own lagged returns cfd_ret_1 and
    cfd_ret_3 (bars), poc_dist_60, range_pos_12 and events_z (research/pipeline/features.py, TF_1M).
    B8 additionally controls current CFD realised_vol_pct.

Direction: every signal is oriented so that a POSITIVE value predicts a HIGHER target. A strong
result in the other direction counts against the hypothesis; it is never flipped after the fact.

The hypotheses
--------------
B1  Price lead. bn_ret_{5,15,30,60}s = Binance mid log return over (A - w, A]. Archive mid = the
    touch-mid proxy from aggTrades (leadlag.prep.binance_touch_mid); live = bn_book_ticker mid.
    Direction +. Expected ~0 (the lead-lag study found effects decaying within 5-30 s).
B2  Trade-flow imbalance over (A - w, A], w = 15 s, 60 s, 300 s: tfi_vol (signed taker volume / total)
    and tfi_cnt (signed aggTrade count / total). Direction +.
B3  Large takers in the last 60 s: (a) big_flow = signed size of taker orders (same ms + side
    aggTrades grouped, leadlag.ofi.taker_events) at or above the PREVIOUS UTC day's 99th size
    percentile, divided by total volume in the window; (b) sweep_flow = signed count of taker orders
    that walked >= 2 price levels, divided by the number of taker orders. Direction +.
B4  Depth imbalance from the latest archived bookDepth snapshot with time + 1 s <= A:
    (bid depth - ask depth) / (sum) within +-0.2 %, +-1 %, +-2 % bands. Direction + (more resting bids,
    price up). Live: bn_book_l5 5-level depth imbalance (10-level bn_book_l2 before 2026-11-21, read as 5) and multi-level OFI over 60 s (same sign).
B5  Basis convergence. basis = 1e4 * (log mid_BN(A) - log mid_CFD(T)) (CFD mid at its bar close);
    signal = rolling z over 60 bars (min 15) of the basis. Direction +: a Binance-rich basis is
    closed by the CFD moving up.
B6  Crowding reversion. premium = Binance premiumIndex (perp vs index) 1-minute kline close; signal =
    MINUS the z-score of its trailing 60-minute mean against the trailing 1440 bars (min 360). Klines
    are used only once closed (close_time + 1 ms <= A), so the current minute's kline is never used.
    Direction: high premium (crowded longs) -> lower CFD return, hence the minus. The 8-hourly funding
    rate (REST) has ~45 prints in the window: reported descriptively, not scored.
B7  Open-interest flow. Latest 5-minute `metrics` row with create_time + 60 s <= A (sensitivity +300 s).
    CORRECTION 2026-11-21: a metrics row stamped X describes [X, X+5 min), so +60 s leaked up to 4 min of the
    future; the code default is now +360 s. The B7 result (null) predates the fix and is void; B7 was never
    a candidate:
    signal = z(dlog OI over the last 5 min, 60 bars) * sign(Binance return over the same 5 min).
    Direction +: OI building with the move = new positioning in that direction, continuation.
B8  Activity -> volatility. bn_act_vol_z / bn_act_cnt_z = rolling z (60 bars) of log taker volume /
    log trade count over (A - 60 s, A]. Target: |y_h| and CFD realised vol over the hold, controlling
    current CFD realised_vol_pct and events_z. Direction +. Compared head to head with events_z.
B9  Filter on the live strategy. Replicates ax1m: z_poc = rolling z (60, min 15) of
    hyp_poc_reversion_1h = -poc_dist_60 (research pipeline code path used by the bot), BUY if
    z_poc > 1, SELL if z_poc < -1. Agreement = sign(factor) == trade side for three factors fixed now:
    primary B9a tfi_vol_60s, secondary B9b bn_ret_60s and B9c B5's basis z. Tests (holdout only): mean
    net bp per trade AGREE vs DISAGREE (Welch t), and the filtered strategy (agree only; and the
    complement "skip agree") vs the baseline. Simulator = the bot's execution (see econ.py).
B10 Entry timing. For bars where the bot signals: x = side * Binance mid move over (T, T + g - L]
    (what the bot can see when it would enter) and over (T, T + N - L] for N = 1, 2 s. Target:
    improvement from delaying entry by D = 1, 2, 5, 10 s, imp_D = -side * 1e4 * (log mid_CFD(T+g+D) -
    log mid_CFD(T+g)) adjusted for the spread at both instants (taker price, not mid). Direction:
    signal = -x (Binance already moved with the trade -> the CFD follows -> waiting is worse).
Extra (pre-registered the same way)
B11 Binance-vs-CFD bar divergence: div = bn_ret_60s - cfd_ret_60s (bp, both up to their cut-off).
    Direction +: a CFD that under-moved the common price over the bar catches up. (B5 measures the
    level of the gap, B11 its change over the last bar.)

Protocol (research/pipeline/screen.py conventions, adapted to one instrument per run)
-----------------------------------------------------------------------------------
* Chronological split at the 0.6 quantile of bars with data; discovery ends 60 minutes (embargo)
  before the cut.
* Block rank IC per 1-hour block (MIN_BLOCK_OBS 12), t across blocks, one-sided p in the registered
  direction. Raw IC and partial IC (OLS residuals of signal and target on the controls).
* BH q over every (factor variant x horizon) of B1-B8, B11 on discovery, on the partial IC p.
  Selection: per hypothesis, its best (variant, horizon) by discovery partial-IC t; eligible if
  q <= 0.10 and the partial IC has the registered sign in every session (asia/london/newyork) with
  >= 3 blocks (the screen's per-instrument sign vote, applied to sessions since a run has one
  instrument). Every eligible hypothesis is confirmed on holdout at its frozen variant and horizon;
  confirmed needs one-sided p < 0.05 / N (Bonferroni over the N picks).
* Incremental regressions: y_h on the standardised factor plus controls, Newey-West HAC t with
  h + 1 lags (overlapping targets), on discovery and holdout.
* Walk-forward by day: expanding window (>= 3 training days), OOS R^2 of controls-only vs
  controls + factor, OOS incremental IC.
* Economics (holdout): standalone taker strategy on the factor's rolling z (|z| > 1, hold h bars,
  non-overlapping, entry/exit at the observed CFD touch at T + g and T + g + h*60 s); B9 with the
  bot simulator.

CHANGES (after pre-registration; reason recorded before the run that uses them)
-------------------------------------------------------------------------------
2026-11-20  B4: the brief listed +-0.5 %; the XAUUSDT bookDepth archive has no +-0.5 % band (bands are
            +-0.2, +-1..5 %), so +-2 % replaces it. Fixed before any scoring.
2026-11-20  After the first archive run (16:45 UTC): B8's screen had scored only |y_h| although the
            registration above names both |y_h| and the hold's realised volatility (rv_h). rv_h is
            added as the second B8 target in the screen (BH now also counts those 3 tests). No other
            factor, direction, horizon or threshold changed. Reporting-only addition: the bot
            simulator also records the mid-to-mid (gross) P&L per trade, so the result can be restated
            at icmarketssc's spread (~0.19 bp round trip) instead of acgmarkets' (~0.55 bp).
"""
from dataclasses import dataclass, field
from typing import Tuple

PREREGISTERED_ON = "2026-11-20"
HORIZONS = (1, 3, 5)
CONTROLS = ("cfd_ret_1", "cfd_ret_3", "poc_dist_60", "range_pos_12", "events_z")
VOL_CONTROLS = CONTROLS + ("realised_vol_pct",)


@dataclass(frozen=True)
class Hypothesis:
    key: str
    statement: str
    variants: Tuple[str, ...]        # factor columns (all oriented: + predicts a higher target)
    target: str = "ret"              # "ret" (y_h) or "vol" (|y_h| and rv_h, realised vol over the hold)
    scored: bool = True              # False: B9/B10 have their own tests
    sources: Tuple[str, ...] = ("archive", "questdb")
    notes: str = ""
    live_variants: Tuple[str, ...] = field(default_factory=tuple)   # questdb-only extra columns


HYPOTHESES = (
    Hypothesis("B1", "Binance return over the last 5-60 s of the bar leads the CFD.",
               ("bn_ret_5s", "bn_ret_15s", "bn_ret_30s", "bn_ret_60s")),
    Hypothesis("B2", "Binance taker-flow imbalance predicts the CFD.",
               ("tfi_vol_15s", "tfi_vol_60s", "tfi_vol_300s", "tfi_cnt_15s", "tfi_cnt_60s", "tfi_cnt_300s")),
    Hypothesis("B3", "Large Binance taker orders / sweeps in the last minute predict the CFD.",
               ("big_flow_60s", "sweep_flow_60s")),
    Hypothesis("B4", "Binance resting-depth imbalance predicts the CFD.",
               ("depth_imb_0p2", "depth_imb_1", "depth_imb_2"),
               live_variants=("l2_depth_imb_10", "l2_mlofi_60s")),
    Hypothesis("B5", "A Binance-rich basis (rolling z) is closed by the CFD moving up.", ("basis_z",)),
    Hypothesis("B6", "A crowded (high) perp premium predicts lower CFD returns.", ("neg_premium_z",)),
    Hypothesis("B7", "OI building with the move predicts continuation.", ("oi_flow",),
               sources=("archive",)),
    Hypothesis("B8", "Binance activity predicts CFD volatility beyond events_z.",
               ("bn_act_vol_z", "bn_act_cnt_z"), target="vol"),
    Hypothesis("B9", "Binance agreement with the bot's trade side changes its P&L.",
               ("tfi_vol_60s", "bn_ret_60s", "basis_z"), scored=False),
    Hypothesis("B10", "Binance move after slot_end predicts the gain from delaying entry.",
               ("x_entry",), scored=False),
    Hypothesis("B11", "A CFD that under-moved Binance over the bar catches up.", ("div_60s",)),
)

BY_KEY = {h.key: h for h in HYPOTHESES}
B9_FILTERS = (("B9a", "tfi_vol_60s"), ("B9b", "bn_ret_60s"), ("B9c", "basis_z"))
B10_DELAYS_S = (1, 2, 5, 10)
B10_WINDOWS_S = (1, 2)            # plus the full (T, T+g-L] window


def scored(source="archive"):
    """(hypothesis, factor column) pairs that enter the screen for `source`."""
    out = []
    for h in HYPOTHESES:
        if not h.scored or source not in h.sources:
            continue
        cols = h.variants if source == "archive" else tuple(
            v for v in h.variants if not v.startswith("depth_imb")) + h.live_variants
        out += [(h, c) for c in cols]
    return out

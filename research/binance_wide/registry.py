"""Pre-registered hypotheses: can Binance data predict the XAUUSD CFD (returns, volatility, spread,
liquidity, gaps)?

PRE-REGISTRATION. Fixed 2026-11-20 (UTC, before 23:59), before any hypothesis of this package was
scored on any tier. Looked at beforehand: (a) the two earlier studies' reports (research/leadlag,
research/binance1m: 2026-11-05..19 acgmarkets, i.e. the exploratory window below); (b) archive
layouts, units and coverage only (file lists, column names, timestamp units); (c) ONE descriptive
fact about the Binance index: XAUUSDT indexPriceKlines do not change on Saturday, on Sunday before
23:00 UTC and 22:00-23:00 UTC on weekdays (January 2026), i.e. the index is a spot-gold composite
that freezes when spot gold (and the CFD) is shut. That fact is what makes the index usable as a
proxy target for Tier A (below); no relation between any feature and any target was looked at.
Changes after this date go to CHANGES at the bottom with the reason, before the run that uses
them; no change may flip a registered sign or move a hypothesis into the sealed confirmation set
on the basis of confirmation-tier data.

Tiers (the confirmation design; see PREREGISTRATION.md for the long form)
------------------------------------------------------------------------
explore   2026-11-05 .. 2026-11-20 (CFD: Kusto acgmarkets/136, icmarketssc/41 from 11-20; SQLite
          bars). Screened twice already: EXPLORATORY ONLY, never evidence.
proxy     Tier A-proxy, 2025-12-11 .. 2026-10-31. No CFD data exists here (unless ct_tick lands,
          see `cfd`), so the target is the Binance XAUUSDT INDEX price (spot-gold composite, 1-minute
          kline closes, frozen when spot is closed). Discovery 2025-12-11 .. 2026-07-31, embargo
          1 day, validation 2026-08-02 .. 2026-10-31. Only hypotheses whose feature does not use the
          index itself and whose target the index can stand in for (return, |return|, realised vol,
          reopen gap/drift) are scored here; spread / tick-rate / bot-overlay hypotheses are not.
          Proxy caveat: the index may lag the CFD by seconds; every proxy return target therefore
          starts one full minute after T (`skip=1`), and the zero-skip version is reported only.
cfd       Tier A, 2025-12-11 .. 2026-10-31 on real CFD ticks (QuestDB ct_tick), if the backfill
          lands: same split as proxy; replaces proxy for every hypothesis it can score.
confirm   Tier B: data from 2026-11-21 00:00 UTC (SEAL-1) or from the UTC day after the seal that
          adds a hypothesis (SEAL-2+), up to the sealed confirmation date. Read only by
          `run.py --tier confirm`, which refuses to run before that date and checks the seal hash.

Clock (no look-ahead)
---------------------
T   close of a 1-minute bar (a minute boundary, UTC). The bots decide at ~T + 2.1 s and fill at
    ~T + 2.75 s (ax1m journal). Decision time D = T + 2.0 s; Binance data are usable if stamped
    <= A = D - L, L = 250 ms (sensitivity 1 s, 2 s; i.e. A >= T for every L <= 2 s).
    Binance inputs are aggregated into 1-minute buckets [t, t + 60 s); the bucket ending at T is
    complete at T (kline close_time = T - 1 ms, + 1 ms) so it is usable at A for every L <= 2 s.
    Robustness ("stale1"): every Binance feature recomputed from buckets ending <= T - 60 s.
    metrics (5-minute): usable when create_time + 60 s <= A (sensitivity + 300 s).  [SUPERSEDED 22:35 UTC:
    create_time is the window START; usable at create_time + 5 min + 60 s. See CHANGES.]
    bookDepth snapshot: t + 1 s <= A, age <= 120 s.  Funding print: fundingTime <= A.
CFD targets start at E = T + 2.75 s (the fill), mid by previous tick. Proxy targets start at the
    index close of the bucket ending T + 60 s (skip 1 bar).

Targets (h = 1, 5, 15, 60 minutes; "own" = the target price: CFD mid or the proxy index)
--------------------------------------------------------------------------------------
ret_h     1e4 * log(own(E + h) / own(E)).                         sign of the hypothesis applies
absret_h  |ret_h|.
rv_h      realised vol over the hold: sqrt(sum of squared 10 s own-mid log returns) (CFD) or of
          1-minute index returns (proxy; h >= 5 only), bp.
spr_h     CFD only: mean spread (bp of mid) over 10 s samples in (E, E + h] minus the spread at T.
tick_h    CFD only: log(1 + number of CFD quote updates in (E, E + h]).
Event targets (F7, F9 sessions): see the hypotheses.

Controls (every partial IC / regression)
----------------------------------------
ret targets:  own_ret_1, own_ret_5, own_ret_15 (own log returns ending at T, bp).
vol targets:  own_absret_1, own_rv_15, own_rv_60 (1-minute own returns ending at T) and seas_vol
              (mean own |1-minute return| at the same UTC hour over the previous 20 days).
spread/tick:  own_spr_0 (spread at T, bp), own_spr_med60, own_tick_15 (log ticks over 15 min).
F10 overlays: the bot's own simulator and features (research/binance1m: econ.simulate_bot).

Direction. `sign` = +1: a higher feature predicts a higher target (features are oriented so that
this is true, e.g. "neg_prem_z"); -1 is not used; 0 = two-sided (the economic sign is genuinely
ambiguous; stated per hypothesis). A significant result against a +1 sign counts AGAINST the
hypothesis; it is never flipped.

Statistics (stats.py)
---------------------
Per test (hypothesis x variant x target x horizon): partial rank IC per 1-hour block (house
screen), averaged per UTC day, t across days (day clusters; p one-sided for sign +1, two-sided for
sign 0); Newey-West HAC slope t (lags h + 1); walk-forward by month (expanding) OOS dR2 and IC.
Event tests (F7, F9): Spearman and OLS with HC3 errors across events, bootstrap by event.
Multiple testing, hierarchical: test p-values -> hypothesis p by Simes over its tests -> BH
(q = 0.10) across hypotheses within the discovery slice; family-wise counts are reported; effective
number of tests = Li-Ji eigenvalue count of the feature correlation matrix. Validation slice:
the hypothesis's best discovery cell, frozen, must have the registered sign and one-sided p <
0.05, and walk-forward OOS IC > 0. Candidates for the sealed confirmation set are drawn only from
hypotheses passing discovery BH and validation, ranked by validation t and by deployability.

Confirmation (sealed; sealed/*.json, hash in PREREGISTRATION.md)
-----------------------------------------------------------------
At most K = 15 hypotheses over all seals, fixed now: alpha per hypothesis = 0.05 / 15 = 0.00333
(one-sided in the registered direction), whatever the final number sealed. Each sealed entry fixes
the exact feature, target, horizon, controls, statistic, data window, broker and pass rule.
"""
from dataclasses import dataclass, field
from typing import Tuple

PREREGISTERED_ON = "2026-11-20"
HORIZONS = (1, 5, 15, 60)
K_CONFIRM = 15
ALPHA_CONFIRM = 0.05 / K_CONFIRM
BH_Q = 0.10

RET_CONTROLS = ("own_ret_1", "own_ret_5", "own_ret_15")
VOL_CONTROLS = ("own_absret_1", "own_rv_15", "own_rv_60", "seas_vol")
SPR_CONTROLS = ("own_spr_0", "own_spr_med60", "own_tick_15")

# split of Tier A (proxy or cfd)
TIER_A = ("2025-12-11", "2026-10-31")
DISCOVERY = ("2025-12-11", "2026-07-31")
VALIDATION = ("2026-08-02", "2026-10-31")      # 2026-08-01 = 1-day embargo
EXPLORE = ("2026-11-05", "2026-11-20")
TIER_B_START = "2026-11-21"


@dataclass(frozen=True)
class Hypothesis:
    key: str
    family: str
    statement: str
    variants: Tuple[str, ...]             # feature columns
    targets: Tuple[str, ...] = ("ret",)   # ret / absret / rv / spr / tick, or event targets
    horizons: Tuple[int, ...] = HORIZONS
    sign: int = 1                         # +1 one-sided, 0 two-sided
    kind: str = "panel"                   # panel / event / overlay
    tiers: Tuple[str, ...] = ("proxy", "cfd", "explore", "confirm")
    mask: str = ""                        # panel rows used (see features.MASKS)
    rationale: str = ""


P, C, X = ("proxy", "cfd", "explore", "confirm"), ("cfd", "explore", "confirm"), ("explore", "confirm")
VOLT = ("absret", "rv")

HYPOTHESES = (
    # ---------------- F1 price lead / de-noising ------------------------------------------
    Hypothesis("H01", "F1", "Binance perp return over the last w minutes predicts the CFD (lead / continuation).",
               ("bn_ret_1m", "bn_ret_5m", "bn_ret_15m"), rationale=(
                   "Seconds-level lead is ~0 (lead-lag study); a residual minute-level lead would show here. Expected small.")),
    Hypothesis("H02", "F1", "CFD under-moving Binance over w minutes catches up (divergence).",
               ("div_1m", "div_5m", "div_15m"), rationale=(
                   "De-noising: B11 had the right sign (holdout pIC 0.029). Proxy: divergence vs the index.")),
    Hypothesis("H03", "F1", "A rich Binance perp vs the CFD (basis z) is closed by the CFD moving up.",
               ("basis_z60", "basis_z240"), rationale="B5 holdout pIC 0.044 but not picked in discovery."),
    Hypothesis("H04", "F1", "Binance INDEX (spot composite) above the CFD mid predicts the CFD moving up.",
               ("idxgap_z60", "idxgap_z240"), tiers=C, rationale=(
                   "The index aggregates spot venues; if the CFD LP quotes lag them the gap closes. Index-vs-index is 0 on proxy.")),
    Hypothesis("H05", "F1", "Slow Binance trend (60/240 min) continues in the CFD.",
               ("bn_ret_60m", "bn_ret_240m"), horizons=(15, 60), rationale="Time-series momentum in a 24/7 venue."),
    # ---------------- F2 taker flow --------------------------------------------------------
    Hypothesis("H06", "F2", "Taker volume imbalance over w minutes predicts the CFD.",
               ("tfi_vol_1m", "tfi_vol_5m", "tfi_vol_15m", "tfi_vol_60m"), rationale="B2 extended to 1-60 min."),
    Hypothesis("H07", "F2", "Taker count imbalance (aggTrades) predicts the CFD.",
               ("tfi_cnt_1m", "tfi_cnt_5m", "tfi_cnt_15m"), rationale="Count imbalance is less dominated by a few blocks."),
    Hypothesis("H08", "F2", "Standardised signed taker volume (flow intensity) predicts the CFD.",
               ("sflow_z_1m", "sflow_z_5m"), rationale="Level, not ratio: large flow bursts."),
    Hypothesis("H09", "F2", "Large taker orders (>= previous day's 99th pct size) predict the CFD.",
               ("big_1m", "big_5m", "big_15m"), rationale="Informed traders split less / are larger."),
    Hypothesis("H10", "F2", "Sweeps (taker orders walking >= 2 levels) predict the CFD.",
               ("sweep_1m", "sweep_5m"), rationale="Urgency."),
    Hypothesis("H11", "F2", "Buy-vs-sell average taker order size skew predicts the CFD.",
               ("sizeskew_5m", "sizeskew_15m"), rationale="Size asymmetry as an informed-flow marker."),
    Hypothesis("H12", "F2", "Flow toxicity (VPIN-like) predicts CFD volatility.",
               ("vpin_30m", "vpin_60m"), targets=VOLT, rationale="Easley-Lopez de Prado-O'Hara: toxic flow precedes vol."),
    Hypothesis("H13", "F2", "Binance price impact per unit flow (Kyle lambda) predicts CFD volatility and spread.",
               ("kyle_60m",), targets=VOLT + ("spr",), rationale="Illiquidity on Binance = illiquid gold market."),
    Hypothesis("H14", "F2", "Unabsorbed flow (flow z minus return z) predicts the CFD.",
               ("absorb_5m", "absorb_15m"), rationale="Buying not yet in the price."),
    # ---------------- F3 book ---------------------------------------------------------------
    Hypothesis("H15", "F3", "Archived depth imbalance (+-0.2/1/2 %) predicts the CFD at 1-60 min.",
               ("depth_imb_0p2", "depth_imb_1", "depth_imb_2"), rationale="B4 had raw IC ~0.07 at 5 min; longer horizons untested."),
    Hypothesis("H16", "F3", "Change of depth imbalance over w predicts the CFD.",
               ("ddepth_5m", "ddepth_15m"), rationale="Book OFI at depth-band resolution."),
    Hypothesis("H17", "F3", "Thin Binance book (low +-1 % depth) predicts CFD volatility / spread.",
               ("neg_depth_z",), targets=VOLT + ("spr",), rationale="Thin books move more."),
    Hypothesis("H18", "F3", "Live L2 (10-level imbalance, multi-level OFI, microprice deviation) predicts the CFD.",
               ("l2_depth_imb_10", "l2_mlofi_1m", "l2_micro_dev"), horizons=(1, 5, 15), tiers=X,
               rationale="Live-only (QuestDB since 2026-11-20): cannot be discovered on Tier A; explore + later seal only."),
    Hypothesis("H19", "F3", "Binance L1 spread widening predicts CFD spread / volatility.",
               ("bn_spread_z",), targets=VOLT + ("spr",), horizons=(1, 5, 15), tiers=X,
               rationale="Live-only (bn_book_ticker)."),
    # ---------------- F4 basis / premium / funding -----------------------------------------
    Hypothesis("H20", "F4", "A high perp premium (crowded longs) predicts lower CFD returns.",
               ("neg_prem_z", "neg_prem_bp"), rationale="B6 had the wrong sign in discovery; retested on 10 months."),
    Hypothesis("H21", "F4", "A rising premium over w (perp leading its index) predicts the CFD moving up.",
               ("dprem_5m", "dprem_15m", "dprem_60m"), rationale="Premium jumps = perp moving first."),
    Hypothesis("H22", "F4", "High last funding rate predicts lower CFD returns.",
               ("neg_funding",), horizons=(15, 60), rationale="Crowding; 4-hourly prints."),
    Hypothesis("H23", "F4", "High predicted funding (mean premium since last print) predicts lower CFD returns.",
               ("neg_pred_funding",), horizons=(15, 60), rationale="Positions trimmed before paying."),
    Hypothesis("H24", "F4", "Before a 4-hourly funding print the CFD moves against the predicted payer side.",
               ("neg_pred_funding",), targets=("pre_settle_ret",), kind="event",
               rationale="Event: CFD return over [S-30 min, S] vs -predicted funding at S-30 min."),
    # ---------------- F5 positioning --------------------------------------------------------
    Hypothesis("H25", "F5", "OI building with the move predicts continuation.",
               ("oi_flow_5m", "oi_flow_15m", "oi_flow_60m"), rationale="B7 extended."),
    Hypothesis("H26", "F5", "Top traders adding longs (position ratio up over 60 min) predicts the CFD up.",
               ("top_ls_d60",), horizons=(15, 60), rationale="Smart-money positioning."),
    Hypothesis("H27", "F5", "Crowded retail longs (account long/short ratio z) predict lower CFD returns.",
               ("neg_retail_ls_z",), horizons=(15, 60), rationale="Contrarian."),
    Hypothesis("H28", "F5", "metrics taker long/short volume ratio predicts the CFD.",
               ("taker_ls_z",), horizons=(5, 15, 60), rationale="5-minute aggregate of taker flow."),
    Hypothesis("H29", "F5", "Liquidation-like moves (|1m ret| > 4 sd with OI falling) revert in the CFD.",
               ("liq_rev",), horizons=(5, 15, 60), rationale="Forced flow on Binance is not spot information."),
    Hypothesis("H30", "F5", "Large |OI change| predicts CFD volatility.",
               ("doi_abs_z",), targets=VOLT, rationale="Position churn = event risk."),
    # ---------------- F6 cross-asset on Binance -----------------------------------------------
    Hypothesis("H31", "F6", "Silver perp return leads gold.", ("xag_ret_5m", "xag_ret_15m", "xag_ret_60m"),
               rationale="Common precious-metal factor, silver noisier/faster."),
    Hypothesis("H32", "F6", "High gold/silver ratio (z) predicts lower gold returns.", ("neg_gsr_z",),
               horizons=(15, 60), rationale="Ratio mean reversion; weak prior."),
    Hypothesis("H33", "F6", "Crypto-native gold rich vs XAUUSDT (PAXG / XAUT premium z) predicts gold up.",
               ("paxg_prem_z", "xaut_prem_z"), horizons=(15, 60), rationale="Crypto demand for gold."),
    Hypothesis("H34", "F6", "BTC return predicts gold (two-sided).", ("btc_ret_5m", "btc_ret_15m", "btc_ret_60m"),
               sign=0, rationale="Risk-on/debasement comovement; sign ambiguous."),
    Hypothesis("H35", "F6", "SPY/QQQ perp returns predict gold (two-sided), all hours.",
               ("spy_ret_15m", "qqq_ret_15m", "spy_ret_60m", "qqq_ret_60m"), sign=0, horizons=(15, 60),
               rationale="Equity risk proxy; from 2026-04-06."),
    Hypothesis("H36", "F6", "SPY/QQQ perp returns while US cash equities are closed predict gold (two-sided).",
               ("spy_ret_15m", "qqq_ret_15m", "spy_ret_60m", "qqq_ret_60m"), sign=0, horizons=(15, 60),
               mask="us_cash_closed", rationale="Binance is the only equity price then."),
    Hypothesis("H37", "F6", "Oil perp return predicts gold (+, commodity/inflation factor).", ("cl_ret_15m", "cl_ret_60m"),
               horizons=(15, 60), rationale="From 2026-04-01."),
    Hypothesis("H38", "F6", "Platinum perp return leads gold.", ("xpt_ret_5m", "xpt_ret_15m"), rationale="Metals factor."),
    Hypothesis("H39", "F6", "Cross-asset Binance vol (BTC, XAG) predicts CFD gold volatility.",
               ("btc_rv_z", "xag_rv_z"), targets=VOLT, rationale="Vol spillover."),
    # ---------------- F7 off-hours price discovery (events) ------------------------------------
    Hypothesis("H40", "F7", "Perp return during a CFD closure predicts the reopen gap (+).",
               ("cl_bn_ret",), targets=("gap",), kind="event", rationale=(
                   "Perp trades through closures; news over a weekend is in it. Daily-break anecdote (5/6 opposite) is "
                   "noted; the sign stays +. Variants: weekend and daily break analysed separately (two tests).")),
    Hypothesis("H41", "F7", "Unpriced closure move (perp move minus gap) predicts post-reopen CFD drift.",
               ("cl_resid",), targets=("drift_5", "drift_15", "drift_60"), kind="event",
               rationale="Incomplete adjustment at the reopen."),
    Hypothesis("H42", "F7", "Perp realised vol during the closure predicts |gap| and post-reopen vol / spread.",
               ("cl_bn_rv",), targets=("absgap", "rv_reopen_15", "spr_reopen_5"), kind="event",
               rationale="Uncertainty accumulated while spot is shut."),
    Hypothesis("H43", "F7", "Cross-asset moves during the closure (XAG, PAXG) predict the gap (+); BTC two-sided.",
               ("cl_xag_ret", "cl_paxg_ret"), targets=("gap",), kind="event", rationale="Other 24/7 gold-linked prices."),
    Hypothesis("H44", "F7", "Perp taker flow imbalance during the closure predicts the gap.",
               ("cl_tfi",), targets=("gap",), kind="event", rationale="Directional demand while spot is shut."),
    Hypothesis("H45", "F7", "Binance perp minus CFD at reopen + 1 min predicts drift over the next 5-60 min.",
               ("ro_basis",), targets=("drift1_5", "drift1_15", "drift1_60"), kind="event",
               rationale="Basis convergence right after the reopen."),
    # ---------------- F8 vol / regime / liquidity ----------------------------------------------
    Hypothesis("H46", "F8", "Binance activity (volume / count z) predicts CFD volatility beyond its own vol.",
               ("bn_act_vol_z", "bn_act_cnt_z", "bn_act_vol5_z"), targets=VOLT, rationale="B8 confirmed at 1 min; 5-60 min untested."),
    Hypothesis("H47", "F8", "Binance realised vol predicts CFD volatility beyond the CFD's own.",
               ("bn_rv_15m", "bn_rv_60m"), targets=VOLT, rationale="24/7 venue, finer vol estimate."),
    Hypothesis("H48", "F8", "Binance activity predicts CFD spread widening and quote rate.",
               ("bn_act_vol_z", "bn_rv_15m"), targets=("spr", "tick"), horizons=(1, 5, 15), tiers=C,
               rationale="LPs widen when the market is busy."),
    Hypothesis("H49", "F8", "Binance vol regime shift (rv_15 / rv_240) predicts CFD volatility.",
               ("bn_rv_ratio",), targets=VOLT, rationale="Vol clustering in a regime switch."),
    # ---------------- F9 event time ------------------------------------------------------------
    Hypothesis("H50", "F9", "At scheduled US release minutes, the Binance first-minute move predicts the CFD's next 5-15 min.",
               ("ev_bn_ret_1m",), horizons=(5, 15), kind="event", mask="ev_macro",
               rationale="Releases 08:30 / 10:00 ET weekdays, FOMC 14:00 ET (2026 calendar), NFP first Friday."),
    Hypothesis("H51", "F9", "At scheduled releases, CFD-minus-Binance divergence in the release minute closes.",
               ("ev_div_1m",), horizons=(5, 15), kind="event", mask="ev_macro", rationale="Speed of reaction."),
    Hypothesis("H52", "F9", "Binance pre-open drift (60 min) predicts the CFD after session opens.",
               ("ev_bn_ret_60m",), horizons=(15, 60), kind="event", mask="ev_open",
               rationale="Opens: Tokyo 00:00 UTC, London 08:00 London, NY 09:30 ET."),
    Hypothesis("H53", "F9", "Binance activity before a release predicts CFD |move| after it.",
               ("ev_bn_act_z",), targets=VOLT, horizons=(5, 15), kind="event", mask="ev_macro",
               rationale="Positioning before news."),
    # ---------------- F10 strategy overlays (bot simulator; CFD bars) ---------------------------
    Hypothesis("H54", "F10", "ax1m: trades where 60 s Binance taker flow AGREES with the side lose more (skip them).",
               ("tfi_vol_60s",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="B9a carry-forward."),
    Hypothesis("H55", "F10", "ax1m: skipping entries when Binance activity z > 2 improves net bp/trade.",
               ("bn_act_vol_z",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="B8 used as a filter."),
    Hypothesis("H56", "F10", "5m bot: trades where 5-min Binance flow agrees with the side lose more (skip them).",
               ("tfi_vol_5m",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="B9a at the 5m bot's horizon."),
    Hypothesis("H57", "F10", "5m bot: entering only when the basis z agrees with the side improves net bp/trade.",
               ("basis_z60",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="Convergence helps reversion."),
    Hypothesis("H58", "F10", "Both bots: blocking entries within 5 min after a scheduled release improves net bp/trade.",
               ("ev_macro",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="Event risk."),
    Hypothesis("H59", "F10", "Both bots: blocking entries in the first 15 min after a reopen improves net bp/trade.",
               ("reopen_15",), targets=("pnl_diff",), kind="overlay", tiers=X, rationale="F7 reopen noise."),
)

BY_KEY = {h.key: h for h in HYPOTHESES}
FAMILIES = {
    "F1": "Price lead / de-noising", "F2": "Taker order flow", "F3": "Book", "F4": "Basis / premium / funding",
    "F5": "Positioning", "F6": "Cross-asset on Binance", "F7": "Off-hours price discovery",
    "F8": "Volatility / regime / liquidity", "F9": "Event time", "F10": "Strategy overlays",
}


def for_tier(tier, kind=None):
    return [h for h in HYPOTHESES if tier in h.tiers and (kind is None or h.kind == kind)]


def target_ok(target, tier):
    """Proxy cannot score CFD-only targets."""
    if tier == "proxy":
        return target not in ("spr", "tick", "spr_reopen_5", "pnl_diff")
    return True


# Hypotheses that are algebraically identical to another one under the registered controls: their
# cells are still computed and reported (raw IC differs) but they are not counted in the hierarchy.
DUPLICATES = {"H02": "H01", "H51": "H50"}

CHANGES = """
2026-11-20 22:15 UTC  Disclosure: a smoke test of the code ran the proxy screen on 2026-01-05..02-15 (inside the
    discovery slice) and printed hypothesis-level t values. Nothing below was changed because of a result; the
    two changes are mechanical and would have been made from the code alone.
2026-11-20 22:15 UTC  H02 (divergence div_w = bn_ret_w - own_ret_w) is identical to H01 (bn_ret_w) once own_ret_w is
    a control (the partial residuals coincide); likewise H51 = H50. They are kept in the cell table (raw IC
    differs) but excluded from the Simes/BH hierarchy (`DUPLICATES`), so the hierarchy counts 57 hypotheses.
2026-11-20 22:15 UTC  F7 closure features (cl_bn_ret, cl_bn_rv, cl_tfi, cl_xag/paxg/btc_ret) now end at the reopen
    time instead of reopen + 1 min: the gap is measured at reopen + 1 min, so the first minute of trading was in
    both feature and target (contemporaneous, not predictive). cl_resid and ro_basis (state at reopen + 1 min
    predicting drift that starts later) are unchanged.
2026-11-20 22:25 UTC  Data property found while checking closure detection (index vs schedule only, no target
    relation): the XAUUSDT index stops freezing during spot closures from mid-May 2026 (it creeps ~0.07 bp/min,
    vs ~0.3-0.6 bp/min for the perp, corr ~0.15). Proxy closures are therefore the spot schedule (New York:
    Mon-Thu 17:00-18:00, Fri 17:00 - Sun 18:00) OR a >= 30-minute freeze (holidays). The first full proxy run
    (started 22:13, using freezes only) was stopped before any screen output was produced. F7 proxy results are
    also reported split pre/post 2026-05-15 because the index's closure behaviour changed.
2026-11-20 22:35 UTC  LOOK-AHEAD BUG (found after the first complete proxy run, prompted by an implausibly strong
    H28): a `metrics` row stamped create_time X describes the window [X, X + 5 min), not the window ending at X.
    Check on Binance data only (2026-03-01..20): the row's taker long/short volume ratio correlates 0.975 with the
    klines' taker ratio over [X, X + 5 min) and 0.22 with [X - 5, X); |dlog OI| between rows tracks volume in
    [X, X + 5 min) best. The registered rule (usable at X + 60 s) therefore leaked up to 4 minutes into F5
    (H25-H30). Fixed: usable at X + 5 min + 60 s. The same convention was used for B7 in research/binance1m (its
    300 s sensitivity is the window end). All proxy results before this fix are void; the proxy tier is re-run.
2026-11-20 22:35 UTC  CONTROL BUG (found in the same run, H47's raw and partial IC had opposite signs): own_rv_15 /
    own_rv_60 zero-filled the minutes of a closure, understating the CFD's/index's own volatility for up to an hour
    after every reopen, which biased every vol-target partial IC upward. Fixed: mean of available squared
    returns x w (min half the window). Hypotheses, variants, targets and signs are unchanged.
    Disclosure: the void run's results were seen (research/output/binance_wide/proxy_void_2026-11-20/).
2026-11-21 03:00 UTC  SEAL-2 selection, rule 5 ("a stated use") applied to the Tier A-cfd candidates H40 and H43
    (Binance perp / PAXG / XAG move during a CFD closure -> reopen gap): EXCLUDED. (a) The CFD cannot be traded
    while it is shut, so a gap forecast has no execution; the tradeable versions (H41 residual drift, H45 reopen
    basis) failed. (b) icmarketssc stops quoting at 21:58 and resumes at 23:02 (20:58 / 22:02 in summer) while
    spot pauses 22:00-23:00: the "closure" contains ~4 minutes of live spot trading, so the daily-break effect is
    largely contemporaneous (the index proxy, which pauses exactly with spot, shows beta ~0.05 on breaks). The
    weekend effect (proxy beta 0.6-0.8 in both halves of the year) is reported as information, not sealed.
    H46 is a candidate but already sealed in SEAL-1 (C01).
"""

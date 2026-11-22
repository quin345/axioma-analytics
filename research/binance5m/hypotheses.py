"""PRE-REGISTRATION: the Binance 5-minute hypothesis screen (`run_screen_binance5m.py`).

Written and committed before any Binance bar was screened. It must not be edited after the
first real (non-smoke) run; a change after that is a new screen with a new name and a
recorded reason. Before registration only descriptive statistics were looked at (row counts
per table, the current price of each symbol and the trade-notional quantiles behind
`LARGE_NOTIONAL` below); no return, no signal and no IC.

Data: the Binance USD-M feed our own collector writes (bn_book_ticker, bn_agg_trade,
bn_book_l5, bn_mark_price; QuestDB for the last ~47 h, Fabric `market.bn_*` for older), turned
into 5-minute UTC bars by `binance5m/bars.py`. Symbols: BTCUSDT, ETHUSDT, XAUUSDT, XAUTUSDT.

Protocol: `pipeline/screen.py`, unchanged (one chronological split at 60% of bars with data,
12-bar embargo = the longest horizon, Spearman IC per 4 h block and t across blocks, partial IC
for controlled hypotheses, BH FDR 0.10 over every non-baseline hypothesis x horizon, predicted
sign on every instrument with >= 3 blocks, duplicate cut-off |rho| 0.7, top 3, one-shot holdout
with Bonferroni 0.05 / 3). Horizons 1, 3, 6, 12 bars (5, 15, 30, 60 min); rolling z-window 48
bars (min_periods 12); POC windows 60 / 120 / 240 min; 60 price bins, 70% value area. These are
the cTrader 5-minute preset's numbers (`pipeline/timeframe.TF_5M`), so the two screens are
comparable.

Power rule (the runner refuses otherwise): every screened symbol needs >= MIN_FULL_DAYS complete
UTC days, a day counting as full when >= FULL_DAY_MIN_BARS of its 288 bars have data. 10 days
are 60 four-hour blocks per symbol, ~24 of them in holdout: with a block-IC standard deviation
near 0.2 that resolves a pooled IC of ~0.1 at the Bonferroni level. The cTrader 5-minute screen
had 9 (BTCUSD) and 15 (XAUUSD) days. A `--smoke` run ignores the rule and is labelled SMOKE.

The fourteen ideas of `pipeline/hypotheses.py` (5-minute names) are kept where Binance can
measure them, with the same formula, direction, target and control:

* kept as is: reversal_5m, momentum_15m, momentum_1h, range_reversal_1h, poc_reversion_1h,
  poc_reversion_4h, wide_spread_reversal, micro_trend_continuation, cross_asset_lead,
  vol_clustering (baseline), spread_predicts_vol, activity_predicts_vol. Mid, spread, realised
  volatility and the 10 s return autocorrelation come from 10-second buckets of the book ticker
  (last quote per bucket), exactly as the cTrader metrics are built from 10 s DOM buckets.
  The POC is the volume-at-price of REAL traded quantity (bn_agg_trade), not quote events.
  cross_asset_lead: the mean last-bar return of the other symbols (crypto and gold mixed).
* rescaled: `tick_flow` (tick-rule proxy) becomes `signed_flow`, the real aggressor-signed
  quantity imbalance (buy - sell) / (buy + sell) of the bar; `tick_speed_predicts_vol`
  (median tick gap, not measurable from bucketed data) becomes `trade_activity_predicts_vol`
  (rolling z of the bar's trade count).

Added, testable only on Binance:

* `poc_reversion_4h_quote`: the live ax5m-bn signal as the bot builds it (240 min VAP of 10 s
  bucket mids weighted by book-ticker update counts), to set beside the traded-volume POC;
* `flow_persistence`: the 3-bar mean signed imbalance continues;
* `large_trade_flow`: the signed share of the bar's quantity traded in large trades
  (notional >= LARGE_NOTIONAL) predicts the next move (informed size);
* `large_trade_share_predicts_vol`: the unsigned large-trade share predicts volatility beyond
  current volatility;
* `book_imbalance_5`: a bid-heavy 5-level book (bn_book_l5, mean of (bid - ask) / (bid + ask)
  of the summed 5-level quantities over the bar's change rows) predicts a rise;
* `mark_basis_reversion`: when the traded mid sits above the mark price (rolling z of the
  mid-minus-mark basis), it falls back;
* `funding_contrarian`: a high predicted funding rate (longs crowded) predicts lower returns.
  Funding moves slowly; inside a 4 h block it may have no rank variation, in which case the
  block is skipped. Expected to be weak at these horizons; registered so the result is on record.

Net-of-cost view (holdout, return picks, BTCUSDT only; reported, never used to pick):
the taker test of `pipeline/screen.trade_test` (|z| > 1 over 48 bars, hold = horizon) on
BTCUSDT, gross and with two cost models:
  * Binance perp taker: half the Binance spread each way + BINANCE_TAKER_FEE_BP each way;
  * ax5m-bn (signal on Binance, orders on the cTrader BTCUSD CFD): CFD_ROUND_TRIP_BP per round
    trip, the "half spread each way" rule of the cTrader screen economics at the cTrader BTCUSD
    spread of the account the bots trade (icmarketssc 48664595: mean rel_spread_mean 0.91 bp
    over 453 five-minute bars, 2026-11-20 05:30 to 2026-11-22 02:55, metrics_5m). The CFD's own
    price path differs from Binance (basis ~ +14 bp; z_poc correlation -0.39 on 2026-11-21), so
    this view is indicative only. No commission, no slippage beyond the spread.

Expectation, stated in advance: on a liquid perp the 5-minute return effects are likely smaller
than on the CFD quote stream and do not cover 9 bp of Binance taker fees; volatility hypotheses
are the likelier survivors; the trade-flow signals are the new information. The screen decides.
"""
from pipeline.hypotheses import Hypothesis, _where
from pipeline.timeframe import Timeframe

# --- registered constants ------------------------------------------------------------------

SYMBOLS = ("BTCUSDT", "ETHUSDT", "XAUUSDT", "XAUTUSDT")
VENUE = "binance-usdm"            # ctid_trader_account of every Binance instrument in the frame

# the cTrader 5-minute preset's windows; key differs so nothing mistakes it for metrics_5m
TF_BN5M = Timeframe("bn5m", 5, "binance:bn_book_ticker+bn_agg_trade", (60, 120, 240), zwindow=48, block_hours=4)

MIN_FULL_DAYS = 10                 # per symbol, complete UTC days
FULL_DAY_MIN_BARS = 283            # of 288 (98%): a few minutes of collector restart still count
SPLIT, TOP, FDR = 0.6, 3, 0.10

# a trade is "large" when price * qty >= this (USDT); ~ the 99th percentile of trade notional on
# 2026-11-21 14:00 .. 2026-11-22 03:00 UTC (BTC 119k, ETH 86k, XAU 37k, XAUT 6k), rounded down
LARGE_NOTIONAL = {"BTCUSDT": 100_000.0, "ETHUSDT": 75_000.0, "XAUUSDT": 35_000.0, "XAUTUSDT": 6_000.0}
# volume-at-price price grid: trade prices floored to it before the 60-bin profile (~0.2-0.3 bp)
PRICE_QUANTUM = {"BTCUSDT": 1.0, "ETHUSDT": 0.05, "XAUUSDT": 0.1, "XAUTUSDT": 0.1}

BINANCE_TAKER_FEE_BP = 4.5         # one way, USD-M taker (assumed, regular tier)
CFD_ROUND_TRIP_BP = 0.91           # cTrader BTCUSD (icmarketssc) full spread, see the docstring
NET_COST_SYMBOL = "BTCUSDT"


# --- the hypotheses ------------------------------------------------------------------------

def hypotheses():
    """The registered set: 21 hypotheses, 20 eligible plus the vol_clustering baseline."""
    return [
        # --- mirrored from pipeline/hypotheses.py (5-minute names) ----------------------------
        Hypothesis(
            "reversal_5m", "ret",
            "A 5-minute move partly reverses over the next bars.",
            "Liquidity takers overshoot on bursts, then quotes re-centre.",
            lambda f: -f["ret_1"]),
        Hypothesis(
            "momentum_15m", "ret",
            "The last 15 minutes' direction continues.",
            "Slow diffusion of information through the order flow.",
            lambda f: f["ret_3"]),
        Hypothesis(
            "momentum_1h", "ret",
            "The last hour's direction continues.",
            "Intraday trends (macro flow, session drift) persist past an hour.",
            lambda f: f["ret_12"]),
        Hypothesis(
            "signed_flow", "ret",
            "Net aggressive buying in a bar (real taker side) predicts further rises.",
            "Order-flow imbalance carries information that quotes absorb with a lag.",
            lambda f: f["flow_imbalance"]),
        Hypothesis(
            "range_reversal_1h", "ret",
            "Price near the top of its 1-hour range falls back, near the bottom rises.",
            "Range-bound intraday trading; extremes attract liquidity on the other side.",
            lambda f: -f["range_pos_12"]),
        Hypothesis(
            "poc_reversion_1h", "ret",
            "Price reverts toward the 1-hour traded-volume point of control.",
            "The most-traded level acts as a magnet (fair-value anchor).",
            lambda f: -f["poc_dist_60"]),
        Hypothesis(
            "poc_reversion_4h", "ret",
            "Price reverts toward the 4-hour traded-volume point of control.",
            "As above, on a slower anchor (the ax5m signal's window, on real volume).",
            lambda f: -f["poc_dist_240"]),
        Hypothesis(
            "wide_spread_reversal", "ret",
            "Moves made while the spread is unusually wide reverse.",
            "Moves on thin liquidity are noise, not information.",
            lambda f: _where(f["rel_spread_z"] > 1.0, -f["ret_1"])),
        Hypothesis(
            "micro_trend_continuation", "ret",
            "When 10-second returns inside a bar trend (positive autocorrelation), the bar's move continues.",
            "Trending micro-structure marks an informed move rather than noise.",
            lambda f: f["ret_1"] * f["acf1"]),
        Hypothesis(
            "cross_asset_lead", "ret",
            "The other symbols' last 5-minute move leads this one's next move.",
            "A common risk factor reaches the order books at different speeds.",
            lambda f: f["cross_ret_1"]),
        Hypothesis(
            "vol_clustering", "vol",
            "High volatility now means high volatility next.",
            "Volatility clustering (known; the yardstick the others must beat).",
            lambda f: f["realised_vol_pct"], baseline=True),
        Hypothesis(
            "spread_predicts_vol", "vol",
            "A widening spread predicts higher volatility, beyond current volatility.",
            "Market makers widen when they expect to be picked off: they price risk first.",
            lambda f: f["rel_spread_z"], control="realised_vol_pct"),
        Hypothesis(
            "activity_predicts_vol", "vol",
            "A surge in book-ticker updates predicts higher volatility, beyond current volatility.",
            "Update intensity rises as information arrives, ahead of the price move.",
            lambda f: f["events_z"], control="realised_vol_pct"),
        Hypothesis(
            "trade_activity_predicts_vol", "vol",
            "A surge in trade count predicts higher volatility, beyond current volatility.",
            "As above, measured on executions rather than quote updates.",
            lambda f: f["trades_z"], control="realised_vol_pct"),

        # --- Binance only ---------------------------------------------------------------------
        Hypothesis(
            "poc_reversion_4h_quote", "ret",
            "Price reverts toward the 4-hour quote-activity point of control (the live ax5m-bn signal).",
            "The level where quotes were busiest is a fair-value anchor; this is the bot's own construction.",
            lambda f: -f["poc_dist_quote_240"]),
        Hypothesis(
            "flow_persistence", "ret",
            "Signed trade imbalance sustained over the last 3 bars predicts further moves its way.",
            "Large parent orders are split and executed over many minutes.",
            lambda f: f["flow_imbalance_3"]),
        Hypothesis(
            "large_trade_flow", "ret",
            "Net aggressive buying in large trades predicts further rises.",
            "Large takers are more often informed than small ones.",
            lambda f: f["large_flow"]),
        Hypothesis(
            "large_trade_share_predicts_vol", "vol",
            "A high share of volume in large trades predicts higher volatility, beyond current volatility.",
            "Large takers move the book and draw follow-on trading.",
            lambda f: f["large_share"], control="realised_vol_pct"),
        Hypothesis(
            "book_imbalance_5", "ret",
            "A bid-heavy 5-level book predicts a rise.",
            "Resting bids absorb selling while thin asks let buyers lift the price.",
            lambda f: f["book_imbalance"]),
        Hypothesis(
            "mark_basis_reversion", "ret",
            "When the traded mid is unusually far above the mark price it falls back (and vice versa).",
            "The mark (index plus smoothed premium) anchors the perp; deviations are arbitraged away.",
            lambda f: -f["mark_basis_z"]),
        Hypothesis(
            "funding_contrarian", "ret",
            "A high predicted funding rate (crowded longs) predicts lower returns.",
            "Crowded positioning unwinds; funding is the cost of holding it.",
            lambda f: -f["funding_rate"]),
    ]


HYPOTHESES = hypotheses()
BY_KEY = {h.key: h for h in HYPOTHESES}

# feature columns the signals and controls read (features.py must provide every one)
SIGNAL_INPUTS = ("ret_1", "ret_3", "ret_12", "flow_imbalance", "range_pos_12", "poc_dist_60", "poc_dist_240",
                 "rel_spread_z", "acf1", "cross_ret_1", "realised_vol_pct", "events_z", "trades_z",
                 "poc_dist_quote_240", "flow_imbalance_3", "large_flow", "large_share", "book_imbalance",
                 "mark_basis_z", "funding_rate")

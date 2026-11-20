# Findings: Binance XAUUSDT factors for the 1-minute XAUUSD bot (2026-11-20)

Archive run: acgmarkets/136 CFD vs Binance archives, 2026-11-05..19. 12,270 valid 1-minute bars over 13
days (204 h of joint session). Split at 2026-11-12 19:13 UTC: discovery 7,298 bars, holdout 4,912.
Pre-registration: `hypotheses.py` (fixed before scoring; two changes are recorded there). Full report:
`research/output/binance1m/report.md`.

**Verdict: no Binance factor makes the 1-minute bot profitable, and none should go into its entry
signal.** The direction effects that survive discovery are 0.02-0.06 in partial IC. Traded alone they
gross 0.03-0.18 bp per trade against a ~0.55 bp acgmarkets round trip (and ~0.19 bp at icmarketssc).
One volatility effect is confirmed (B8), but it is small and only useful for sizing or stops.

| Hyp | Best variant (discovery) | h | Disc. partial IC (t, q) | Holdout partial IC (t, p) | Verdict | Walk-forward OOS dR2 | Alone, holdout net bp (gross) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B1 return lead | bn_ret_60s | 1 | 0.036 (3.2, 0.016) | 0.024 (1.6, 0.056) | right sign, not significant | -0.0002 | -0.55 (0.03) |
| B2 trade flow | tfi_cnt_300s | 3 | 0.061 (3.8, 0.008) | 0.011 (0.5, 0.29) | right sign, not significant | -0.0003 | -0.41 (0.18) |
| B3 large/sweeps | sweep_flow_60s | 5 | 0.020 (1.6, 0.25) | -0.005 | not picked | 0.0000 | -0.69 (-0.11) |
| B4 depth bands | depth_imb_0p2 | 5 | 0.005 (0.2, 0.94) | -0.011 | not picked | -0.0002 | -0.92 (-0.34) |
| B5 basis z | basis_z | 1 | 0.022 (1.7, 0.25) | 0.044 (3.0, 0.002) | not picked (holdout-only) | -0.0007 | -0.47 (0.10) |
| B6 premium (-) | neg_premium_z | 5 | -0.064 (wrong sign) | -0.051 | not picked | -0.0017 | -0.43 (0.16) |
| B7 OI flow | oi_flow | 5 | -0.009 | -0.033 | not picked | -0.0010 | -1.47 (-0.89) |
| B8 activity -> vol | bn_act_vol_z -> rv_1 | 1 | 0.045 (3.2, 0.016) | 0.048 (3.2, 0.001) | **confirmed** (Bonferroni 0.0125) | -0.0008 (linear) | n/a |
| B11 bar divergence | div_60s | 1 | 0.039 (3.4, 0.015) | 0.029 (1.9, 0.030) | right sign, not significant | -0.0003 | -0.42 (0.15) |

Controls in every test: cfd_ret_1, cfd_ret_3, poc_dist_60, range_pos_12, events_z (B8 also
realised_vol_pct). Raw ICs of B1/B2 are negative (the CFD's own 1-bar reversal). Only after controlling
for it is the sign positive, which is the de-noising effect the lead-lag study found, not a time lead.
With a 1 s or 2 s availability lag (`lag_sensitivity.csv`), the B1 and B11 holdout ICs shrink by about a third (0.024 to 0.016 and 0.029 to 0.019 at 2 s), which is what a short-lived price lead would do. B5 and B8 do not change.

**B9 (filter on the live strategy, holdout, simulated ax1m execution with rollover and stops).**

* Baseline: 489 trades, hit 57%, -1.05 bp/trade (t -2.7), max drawdown 526 bp, 22% stopped, 4.5 bars per
  trade. Mid-to-mid gross is -0.48 bp, so about -0.67 bp at icmarketssc's spread.
* Full sample: -0.77 bp/trade over 1,210 trades. Research expected -0.84; the live journal shows
  -3.1 bp over 23 trades.
* B9a (tfi_vol_60s), baseline trades where Binance flow AGREES with the side: -2.73 bp (n 105).
  DISAGREES: -0.58 bp (n 384). Welch p 0.016, just inside 0.05/3. In discovery the sign is the same but
  the gap is not significant (-0.84 vs -0.56, p 0.67). B9b (bn_ret_60s) shows the same pattern and is
  significant in neither half.
* Filter strategies: "enter only if agree" -1.68 bp (worse). "Enter only if not agree" -0.94 bp
  (t -2.3, 443 trades): +0.10 bp better than baseline and still losing. B9c (basis) shows no difference.

**B10 (delaying entry).** Waiting costs on average: -0.02 bp at 1 s, -0.10 bp at 10 s. Delaying when
Binance has moved against the side is worse still (-0.15 to -0.20 bp at 5-10 s; the IC has the wrong
sign). Do not delay. In the opposite direction, the entry-time sensitivity hints that entering earlier
helps: baseline -0.87 bp at 2.0 s against -1.05 at 2.75 s. That is an execution-latency point, not a
Binance factor, and it is not tested for significance.

**B8 for sizing and stops.** Binance 60 s taker volume (z) predicts the next minute's CFD realised
volatility beyond realised_vol_pct and events_z: holdout partial IC 0.047, t 3.1. events_z alone is
stronger (0.139). The linear walk-forward does not improve out of sample, and the bot's stops are
P&L-neutral here (no stops: -1.04 vs -1.05 bp). So the expected P&L effect is about 0; the possible
benefit is a lower variance per trade.

## Recommendation

1. Do not add any Binance factor to the 1-minute bot's entry signal (B1-B7, B11): expected net is
   negative on both brokers.
2. Do not wire a B9 filter yet. If anything, "skip entries when 60 s Binance taker flow agrees with the
   trade side" is the only candidate. Expected gain is about +0.1 bp/trade on whole strategies (up to
   +2 bp on the ~20% of trades it removes), the evidence is a single significant half, and it would
   leave the bot losing about 0.6-0.9 bp/trade. Low confidence.
3. B8 (Binance activity z) is the only confirmed effect. It belongs, if anywhere, in size_mult or the
   stop distance next to events_z, and only after the live re-test. Its expected bp/trade effect is
   about 0.
4. The bigger lever is not Binance. The base signal is negative after costs, and entry latency
   (2.75 s against 2.0 s) is worth about as much as any filter.

## What to re-run on live icmarketssc data, and when

`run.py --source questdb --broker icmarketssc` (QuestDB since 2026-11-20 14:32; tested today on 133
valid bars; too few for the screen). It re-tests B1-B6, B8, B11 with the true L1 mid and live L2 (B4 as
10-level depth imbalance and multi-level OFI), plus B9/B10 on the traded broker's quotes and spread.

* At a block-IC SD of ~0.14, a holdout IC of 0.03 needs ~130 hourly holdout blocks: about 15 trading
  days in total (3 weeks).
* The B9a agree/disagree gap (2 bp, trade SD ~8.5 bp) needs ~1,400 strategy trades: about 2-3 weeks of
  the rollover bot.
* Showing that a 0.2 bp edge survives the icmarketssc spread would take ~6,000 trades (2-3 months).

Re-run on 2026-12-12 (15 trading days). Pass `--start 2026-11-21`, since the first live day is partial.

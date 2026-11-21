# Findings: Binance data as a predictor of the XAUUSD CFD (2026-11-21)

Pre-registration: `registry.py` (59 hypotheses, 10 families, fixed 2026-11-20; changes in `CHANGES`),
design and seals in `PREREGISTRATION.md`. Reports: `research/output/binance_wide/{cfd,cfd_acg,proxy,explore}/report.md`
(gitignored), plus `ranked.md`, `f7_split.csv`, `overlays.csv`.

**Verdict.** Binance tells you how *busy* and how *volatile* the CFD is about to be, not which way it goes.
Binance activity predicts the next minute's CFD quote rate (partial IC 0.17-0.19) and realised volatility
(0.11-0.13). Both replicate on validation, out of sample, with the Newey-West slope, and on the second broker.
The CFD reopens after a closure almost exactly where the Binance perp traded (weekend beta 0.95, rho 0.92) and
then does not drift. Nothing in direction survives costs: the best direction effects net -0.18 to -0.23 bp per
signal at the icmarketssc spread. None of the bot overlays is significant on the exploratory window. For the
bots this means sizing, stops and spread-guard inputs, not entry signals.

## Data and design actually achieved

* **Tier A-cfd (primary): icmarketssc (traded broker) `ct_tick`**, 2025-12-11 .. 2026-10-31: 38.9 M merged quotes,
  308,269 panel minutes on 276 days, 229 closures (181 daily breaks, 48 weekends/holidays), 1,359 funding prints.
  Discovery to 2026-07-31, validation 2026-08-02 .. 10-31. The merged ct_tick mid equals the Kusto agg_dom mid
  exactly on 2026-11-20 (10 s grid), so Tier A and Tier B see the same stream. acgmarkets ct_tick was run as
  robustness (`cfd_acg`). ct_backfill_log lists `partial` only for 2026-11-20 (outside Tier A).
* **Tier A-proxy**: Binance XAUUSDT index as the target, same window and split. On live data (11-20) the index
  *lags* the CFD by 10-30 s (corr of index return at t+10 s with CFD return at t is 0.41), so proxy return results
  are partly index staleness; the proxy is a robustness column only.
* **Explore** (2026-11-05..19, acgmarkets, seen twice before): screen plus the bot overlays (F10). Not evidence.
* **Tier B**: untouched. SEAL-1 (C01-C02) and SEAL-2 (C03-C06), confirmation date 2027-01-08.
* Binance archives: klines/index/mark/premium 1m for 9 symbols, XAUUSDT aggTrades, metrics, bookDepth, funding
  REST; 2.6 GB cache. Multiple testing: 405 cells over 51 scored hypotheses on A-cfd (Simes -> BH q 0.10 across
  hypotheses); Li-Ji effective number of features 57 of 79.

## Ranked results (Tier A-cfd icmarketssc; validation = frozen best discovery cell; HAC = Newey-West slope t)

| # | Hyp | Feature -> target | Disc pIC (t) | q | Val pIC (t) | Val HAC t | OOS IC | acg val t | Net bp | Use / status |
| - | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | H48 | Binance 1-min taker volume z -> CFD quote count next min | 0.187 (30.9) | <0.001 | 0.165 (30.4) | 35.9 | 0.23 | 36.4 | n/a | spread guard / entry timing; **sealed C03** |
| 2 | H46 | Binance 1-min trade count z -> CFD realised vol next min | 0.107 (15.4) | <0.001 | 0.127 (15.4) | 19.4 | 0.12 | 15.5 | n/a | size_mult / stop; **sealed C01** (bn_act_vol_z variant) |
| 3 | H40 | perp return during closure -> CFD reopen gap (breaks) | rho 0.77 (12.4) | <0.001 | 0.73 (6.9) | - | - | 9.0 | n/a | information only; excluded (rule 5) |
| 4 | H43 | PAXG return during closure -> gap (breaks) | rho 0.75 (13.6) | <0.001 | 0.67 (8.3) | - | - | 9.7 | n/a | as H40; excluded |
| 5 | H30 | abs OI change z (metrics, fixed timing) -> rv next min | 0.031 (5.8) | <0.001 | 0.054 (6.8) | 5.6 | 0.009 | 6.3 | n/a | sizing; **sealed C04** |
| 6 | H03 | perp-minus-CFD basis z (240) -> CFD ret next min | 0.035 (5.7) | <0.001 | 0.028 (3.2) | 0.2 | 0.012 | 3.7 | -0.18 | weak filter; **sealed C05** (HAC disagrees) |
| 7 | H38 | XPT 15-min return -> CFD ret next min | 0.007 (3.3) | 0.017 | 0.011 (2.3) | 0.9 | 0.008 | 2.6 | -0.23 | **sealed C06**; fragile (stale-1 bucket t 0.2) |
| 8 | H15 | depth imbalance +-1 % -> ret 5 min | 0.045 (5.7) | <0.001 | 0.093 (5.8) | -0.9 | -0.004 | 5.5 | -0.24 | fails OOS and HAC |
| 9 | H47 | Binance 60-min rv -> CFD rv 60 min | 0.079 (8.2) | <0.001 | 0.094 (5.7) | 1.5 | -0.07 | 6.8 | n/a | fails OOS (CFD's own vol already has it) |
| 10 | H17 | thin Binance book -> CFD spread next min | 0.051 (12.1) | <0.001 | 0.017 (0.3) | 5.7 | 0.04 | 2.6 | n/a | fails icm validation, passes acg |
| 11 | H13 | Kyle lambda 60 min -> CFD spread 60 min | 0.196 (16.6) | <0.001 | -0.070 (-5.1) | -3.1 | 0.17 | -3.9 | n/a | sign flips: regime, not stable |
| 12 | H33 | XAUT premium z -> ret 15 min | 0.051 (2.6) | 0.058 | 0.049 (4.2) | 0.0 | -0.001 | - | -0.11 | fails OOS / HAC |
| 13 | H39 | BTC/XAG vol spillover -> CFD vol | ~0 (disc) | 1.0 | 0.053 (5.0) | 2.4 | 0.02 | - | n/a | validation only |
| 14 | H14 | unabsorbed flow 15 min -> ret 1 min | 0.021 (6.9) | <0.001 | 0.002 (2.4) | 0.2 | -0.001 | - | -0.18 | fails OOS |
| 15 | H08 | standardised signed flow -> ret 15 min | 0.021 (3.5) | 0.005 | 0.020 (1.6) | 0.0 | -0.007 | - | -0.23 | fails validation |

Effect sizes in units: H46 one SD of Binance activity adds 0.29 bp to the next minute's 10 s-sampled CFD realised
vol (HAC slope); H48 one SD adds ~3.4 % more CFD quote updates. These are good forecasts of risk, worth ~0 bp per
trade directly (as B8 in research/binance1m found).

**Price lead, flow, book, premium, positioning, cross-asset returns (F1-F6 direction): nothing deployable.** For the
1-5 minute cells, validation gross edges per |z| > 1 signal are -0.3..+0.1 bp, against a ~0.2 bp icmarketssc round
trip, so they are negative after costs. A few 15/60-minute cells show positive net per-signal averages: H02 +0.85,
H36 +1.9, H26 +0.7, H04 +0.24 and H16 +0.22 bp, plus the slow-feature artefacts H22/H23/H29. Their validation t is
0.03-2.8, their OOS IC is about 0, and the averages come from overlapping, high-variance 15/60-minute returns. They
are noise, not edges. Families F2 (9 hypotheses) and F9 (4) produced no candidate.

**F7 off-hours.** The CFD reopens at the Binance price: weekend gap = 0.95 x perp move during the closure (rho 0.92,
n 48), daily breaks beta 1.0 (rho 0.75, n 181), with PAXG/XAG the same at lower beta. Afterwards nothing is left: the
residual (perp move minus gap) and the reopen basis predict drift over 5/15/60 min with rho -0.10..0.09 (all |t| < 1.4).
Caveat: icmarketssc stops quoting at 21:58 and resumes at 23:02 (summer 20:58/22:02) while spot pauses 22:00-23:00,
so ~4 minutes of live spot trading sit inside the "break"; the index proxy, which pauses exactly with spot, shows
beta ~0.05 on breaks but 0.6-0.8 on weekends (both halves of the year). The weekend result is real; the break result
is largely contemporaneous. There is no execution while the CFD is shut, so H40/H43 were not sealed.

**F9 event time:** nothing (H50-H53 validation t <= 1.6). **F4 funding:** H22/H23 show block t of -23 in discovery and
+19 in validation, HAC t 2.0: the block statistic is unreliable for 4-hour-constant features (see method notes); no
evidence either way.

**F10 bot overlays (explore, acgmarkets 2026-11-05..19, bot simulator, bp per trade):**

| Test | Baseline | Groups | Welch t (p one-sided) | Filtered strategy |
| --- | --- | --- | --- | --- |
| H54 ax1m, 60 s Binance flow agrees vs disagrees | -0.77 (1,210) | agree -1.65 (244), disagree -0.55 (966) | 2.07 (0.02) | skip-agree -0.76 (rollover refills most skips) |
| H55 ax1m skip Binance activity z > 2 | -0.77 | kept -0.74, removed -1.03 (132) | 0.26 (0.40) | -0.75 |
| H58 ax1m block 5 min after US releases | -0.77 | removed -3.99 (13) | 0.78 (0.22) | -0.75 |
| H59 ax1m block 15 min after reopen | -0.77 | removed +0.97 (4) | -1.76 | -0.77 |
| H56 5m bot, 5 min flow agrees vs disagrees | -1.57 (211) | agree -3.80 (53), disagree -0.82 (158) | 1.03 (0.15) | -1.72 |
| H57 5m bot enter only if basis z agrees | -1.57 | kept -0.07 (106), removed -3.08 (105) | 1.23 (0.11) | -1.59 |

H54 is the same B9a pattern as before on the same data (sealed C02 tests it on Tier B). The filtered strategies barely
move because same-side rollover re-enters the skipped trades a bar later. Both bots lose before any filter.

## Sealed confirmation set (K = 15 fixed, alpha 0.05/15 = 0.00333 one-sided each; 6 slots used)

| Id | Hyp | Exact test | Window (icmarketssc) | Pass |
| --- | --- | --- | --- | --- |
| C01 | H46 | binance1m bn_act_vol_z -> rv_1, controls cfd_ret_1/3, poc_dist_60, range_pos_12, events_z, realised_vol_pct; ic_test pIC | 2026-11-21 .. 2027-01-07 | pIC > 0, p < 0.00333 |
| C02 | H54 | ax1m simulator; Welch disagree - agree on sign(tfi_vol_60s) | same | p < 0.00333 and skip-agree mean > baseline |
| C03 | H48 | bn_act_vol_z -> tick_1, controls own_spr_0, own_spr_med60, own_tick_15; day-cluster block pIC | 2026-11-22 .. 2027-01-07 | t > 0, p < 0.00333 |
| C04 | H30 | doi_abs_z -> rv_1, vol controls | same | same |
| C05 | H03 | basis_z240 -> ret_1, return controls | same | same |
| C06 | H38 | xpt_ret_15m -> ret_1, return controls | same | same |

Run on/after **2027-01-08**: `confirm.py --seal confirm_v1.json` and `--seal confirm_v2.json` (both refuse earlier and
refuse a modified seal). Expected: C01, C03, C04 pass comfortably (validation t 7-30 over 3 months; ~32 trading days
give t ~ 4-20). C02 needs ~1,400 ax1m trades (about three weeks). C05/C06 are expected to fail: their HAC slopes are
~0. C03 caveat: Tier B counts Kusto depth events; Tier A counted merged ct_tick quotes. The statistic is a rank IC
within hours, so the level difference does not matter, but the update definitions differ.

## Method notes and deviations

* **Look-ahead fixed before the valid runs.** A `metrics` row stamped X describes [X, X+5 min). Its taker ratio
  correlates 0.975 with the klines over that window and 0.22 with the window ending at X. Rows are now usable at
  X + 6 min. research/binance1m used X + 60 s for B7 (null result, but the code carries the bug). The first
  proxy and explore runs are void (kept as `*_void_2026-11-20`).
* **Control fix:** own realised vol no longer zero-fills closed minutes.
* **Statistic limitation:** the within-hour block rank IC is biased for features that are constant or slow within
  an hour (funding, positioning ratios, 60/240-min returns, sparse liq_rev). H05 (block t -5.6/-9.6, HAC -0.7),
  H22 (-23.6/+19.1, HAC 2.0) and H29 (-17.8/-13.5, HAC 1.0) are artefacts, not findings. A future registration
  should score slow features with day-level HAC regressions.
* Duplicates: H02 = H01 and H51 = H50 under the registered controls (excluded from BH).
* The registry was fixed before scoring; one smoke test printed 6 weeks of discovery-slice results (disclosed).
* Live-only H18/H19 (L2, Binance spread) are built (`live.py`, tested) but not scored: about 7 hours of overlap
  before Tier B.
* Proxy closures follow the New York schedule because the index stopped freezing in closures in mid-May 2026.

# Pre-registration: Binance data as a predictor of the XAUUSD CFD

Fixed **2026-11-20 (UTC)** (status and void runs: section 9), before any hypothesis below was scored on any tier. The formal text (clock,
targets, controls, statistics, direction rules) is the docstring of `registry.py`; the hypothesis
objects there are the machine-readable list and are the authority if this file and the code differ.
Changes after this date go to `registry.CHANGES` with the reason, before the run that uses them.

## 1. What was known before registration

* Lead-lag study (research/leadlag/INTERPRETATION.md): Binance XAUUSDT and the CFD are one price;
  any seconds-level lead sits at the clock-offset floor; flow edges at 1-5 s are below the spread.
* 1-minute factor study (research/binance1m/FINDINGS.md): of B1-B11 only B8 (Binance activity ->
  next-minute CFD vol) was confirmed; B9a (skip ax1m trades whose side agrees with 60 s Binance flow)
  is the only weak filter candidate; the 1m bot's base signal loses ~1 bp/trade.
* Both used 2026-11-05..19 (acgmarkets/136) twice: that window is **exploratory only** here.
* One descriptive fact (no feature/target relation): the XAUUSDT index is frozen on Saturdays, on
  Sundays before 23:00 UTC and 22:00-23:00 UTC on weekdays (Jan 2026). It is a spot-gold composite
  that stops when spot gold (and the CFD) stops.

## 2. Tiers and the confirmation design

| Tier | Window | CFD / target | Role |
| --- | --- | --- | --- |
| explore | 2026-11-05 .. 2026-11-20 | Kusto acgmarkets/136 (+ icmarketssc/41 on 11-20), SQLite bars | exploratory; never evidence |
| A-proxy | 2025-12-11 .. 2026-10-31 | Binance XAUUSDT **index** (1-minute closes) | primary discovery while no CFD history exists |
| A-cfd | 2025-12-11 .. 2026-10-31 | QuestDB `ct_tick` (cTrader bid/ask history, both brokers) | primary discovery once the backfill lands; replaces A-proxy where it can score |
| B (confirm) | 2026-11-21 00:00 UTC .. sealed date | Kusto icmarketssc/41 (the traded broker), SQLite bars, Binance archives + live QuestDB | untouched confirmation |

Tier A split (both A-proxy and A-cfd): **discovery 2025-12-11 .. 2026-07-31**, 1-day embargo,
**validation 2026-08-02 .. 2026-10-31**. Validation is used once per hypothesis, at the frozen best
cell from discovery.

**Why a proxy.** Without `ct_tick` there is no unscreened CFD history at all. The index is the
closest price to the CFD that has 10 months of history and is not a Binance trade price: it is
computed from spot venues and freezes with them. It can stand in for returns, |returns|, realised
vol and reopen gaps/drifts, not for the CFD spread, quote rate or the bots' fills. Because the index
may be a few seconds stale relative to the CFD, every proxy return target starts one bar after T
(the no-skip version is reported but never used to select). Proxy results only *select*; only Tier B
(real CFD, traded broker) confirms. If `ct_tick` lands, A-cfd is run with the same code and split,
and selection uses A-cfd wherever it exists (A-proxy is then a robustness column).

**Tier B is protected in code**: `tiers.guard()` makes every loader refuse dates >= 2026-11-21
unless `--tier confirm`, and `--tier confirm` refuses to run before the seal's confirmation date
and checks the seal's SHA-256 (`sealed/*.sha256`).

**Seals.** K = 15 is fixed now for the whole programme: every sealed hypothesis is tested once at
one-sided alpha = 0.05/15 = 0.00333, whatever the number finally sealed.

* **SEAL-1** (`sealed/confirm_v1.json`, sealed 2026-11-20 22:00:21 UTC, before any Tier B data existed;
  sha256 `ad0a417ca482317cc9a1b6e55f2964a97bb75fe0b732ad81591dd3ddcbc9c1cb`): carry-forward candidates
  from prior studies, C01 (H46: Binance 60 s activity -> next-minute CFD realised vol, icmarketssc) and
  C02 (H54: ax1m trades agreeing with 60 s Binance flow earn less). Window 2026-11-21 .. 2027-01-07,
  confirmation date **2027-01-08**.
* **SEAL-2** (`sealed/confirm_v2.json`, sealed 2026-11-21 03:00:04 UTC from the Tier A-cfd run on icmarketssc
  ct_tick, before any Tier B data was read; sha256
  `a797bbbfde397fbb7dca947bb30a1ecc84f6b17a48abe30e91326a9a208b2fba`): C03 H48 (bn_act_vol_z -> CFD quote rate,
  tick_1), C04 H30 (|dOI| z -> rv_1), C05 H03 (basis_z240 -> ret_1), C06 H38 (XPT 15-min return -> ret_1). Window
  2026-11-22 .. 2027-01-07, confirmation date 2027-01-08. Candidates H40/H43 excluded under rule 5 (registry
  CHANGES 2026-11-21 03:00); H46 already sealed as C01. Six of 15 slots used; alpha stays 0.05/15.
* **SEAL-3..n** (after further Tier A work): at most 9 more. To keep confirmation data
  strictly *after* selection, the confirmation window of a later seal starts on the UTC day after it
  is written (not 2026-11-21). The selection rule is fixed now (section 5).

**Forward data needed** (alpha 0.00333 one-sided, power 0.8, z = 2.71 + 0.84 = 3.55):

* Continuous-panel IC hypotheses: hour-block IC SD ~0.14 (binance1m) -> blocks = (3.55 x 0.14 / IC)^2:
  IC 0.05 -> ~100 hour-blocks (~5 trading days), IC 0.03 -> ~275 (~14 days), IC 0.02 -> ~620 (~31 days).
* ax1m filter (C02): SD ~8.5 bp/trade, agree share ~20 %: a 2 bp gap needs
  n = (3.55 x 8.5)^2 x (1/0.2 + 1/0.8) / 2^2 ~ 1,400 trades in total (~3 weeks of ax1m at ~70/day).
* Event hypotheses (F7 gaps, one obs per closure): correlation rho needs n = (3.55 / atanh(rho))^2 + 3:
  rho 0.5 -> 45 closures (~9 weeks of daily breaks), rho 0.3 -> 135 (~27 weeks). Weekend-only tests
  cannot be confirmed in under a year; F7 seals (if any) get confirmation date 2027-03-05 at the earliest.

## 3. Clock, targets, controls

See `registry.py`. In short: T = 1-minute bar close; decision D = T + 2 s; Binance data usable if
stamped <= D - 250 ms, which for 1-minute buckets means "buckets ending <= T" for any lag up to 2 s;
robustness = drop the last bucket (stale1). CFD targets from the fill time T + 2.75 s; proxy targets
from the index close one bar after T. Horizons 1, 5, 15, 60 minutes. Targets ret, |ret|, realised
vol, CFD spread change, CFD quote rate; event targets for F7/F9.

## 4. Statistics and multiple testing

* Test cell = hypothesis x variant x target x horizon (x closure type for F7).
* Panel cells: partial Spearman IC per 1-hour block (residuals on the controls), averaged by UTC day,
  t across days (day clusters), p one-sided (two-sided for sign-0 hypotheses H34-H36). Also raw IC,
  Newey-West HAC slope t (lags h + 1), walk-forward by month (expanding, >= 2 months training) OOS dR2
  and OOS IC.
* Event cells (F7, F9, H24): Spearman across events and OLS slope with HC3 errors; 2,000-draw event
  bootstrap CI.
* Hierarchy: cell p -> hypothesis p by Simes over the hypothesis's cells -> Benjamini-Hochberg at
  q = 0.10 across hypotheses scored in the discovery slice. Reported alongside: flat BH over all cells,
  per-family counts, and the effective number of tests (Li & Ji 2005 eigenvalue count on the
  correlation matrix of all features, and on the matrix of cell statistics across days).

## 5. Selection rule for the next seal (fixed now)

A hypothesis is a confirmation candidate only if all hold:

1. discovery hypothesis-level BH q <= 0.10;
2. its best discovery cell (highest t in the registered direction; for sign 0 the highest |t|, whose
   sign is then frozen) has, on the validation slice, the same sign and one-sided p < 0.05;
3. walk-forward OOS IC > 0 over discovery + validation months;
4. for return targets on Tier A-cfd: the standalone gross edge (|z| > 1, hold h) is reported; it is not
   a gate, since deployment value is decided by the bot-overlay tests;
5. it has a stated use (bot filter, sizing, stop, spread guard, session rule).

Candidates are ranked by validation t; at most 13 are sealed, preferring (a) hypotheses that map to a
bot change, (b) cells the traded broker can score within 2027-01-08 (panel cells) over event cells.
Each seal fixes feature, target, horizon, controls, statistic, broker, window and pass rule exactly
as in SEAL-1.

## 6. Pass criteria at confirmation

* Panel cell: partial IC (day-cluster t) in the registered direction with one-sided p < 0.00333.
* Event cell: OLS slope (HC3) in the registered direction with one-sided p < 0.00333.
* Overlay: Welch (or the stated) statistic one-sided p < 0.00333 **and** the filtered strategy's mean
  net bp/trade above the baseline's.
* Deployment additionally needs a positive net effect at the traded broker's spread; a confirmed
  volatility effect is reported for sizing/stops with its expected bp effect.

## 7. Commands

```bash
export DB_PATH=/root/axioma-analytics/webapp/data/axioma.db LEADLAG_CACHE=/root/axioma-analytics/research/leadlag/cache \
       LEADLAG_ENV_FILE=/root/axioma-analytics/.env
nice -n 10 venv/bin/python research/binance_wide/run.py --tier explore           # 2026-11-05..20
nice -n 10 venv/bin/python research/binance_wide/run.py --tier proxy             # Tier A-proxy
nice -n 10 venv/bin/python research/binance_wide/run.py --tier cfd               # Tier A-cfd (needs ct_tick)
nice -n 10 venv/bin/python research/binance_wide/run.py --tier confirm --seal confirm_v1.json   # on/after 2027-01-08
```

## 8. Hypotheses (generated from registry.py; 59 hypotheses in 10 families)

* F1 Price lead / de-noising: 5
* F2 Taker order flow: 9
* F3 Book: 5
* F4 Basis / premium / funding: 5
* F5 Positioning: 6
* F6 Cross-asset on Binance: 9
* F7 Off-hours price discovery: 6
* F8 Volatility / regime / liquidity: 4
* F9 Event time: 4
* F10 Strategy overlays: 6

| Key | Fam | Statement | Variants | Targets | h (min) | Sign | Kind | Tiers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| H01 | F1 | Binance perp return over the last w minutes predicts the CFD (lead / continuation). | bn_ret_1m, bn_ret_5m, bn_ret_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H02 | F1 | CFD under-moving Binance over w minutes catches up (divergence). | div_1m, div_5m, div_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H03 | F1 | A rich Binance perp vs the CFD (basis z) is closed by the CFD moving up. | basis_z60, basis_z240 | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H04 | F1 | Binance INDEX (spot composite) above the CFD mid predicts the CFD moving up. | idxgap_z60, idxgap_z240 | ret | 1, 5, 15, 60 | + | panel | cfd, explore, confirm |
| H05 | F1 | Slow Binance trend (60/240 min) continues in the CFD. | bn_ret_60m, bn_ret_240m | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H06 | F2 | Taker volume imbalance over w minutes predicts the CFD. | tfi_vol_1m, tfi_vol_5m, tfi_vol_15m, tfi_vol_60m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H07 | F2 | Taker count imbalance (aggTrades) predicts the CFD. | tfi_cnt_1m, tfi_cnt_5m, tfi_cnt_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H08 | F2 | Standardised signed taker volume (flow intensity) predicts the CFD. | sflow_z_1m, sflow_z_5m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H09 | F2 | Large taker orders (>= previous day's 99th pct size) predict the CFD. | big_1m, big_5m, big_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H10 | F2 | Sweeps (taker orders walking >= 2 levels) predict the CFD. | sweep_1m, sweep_5m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H11 | F2 | Buy-vs-sell average taker order size skew predicts the CFD. | sizeskew_5m, sizeskew_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H12 | F2 | Flow toxicity (VPIN-like) predicts CFD volatility. | vpin_30m, vpin_60m | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H13 | F2 | Binance price impact per unit flow (Kyle lambda) predicts CFD volatility and spread. | kyle_60m | absret, rv, spr | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H14 | F2 | Unabsorbed flow (flow z minus return z) predicts the CFD. | absorb_5m, absorb_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H15 | F3 | Archived depth imbalance (+-0.2/1/2 %) predicts the CFD at 1-60 min. | depth_imb_0p2, depth_imb_1, depth_imb_2 | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H16 | F3 | Change of depth imbalance over w predicts the CFD. | ddepth_5m, ddepth_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H17 | F3 | Thin Binance book (low +-1 % depth) predicts CFD volatility / spread. | neg_depth_z | absret, rv, spr | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H18 | F3 | Live L2 (10-level imbalance, multi-level OFI, microprice deviation) predicts the CFD. | l2_depth_imb_10, l2_mlofi_1m, l2_micro_dev | ret | 1, 5, 15 | + | panel | explore, confirm |
| H19 | F3 | Binance L1 spread widening predicts CFD spread / volatility. | bn_spread_z | absret, rv, spr | 1, 5, 15 | + | panel | explore, confirm |
| H20 | F4 | A high perp premium (crowded longs) predicts lower CFD returns. | neg_prem_z, neg_prem_bp | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H21 | F4 | A rising premium over w (perp leading its index) predicts the CFD moving up. | dprem_5m, dprem_15m, dprem_60m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H22 | F4 | High last funding rate predicts lower CFD returns. | neg_funding | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H23 | F4 | High predicted funding (mean premium since last print) predicts lower CFD returns. | neg_pred_funding | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H24 | F4 | Before a 4-hourly funding print the CFD moves against the predicted payer side. | neg_pred_funding | pre_settle_ret | - | + | event | proxy, cfd, explore, confirm |
| H25 | F5 | OI building with the move predicts continuation. | oi_flow_5m, oi_flow_15m, oi_flow_60m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H26 | F5 | Top traders adding longs (position ratio up over 60 min) predicts the CFD up. | top_ls_d60 | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H27 | F5 | Crowded retail longs (account long/short ratio z) predict lower CFD returns. | neg_retail_ls_z | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H28 | F5 | metrics taker long/short volume ratio predicts the CFD. | taker_ls_z | ret | 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H29 | F5 | Liquidation-like moves (|1m ret| > 4 sd with OI falling) revert in the CFD. | liq_rev | ret | 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H30 | F5 | Large |OI change| predicts CFD volatility. | doi_abs_z | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H31 | F6 | Silver perp return leads gold. | xag_ret_5m, xag_ret_15m, xag_ret_60m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H32 | F6 | High gold/silver ratio (z) predicts lower gold returns. | neg_gsr_z | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H33 | F6 | Crypto-native gold rich vs XAUUSDT (PAXG / XAUT premium z) predicts gold up. | paxg_prem_z, xaut_prem_z | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H34 | F6 | BTC return predicts gold (two-sided). | btc_ret_5m, btc_ret_15m, btc_ret_60m | ret | 1, 5, 15, 60 | two-sided | panel | proxy, cfd, explore, confirm |
| H35 | F6 | SPY/QQQ perp returns predict gold (two-sided), all hours. | spy_ret_15m, qqq_ret_15m, spy_ret_60m, qqq_ret_60m | ret | 15, 60 | two-sided | panel | proxy, cfd, explore, confirm |
| H36 | F6 | SPY/QQQ perp returns while US cash equities are closed predict gold (two-sided). | spy_ret_15m, qqq_ret_15m, spy_ret_60m, qqq_ret_60m | ret | 15, 60 | two-sided | panel (us_cash_closed) | proxy, cfd, explore, confirm |
| H37 | F6 | Oil perp return predicts gold (+, commodity/inflation factor). | cl_ret_15m, cl_ret_60m | ret | 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H38 | F6 | Platinum perp return leads gold. | xpt_ret_5m, xpt_ret_15m | ret | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H39 | F6 | Cross-asset Binance vol (BTC, XAG) predicts CFD gold volatility. | btc_rv_z, xag_rv_z | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H40 | F7 | Perp return during a CFD closure predicts the reopen gap (+). | cl_bn_ret | gap | - | + | event | proxy, cfd, explore, confirm |
| H41 | F7 | Unpriced closure move (perp move minus gap) predicts post-reopen CFD drift. | cl_resid | drift_5, drift_15, drift_60 | - | + | event | proxy, cfd, explore, confirm |
| H42 | F7 | Perp realised vol during the closure predicts |gap| and post-reopen vol / spread. | cl_bn_rv | absgap, rv_reopen_15, spr_reopen_5 | - | + | event | proxy, cfd, explore, confirm |
| H43 | F7 | Cross-asset moves during the closure (XAG, PAXG) predict the gap (+); BTC two-sided. | cl_xag_ret, cl_paxg_ret | gap | - | + | event | proxy, cfd, explore, confirm |
| H44 | F7 | Perp taker flow imbalance during the closure predicts the gap. | cl_tfi | gap | - | + | event | proxy, cfd, explore, confirm |
| H45 | F7 | Binance perp minus CFD at reopen + 1 min predicts drift over the next 5-60 min. | ro_basis | drift1_5, drift1_15, drift1_60 | - | + | event | proxy, cfd, explore, confirm |
| H46 | F8 | Binance activity (volume / count z) predicts CFD volatility beyond its own vol. | bn_act_vol_z, bn_act_cnt_z, bn_act_vol5_z | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H47 | F8 | Binance realised vol predicts CFD volatility beyond the CFD's own. | bn_rv_15m, bn_rv_60m | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H48 | F8 | Binance activity predicts CFD spread widening and quote rate. | bn_act_vol_z, bn_rv_15m | spr, tick | 1, 5, 15 | + | panel | cfd, explore, confirm |
| H49 | F8 | Binance vol regime shift (rv_15 / rv_240) predicts CFD volatility. | bn_rv_ratio | absret, rv | 1, 5, 15, 60 | + | panel | proxy, cfd, explore, confirm |
| H50 | F9 | At scheduled US release minutes, the Binance first-minute move predicts the CFD's next 5-15 min. | ev_bn_ret_1m | ret | 5, 15 | + | event (ev_macro) | proxy, cfd, explore, confirm |
| H51 | F9 | At scheduled releases, CFD-minus-Binance divergence in the release minute closes. | ev_div_1m | ret | 5, 15 | + | event (ev_macro) | proxy, cfd, explore, confirm |
| H52 | F9 | Binance pre-open drift (60 min) predicts the CFD after session opens. | ev_bn_ret_60m | ret | 15, 60 | + | event (ev_open) | proxy, cfd, explore, confirm |
| H53 | F9 | Binance activity before a release predicts CFD |move| after it. | ev_bn_act_z | absret, rv | 5, 15 | + | event (ev_macro) | proxy, cfd, explore, confirm |
| H54 | F10 | ax1m: trades where 60 s Binance taker flow AGREES with the side lose more (skip them). | tfi_vol_60s | pnl_diff | - | + | overlay | explore, confirm |
| H55 | F10 | ax1m: skipping entries when Binance activity z > 2 improves net bp/trade. | bn_act_vol_z | pnl_diff | - | + | overlay | explore, confirm |
| H56 | F10 | 5m bot: trades where 5-min Binance flow agrees with the side lose more (skip them). | tfi_vol_5m | pnl_diff | - | + | overlay | explore, confirm |
| H57 | F10 | 5m bot: entering only when the basis z agrees with the side improves net bp/trade. | basis_z60 | pnl_diff | - | + | overlay | explore, confirm |
| H58 | F10 | Both bots: blocking entries within 5 min after a scheduled release improves net bp/trade. | ev_macro | pnl_diff | - | + | overlay | explore, confirm |
| H59 | F10 | Both bots: blocking entries in the first 15 min after a reopen improves net bp/trade. | reopen_15 | pnl_diff | - | + | overlay | explore, confirm |

Rationales: see `registry.py` (field `rationale`).


## 9. Status of runs (appended 2026-11-21)

* Void (look-ahead / control bugs, see registry CHANGES 22:35 UTC): `output/binance_wide/proxy_void_2026-11-20`,
  `explore_void_2026-11-20`. A smoke test printed results for 2026-01-05..02-15 (disclosed in CHANGES).
* Valid: `proxy` (A-proxy), `cfd` (A-cfd, icmarketssc, the selection basis for SEAL-2), `cfd_acg` (A-cfd on
  acgmarkets, robustness only), `explore`.
* Known limitation found after SEAL-2 (does not change the seals): the house statistic (Spearman within 1-hour
  blocks of residuals) is biased for features that are constant or slow within an hour (funding, positioning
  ratios, 60/240-minute returns, sparse liq_rev): their block t can be very large while the Newey-West slope t
  is ~0 (H05, H22, H29). FINDINGS reports the HAC slope next to every result; confirm.py reports it for panel
  seals (report-only; the sealed pass rule is unchanged).

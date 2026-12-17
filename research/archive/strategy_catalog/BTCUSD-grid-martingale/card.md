# BTCUSD-grid-martingale

**RESEARCH ONLY - demo-only at most - NOT deployable to live**

**Deploy status: NOT DEPLOYABLE** (research only; no strategy.toml, not in the deploy catalog, no bot, unit or cron job runs it). Research verdict: no claimable edge - held-out return -100.0 % with max drawdown 100.0 %; the held-out account was ruined on 2026-08-21 07:16; held-out rolling starts ruined: 49 / 81 (60 %) within 30 days, 21 / 21 (100 %) within 90 days; held-out bootstrap: 78 % of 90-day paths ruined

Run `BTCUSD-gm-20261125T011955Z` (2026-11-25T01:19:55Z), pre-registration gm-v1 sha256 `b7545a13024b` (research/archive/grid_martingale/PREREGISTRATION.md), code base commit `8547bb1`, starting equity 10,000 USD per symbol, base order 1 % of it.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance BTCUSDT perp 1m klines. cTrader BTCUSD depth exists only for 2026-11-07 .. 11-23 (48449283/114, 48664595/10026, both retired), far too short for this test.

Window prices (first open, last close, low, high): in-sample 91977.50, 62859.90, 57758.60, 97932.10; held-out 62792.30, 61959.30, 61375.20, 87385.10.

## Strategy

Two baskets always on, long (buys every s below its last fill) and short (sells every s above). Level k holds base x m^k; a basket closes whole at its average price +- s (take-profit) and restarts at once. **No stop loss, no level limit, no exposure cap** in the headline variant: a basket ends only at its take-profit or when the account is liquidated. The ceiling variant is the same with at most N levels per basket (N: cumulative notional at the first price <= 5x equity), still without a stop.

* chosen on in-sample, headline (no stop, no cap): spacing 100 bp, factor 2.0, take-profit 100 bp (best return / max drawdown among non-ruined cells)
* chosen on in-sample, ceiling: spacing 400 bp, factor 1.3, max 19 levels (best return / max drawdown among non-ruined cells)

In-sample, no stop, no cap (headline): **9 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

In-sample, explicit ceiling (comparison): **4 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Variant | Window | Spacing / factor | Return | Max DD | Worst exposure: gross x equity0 / peak leverage / deepest level L, S (leverage 200x = liquidated: 1 / 0.5 %) | Ruined | Rolling ruin 30 d | Rolling ruin 90 d | Bootstrap ruin 30 d / 90 d | Underwater, recovery |
|---|---|---|---|---|---|---|---|---|---|---|
| no stop, no cap (headline) | in-sample | 100 bp / 2.0 | +395.4 % | 44.0 % | 74.1x / 36.2x / 13, 12 | no | 19 / 204 (9 %) | 52 / 144 (36 %) | 15 % / 36 % | longest 4.5 d; 0.2 d below peak at end |
| no stop, no cap (headline) | held-out | 100 bp / 2.0 | -100.0 % | 100.0 % | 92.3x / 200.0x / 5, 13 | yes, 2026-08-21 07:16 (day 19.3) | 49 / 81 (60 %) | 21 / 21 (100 %) | 42 % / 78 % | never (ruined) |
| explicit ceiling (comparison) | in-sample | 400 bp / 1.3 (max 19 levels) | +7.4 % | 6.0 % | 0.6x / 0.6x / 12, 6 | no | 0 / 204 (0 %) | 0 / 144 (0 %) | 0 % / 0 % | longest 28.6 d; 0.4 d below peak at end |
| explicit ceiling (comparison) | held-out | 400 bp / 1.3 (max 19 levels) | +0.5 % | 3.8 % | 0.5x / 0.5x / 8, 9 | no | 0 / 81 (0 %) | 0 / 21 (0 %) | 0 % / 2 % | longest 62.2 d; 12.6 d below peak at end |

## Ruin picture

* **no stop, no cap (headline), held-out.** Started with 10,000 USD on 2026-08-02: ruined on 2026-08-21 07:16 after 19.3 days, when the price had moved +22.2 % from the window's first price; the account was liquidated and everything was lost. Before that, gross exposure reached 92.3x the starting equity and the deepest basket held 13 levels. Accounts started every day in this window: 49 / 81 (60 %) ruined within 30 days, 21 / 21 (100 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 42 % ruined by day 30, 78 % by day 90; median return -100.0 %, 5th percentile -100.0 %.
* **no stop, no cap (headline), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 49,540 USD (+395.4 %) with a worst drawdown of 44.0 % (2026-01-31 18:44). Worst gross exposure 74.1x the starting equity, peak leverage 36.2x, deepest basket 13 levels. Longest time below a previous equity peak 4.5 days; still 0.2 days below its peak at the end (not recovered). Accounts started every day in this window: 19 / 204 (9 %) ruined within 30 days, 52 / 144 (36 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 15 % ruined by day 30, 36 % by day 90; median return +87.4 %, 5th percentile -100.0 %.
* **explicit ceiling (comparison), held-out.** Started with 10,000 USD on 2026-08-02: ended at 10,046 USD (+0.5 %) with a worst drawdown of 3.8 % (2026-09-21 20:27). Worst gross exposure 0.5x the starting equity, peak leverage 0.5x, deepest basket 9 levels. Longest time below a previous equity peak 62.2 days; still 12.6 days below its peak at the end (not recovered). Accounts started every day in this window: 0 / 81 (0 %) ruined within 30 days, 0 / 21 (0 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 0 % ruined by day 30, 2 % by day 90; median return +0.4 %, 5th percentile -24.2 %.
* **explicit ceiling (comparison), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 10,736 USD (+7.4 %) with a worst drawdown of 6.0 % (2026-02-06 00:19). Worst gross exposure 0.6x the starting equity, peak leverage 0.6x, deepest basket 12 levels. Longest time below a previous equity peak 28.6 days; still 0.4 days below its peak at the end (not recovered). Accounts started every day in this window: 0 / 204 (0 %) ruined within 30 days, 0 / 144 (0 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 0 % ruined by day 30, 0 % by day 90; median return +1.3 %, 5th percentile -5.0 %.

## Doubling versus equity (one basket, no retracement)

* m = 2.0, spacing 100 bp: level k is 2.0^k x the base (100 USD). The basket's notional passes the account's equity at level 6 (64x the base on that level alone), after a 5.9 % move against the first entry. A single order alone is larger than the equity at level 7 (128x the base, 6.8 % against the first entry). Without a retracement the account is ruined while holding 13 levels, at a 11.4 % move against the first entry (at the fill of that level).

| Level | Size x base | Adverse move to level | Cumulative notional x equity | Loss at level (USD) | Ruin price move (this many levels held) | Ruined before next level |
|---|---|---|---|---|---|---|
| 0 | 1.0 | 0.00 % | 0.01 | 0 | not reachable | no |
| 1 | 2.0 | 1.00 % | 0.03 | 1 | not reachable | no |
| 2 | 4.0 | 1.99 % | 0.07 | 4 | not reachable | no |
| 3 | 8.0 | 2.97 % | 0.15 | 12 | not reachable | no |
| 4 | 16.0 | 3.94 % | 0.30 | 27 | not reachable | no |
| 5 | 32.0 | 4.90 % | 0.60 | 58 | not reachable | no |
| 6 | 64.0 | 5.85 % | 1.20 | 121 | 83.56 % | no |
| 7 | 128.0 | 6.79 % | 2.38 | 246 | 44.77 % | no |
| 8 | 256.0 | 7.73 % | 4.72 | 495 | 25.96 % | no |
| 9 | 512.0 | 8.65 % | 9.35 | 988 | 17.04 % | no |
| 10 | 1024.0 | 9.56 % | 18.51 | 1,967 | 13.05 % | no |
| 11 | 2048.0 | 10.47 % | 36.66 | 3,904 | 11.51 % | no |
| 12 | 4096.0 | 11.36 % | 72.60 | 7,742 | 11.36 % | yes |

Costs of the fills are included; the other basket's level 0 (it offsets one base) is ignored.

## In-sample grid (the choice; held-out never used)

### no stop, no cap (headline)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | none | +209.8 % | 39.7 % | 5.28 | no | 29, 29 |
| 25 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-01-13 22:10 | 16, 19 |
| 25 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2025-12-12 16:03 | 14, 13 |
| 50 | 1.3 | none | +89.6 % | 27.4 % | 3.27 | no | 25, 21 |
| 50 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-02-06 01:55 | 15, 19 |
| 50 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-29 16:34 | 14, 12 |
| 100 | 1.3 | none | +66.3 % | 79.0 % | 0.84 | no | 26, 18 |
| 100 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-06-03 03:50 | 18, 12 |
| 100 | 2.0 | none | +395.4 % | 44.0 % | 8.99 | no | 13, 12 |
| 200 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-02-06 00:13 | 24, 6 |
| 200 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-02-05 17:20 | 16, 8 |
| 200 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-02-06 00:13 | 12, 6 |
| 400 | 1.3 | none | +7.4 % | 6.0 % | 1.23 | no | 12, 6 |
| 400 | 1.6 | none | +23.2 % | 27.3 % | 0.85 | no | 12, 6 |
| 400 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-02-06 00:08 | 11, 4 |

### explicit ceiling (comparison)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | 19 | -100.0 % | 100.0 % | - | yes, 2026-02-05 20:17 | 19, 19 |
| 25 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-02-05 15:23 | 12, 12 |
| 25 | 2.0 | 8 | -100.0 % | 100.0 % | - | yes, 2026-05-06 10:20 | 8, 8 |
| 50 | 1.3 | 19 | +25.3 % | 42.0 % | 0.60 | no | 19, 19 |
| 50 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-02-06 00:10 | 12, 12 |
| 50 | 2.0 | 8 | -9.3 % | 74.2 % | -0.13 | no | 8, 8 |
| 100 | 1.3 | 19 | +2.1 % | 44.5 % | 0.05 | no | 19, 18 |
| 100 | 1.6 | 12 | +21.8 % | 46.3 % | 0.47 | no | 12, 12 |
| 100 | 2.0 | 8 | -22.3 % | 74.1 % | -0.30 | no | 8, 8 |
| 200 | 1.3 | 19 | +20.8 % | 62.2 % | 0.33 | no | 19, 12 |
| 200 | 1.6 | 12 | -5.2 % | 75.6 % | -0.07 | no | 12, 9 |
| 200 | 2.0 | 8 | +15.9 % | 54.0 % | 0.30 | no | 8, 8 |
| 400 | 1.3 | 19 | +7.4 % | 6.0 % | 1.23 | no | 12, 6 |
| 400 | 1.6 | 12 | +23.2 % | 27.3 % | 0.85 | no | 12, 6 |
| 400 | 2.0 | 8 | +25.3 % | 38.4 % | 0.66 | no | 8, 6 |

## Cost sensitivity (chosen cells, not used for the choice)

| Variant | Costs | Side cost (bp) | In-sample return / DD | Held-out return / DD |
|---|---|---|---|---|
| no stop, no cap (headline) | fee_5bp | 5.220 | +391.0 % / 44.1 % | -100.0 % / 100.0 % (ruined 2026-08-21 07:16) |
| no stop, no cap (headline) | cfd_costs | 0.715 | +430.5 % / 43.1 % | -100.0 % / 100.0 % (ruined 2026-08-21 07:16) |
| explicit ceiling (comparison) | fee_5bp | 5.220 | +7.3 % / 6.0 % | +0.5 % / 3.8 % |
| explicit ceiling (comparison) | cfd_costs | 0.715 | +7.5 % / 6.0 % | +0.5 % / 3.8 % |

## Costs

```json
{
 "path": "binance USD-M taker",
 "side_cost_bp": 4.72,
 "fee_bp_per_side": 4.5,
 "spread_rt_bp": 0.02,
 "delay_rt_bp": 0.42,
 "funding": "Binance fundingRate prints on (long - short) units x price",
 "cfd_sensitivity": {
  "commission": 0.0,
  "spread": 0.84,
  "slip": 0.17,
  "delay": 0.42,
  "side_cost_bp": 0.715,
  "financing": "Binance funding stands in for the cTrader swap"
 }
}
```

## Limits

* Bar path: open, then low and high in the order implied by the close, then close; the true order inside a minute is unknown. Fills at the level price exactly (no queue, no partial fill, no slippage beyond the delay allowance); the deepest levels would move a real book.
* Ruin = equity <= 0.5 % of gross notional (an assumed maintenance rate; Binance's tiers rise with position size, which would liquidate the deep baskets earlier). Hedge mode assumed. No initial-margin check: the headline variant adds levels at any leverage (the peak leverage column shows how far beyond an exchange limit it went).
* Base size fixed at 1 % of the starting equity (100 USD); returns scale with it, and the ruin distance shrinks as it grows.
* Rolling starts overlap and are not independent. The bootstrap resamples 7-day blocks, which shortens real multi-week trends, the very thing that ruins a martingale: its ruin shares can understate the risk.
* One market period per window (in-sample about 7.7 months, held-out 3.6 months). A held-out window without a large one-way move would show few ruins and still say nothing about the next one.
* CFD sensitivity uses Binance funding as the financing stand-in; the cTrader swap rates are not recorded in the repo (unverified).

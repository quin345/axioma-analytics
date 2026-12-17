# XAUUSD-grid-martingale

**RESEARCH ONLY - demo-only at most - NOT deployable to live**

**Deploy status: NOT DEPLOYABLE** (research only; no strategy.toml, not in the deploy catalog, no bot, unit or cron job runs it). Research verdict: no claimable edge - held-out return +6.4 % with max drawdown 3.8 %; held-out bootstrap: 20 % of 90-day paths ruined

Run `XAUUSD-gm-20261125T011955Z` (2026-11-25T01:19:55Z), pre-registration gm-v1 sha256 `b7545a13024b` (research/archive/grid_martingale/PREREGISTRATION.md), code base commit `8547bb1`, starting equity 10,000 USD per symbol, base order 1 % of it.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance XAUUSDT perp 1m klines (from its listing, 2025-12-11 08:05 UTC). The icmarketssc XAUUSD CFD tick history exists (Fabric market.ct_tick since 2025-12-11) and carries the same price (SYSTEM_MAP section 9), but the perp is the execution model here; the CFD's weekend closures and gaps are not modelled.

Window prices (first open, last close, low, high): in-sample 4217.00, 4054.80, 3948.18, 5625.34; held-out 4060.30, 3612.84, 3596.04, 4700.63.

## Strategy

Two baskets always on, long (buys every s below its last fill) and short (sells every s above). Level k holds base x m^k; a basket closes whole at its average price +- s (take-profit) and restarts at once. **No stop loss, no level limit, no exposure cap** in the headline variant: a basket ends only at its take-profit or when the account is liquidated. The ceiling variant is the same with at most N levels per basket (N: cumulative notional at the first price <= 5x equity), still without a stop.

* chosen on in-sample, headline (no stop, no cap): spacing 100 bp, factor 1.6, take-profit 100 bp (best return / max drawdown among non-ruined cells)
* chosen on in-sample, ceiling: spacing 400 bp, factor 1.3, max 19 levels (best return / max drawdown among non-ruined cells)

In-sample, no stop, no cap (headline): **9 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

In-sample, explicit ceiling (comparison): **0 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Variant | Window | Spacing / factor | Return | Max DD | Worst exposure: gross x equity0 / peak leverage / deepest level L, S (leverage 200x = liquidated: 1 / 0.5 %) | Ruined | Rolling ruin 30 d | Rolling ruin 90 d | Bootstrap ruin 30 d / 90 d | Underwater, recovery |
|---|---|---|---|---|---|---|---|---|---|---|
| no stop, no cap (headline) | in-sample | 100 bp / 1.6 | +87.6 % | 22.9 % | 17.2x / 17.3x / 15, 14 | no | 15 / 204 (7 %) | 29 / 144 (20 %) | 6 % / 21 % | longest 9.7 d; 0.2 d below peak at end |
| no stop, no cap (headline) | held-out | 100 bp / 1.6 | +6.4 % | 3.8 % | 2.0x / 2.1x / 10, 10 | no | 0 / 81 (0 %) | 0 / 21 (0 %) | 2 % / 20 % | longest 8.4 d; 1.4 d below peak at end |
| explicit ceiling (comparison) | in-sample | 400 bp / 1.3 (max 19 levels) | +3.5 % | 2.5 % | 0.3x / 0.4x / 6, 8 | no | 0 / 204 (0 %) | 0 / 144 (0 %) | 0 % / 0 % | longest 44.3 d; 44.3 d below peak at end |
| explicit ceiling (comparison) | held-out | 400 bp / 1.3 (max 19 levels) | -0.6 % | 0.9 % | 0.1x / 0.1x / 6, 4 | no | 0 / 81 (0 %) | 0 / 21 (0 %) | 0 % / 0 % | longest 48.5 d; 48.5 d below peak at end |

## Ruin picture

* **no stop, no cap (headline), held-out.** Started with 10,000 USD on 2026-08-02: ended at 10,639 USD (+6.4 %) with a worst drawdown of 3.8 % (2026-08-13 00:34). Worst gross exposure 2.0x the starting equity, peak leverage 2.1x, deepest basket 10 levels. Longest time below a previous equity peak 8.4 days; still 1.4 days below its peak at the end (not recovered). Accounts started every day in this window: 0 / 81 (0 %) ruined within 30 days, 0 / 21 (0 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 2 % ruined by day 30, 20 % by day 90; median return +6.0 %, 5th percentile -100.0 %.
* **no stop, no cap (headline), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 18,760 USD (+87.6 %) with a worst drawdown of 22.9 % (2026-01-21 06:27). Worst gross exposure 17.2x the starting equity, peak leverage 17.3x, deepest basket 15 levels. Longest time below a previous equity peak 9.7 days; still 0.2 days below its peak at the end (not recovered). Accounts started every day in this window: 15 / 204 (7 %) ruined within 30 days, 29 / 144 (20 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 6 % ruined by day 30, 21 % by day 90; median return +17.3 %, 5th percentile -100.0 %.
* **explicit ceiling (comparison), held-out.** Started with 10,000 USD on 2026-08-02: ended at 9,941 USD (-0.6 %) with a worst drawdown of 0.9 % (2026-11-19 23:39). Worst gross exposure 0.1x the starting equity, peak leverage 0.1x, deepest basket 6 levels. Longest time below a previous equity peak 48.5 days; still 48.5 days below its peak at the end (not recovered). Accounts started every day in this window: 0 / 81 (0 %) ruined within 30 days, 0 / 21 (0 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 0 % ruined by day 30, 0 % by day 90; median return +0.0 %, 5th percentile -1.3 %.
* **explicit ceiling (comparison), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 10,352 USD (+3.5 %) with a worst drawdown of 2.5 % (2026-01-28 23:39). Worst gross exposure 0.3x the starting equity, peak leverage 0.4x, deepest basket 8 levels. Longest time below a previous equity peak 44.3 days; still 44.3 days below its peak at the end (not recovered). Accounts started every day in this window: 0 / 204 (0 %) ruined within 30 days, 0 / 144 (0 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 0 % ruined by day 30, 0 % by day 90; median return +0.4 %, 5th percentile -1.4 %.

## Doubling versus equity (one basket, no retracement)

* m = 1.6, spacing 100 bp: level k is 1.6^k x the base (100 USD). The basket's notional passes the account's equity at level 8 (43x the base on that level alone), after a 7.7 % move against the first entry. A single order alone is larger than the equity at level 11 (176x the base, 10.5 % against the first entry). Without a retracement the account is ruined while holding 17 levels, at a 15.0 % move against the first entry.

| Level | Size x base | Adverse move to level | Cumulative notional x equity | Loss at level (USD) | Ruin price move (this many levels held) | Ruined before next level |
|---|---|---|---|---|---|---|
| 0 | 1.0 | 0.00 % | 0.01 | 0 | not reachable | no |
| 1 | 1.6 | 1.00 % | 0.03 | 1 | not reachable | no |
| 2 | 2.6 | 1.99 % | 0.05 | 4 | not reachable | no |
| 3 | 4.1 | 2.97 % | 0.09 | 9 | not reachable | no |
| 4 | 6.6 | 3.94 % | 0.15 | 18 | not reachable | no |
| 5 | 10.5 | 4.90 % | 0.25 | 34 | not reachable | no |
| 6 | 16.8 | 5.85 % | 0.41 | 60 | not reachable | no |
| 7 | 26.8 | 6.79 % | 0.65 | 101 | not reachable | no |
| 8 | 42.9 | 7.73 % | 1.04 | 169 | 94.81 % | no |
| 9 | 68.7 | 8.65 % | 1.66 | 276 | 62.01 % | no |
| 10 | 110.0 | 9.56 % | 2.64 | 446 | 42.04 % | no |
| 11 | 175.9 | 10.47 % | 4.19 | 717 | 29.97 % | no |
| 12 | 281.5 | 11.36 % | 6.64 | 1,148 | 22.80 % | no |
| 13 | 450.4 | 12.25 % | 10.52 | 1,830 | 18.65 % | no |
| 14 | 720.6 | 13.13 % | 16.68 | 2,912 | 16.40 % | no |
| 15 | 1152.9 | 13.99 % | 26.43 | 4,627 | 15.32 % | no |
| 16 | 1844.7 | 14.85 % | 41.87 | 7,344 | 14.97 % | yes |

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
| 11 | 2048.0 | 10.47 % | 36.66 | 3,905 | 11.51 % | no |
| 12 | 4096.0 | 11.36 % | 72.60 | 7,743 | 11.36 % | yes |

Costs of the fills are included; the other basket's level 0 (it offsets one base) is ignored.

## In-sample grid (the choice; held-out never used)

### no stop, no cap (headline)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-01-21 06:26 | 18, 29 |
| 25 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2025-12-11 08:05 | 1, 19 |
| 25 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2025-12-11 08:05 | 1, 14 |
| 50 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-03-19 12:48 | 29, 25 |
| 50 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-01-28 23:01 | 10, 18 |
| 50 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-21 04:55 | 9, 14 |
| 100 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-01-28 23:01 | 6, 24 |
| 100 | 1.6 | none | +87.6 % | 22.9 % | 3.82 | no | 15, 14 |
| 100 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-28 23:39 | 6, 12 |
| 200 | 1.3 | none | +11.4 % | 10.2 % | 1.12 | no | 14, 14 |
| 200 | 1.6 | none | +49.5 % | 46.5 % | 1.06 | no | 14, 13 |
| 200 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-28 21:48 | 3, 11 |
| 400 | 1.3 | none | +3.5 % | 2.5 % | 1.42 | no | 6, 8 |
| 400 | 1.6 | none | +7.2 % | 5.6 % | 1.27 | no | 6, 8 |
| 400 | 2.0 | none | +19.4 % | 15.8 % | 1.23 | no | 6, 8 |

### explicit ceiling (comparison)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | 19 | +66.4 % | 78.3 % | 0.85 | no | 19, 19 |
| 25 | 1.6 | 12 | -7.7 % | 85.7 % | -0.09 | no | 12, 12 |
| 25 | 2.0 | 8 | +18.5 % | 68.6 % | 0.27 | no | 8, 8 |
| 50 | 1.3 | 19 | +41.7 % | 54.3 % | 0.77 | no | 19, 19 |
| 50 | 1.6 | 12 | -10.7 % | 70.0 % | -0.15 | no | 12, 12 |
| 50 | 2.0 | 8 | +43.3 % | 48.0 % | 0.90 | no | 8, 8 |
| 100 | 1.3 | 19 | +30.9 % | 63.2 % | 0.49 | no | 19, 19 |
| 100 | 1.6 | 12 | +52.2 % | 86.2 % | 0.61 | no | 12, 12 |
| 100 | 2.0 | 8 | +10.6 % | 29.5 % | 0.36 | no | 8, 8 |
| 200 | 1.3 | 19 | +11.4 % | 10.2 % | 1.12 | no | 14, 14 |
| 200 | 1.6 | 12 | +32.1 % | 39.6 % | 0.81 | no | 12, 12 |
| 200 | 2.0 | 8 | +39.6 % | 37.0 % | 1.07 | no | 8, 8 |
| 400 | 1.3 | 19 | +3.5 % | 2.5 % | 1.42 | no | 6, 8 |
| 400 | 1.6 | 12 | +7.2 % | 5.6 % | 1.27 | no | 6, 8 |
| 400 | 2.0 | 8 | +19.4 % | 15.8 % | 1.23 | no | 6, 8 |

## Cost sensitivity (chosen cells, not used for the choice)

| Variant | Costs | Side cost (bp) | In-sample return / DD | Held-out return / DD |
|---|---|---|---|---|
| no stop, no cap (headline) | fee_5bp | 5.225 | +86.7 % / 23.0 % | +6.3 % / 3.8 % |
| no stop, no cap (headline) | cfd_costs | 0.990 | +94.2 % / 22.4 % | +7.1 % / 3.7 % |
| explicit ceiling (comparison) | fee_5bp | 5.225 | +3.5 % / 2.5 % | -0.6 % / 0.9 % |
| explicit ceiling (comparison) | cfd_costs | 0.990 | +3.6 % / 2.5 % | -0.6 % / 0.9 % |

## Costs

```json
{
 "path": "binance USD-M taker",
 "side_cost_bp": 4.725,
 "fee_bp_per_side": 4.5,
 "spread_rt_bp": 0.03,
 "delay_rt_bp": 0.42,
 "funding": "Binance fundingRate prints on (long - short) units x price",
 "cfd_sensitivity": {
  "commission": 0.89,
  "spread": 0.5,
  "slip": 0.17,
  "delay": 0.42,
  "side_cost_bp": 0.99,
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

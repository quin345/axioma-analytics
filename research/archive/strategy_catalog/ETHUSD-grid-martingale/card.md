# ETHUSD-grid-martingale

**RESEARCH ONLY - demo-only at most - NOT deployable to live**

**Deploy status: NOT DEPLOYABLE** (research only; no strategy.toml, not in the deploy catalog, no bot, unit or cron job runs it). Research verdict: no claimable edge - held-out return -100.0 % with max drawdown 100.0 %; the held-out account was ruined on 2026-11-08 21:55; held-out rolling starts ruined: 12 / 81 (15 %) within 30 days, 11 / 21 (52 %) within 90 days; held-out bootstrap: 49 % of 90-day paths ruined

Run `ETHUSD-gm-20261125T011955Z` (2026-11-25T01:19:55Z), pre-registration gm-v1 sha256 `b7545a13024b` (research/archive/grid_martingale/PREREGISTRATION.md), code base commit `8547bb1`, starting equity 10,000 USD per symbol, base order 1 % of it.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance ETHUSDT perp 1m klines. **No cTrader ETHUSD price series exists**: Fabric market.ct_tick holds XAUUSD only, market.ct_depth (Fabric) and ct_depth (QuestDB) hold no ETHUSD stream; icmarketssc symbol 10029 appears only in journalled demo trades (checked 2026-11-25).

Window prices (first open, last close, low, high): in-sample 3322.80, 1861.68, 1503.60, 3403.77; held-out 1844.17, 1756.73, 1710.01, 2806.76.

## Strategy

Two baskets always on, long (buys every s below its last fill) and short (sells every s above). Level k holds base x m^k; a basket closes whole at its average price +- s (take-profit) and restarts at once. **No stop loss, no level limit, no exposure cap** in the headline variant: a basket ends only at its take-profit or when the account is liquidated. The ceiling variant is the same with at most N levels per basket (N: cumulative notional at the first price <= 5x equity), still without a stop.

* chosen on in-sample, headline (no stop, no cap): spacing 100 bp, factor 1.6, take-profit 100 bp (best return / max drawdown among non-ruined cells)
* chosen on in-sample, ceiling: spacing 100 bp, factor 1.3, max 19 levels (best return / max drawdown among non-ruined cells)

In-sample, no stop, no cap (headline): **10 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

In-sample, explicit ceiling (comparison): **7 of 15 cells were ruined** on the single in-sample path; the chosen cell is a survivor of that filter, not evidence that the cell is safe.

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Variant | Window | Spacing / factor | Return | Max DD | Worst exposure: gross x equity0 / peak leverage / deepest level L, S (leverage 200x = liquidated: 1 / 0.5 %) | Ruined | Rolling ruin 30 d | Rolling ruin 90 d | Bootstrap ruin 30 d / 90 d | Underwater, recovery |
|---|---|---|---|---|---|---|---|---|---|---|
| no stop, no cap (headline) | in-sample | 100 bp / 1.6 | +237.2 % | 45.3 % | 27.2x / 28.6x / 15, 15 | no | 7 / 204 (3 %) | 13 / 144 (9 %) | 9 % / 21 % | longest 2.4 d; 0.3 d below peak at end |
| no stop, no cap (headline) | held-out | 100 bp / 1.6 | -100.0 % | 100.0 % | 66.3x / 200.0x / 18, 14 | yes, 2026-11-08 21:55 (day 98.9) | 12 / 81 (15 %) | 11 / 21 (52 %) | 23 % / 49 % | never (ruined) |
| explicit ceiling (comparison) | in-sample | 100 bp / 1.3 (max 19 levels) | +70.4 % | 26.6 % | 4.6x / 4.8x / 19, 18 | no | 3 / 204 (1 %) | 4 / 144 (3 %) | 1 % / 10 % | longest 5.3 d; 0.4 d below peak at end |
| explicit ceiling (comparison) | held-out | 100 bp / 1.3 (max 19 levels) | -100.0 % | 100.0 % | 6.6x / 200.0x / 5, 19 | yes, 2026-08-21 22:07 (day 19.9) | 18 / 81 (22 %) | 18 / 21 (86 %) | 14 % / 40 % | never (ruined) |

## Ruin picture

* **no stop, no cap (headline), held-out.** Started with 10,000 USD on 2026-08-02: ruined on 2026-11-08 21:55 after 98.9 days, when the price had moved +11.2 % from the window's first price; the account was liquidated and everything was lost. Before that, gross exposure reached 66.3x the starting equity and the deepest basket held 18 levels. Accounts started every day in this window: 12 / 81 (15 %) ruined within 30 days, 11 / 21 (52 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 23 % ruined by day 30, 49 % by day 90; median return +28.5 %, 5th percentile -100.0 %.
* **no stop, no cap (headline), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 33,718 USD (+237.2 %) with a worst drawdown of 45.3 % (2026-01-31 17:12). Worst gross exposure 27.2x the starting equity, peak leverage 28.6x, deepest basket 15 levels. Longest time below a previous equity peak 2.4 days; still 0.3 days below its peak at the end (not recovered). Accounts started every day in this window: 7 / 204 (3 %) ruined within 30 days, 13 / 144 (9 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 9 % ruined by day 30, 21 % by day 90; median return +78.7 %, 5th percentile -100.0 %.
* **explicit ceiling (comparison), held-out.** Started with 10,000 USD on 2026-08-02: ruined on 2026-08-21 22:07 after 19.9 days, when the price had moved +37.6 % from the window's first price; the account was liquidated and everything was lost. Before that, gross exposure reached 6.6x the starting equity and the deepest basket held 19 levels. Accounts started every day in this window: 18 / 81 (22 %) ruined within 30 days, 18 / 21 (86 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 14 % ruined by day 30, 40 % by day 90; median return +10.7 %, 5th percentile -100.0 %.
* **explicit ceiling (comparison), in-sample.** Started with 10,000 USD on 2025-12-11: ended at 17,043 USD (+70.4 %) with a worst drawdown of 26.6 % (2026-01-31 18:43). Worst gross exposure 4.6x the starting equity, peak leverage 4.8x, deepest basket 19 levels. Longest time below a previous equity peak 5.3 days; still 0.4 days below its peak at the end (not recovered). Accounts started every day in this window: 3 / 204 (1 %) ruined within 30 days, 4 / 144 (3 %) within 90 days (overlapping starts). Bootstrap (300 resampled 90-day paths): 1 % ruined by day 30, 10 % by day 90; median return +25.0 %, 5th percentile -100.0 %.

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
| 16 | 1844.7 | 14.85 % | 41.87 | 7,345 | 14.97 % | yes |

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
| 9 | 512.0 | 8.65 % | 9.35 | 989 | 17.04 % | no |
| 10 | 1024.0 | 9.56 % | 18.51 | 1,967 | 13.05 % | no |
| 11 | 2048.0 | 10.47 % | 36.66 | 3,905 | 11.51 % | no |
| 12 | 4096.0 | 11.36 % | 72.60 | 7,744 | 11.36 % | yes |

Costs of the fills are included; the other basket's level 0 (it offsets one base) is ignored.

## In-sample grid (the choice; held-out never used)

### no stop, no cap (headline)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-01-13 22:10 | 28, 30 |
| 25 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2025-12-18 17:17 | 20, 15 |
| 25 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2025-12-12 15:34 | 14, 10 |
| 50 | 1.3 | none | -100.0 % | 100.0 % | - | yes, 2026-01-20 22:33 | 28, 18 |
| 50 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-01-13 22:10 | 17, 18 |
| 50 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2025-12-12 15:58 | 13, 6 |
| 100 | 1.3 | none | +78.3 % | 35.1 % | 2.23 | no | 23, 18 |
| 100 | 1.6 | none | +237.2 % | 45.3 % | 5.23 | no | 15, 15 |
| 100 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-20 22:33 | 13, 10 |
| 200 | 1.3 | none | +50.3 % | 70.1 % | 0.72 | no | 24, 14 |
| 200 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-01-31 18:43 | 16, 7 |
| 200 | 2.0 | none | -100.0 % | 100.0 % | - | yes, 2026-01-31 17:11 | 12, 7 |
| 400 | 1.3 | none | +15.0 % | 19.5 % | 0.77 | no | 16, 7 |
| 400 | 1.6 | none | -100.0 % | 100.0 % | - | yes, 2026-02-05 20:22 | 15, 6 |
| 400 | 2.0 | none | +199.8 % | 79.9 % | 2.50 | no | 12, 7 |

### explicit ceiling (comparison)

| Spacing (bp) | Factor | Max levels | Return | Max DD | Return / DD | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|
| 25 | 1.3 | 19 | -100.0 % | 100.0 % | - | yes, 2026-01-31 18:43 | 19, 19 |
| 25 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-01-31 18:43 | 12, 12 |
| 25 | 2.0 | 8 | -100.0 % | 100.0 % | - | yes, 2026-04-14 14:30 | 8, 8 |
| 50 | 1.3 | 19 | -100.0 % | 100.0 % | - | yes, 2026-01-31 18:43 | 19, 18 |
| 50 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-02-05 12:55 | 12, 12 |
| 50 | 2.0 | 8 | +3.1 % | 86.8 % | 0.04 | no | 8, 8 |
| 100 | 1.3 | 19 | +70.4 % | 26.6 % | 2.65 | no | 19, 18 |
| 100 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-01-31 18:43 | 12, 12 |
| 100 | 2.0 | 8 | -23.3 % | 85.2 % | -0.27 | no | 8, 8 |
| 200 | 1.3 | 19 | +33.6 % | 45.8 % | 0.73 | no | 19, 14 |
| 200 | 1.6 | 12 | -100.0 % | 100.0 % | - | yes, 2026-02-06 00:13 | 12, 7 |
| 200 | 2.0 | 8 | -26.9 % | 81.7 % | -0.33 | no | 8, 8 |
| 400 | 1.3 | 19 | +15.0 % | 19.5 % | 0.77 | no | 16, 7 |
| 400 | 1.6 | 12 | +38.7 % | 77.8 % | 0.50 | no | 12, 7 |
| 400 | 2.0 | 8 | -36.2 % | 69.5 % | -0.52 | no | 8, 7 |

## Cost sensitivity (chosen cells, not used for the choice)

| Variant | Costs | Side cost (bp) | In-sample return / DD | Held-out return / DD |
|---|---|---|---|---|
| no stop, no cap (headline) | fee_5bp | 5.240 | +234.6 % / 45.4 % | -100.0 % / 100.0 % (ruined 2026-11-08 21:55) |
| no stop, no cap (headline) | cfd_costs | 9.525 | +212.2 % / 46.5 % | -100.0 % / 100.0 % (ruined 2026-11-08 21:55) |
| explicit ceiling (comparison) | fee_5bp | 5.240 | +69.7 % / 26.7 % | -100.0 % / 100.0 % (ruined 2026-08-21 22:07) |
| explicit ceiling (comparison) | cfd_costs | 9.525 | +63.0 % / 27.1 % | -100.0 % / 100.0 % (ruined 2026-08-21 22:03) |

## Costs

```json
{
 "path": "binance USD-M taker",
 "side_cost_bp": 4.74,
 "fee_bp_per_side": 4.5,
 "spread_rt_bp": 0.06,
 "delay_rt_bp": 0.42,
 "funding": "Binance fundingRate prints on (long - short) units x price",
 "cfd_sensitivity": {
  "commission": 0.0,
  "spread": 17.6,
  "slip": 1.03,
  "delay": 0.42,
  "side_cost_bp": 9.525000000000002,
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

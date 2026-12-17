# BTCUSD-grid-killswitch500

**RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog.**

**Deploy status: NOT DEPLOYED** (research only; card.md and results.json only, no strategy.toml and no card.json, so neither the deploy loader nor the factory index lists it; no bot, config, unit or cron job runs it). Research verdict: no claimable edge - held-out return -5.5 % with max drawdown 7.1 %; the switch fired on the held-out path on 2026-08-19 15:06 (realised loss 550 USD); mean held-out rolling 90-day return -5.3 %; mean held-out bootstrap 90-day return -4.7 %

Run `BTCUSD-ks500-20261125T030413Z`, pre-registration gm-v1 + addendum A (ks500), research/archive/grid_martingale/PREREGISTRATION.md sha256 `7e121176c435` at the held-out run (`56af5aab17c3` at the in-sample run, before A.6 was appended); in-sample phase done 2026-11-25T02:44:58Z, held-out run started 2026-11-25T03:00:49Z; code base `64f16de`.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance BTCUSDT perp 1m klines. cTrader BTCUSD depth exists only for 2026-11-07 .. 11-23 (48449283/114, 48664595/10026, both retired), far too short for this test.

Window prices (first open, last close, low, high): in-sample 91977.50, 62859.90, 57758.60, 97932.10; held-out 62792.30, 61959.30, 61375.20, 87385.10.

## Strategy and the kill switch

The gm-v1 grid + martingale unchanged: two baskets always on, long (buys every s below its last fill) and short (sells every s above), level k holds 100 USD x m^k, a basket closes whole at its average price +- s and restarts; no level limit, no exposure cap. Account: 10,000 USD per symbol, Binance taker costs and funding as in gm-v1.

**Kill switch:** when the account's loss from its starting 10,000 USD reaches 500 USD (equity <= 9,500 USD, open positions marked to market) every position is closed at the market price, every grid order is cancelled and the account stops trading for the rest of the run. Inside a bar it fires at the exact price where equity reaches 9,500 USD; after a gap (previous close to open) it can only fire at the open; the closing fills pay the normal cost. Overshoot = realised loss - 500 USD.

* chosen on in-sample with the switch on (addendum A.3, re-picked): spacing 50 bp, factor 1.6, take-profit 50 bp (every cell stopped in-sample: the one whose switch fired latest)
* gm-v1 choice without the switch, for comparison: no stop 100 bp / 2.0, ceiling 400 bp / 1.3
* in-sample, **the switch fired in 15 of 15 cells** on the single in-sample path

**Every cell's switch fired in-sample**; the cell that lasted longest was carried forward.

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Window | Spacing / factor | Return | Max DD | Switch fired | Loss when it fired / realised loss, USD | Rolling 90-day starts that hit the switch | Bootstrap 90-day paths that hit the switch | Mean 90-day return: rolling / bootstrap | Ruined |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | 50 bp / 1.6 | -7.5 % | 45.0 % | 2026-02-06 01:47 (day 57.1, continuous) | 500 / 753 (overshoot 253: all closing cost) | 125 / 144 (87 %) | 258 / 300 (86 %) | +9.5 % / +7.2 % | no |
| held-out | 50 bp / 1.6 | -5.5 % | 7.1 % | 2026-08-19 15:06 (day 17.6, fill_cost) | 512 / 550 (overshoot 50: 12 at the fire from fill cost + closing cost 38) | 21 / 21 (100 %) | 297 / 300 (99 %) | -5.3 % / -4.7 % | no |

Loss column: loss marked to market at the moment the switch fired / realised loss after closing (USD). Overshoot = realised - 500.

## The overshoot, in plain words

* **held-out.** Started with 10,000 USD on 2026-08-02. The switch fired on 2026-08-19 15:06 (day 17.6) at 66,410.90, +5.8 % from the window's first price. It closed 79,613 USD of gross notional (deepest basket 13 levels). Loss at that moment 512.21 USD (12.21 USD beyond 500; cause: the cost of the grid fill that crossed the threshold); the closing fills cost 37.58 USD; realised loss 549.78 USD, **49.78 USD beyond the 500 USD limit**. Max drawdown 7.1 % (2026-08-19 15:06): the threshold is from the starting equity, so profits made before the stop were given back as well. Accounts started every day: 81 / 81 (100 %) hit the switch within 30 days, 21 / 21 (100 %) within 90 days (overlapping starts; worst realised loss 549.78 USD). Bootstrap (300 resampled 90-day paths): 94 % hit it by day 30, 99 % by day 90, worst realised loss 751.44 USD; mean return -4.7 %, median -5.3 %, 5th percentile -5.6 %.
* **in-sample.** Started with 10,000 USD on 2025-12-11. The switch fired on 2026-02-06 01:47 (day 57.1) at 65,180.60, -29.1 % from the window's first price. It closed 535,144 USD of gross notional (deepest basket 17 levels). Loss at that moment 500.00 USD (0.00 USD beyond 500; cause: none: it fired at the exact threshold price inside a bar); the closing fills cost 252.59 USD; realised loss 752.59 USD, **252.59 USD beyond the 500 USD limit**. Max drawdown 45.0 % (2026-02-06 01:47): the threshold is from the starting equity, so profits made before the stop were given back as well. Accounts started every day: 157 / 204 (77 %) hit the switch within 30 days, 125 / 144 (87 %) within 90 days (overlapping starts; worst realised loss 904.37 USD). Bootstrap (300 resampled 90-day paths): 80 % hit it by day 30, 86 % by day 90, worst realised loss 934.44 USD; mean return +7.2 %, median -5.3 %, 5th percentile -6.0 %.
* **Worst over every simulated account** (both windows: single paths, rolling starts, bootstrap paths): realised loss 934.44 USD (in-sample bootstrap), i.e. 434.44 USD beyond the 500 USD limit. The largest loss beyond 500 USD already present at the moment of firing (price gap, fill cost or funding) was 30.11 USD in any account; the rest of every overshoot is the cost of closing the position.
* **If the switch is checked only once a minute** (at each bar's close, filled there): in-sample: fired 2026-02-06 01:47, realised loss 2,028.78 USD; held-out: fired 2026-08-19 15:06, realised loss 567.97 USD.
* One basket alone with no retracement (spacing 50 bp, factor 1.6, costs included) is 500 USD down by the time its order number 13 fills (the first order is number 1), a 5.84 % move against its first entry, with up to 70,521 USD of notional open: the stop closes a position up to 141x the loss it limits. On real paths both baskets and the profits made before the stop change this (see the gross notional closed above).

## Comparison with the earlier no-stop results (gm-v1, unchanged)

| Design | Window | Spacing / factor | Return | Max DD | Ruined | Switch fired | Rolling 90-day starts ruined | Bootstrap 90-day ruin |
|---|---|---|---|---|---|---|---|---|
| gm-v1 no stop, no cap | in-sample | 100 bp / 2.0 | +395.4 % | 44.0 % | no | n/a | 52 / 144 (36 %) | 36 % |
| gm-v1 no stop, no cap | held-out | 100 bp / 2.0 | -100.0 % | 100.0 % | yes, 2026-08-21 07:16 | n/a | 21 / 21 (100 %) | 78 % |
| gm-v1 ceiling, no stop | in-sample | 400 bp / 1.3 (max 19 levels) | +7.4 % | 6.0 % | no | n/a | 0 / 144 (0 %) | 0 % |
| gm-v1 ceiling, no stop | held-out | 400 bp / 1.3 (max 19 levels) | +0.5 % | 3.8 % | no | n/a | 0 / 21 (0 %) | 2 % |
| **ks500 kill switch (this card)** | in-sample | 50 bp / 1.6 | -7.5 % | 45.0 % | no | 2026-02-06 01:47 (day 57.1, continuous) | 0 / 144 (0 %) | 0 % |
| **ks500 kill switch (this card)** | held-out | 50 bp / 1.6 | -5.5 % | 7.1 % | no | 2026-08-19 15:06 (day 17.6, fill_cost) | 0 / 21 (0 %) | 0 % |

## Rolling starts and bootstrap

| Window | Sample | Accounts | Hit the switch | Ruined | Mean return | Median return | Worst return | Worst realised loss (USD) | Worst overshoot at the fire: gap, fill cost or funding (USD) |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | rolling starts, 30 days | 204 | 157 / 204 (77 %) | 0 | -0.6 % | -5.2 % | -6.6 % | 656.58 | 16.48 |
| in-sample | rolling starts, 90 days | 144 | 125 / 144 (87 %) | 0 | +9.5 % | -5.3 % | -9.0 % | 904.37 | 16.48 |
| in-sample | bootstrap, 90 days | 300 | 86 % (by day 30: 80 %) | 0 % | +7.2 % | -5.3 % | 5th pct -6.0 % | 934.44 | 30.11 |
| held-out | rolling starts, 30 days | 81 | 81 / 81 (100 %) | 0 | -5.3 % | -5.2 % | -5.5 % | 549.78 | 12.21 |
| held-out | rolling starts, 90 days | 21 | 21 / 21 (100 %) | 0 | -5.3 % | -5.2 % | -5.5 % | 549.78 | 12.21 |
| held-out | bootstrap, 90 days | 300 | 99 % (by day 30: 94 %) | 0 % | -4.7 % | -5.3 % | 5th pct -5.6 % | 751.44 | 18.10 |

## In-sample grid with the switch (the choice; held-out never used)

| Spacing (bp) | Factor | Return | Max DD | Return / DD | Switch fired | Realised loss (USD) | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|---|
| 25 | 1.3 | -5.4 % | 7.2 % | - | 2025-12-15 18:30 | 536.86 | no | 21, 19 |
| 25 | 1.6 | -8.9 % | 33.3 % | - | 2026-01-13 22:10 | 887.75 | no | 16, 18 |
| 25 | 2.0 | -5.5 % | 7.0 % | - | 2025-12-11 03:07 | 547.16 | no | 10, 3 |
| 50 | 1.3 | -5.3 % | 10.9 % | - | 2026-01-20 22:33 | 527.01 | no | 20, 15 |
| 50 | 1.6 | -7.5 % | 45.0 % | - | 2026-02-06 01:47 | 752.59 | no | 15, 17 |
| 50 | 2.0 | -5.6 % | 6.3 % | - | 2025-12-11 21:30 | 560.58 | no | 7, 10 |
| 100 | 1.3 | -5.1 % | 10.9 % | - | 2026-02-05 20:15 | 514.77 | no | 18, 10 |
| 100 | 1.6 | -5.5 % | 22.0 % | - | 2026-02-05 20:53 | 549.37 | no | 14, 9 |
| 100 | 2.0 | -5.4 % | 15.8 % | - | 2026-01-20 22:33 | 543.83 | no | 10, 8 |
| 200 | 1.3 | -5.0 % | 6.4 % | - | 2026-02-02 03:31 | 504.67 | no | 14, 6 |
| 200 | 1.6 | -5.1 % | 10.8 % | - | 2026-02-03 18:44 | 511.25 | no | 11, 8 |
| 200 | 2.0 | -5.2 % | 10.3 % | - | 2026-01-31 18:43 | 520.53 | no | 9, 6 |
| 400 | 1.3 | -5.0 % | 5.5 % | - | 2026-02-06 00:14 | 502.28 | no | 12, 4 |
| 400 | 1.6 | -5.0 % | 5.8 % | - | 2026-02-05 15:07 | 503.86 | no | 9, 4 |
| 400 | 2.0 | -5.0 % | 6.2 % | - | 2026-02-04 17:27 | 504.63 | no | 7, 4 |

## Sensitivities (chosen cell, not used for the choice or the claim)

| Sensitivity | Side cost (bp) | Switch checked | In-sample return / DD / switch | Held-out return / DD / switch |
|---|---|---|---|---|
| switch checked once per 1m bar, filled at its close | 4.720 | bar close | -20.3 % / 52.6 % / fired 2026-02-06 01:47, realised 2,028.78 USD | -5.7 % / 8.0 % / fired 2026-08-19 15:06, realised 567.97 USD |
| fee 5 bp per side | 5.220 | every path point | -7.8 % / 44.5 % / fired 2026-02-06 01:47, realised 779.25 USD | -5.3 % / 6.9 % / fired 2026-08-19 15:05, realised 525.96 USD |
| cTrader CFD costs | 0.715 | every path point | -5.6 % / 48.3 % / fired 2026-02-06 01:48, realised 561.34 USD | -5.1 % / 7.0 % / fired 2026-08-19 15:06, realised 505.70 USD |

## Reproduction check (switch off)

* in-sample: 32 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).
* held-out: 2 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).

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

* The switch closes the whole position at one price with no market impact. At the deepest levels the gross notional closed is many times the account; a real close of that size would move the price against it, so the realised loss here is a lower bound.
* Inside a 1-minute bar the price path is modelled (open, low/high, high/low, close) and the switch fires at the exact crossing price, as if equity were watched tick by tick and the close were instant. The bar-close sensitivity shows what once-a-minute polling costs.
* Gaps: a Binance perp trades around the clock, so 1m open-to-previous-close gaps are small. The cTrader XAUUSD CFD closes every weekend and daily; its gaps (not modelled here) would make the overshoot larger.
* Grid orders inside a gap are booked at their level prices (pre-registered convention, section 4); a real gap would fill them at the open.
* The threshold is fixed at 9,500 USD and does not trail: an account that first earned 3,000 USD loses 3,500 USD from its peak before the switch fires.
* One market period per window (in-sample about 7.7 months, held-out 3.6 months); rolling starts overlap; the 7-day block bootstrap shortens real multi-week trends.
* The in-sample re-pick looks at 15 cells on one path and keeps the best; the chosen cell is a survivor of that filter.

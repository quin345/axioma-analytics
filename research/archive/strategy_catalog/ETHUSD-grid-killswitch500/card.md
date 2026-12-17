# ETHUSD-grid-killswitch500

**RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog.**

**Deploy status: NOT DEPLOYED** (research only; card.md and results.json only, no strategy.toml and no card.json, so neither the deploy loader nor the factory index lists it; no bot, config, unit or cron job runs it). Research verdict: no claimable edge - held-out return -5.0 % with max drawdown 5.1 %; the switch fired on the held-out path on 2026-09-11 13:59 (realised loss 503 USD); mean held-out rolling 90-day return -5.0 %; mean held-out bootstrap 90-day return -1.3 %

Run `ETHUSD-ks500-20261125T031457Z`, pre-registration gm-v1 + addendum A (ks500), research/archive/grid_martingale/PREREGISTRATION.md sha256 `7e121176c435` at the held-out run (`56af5aab17c3` at the in-sample run, before A.6 was appended); in-sample phase done 2026-11-25T02:55:11Z, held-out run started 2026-11-25T03:00:49Z; code base `64f16de`.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance ETHUSDT perp 1m klines. **No cTrader ETHUSD price series exists**: Fabric market.ct_tick holds XAUUSD only, market.ct_depth (Fabric) and ct_depth (QuestDB) hold no ETHUSD stream; icmarketssc symbol 10029 appears only in journalled demo trades (checked 2026-11-25).

Window prices (first open, last close, low, high): in-sample 3322.80, 1861.68, 1503.60, 3403.77; held-out 1844.17, 1756.73, 1710.01, 2806.76.

## Strategy and the kill switch

The gm-v1 grid + martingale unchanged: two baskets always on, long (buys every s below its last fill) and short (sells every s above), level k holds 100 USD x m^k, a basket closes whole at its average price +- s and restarts; no level limit, no exposure cap. Account: 10,000 USD per symbol, Binance taker costs and funding as in gm-v1.

**Kill switch:** when the account's loss from its starting 10,000 USD reaches 500 USD (equity <= 9,500 USD, open positions marked to market) every position is closed at the market price, every grid order is cancelled and the account stops trading for the rest of the run. Inside a bar it fires at the exact price where equity reaches 9,500 USD; after a gap (previous close to open) it can only fire at the open; the closing fills pay the normal cost. Overshoot = realised loss - 500 USD.

* chosen on in-sample with the switch on (addendum A.3, re-picked): spacing 400 bp, factor 1.3, take-profit 400 bp (every cell stopped in-sample: the one whose switch fired latest)
* gm-v1 choice without the switch, for comparison: no stop 100 bp / 1.6, ceiling 100 bp / 1.3
* in-sample, **the switch fired in 15 of 15 cells** on the single in-sample path

**Every cell's switch fired in-sample**; the cell that lasted longest was carried forward.

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Window | Spacing / factor | Return | Max DD | Switch fired | Loss when it fired / realised loss, USD | Rolling 90-day starts that hit the switch | Bootstrap 90-day paths that hit the switch | Mean 90-day return: rolling / bootstrap | Ruined |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | 400 bp / 1.3 | -5.0 % | 6.1 % | 2026-02-05 06:47 (day 56.3, continuous) | 500 / 502 (overshoot 2: all closing cost) | 102 / 144 (71 %) | 104 / 300 (35 %) | -2.7 % / +0.5 % | no |
| held-out | 400 bp / 1.3 | -5.0 % | 5.1 % | 2026-09-11 13:59 (day 40.6, continuous) | 500 / 503 (overshoot 3: all closing cost) | 21 / 21 (100 %) | 133 / 300 (44 %) | -5.0 % / -1.3 % | no |

Loss column: loss marked to market at the moment the switch fired / realised loss after closing (USD). Overshoot = realised - 500.

## The overshoot, in plain words

* **held-out.** Started with 10,000 USD on 2026-08-02. The switch fired on 2026-09-11 13:59 (day 40.6) at 2,631.82, +42.7 % from the window's first price. It closed 6,185 USD of gross notional (deepest basket 10 levels). Loss at that moment 500.00 USD (0.00 USD beyond 500; cause: none: it fired at the exact threshold price inside a bar); the closing fills cost 2.93 USD; realised loss 502.93 USD, **2.93 USD beyond the 500 USD limit**. Max drawdown 5.1 % (2026-09-11 13:59): the threshold is from the starting equity, so profits made before the stop were given back as well. Accounts started every day: 0 / 81 (0 %) hit the switch within 30 days, 21 / 21 (100 %) within 90 days (overlapping starts; worst realised loss 502.95 USD). Bootstrap (300 resampled 90-day paths): 8 % hit it by day 30, 44 % by day 90, worst realised loss 504.09 USD; mean return -1.3 %, median -0.9 %, 5th percentile -5.0 %.
* **in-sample.** Started with 10,000 USD on 2025-12-11. The switch fired on 2026-02-05 06:47 (day 56.3) at 2,066.82, -37.8 % from the window's first price. It closed 4,749 USD of gross notional (deepest basket 12 levels). Loss at that moment 500.00 USD (0.00 USD beyond 500; cause: none: it fired at the exact threshold price inside a bar); the closing fills cost 2.25 USD; realised loss 502.25 USD, **2.25 USD beyond the 500 USD limit**. Max drawdown 6.1 % (2026-02-05 06:47): the threshold is from the starting equity, so profits made before the stop were given back as well. Accounts started every day: 30 / 204 (15 %) hit the switch within 30 days, 102 / 144 (71 %) within 90 days (overlapping starts; worst realised loss 502.34 USD). Bootstrap (300 resampled 90-day paths): 5 % hit it by day 30, 35 % by day 90, worst realised loss 504.10 USD; mean return +0.5 %, median +2.2 %, 5th percentile -5.0 %.
* **Worst over every simulated account** (both windows: single paths, rolling starts, bootstrap paths): realised loss 504.10 USD (in-sample bootstrap), i.e. 4.10 USD beyond the 500 USD limit. The largest loss beyond 500 USD already present at the moment of firing (price gap, fill cost or funding) was 0.00 USD in any account; the rest of every overshoot is the cost of closing the position.
* **If the switch is checked only once a minute** (at each bar's close, filled there): in-sample: fired 2026-02-05 11:24, realised loss 510.95 USD; held-out: fired 2026-09-11 14:01, realised loss 523.48 USD.
* One basket alone with no retracement (spacing 400 bp, factor 1.3, costs included) is 500 USD down by the time its order number 12 fills (the first order is number 1), a 36.18 % move against its first entry, with up to 4,744 USD of notional open: the stop closes a position up to 9x the loss it limits. On real paths both baskets and the profits made before the stop change this (see the gross notional closed above).

## Comparison with the earlier no-stop results (gm-v1, unchanged)

| Design | Window | Spacing / factor | Return | Max DD | Ruined | Switch fired | Rolling 90-day starts ruined | Bootstrap 90-day ruin |
|---|---|---|---|---|---|---|---|---|
| gm-v1 no stop, no cap | in-sample | 100 bp / 1.6 | +237.2 % | 45.3 % | no | n/a | 13 / 144 (9 %) | 21 % |
| gm-v1 no stop, no cap | held-out | 100 bp / 1.6 | -100.0 % | 100.0 % | yes, 2026-11-08 21:55 | n/a | 11 / 21 (52 %) | 49 % |
| gm-v1 ceiling, no stop | in-sample | 100 bp / 1.3 (max 19 levels) | +70.4 % | 26.6 % | no | n/a | 4 / 144 (3 %) | 10 % |
| gm-v1 ceiling, no stop | held-out | 100 bp / 1.3 (max 19 levels) | -100.0 % | 100.0 % | yes, 2026-08-21 22:07 | n/a | 18 / 21 (86 %) | 40 % |
| **ks500 kill switch (this card)** | in-sample | 400 bp / 1.3 | -5.0 % | 6.1 % | no | 2026-02-05 06:47 (day 56.3, continuous) | 0 / 144 (0 %) | 0 % |
| **ks500 kill switch (this card)** | held-out | 400 bp / 1.3 | -5.0 % | 5.1 % | no | 2026-09-11 13:59 (day 40.6, continuous) | 0 / 21 (0 %) | 0 % |

## Rolling starts and bootstrap

| Window | Sample | Accounts | Hit the switch | Ruined | Mean return | Median return | Worst return | Worst realised loss (USD) | Worst overshoot at the fire: gap, fill cost or funding (USD) |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | rolling starts, 30 days | 204 | 30 / 204 (15 %) | 0 | -0.2 % | +0.2 % | -5.0 % | 502.29 | 0.00 |
| in-sample | rolling starts, 90 days | 144 | 102 / 144 (71 %) | 0 | -2.7 % | -5.0 % | -5.0 % | 502.34 | 0.00 |
| in-sample | bootstrap, 90 days | 300 | 35 % (by day 30: 5 %) | 0 % | +0.5 % | +2.2 % | 5th pct -5.0 % | 504.10 | 0.00 |
| held-out | rolling starts, 30 days | 81 | 0 / 81 (0 %) | 0 | -0.2 % | +0.1 % | -2.4 % | - | - |
| held-out | rolling starts, 90 days | 21 | 21 / 21 (100 %) | 0 | -5.0 % | -5.0 % | -5.0 % | 502.95 | 0.00 |
| held-out | bootstrap, 90 days | 300 | 44 % (by day 30: 8 %) | 0 % | -1.3 % | -0.9 % | 5th pct -5.0 % | 504.09 | 0.00 |

## In-sample grid with the switch (the choice; held-out never used)

| Spacing (bp) | Factor | Return | Max DD | Return / DD | Switch fired | Realised loss (USD) | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|---|
| 25 | 1.3 | -5.3 % | 7.5 % | - | 2025-12-12 15:53 | 528.48 | no | 20, 10 |
| 25 | 1.6 | -5.5 % | 7.7 % | - | 2025-12-12 15:34 | 554.98 | no | 14, 10 |
| 25 | 2.0 | -6.9 % | 15.0 % | - | 2025-12-12 15:31 | 688.86 | no | 12, 10 |
| 50 | 1.3 | -5.2 % | 6.9 % | - | 2025-12-15 18:35 | 516.16 | no | 18, 10 |
| 50 | 1.6 | -5.3 % | 7.7 % | - | 2025-12-12 15:58 | 533.40 | no | 13, 8 |
| 50 | 2.0 | -5.2 % | 5.4 % | - | 2025-12-11 03:10 | 523.20 | no | 9, 2 |
| 100 | 1.3 | -5.2 % | 14.7 % | - | 2026-01-31 18:43 | 519.06 | no | 19, 12 |
| 100 | 1.6 | -5.5 % | 20.0 % | - | 2026-01-20 22:33 | 549.70 | no | 14, 12 |
| 100 | 2.0 | -5.2 % | 7.7 % | - | 2025-12-15 18:35 | 522.27 | no | 9, 5 |
| 200 | 1.3 | -5.1 % | 8.4 % | - | 2026-01-31 18:43 | 506.00 | no | 15, 9 |
| 200 | 1.6 | -5.2 % | 12.9 % | - | 2026-01-31 17:11 | 517.75 | no | 12, 7 |
| 200 | 2.0 | -5.1 % | 5.6 % | - | 2025-12-16 04:49 | 510.50 | no | 8, 3 |
| 400 | 1.3 | -5.0 % | 6.1 % | - | 2026-02-05 06:47 | 502.25 | no | 12, 5 |
| 400 | 1.6 | -5.0 % | 7.3 % | - | 2026-01-31 17:12 | 503.81 | no | 9, 6 |
| 400 | 2.0 | -5.1 % | 10.0 % | - | 2026-01-31 16:16 | 509.04 | no | 8, 6 |

## Sensitivities (chosen cell, not used for the choice or the claim)

| Sensitivity | Side cost (bp) | Switch checked | In-sample return / DD / switch | Held-out return / DD / switch |
|---|---|---|---|---|
| switch checked once per 1m bar, filled at its close | 4.740 | bar close | -5.1 % / 6.2 % / fired 2026-02-05 11:24, realised 510.95 USD | -5.2 % / 5.4 % / fired 2026-09-11 14:01, realised 523.48 USD |
| fee 5 bp per side | 5.240 | every path point | -5.0 % / 6.1 % / fired 2026-02-05 06:47, realised 502.49 USD | -5.0 % / 5.1 % / fired 2026-09-11 13:59, realised 503.24 USD |
| cTrader CFD costs | 9.525 | every path point | -5.0 % / 6.1 % / fired 2026-02-05 06:47, realised 504.53 USD | -5.1 % / 5.1 % / fired 2026-09-11 13:59, realised 505.89 USD |

## Reproduction check (switch off)

* in-sample: 32 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).
* held-out: 2 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).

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

* The switch closes the whole position at one price with no market impact. At the deepest levels the gross notional closed is many times the account; a real close of that size would move the price against it, so the realised loss here is a lower bound.
* Inside a 1-minute bar the price path is modelled (open, low/high, high/low, close) and the switch fires at the exact crossing price, as if equity were watched tick by tick and the close were instant. The bar-close sensitivity shows what once-a-minute polling costs.
* Gaps: a Binance perp trades around the clock, so 1m open-to-previous-close gaps are small. The cTrader XAUUSD CFD closes every weekend and daily; its gaps (not modelled here) would make the overshoot larger.
* Grid orders inside a gap are booked at their level prices (pre-registered convention, section 4); a real gap would fill them at the open.
* The threshold is fixed at 9,500 USD and does not trail: an account that first earned 3,000 USD loses 3,500 USD from its peak before the switch fires.
* One market period per window (in-sample about 7.7 months, held-out 3.6 months); rolling starts overlap; the 7-day block bootstrap shortens real multi-week trends.
* The in-sample re-pick looks at 15 cells on one path and keeps the best; the chosen cell is a survivor of that filter.

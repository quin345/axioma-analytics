# XAUUSD-grid-killswitch500

**RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog.**

**Deploy status: NOT DEPLOYED** (research only; card.md and results.json only, no strategy.toml and no card.json, so neither the deploy loader nor the factory index lists it; no bot, config, unit or cron job runs it). Research verdict: no claimable edge - held-out return -0.6 % with max drawdown 0.9 %; the held-out return is not positive (the switch did not fire); mean held-out rolling 90-day return -0.2 %; mean held-out bootstrap 90-day return -0.1 %

Run `XAUUSD-ks500-20261125T031756Z`, pre-registration gm-v1 + addendum A (ks500), research/archive/grid_martingale/PREREGISTRATION.md sha256 `7e121176c435` at the held-out run (`56af5aab17c3` at the in-sample run, before A.6 was appended); in-sample phase done 2026-11-25T03:00:13Z, held-out run started 2026-11-25T03:00:49Z; code base `64f16de`.

## Data window (split fixed before the run, PREREGISTRATION.md section 2)

* in-sample: 2025-12-11 .. 2026-07-31 (choose spacing and martingale factor)
* embargo: 2026-08-01 .. 2026-08-01 (unused)
* held-out: 2026-08-02 .. 2026-11-19 (frozen choice evaluated once; never seen by the choice)
* forward: 2026-11-20 .. None (sealed, not read)

## Price series

Binance XAUUSDT perp 1m klines (from its listing, 2025-12-11 08:05 UTC). The icmarketssc XAUUSD CFD tick history exists (Fabric market.ct_tick since 2025-12-11) and carries the same price (SYSTEM_MAP section 9), but the perp is the execution model here; the CFD's weekend closures and gaps are not modelled.

Window prices (first open, last close, low, high): in-sample 4217.00, 4054.80, 3948.18, 5625.34; held-out 4060.30, 3612.84, 3596.04, 4700.63.

## Strategy and the kill switch

The gm-v1 grid + martingale unchanged: two baskets always on, long (buys every s below its last fill) and short (sells every s above), level k holds 100 USD x m^k, a basket closes whole at its average price +- s and restarts; no level limit, no exposure cap. Account: 10,000 USD per symbol, Binance taker costs and funding as in gm-v1.

**Kill switch:** when the account's loss from its starting 10,000 USD reaches 500 USD (equity <= 9,500 USD, open positions marked to market) every position is closed at the market price, every grid order is cancelled and the account stops trading for the rest of the run. Inside a bar it fires at the exact price where equity reaches 9,500 USD; after a gap (previous close to open) it can only fire at the open; the closing fills pay the normal cost. Overshoot = realised loss - 500 USD.

* chosen on in-sample with the switch on (addendum A.3, re-picked): spacing 400 bp, factor 1.3, take-profit 400 bp (best return / max drawdown among cells not stopped and not ruined in-sample)
* gm-v1 choice without the switch, for comparison: no stop 100 bp / 1.6, ceiling 400 bp / 1.3
* in-sample, **the switch fired in 14 of 15 cells** on the single in-sample path

## Results (starting equity 10,000 USD; return always next to its drawdown)

| Window | Spacing / factor | Return | Max DD | Switch fired | Loss when it fired / realised loss, USD | Rolling 90-day starts that hit the switch | Bootstrap 90-day paths that hit the switch | Mean 90-day return: rolling / bootstrap | Ruined |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | 400 bp / 1.3 | +3.5 % | 2.5 % | never | - | 0 / 144 (0 %) | 4 / 300 (1 %) | +1.1 % / +0.4 % | no |
| held-out | 400 bp / 1.3 | -0.6 % | 0.9 % | never | - | 0 / 21 (0 %) | 2 / 300 (1 %) | -0.2 % / -0.1 % | no |

Loss column: loss marked to market at the moment the switch fired / realised loss after closing (USD). Overshoot = realised - 500.

## The overshoot, in plain words

* **held-out.** Started with 10,000 USD on 2026-08-02: the switch never fired; ended at 9,941 USD (-0.6 %), max drawdown 0.9 % (2026-11-19 23:39). Worst gross exposure 0.1x the starting equity, deepest basket 6 levels. Accounts started every day: 0 / 81 (0 %) hit the switch within 30 days, 0 / 21 (0 %) within 90 days (overlapping starts; none of them stopped). Bootstrap (300 resampled 90-day paths): 0 % hit it by day 30, 1 % by day 90, worst realised loss 501.79 USD; mean return -0.1 %, median +0.0 %, 5th percentile -1.3 %.
* **in-sample.** Started with 10,000 USD on 2025-12-11: the switch never fired; ended at 10,352 USD (+3.5 %), max drawdown 2.5 % (2026-01-28 23:39). Worst gross exposure 0.3x the starting equity, deepest basket 8 levels. Accounts started every day: 0 / 204 (0 %) hit the switch within 30 days, 0 / 144 (0 %) within 90 days (overlapping starts; none of them stopped). Bootstrap (300 resampled 90-day paths): 0 % hit it by day 30, 1 % by day 90, worst realised loss 502.98 USD; mean return +0.4 %, median +0.4 %, 5th percentile -1.5 %.
* **Worst over every simulated account** (both windows: single paths, rolling starts, bootstrap paths): realised loss 502.98 USD (in-sample bootstrap), i.e. 2.98 USD beyond the 500 USD limit. The largest loss beyond 500 USD already present at the moment of firing (price gap, fill cost or funding) was 0.00 USD in any account; the rest of every overshoot is the cost of closing the position.
* **If the switch is checked only once a minute** (at each bar's close, filled there): in-sample: never fired; held-out: never fired.
* One basket alone with no retracement (spacing 400 bp, factor 1.3, costs included) is 500 USD down by the time its order number 12 fills (the first order is number 1), a 36.18 % move against its first entry, with up to 4,744 USD of notional open: the stop closes a position up to 9x the loss it limits. On real paths both baskets and the profits made before the stop change this (see the gross notional closed above).

## Comparison with the earlier no-stop results (gm-v1, unchanged)

| Design | Window | Spacing / factor | Return | Max DD | Ruined | Switch fired | Rolling 90-day starts ruined | Bootstrap 90-day ruin |
|---|---|---|---|---|---|---|---|---|
| gm-v1 no stop, no cap | in-sample | 100 bp / 1.6 | +87.6 % | 22.9 % | no | n/a | 29 / 144 (20 %) | 21 % |
| gm-v1 no stop, no cap | held-out | 100 bp / 1.6 | +6.4 % | 3.8 % | no | n/a | 0 / 21 (0 %) | 20 % |
| gm-v1 ceiling, no stop | in-sample | 400 bp / 1.3 (max 19 levels) | +3.5 % | 2.5 % | no | n/a | 0 / 144 (0 %) | 0 % |
| gm-v1 ceiling, no stop | held-out | 400 bp / 1.3 (max 19 levels) | -0.6 % | 0.9 % | no | n/a | 0 / 21 (0 %) | 0 % |
| **ks500 kill switch (this card)** | in-sample | 400 bp / 1.3 | +3.5 % | 2.5 % | no | never | 0 / 144 (0 %) | 0 % |
| **ks500 kill switch (this card)** | held-out | 400 bp / 1.3 | -0.6 % | 0.9 % | no | never | 0 / 21 (0 %) | 0 % |

## Rolling starts and bootstrap

| Window | Sample | Accounts | Hit the switch | Ruined | Mean return | Median return | Worst return | Worst realised loss (USD) | Worst overshoot at the fire: gap, fill cost or funding (USD) |
|---|---|---|---|---|---|---|---|---|---|
| in-sample | rolling starts, 30 days | 204 | 0 / 204 (0 %) | 0 | +0.2 % | +0.0 % | -1.3 % | - | - |
| in-sample | rolling starts, 90 days | 144 | 0 / 144 (0 %) | 0 | +1.1 % | +0.8 % | -0.5 % | - | - |
| in-sample | bootstrap, 90 days | 300 | 1 % (by day 30: 0 %) | 0 % | +0.4 % | +0.4 % | 5th pct -1.5 % | 502.98 | 0.00 |
| held-out | rolling starts, 30 days | 81 | 0 / 81 (0 %) | 0 | +0.0 % | -0.0 % | -0.1 % | - | - |
| held-out | rolling starts, 90 days | 21 | 0 / 21 (0 %) | 0 | -0.2 % | -0.1 % | -1.0 % | - | - |
| held-out | bootstrap, 90 days | 300 | 1 % (by day 30: 0 %) | 0 % | -0.1 % | +0.0 % | 5th pct -1.3 % | 501.79 | 0.00 |

## In-sample grid with the switch (the choice; held-out never used)

| Spacing (bp) | Factor | Return | Max DD | Return / DD | Switch fired | Realised loss (USD) | Ruined | Deepest level L, S |
|---|---|---|---|---|---|---|---|---|
| 25 | 1.3 | -5.2 % | 5.2 % | - | 2025-12-11 08:05 | 524.01 | no | 1, 19 |
| 25 | 1.6 | -5.6 % | 5.6 % | - | 2025-12-11 08:05 | 558.59 | no | 1, 14 |
| 25 | 2.0 | -5.5 % | 5.5 % | - | 2025-12-11 08:05 | 547.21 | no | 10, 1 |
| 50 | 1.3 | -5.3 % | 11.8 % | - | 2026-01-28 23:01 | 532.84 | no | 12, 20 |
| 50 | 1.6 | -6.0 % | 16.6 % | - | 2026-01-21 06:27 | 597.33 | no | 10, 15 |
| 50 | 2.0 | -5.3 % | 5.3 % | - | 2025-12-11 08:05 | 525.29 | no | 1, 9 |
| 100 | 1.3 | -5.1 % | 6.4 % | - | 2026-01-24 00:48 | 509.19 | no | 6, 15 |
| 100 | 1.6 | -5.2 % | 7.4 % | - | 2026-01-20 23:46 | 515.40 | no | 6, 11 |
| 100 | 2.0 | -5.5 % | 14.5 % | - | 2026-01-28 23:01 | 553.11 | no | 6, 10 |
| 200 | 1.3 | -5.0 % | 5.7 % | - | 2026-01-28 23:01 | 504.50 | no | 3, 12 |
| 200 | 1.6 | -5.1 % | 7.2 % | - | 2026-01-28 02:54 | 510.37 | no | 3, 10 |
| 200 | 2.0 | -5.1 % | 6.4 % | - | 2026-01-24 16:56 | 513.96 | no | 3, 8 |
| 400 | 1.3 | +3.5 % | 2.5 % | 1.42 | never | - | no | 6, 8 |
| 400 | 1.6 | -5.0 % | 5.1 % | - | 2026-01-28 23:39 | 504.43 | no | 1, 8 |
| 400 | 2.0 | -5.1 % | 5.2 % | - | 2026-01-28 20:26 | 507.65 | no | 1, 7 |

## Sensitivities (chosen cell, not used for the choice or the claim)

| Sensitivity | Side cost (bp) | Switch checked | In-sample return / DD / switch | Held-out return / DD / switch |
|---|---|---|---|---|
| switch checked once per 1m bar, filled at its close | 4.725 | bar close | +3.5 % / 2.5 % / never | -0.6 % / 0.9 % / never |
| fee 5 bp per side | 5.225 | every path point | +3.5 % / 2.5 % / never | -0.6 % / 0.9 % / never |
| cTrader CFD costs | 0.990 | every path point | +3.6 % / 2.5 % / never | -0.6 % / 0.9 % / never |

## Reproduction check (switch off)

* in-sample: 32 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).
* held-out: 2 gm-v1 runs re-run with the switch off: identical to the gm-v1 card (largest absolute difference 0 over return_pct, final_equity, max_dd_pct, max_gross_usd, max_leverage, realised_usd, costs_usd, funding_usd, fills, cycles_long, cycles_short, max_levels_long, max_levels_short, ruined, ruin_at, ruin_price).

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

* The switch closes the whole position at one price with no market impact. At the deepest levels the gross notional closed is many times the account; a real close of that size would move the price against it, so the realised loss here is a lower bound.
* Inside a 1-minute bar the price path is modelled (open, low/high, high/low, close) and the switch fires at the exact crossing price, as if equity were watched tick by tick and the close were instant. The bar-close sensitivity shows what once-a-minute polling costs.
* Gaps: a Binance perp trades around the clock, so 1m open-to-previous-close gaps are small. The cTrader XAUUSD CFD closes every weekend and daily; its gaps (not modelled here) would make the overshoot larger.
* Grid orders inside a gap are booked at their level prices (pre-registered convention, section 4); a real gap would fill them at the open.
* The threshold is fixed at 9,500 USD and does not trail: an account that first earned 3,000 USD loses 3,500 USD from its peak before the switch fires.
* One market period per window (in-sample about 7.7 months, held-out 3.6 months); rolling starts overlap; the 7-day block bootstrap shortens real multi-week trends.
* The in-sample re-pick looks at 15 cells on one path and keeps the best; the chosen cell is a survivor of that filter.

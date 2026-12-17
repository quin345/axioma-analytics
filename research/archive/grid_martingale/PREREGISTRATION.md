# Pre-registration: grid + martingale, no stop loss (gm-v1)

**RESEARCH ONLY - demo-only at most - NOT deployable to live.** Nothing here is wired to a bot, a config, a unit, a
cron job or the deploy catalog. The catalog folders hold card.md and results.json only (no strategy.toml, no
card.json), so neither the admin deploy loader (`deploy_catalog.list_templates`, globs `*/strategy.toml`) nor the
factory (`catalog.regenerate`, globs `*/card.json`) can pick them up.

Fixed 2026-11-25 00:36 UTC, before any backtest of this strategy was run. `results.json` of each card records the
SHA-256 of this file as it was at run time.

## 1. Data and the symbol choice

| Traded symbol | Price series used | Why |
|---|---|---|
| XAUUSD | Binance XAUUSDT perp 1m klines (archive) | one price with the CFD (SYSTEM_MAP section 9); the CFD tick history exists (Fabric market.ct_tick, icmarketssc, since 2025-12-11) but the execution model below is the perp |
| BTCUSD | Binance BTCUSDT perp 1m klines | cTrader BTCUSD depth exists only 2026-11-07 .. 11-23 (icmarkets/icmarketssc 48449283/114, 48664595/10026); too short |
| ETHUSD | Binance ETHUSDT perp 1m klines | **no cTrader ETHUSD price series exists**: market.ct_tick holds XAUUSD only; market.ct_depth (Fabric) and ct_depth (QuestDB) hold no ETHUSD stream; icmarketssc 10029 appears only as journalled demo trades (registry.CFD) |

Funding: Binance fundingRate prints (REST, public) for the same window: 8-hourly for BTCUSDT / ETHUSDT, 4-hourly for
XAUUSDT.

## 2. Split (UTC days, inclusive) - fixed before running

| Segment | Days | Use |
|---|---|---|
| in-sample | 2025-12-11 .. 2026-07-31 | choose spacing and martingale factor (one choice per variant) |
| embargo | 2026-08-01 | not used |
| held-out | 2026-08-02 .. 2026-11-19 | evaluate the frozen choice once; never seen by the choice |
| forward | 2026-11-20 .. | sealed, not read (same as the strategy factory) |

The split equals the strategy factory's discovery / (validation + test) boundary. XAUUSDT starts at its listing,
2025-12-11 08:05 UTC.

## 3. The strategy (exactly as requested)

* Two independent baskets per symbol, always on: a **long basket** (buys dips) and a **short basket** (sells
  rallies). No directional view, no signal.
* Basket start: level 0 at the current price P0 with q0 = base / P0 units, base = 1 % of the starting equity
  (100 USD of 10,000 USD). q0 is fixed for the life of the basket.
* Grid: level k (k = 0, 1, 2, ...) at P0 (1 - s)^k for the long basket and P0 (1 + s)^k for the short basket
  (each add is s below / above the last fill).
* Martingale: level k has q0 x m^k units.
* Take-profit: the whole basket closes when the price reaches avg (1 + s) (long) or avg (1 - s) (short), avg = the
  size-weighted average entry price. A new basket starts at once at the same price.
* **No stop loss. No maximum number of levels. No exposure cap.** A basket is closed only by its take-profit or by
  account ruin.
* Ceiling variant (separate, reported side by side, never the headline): the same rules with a maximum of N levels
  per basket, N = the largest number of levels whose cumulative notional at P0 is <= 5 x starting equity
  (sum_{k<N} m^k <= 500): N = 19 (m 1.3), 12 (m 1.6), 8 (m 2.0). After level N no more adds; the basket still has
  no stop and waits for its take-profit or ruin.

## 4. Fills, path, costs

* Fills at the level / take-profit price exactly. Bar path: previous close -> open -> low -> high -> close when
  close >= open, else previous close -> open -> high -> low -> close. Several levels crossed in one leg all fill,
  in price order.
* Every fill (open, add, close) pays, on its notional, per side: taker fee 4.5 bp + half the median quoted spread
  (XAUUSDT 0.03, BTCUSDT 0.02, ETHUSDT 0.06 bp round trip; strategy factory README) + half the 0.42 bp round-trip
  delay allowance (registry.EXEC_DELAY_RT_BP).
* Funding at each print: long pays rate x long units x price, short receives rate x short units x price (negative
  rates reverse it). Hedge mode (both baskets held at once) is assumed.
* Sensitivities, reported only (not used for the choice): fee 5.0 bp per side; cTrader CFD costs from
  registry.CFD (XAUUSD 0.89 commission + 0.50 spread + 0.17 slip + 0.42 delay bp per round trip, the spread from
  SYSTEM_MAP section 9 because registry gives XAUUSD per bar; BTCUSD 0.84 spread + 0.17 + 0.42; ETHUSD 17.6 spread
  + 1.03 + 0.42), with Binance funding standing in for the cTrader swap (no swap rates are recorded in the repo).

## 5. Equity, ruin, drawdown, exposure

* Starting equity 10,000 USD per symbol (each symbol its own account). Equity = cash + unrealised P&L of both
  baskets at the current price.
* **Ruin** = at any path point, equity <= 0.5 % (assumed maintenance margin rate) x gross notional (long + short
  units x price). At ruin the account is liquidated: equity is set to 0 and the run stops.
* Drawdown: per bar the min and max of equity over the path points; peak = running max; drawdown = (peak - min) /
  peak; max drawdown = its maximum (100 % at ruin).
* Worst exposure: the maximum gross notional, as a multiple of the starting equity and of the equity at that moment
  (effective leverage), and the deepest level reached per basket.
* Recovery: the longest time from a peak to the next new peak, and whether the final equity is below the last peak.
* Doubling vs equity: the level ladder of a single basket (sizes, cumulative notional, the adverse move to each
  level, the price at which a basket with k levels ruins the account if the price does not retrace) for m = 2 and
  for the chosen m.

## 6. Choice on in-sample, one per variant

Grid: s in {25, 50, 100, 200, 400} bp x m in {1.3, 1.6, 2.0} (15 cells). Each cell runs once over the whole
in-sample window from 10,000 USD. Eligible = not ruined. Chosen = the eligible cell with the highest return / max
drawdown; ties: lower m, then larger s. If no cell is eligible, the cell that survived longest is taken and flagged.

## 7. Evaluation

* Held-out: the chosen cell runs once over the held-out window from 10,000 USD.
* Ruin probability, both windows (each window uses only its own data):
  * rolling starts: a fresh 10,000 USD account started at 00:00 UTC on every day whose horizon fits in the window;
    horizons 30 and 90 days; share of starts ruined (overlapping starts, not independent).
  * block bootstrap: 300 synthetic 90-day paths built from 7-day blocks of the window's own 1m bars (relative moves
    and funding), seed 20261125; share ruined by day 30 and by day 90. Blocks shorter than real trends understate
    trend persistence, so this can understate martingale ruin.
* **Claim rule.** A profitable edge is claimed only if the held-out return is > 0 with no ruin on the held-out path,
  no ruined held-out rolling start and a held-out bootstrap 90-day ruin share of 0. Otherwise the card says "no
  claimable edge". Every return is printed next to its max drawdown.

---

## Addendum A: $500 kill switch (ks500), dated 2026-11-25 02:28 UTC

Written before any backtest with the kill switch was run (in-sample or held-out). Sections 1-7 above are unchanged
and remain the pre-registration of the gm-v1 cards (`*-grid-martingale`), which recorded the SHA-256 of this file
as it was before this addendum (`b7545a13024b...`). The ks500 cards (`*-grid-killswitch500`) record the SHA-256 of
the file with this addendum. **RESEARCH ONLY - NOT deployed, not in the deploy catalog** (card.md and results.json
only; no strategy.toml, no card.json).

### A.1 What changes: one rule

Each symbol's account starts at 10,000 USD. **When the account's loss from its starting equity reaches 500 USD
(equity <= 9,500 USD, equity = cash + mark-to-market of both baskets), every open position is closed at the market
price, every pending grid order (adds and take-profits) is cancelled, and the account stops trading for the rest
of the run.** The threshold is fixed at starting equity - 500 USD; it does not trail profits (an account that has
grown to 12,000 USD fires only at 9,500 USD).

Everything else is as in sections 1-5: same data, same costs, same 10,000 USD start, same 100 USD first order,
same grid, martingale and take-profit mechanics, no level limit, same fill and bar-path conventions, same ruin rule
(it can still apply, e.g. to a gap through both thresholds), same split. No data after 2026-11-19 is read.

### A.2 Where the switch fills (the overshoot)

* Equity is checked at every path point (open, low/high, high/low, close), before and after every grid fill, and
  after each funding print.
* **Continuous legs** (inside a bar: open -> first extreme -> second extreme -> close): equity is linear in price
  between fills, so the switch fires at the exact price where equity reaches 9,500 USD, and closes there.
* **Gap legs** (previous bar's close -> this bar's open; no trade is observed in between): the switch can act only
  at the open. Grid fills inside the gap are booked as in section 4 (at their level prices, as before), then, if
  equity at the open is <= 9,500 USD, everything is closed at the open price. The loss beyond 500 USD at that
  moment is the **gap overshoot**.
* A funding print that takes equity to <= 9,500 USD fires the switch at that bar's open price.
* The closing fills pay the same per-side cost as every other fill (section 4).
* Reported per run: the stop time and price, whether it fired on a gap, the loss at the moment it fires (mark to
  market; 500 USD unless a gap or funding overshoots), and the **realised loss** (starting equity - final equity,
  i.e. including the closing costs and any overshoot). Overshoot = realised loss - 500 USD. The worst realised loss
  and worst overshoot over every simulated account (single paths, rolling starts, bootstrap paths) are reported.

### A.3 Re-picking spacing and factor (in-sample only)

Because the switch changes which settings survive, spacing and factor are re-picked **on the in-sample window
only**, with the same grid: s in {25, 50, 100, 200, 400} bp x m in {1.3, 1.6, 2.0}, take-profit = s, no level
limit. Each cell runs once over the whole in-sample window from 10,000 USD with the switch on.

* Eligible = not ruined and the switch did not fire on the in-sample path (a cell that fired has lost about
  500 USD and stopped; its return is about -5 % whatever happened before).
* Chosen = the eligible cell with the highest return / max drawdown; ties: lower m, then larger s.
* If no cell is eligible: the cell whose switch fired latest (then lower m, larger s) is carried forward and flagged.

The chosen cell per symbol is appended below as A.6, with its time, after the in-sample run and before the
held-out run. The held-out run refuses to start unless that entry exists.

### A.4 Evaluation (unchanged windows, one held-out run)

* Held-out: the chosen cell runs once over 2026-08-02 .. 2026-11-19 from 10,000 USD.
* Rolling starts (30 / 90-day horizons) and the block bootstrap (300 paths x 90 days, 7-day blocks, seed
  20261125) exactly as in section 7, each window on its own data, now also reporting the share of accounts whose
  switch fired within 30 / 90 days, their realised loss and the overshoot.
* Sensitivities, reported only (not used for the choice or the claim): fee 5.0 bp per side; cTrader CFD costs
  (section 4); and the switch checked only at each 1-minute bar's close and filled at that close (a bot polling
  once a minute), which shows the overshoot from coarse monitoring.
* The gm-v1 results (no stop, and ceiling) are shown next to the ks500 results for comparison, copied from the
  gm-v1 cards; they are not re-chosen.

### A.5 Claim rule (ks500)

A profitable edge is claimed only if all hold: held-out return > 0 **and the switch did not fire on the held-out
path**; no ruin anywhere; the **mean** return of the held-out rolling 90-day starts > 0; and the **mean** return of
the held-out bootstrap 90-day paths > 0 (means, not medians: a martingale's median hides its stopped tail).
Otherwise the card says "no claimable edge". Every return is printed next to its max drawdown.

### A.6 Chosen cells (recorded 2026-11-25 03:01 UTC, after the in-sample runs, before any held-out run)

In-sample only, rule A.3, switch on (in-sample checkpoints `research/output/grid_martingale/<SYMBOL>/ks500_in_sample.json`,
pre-registration SHA-256 at the in-sample run `56af5aab17c3...`):

* XAUUSD: spacing 400 bp, factor 1.3 (the only one of 15 cells whose switch did not fire in-sample; the other 14
  fired between 2025-12-11 and 2026-01-28)
* BTCUSD: spacing 50 bp, factor 1.6 (all 15 cells fired in-sample; this one fired latest, 2026-02-06 01:47 UTC;
  flagged)
* ETHUSD: spacing 400 bp, factor 1.3 (all 15 cells fired in-sample; this one fired latest, 2026-02-05 06:47 UTC;
  flagged)

Changes from gm-v1: XAUUSD 100 bp / 1.6 -> 400 bp / 1.3; BTCUSD 100 bp / 2.0 -> 50 bp / 1.6; ETHUSD 100 bp / 1.6
-> 400 bp / 1.3. With the switch off, the 32 gm-v1 in-sample runs per symbol reproduce the gm-v1 cards exactly
(maximum absolute difference 0.0).

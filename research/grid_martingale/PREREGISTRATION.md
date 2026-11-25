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

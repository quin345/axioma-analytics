# Strategy artifacts

Owner direction (2026-11-22): a strategy artifact is an output of the research pipeline, a monolith with its
parameters baked in. The autotrade deployment stays as it is; an artifact can be deployed with its own parameters
or with different ones; the bots running today stay as they are and stay deployable. The research outcome is shown
in the catalog; deployment is the owner's decision.

Work is split in two phases:

- **Phase A (done, branch `feat/strategy-artifacts`)**: the bot runs the strategies the 1-minute strategy factory
  produces, through optional `[strategy]` keys (the "bot keys" below). With none of them set, every instance
  behaves exactly as before.
- **Phase B (next)**: the artifact file format emitted by `research/strategy_factory`, legacy artifacts for the five
  deploy/catalog templates, parameter overrides on the admin deploy page. Phase B writes these bot keys.

## Bot keys

All keys sit in `[strategy]` of a `config.<name>.toml` (they are also accepted at the top level, like every
`[strategy]` key). Code: `ctrader_autotrade/autotrade/roles.py` (`resolve()` is the single validator; `config.load`
reports its errors as `config error: ...`). Three keys are stored under longer `Settings` names.

| key | Settings field | type | allowed values | default (unset) |
|---|---|---|---|---|
| `direction` | `direction` | string | a role key of the instance timeframe (table below) | the timeframe's POC key: `poc_reversion_1h` (1m), `poc_reversion_4h` (5m, 15m, 30m, 1h) |
| `confirm` | `confirm` | string | a role key of the instance timeframe | the timeframe's range key: `range_reversal_12m` (1m), `range_reversal_1h` (5m), `range_reversal_3h` (15m), `range_reversal_6h` (30m), `range_reversal_12h` (1h) |
| `confirm_mode` | `confirm_mode` | string | `"off"` (computed and journalled only) or `"sign"` (entry only when sign(z_confirm) equals the side) | the legacy key `confirm_range`: `"sign"` if it is `"sign"`, else `"off"` |
| `zwindow_bars` | `zwindow_bars` | integer | 8 to 1440 | the timeframe z-window: 60 (1m), 48 (5m), 16 (15m), 12 (30m, 1h) |
| `hold_bars` | `hold_bars` | integer | 1 to 1440 | 1 |
| `journal` | `journal_signals` | list of strings | journal keys of the instance timeframe (role keys plus every "unavailable" key), no duplicates | `[]` |
| `size` | `size_signal` | string | `"events_z"`, `"off"` or a role key | `"events_z"` |
| `filter` | `filter_signal` | string | a role key of the instance timeframe | none |
| `filter_z` | `filter_z` | number | any finite number | 2.0 |
| `stop_sigma` | `stop_sigma` | string | `"realised"` or `"parkinson"` (1m only) | `"realised"` |

Unchanged existing keys keep their meaning: `entry_z` (enter when abs(z_dir) > entry_z), `vol_shrink_z` (half size
when the size z > vol_shrink_z), `stop_k`, `rollover_same_side`, `confirm_range` (the legacy form of
`confirm_mode`), `exec`, `limit_ttl_s`, `grace_s`, `warmup_hours`.

Validation errors (exact text; `<k>` is the key, `<v>` the value as Python repr):

| condition | message |
|---|---|
| not a string | `strategy.<k> must be a signal key string, got <v>` |
| unknown key | `strategy.<k> = <v> is not a signal key on <tf>; valid: <list>` |
| factory key on a timeframe other than 1m | `strategy.<k> = <v> is defined on 1m bars only (instance timeframe <tf>)` |
| unavailable key in a role | `strategy.<k> = <v> cannot drive a role: <reason> (allowed in strategy.journal only, journalled as null)` |
| `zwindow_bars` | `strategy.zwindow_bars must be an integer 8..1440, got <v>` |
| `hold_bars` | `strategy.hold_bars must be an integer 1..1440, got <v>` (bool is not an integer) |
| `confirm_mode` | `strategy.confirm_mode must be 'off' or 'sign', got <v>` |
| `confirm_mode` and `confirm_range` both set and different | `strategy.confirm_range = <a> and strategy.confirm_mode = <b> disagree: set confirm_mode only` |
| `journal` not a list of strings | `strategy.journal must be a list of signal keys, got <v>` |
| `journal` entry unknown | `strategy.journal: <v> is not a signal key on <tf>; valid: <list>` |
| `journal` duplicate | `strategy.journal lists a key twice: <list>` |
| `filter_z` | `strategy.filter_z must be a number, got <v>` |
| `stop_sigma` | `strategy.stop_sigma must be 'realised' or 'parkinson', got <v>`; on a non-1m instance `strategy.stop_sigma = 'parkinson' is defined on 1m bars only` |
| misspelt key | `unknown settings: <key>` (the loader's existing check) |

### Signal keys

| key | kind | timeframes | factory code / column | feature lookback (bars) | live in the bot |
|---|---|---|---|---|---|
| `poc_reversion_<POC window>` (`poc_reversion_1h` at 1m, `_4h` otherwise) | pipeline | its own timeframe | research/pipeline hypothesis | as today | yes: today's z_poc (quote-update weighted VAP of 10 s mids) |
| `range_reversal_<12 bars>` (`_12m` at 1m, `_1h` 5m, `_3h` 15m, `_6h` 30m, `_12h` 1h) | pipeline | its own timeframe | research/pipeline hypothesis | 12 | yes: today's z_range |
| `reversal_1m` | bars | 1m | C01 `f_rev_1` = -1e4 x (log close_t - log close_t-1) | 2 | yes |
| `momentum_15m` | bars | 1m | C02 `f_mom_15` | 16 | yes |
| `momentum_60m` | bars | 1m | C03 `f_mom_60` | 61 | yes |
| `range_reversal_60m` | bars | 1m | C04 `f_range_rev_60` = -(2 (close - low60) / (high60 - low60) - 1), min 45 bars | 60 | yes |
| `vol_regime_shift` | bars | 1m | C13 `f_vol_ratio` = log(rv15 / rv240) | 241 | yes |
| `events_z` | size only | all | today's activity z | | yes |
| `poc_reversion_60m` | unavailable | journal only | C05 | | no: needs traded volume per 1m bar; the bot's bars carry quote-update counts of 10 s mids (its own `poc_reversion_1h` is that variant, a different feature) |
| `depth_imbalance_1pct`, `thin_book_vol` | unavailable | journal only | C11, C15 | | no: need the +-1 % bookDepth notional; the bot reads top of book only |
| `taker_flow_1m`, `taker_flow_15m`, `unabsorbed_flow_15m` | unavailable | journal only | C06-C08 | | no: need taker-buy volume (bn_agg_trade) |
| `premium_reversion`, `index_lead_1m` | unavailable | journal only | C09, C10 | | no: need bn_mark_price |
| `activity_predicts_vol` | unavailable | journal only | C12 | | no: needs the trade count (`size = "events_z"` is the quote-update proxy) |
| `oi_shock_vol` | unavailable | journal only | C14 | | no: open interest is not collected live |
| `l5_imbalance`, `microprice_deviation` | unavailable | journal only | L01, L02 | | no: need book quantities |
| `spread_predicts_vol` | unavailable | journal only | L03 | | not implemented (bar `rel_spread_mean` is a candidate; parity with the collector `spread_rel` unverified) |
| `cfd_basis_reversion`, `cfd_lead_1m`, `btc_lead_1m`, `eth_btc_ratio_reversion` | unavailable | journal only | X01, X02, E01, E02 | | no: need a second feed joined per bar |

The "bars" keys are computed with `research/strategy_factory/features.build` itself (imported lazily by
`autotrade/_research.factory()` with `sys.path` restored, only by an instance that uses them) on the bot's own 1m
bars: close / high / low = the bar's mid close / high / low, `has_data = 0` bars and missing slots are NaN rows of the
minute grid. z = `strategy_factory.features.rz(feature, zwindow_bars, zwindow_bars // 4)` (rolling mean and sd with
ddof 1, the bar itself included; sd 0 gives NaN), which equals research `_rolling_z` for the pipeline keys. With the
default z-window the pipeline keys reuse today's z_poc / z_range unchanged.

### Decision rules (per bar, at slot_end + grace)

- entry side = sign(z_dir) when abs(z_dir) > `entry_z`; NaN z: no signal (`nan_z`).
- `confirm_mode = "sign"`: no entry unless z_confirm is finite and sign(z_confirm) = side (reason `confirm`; with
  the default keys the reason stays `range_confirm`).
- `filter`: no entry when z_filter is finite and > `filter_z` (reason `filter`; a NaN filter does not block).
- `size`: half size when the size z (events_z for `"events_z"`) > `vol_shrink_z`; `"off"` = always full size.
- stop distance = max(min(`stop_k` x sigma x mid, 200 bp of mid), 3 x spread, broker minimum), 60 bp of mid when sigma
  is missing or not > 0. sigma = `"realised"`: median realised_vol_pct of the last 12 bars scaled to one bar (today);
  `"parkinson"`: `strategy_factory backtest.sigma_bar` = median over the last 12 bars (>= 6 valid) of
  sqrt(ln(high / low)^2 / (4 ln 2)) of the bot's bars. Set at entry; a rollover does not move it.
- `hold_bars = 1`: today's rule (time exit at the next bar unless a same-side signal rolls over; opposite = flip).
- `hold_bars > 1` (research `backtest.simulate`): the scheduled exit is entry slot_end + hold_bars bars (+ grace).
  Every bar while holding: same-side signal = rollover (exit = this slot_end + hold_bars bars; with
  `rollover_same_side = false` no rollover), opposite signal = flip at once, no signal = hold (`decision hold`, reason
  `not_due`) until the exit is due, then time exit. A gated bar (data gate, approximate bar) never rolls over or
  flips; it exits only when due. Server-side stop, session close, kill, disconnect and the order manager's backstop
  (exit + 10 s) are unchanged. One position per symbol as before.

### History and warm-up

The feature engine holds, and the warm-up rebuilds, `roles.history_bars` bars = max(timeframe history, lookback +
zwindow_bars for every computed "bars" key, the pipeline history with the configured z-window, 13 for the Parkinson
stop). The warm-up fetch grows with it (history bars + the VAP window). The three catalog strategies need 120 bars
(range_reversal_60m: 60 + 60), the 1m default, so 3 h of warm-up; `vol_regime_shift` needs 301 bars (6 h).

### Journal and restart

- An instance with any role key applies journal schema 4 (`Journal.enable_roles`, additive): `signals.z_dir`,
  `signals.z_confirm`, `signals.roles_json` and table `position_exits`. An instance without role keys never gets
  them (its journal stays at schema 3, rows unchanged), and `runs.config_json` leaves role fields at their default
  out, so its record is unchanged too.
- `roles_json` per bar: `direction` / `confirm` / `size` / `filter` = key, `v` (feature value), `z`; `journal` = per
  key `v`, `z`, or for an unavailable key `v: null, z: null, unavailable: <reason>`; `sigma_park` with the Parkinson
  stop. NaN is written as null.
- The entry comment names the direction key: `<instance> <direction> z=<z_dir> sig=<id>`.
- `position_exits` (hold_bars > 1 only): position_id, symbol, entry clientOrderId, signal id, `exit_at_ms`,
  hold_bars, updated_ms; written at the fill and at every rollover. On a restart (DEMO reconcile) an own open position
  is adopted with the journalled `exit_at_ms`; without a row, exit = the open's slot + hold_bars bars + grace; a
  position past its exit is closed at once (as today). With hold_bars = 1 adoption is unchanged (one bar after the
  open).

### Input differences: the bot's bars vs the research klines

The factory used Binance archive 1m klines (close = last trade, high / low = trade extremes). The bot's bars come from
bn_book_ticker 10 s buckets (close = last mid, high / low = max / min of the 6 bucket mids). Measured with
`ctrader_autotrade/ops/role_parity.py` on 2026-11-21 14:00-24:00 UTC (600 bars per symbol, both sources complete; a
window in the factory's sealed forward period, inputs only, no returns), fixtures
`ctrader_autotrade/tests/fixtures/role_parity_*.csv.gz`, test `tests/test_roles_parity.py`:

| | XAUUSDT | BTCUSDT | ETHUSDT |
|---|---|---|---|
| close, mid minus trade: median / max abs (bp) | -0.014 / 0.35 | -0.008 / 0.19 | -0.030 / 0.15 |
| bar high-low, bot / klines (median ratio) | 0.66 | 0.72 | 0.73 |
| reversal_1m: corr of z (mean abs z diff) | 0.99986 (0.009) | 0.999993 (0.002) | 0.99997 (0.005) |
| range_reversal_60m: corr of z (mean abs z diff) | 0.841 (0.376) | 0.984 (0.166) | 0.989 (0.135) |
| catalog strategy per-bar entries, bot / klines / same / opposite | 130 / 132 / 105 / 0 (entry_z 1.0) | 11 / 11 / 11 / 0 (2.5) | 10 / 10 / 10 / 0 (2.5) |
| agreement (same / union) | 0.67 | 1.00 | 1.00 |

reversal_1m matches to the third decimal of z. range_reversal_60m differs because six 10 s mids span about 70 % of
the trades' high-low; for XAUUSDT, whose direction is range_reversal_60m at entry_z 1.0, one entry in three differs
(never the opposite side). On identical bars the live values equal the factory's to 1e-9 (synthetic bars with gaps
and the real bot bars of the fixtures).

### The catalog strategies as bot configs

`ctrader_autotrade/tests/fixtures/strategy_<name>.toml` (test fixtures, not deploy configs; all three cards are NOT
DEPLOYABLE). Mapping from card.json `strategy`: roles.direction.name -> `direction`, roles.confirm.name ->
`confirm`, confirm_rule -> `confirm_mode`, journal (codes -> hypothesis names) -> `journal`, no size role ->
`size = "off"`, hold_bars, zwindow (zmin_periods = zwindow // 4), entry_z, stop_k; vol_bars 12 / sigma_bar ->
`stop_sigma = "parkinson"`; max_stop_bp 200 and fallback_stop_bp 60 are the bot's constants; rollover_same_side ->
`rollover_same_side`; exec taker -> `exec = "taker"`. Signal feed: `[signal] <CFD> = { venue = "binance", symbol =
"<card symbol>" }` with `[data] source = "questdb_binance"`, timeframe 1m. Not mapped (research path only): the CFD
gap guard is the bot's `no_entry_before_close_min` / `flat_before_close_min`, the costs are real.

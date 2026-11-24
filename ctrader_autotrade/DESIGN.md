# cTrader demo autotrader: design

Status: **accepted**; this document describes the code as it is. Lives in `axioma-analytics/ctrader_autotrade/`.
Operating instructions: [README.md](README.md). Research sources: `research/output/screen/` (5-minute hypothesis
screen), `docs/findings-1m-screen.md` (1-minute screen), `research/strategy_factory/` and `research/strategy_catalog/`
(the strategies the deploy page offers, `docs/STRATEGY_ARTIFACTS.md`).

## 1. Summary

A separate Python/Twisted process trades a research signal on a **demo** cTrader account, one process per
**instance** (section 3, "Instances"). It builds the research bars (1, 5, 15, 30 or 60 minutes) from 10 s buckets of
the same per-event depth data research uses, computes the features with the research code itself (parity tested),
and journals everything for a forward test against the research. Where the buckets come from is a per-instance
choice (section 4): local QuestDB `ct_depth` (a cTrader account collected by the platform), local QuestDB Binance
tables (the signal venue is not the execution venue), Fabric KQL `agg_dom`, or the bot's own depth subscription.
Orders, spreads and the stale-data guard always use the bot's own spot subscription on the execution account.

**Expected P&L is negative.** This is a forward test of signals, not a money-maker: the research verdicts of the
strategies in use are "no edge after costs" or a negative holdout net.

Two families of strategy run on the same code:

- the **pre-roles strategy** (no role keys in `[strategy]`), the original hypothesis screen: direction = rolling z of
  `poc_reversion_<POC window>` (= -poc_dist), |z| > `entry_z`, hold one bar, half size when `events_z > vol_shrink_z`,
  `range_reversal_<12 bars>` journalled only (5m: `poc_reversion_4h`, holdout IC +0.16, taker gross +0.39 / net
  -0.31 bp; 1m: `poc_reversion_1h`, holdout IC +0.138, taker gross -0.16 / net -0.84 bp, docs/findings-1m-screen.md);
- **strategy-factory strategies** (role keys, section 2 and docs/STRATEGY_ARTIFACTS.md): the direction, confirm,
  size and filter roles, the z-window, the hold in bars and the stop sigma are configurable per instance.

| Hypothesis (5-minute screen) | Role in the pre-roles bot | Why |
|---|---|---|
| #2 `poc_reversion_4h` (holdout IC +0.16) | Direction: enter when the rolling z of `-poc_dist_240` exceeds `entry_z` in absolute value; hold 1 bar | The only directional pick. Taker economics on holdout: +0.39 bp gross, -0.31 bp net (0.70 bp round-trip spread). |
| #3 `range_reversal_1h` (holdout IC +0.10) | Journalled only, not a gate (`confirm_range = "off"`) | Agrees in sign with #2 on 90-91% of signals. The disagreeing 9-10% behave inconsistently between discovery and holdout. Its \|z\| > 1 trades lost 0.91 bp gross. |
| #1 `activity_predicts_vol` (holdout IC +0.22) | Size scaler: half size when `events_z > 2` | Predicts *how much* price moves, not direction. |

### The maker idea does not work on cTrader

On cTrader a Buy Limit fills when the *ask* reaches it, so a resting order is filled after price
has moved against you. You do not earn the spread.

A read-only proxy on the research bars (a limit at our side of the touch at signal close, counted
as filled if the next bar's range reaches it) gave:

- fill rate 81-83%;
- **-1.6 bp per fill on discovery and -2.1 bp on holdout**, worse than taker's -0.31 bp;
- about -0.6 bp of that is a random walk's spread cost; the rest is adverse selection.

Every deployed instance therefore trades `taker`; `maker` stays available (`exec = "maker"` / `--exec maker`) and is
journalled as a shadow on every signal.

### What the demo can establish

- **Forward IC.** The holdout block-IC sd is about 0.14, so t = 3 needs about 7 four-hour blocks at 5m,
  roughly 28 hours of market.
- **Not per-trade P&L.** A per-trade sd of 10-14 bp means about 3,600 trades are needed to resolve a
  0.4 bp edge.
- **Real-world inputs.** Actual demo-broker spreads and fills.

## 2. Strategy (defaults)

Decisions are made once per instrument per bar (slot): at `slot_end + data.grace_s` with a pull data source (later,
up to `slot_end + data.deadline_s`, only while the store catches up; section 4), at `slot_end + grace_s` with the
`ctrader` source. The values below are the 5-minute, pre-roles defaults (`Settings` in `autotrade/config.py`); the
1-minute values are in section 3, "Instances", and the deployed ones in README.md "Deployed instances".

**Features** are identical to research (`features.py`; `FeatureEngine`):

- `poc_dist_<W> = (mid_close - vap_<W>m_poc) / (va_high - va_low)`, W = the timeframe's POC window (240 at 5m, 60 at 1m)
- `range_pos_12` with `min_periods = 6`
- `events_z`
- `rolling_z`: window = the timeframe's z-window (48 at 5m, 60 at 1m), `min_periods = window // 4`, ddof = 1

With role keys (`autotrade/roles.py`) the direction, confirm, size and filter roles each read a signal key (a
pipeline key above, `events_z`, or a 1-minute strategy-factory key computed by `research/strategy_factory/features.build`
on the bot's own bars); the z-window is `zwindow_bars` for every role. Keys the bot cannot compute are allowed in
`journal` only and are written as null (docs/STRATEGY_ARTIFACTS.md "Signal keys").

**Entry.** Enter when `|z_dir| > entry_z` (default 1.0; z_dir = z_poc without role keys), on the side given by
`sign(z)`. With `confirm_mode = "sign"` the sign of the confirm z must agree (reason `confirm`; `range_confirm`
without role keys), and a `filter` signal above `filter_z` blocks the entry. The size multiplier is 0.5 when the size
z (`events_z` by default) exceeds `vol_shrink_z` (2.0), otherwise 1.0; `size = "off"` always trades full size.

**Execution.** `taker` places a market order at t, exactly as research `simulate_signal` does.
`maker` places a GTD limit at our side of the touch with a `limit_ttl_s` time-to-live (default 120 s, 45 s on
1-minute instances) and no repricing. **Real orders use the `exec` setting** (`taker` on every deployed instance;
`--exec` overrides it), with `maker` journalled as a shadow on every signal.

**Exit.** Time exit `hold_bars` bars after the entry bar (default 1), on these rules:

- same side at a later bar: keep the position and move the exit to that bar + `hold_bars` (rollover, as in
  `simulate_signal`; `rollover_same_side = false` turns it off);
- side flips: close at market, then enter the other way (at any bar while holding);
- no signal: with `hold_bars` 1 close at market; with `hold_bars` > 1 hold until the scheduled exit
  (`position_exits` in the journal survives a restart);
- a bar without a trusted signal (data gate, approximate bar) never rolls over or flips and exits only when due.

**Protective stop.** Server-side `relativeStopLoss` at `max(min(stop_k x sigma_bar x price, 200 bp of price), 3 x spread,
broker slDistance)`, 60 bp of price when sigma is missing; `stop_k` 4.0. sigma_bar is the median `realised_vol_pct` of
the last 12 bars scaled to one bar (`stop_sigma = "realised"`) or the median Parkinson sigma of the last 12 bars
(`"parkinson"`, 1-minute instances). It is disaster protection only. Optional take-profit: see below.

**Optional take-profit (`take_profit_k`, off by default).** Absent or 0 = off. A number from 0.5 to 10 adds
`relativeTakeProfit = max(round(take_profit_k x relativeStopLoss), broker tpDistance)` to the entry order (exit orders
never carry one). The execution event does not say whether the stop or the take-profit fired, so a broker-side close
is journalled as `broker_close` while a take-profit is configured (`stop` otherwise) and the bot does not guess. No
deployed instance sets it, and the deploy form does not offer it.

## 3. Architecture

```
autotrade/
  types.py      contracts: SymbolSpec, Quote, DepthRow, Bucket, Bar, FeatureRow, Intent, ExecReport
  config.py     Settings, load() and validate(): .env (clientID, clientSecret; with no [execution] also access_token,
                refresh_token, ctidTradeAccountId|ctidTraderAccountId) + config.<instance>.toml
  account_store.py  per-account token file <token_dir>/accounts/<account>.json ([execution] account)
  timeframe.py  BotTimeframe: TF_1M, TF_5M, TF_15M, TF_30M, TF_1H (slot, POC window, z-window, history_bars)
  roles.py      strategy roles ([strategy] direction / confirm / size / filter / zwindow_bars / hold_bars / journal /
                stop_sigma): validation, signal keys, history_bars
  transport.py  Transport protocol: OpenApiTransport (ctrader_open_api.Client) and FakeTransport (tests)
  session.py    handshake, live-account refusal, reconnect with backoff, token refresh, symbols, subscriptions
  book.py       order book and the collector's stamping rule (row per depth event, last spot timestamp)
  bars.py       10 s buckets to bars: vendored analytics.kpis/spread/volume_at_price/value_area and export_flat
                slot/VAP metrics
  kql_source.py [data] source = "kql": 10 s bucket query on agg_dom, watermark, data gates (stream_state,
                window_gaps), Kusto reader in the reactor thread pool
  qdb_source.py "questdb" / "auto" / shadow: the same buckets from QuestDB ct_depth (auto: KQL fallback)
  qdb_binance_source.py  "questdb_binance": the same buckets from the QuestDB Binance bn_book_ticker table
  signal_source.py  [signal]: one source per traded symbol (Binance symbol or collected cTrader account)
  venue_spread.py   spread history of the execution venue's quotes, for instances whose bars come from Binance
  features.py   FeatureEngine: bar grid with NaN rows, vendored research pandas expressions, role signals
  warmup.py     source = "ctrader" only: own bucket store reload, plus ProtoOAGetTickDataReq gap fill;
                provenance in approx_share
  strategy.py   pure decide() -> Intent
  risk.py       limits, KILL/PAUSE files, breakers, sessions, spread and stale-data guards
  resetday.py   the trading day (daily_reset, daily_reset_tz)
  killswitch.py P&L kill switch helpers; the runner owns the timer
  control.py    operator stop modes (state/STOP_MODE, state/CONTROL.json)
  instance.py   state-dir ownership (INSTANCE.json, instance.lock)
  execution.py  order/position state machine; DemoBroker (Open API)
  simbroker.py  dry-run fills from live quotes
  journal.py    SQLite (WAL) + JSON-lines log
  runner.py     the Bot: slot timer, data fetch, decisions, kill switch, shutdown
  report.py, daily.py   forward-test report; daily executed-trades report (trades-report)
  parity.py, datacheck.py, qdbcheck.py   read-only checks (parity, data-check, qdb-check)
  __main__.py   CLI: run | probe | check | flatten | open-count | kill-reset | parity | report | trades-report |
                kql-check | data-check | qdb-check
ops/
  autotrade_ctl.py  the root helper behind the admin pages (pause, resume, start, stop, flatten, delete, deploy)
  deploy_catalog.py strategy artifacts -> config.<name>.toml for the deploy page
  role_parity.py    bot bars vs research klines for the role signals
```

### Handshake

1. ApplicationAuth
2. GetAccountListByAccessToken. **Refuse orders unless the account is listed and `isLive == false`.**
3. AccountAuth, then Trader
4. SymbolsList (resolve by name), then SymbolById
5. Reconcile
6. Warm-up
7. Subscribe to spots (with timestamps), and depth only with `[data] source = "ctrader"`

The host is `demo.ctraderapi.com:5035` only. With an `[execution]` table the account id and token pair come from the
account store and every handshake re-reads the file (a pair refreshed by the daily timer is picked up); a rejected
token is refreshed once under the file's lock and written back to the same account file, or the bot enters SAFE
(README.md "`[execution]`").

### Broker errors during connect/auth

A broker error in the handshake is **permanent** (refuse, exit 2, systemd does not restart) or **transient**
(reconnect, the process stays up). The default for any code not listed as permanent is transient, bounded
by a give-up cap. The codes are the string names of `ProtoOAErrorCode` (`OpenApiModelMessages_pb2`) and
`ProtoErrorCode` (`OpenApiCommonModelMessages_pb2`) in the vendored `ctrader_open_api`.

| Class | Code (enum) | Why |
|---|---|---|
| permanent | `ACCOUNT_NOT_AUTHORIZED`, `CH_CTID_TRADER_ACCOUNT_NOT_FOUND` (OA) | account not usable with this token |
| permanent | `CH_CLIENT_AUTH_FAILURE`, `CH_OA_CLIENT_NOT_FOUND` (OA) | app id/secret wrong or app not allowed |
| permanent | `CHANNEL_IS_BLOCKED`, `ALREADY_LOGGED_IN`, `CONNECTIONS_LIMIT_EXCEEDED` (OA) | blocked, or a second login/too many connections: a human must look |
| permanent | `ACCESS_DENIED` (not in the vendored enums; handled in case the server sends it) | no access |
| token | `OA_AUTH_TOKEN_EXPIRED`, `CH_ACCESS_TOKEN_INVALID` (OA) | refresh once per connection; no refresh token or a second rejection: SAFE (exit 3). Unchanged |
| permanent (own refusals, exit 2) | live account (`isLive`), account not in the token's list, DEMO without a verified demo account, account guard (foreign position/order, netted second instance) | our safety checks |
| transient | `CANT_ROUTE_REQUEST`, `TIMEOUT_ERROR`, `UNKNOWN_ERROR`, `UNSUPPORTED_MESSAGE`, `INVALID_REQUEST`, `ENTITY_NOT_FOUND`, `FRAME_TOO_LONG`, `MARKET_CLOSED`, `CONCURRENT_MODIFICATION`, `BLOCKED_PAYLOAD_TYPE` (`ProtoErrorCode`) | routing/server hiccups |
| transient | `SERVER_IS_UNDER_MAINTENANCE`, `REQUEST_FREQUENCY_EXCEEDED`, `CH_SERVER_NOT_REACHABLE`, `CH_CLIENT_NOT_AUTHENTICATED`, `CH_CLIENT_ALREADY_AUTHENTICATED` (OA) | maintenance, rate limit, backend unreachable, half-open session |
| transient | every other `ProtoOAErrorCode` (trading/symbol codes cannot occur in the handshake), `INTERNAL_ERROR` and any unknown string | default |
| transient | connection lost during auth (`ConnectionLost`, reported as `CONNECTION_LOST`) | the transport reconnects (1 s to 60 s backoff); counted in the streak |
| unchanged | a handshake request timing out | 3 attempts 5 s apart, then SAFE (exit 3), as before |

Transient handling (`Session._note_transient`):

- The handshake is retried on the same link after `min(300, 5 * 2^n)` s, +-20 % jitter (5 s, 10 s, 20 s ... 5 min).
  A retry skips ApplicationAuth if it already succeeded on this link. `n` and the streak start survive
  reconnects and reset only when the handshake completes.
- Each failure is logged and journalled as risk event `broker_transient` (`CODE: description; retry in Ns`).
- `verified_demo` is cleared on every transient failure, so `Session.send` refuses trading messages
  until a full handshake succeeded again. Positions keep their broker-side stop loss meanwhile.
- After the handshake completes the normal path runs: `_on_ready`, reconcile/adopt, warm-up, re-subscribe. Time
  exits of adopted/tracked positions resume (a stale one exits at once).
- After `TRANSIENT_GIVEUP_S` = 1800 s of continuous failure: risk event `broker_transient_giveup`, no flatten
  (there is no connection), exit **4** (`EXIT_TRANSIENT`). 4 is not in `RestartPreventExitStatus=2 3`, so
  `Restart=on-failure` restarts the bot, which reconciles and adopts what is open.

### Order and position state machine (at most one position per symbol)

`IDLE -> PENDING_NEW -> WORKING -> (PARTIAL) -> OPEN -> EXIT_PENDING -> CLOSED -> IDLE`,
plus `RECONCILING` (no reply within 5 s) and `CANCEL_PENDING`.

Orders carry `clientOrderId = {instance}-{sym}-{slot start s}-{leg}`, `label = {instance}` and
`comment = "{instance} {direction key} z={z of the direction role} sig={signal_id}"`. The bot manages only orders and positions with
a label its instance owns. A restart never resends an order and never doubles exposure.

### Late fills and untracked positions

Every own position is either tracked by its symbol's state machine or being closed as an **orphan**; never
neither.

- **Routing.** An execution report reaches a symbol only through its clientOrderId, orderId or positionId.
  There is no label-only fallback. Lifecycle events (accepted, cancelled, replaced) of a position's protective
  `STOP_LOSS_TAKE_PROFIT` order never drive an entry or an exit; its fill (the server stop) still closes the
  position.
- **Late fill.** This is a fill of an own order (own label or own clientOrderId prefix) that the state machine
  does not expect. It is never ignored:
  - more volume of the symbol's own entry while OPEN or closing is added to the tracked position. If the close
    was already in flight, the remainder is closed right after it.
  - the symbol's dead entry (cancelled, `order_lost` on reconcile, refused), with the symbol IDLE and
    `max_positions` not reached, is **resumed**. It goes OPEN with the time exit of its own slot (so a stale one
    exits at once), keeps the broker stop and writes a normal trade row. If `flatten_all` ran after the entry
    was sent, it exits at once with that reason.
  - anything else is **closed at once** as an orphan: a new order on another symbol slot, the symbol busy with
    another entry or position, or `max_positions` reached. Orphan closes use clientOrderId leg `O` and a
    `ClosePositionReq` on hedging accounts (resent after 10 s without a fill, up to 5 times) or an opposite
    market order on netting accounts. The close writes a trade with reason `late_fill`.
  - a closing deal of an own position that nobody tracks (for example an orphan's own stop) is written as a
    trade with reason `untracked`, so the daily-loss gate and the kill switch see the P&L.
- **Reconcile.** After a reply timeout, the bot adopts one own position per symbol: its positionId if known,
  else the newest on the entry's side. Every other own position on the symbol is closed as an orphan (risk
  event `untracked_position`, trade reason `untracked`). At startup, a second own position on a symbol is
  closed the same way (risk event `startup_extra_position`). Protective stop orders are no longer cancelled at
  startup.
- **Sweep (safety net).** In DEMO mode, every `sweep_interval_s` (default 300 s; 0 = off) the bot sends one
  `ProtoOAReconcileReq`. It skips symbols that are in a transitional state or whose state changed while the
  request was out, and positions younger than 15 s. For the rest it:
  - closes own positions that are not tracked (risk event `untracked_position`);
  - cancels own opening orders that are not tracked (`untracked_order`; protective and closing orders are kept);
  - resends stuck orphan closes;
  - settles a tracked OPEN position the broker no longer has (`position_vanished`; exit price unknown).
- **Risk events** (none count toward the reject breaker): `late_fill`, `untracked_close`, `untracked_position`,
  `untracked_order`, `orphan_close_failed`, `orphan_close_failing`, `orphan_close_retry`, `orphan_unclosable`,
  `position_vanished`, `sweep_failed`.

### Instances

`[instance]` in the config: `name` (default `ax5m`, reserved), `timeframe` (`5m` | `1m` | `15m` | `30m` | `1h`),
`legacy_labels`, `claim_unlabelled`, `netted_sole`. One process per instance, all on the same code. Seven instances are
deployed, all 1-minute (README.md "Deployed instances": which symbol, which signal feed, which strategy artifact).

| | 5m | 1m | 15m | 30m | 1h |
|---|---|---|---|---|---|
| slot / POC window | 5 / 240 min | 1 / 60 min | 15 / 240 min | 30 / 240 min | 60 / 240 min |
| z-window (min_periods) | 48 (12) | 60 (15) | 16 (4) | 12 (3) | 12 (3) |
| default signal (traded / journalled) | `poc_reversion_4h` / `range_reversal_1h` | `poc_reversion_1h` / `range_reversal_12m` | `poc_reversion_4h` / `range_reversal_3h` | `poc_reversion_4h` / `range_reversal_6h` | `poc_reversion_4h` / `range_reversal_12h` |
| `history_bars` | 150 | 120 | 48 | 36 | 30 |
| warm-up fetch (history x slot + POC window) | 16.5 h | 3 h | 16 h | 22 h | 34 h |

- **Timeframe.** `autotrade/timeframe.py` mirrors `research/pipeline/timeframe.py` (`TF_5M`, `TF_1M`, `TF_15M`, `TF_30M`,
  `TF_1H`) and `webapp/export_flat.TIMEFRAMES`; `tests/test_timeframe.py` pins the equality and the 5-minute values.
  Everything slot-derived reads it: bars (`slot_bar`, `BarBuilder`, `replay_bars`, bucket retention), features
  (research `clean_metrics` / `build_features` / `add_hypothesis_signals` with `tf=`, the POC column and
  hypothesis keys, `_rolling_z` window, the spread median over one z-window), the stop's per-slot sigma
  (x sqrt(bars per slot): sqrt(30) at 5m, sqrt(6) at 1m), exit times, the HOLD extension, clientOrderId slot, the slot
  timer, the data windows, the repair horizon (one z-window), the bars-since-open gate (min_periods) and the report
  (IC block 4 h at 5m and 15m, 1 h at 1m, 6 h at 30m, 12 h at 1h; research references). Per-bar counts that research
  keeps in bars (`range_pos_12`, the 12-bar vol median of the stop) stay in bars. `history_bars` of a
  strategy-factory instance can be larger (`roles.history_bars`); the warm-up fetch is
  `max(warmup_hours, history x slot + POC window)`.
- **Separate state.** Each instance's state dir holds its own journal, KILL / PAUSE / PARITY_OK, kill
  baseline and status, so all risk counters (daily loss, trades today, consecutive losses,
  rejects, order rate, kill switch) are per instance. A non-default instance must not use `state/` or
  `logs/` (config error). `state/.../INSTANCE.json` records the owner; another instance or timeframe on the
  same dir is refused; `run` holds `instance.lock`.
- **Labels and ownership.** Every `ProtoOANewOrderReq` (entries with their server-side `relativeStopLoss`;
  netting-account exits) carries `label` = the instance name and the comment `<instance> <direction key> z=<z>
  sig=<signal id>`; the position inherits them (`ProtoOAPosition.tradeData.label/comment`; verified read-only on a
  demo account: a position shows its label and comment, and its stop and closing orders carry the label too).
  `ProtoOAClosePositionReq` / `ProtoOAAmendPositionSLTPReq` / `ProtoOACancelOrderReq` have no
  label: they name an own position/order id. `ProtoOADeal` has no label: deals belong to their position.
  Execution events reach every connection on the account, so each instance matches events by its own
  clientOrderId (prefixed: instances share slot boundaries), order id, position id, or an explicit own
  label, never by "no label". A labelled report is decided by its label alone, and an unlabelled one only by an exact
  `<instance>-<symbol>-<slot s>-<leg>` clientOrderId (`execution.own_coid`), so an instance name that is a prefix of
  another (`ax5m` / `ax5m-bn`) never claims its fills. Reconcile, adoption, flatten (KILL, shutdown, kill switch,
  `autotrade flatten`), "unrealised (own positions)" and the report consider only labels the instance owns.
- **Unlabelled positions.** Every order the bot sends has a label, so an unlabelled position is manual or another
  program's. They are left alone by default. `claim_unlabelled = true` (allowed on the default instance only) makes
  it adopt and time-exit them.
- **Account type.** Instances on the same symbols stay independent only on a **hedging** account (each order
  opens its own position). The demo execution account is `HEDGED` (`autotrade probe`). On a `NETTED` account
  the start-up reconcile refuses (exit 2): any instance when a position/order it does not own sits on its
  symbols; a non-default instance always, unless `netted_sole = true` asserts it has the account to itself
  (its own demo account via `[execution]`). On `HEDGED`, a cheap exposure check logs open volume per symbol and
  warns (`exposure_warning`) if two more orders could pass `maxExposure` / `maxVolume`.
- **Controls.** The admin page `/admin/instances` and the root helper `autotrade-ctl` (`ops/autotrade_ctl.py`) pause,
  resume, start, stop (stop mode `leave`, `cancel` or `close` through `state/STOP_MODE`), flatten, delete (archive to
  `/root/axioma-archive/`) and deploy instances (README.md "Start, stop and deploy"). The helper never removes a KILL
  file and refuses a start while one exists.

## 4. Feature parity and warm-up

Research definitions to reproduce:

- one row per depth event, stamped with the latest spot timestamp;
- 10 s buckets holding the last book state and an event count;
- slot mids taken from the bucket-last mids;
- realised vol from consecutive bucket mids;
- VAP over the timeframe's POC window (240 minutes; 60 at 1m): 60 equal bins, event-weighted, POC = first max bin,
  greedy 70% value area;
- a grid of slots (5 minutes at 5m, 1 minute at 1m, ...) with NaN rows (weekends and gold's daily break count against
  the windows).

### Data source (`[data]` in `config.<instance>.toml`)

`source` is `kql`, `questdb`, `auto`, `questdb_binance` (the pull sources: finished 10 s buckets fetched at each slot
close, one shared slot timer, retries, deadline, gates and repair) or `ctrader` (the bot's own depth feed). The code
default is `kql`. The deployed instances use `questdb` (the signal is a collected cTrader account) or
`questdb_binance` (the signal is a Binance symbol), always with a `[signal]` table that names the signal feed per
traded symbol (`signal_source.py`; a `ctrader` entry names the collection account and symbol id, so it may differ from
the execution account). The gate and error names carry the prefix `qdb_` for `questdb`, `auto`, `questdb_binance` and
any instance with a Binance signal, `kql_` otherwise.

**`source = "kql"` (code default; no deployed instance uses it).** The bars come from `dom_ctrader.agg_dom`, the table research and the
webapp read. The `ctrader-collector@<broker>-<account>-<SYMBOL>` units write one row per depth event with
the stamping rule above; ingestion takes under 1 s. Kusto receives no new rows since the collectors moved to the bus
and QuestDB (docs/SYSTEM_MAP.md; not re-verified here), so `kql` is a legacy path. The bot selects its own streams by
`ctidTraderAccountId` (its account, or the `[signal]` account) and `symbolId` (resolved through cTrader, compared as a
string).
`autotrade/kql_source.py` asks for 10 s buckets in KQL:

- each bucket holds the last book state and the event count, as in `Bucketiser` and `webapp/queries.py`
  `series_range`;
- ties go to the greatest `eventSeq`, which is what `Bucketiser` does when rows share the last timestamp
  (it keeps the later one). The plain `arg_max(timestamp, ...)` in the webapp picks arbitrarily: about 1%
  of buckets on acgmarkets have such ties. The key is a fixed-width string, so it does not care where
  `eventSeq` starts;
- one query also returns the stream's **watermark** (latest `timestamp`, no upper bound).

Tests prove the query semantics equal `Bucketiser` on recorded and synthetic rows, and the bars equal
`export_flat.build_rows` to 1e-9. `autotrade kql-check --verify` repeats the first check against live KQL.

- **Warm-up.** One query covers the whole history window (`history_slots` × slot + the POC window: 3 h at 1m, 16.5 h at
  5m).
  The buckets are exact (`source "kql"`), so they do not count toward `approx_share`, and the warm-up
  bars count as live for `events_z`. A restart can trade at the next slot close. There is no tick fill and
  no wait for a live POC window. If the query fails, every later slot retries the history fetch first.
- **Slot close.** At `slot_end + data.grace_s` (default 3 s) the bot fetches `[last fetch − one slot, t)` for all its
  streams. A stream is *complete* when the watermark is at or after `t`, or, while the bot's own spot
  feed is up, when the watermark has reached the latest spot timestamp the bot has seen (a quiet
  market). Until every stream is complete the bot retries every `retry_s` (default 2 s), at most `retries` (3)
  more times, and never past `slot_end + deadline_s` (10 s). Then it decides.
  `deadline_s` must stay below `grace_s + EXIT_BACKSTOP_S` (the strategy's `grace_s` 2 + 10 s = 12 s). Past that, the order manager has
  already time-exited a position the strategy might have rolled over.
- **Data gate** (per symbol and bar; `None` means tradable):
  - `kql_error`: every attempt failed (network, auth, timeout, bad config);
  - `kql_stale`: the watermark is older than `t − freshness_s` (default 15 s);
  - `kql_gap`: the VAP window has a stretch without buckets longer than `gap_max_s` (default 60 s),
    counting only time when the symbol's session schedule (`SessionCalendar`) is open. Gold's daily
    break and weekends are therefore not gaps. A stream that started less than one VAP window ago also has a
    gap, because its window is truncated.

  Measured on the live feed: in an open session, depth events arrive in every 10 s bucket. The only
  in-session gaps found in a 3-day sample were collector outages.
- **1-minute instances (every deployed config).** Same mechanism, retuned for a 60 s slot:
  `grace_s = 2`, `retry_s = 1`, `retries = 4`, `deadline_s = 6`, `timeout_s = 5`, `freshness_s = 5`,
  `gap_max_s = 30`. Budget per slot (measured once on the KQL path): the slot-close query (two minutes of buckets) takes
  ~0.14 s warm (0.6 s for the first, cold one), the 1-minute bar ~4 ms and the research features ~56 ms per
  symbol, so the decision and order go out at about slot_end + 2.3 s, at worst at slot_end + 6 s. The time-exit
  backstop is slot_end + grace_s (2) + 10 s = 12 s, after the latest decision and far before the next slot
  (60 s); config validation keeps `deadline_s < grace_s + 10`, `grace_s + 10 < slot / 2`,
  `freshness_s < slot / 2`, `data.grace_s >= grace_s` and `limit_ttl_s < 2 slots`. Freshness 5 s because a
  15 s lag would be a quarter of the bar whose close is the signal. Gap 30 s = more than three consecutive
  missing 10 s buckets in the 60 min window (session-aware as above): in a 6.7 h sample not one bucket was missing on
  either stream, so 30 s is far from normal yet tolerates a single collector hiccup; 60 s would be a whole
  missing bar. Load: one query per slot per instance (entries of one `[signal]` account share a query), each a
  two-slot range (on `kql` the 7-day watermark scan dominates). The warm-up is one query of 3 h (120 bars + 60 min).
- **What a gate does.** A gated bar gives no entry and no rollover (reason = the gate in `signals`).
  An open position is time-exited at the slot close, as for any bar without a trusted signal.
  `must_flatten` (session close, disconnect, KILL) runs on the 5 s risk tick from spots and the
  journal, and the server-side protective stop is never touched, so data trouble never blocks
  flattening. Every change of a symbol's gate is a `data_gate` risk event; every slot that got no data
  at all is a `kql_error` risk event. KQL errors never raise into the bot.
- **Repair.** A bar closed on `kql_stale` or `kql_error` data enters the features as non-live. At the next
  complete slot the bot rebuilds the bars since the last complete one (up to one z-window back) from the
  re-fetched buckets, in the FeatureEngine and the `bars` table. The feature history then matches what
  research will compute. The signal rows of the gated slots keep what was decided at the time.
- KQL does not depend on the bot's cTrader connection, so a reconnect needs no gap fill.
- Kusto settings: `KUSTO_CLUSTER_URI`, `KUSTO_DATABASE`, `KUSTO_TABLE` and `AZURE_TENANT_ID` /
  `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` (service principal; without them `DefaultAzureCredential`).
  They are read from `data.env_file` (default `../.env`, the webapp's file; only these keys are read)
  or from the process environment, which wins. The Kusto client is blocking, so it runs in the
  reactor's thread pool, with a per-query timeout.

**`source = "questdb_binance"` (`btcusd-bot`, `ethusd-bot`, `xauusd-bn-signal`).** The signal venue is not the
execution venue. The bars come from Binance USD-M top-of-book updates (`bn_book_ticker` in local QuestDB, written by
`binance-collector@<SYMBOL>`; the symbol is the `[signal]` entry, e.g. `BTCUSDT`). Orders, quotes, stops and P&L are
the cTrader traded symbol (`BTCUSD`). `autotrade/qdb_binance_source.py`
returns the KQL path's `KqlFetch` shape, so the slot timer, retries, deadline, `stream_state`, `window_gaps`, repair
and the FeatureEngine are the same code. The gates and the error event are named with a `qdb_` prefix.

- **Bucket.** Per 10 s bin of `ts` (Binance transaction time), the bid and ask of the row with the greatest
  `update_id` (× 1e5, rounded; tick 0.1), and `events` = the row count. `update_id` is Binance's book sequence.
  On the live table it is strictly increasing with `ts`: 0 inversions and 0 duplicates in 110k rows. So it is
  `reference_rows`' (timestamp, seq) order with no millisecond ties. QuestDB computes `count()` and
  `max(update_id)` per `timestamp_floor('10s', ts)` and joins back to that row. This is exact. `SAMPLE BY …
  last()` is not used (tie order is not guaranteed, docs/DATA_PLATFORM.md 3.4), and raw rows are not shipped
  (about 700/s). A pure-Python `reference_rows` (same rule as `kql_source.reference_rows`) is the test oracle.
  `data-check --verify` compares against it live: 0 of 30 buckets differed (200k raw rows).
- **Units.** The FeatureEngine reads only `best_bid`, `best_ask` and `events`:
  - prices enter as relative quantities (bp distances to the POC, log returns, realised vol in %), so USDT vs USD
    and the basis (a few bp) cancel;
  - `events` is the only count. It is the VAP weight per bucket (`analytics._level_weight` falls back to the event
    count) and the input of `events_z`. Both are invariant to a constant factor (the POC location and z-scores),
    but not to a different definition of "event". On cTrader an event is a depth change of the broker's top
    levels (about 2/s on BTCUSD in a sample). On Binance it is a top-of-book update (about 700/s). These are the same kind of
    activity measure, not the same numbers. The Binance trade count (`bn_agg_trade`) was rejected because the
    cTrader feed has no trades. The `bn_book_l2` rows (one per 100 ms depth diff) were rejected because they are
    capped at about 10/s, which would make every weight equal;
  - `spread_mean` / `spread_median` of the bars are Binance's. They feed nothing in the strategy. The risk spread
    guard compared them with the cTrader quote, which would have blocked every entry (0.02 bp vs 0.85 bp). In
    this mode `RiskContext.spread_median_48` comes from `venue_spread.VenueSpread` instead: per slot the median
    of the cTrader spot spreads, then the median of the last z-window of slot medians (the field name keeps "48"; the
    window is 60 at 1m). Before the first slot close it
    uses the current slot's median once it has 20 samples;
  - `stop_distance` uses `realised_vol_pct` (relative) × the cTrader mid, plus 3 × the cTrader spread, so it is
    correct as is. `taker_shadow` uses cTrader quotes.
- **Completeness.** The watermark is the newest `ts` of the symbol. One collector process writes one symbol in
  receive order, so a row stamped at or after the slot end proves every row before it is in. The quiet-market
  rule (the bot's latest cTrader spot timestamp) is off in this mode because that clock says nothing about the
  Binance stream. Measured QuestDB lag: 0.1–0.5 s.
- **History.** Warm-up = `max(warmup_hours, history × slot + POC window)` (3 h at 1m, 16.5 h at 5m) in hourly queries
  (QuestDB keeps ≤ 47 h). The source also reports the oldest row it still holds. The warm-up and live `BarBuilder`s take it as
  `data_start`, so a bar whose VAP window reaches before it gets `vap_coverage < 1`, a NaN POC and no `z_poc`
  (and the `qdb_gap` gate). Never a POC from a truncated window. After a collector start: the first full VAP window after one POC window (60 min
  at 1m, 240 min at 5m), the first `z_poc` after `min_periods` more bars, the full z-window after `zwindow` bars
  (`autotrade data-check` prints the times).

**`source = "questdb"` / `"auto"`, `shadow = "questdb"` (P6).** Every depth event of a collected cTrader stream goes
over the bus and the dataplane writer to local QuestDB `ct_depth` (`PARTITION BY HOUR TTL 47 HOURS`, DEDUP on
`(ts, account, symbol_id, event_seq)`, prices the raw × 1e5 doubles of `agg_dom`, `ts` = the same event stamp); Kusto
`agg_dom` receives nothing new (docs/SYSTEM_MAP.md). `questdb` is what the deployed cTrader-signal instances use.
`autotrade/qdb_source.py` builds the KQL path's buckets from `ct_depth`.

- **Bucket.** The same rule as `kql_source`: per stream and 10 s bin, the bid and ask of the row with the
  greatest `(ts, event_seq)` and the row count. QuestDB computes `count()` and `max(ts)` per
  `timestamp_floor('10s', ts)` and joins back to the rows stamped `max(ts)`. Rows that tie on `ts` all come back
  and the parser keeps the greatest `event_seq`. The test oracle and `qdb-check --verify` recompute the buckets
  with `kql_source.reference_rows` itself, so "identical semantics" is checked by the same code that defines the
  KQL query. One query per hour of history. Bucket source tag `qdb` (exact).
- **Completeness.** The watermark is the newest `ts` per stream (48 h lookback). One collector writes one stream
  in order and the qdb-writer keeps bus order, so the KQL rule holds: a row stamped at or after the slot end
  proves the slot is complete. The quiet-market rule (the bot's spot clock) applies, as with `kql`. The gates
  are `qdb_error`, `qdb_stale` and `qdb_gap`.
- **History.** QuestDB holds about 47 h (`RETENTION_H` = 46 h is what a warm-up may count on). The warm-ups are
  1m 3 h, 5m 16.5 h, 15m 16 h, 30m 22 h, 1h 34 h. `source = "questdb"` is refused when the warm-up needs more than
  46 h (none today: 1h bars need 34 h). Otherwise the source reports the account's oldest row as `data_start`, and bars whose VAP window
  reaches before it get a NaN POC, as with `questdb_binance`.
- **`auto`** (supported, used by no deployed instance): QuestDB for everything at or after its horizon H (the oldest row of the
  account; plus one hour once H is the TTL horizon, because that partition may be dropped while the warm-up
  reads it), and KQL for the warm-up before H. So the start-up is one KQL query for the old part plus hourly
  QuestDB queries, and every slot after that is QuestDB only. Fallback per stream, inside the same fetch:
  - QuestDB failing or empty: the whole window from KQL;
  - a stream stale in QuestDB (watermark < slot end − `freshness_s`) or with a gap > `gap_max_s` in the fetched
    window: KQL is read in the same query and replaces QuestDB for that stream only if it has a newer watermark
    inside the window or more buckets. A closed market (XAUUSD at weekends) has neither, so QuestDB stays;
  - KQL failing for the warm-up's old part: QuestDB only, `data_start` = H, so those bars get a NaN POC instead of
    failing the warm-up;
  - both failing: the fetch fails and the gate is `qdb_error`.
  Every switch of the serving store per stream is a `data_source` risk event (`qdb -> kql (qdb_stale)`,
  `kql -> qdb`). The whole fetch runs in one worker thread under one timeout, with the runner's retries and
  deadline unchanged.
- **Shadow.** `shadow = "questdb"` with `source = "kql"`: after each slot's decisions, outside the slot lock, the
  bot fetches the same window from `ct_depth` and writes one `data_parity` row per symbol: the compared window
  `[from, to)` (from the first whole bucket QuestDB holds, to where both stores are complete per their
  watermarks), the status (`equal`, `differ`, `empty`, `error`), counts (`equal`, `differ`, `price_differ`,
  `only_primary`, `only_shadow`), both watermarks and up to five examples. It never feeds a decision, and a
  failure only writes an `error` row. Journal schema 3 adds the table (additive; `v_data_parity` view).
- **Known difference.** Kusto ingestion is at-least-once and `ct_depth` deduplicates, so a duplicated `agg_dom`
  row makes a KQL bucket's `events` one higher with the same book. `qdb-check` counts these separately and checks
  them against Kusto duplicates (`events-only differences explained by Kusto duplicate rows`).

**`source = "ctrader"` (fallback; not allowed together with `[signal]`).** The bot subscribes to depth, feeds
`Stamper` → `Bucketiser` itself, stores its buckets in `state/<instance>/autotrade.db` and warms up from them. (Every
pull source also writes its buckets to that table, but only `ctrader` reloads them at start-up.)
- **Warm-up.** On restart the bot reloads its stored buckets, then gap-fills from tick data over the
  same history window (`history × slot + POC window`). Tick data counts spot changes, not depth events, so the weighting
  differs: those buckets are approximate (`approx_share > 0`). `events_z` uses live bars only.
  Without `state/<instance>/PARITY_OK`, DEMO entries wait until the POC window is fully live (4 hours at 5m, 1 hour at
  1m) after every restart.

Every signal journals `approx_share` (0 with every pull source).

**Parity tests:**

- P1: vendored functions vs `webapp/analytics.py` and `export_flat`, to 1e-12.
- P2: `metrics_5m` -> FeatureEngine vs research `build_features`, to 1e-9 including the NaN pattern.
- P3: raw-event fixture -> bars vs `metrics_5m`, plus a depth-weighted vs tick-weighted VAP bound.
- P4: nightly drift check.

**Gate for trading on approximate bars (`source = "ctrader"` only):** Spearman(`poc_dist_<POC window>`) ≥ 0.98 and side
agreement ≥ 97%.

## 5. Risk controls (code defaults; the deployed values are listed at the end)

**Account and host**

- A live account or live host is refused for orders.
- `DemoBroker` asserts `verified_demo` on every send.

**Position and order limits**

- Base size is 2 × minVolume. One position per symbol, at most `max_positions` (default 2) in total.
- At most `max_trades_day` (default 200) trades a day and 10 orders a minute.

**Loss limits**

- Daily loss of -1.0% of start-of-day balance or -150 bp (`daily_loss_pct`, `daily_loss_bps`; 0 = off): go flat until
  the next daily reset.
- 15 consecutive losses: pause for 1 hour.

**Daily reset time**

- Every "daily" quantity (the daily loss latch, `trades_today` / `max_trades_day`, `pnl_today_bps` / `pnl_today_pct`
  and its start-of-day balance, the kill switch's daily loss, the `RiskManager` day roll) runs from one reset
  instant to the next: `[risk] daily_reset = "HH:MM"` in `daily_reset_tz` (IANA name). Default `00:00` UTC.
  Example: `17:00` `America/New_York` for the forex day.
- The reset is wall-clock time in that zone, so a DST change moves it in UTC and makes that day 23 or 25 hours
  long. One helper, `autotrade/resetday.py` (`day_start_ms`, `next_reset_ms`), serves all of them.
- A bad time or zone is a `ConfigError` at start-up.

**P&L kill switch** (`[kill]` in the instance config, `autotrade/killswitch.py`; off unless `enabled = true`)

- P&L = realised (journal trades of this account and run mode, net of commission and swap, account currency)
  + unrealised of the bot's own open positions. Unrealised: in DEMO the server's `netUnrealizedPnL` per own
  position (`ProtoOAGetPositionUnrealizedPnLReq`, read-only, at most once per `check_interval_s`); on error and in
  DRY_RUN the touch mark `side * (exit touch - entry) * volume / 100`. The mark assumes the quote currency is
  the deposit currency; if a symbol's quote asset differs, a warning is logged once and unrealised is unknown
  (realised-only) unless the server value is available.
- Cumulative P&L counts from a baseline, `state/kill_baseline.json` (0600): created the first time the bot runs
  with the switch on, new when the account id changes, re-armed by `autotrade kill-reset`. `kill.since` overrides it.
- `max_loss`: cumulative <= -max_loss: flatten, write `state/KILL`, exit 0 (the unit's `Restart=on-failure` leaves
  it stopped; a `KILL` file present at start flattens and exits at once).
- `profit_target` (0 = off): cumulative >= target: `profit_action = "kill"` as above, or `"pause"` (write
  `state/PAUSE`: no new entries, exits continue).
- `daily_max_loss` (0 = off): P&L since the last daily reset (realised that day + all current unrealised)
  <= -daily_max_loss: flatten and block entries until the next reset (the same latch as the daily loss limits;
  no `KILL` file).
- Every trigger is a WARNING log and a `risk_events` row (`kill_max_loss`, `kill_profit_target`,
  `daily_max_loss`) holding the numbers. The latest numbers are in `state/kill_status.json` for `autotrade report`.

**Kill switches**

- `state/KILL`: cancel orders, flatten and exit.
- `state/PAUSE`: no new entries.

**Sessions** (from the symbol schedule)

- No entries in the last 10 minutes before a close.
- Flat 2 minutes before a close.
- After an open, wait for the z `min_periods`.

**Market guards**

- Spread guard: more than 2 × the median spread over one z-window of bars (48 at 5m, 60 at 1m).
- Stale guard: 30 s without data.
- 3 rejects within 10 minutes: pause.
- Flatten after a disconnect longer than 120 s.

**Token expiry**

- With `[execution]`: the account file is re-read at every handshake; a rejected token is refreshed once and written
  back to that account file (section 3, "Handshake").
- Without `[execution]`, with `refresh_token` in `.env`: refresh and persist to `state/<instance>/token.json` (mode 0600).
- Without any refresh possibility: SAFE mode (no entries) and exit 3.

**Deployed values** (every deployed config, README.md "Deployed instances"): `max_positions` 1, `max_trades_day` 500 or
1000, `daily_loss_pct` 0, `daily_loss_bps` 0, `max_consec_losses` 15, `reject_breaker` [3, 10], kill switch enabled with
`max_loss` 500, `profit_target` 1000 (action `kill`) and `daily_max_loss` 0, `daily_reset` 00:00 UTC, taker entry and
exit, `stop_k` 4.0.

## 6. Isolation and deployment

- Own process, connection, venv (`.venv`) and files. It must never touch the depth collectors or the data platform
  (`ctrader-collector@*`, `dataplane-*`, `binance-collector@*`); it only reads their output: QuestDB over HTTP on
  127.0.0.1:9000 (read-only queries) and, for a KQL read, Kusto from `data.env_file`. A pull-source instance needs the
  collector units for its signal streams running.
- One systemd unit per instance, `ctrader-autotrade-<name>.service`, written by the root helper from
  `deploy/ctrader-autotrade-template.service` (repository root) when an instance is deployed from the admin page. It
  runs as root with sandboxing (`ProtectSystem=strict`, write access only to `state/<name>`, `logs/<name>` and
  `/etc/axioma/tokens/accounts`), `Restart=on-failure` (not after exit 0, 2 or 3), `MemoryMax=512M` and
  `CPUQuota=50%`. The caps are there because this host serves the production webapp. The Kusto settings come from
  `data.env_file`, so the unit needs no extra `EnvironmentFile`. The units run from the main checkout; a change
  takes effect after it is merged into `main` and the unit is restarted.
- Seven units are installed (README.md "Deployed instances"). `deploy/ctrader-autotrade.service` in this directory is
  the unit of the default instance `ax5m`, which has been deleted; the other `deploy/ctrader-autotrade-*.service`
  files at the repository root are the retired timeframe instances' units. None of them is installed.

## 7. Open questions and known gaps

These are open: the code does not settle them.

1. **`slDistance` unit.** `strategy._broker_min_distance` assumes a `PERCENTAGE` `distanceSetIn` means 1/100000 of a
   percent of price. Unconfirmed on the broker; the value is tiny, so a wrong guess only loosens the floor of the stop.
   `autotrade probe` prints `slDistance`, `tpDistance` and `distanceSetIn` to check it.
2. **Binance `events` are not cTrader `events`.** On a Binance-signal instance the VAP weight and `events_z` count
   top-of-book updates (hundreds a second); on cTrader they count depth changes (about 2/s). Both are invariant to a
   constant factor but not to a different definition of "event". Whether this moves the signal relative to the
   research is not measured for the 1-minute instances.
3. **Bot bars vs research klines.** The role signals computed on the bot's 10 s-mid bars differ from the factory's
   klines: `range_reversal_60m` correlates 0.84 (XAUUSDT) to 0.99 (ETHUSDT), so one entry in three of
   `xauusd-bot` / `xauusd-bn-signal` would differ from the research's (docs/STRATEGY_ARTIFACTS.md "Input differences").
   No decision on whether to accept or fix this.
4. **Research reference of the report.** `report.REFS` is keyed by timeframe, so a 1-minute instance with role keys is
   compared with the `poc_reversion_1h` holdout (-0.84 bp net), not with its own strategy's research result.
5. **`autotrade parity` scope.** It compares only `z_poc`, `z_range` and `events_z` of the timeframe's default
   features, with side agreement at |z| > 1 (not `entry_z`); it does not check role signals.
6. **Take-profit attribution.** With `take_profit_k` > 0 the stop and the take-profit closes are not told apart
   (`broker_close`); whether to tell them apart from the closing price is undecided. No instance uses it.
7. **KQL path.** Kusto receives no new rows, so `kql` and the KQL fallback of `auto` read stale data; whether to remove
   the path (and `azure-*` from the requirements) waits on the owner's decision to delete the Eventhouse
   (docs/SYSTEM_MAP.md).
8. **Daily trades report.** The cron file has no job line (README.md "Daily trades report"), so no report is generated.

## 8. Standing decisions

- Language/location: Python, in the `axioma-analytics` repo.
- Real orders: taker (market) by default; maker simulated as a shadow on every signal.
- Demo only: the handshake, `DemoBroker` and the loader refuse a live account or host (section 5).
- Tokens: with `[execution]` the token pair lives in the per-account store and is refreshed by the daily timer, with a
  write-back by the bot only when the broker rejects its token; without `[execution]` the pair is in `.env`, and on
  expiry without a `refresh_token` the bot enters SAFE mode and exits.
- Host: this server, with the resource caps in section 6.
- Data collection is independent of execution: `[signal]` names where each traded symbol's signal comes from, and
  `[execution]` names the account that trades. A collected account may be another account than the trading one.
- The daily loss limits are OFF on the deployed instances (owner decision, the bots are an information-discovery
  experiment on the demo account): `daily_loss_pct = 0`, `daily_loss_bps = 0` (0 disables the risk-gate limit, as for
  `kill.daily_max_loss`). Still active: the cumulative kill `max_loss` (500 account currency per instance),
  `max_consec_losses` 15 -> 60-minute pause, the reject breaker, `max_trades_day`, the spread guard and every other
  gate. Reason: a summed-bp latch blocked an instance at -195 bp while the account loss was 16.7, starving the
  experiment of data.
- The 1-minute risk limits scale with the bar count: `max_trades_day` 500 per symbol (pre-roles strategy) or 1000
  (factory strategies), against 100-200 at 5m.
- A strategy is an artifact with its parameters baked in (`research/strategy_catalog/<name>/strategy.toml`); deploying it
  is the owner's decision, and its research verdict is information, never a gate (docs/STRATEGY_ARTIFACTS.md).
- Late fills are never ignored, and there is no label-only routing fallback (section 3, "Late fills"). Design: resume
  the dead entry when the symbol is idle and unambiguous; otherwise close at once. The single-position state machine
  is not extended to several positions per symbol.
  - Why resume rather than always close: a resumed position is exactly the trade the strategy asked for. It
    keeps the stop, the time exit and a normal trade row, costs no extra spread, and exits at once when its
    slot has passed or a flatten came in between.
  - Why close in every other case: a second concurrent position per symbol would break `position_view`, the
    flip logic and `max_positions`. Closing at once bounds the exposure to the seconds a close takes, and it
    is still written as a trade (reason `late_fill`), so the P&L gates see it.
  - The reason for the rule: when a flip closes a position, cTrader cancels that position's protective stop order;
    that cancel arrives right after the flip entry is sent and, matched by label alone, made the symbol IDLE so the
    entry's real fill was ignored.
  - The periodic sweep is the backstop for anything a lost event leaves behind.
- Ownership of an execution report is decided by the exact label, or for an unlabelled report by the exact
  `<instance>-<symbol>-<slot s>-<leg>` clientOrderId (`execution.own_coid`), never by a clientOrderId prefix: an
  instance name that begins with another's (`ax5m` and `ax5m-bn`) must not claim its fills.
- Spread guard on a Binance-signal instance: the execution venue's own quote history (`venue_spread.py`), not the bar
  spread (no second data source, available minutes after start, same statistic as the bar version).
- Transient broker errors during connect/auth do not end the process (section 3, "Broker errors during
  connect/auth"). An explicit permanent list keeps exit 2; everything else is retried with capped backoff and bounded
  by a 30-minute cap that exits 4 so systemd restarts it. Unknown codes are transient because a wrongly retried
  permanent error costs 30 minutes of log noise, while a wrongly refused transient one leaves open positions
  protected only by their broker-side stops until a human restarts the unit.
- Optional take-profit: off by default; when on, the bot does not guess which of stop and take-profit closed a
  position (section 2).

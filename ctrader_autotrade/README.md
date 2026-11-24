# ctrader_autotrade

Demo-account cTrader autotrader: a forward test of research signals on a cTrader **demo** account (expected P&L
is negative; the research verdicts say no edge after costs). The bot is one codebase that runs as many
**instances**, one process per instance, each with its own config, state, journal, logs, kill switch and order
label. Design and decisions: [DESIGN.md](DESIGN.md).

Status: seven instances run as systemd units, all with 1-minute bars on the demo execution account (see
"Deployed instances"). Each takes its signal bars from a `[signal]` section that may name a different account (or
Binance) than the execution account. Instances are deployed, started and stopped from the admin pages (see
"Start, stop and deploy"), which call the root helper `autotrade-ctl` (`ops/autotrade_ctl.py`).

## Setup

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    echo /root/data-mining-project/src > .venv/lib/python3*/site-packages/ctrader_open_api_src.pth
    .venv/bin/pip install -e .
    cp .env.example .env   # fill in credentials (never committed)

`ctrader_open_api` comes from `/root/data-mining-project/src` via a .pth file, because installing
that whole project would pull the Azure/pyodbc dependencies. `requirements.txt` includes
`azure-identity` and `azure-kusto-data` for the KQL reads; they are imported only when a KQL read happens
(`[data] source = "kql"`, or the KQL fallback of `"auto"`). Non-secret settings live in `config.<instance>.toml`.
An instance with an `[execution]` table (all deployed ones) takes the account id and token pair from the account
store; `.env` then needs only `clientID` and `clientSecret` (see "`[execution]`"). Without `[execution]` the
account id and tokens come from `.env` (`access_token`, `refresh_token`, `ctidTradeAccountId`).

## Tests

    .venv/bin/pytest -q

The end-to-end tests (`tests/test_e2e.py`, `test_one_minute_e2e.py`, `test_kql_e2e.py`, `test_roles_e2e.py`) drive
the whole bot through a fake transport on a test clock; nothing connects to cTrader in the test suite. Tests read
the copies of the instance configs in `tests/fixtures/shipped/`, never the live `config*.toml`.

## Usage

Global options go before the subcommand: `autotrade [--env PATH] [--config PATH] [-v] <command>`.
Run from this directory (`state_dir` and `log_dir` of the config are relative to it). `--config` is required: the
default `config.toml` does not exist any more (without it the command fails with "config.toml not found; pass
--config"). Every command acts on the one instance whose config it is given.

| Command | What it does |
|---|---|
| `autotrade probe` | Connects to the demo host, handshakes and prints (never any secret) the instance, the account id, isLive, broker, account type (HEDGED = hedging / NETTED = netting, with what it means for two instances), leverage, money digits, balance, each resolved symbol (digits, lot/min/step/max volume, slDistance and distanceSetIn, schedule summary, timezone), the open positions/orders with their label and owner (this instance / other), the account's orders of the last 24 h by label, and one spot per symbol with its spread and the notional/margin of one and of two instances' orders. Read-only requests only (Reconcile, OrderList); subscribes spots, never depth. Places no orders. Disconnects. |
| `autotrade check` | Loads and validates the config with the bot's loader (including the `[execution]` account file) and prints instance, symbols, execution account, data source and the signal per symbol. Connects to nothing, writes nothing. The admin deploy helper runs it on every staged config. |
| `autotrade probe --require-symbols` | As `probe`, but exits 1 unless every `symbols` entry resolves on the account (the deploy helper's check before it starts a new instance). |
| `autotrade run --mode dry-run` | Full bot with the simulated broker: nothing is ever sent to the order API. Journals bars, signals, shadows and simulated trades. |
| `autotrade run --mode demo [--exec taker\|maker]` | Same, with real orders on the demo account (taker by default, as in DESIGN.md). Refuses to start trading unless the session is a verified demo account. |
| `autotrade run ... --hours N` | Stop after N hours (flattens, flushes, exits 0). For bounded test runs. |
| `autotrade flatten` | Connects (demo), cancels the instance's own resting orders and closes its own positions (label = instance name; for the default instance name `ax5m` also its pre-instance label `axq-poc4h-v1`). Other instances' and foreign orders and positions are never touched. |
| `autotrade open-count` | Read-only: connects (demo), one `ProtoOAReconcileReq`, prints `{"orders": M, "positions": N}` for the instance's own labels (a position's server-side stop is not counted as an order). Nothing is sent otherwise and nothing is journalled. Used by the admin helper before a delete. |
| `autotrade parity` | P4 drift check: runs the research feature code over the bot's own `bars` table and compares `z_poc`, `z_range` and `events_z` with the values journalled in `signals` (side agreement at \|z\| > 1; role signals are not checked, DESIGN.md section 7). |
| `autotrade report [--since-hours N]` | Forward-test report from the journal (see below), including the kill-switch numbers. |
| `autotrade trades-report (--date YYYY-MM-DD \| --last-day \| --backfill \| --today) [--out-dir DIR] [--stdout]` | Daily executed-trades report of this instance, one JSON file per UTC day (see "Daily trades report"). Reads the journal read-only. `--stdout` prints a text rendering and writes nothing. |
| `autotrade kill-reset` | Re-arms the P&L kill switch: writes a new baseline at now. Does not remove `state/KILL` or `state/PAUSE` (it prints the command). |
| `autotrade --config config.btcusd-bot.toml data-check [--minutes 30] [--verify [--verify-minutes 5]] [--compare-kql HOURS --kql-symbol-id 10026]` | Read-only check of the instance's data source: `questdb_binance` and `[signal]` (one block per Binance symbol, plus the collected account's `ct_depth` rows for `ctrader` entries); with `source = "kql"` it runs `kql-check`. Times the slot-close fetch three times and prints the last N minutes' buckets, events, watermark lag and gaps, the oldest Binance row in QuestDB, and when the instance can first trade (full VAP window of its timeframe, first `z_poc`, full z-window). `--verify` recomputes recent buckets from the raw rows. `--compare-kql` computes the features of the last HOURS from both feeds (cTrader BTCUSD via KQL, Binance BTCUSDT via QuestDB) on the same slots and prints the correlations of `z_poc`, `poc_dist_240`, `realised_vol_pct`, `events_z`, entry-signal agreement, the price basis and the vol ratio. Does not connect to cTrader. |
| `autotrade qdb-check [--hours 1] [--verify] [--against-kql] [--symbol-ids 41,10026]` | Read-only (P6). The account's streams from QuestDB `ct_depth` over the last N hours: buckets, events, watermark lag, gaps and the oldest row QuestDB holds. `--verify` recomputes the buckets from the raw rows with the KQL rule; `--against-kql` compares them bucket by bucket with the bot's KQL query. Exit code 0 = no difference. Does not connect to cTrader. |
| `autotrade kql-check [--minutes 30] [--symbol-ids 41,10026] [--verify]` | Read-only. Prints the instance's data gates, times the slot-close query (two slots of buckets) three times, runs the bot's KQL bucket query for its own streams and prints buckets, events, watermark lag and gaps. `--verify` recomputes the buckets from the raw rows and compares them. Does not connect to cTrader. Symbol ids default to those in the journal's recent bars. |

Exit codes: 0 normal (including KILL), 1 error or timeout, 2 refused (live account, wrong host,
account not in the token's list, a permanent broker error such as `CH_CLIENT_AUTH_FAILURE` or
`ACCOUNT_NOT_AUTHORIZED`), 3 SAFE mode (token expired without a refresh token), 4 the broker stayed
unreachable or kept answering transient errors for 30 minutes. The unit restarts on 4 (and on 1) but not on 2 and 3.

Transient broker errors during connect/auth (`CANT_ROUTE_REQUEST`, `SERVER_IS_UNDER_MAINTENANCE`,
`REQUEST_FREQUENCY_EXCEEDED`, timeouts, internal or unknown codes, a connection lost during auth) do not end the
process. The bot retries with a 5 s to 5 min exponential backoff (+-20 % jitter), logs each failure and writes a
`broker_transient` risk event with the code. It sends no orders until a full handshake has passed; open
positions keep their broker-side stops, and after the reconnect the normal reconcile runs and time exits resume.
After 30 minutes of continuous failure it exits 4 (`broker_transient_giveup`). Table of codes: DESIGN.md section 3,
"Broker errors during connect/auth". Check with
`sqlite3 state/<instance>/autotrade.db "select * from risk_events where kind like 'broker_transient%'"`.

## Recommended rollout

For a hand-run instance; a deploy from the admin page runs the checks of steps 1 and 2 itself (`autotrade check`,
then `probe --require-symbols`, see "Start, stop and deploy").

1. `autotrade --config config.<name>.toml probe`. Check: not live, the right broker, every symbol resolved
   (`aliases` in the config), plausible spreads, `slDistance` / `distanceSetIn` / `tpDistance` (the PERCENTAGE unit is
   an assumption in `strategy.py`), account type HEDGED/NETTED, money digits.
2. The data check of the instance's source: `data-check --verify` (`questdb_binance`, `[signal]`), `qdb-check
   --verify` (`questdb`, `auto`) or `kql-check --verify` (`kql`); then `autotrade run --mode dry-run --hours 48`.
   It trades only in the simulator but journals everything.
3. `autotrade report` and `autotrade parity`. Check the taker shadow, the maker-sim numbers, spreads, risk events and
   the parity drift. A forward IC t of about 3 needs ~7 four-hour blocks at 5m (about 28 h of market).
4. Only then `autotrade run --mode demo` (or the systemd unit, see below). With every pull source (`kql`,
   `questdb`, `auto`, `questdb_binance`) the bars are exact from the start. With `source = "ctrader"` (not
   allowed together with `[signal]`), demo entries on approximated bars are blocked (reason `approx`) until
   `state/<instance>/PARITY_OK` exists. Create it (an empty file) after reviewing the parity report and the
   DESIGN.md section 4 gate (Spearman(`poc_dist_<POC window>`) >= 0.98, side agreement >= 97%). Without it the bot
   waits for a fully live POC window after every restart.

## Instances

An instance is one config `config.<name>.toml` (not tracked in the repository; the admin deploy page writes it), one
process, one state dir and one order label:

    [instance]
    name = "btcusd-bot"      # cTrader label on every order, clientOrderId prefix; 1-16 chars [A-Za-z0-9_.-]
    timeframe = "1m"         # "5m", "1m", "15m", "30m" or "1h" (autotrade/timeframe.py)

A non-default instance must set its own `state_dir` / `log_dir` (`state/<name>`, `logs/<name>`); the deploy page does.
`claim_unlabelled`, `legacy_labels` and `netted_sole` are `[instance]` keys too (see below). The default instance name
`ax5m` (with its pre-instance label `axq-poc4h-v1`) is a reserved name: no deploy may take it, and the CLI without
`--config` reports "config.toml not found; pass --config" because no `config.toml` exists.

### Deployed instances

Seven units `ctrader-autotrade-<name>` (installed from `deploy/ctrader-autotrade-template.service` by the deploy
helper; `systemctl list-units 'ctrader-autotrade*'`). Each trades one symbol on the same hedged demo execution
account (`[execution] account`), 1-minute bars, taker entry and exit, `stop_k` 4.0, `grace_s` 2, `warmup_hours` 3,
`max_positions` 1. Every config also has `[kill] enabled = true` (`max_loss` 500, `profit_target` 1000 with action
`kill`, `daily_max_loss` 0), `daily_loss_pct = 0`, `daily_loss_bps = 0`, `reject_breaker = [3, 10]` and the 1-minute
`[data]` timing (`grace_s` 2, `retry_s` 1, `retries` 4, `deadline_s` 6, `timeout_s` 5, `freshness_s` 5, `gap_max_s` 30).

| instance | traded symbol | signal (`[signal]`) | `[data] source` | strategy artifact | `entry_z` | `max_trades_day` |
|---|---|---|---|---|---|---|
| `btcusd-bot` | BTCUSD | Binance BTCUSDT | `questdb_binance` | `BTCUSDT-rev1-rng60` | 2.5 | 1000 |
| `ethusd-bot` | ETHUSD | Binance ETHUSDT | `questdb_binance` | `ETHUSDT-rev1-rng60` | 2.5 | 1000 |
| `xauusd-bn-signal` | XAUUSD | Binance XAUUSDT | `questdb_binance` | `XAUUSDT-rng60-rev1` | 1.0 | 1000 |
| `xauusd-bot` | XAUUSD | collected cTrader account, symbol id 41 | `questdb` | `XAUUSDT-rng60-rev1` | 1.0 | 1000 |
| `eurusd-bot` | EURUSD | collected cTrader account, symbol id 1 | `questdb` | `poc_reversion_1h-1m` | 1.0 | 500 |
| `gbpusd-bot` | GBPUSD | another collected cTrader account, symbol id 2 | `questdb` | `poc_reversion_1h-1m` | 1.0 | 500 |
| `us500-bot` | US500 | a third collected cTrader account, symbol id 145 | `questdb` | `poc_reversion_1h-1m` | 1.0 | 500 |

- No deployed instance reads KQL: neither `source = "kql"` (the code's default) nor `"auto"` is used by any of them.
- The three research artifacts set role keys (`direction`, `confirm`, `confirm_mode = "sign"`, `journal`, `size = "off"`,
  `zwindow_bars = 60`, `hold_bars = 15`, `stop_sigma = "parkinson"`): `BTCUSDT-rev1-rng60` / `ETHUSDT-rev1-rng60` use
  direction `reversal_1m`, confirm `range_reversal_60m`, journal `poc_reversion_60m` (written as null);
  `XAUUSDT-rng60-rev1` uses direction `range_reversal_60m`, confirm `reversal_1m`, journal `depth_imbalance_1pct`
  (null). The three `poc_reversion_1h-1m` instances set no role key: direction `poc_reversion_1h` (z over 60 bars),
  hold one bar, half size when `events_z` > 2, `range_reversal_12m` journalled only. See "Strategy roles".
- `xauusd-bot` and `xauusd-bn-signal` are the same strategy on two signal feeds (cTrader and Binance prices).
- The execution account and each signal account are in the config files, not repeated here.
- Not deployed: the 5m, 15m, 30m and 1h configs and the Binance 1m/5m configs of the earlier timeframe experiment
  survive as test fixtures (`tests/fixtures/shipped/`) and, for 5m, 15m, 30m and 1h, as the legacy artifacts
  `poc_reversion_4h-5m`, `-15m`, `-30m`, `-1h` of `research/strategy_catalog/` (see "Timeframes").

What tells the instances apart in cTrader:

- **label** (`ProtoOANewOrderReq.label`, shown on the position as `tradeData.label`, and on its protective stop
  and closing orders) = instance name;
- **comment** = `<instance> <direction signal key> z=<z of the direction role> sig=<symbolId>-<slot end s>`, e.g.
  `eurusd-bot poc_reversion_1h z=-1.37 sig=1-1795176360` (exit orders on a netting account: `<instance> exit sig=...`);
- **clientOrderId** = `<instance>-<SYMBOL>-<slot start s>-E|X|O` (entry, exit, orphan close), e.g.
  `eurusd-bot-EURUSD-1795176300-E`.

Deals (`ProtoOADeal`) have no label; they belong to the position (`positionId`) and so to its label.
Closes (`ProtoOAClosePositionReq`) carry no label either: they name the instance's own position id.

Each instance reconciles, adopts, flattens (KILL, shutdown, kill switch, `autotrade flatten`) and counts
("unrealised (own positions)") only positions/orders with a label it owns. Positions without a label (manual
trades) are left alone by every instance unless `claim_unlabelled = true` on the default instance. Execution
reports are matched to the bot's state only by clientOrderId, orderId or positionId, never by label alone. A fill
of an own order that arrives after the bot gave up on it (for example CANCELLED then FILLED) is never ignored: the
bot resumes the entry if the symbol is idle, otherwise it closes the position at once (trade reason `late_fill`).
Every `sweep_interval_s` (default 300 s; 0 = off) the bot reconciles with the broker and closes or cancels any own
position or opening order it does not track (risk events `untracked_position`, `untracked_order`; DESIGN.md
section 3, "Late fills"). The execution account must be **hedging** (`autotrade probe`: `account type: HEDGED`);
on a netting account a non-default instance refuses to start (exit 2) unless `[instance] netted_sole = true`
asserts it has the account to itself.

The state dir holds `INSTANCE.json`; a run of another instance (or timeframe) on it is refused, and `run` holds
`state/<name>/instance.lock` (one process per instance).

### Start, stop and deploy

The admin page `/admin/instances` lists the instances with their unit state, PAUSE / KILL files and open positions,
and offers Pause / Resume, Start, Stop (with a stop mode), Flatten and Delete. `/admin/catalog` lists the strategy
artifacts and `/admin/deploy?strategy=<name>` deploys one (docs/STRATEGY_ARTIFACTS.md). Both call the root helper
`/usr/local/sbin/autotrade-ctl` (source `ops/autotrade_ctl.py`, run only through sudo, one outcome line per call,
audit log `/var/log/axioma/autotrade-ctl.log`). The instance name must equal the `[instance] name` of one
`config*.toml`; the helper never takes a path from the caller.

| action | what it does |
|---|---|
| `pause` / `resume` | writes / removes `state/<name>/PAUSE` (no new entries; open positions still exit on schedule) |
| `start` | `systemctl start` of a stopped unit. Refused without an installed unit, while another process holds the instance lock, and while `state/<name>/KILL` exists (the operator removes KILL; the helper never does). PAUSE is kept: a paused bot starts paused |
| `stop [--leave-orders \| --cancel-pending \| --close-positions]` | stops the unit. Default `--leave-orders`: the bot sends nothing to the broker (`STOP_MODE=leave`); `--cancel-pending` cancels its own resting orders; `--close-positions` also closes its positions. A mode needs a running process that has the stop-mode code (`state/<name>/CONTROL.json` pid = the unit's MainPID); an older process always cancels and, with `close_on_shutdown = true`, closes, so only that mode is allowed then |
| `flatten` | closes own positions and cancels own pending orders (running: a stop with `close` and a start; stopped: `autotrade --config <cfg> flatten`) |
| `delete-check` / `delete` | refused while the unit runs, while another process holds the lock, or while the broker shows own positions or pending orders (`autotrade open-count`). `delete` disables the unit and moves the unit file, config, state dir and log dir to `/root/axioma-archive/<name>-<UTC timestamp>/`; nothing is destroyed |
| `deploy <name>` | installs a staged config (`staging/<name>.toml`): structure check, `autotrade --config <copy> check`, writes `config.<name>.toml` and the unit from `deploy/ctrader-autotrade-template.service`, `daemon-reload`, `probe --require-symbols` (a failure rolls back), then `enable --now` |

From a shell, `systemctl start|stop|restart ctrader-autotrade-<name>` also works, but a plain `stop` then flattens
(`close_on_shutdown = true`) where the helper's default leaves positions in place.

## Strategy roles (optional `[strategy]` keys)

Which signal drives each role is configurable; with none of these keys set an instance is exactly the pre-roles
bot (the three `poc_reversion_1h-1m` instances set none; the four research-artifact instances set them, see
"Deployed instances"). Full contract, error texts, signal list and the measured input
differences: `docs/STRATEGY_ARTIFACTS.md` "Bot keys"; code `autotrade/roles.py`.

    [strategy]
    direction = "reversal_1m"         # signal key whose z drives entries (default: poc_reversion_<POC window>)
    confirm = "range_reversal_60m"    # default: range_reversal_<12 bars>
    confirm_mode = "sign"             # "off" | "sign" (default: from confirm_range)
    zwindow_bars = 60                 # rolling z of every role, min_periods = zwindow_bars // 4 (default: timeframe's)
    hold_bars = 15                    # time exit after 15 bars; same-side signal = rollover, opposite = flip (default 1)
    journal = ["poc_reversion_60m"]   # extra keys journalled per bar (signals.roles_json); unavailable ones as null
    size = "off"                      # "events_z" (default) | "off" | signal key (half size when its z > vol_shrink_z)
    filter = "vol_regime_shift"       # optional: no entry when its z > filter_z (default 2.0)
    stop_sigma = "parkinson"          # "realised" (default) | "parkinson" (1m: research sigma_bar of the bar high/low)
    entry_z = 2.5

Signal keys: the timeframe's own `poc_reversion_*` / `range_reversal_*`; on 1-minute instances the strategy-factory
keys `reversal_1m`, `momentum_15m`, `momentum_60m`, `range_reversal_60m`, `vol_regime_shift`, computed with
`research/strategy_factory/features.build` on the bot's own bars; the factory keys the bot cannot compute
(`poc_reversion_60m`, `depth_imbalance_1pct`, flow, premium, open interest, L1/L2, cross-venue) only in `journal`.
`autotrade check` prints the resolved roles. With hold_bars > 1 the scheduled exit is journalled (`position_exits`) and
a restart adopts the position with it. The three catalog strategies are rendered as test fixtures in
`tests/fixtures/strategy_*.toml`.

## Optional take-profit (`[strategy] take_profit_k`, off by default)

    [strategy]
    # take_profit_k = 2.0             # broker-side take-profit at 2 x the stop distance (absent or 0 = off)

Absent or `0` = off: the entry order, the journal and every exit are exactly as without the key (no deployed config
sets it). When set it must be a finite number from 0.5 to 10 (else `config error: strategy.take_profit_k must be ...`
at start-up). The entry order then also carries `relativeTakeProfit = max(round(take_profit_k x relativeStopLoss),
broker minimum)`, rounded up to whole price ticks like the stop; the broker minimum is the symbol's `tpDistance`
(read like `slDistance`; `autotrade probe` prints both). Exit orders never carry one. A position the broker closes by
itself is journalled with trade reason `broker_close` instead of `stop` while a take-profit is configured: the
execution event does not say whether the stop or the take-profit fired, so the bot does not guess; the transition
row (`closed by server (broker_close) order_type=... px=... entry=... gross=...`) keeps the evidence. Time exit,
rollover, flip, session close, kill switch, PAUSE / KILL files, lock, spread guard and the broker minimum stop distance
are unchanged; after a broker close the symbol is idle, so a later time exit or flip sends no second close. Dry run
simulates the take-profit on quotes like the stop. Not on the admin deploy form (hand-edited configs only).

## Control files (in the instance's state dir, `state/<name>/`)

- `state/KILL`: cancels own orders, flattens, exits the process (code 0). Checked every 5 s and at start-up
  (a file present at start flattens and exits at once). Written by the kill switch too. Remove
  the file before restarting or the bot stops again at once.
- `state/PAUSE`: no new entries (existing positions still exit on schedule). Delete to resume. Written by the
  kill switch when `profit_action = "pause"`.
- `state/STOP_MODE` (written by the admin helper `ops/autotrade_ctl.py` just before `systemctl stop`):
  how the next SIGTERM shuts down. `leave` = send nothing to the broker (resting orders and positions stay;
  positions keep their server-side stops), `cancel` = cancel own resting orders only, `close` = cancel and
  close (as KILL, without the KILL file). Without the file a SIGTERM cancels own resting orders and closes own
  positions when `close_on_shutdown = true` (unchanged). Read once and removed; removed at start too.
- `state/CONTROL.json`: written at start (`pid`, `stop_modes`). The helper honours a stop mode only when
  this pid is the unit's MainPID (the running process has the stop-mode code); otherwise it refuses
  `leave` / `cancel` rather than let a plain stop flatten.
- `state/kill_baseline.json`, `state/kill_status.json`: the kill switch's baseline and its latest numbers (mode 0600).
- `state/PARITY_OK`: demo with `source = "ctrader"` only. It lifts the approximate-bar block (see
  rollout step 4). Bars from a pull source are never approximate.
- `state/INSTANCE.json`, `state/instance.lock`: the owner record and the one-process lock of the instance.
- `state/token.json`: refreshed access token (mode 0600), only for an instance without `[execution]` whose `.env` has a
  `refresh_token`. With `[execution]` the token pair lives in the account store (see "`[execution]`").

## Data source

`[data] source` is one of `kql`, `questdb`, `auto`, `questdb_binance` (the pull sources: the bot fetches finished
10 s buckets at each slot close) or `ctrader` (the bot builds them from its own depth subscription). The code default
is `kql`; the deployed instances use `questdb` (cTrader signal) or `questdb_binance` (Binance signal), set by the
deploy page from the `[signal]` entries (`ops/deploy_catalog.py data_source`).

    [data]
    source = "questdb"    # "kql" | "questdb" | "auto" | "questdb_binance" | "ctrader"
    qdb_url = "http://127.0.0.1:9000"   # QuestDB HTTP endpoint (read-only queries)
    env_file = "../.env"  # kql / auto only: KUSTO_CLUSTER_URI, KUSTO_DATABASE, KUSTO_TABLE, AZURE_TENANT_ID/CLIENT_ID/CLIENT_SECRET
    grace_s = 2           # first fetch 2 s after each slot end            (code default 3)
    retry_s = 1           # retry while the store has not reached the slot end (2)
    retries = 4           #                                                 (3)
    deadline_s = 6        # then decide with what is there; < strategy grace_s + 10 (10)
    timeout_s = 5         # per query                                        (10)
    freshness_s = 5       # store behind by more than this -> "<prefix>_stale"  (15)
    gap_max_s = 30        # open-session hole in the POC window longer than this -> "<prefix>_gap"  (60)

The values shown are the 1-minute ones every deployed config sets; the parentheses are the code defaults (tuned for
5-minute slots). `config.validate` enforces `data.grace_s >= grace_s`, `data.grace_s < data.deadline_s`,
`data.deadline_s < grace_s + 10`, `grace_s + 10 < slot / 2`, `freshness_s < slot / 2` and `limit_ttl_s < 2 slots`.

The gate prefix is `qdb_` for `questdb`, `auto`, `questdb_binance` and any instance with a Binance signal, and `kql_`
otherwise: `<prefix>_error`, `<prefix>_stale`, `<prefix>_gap` (`autotrade/runner.py`, `data_tag`).

### `source = "kql"` (code default, not used by any deployed instance)

With `kql` the bot reads 10 s buckets for its account and symbols from the Fabric KQL table `dom_ctrader.agg_dom`,
which the `ctrader-collector@<broker>-<account>-<SYMBOL>` units filled. It subscribes to spots only (for orders,
spreads and the stale guard), never depth. Kusto receives no new rows since the cTrader collectors moved to the
bus and QuestDB (docs/SYSTEM_MAP.md; unverified here, check with `autotrade --config <cfg> kql-check`), so a `kql`
instance would see stale data.

- **Start-up.** One query fetches the whole history window (`history_bars` x slot + the VAP window; 3 h at 1m,
  16.5 h at 5m, see "Timeframes"), the bars are exact, and the bot can trade at the next slot close. There is no
  approximate period and no tick fill.
- **Each slot.** The bot queries `data.grace_s` after the slot end, retrying until the data reaches the slot end
  (normally the first attempt does).
- **Data gate.** A bar is not tradable when the fetch failed (`kql_error`), the store lags more than `freshness_s`
  (`kql_stale`), or the VAP window has a hole of more than `gap_max_s` while the market was open (`kql_gap`). The
  gold break and weekends do not count. A stream that started less than one VAP window ago is still a hole. Such a
  bar opens nothing and rolls nothing over, and an open position is time-exited as usual. Flattening
  (KILL, session close, disconnect) and the server-side stop do not depend on the data source.
- **Logging.** `signals.reason` holds the gate. Each change of gate is a `data_gate` risk event, and each
  slot without any data is a `<prefix>_error` risk event. Once the store catches up, the affected bars are rebuilt.

Prerequisites: the signal account must have running collector units for its symbols
(`systemctl status 'ctrader-collector@*'`); for `kql` and `auto` the Kusto keys must be in `env_file`.

DESIGN.md section 4 has the details.

### `source = "questdb_binance"` (Binance signal data)

The deployed Binance-signal instances (`btcusd-bot`, `ethusd-bot`, `xauusd-bn-signal`) name the Binance symbol in a
`[signal]` entry (below); `data.source` is then `questdb_binance` and everything on this page about buckets, gates
and the spread guard applies. The older `[data] binance_symbol(s)` form is still accepted when there is no `[signal]`
table (the two cannot be combined):

    symbols = ["BTCUSD"]             # with binance_symbol: exactly one cTrader symbol, the one the Binance symbol stands for
    [data]
    source = "questdb_binance"
    binance_symbol = "BTCUSDT"       # rows of bn_book_ticker (binance-collector@BTCUSDT) in local QuestDB
    qdb_url = "http://127.0.0.1:9000"

Several symbols, each signal from its own Binance symbol (`binance_symbol` and `binance_symbols` are
mutually exclusive; every entry of `symbols` needs a `binance_symbols` entry and no other keys are allowed;
Binance symbols match `^[A-Z0-9]{2,20}$`):

    symbols = ["BTCUSD", "ETHUSD"]
    [data]
    source = "questdb_binance"
    binance_symbols = { BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT" }

Each traded symbol then gets its own query set (run in parallel worker threads) and its own watermark, so the
freshness and gap gates apply per symbol. Add an `aliases` entry for every extra cTrader symbol and raise
`max_positions` / `max_trades_day` to the number of symbols.

`autotrade/qdb_binance_source.py` builds the same 10 s buckets the KQL path delivers, from Binance's
top-of-book updates. The slot timer, retries, deadline, repair and gates work as with `kql`. The gates are
named `qdb_error`, `qdb_stale` and `qdb_gap`. Its spot clock plays no part in completeness (the quiet-market rule is
off).

| Bucket field | from `bn_book_ticker` (per 10 s bin of `ts` = Binance transaction time) |
|---|---|
| `best_bid`, `best_ask` | `bid_px`, `ask_px` of the bin's last row (greatest `update_id`), × 100000 as integers |
| `events` | number of rows in the bin (top-of-book updates) |
| `source` | `"bn"` (exact: counts as live, `approx_share` 0) |
| watermark | newest `ts` of the symbol |

- **Queries.** QuestDB groups the bins itself with `count()` and `max(update_id)` joined back to that row. The
  result is exact, and the raw table (about 700 rows/s for BTCUSDT) never crosses the wire. The warm-up runs
  one query per hour of history (3 h at 1m means 3 queries, 16.5 h at 5m means 17). A slot fetch covers about 10 minutes of buckets
  and takes 0.3–0.6 s.
- **History start.** The bot asks QuestDB for the oldest row of the symbol (the collector start, later the
  47 h TTL horizon). Bars whose VAP window (60 min at 1m, 240 min at 5m) reaches before that row get a NaN POC, so no `z_poc` is
  computed from a truncated window.
- **Spread guard.** The guard compares the live cTrader spread with the median of the **cTrader quotes'**
  per-slot spread medians over the last z-window of slots (60 at 1m, 48 at 5m; `autotrade/venue_spread.py`). The Binance bars' spread is
  about 0.02 bp against about 0.85 bp on cTrader, so a guard based on the bars would block every entry. The
  stop distance and the shadows already use the cTrader quote. Volatility (`realised_vol_pct`) is relative, so
  the Binance value applies to the cTrader price.

### `[signal]`: signal data independent of the execution account

Data collection is independent of execution. `symbols` are the cTrader symbols the instance **trades**: they are
resolved by name on the execution account's broker (`[execution] account`), and orders, quotes, stops and P&L always go there. The optional
`[signal]` table says where each traded symbol's signal bars come from, one entry per entry of `symbols`:

    symbols = ["BTCUSD", "XAUUSD"]
    [data]
    source = "questdb"                 # the store read for venue = "ctrader" entries: "kql", "questdb" or "auto"
    [signal]
    BTCUSD = { venue = "binance", symbol = "BTCUSDT" }                       # bn_book_ticker in local QuestDB
    XAUUSD = { venue = "ctrader", account = "12345678", symbol_id = 41 }     # a collected cTrader account (digits)

A deployed instance has one traded symbol, so one entry (see "Deployed instances"). The example mixes both venues
only to show the syntax; with a `ctrader` entry present, `data.source` must be `kql`, `questdb` or `auto`, and a
table with only Binance entries needs `questdb_binance` (`config._validate_signal`).

- `venue = "binance"`: `symbol` is the Binance USD-M symbol (`^[A-Z0-9]{2,20}$`). With only Binance entries
  `data.source` must be `"questdb_binance"`.
- `venue = "ctrader"`: `account` (digits) and `symbol_id` (positive integer) are the **collection** account and
  the symbol's id on that account. They are explicit config and never read from `.env`, so the collected account
  may differ from the trading account. The bars are rewritten to the traded symbolId, so the strategy sees the
  traded symbol. The entries of one account share one query.
- Validation: every traded symbol needs an entry, no extra entries, no unknown keys, `venue` is `"binance"` or
  `"ctrader"`; `[signal]` cannot be combined with `data.binance_symbol(s)` or `data.shadow`.
- Without a `[signal]` table the signal account is the execution account (or the `.env` account without
  `[execution]`) and the symbol ids are the traded ones (no deployed config is without one).
- The log prints `trade <exec account> <symbol>, signal <venue/account> <symbol>` at each warm-up. The day report
  and index carry `data_symbols` and `signal_accounts` (collection account, or `"binance"`, per symbol).
- `data-check` reads each Binance symbol (one block per symbol) and, for `ctrader` entries, the collected
  account's `ct_depth` rows in QuestDB. `--compare-kql` is not available with `[signal]`.
- Spread guard: symbols with a Binance signal use the cTrader quotes' own spread history (as `questdb_binance`);
  symbols with a cTrader signal use their bars' spread as before.

### `[execution]`: the execution account from the account store

    [execution]
    account = "48664595"                 # ctidTraderAccountId; digits
    # token_dir = "/etc/axioma/tokens"   # default; the file is <token_dir>/accounts/<account>.json

- With the table, the account id and the token pair come from the per-account token file written by the admin app
  (fields accessToken, refreshToken, expiresIn, obtained_at_epoch, account_id, is_live, ...). `clientID` and
  `clientSecret` (the application's credentials) still come from `.env`; `.env`'s account id and tokens are not
  used, so `.env` needs only `clientID`, `clientSecret` (and `KUSTO_*` / `AZURE_*` for a `kql` data source) and its
  `access_token`, `refresh_token`, `access_token_expires_in`, `obtained_at_epoch`, `ctidTradeAccountId` lines can be
  deleted. Every deployed config has the table; without it the bot reads the token pair and account id from `.env`.
- **Live accounts are refused** (`is_live: true` in the file): the bot is demo-only. The handshake refuses an
  account listed with `isLive == true` (`autotrade/session.py`, `_handshake_once`), `DemoBroker` refuses every send
  unless `verified_demo` (`autotrade/execution.py`), and `config.load` refuses any host but `demo.ctraderapi.com`.
  The host is therefore always the demo host.
- Tokens: every handshake re-reads the account file, so a pair rotated by the daily refresh
  (`token-refresh-accounts.timer`, `admin_app/account_tokens.py`) is used at the next connect. When the broker
  rejects the token, the bot takes the file's flock (`<id>.json.lock`, non-blocking retries for up to 60 s),
  re-reads the file and: uses a pair that changed since it loaded it (no refresh call); otherwise refreshes over
  its connection (`ProtoOARefreshTokenReq`) and writes the new pair back atomically (temp file, fsync, rename,
  `<id>.json.prev`, mode 0600, owner kept). It never writes `.env`, `state/token.json` or another account's
  file; when another account file holds the same refresh token (one OAuth login for several accounts) it does
  not refresh at all and enters SAFE (run `python -m token_refresh --accounts --force`).
- The unit needs write access to `/etc/axioma/tokens/accounts` for that write-back
  (`deploy/ctrader-autotrade-template.service`).

### `source = "questdb"` / `"auto"` and `shadow = "questdb"` (P6)

    [data]
    source = "questdb"         # or "auto" (ct_depth, KQL for what QuestDB no longer holds) or "kql" (the code default)
    qdb_url = "http://127.0.0.1:9000"
    # shadow = "questdb"       # with source = "kql" only: also read ct_depth each slot and journal the parity

`autotrade/qdb_source.py` builds the KQL path's 10 s buckets from local QuestDB `ct_depth` (partitioned by hour, TTL 47 h,
deduplicated), which the cTrader collectors fill over the bus and the dataplane writer. The rule is the same as `kql`: per bin, the book of the row with the greatest `(ts, event_seq)` and
the row count. The gates are named `qdb_error`, `qdb_stale` and `qdb_gap`. DESIGN.md section 4 has the details.

- **`questdb`** (used by `xauusd-bot`, `eurusd-bot`, `gbpusd-bot`, `us500-bot`): `ct_depth` only. QuestDB keeps about
  47 h, so a warm-up over 46 h (`qdb_source.RETENTION_H`) is refused at start-up (the longest, 1h bars, needs 34 h and
  fits). Bars whose VAP window reaches before QuestDB's oldest row get a NaN POC.
- **`auto`**: QuestDB for every slot. KQL only for the warm-up before QuestDB's oldest row (a warm-up longer than
  QuestDB holds), and as a per-stream fallback when QuestDB errors, lags more than
  `freshness_s` or has a gap that KQL fills. A switch is a `data_source` risk event (`qdb -> kql (qdb_stale)`,
  then `kql -> qdb`). Both stores down: `qdb_error`.
- **`shadow = "questdb"`** (with `kql`): after each slot's decisions the bot reads the same window from `ct_depth`
  and writes one row per symbol to the journal table `data_parity` (status `equal` / `differ` / `empty` /
  `error`, counts, watermarks, examples). It never changes a decision.
- **`qdb-check`** (read-only): `autotrade --config config.xauusd-bot.toml qdb-check --verify --against-kql --hours 1
  --symbol-ids 41`. It prints the QuestDB buckets, lag and gaps, then `--verify` (QuestDB SQL vs the Python
  reference on raw rows) and `--against-kql` (bucket by bucket against the KQL query, from QuestDB's first whole
  bucket to where both stores are complete). Exit code 0 = no difference. Event-count-only differences are
  checked against Kusto duplicate rows (Kusto is at-least-once, `ct_depth` deduplicates). Kusto receives no new rows
  (docs/SYSTEM_MAP.md), so `--against-kql` can only compare a window from before it stopped (unverified: run it
  and read the lag it prints).

Parity in the shadow journal (each row covers the slot's fetch window, about the last two slots, so the sums count
most buckets twice):

    .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); [print(r) for r in c.execute('SELECT symbol_id, status, count(*), sum(n_equal), sum(n_differ), sum(n_price_differ), sum(n_only_primary), sum(n_only_shadow) FROM data_parity GROUP BY symbol_id, status')]" state/<name>

## Kill switch and daily reset

Settings in `config.<name>.toml` (amounts in the account currency, positive numbers). The code default is
`enabled = false`; every deployed config sets the values below except `daily_max_loss`, which is 0 there (and the
daily loss limits `daily_loss_pct` / `daily_loss_bps` of `[risk]` are 0 = off too):

    [kill]
    enabled = true
    max_loss = 500            # cumulative P&L since the baseline <= -500: flatten, write state/KILL, stop
    profit_target = 1000      # cumulative P&L since the baseline >= 1000: profit_action; 0 = off
    profit_action = "kill"    # "kill" (as max_loss) or "pause" (write state/PAUSE: no new entries, exits continue)
    daily_max_loss = 200      # (code default 200; deployed 0) P&L since the last daily reset <= -200: flatten, no entries until the next reset; 0 = off
    check_interval_s = 5
    # since = "2026-11-20T05:00:00Z"   # optional; overrides the baseline file

    [risk]
    daily_reset = "00:00"     # HH:MM local time in daily_reset_tz
    daily_reset_tz = "UTC"    # IANA name, e.g. "America/New_York" with "17:00" for the forex day

What it does. Every `check_interval_s` the bot adds the realised P&L (closed trades of this account and run
mode since the baseline, net of commission and swap) and the unrealised P&L of its own open positions (DEMO: the
server's `netUnrealizedPnL`, falling back to the touch mark; DRY_RUN: the touch mark; unknown, so realised-only,
if a symbol's quote asset is not the deposit asset, with a one-off warning). On a breach it logs a WARNING, writes
a `risk_events` row (`kill_max_loss`, `kill_profit_target`, `daily_max_loss`) with the numbers, then:

- `max_loss`, or `profit_target` with `profit_action = "kill"`: cancels orders, closes positions, writes
  `state/KILL` and exits with code 0 (systemd's `Restart=on-failure` leaves it stopped).
- `profit_target` with `"pause"`: writes `state/PAUSE`; exits still run.
- `daily_max_loss`: closes positions and blocks entries until the next daily reset; no `KILL` file. It is
  derived from the journal, so a restart on the same day restores it. The day's unrealised P&L is the whole
  current unrealised, including a position opened before the reset.

The baseline is `state/kill_baseline.json`, created the first time the bot runs with `kill.enabled` (a new
one when the account id changes). The cumulative limits survive restarts because they are recomputed from the
journal, so deleting `KILL` is not enough: re-arm with

    rm state/<name>/KILL && .venv/bin/autotrade --config config.<name>.toml kill-reset
    # then Start on /admin/instances (or systemctl start ctrader-autotrade-<name>)

(`kill-reset` also needs `rm state/<name>/PAUSE` after a profit pause; it removes neither file.) `kill.since` in
the config overrides the file, so remove it if you want `kill-reset` to take effect. `autotrade report` has a
"Kill switch" section: baseline, realised and unrealised P&L against the limits, today's P&L and the next reset.

Daily reset. Every daily quantity uses `daily_reset` in `daily_reset_tz`: the daily loss latch
(`daily_loss_pct` / `daily_loss_bps`), `daily_max_loss`, `trades_today` / `max_trades_day`, `pnl_today_*` and
its start-of-day balance. The reset is wall-clock time in that zone, so a DST change moves it in UTC (that day
is 23 or 25 hours long). A bad time or zone is a config error at start-up. Settings are read at start: restart
the service to apply a change.

## Where things live

- `state/<name>/autotrade.db` (`state_dir` of the config; `state/autotrade.db` only for the default instance): the
  SQLite journal (WAL) and the warm-up store. Tables: `runs`, `buckets`, `bars`, `signals`, `orders`, `fills`, `trades`,
  `risk_events`, `transitions`, `schema_version`, `data_parity` (schema 3), plus `position_exits` and the extra
  `signals` columns `z_dir`, `z_confirm`, `roles_json` for an instance with role keys or `hold_bars` > 1 (schema 4,
  `Journal.enable_roles`). `buckets` holds the 10 s buckets the bot built or fetched, written at every slot close and
  kept for two days (`KEEP_BUCKETS_MS`); only `source = "ctrader"` reloads them at start-up, every pull source refetches its history
  window instead (see "Data source").
- `logs/<name>/autotrade.jsonl`: JSON lines (events, signals, orders, plus the log output); rotated at 5 MB x 5.
  Stdout carries the same log, concise. Secrets are never written.
- Shutdown (SIGTERM/SIGINT, or `--hours`): stops new entries, cancels own resting orders, flattens
  (demo: if `close_on_shutdown`; dry-run always), flushes the journal and exits within ~25 s.

## What the report means

`autotrade report` prints plain-text sections for ONE instance (`--config config.<name>.toml report`): its
own journal, so its own signals, orders and trades. The header names the instance, its timeframe, strategy and
labels, and repeats that the expected P&L is negative (research taker net: -0.31 bp/trade at 5m, -0.84 at 1m).
The research numbers are the holdout references of `report.REFS`, keyed by timeframe only: DESIGN.md (5m) and
docs/findings-1m-screen.md (1m: IC +0.138, taker gross -0.16 / net -0.84 bp, IC per 1 h block, no maker
reference); 15m, 30m and 1h have none. The 1m reference is that of `poc_reversion_1h`, so for the four 1m instances
with role keys (a different strategy) it is not their research expectation. The text below describes 5m.

- **Forward IC**: rank IC per 4 h block of `sig_poc` (= -poc_dist_240) against the next 5 minute log mid
  return, pooled over symbols, with the same statistic as `research/pipeline/screen.py`
  (`block_ics` / `summarise_ics`). Research holdout: +0.16. This is the main test of the signal.
- **Taker shadow**: for every bar with |z_poc| > entry_z, enter at the touch at t and leave at the
  touch at t+1. `net` is that touch-to-touch result; `gross` is the mid-to-mid return of the same
  side. Research: +0.39 gross, -0.31 net (bp per trade). Per-trade sd is 10-14 bp, so thousands of
  trades are needed to resolve 0.4 bp: read it as a sanity check on spreads and costs, not a verdict.
- **Maker sim**: a limit at our side of the touch at t is counted filled if a later quote within
  `limit_ttl_s` crosses it (cTrader semantics: a buy fills when the ask reaches it). Reports the fill
  rate, pnl per fill (limit to the exit touch) and adverse selection (side-signed mid return of
  filled minus unfilled signals; negative means fills happen before price moves against us).
  Research: fill ~82%, about -2 bp per fill.
- **Trades**: closed trades by run mode (`dry_run` = simulator, `demo` = real demo orders): mean
  price-based bp, net account-currency pnl, the share closed by the protective stop, exit reasons.
  Dry-run money is an approximation (USD-quoted, zero commission).
- **Risk events**: counts by kind (entry_blocked, order_reject, disconnected, flatten, kill, data_gate,
  kql_error / qdb_error, ...).
- **Kill switch**: baseline, realised and unrealised P&L against `max_loss` / `profit_target`, today's P&L against
  `daily_max_loss`, the next daily reset and whether KILL / PAUSE exist. Unrealised comes from the running bot's
  `state/<name>/kill_status.json` (n/a when it is not running).

## Daily trades report

`autotrade --config config.<name>.toml trades-report ...` turns ONE instance's journal into one report per UTC day
(`autotrade/daily.py`), for the web page `/analytics/` (login-gated, `webapp/trade_reports.py`). It reads the
journal read-only and writes only into `--out-dir` (default `reports/<instance name>/` here; the web app reads
`ANALYTICS_DIR`, default the same `reports/`):

    reports/<name>/2026-11-19.json   one day (schema_version 1, below)
    reports/<name>/index.json        instance meta + research expectation + kill switch + one headline row per day
    reports/<name>/latest.json       copy of the newest COMPLETED day

Files are written to a temp file and renamed (atomic, idempotent: re-running a day replaces it), mode 0644,
directories 0755, so the web user can read them. The `reports/` content is data, not code.

Day selection: `--date D` (any UTC day), `--last-day` (yesterday, what cron runs), `--today` (the day so far,
`meta.partial = true`; replaced by the full file at the next `--last-day`), `--backfill` (every UTC day up to
yesterday on which a run was active or a trade closed). A day is reported when a run overlapped it or it had
trades; `--date` / `--last-day` also write a zero-trade report for a day on which the bot did not run, as long as it is
not before the instance's first run (so cron leaves no holes); nothing is written before the first run.

Rules: only trades of runs with mode DEMO count (dry_run trades are only counted in
`summary.excluded_dry_run_trades`); a trade belongs to the UTC day of its `exit_ms` (a trade opened before midnight
shows on the next day); win = net P&L > 0 (else bp); bp = `pnl_bps_price`, falling back to `pnl_bps_mid`;
the money columns (`pnl_net`, `gross`, `commission`, `swap`) are already scaled by `10**money_digits` when the bot
journals a trade, so they are shown as stored and `money_digits` is only listed; volumes are broker units (1/100 of
a unit); size = "half" when a trade's volume is below the largest volume ever traded on that symbol.

Day file (`schema_version` 1; `null` = not available; floats rounded to 6 digits):

| key | content |
|---|---|
| `meta` | `instance`, `timeframe`, `strategy`, `labels`, `date`, `day_start`, `day_end`, `generated_at`, `partial`, `as_of`, `runs` {`count`, `modes`, `restarts`, `started_in_day`}, `journal` (file name only), `note` |
| `summary` | `trades`, `excluded_dry_run_trades`, `wins`, `losses`, `flat`, `win_rate`, `net`, `gross`, `commission`, `swap`, `net_missing`, `avg_bp_price`, `median_bp_price`, `avg_bp_mid`, `median_bp_mid`, `t_stat_bp` (null below 3 trades), `avg_win`, `avg_loss`, `profit_factor` (null without losses), `best_trade`, `worst_trade`, `max_drawdown` (of cumulative net within the day), `avg_hold_s`, `max_hold_s`, `volume`, `stop_share`, `money_digits` |
| `breakdown` | `by_symbol`, `by_side`, `by_exit_reason` (as stored), `by_hour_utc` (exit hour), `by_abs_z` (entry \|z_poc\|: `<1`, `1-1.5`, `1.5-2`, `>2`, `unlinked` = no signal row), `by_size` (`full`/`half`); each group: `trades`, `wins`, `win_rate`, `net`, `avg_bp`, `volume` |
| `execution_quality` | `slippage_bp` {`n`, `mean`, `median`: realised bp minus the signal's simulated `taker_pnl_bps`}, `avg_adverse_bp`, `avg_markout_bp`, `avg_spread_entry_bp` (signals.spread / entry price), `orders`, `order_status`, `rejects_or_errors`, `error_codes` |
| `funnel` | `entry_z`, `signal_rows`, `above_entry_z`, `entered`, `rollover`, `gated` + `gated_reasons` (`approx`, `kql_*`, `qdb_*`, risk reasons, `busy:*`), `none` |
| `cumulative` | since the first demo trade up to the end of this day: `since`, `trades`, `wins`, `win_rate`, `net`, `avg_bp`, `research_taker_net_bp` (`report.REFS`: -0.31 at 5m, -0.84 at 1m; DESIGN.md section 1 / docs/findings-1m-screen.md), `vs_research_bp` |
| `research_expectation` | `taker_net_bp_per_trade`, `taker_gross_bp_per_trade`, `source` |
| `kill_switch` | as of generation, the numbers of the `report` "Kill switch" section: `cumulative`, `max_loss`, `distance_to_max_loss`, `today`, `daily_max_loss`, `distance_to_daily_limit`, `realised`, `unrealised` (+ note when the bot is not running), files; only attached to reports of the last two days, else `{"available": false}` |
| `trades` | up to 500 rows: `entry`, `exit`, `symbol`, `side`, `volume`, `entry_price`, `exit_price`, `reason`, `bp`, `net`, `z_poc`, `hold_s`, `size`; `trades_total`, `trades_truncated` |
| `risk_events` | per kind: `count` and the last 5 `{ts, detail}` (detail trimmed to 200 characters, secrets and absolute paths blanked) |

`index.json`: `schema_version`, `instance`, `timeframe`, `strategy`, `labels`, `generated_at`, `research_taker_net_bp`,
`first_day`, `latest`, `kill_switch`, and `days`: one row per day file (`date`, `partial`, `trades`, `wins`, `losses`,
`win_rate`, `net`, `avg_bp`, `cum_net`, `cum_trades`, `cum_win_rate`, `cum_avg_bp`, `runs`, `restarts`).

Cron (`deploy/axioma-trades-report.cron`, installed at `/etc/cron.d/axioma-trades-report`; logs rotated by
`deploy/axioma-trades-report.logrotate`): one job per instance at 00:20 UTC, as root (the state dirs are root-owned),
`flock -n` per instance, `.venv/bin/autotrade --config <cfg> trades-report --last-day`. **The installed file and the
repository file currently hold the header and environment lines only, no job line, so no instance gets a daily
report from cron** (`ls reports/` shows only the directories of instances that were deleted). Verify with
`grep -v '^#' /etc/cron.d/axioma-trades-report`. The deploy flow does not add a line; adding one is a manual step
(new `/etc/cron.d` jobs that use broker credentials need the owner to install them).

Generate a report by hand (safe to repeat, every day file is replaced):

    cd /root/axioma-analytics/ctrader_autotrade
    .venv/bin/autotrade --config config.btcusd-bot.toml trades-report --backfill
    .venv/bin/autotrade --config config.btcusd-bot.toml trades-report --today     # today so far (partial)
    .venv/bin/autotrade --config config.btcusd-bot.toml trades-report --last-day --stdout   # text, writes nothing

## Deployment

One systemd unit per instance, `ctrader-autotrade-<name>`, written by the deploy helper from
`deploy/ctrader-autotrade-template.service` (at the repository root; never install it by hand). A unit:

- runs `autotrade --config <ct_dir>/config.<name>.toml run --mode demo --exec taker` as root from `ctrader_autotrade/`;
- creates `state/<name>` and `logs/<name>` in an `ExecStartPre` and may write only those two directories and
  `/etc/axioma/tokens/accounts` (the write-back of a refreshed token pair), `ProtectSystem=strict`;
- reads QuestDB over HTTP on 127.0.0.1:9000 and, for a KQL read, `[data] env_file`, so it needs no `EnvironmentFile`;
- restarts after a crash or lost connection (`Restart=on-failure`, `RestartSec=15`), but not after a clean stop, the
  KILL file (exit 0), a refusal (exit 2) or SAFE mode (exit 3); `MemoryMax=512M`, `CPUQuota=50%`, `Nice=10`,
  `TimeoutStopSec=45`, because this host serves the production webapp.

A change takes effect in production only after it is merged into `main` and the unit is restarted; the units point at
the main checkout, never at a worktree. Restart an instance only when it is flat (see the check below), or use the
admin page's Stop with its default `leave` mode and Start.

`deploy/ctrader-autotrade.service` (here) is the unit of the default instance `ax5m`, which no longer exists
(`config.toml` is gone). The units `deploy/ctrader-autotrade-{1m,1m-bn,5m-bn,15m,30m,1h}.service` at the repository
root belong to the retired timeframe instances and are not installed. `systemctl list-units 'ctrader-autotrade*'`
shows what is installed; `/status` lists the units by the prefix `ctrader-autotrade`.

**Flat check before a restart.** The journal's last transition per symbol must be `IDLE` (or `CLOSED`):

    cd /root/axioma-analytics/ctrader_autotrade
    flat() { .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); print(sys.argv[1], c.execute('SELECT symbol_id, to_state FROM transitions WHERE id IN (SELECT max(id) FROM transitions GROUP BY symbol_id)').fetchall())" "$1"; }
    flat state/btcusd-bot; flat state/xauusd-bot

Do it right after a slot close that made no entry. With role keys and `hold_bars` 15 a position can be open for 15
bars; a restart adopts it with its journalled exit time (`position_exits`).

### Changing an instance's data source

Settings are read at start, so a change to `[data]` (or any key) is: edit `config.<name>.toml`, `autotrade --config
config.<name>.toml check`, then restart when flat. Move between stores one instance at a time:

- `kql` -> `auto` -> `questdb`: `auto` serves every slot from QuestDB and uses KQL only for the warm-up before
  QuestDB's oldest row and as a per-stream fallback (`data_source` risk events). `questdb` has no KQL fallback: a
  stale or failing stream gates the slot (`qdb_stale`, `qdb_error`), and bars whose VAP window reaches before
  QuestDB's oldest row get a NaN POC.
- Watch after a restart: `journalctl -u ctrader-autotrade-<name> -n 40 --no-pager | grep -E "warm-up|data source|data gate"`
  and the journal's `risk_events` of kind `data_source`, `data_gate`, `qdb_error`.
- Rollback: restore the previous `source`, restart when flat. A `shadow = "questdb"` (with `source = "kql"` only)
  writes `data_parity` rows and never changes a decision.

## Timeframes

The bot supports five bar timeframes (`autotrade/timeframe.py`, mirrors of `research/pipeline/timeframe.py` and
`webapp/export_flat.TIMEFRAMES`; `tests/test_timeframe.py` pins the equality). Seven deployed instances use 1m; the
others exist as legacy strategy artifacts (`poc_reversion_4h-5m`, `-15m`, `-30m`, `-1h`; docs/STRATEGY_ARTIFACTS.md)
that the deploy page can still create.

| | 1m | 5m | 15m | 30m | 1h |
|---|---|---|---|---|---|
| POC (VAP) window | 60 min | 240 min | 240 min | 240 min | 240 min |
| z-window (min_periods) | 60 (15) | 48 (12) | 16 (4) | 12 (3) | 12 (3) |
| `history_bars` (`BotTimeframe`) | 120 | 150 | 48 | 36 | 30 |
| warm-up fetch (`history_bars` x slot + VAP window) | 3 h | 16.5 h | 16 h | 22 h | 34 h |
| traded signal (default) | `poc_reversion_1h` | `poc_reversion_4h` | `poc_reversion_4h` | `poc_reversion_4h` | `poc_reversion_4h` |
| journalled range signal (default) | `range_reversal_12m` | `range_reversal_1h` | `range_reversal_3h` | `range_reversal_6h` | `range_reversal_12h` |
| legacy artifact `max_trades_day` per symbol | 500 | 100 | 100 | 50 | 25 |
| legacy artifact `[data] timeout_s` | 5 | 10 | 10 | 15 | 20 |

The warm-up fetch is `max(warmup_hours, roles.history_bars x slot + VAP window)` (`Bot.warmup_hours`): for an instance
with role keys `history_bars` can be larger than the timeframe's (`roles.history_bars`; the three research artifacts
need 120 bars at 1m, so 3 h; `vol_regime_shift` would need 301 bars, 6 h). `history_bars` is the longest feature window in bars (z-window,
with the 12-bar range/vol windows below it) plus margin for weekend / gold-break bars the z skips; the warm-up adds the
VAP window every bar needs behind it. The history query returns at most 34 h x 360 buckets per symbol, far below
Kusto's 500k-row limit. With `source = "questdb"` a warm-up over 46 h is refused at start-up.

To add another timeframe: add its research preset (`research/pipeline/timeframe.py`, hypotheses, `export_flat`), a
`BotTimeframe` in `autotrade/timeframe.py` (size `history_bars` as above), a `REFS` entry in `autotrade/report.py`, and
extend `tests/test_timeframes_15m_30m_1h.py`; the deploy page needs a strategy artifact for it.

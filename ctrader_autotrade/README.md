# ctrader_autotrade

Demo-account cTrader autotrader for the `poc_reversion_4h` hypothesis, a forward test of the
research signal (expected P&L is negative). Design and decisions: [DESIGN.md](DESIGN.md).

Status: built and running on the demo account as the `ctrader-autotrade` systemd unit (see
Deployment). Its bars come from the Fabric KQL table `dom_ctrader.agg_dom` by default (see Data source).

The same code runs as several **instances** (see "Instances" below): `ax5m`, the original 5-minute bot
(`config.toml`), and `ax1m`, the 1-minute screen's `poc_reversion_1h` (`config.1m.toml`, unit
`deploy/ctrader-autotrade-1m.service` at the repo root). Each has its own state, journal, logs, kill switch
and order label on the same demo account.

## Setup

    python3 -m venv .venv
    .venv/bin/pip install -r requirements.txt
    echo /root/data-mining-project/src > .venv/lib/python3*/site-packages/ctrader_open_api_src.pth
    .venv/bin/pip install -e .
    cp .env.example .env   # fill in credentials (never committed)

`ctrader_open_api` comes from `/root/data-mining-project/src` via a .pth file, because installing
that whole project would pull the Azure/pyodbc dependencies. `requirements.txt` includes
`azure-identity` and `azure-kusto-data` for the KQL data source; they are imported only when
`[data] source = "kql"`. Non-secret settings live in `config.toml`.

## Tests

    .venv/bin/pytest -q

The end-to-end tests (`tests/test_e2e.py`) drive the whole bot through a fake transport on a
test clock; nothing connects to cTrader in the test suite.

## Usage

Global options go before the subcommand: `autotrade [--env PATH] [--config PATH] [-v] <command>`.
Run from this directory (`state/` and `logs/` are relative to it, see `config.toml`).

| Command | What it does |
|---|---|
| `autotrade probe` | Connects to the demo host, handshakes and prints (never any secret) the instance, the account id, isLive, broker, account type (HEDGED = hedging / NETTED = netting, with what it means for two instances), leverage, money digits, balance, each resolved symbol (digits, lot/min/step/max volume, slDistance and distanceSetIn, schedule summary, timezone), the open positions/orders with their label and owner (this instance / other), the account's orders of the last 24 h by label, and one spot per symbol with its spread and the notional/margin of one and of two instances' orders. Read-only requests only (Reconcile, OrderList); subscribes spots, never depth. Places no orders. Disconnects. |
| `autotrade check` | Loads and validates the config with the bot's loader (including the `[execution]` account file) and prints instance, symbols, execution account, data source and the signal per symbol. Connects to nothing, writes nothing. The admin deploy helper runs it on every staged config. |
| `autotrade probe --require-symbols` | As `probe`, but exits 1 unless every `symbols` entry resolves on the account (the deploy helper's check before it starts a new instance). |
| `autotrade run --mode dry-run` | Full bot with the simulated broker: nothing is ever sent to the order API. Journals bars, signals, shadows and simulated trades. |
| `autotrade run --mode demo [--exec taker\|maker]` | Same, with real orders on the demo account (taker by default, as in DESIGN.md). Refuses to start trading unless the session is a verified demo account. |
| `autotrade run ... --hours N` | Stop after N hours (flattens, flushes, exits 0). For bounded test runs. |
| `autotrade flatten` | Connects (demo), cancels the instance's own resting orders and closes its own positions (label = instance name; for `ax5m` also its pre-instance label `axq-poc4h-v1`). Other instances' and foreign orders and positions are never touched. |
| `autotrade open-count` | Read-only: connects (demo), one `ProtoOAReconcileReq`, prints `{"orders": M, "positions": N}` for the instance's own labels (a position's server-side stop is not counted as an order). Nothing is sent otherwise and nothing is journalled. Used by the admin helper before a delete. |
| `autotrade parity` | P4 drift check: runs the research feature code over the bot's own `bars` table and compares with the features journalled in `signals`. |
| `autotrade report [--since-hours N]` | Forward-test report from the journal (see below), including the kill-switch numbers. |
| `autotrade trades-report (--date YYYY-MM-DD \| --last-day \| --backfill \| --today) [--out-dir DIR] [--stdout]` | Daily executed-trades report of this instance, one JSON file per UTC day (see "Daily trades report"). Reads the journal read-only. `--stdout` prints a text rendering and writes nothing. |
| `autotrade kill-reset` | Re-arms the P&L kill switch: writes a new baseline at now. Does not remove `state/KILL` or `state/PAUSE` (it prints the command). |
| `autotrade --config config.5m-bn.toml data-check [--minutes 30] [--verify [--verify-minutes 5]] [--compare-kql HOURS --kql-symbol-id 10026]` | Read-only check of the `questdb_binance` source (with `source = "kql"` it runs `kql-check`). Times the slot-close fetch three times and prints the last N minutes' buckets, events, watermark lag and gaps, the oldest Binance row in QuestDB, and when the instance can first trade (full 240 min VAP window, first `z_poc`, full z-window). `--verify` recomputes recent buckets from the raw rows. `--compare-kql` computes the features of the last HOURS from both feeds (cTrader BTCUSD via KQL, Binance BTCUSDT via QuestDB) on the same slots and prints the correlations of `z_poc`, `poc_dist_240`, `realised_vol_pct`, `events_z`, entry-signal agreement, the price basis and the vol ratio. Does not connect to cTrader. |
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

1. `autotrade probe`. Check: not live, the right broker, both symbols resolved (aliases in
   `config.toml`), plausible spreads, slDistance/distanceSetIn (the PERCENTAGE unit is an assumption in
   `strategy.py`), account type HEDGED/NETTED, money digits.
2. `autotrade kql-check --verify` (the KQL data source; needs the account's collector units running), then
   `autotrade run --mode dry-run` for 24-48 hours (e.g. `--hours 48`, or under `nohup`). It trades only
   in the simulator but journals everything.
3. `autotrade report` and `autotrade parity`. A forward IC t of about 3 needs ~7 four-hour blocks (about 28 h of
   market). Check the taker shadow against the research figures, the maker-sim numbers, spreads, risk
   events, and the parity drift.
4. Only then `autotrade run --mode demo` (or the systemd unit, see below). With the default
   `source = "kql"` the bars are exact from the start. With `source = "ctrader"`, demo entries on
   approximated bars are blocked (reason `approx`) until `state/PARITY_OK` exists. Create it (an empty
   file) after reviewing the parity report and the DESIGN.md section 4 gate
   (Spearman(poc_dist_240) >= 0.98, side agreement >= 97%). Without it the bot waits for four hours
   of fully live history after every restart.

## Instances

The default instance (`ax5m`, `config.toml`, state `state/`, unit `ctrader-autotrade`) can be deleted from the
admin page like any other: only `config.toml`, the unit and the top-level regular files of `state/` and `logs/` are
archived to `/root/axioma-archive/` (the other instances' sub-directories stay). `ax5m` and `axq-poc4h-v1` remain
reserved names, and `autotrade` without `--config` then fails with "config.toml not found; pass --config". Tests
read the copies of the shipped configs in `tests/fixtures/shipped/`, never the live `config*.toml` (live
`config.<name>.toml` files are git-ignored).

    [instance]
    name = "ax5m"            # cTrader label on every order, clientOrderId prefix; 1-16 chars [A-Za-z0-9_.-]
    timeframe = "5m"         # "5m", "1m", "15m", "30m" or "1h" (autotrade/timeframe.py)
    claim_unlabelled = false # default instance only: also adopt/flatten positions WITHOUT a label

| | `ax5m` (default) | `ax1m` |
|---|---|---|
| config | `config.toml` (also the default when `[instance]` is absent) | `config.1m.toml` |
| bars | 5 minutes, POC window 240 min, z over 48 bars | 1 minute, POC window 60 min, z over 60 bars |
| signal | `poc_reversion_4h` (journals `range_reversal_1h`) | `poc_reversion_1h` (journals `range_reversal_12m`) |
| state / logs | `state/`, `logs/` (unchanged) | `state/ax1m/`, `logs/ax1m/` |
| owns labels | `ax5m`, `axq-poc4h-v1` (its orders before instances) | `ax1m` |
| unit | `ctrader-autotrade` | `ctrader-autotrade-1m` |

What tells the two apart in cTrader:

- **label** (`ProtoOANewOrderReq.label`, shown on the position as `tradeData.label`, and on its protective stop
  and closing orders) = instance name;
- **comment** = `<instance> <strategy> z=<z_poc> sig=<symbolId>-<slot end s>`, e.g.
  `ax1m poc_reversion_1h z=-1.37 sig=41-1795176360` (exit orders on a netting account: `ax1m exit sig=...`);
- **clientOrderId** = `<instance>-<SYMBOL>-<slot start s>-E|X`, e.g. `ax1m-XAUUSD-1795176300-E`.

Deals (`ProtoOADeal`) have no label; they belong to the position (`positionId`) and so to its label.
Closes (`ProtoOAClosePositionReq`) carry no label either: they name the instance's own position id.

Each instance reconciles, adopts, flattens (KILL, shutdown, kill switch, `autotrade flatten`) and counts
("unrealised (own positions)") only positions/orders with a label it owns. Positions without a label (manual
trades: the account had one in the last 24 h) are left alone by both unless `claim_unlabelled = true` on the
default instance. Execution reports are matched to the bot's state only by clientOrderId, orderId or
positionId, never by label alone. A fill of an own order that arrives after the bot gave up on it (for example
CANCELLED then FILLED) is never ignored: the bot resumes the entry if the symbol is idle, otherwise it closes
the position at once (trade reason `late_fill`). Every `sweep_interval_s` (default 300 s; 0 = off) the bot
reconciles with the broker and closes or cancels any own position or opening order it does not track (risk
events `untracked_position`, `untracked_order`; DESIGN.md section 3, "Late fills"). The account must be **hedging** (`autotrade probe`: `account type: HEDGED`); on a netting
account the 1-minute instance refuses to start (exit 2) unless it has its own account (see below).

Run the second bot:

    .venv/bin/autotrade --config config.1m.toml probe
    .venv/bin/autotrade --config config.1m.toml kql-check --symbol-ids 41,10026 --minutes 60 --verify
    .venv/bin/autotrade --config config.1m.toml run --mode dry-run --hours 2     # optional
    systemctl start ctrader-autotrade-1m                                        # demo orders (Deployment)

### `ax1m-bn`: Binance signal data, 1-minute

`config.1m-bn.toml`, unit `ctrader-autotrade-1m-bn`, label `ax1m-bn`, state `state/ax1m-bn/`, logs `logs/ax1m-bn/`.
It is ax1m's strategy (1-minute bars, `poc_reversion_1h`, z over 60 bars, |z| > 1, taker, `stop_k` 4) on
**BTCUSD only**, with the bars computed from **Binance USD-M BTCUSDT**. Orders, quotes, stops and P&L stay on
cTrader BTCUSD on the same hedged demo account. `max_positions` is 1 and `max_trades_day` is 500. The 1-minute
decision budget is tight: the slot fetch is about 0.05 s and the deadline is slot end + 6 s.

    .venv/bin/autotrade --config config.1m-bn.toml probe
    .venv/bin/autotrade --config config.1m-bn.toml data-check --minutes 60 --verify
    systemctl enable --now ctrader-autotrade-1m-bn                              # demo orders (Deployment)

It can trade once its 60 min VAP window and 15 bars of `z_poc` lie after the oldest Binance row (about 1.5 h
after the collector started, see `data-check`).

### `ax5m-bn`: Binance signal data

`config.5m-bn.toml`, unit `ctrader-autotrade-5m-bn`, label `ax5m-bn`, state `state/ax5m-bn/`, logs `logs/ax5m-bn/`.
It is ax5m's strategy (5-minute bars, `poc_reversion_4h`, z over 48 bars, |z| > 1, taker, `stop_k` 4) on
**BTCUSD only**, with the bars computed from **Binance USD-M BTCUSDT** instead of the cTrader feed. Orders,
quotes, stops and P&L stay on cTrader BTCUSD on the same hedged demo account. The kill switch is the same
(`max_loss` 500, daily limits 0). `max_positions` is 1 and `max_trades_day` is 100 (one symbol). See
"Data source", `questdb_binance`.
To trade more symbols (for example `ETHUSD` from Binance ETHUSDT) set `symbols = ["BTCUSD", "ETHUSD"]`, add the
`binance_symbols` table (see `source = "questdb_binance"`), an `aliases` entry for `ETHUSD`, `max_positions = 2`
and `max_trades_day = 200`.

    .venv/bin/autotrade --config config.5m-bn.toml probe
    .venv/bin/autotrade --config config.5m-bn.toml data-check --minutes 60 --verify
    systemctl enable --now ctrader-autotrade-5m-bn                              # demo orders (Deployment)

It can trade only once its 240 min VAP window and 12 bars of `z_poc` lie after the oldest Binance row in
QuestDB: about 5 h after the collector started (`data-check` prints the time). The z-window is full after
about 8 h.

Every command takes `--config config.1m.toml` to act on the 1-minute instance (`report`, `parity`, `flatten`,
`kill-reset`, `kql-check`); without it, it acts on `ax5m`. The state dir holds `INSTANCE.json`; a run of another
instance (or timeframe) on it is refused, and `run` holds `state/.../instance.lock` (one process per instance).
On its own demo account: `--env /path/to/.env.ax1m` (its `ctidTraderAccountId` / `access_token`) and
`[instance] netted_sole = true` if that account is netting.

## Strategy roles (optional `[strategy]` keys)

Which signal drives each role is configurable; with none of these keys set an instance is exactly the pre-roles
bot (all eight running configs set none). Full contract, error texts, signal list and the measured input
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

Absent or `0` = off: the entry order, the journal and every exit are exactly as without the key (no running config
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

## Control files (in `state/`, `state/ax1m/` for the 1-minute instance)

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
  rollout step 4). KQL bars are never approximate.
- `state/token.json`: refreshed access token (mode 0600), only if `refresh_token` is configured.

## Data source

    [data]
    source = "kql"        # or "ctrader": own depth feed + bucket store + tick gap fill (the old path)
    env_file = "../.env"  # KUSTO_CLUSTER_URI, KUSTO_DATABASE, KUSTO_TABLE, AZURE_TENANT_ID/CLIENT_ID/CLIENT_SECRET
    grace_s = 3           # first query 3 s after each slot end
    retry_s = 2           # retry while KQL has not reached the slot end
    retries = 3
    deadline_s = 10       # then decide with what is there (must be < strategy grace_s + 10)
    timeout_s = 10
    freshness_s = 15      # KQL behind by more than this -> "kql_stale"
    gap_max_s = 60        # open-session hole in the 240 min window longer than this -> "kql_gap"

With `kql` the bot reads 10 s buckets for its account and symbols from `dom_ctrader.agg_dom`, which the
`ctrader-collector@<broker>-<account>-<SYMBOL>` units fill. It subscribes to spots only (for orders,
spreads and the stale guard), never depth.

- **Start-up.** One query fetches 16.5 h of history, the bars are exact, and the bot can trade at the next
  slot close. There is no 4-hour approximate period and no tick fill.
- **Each slot.** The bot queries KQL 3 s after the slot end, retrying until the data reaches the slot end
  (normally the first attempt does).
- **Data gate.** A bar is not tradable when KQL failed (`kql_error`), lags more than 15 s (`kql_stale`),
  or the 240-minute window has a hole of more than 60 s while the market was open (`kql_gap`). The gold
  break and weekends do not count. A stream that started less than 4 hours ago is still a hole. Such a
  bar opens nothing and rolls nothing over, and an open position is time-exited as usual. Flattening
  (KILL, session close, disconnect) and the server-side stop do not depend on KQL.
- **Logging.** `signals.reason` holds the gate. Each change of gate is a `data_gate` risk event, and each
  slot without any data is a `kql_error` risk event. Once KQL catches up, the affected bars are rebuilt.

Prerequisites:

- the bot's account (`ctidTradeAccountId` in `.env`) must have running collector units for its symbols
  (`systemctl status 'ctrader-collector@*'`);
- the Kusto keys must be in `env_file`.

Switch back with `source = "ctrader"` and a restart. DESIGN.md section 4 has the details.

### `source = "questdb_binance"` (ax5m-bn)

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
named `qdb_error`, `qdb_stale` and `qdb_gap`.

| Bucket field | from `bn_book_ticker` (per 10 s bin of `ts` = Binance transaction time) |
|---|---|
| `best_bid`, `best_ask` | `bid_px`, `ask_px` of the bin's last row (greatest `update_id`), × 100000 as integers |
| `events` | number of rows in the bin (top-of-book updates) |
| `source` | `"bn"` (exact: counts as live, `approx_share` 0) |
| watermark | newest `ts` of the symbol |

- **Queries.** QuestDB groups the bins itself with `count()` and `max(update_id)` joined back to that row. The
  result is exact, and the raw table (about 700 rows/s for BTCUSDT) never crosses the wire. The warm-up runs
  one query per hour of history (16.5 h means 17 queries). A slot fetch covers about 10 minutes of buckets
  and takes 0.3–0.6 s.
- **History start.** The bot asks QuestDB for the oldest row of the symbol (the collector start, later the
  47 h TTL horizon). Bars whose 240 min window reaches before that row get a NaN POC, so no `z_poc` is
  computed from a truncated window.
- **Spread guard.** The guard compares the live cTrader spread with the median of the **cTrader quotes'**
  per-slot spread medians over the last 48 slots (`autotrade/venue_spread.py`). The Binance bars' spread is
  about 0.02 bp against about 0.85 bp on cTrader, so a guard based on the bars would block every entry. The
  stop distance and the shadows already use the cTrader quote. Volatility (`realised_vol_pct`) is relative, so
  the Binance value applies to the cTrader price.

### `[signal]`: signal data independent of the execution account

Data collection is independent of execution. `symbols` are the cTrader symbols the instance **trades**: they are
resolved by name on the `.env` account's broker, and orders, quotes, stops and P&L always go there. The optional
`[signal]` table says where each traded symbol's signal bars come from, one entry per entry of `symbols`:

    symbols = ["BTCUSD", "XAUUSD"]
    [data]
    source = "kql"                     # the store read for venue = "ctrader" entries: "kql", "questdb" or "auto"
    [signal]
    BTCUSD = { venue = "binance", symbol = "BTCUSDT" }                       # bn_book_ticker in local QuestDB
    XAUUSD = { venue = "ctrader", account = "48664595", symbol_id = 41 }     # a collected cTrader account

- `venue = "binance"`: `symbol` is the Binance USD-M symbol (`^[A-Z0-9]{2,20}$`). With only Binance entries
  `data.source` must be `"questdb_binance"`.
- `venue = "ctrader"`: `account` (digits) and `symbol_id` (positive integer) are the **collection** account and
  the symbol's id on that account. They are explicit config and never read from `.env`, so the collected account
  may differ from the trading account. The bars are rewritten to the traded symbolId, so the strategy sees the
  traded symbol. The entries of one account share one query.
- Validation: every traded symbol needs an entry, no extra entries, no unknown keys, `venue` is `"binance"` or
  `"ctrader"`; `[signal]` cannot be combined with `data.binance_symbol(s)` or `data.shadow`.
- Without a `[signal]` table nothing changes: the signal account is the `.env` account and the symbol ids are
  the traded ones (every existing config).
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
  deleted. Every config in the repo has the table (account 48664595) since 2026-11-23; without it the bot reads the
  token pair and account id from `.env` as before.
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
    source = "auto"            # or "questdb" (ct_depth only) or "kql" (the default)
    qdb_url = "http://127.0.0.1:9000"
    # shadow = "questdb"       # with source = "kql" only: also read ct_depth each slot and journal the parity

`autotrade/qdb_source.py` builds the KQL path's 10 s buckets from local QuestDB `ct_depth`, which the cTrader
collectors fill since 2026-11-21 18:19 UTC (`SINK=both`: Kusto `agg_dom` unchanged, plus bus, qdb-writer,
`ct_depth`). The rule is the same as `kql`: per bin, the book of the row with the greatest `(ts, event_seq)` and
the row count. The gates are named `qdb_error`, `qdb_stale` and `qdb_gap`. DESIGN.md section 4 has the details.

- **`questdb`**: `ct_depth` only. QuestDB keeps about 47 h, so a warm-up over 46 h is refused (ax1h needs 34 h and fits). Bars whose
  VAP window reaches before QuestDB's oldest row get a NaN POC.
- **`auto`**: QuestDB for every slot. KQL only for the warm-up before QuestDB's oldest row (a warm-up longer than QuestDB holds, or
  any bot in the first two days after the cutover), and as a per-stream fallback when QuestDB errors, lags more than
  `freshness_s` or has a gap that KQL fills. A switch is a `data_source` risk event (`qdb -> kql (qdb_stale)`,
  then `kql -> qdb`). Both stores down: `qdb_error`.
- **`shadow = "questdb"`** (with `kql`): after each slot's decisions the bot reads the same window from `ct_depth`
  and writes one row per symbol to the journal table `data_parity` (status `equal` / `differ` / `empty` /
  `error`, counts, watermarks, examples). It never changes a decision.
- **`qdb-check`** (read-only): `autotrade --config config.1m.toml qdb-check --verify --against-kql --hours 1
  --symbol-ids 41,10026`. It prints the QuestDB buckets, lag and gaps, then `--verify` (QuestDB SQL vs the Python
  reference on raw rows) and `--against-kql` (bucket by bucket against the KQL query, from QuestDB's first whole
  bucket to where both stores are complete). Exit code 0 = no difference. Event-count-only differences are
  checked against Kusto duplicate rows (Kusto is at-least-once, `ct_depth` deduplicates).

Parity in the shadow journal (each row covers the slot's fetch window, about the last two slots, so the sums count
most buckets twice):

    .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); [print(r) for r in c.execute('SELECT symbol_id, status, count(*), sum(n_equal), sum(n_differ), sum(n_price_differ), sum(n_only_primary), sum(n_only_shadow) FROM data_parity GROUP BY symbol_id, status')]" state/ax1m

## Kill switch and daily reset

Settings in `config.toml` (amounts in the account currency, positive numbers):

    [kill]
    enabled = true
    max_loss = 500            # cumulative P&L since the baseline <= -500: flatten, write state/KILL, stop
    profit_target = 1000      # cumulative P&L since the baseline >= 1000: profit_action; 0 = off
    profit_action = "kill"    # "kill" (as max_loss) or "pause" (write state/PAUSE: no new entries, exits continue)
    daily_max_loss = 200      # P&L since the last daily reset <= -200: flatten, no entries until the next reset; 0 = off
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

    rm state/KILL && .venv/bin/autotrade kill-reset && systemctl start ctrader-autotrade

(`kill-reset` also needs `rm state/PAUSE` after a profit pause; it removes neither file.) `kill.since` in
`config.toml` overrides the file, so remove it if you want `kill-reset` to take effect. `autotrade report` has a
"Kill switch" section: baseline, realised and unrealised P&L against the limits, today's P&L and the next reset.

Daily reset. Every daily quantity uses `daily_reset` in `daily_reset_tz`: the daily loss latch
(`daily_loss_pct` / `daily_loss_bps`), `daily_max_loss`, `trades_today` / `max_trades_day`, `pnl_today_*` and
its start-of-day balance. The reset is wall-clock time in that zone, so a DST change moves it in UTC (that day
is 23 or 25 hours long). A bad time or zone is a config error at start-up. Settings are read at start: restart
the service to apply a change.

## Where things live

- `state/autotrade.db`: SQLite journal (WAL): `runs`, `buckets` (the warm-up store), `bars`,
  `signals`, `orders`, `fills`, `trades`, `risk_events`, `transitions`.
- `logs/autotrade.jsonl`: JSON lines (events, signals, orders, plus the log output); rotated at 5 MB x 5.
  Stdout carries the same log, concise. Secrets are never written.
- Shutdown (SIGTERM/SIGINT, or `--hours`): stops new entries, cancels own resting orders, flattens
  (demo: if `close_on_shutdown`; dry-run always), flushes the journal and exits within ~25 s.

## What the report means

`autotrade report` prints plain-text sections for ONE instance (`--config config.1m.toml report` for `ax1m`): its
own journal, so its own signals, orders and trades. The header names the instance, its timeframe, strategy and
labels, and repeats that the expected P&L is negative (research taker net: -0.31 bp/trade at 5m, -0.84 at 1m).
The research numbers are the holdout references from DESIGN.md (5m) and docs/findings-1m-screen.md (1m: IC
+0.138, taker gross -0.16 / net -0.84 bp, IC per 1 h block, no maker reference). The text below describes 5m.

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
  kql_error, ...).
- **Kill switch**: baseline, realised and unrealised P&L against `max_loss` / `profit_target`, today's P&L against
  `daily_max_loss`, the next daily reset and whether KILL / PAUSE exist. Unrealised comes from the running bot's
  `state/kill_status.json` (n/a when it is not running).

## Daily trades report

`autotrade [--config config.1m.toml] trades-report ...` turns ONE instance's journal into one report per UTC day
(`autotrade/daily.py`), for the web page `/analytics/` (login-gated, `webapp/trade_reports.py`). It reads the
journal read-only and writes only into `--out-dir` (default `reports/<instance name>/` here; the web app reads
`ANALYTICS_DIR`, default the same `reports/`):

    reports/ax5m/2026-11-19.json   one day (schema_version 1, below)
    reports/ax5m/index.json        instance meta + research expectation + kill switch + one headline row per day
    reports/ax5m/latest.json       copy of the newest COMPLETED day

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
| `funnel` | `entry_z`, `signal_rows`, `above_entry_z`, `entered`, `rollover`, `gated` + `gated_reasons` (`approx`, `kql_*`, risk reasons, `busy:*`), `none` |
| `cumulative` | since the first demo trade up to the end of this day: `since`, `trades`, `wins`, `win_rate`, `net`, `avg_bp`, `research_taker_net_bp` (`report.REFS`: -0.31 at 5m, -0.84 at 1m; DESIGN.md section 1 / docs/findings-1m-screen.md), `vs_research_bp` |
| `research_expectation` | `taker_net_bp_per_trade`, `taker_gross_bp_per_trade`, `source` |
| `kill_switch` | as of generation, the numbers of the `report` "Kill switch" section: `cumulative`, `max_loss`, `distance_to_max_loss`, `today`, `daily_max_loss`, `distance_to_daily_limit`, `realised`, `unrealised` (+ note when the bot is not running), files; only attached to reports of the last two days, else `{"available": false}` |
| `trades` | up to 500 rows: `entry`, `exit`, `symbol`, `side`, `volume`, `entry_price`, `exit_price`, `reason`, `bp`, `net`, `z_poc`, `hold_s`, `size`; `trades_total`, `trades_truncated` |
| `risk_events` | per kind: `count` and the last 5 `{ts, detail}` (detail trimmed to 200 characters, secrets and absolute paths blanked) |

`index.json`: `schema_version`, `instance`, `timeframe`, `strategy`, `labels`, `generated_at`, `research_taker_net_bp`,
`first_day`, `latest`, `kill_switch`, and `days`: one row per day file (`date`, `partial`, `trades`, `wins`, `losses`,
`win_rate`, `net`, `avg_bp`, `cum_net`, `cum_trades`, `cum_win_rate`, `cum_avg_bp`, `runs`, `restarts`).

Cron (`/root/axioma-analytics/deploy/axioma-trades-report.cron`, copy to `/etc/cron.d/axioma-trades-report`; logs
rotated by `deploy/axioma-trades-report.logrotate`): one job per instance at 00:20 UTC, as root (the state dirs are
root-owned), `flock -n` per instance, `.venv/bin/autotrade --config <cfg> trades-report --last-day`.

One-off backfill after installing (or after a fix to the generator; safe to repeat, every day file is replaced):

    cd /root/axioma-analytics/ctrader_autotrade
    .venv/bin/autotrade --config config.toml trades-report --backfill
    .venv/bin/autotrade --config config.1m.toml trades-report --backfill
    # optional: today so far (partial)
    .venv/bin/autotrade --config config.toml trades-report --today
    .venv/bin/autotrade --config config.1m.toml trades-report --today

## Deployment

One unit per instance (`ctrader-autotrade`, `-1m`, `-15m`, `-30m`, `-1h`, `-5m-bn`). Installing or (re)starting them is a manual step:

- `ctrader-autotrade` (`deploy/ctrader-autotrade.service`, here): `ax5m`, unchanged.
- `ctrader-autotrade-1m` (`/root/axioma-analytics/deploy/ctrader-autotrade-1m.service`): `ax1m`, runs
  `autotrade --config config.1m.toml run --mode demo --exec taker`, writes only `state/ax1m` and `logs/ax1m`
  (created by its `ExecStartPre`), same caps and restart policy. Install:
  `cp /root/axioma-analytics/deploy/ctrader-autotrade-1m.service /etc/systemd/system/ && systemctl daemon-reload &&
  systemctl enable --now ctrader-autotrade-1m`.

- `ctrader-autotrade-5m-bn` (`/root/axioma-analytics/deploy/ctrader-autotrade-5m-bn.service`): `ax5m-bn`, runs
  `autotrade --config config.5m-bn.toml run --mode demo --exec taker` and writes only `state/ax5m-bn` and
  `logs/ax5m-bn`. It reads QuestDB on 127.0.0.1:9000. **Before its first start, every bot must run code that
  contains the exact clientOrderId ownership check** (DESIGN.md section 8, 2026-11-21 ax5m-bn). Older ax5m
  code claims `ax5m-bn-...` fills as its own late fills and closes them. Install:
  `cp /root/axioma-analytics/deploy/ctrader-autotrade-5m-bn.service /etc/systemd/system/ && systemctl daemon-reload &&
  systemctl enable --now ctrader-autotrade-5m-bn`, then the `ax5m-bn` line of `deploy/axioma-trades-report.cron`
  with the cron file.

`deploy/ctrader-autotrade.service` is the unit installed at `/etc/systemd/system/ctrader-autotrade.service`
(copy it there by hand after a change, then `systemctl daemon-reload`). It runs
`autotrade run --mode demo --exec taker` as root from this directory with sandboxing (`ProtectSystem=strict`,
writes only to `state/` and `logs/`), `Restart=on-failure`, `MemoryMax=512M` and `CPUQuota=50%` because this
host serves the production webapp. The KQL settings are read from `[data] env_file`, so the unit needs no
`EnvironmentFile`.

### Runbook: moving the cTrader bots from KQL to QuestDB (P6)

Instances and units: `ax5m` (`config.toml`, state `state/`, unit `ctrader-autotrade`), `ax1m` (`config.1m.toml`,
`state/ax1m`, `-1m`), `ax15m`, `ax30m`, `ax1h` (`config.<tf>.toml`, `state/ax<tf>`, `-15m` / `-30m` / `-1h`).
`ax5m-bn` is not part of this (it already reads QuestDB). A config change takes effect only after it is merged
into `main` and the unit is restarted. Everything runs on the demo account.

**Flat check before every restart.** Restart an instance only when its journal shows every symbol `IDLE` (or
`CLOSED`): the last transition per symbol. Do it right after a slot close that made no entry (a shutdown
flattens anyway, but that closes a forward-test trade early).

    cd /root/axioma-analytics/ctrader_autotrade
    flat() { .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); print(sys.argv[1], c.execute('SELECT symbol_id, to_state FROM transitions WHERE id IN (SELECT max(id) FROM transitions GROUP BY symbol_id)').fetchall())" "$1"; }
    flat state; flat state/ax1m; flat state/ax15m; flat state/ax30m; flat state/ax1h

**Step 0: read-only checks** (no restart).

    .venv/bin/autotrade --config config.1m.toml qdb-check --verify --against-kql --hours 1 --symbol-ids 41,10026
    systemctl is-active dataplane-qdb-writer      # the writer that fills ct_depth

Both must be clean: `0 differ` on verify and `EQUAL` on parity for every stream with data (XAUUSD only from
Sunday ~22:00 UTC).

**Step 1: shadow on all five instances.** Add `shadow = "questdb"` under `[data]` in `config.toml`,
`config.1m.toml`, `config.15m.toml`, `config.30m.toml` and `config.1h.toml` (keep `source = "kql"`), merge, then
per instance, when flat:

    systemctl restart ctrader-autotrade-1m          # then ctrader-autotrade, -15m, -30m, -1h
    journalctl -u ctrader-autotrade-1m -n 30 --no-pager      # "warm-up ... KQL buckets", no traceback

The journal migrates to schema 3 at start (additive: table `data_parity`). Watch the parity daily (query above)
and run `qdb-check --against-kql --hours 44` at least every 44 h (QuestDB keeps 47 h). Gate for step 2
(docs/DATA_PLATFORM.md P6): 100 % bucket parity for at least 3 trading days, covering a full XAUUSD session.
`events`-only differences explained by Kusto duplicates are a KQL artefact, not a QuestDB miss. Also: no rise in
skipped slots or `kql_error`, and `autotrade parity` drift unchanged.

**Step 3 (done 2026-11-23, owner decision): `source = "questdb"` with `[signal]` from account 48449283.** The five
CFD instances read their signal from the collected account 48449283 (`XAUUSD` 41, `BTCUSD` 114) in QuestDB only:
Kusto receives nothing new, and with `auto` an empty KQL answer for the history before QuestDB's horizon would build
bars from a partial window without flagging them. Steps 1-2 below are the history of how the bots got there
(docs/DATA_SOURCE_TRANSITIONS.md).

**Step 2: `source = "auto"`, one instance at a time:** `ax1m` first, then `ax5m` after a day without
`qdb_error` / unexpected `data_source` events on ax1m, then `ax15m`, `ax30m` and `ax1h`. For each, in its config:
`source = "auto"`, remove `shadow` (shadow needs `kql`), merge, restart when flat. Check:

    journalctl -u ctrader-autotrade-1m -n 40 --no-pager | grep -E "warm-up|data source|data gate"
    .venv/bin/python -c "import sqlite3; c=sqlite3.connect('file:state/ax1m/autotrade.db?mode=ro', uri=True); [print(r) for r in c.execute('SELECT ts_ms, symbol_id, kind, detail FROM risk_events WHERE kind IN (\'data_source\', \'data_gate\', \'qdb_error\') ORDER BY id DESC LIMIT 20')]"

`signals.reason` now shows `qdb_*` gates and the buckets table source `qdb`. Expect a `data_source` event for
XAUUSD only if its QuestDB stream is stale while KQL is not.

**Later:** after one week on `auto` without fallbacks, lower `data.grace_s` (QuestDB lag is 0.1 to 0.5 s against
Kusto's seconds); a separate, reviewed change.

**Rollback** (any step, per instance): set `source = "kql"` (and drop `shadow` if step 1 misbehaves), merge,
restart when flat. The journal keeps `data_parity`; older code ignores it.

## Adding a timeframe instance

`ax15m`, `ax30m` and `ax1h` are DEMO data-collection instances on the research screen timeframes
(`autotrade/timeframe.py`: `TF_15M`, `TF_30M`, `TF_1H`, mirrors of the research presets). They run next to
`ax5m` and `ax1m` on the same hedged demo account and differ from them only by timeframe: `entry_z` 1.0,
taker entry and exit, `stop_k` 4.0, `grace_s` 2, XAUUSD + BTCUSD, same kill switch. All three trade
`poc_reversion_4h` (POC window 240 min) and journal `range_reversal_3h` / `_6h` / `_12h`.

| | `ax15m` | `ax30m` | `ax1h` |
|---|---|---|---|
| config / unit | `config.15m.toml`, `ctrader-autotrade-15m` | `config.30m.toml`, `ctrader-autotrade-30m` | `config.1h.toml`, `ctrader-autotrade-1h` |
| z-window (min_periods) | 16 (4) | 12 (3) | 12 (3) |
| `history_bars` | 48 (3 z-windows) | 36 (3 z-windows) | 30 (2.5 z-windows) |
| warm-up (`warmup_hours`) | 16 h | 22 h | 34 h |
| `max_trades_day` | 200 | 100 | 50 |
| `daily_loss_bps` | 500 | 500 | 500 |
| `[data] timeout_s` | 10 | 15 | 20 |

`history_bars` = the longest feature window in bars (z-window, with 12-bar range/vol windows below it) plus
margin for weekend / gold-break bars the z skips; the warm-up adds the 240 min VAP window every bar needs
behind it (`BotTimeframe.history_minutes`). The history query returns at most 34 h x 360 buckets x 2 symbols
(about 25k rows), far below Kusto's 500k-row limit; the start-up query timeout is raised for the longer scans.
`max_trades_day` is just above the most entries possible (bars per day x 2 symbols), so it never starves data
collection but still stops a runaway loop. `daily_loss_bps` is 500: the sd of the daily sum of per-trade bp is
about the same on every timeframe (~110 bp, estimated), and ax5m's 150 latched by midday; 500 is ~4.5 sd.
There is no research holdout for these timeframes: reports print no research reference.

Install (manual, on the production host; none of this is done by the repo):

    cd /root/axioma-analytics/ctrader_autotrade
    for k in 15m 30m 1h; do .venv/bin/autotrade --config config.$k.toml probe; done        # config + broker symbols
    for k in 15m 30m 1h; do .venv/bin/autotrade --config config.$k.toml kql-check --symbol-ids 41,10026 --minutes 120 --verify; done
    for k in 15m 30m 1h; do cp /root/axioma-analytics/deploy/ctrader-autotrade-$k.service /etc/systemd/system/; done
    systemctl daemon-reload
    for k in 15m 30m 1h; do systemctl enable --now ctrader-autotrade-$k; done
    install -m 644 -o root -g root /root/axioma-analytics/deploy/axioma-trades-report.cron /etc/cron.d/axioma-trades-report
    for k in 15m 30m 1h; do journalctl -u ctrader-autotrade-$k -n 30 --no-pager; done      # "warm-up ... KQL buckets"
    systemctl list-units 'ctrader-autotrade*' --no-pager                                    # also on the /status page

`/var/log/axioma/` must exist (it does for ax5m / ax1m). New instances take part in the status page
automatically (prefix `ctrader-autotrade`). The first report for an instance appears after its first UTC
midnight run (00:20); `autotrade --config config.$k.toml trades-report --today` writes one at once.

Rollback (per instance, nothing else is touched; journal and state stay for analysis):

    k=15m   # or 30m, 1h
    systemctl disable --now ctrader-autotrade-$k       # close_on_shutdown flattens its own labelled positions
    rm /etc/systemd/system/ctrader-autotrade-$k.service && systemctl daemon-reload
    # drop its line from /etc/cron.d/axioma-trades-report (re-install the repo file after editing it)
    # optional: rm -r state/ax$k logs/ax$k reports/ax$k

To add another timeframe: add its research preset (`research/pipeline/timeframe.py`, hypotheses, `export_flat`),
a `BotTimeframe` in `autotrade/timeframe.py` (size `history_bars` as above), a `REFS` entry in
`autotrade/report.py`, a config, a unit and a cron line, and extend `tests/test_timeframes_15m_30m_1h.py`.

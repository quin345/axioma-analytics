# Operations runbook: collectors, bots and tokens

> The host this runbook describes was removed (2026-12-17). Nothing is running; use it again once a new host exists.

How to add a symbol to a collector, switch a trading bot off, change the symbol a bot trades, retire a data source
and check the cTrader access tokens. Every command runs as root on the host. The current list of services is in
[SYSTEM_MAP.md](SYSTEM_MAP.md). Never print or copy `.env` or `/etc/ctrader-collector/*.env` (they hold secrets):
edit single lines with `sed`, and read only key names.

Rule of the repo (CLAUDE.md): a change to a file in the repo is made in its own git worktree and merged to `main`;
`/etc` files are edited in place. Production runs from `/root/axioma-analytics`, so a code or config change takes
effect only after it is merged and the service restarted.

**How things run.** Collectors and bots are systemd template instances; the admin app (`/admin/collectors`,
`/admin/instances`, `/admin/deploy`) drives them through three root helpers, `collector-ctl`, `binance-collector-ctl`
and `autotrade-ctl` (`/usr/local/sbin/`; sources `ctrader_collector/ops/collector_ctl.py`,
`binance_collector/ops/binance_collector_ctl.py`, `ctrader_autotrade/ops/autotrade_ctl.py`; audit logs
`/var/log/axioma/<helper>.log`; install: `deploy/admin-app/INSTALL.md`). The helpers are copies: install them again
after the repo file changes. The by-hand commands below are the fallback when the admin app or a helper is down.
Both collectors run the Rust binaries (`/usr/local/bin/ct-collector`, `/usr/local/bin/bn-collector`) through the template drop-in
`rust.conf` (`deploy/ctrader-collector-rust.conf`, `deploy/binance-collector-rust.conf`); both exit 78 (not restarted)
unless the env file says `SINK=bus`. The Python collectors stay in the repo only for rollback (delete the
`rust.conf`, `systemctl daemon-reload`, restart the instances).

Data path: collector -> NATS JetStream (`MD_CTRADER`, `MD_BINANCE`) -> writers (`dataplane-ct-writer`,
`dataplane-bn-writer`, both the Rust `bn-qdb-writer`; the Python `dataplane-qdb-writer` now consumes only the `OPS`
stream) -> QuestDB (hourly partitions, TTL 47 hours, dropped by the 10-minute `dataplane-qdb-retention.timer` backstop
at 48 h) and, through `dataplane-fabric-shipper`, Fabric SQL, which is the permanent store. QuestDB is therefore a 47 h
window: anything older is read from Fabric.

Bots (one systemd unit per instance, created by the admin deploy page): unit `ctrader-autotrade-<name>`,
config `ctrader_autotrade/config.<name>.toml` (untracked, `ctrader_autotrade/.gitignore`), state dir
`ctrader_autotrade/state/<name>`. Today (checked against `systemctl list-units` and the config files):

| Instance | Symbol | Timeframe | Signal source (`[signal]`) | `[data] source` |
|---|---|---|---|---|
| btcusd-bot | BTCUSD | 1m | Binance BTCUSDT | `questdb_binance` |
| ethusd-bot | ETHUSD | 1m | Binance ETHUSDT | `questdb_binance` |
| xauusd-bn-signal | XAUUSD | 1m | Binance XAUUSDT | `questdb_binance` |
| xauusd-bot | XAUUSD | 1m | cTrader 48449283 id 41 | `questdb` |
| eurusd-bot | EURUSD | 1m | cTrader 48449283 id 1 | `questdb` |
| gbpusd-bot | GBPUSD | 1m | cTrader 21643149 id 2 | `questdb` |
| us500-bot | US500 | 1m | cTrader 49208255 id 145 | `questdb` |

Every bot trades on the DEMO account 48664595 (`[execution] account`). The earlier timeframe-experiment instances
(ax1m, ax5m, ax15m, ax30m, ax1h and the `-bn` ones) were deleted on 2026-11-23; their journals are archived in
`/root/axioma-archive/<name>-<UTC>/`. Below, `<name>` stands for one instance of this table.

---

## 1. Add a symbol to the Binance collector

One systemd instance per symbol: `binance-collector@<SYMBOL>` (the instance name is the Binance USD-M futures
symbol, e.g. `SOLUSDT`). The unit sets `BINANCE_SYMBOLS=%i` and reads `/etc/binance-collector/<SYMBOL>.env`;
`ExecStart` is `bn-collector` through the `rust.conf` drop-in. Collected today: BTCUSDT, ETHUSDT, SOLUSDT, XAUUSDT.

**Normal way: the admin page.** On `/admin/collectors` ("Add a collector") type the symbol and press *Add Binance
collector*. The admin app checks Binance exchangeInfo (a TRADING USD-M perpetual; near names are suggested when it is
not), then the root helper `binance-collector-ctl` writes the env file (`SINK=bus`), enables the unit and rolls it back
if it fails or restarts within 15 s. The same page stops (disable --now, env kept), starts and removes (typed name;
env file and drop-in archived under `/root/axioma-archive/`) collectors; Stop and Remove are refused while a running
bot takes its signal from the collector. Install: `deploy/admin-app/INSTALL.md` ("Binance collector control").
The helper refuses a symbol that is not `[A-Z0-9]{1,16}` plus `USDT` or `USDC`, and a 13th collector.
Still do steps 3 (CPU drop-in for busy symbols, then `systemctl restart binance-collector@<SYMBOL>`), 6-9 by hand.

**Fallback: by hand** (when the admin app or the helper is unavailable):

1. **Check the symbol exists**
 as a USD-M perpetual: `curl -s https://fapi.binance.com/fapi/v1/exchangeInfo | grep -o '"symbol":"SOLUSDT"'`.
2. **Create its env file** from a working one: `cp /etc/binance-collector/XAUUSDT.env /etc/binance-collector/SOLUSDT.env`
   and confirm it holds `SINK=bus` (the single-write path since 2026-11-21): `grep -H '^SINK' /etc/binance-collector/SOLUSDT.env`.
3. **Busy symbols may need more CPU.** The default unit has `CPUQuota=50%`. With the Python collector a symbol as
   busy as BTCUSDT or ETHUSDT (about 1 k book-ticker updates per second) was throttled at 50 % and stalled the bus
   publisher, so both still carry a drop-in. Whether the Rust collector still needs it is unverified (check:
   `journalctl -u binance-collector@BTCUSDT --since '-1h' --no-pager | grep -c md_dropped`, and compare with the
   drop-in removed on a quiet symbol). To give a symbol the drop-in:
   ```bash
   mkdir -p /etc/systemd/system/binance-collector@SOLUSDT.service.d
   printf '[Service]\nCPUQuota=150%%\n' > /etc/systemd/system/binance-collector@SOLUSDT.service.d/cpu.conf
   systemctl daemon-reload
   ```
   Quiet symbols (gold, silver) are fine with the default.
4. **Start and enable:** `systemctl enable --now binance-collector@SOLUSDT`.
5. **Nothing else in the pipeline changes.** The symbol is a column; the writer, the Fabric shipper (`SHIP_STREAMS`
   includes `MD_BINANCE`), the table schemas, the DEDUP keys and the bus subjects (`md.binance.>`) already cover any
   symbol. The status page finds `binance-collector@` units by itself.
6. **Verify** (after a minute):
   ```bash
   journalctl -u binance-collector@SOLUSDT -n 20 --no-pager          # "starting ... sink=bus", "sink stats" with md_acked rising
   curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select count(), max(ts) from bn_book_ticker where symbol='SOLUSDT'"
   cd /root/axioma-analytics && venv/bin/python -m dataplane status   # qdb_writer and fabric_shipper pending near 0
   ```
7. **Watch capacity.** Each busy symbol adds QuestDB commits. Compare before and after: `uptime`,
   `docker stats --no-stream`, and the writer's `visible_ms_p50_p99` (limit 500 ms p99) in
   `journalctl -u dataplane-bn-writer`. The Rust collector uses about 3-9 % of a core (`SYSTEM_MAP.md`).
8. **To see it in the webapp**, add it to `SYMBOLS` in `webapp/binance_source.py` (asset class, `historical: False`) and,
   if a cTrader twin exists, to `PAIRS` (broker, account, cTrader symbol id, name). That is a code change: worktree,
   tests, merge, `systemctl restart axioma`. The terminal reads `/api/symbols`, so no frontend rebuild is needed.
9. **Docs:** update the service row in `SYSTEM_MAP.md` and add a CHANGELOG entry.

**Remove a symbol:** Stop on `/admin/collectors` (or by hand `systemctl disable --now binance-collector@SOLUSDT`; keep
the env file if you may restart it); Remove there archives the env file and drop-in.
History stays in Fabric (`market.bn_*`); QuestDB drops its copy within 47-48 h. Remove it from `SYMBOLS` in the
webapp or mark it `historical: True` (as XAGUSDT and PAXGUSDT are; XAUTUSDT is no longer collected but is still
listed there as not historical, `webapp/binance_source.py:66`).

---

## 2. Add a symbol to the cTrader collector

One systemd instance per broker, account and symbol: `ctrader-collector@<broker>-<account>-<SYMBOL>`, for example
`ctrader-collector@icmarketssc-48449283-EURUSD`. The instance name must equal `<broker>-<account>-<symbols joined
by +>` (it is also the bus producer id). Collected today: icmarketssc 48449283 (XAUUSD, EURUSD), icmarketssc
21643149 (GBPUSD), acgmarkets 49208255 (`NAS100.pro`, `US500.pro`, `USOIL.pro`). The unit runs the Rust `ct-collector`
(`rust.conf` drop-in); the Python collector in `/root/axioma-analytics/ctrader_collector/` (vendored;
`/root/data-mining-project/collector/` is the identical original) is the rollback. Any account with a token file in
`/etc/axioma/tokens/accounts/` can be collected; there is no account list in code.

**Normal way: the admin page.** `/admin/collectors` ("Add a collector") creates the env file (`SINK=bus`, root 0600),
adds the stream to the overlay `/etc/axioma/ctrader_streams.local.toml` (outside git) and enables the unit through
`collector-ctl`; Stop, Start and Remove are on the same page. `create` refuses without a token file for the account,
and a unit that fails or restarts within 15 s is rolled back; `remove` is refused while the unit is active or the tick
backfill reads the env. Install: `deploy/admin-app/INSTALL.md` ("Collector control"). The steps below are the
by-hand fallback; steps 5-9 apply either way.

1. **Create its env file** from the sibling of the same account (it holds the app credentials and settings, so
   copy it, do not print it; the access token itself comes from the account store, section 6):
   `cp /etc/ctrader-collector/icmarketssc-48449283-XAUUSD.env /etc/ctrader-collector/icmarketssc-48449283-EURUSD.env`
2. **Set the symbol name.** Edit only the `symbols=` line, using the symbol name exactly as the cTrader account
   spells it (the collector stops with `Symbol 'X' not found on this account` otherwise):
   `sed -i 's/^symbols=.*/symbols="EURUSD"/' /etc/ctrader-collector/icmarketssc-48449283-EURUSD.env`
   and confirm `SINK=bus` (`grep -H '^SINK' ...`): the bus is the only path (Event Hub / Kusto retired 2026-11-23, and
   the Rust collector implements only `SINK=bus`).
3. **Start and enable:** `systemctl enable --now ctrader-collector@icmarketssc-48449283-EURUSD`. The unit allows
   25 % CPU and 256 MB (`CPUQuota`, `MemoryMax` in `deploy/ctrader-collector@.service`); that is enough for one symbol.
4. **Verify:**
   ```bash
   journalctl -u ctrader-collector@icmarketssc-48449283-EURUSD -n 30 --no-pager   # "access token from account store", "starting ... sink=bus", "Resolved symbols: {...}", "bus stats" with depth_acked rising
   curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select broker, account, symbol_id, count(), max(ts) from ct_depth group by broker, account, symbol_id"
   ```
   The `Resolved symbols` line gives the numeric symbol id you will need elsewhere. Rows reach QuestDB
   `ct_depth`/`ct_spot` and Fabric `market.ct_depth` with no pipeline change (keys are account plus symbol id).
   Add the stream to `deploy/ctrader_streams.toml` (labels for the admin deploy page and the status page; the helper
   writes the host overlay `/etc/axioma/ctrader_streams.local.toml` instead) with all
   three keys `broker` (the env's `broker=`), `account` and `symbol_id`: a symbol id is per broker and account, so a
   name is never copied from another account. An entry without `broker` names nothing.
5. **Market hours:** FX and gold are closed from Friday about 22:00 to Sunday about 22:00 UTC (BTCUSD trades all
   weekend), so a new FX or gold collector shows no rows over the weekend. This is normal.
6. **Webapp catalogue:** add a row to `webapp/symbols_manual.csv`
   (`broker,ctid_trader_account,symbol_id,symbol_name,asset_class`) and run, from `webapp/`,
   `/root/axioma-analytics/venv/bin/python load_symbols.py --dry-run` then without `--dry-run`. If the terminal does not
   show it, `systemctl restart axioma`. (The broker catalogue in Fabric `ctrader_metadata` is pulled by
   `snapshot_symbols.py`.)
7. **A collector only collects.** No bot trades the symbol until you add it to a bot (section 4).
8. **Restart cost:** restarting a collector drops about 10-20 s of events for that symbol (the 2026-11-24 Rust
   cutover restarts lost about a minute each).
9. **Docs:** SYSTEM_MAP service row and a CHANGELOG entry.

**Remove a symbol:** Stop, then Remove on `/admin/collectors` (refused while a running bot's `[signal]` reads it), or by
hand `systemctl disable --now ctrader-collector@<instance>`, then mark the stream
`retired = "<date>"` in `deploy/ctrader_streams.toml` (the status page shows it n/a instead of down, the deploy page
stops offering it). Keep the env file if a tool still uses its credentials (the tick backfill reads
`icmarketssc-48664595-XAUUSD.env`). Do not remove a stream a bot's `[signal]` still reads (its data would go stale and
the bot would stop entering).

---

## 3. Turn off a trading bot

Pick the level you need. All bots are on the demo account and hold their own journal in their state dir, so
stopping a bot never loses history. Use the table at the top for unit and state-dir names; the examples use
`btcusd-bot`.

**Normal way: the admin page `/admin/instances`** (or `sudo autotrade-ctl <pause|resume|start|stop|flatten> <name>`):
Pause/Resume write and remove the PAUSE file; Stop sends nothing to the broker by default (options: cancel pending
orders, or close positions); Flatten closes the bot's own positions and cancels its own orders; Start refuses while a
KILL file exists. The by-hand levels below do the same.

**A. Pause new entries only (the bot keeps running and still exits open positions on schedule):**
```bash
touch /root/axioma-analytics/ctrader_autotrade/state/btcusd-bot/PAUSE        # resume: rm that file
```

**B. Stop the bot cleanly** (preferred when it is flat; `close_on_shutdown = true` in every config means a stop
flattens any open position, which closes a forward-test trade early):
```bash
cd /root/axioma-analytics/ctrader_autotrade
flat() { .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); print(sys.argv[1], c.execute('SELECT symbol_id, to_state FROM transitions WHERE id IN (SELECT max(id) FROM transitions GROUP BY symbol_id)').fetchall())" "$1"; }
flat state/btcusd-bot             # want every symbol IDLE or CLOSED
systemctl stop ctrader-autotrade-btcusd-bot
systemctl disable ctrader-autotrade-btcusd-bot    # only if it must stay off after a reboot
```
Turn it back on: `systemctl enable --now ctrader-autotrade-btcusd-bot` (or Start on the admin page). The journal, parity and risk history continue where
they stopped.

**C. Emergency stop** (cancel its orders, flatten, exit with code 0 so systemd does not restart it):
```bash
touch /root/axioma-analytics/ctrader_autotrade/state/btcusd-bot/KILL
```
To re-arm: `rm state/btcusd-bot/KILL && .venv/bin/autotrade --config config.btcusd-bot.toml kill-reset && systemctl start ctrader-autotrade-btcusd-bot`
(deleting `KILL` alone is not enough; the loss limits are recomputed from the journal).

Notes: the trade-warehouse sync keeps reading a stopped bot's journal (no new rows). If a bot is retired for
good, remove it from the cron lists (`/etc/cron.d/axioma-trades-report`, `axioma-trades-live`; they hold no job
lines today) and from SYSTEM_MAP section 5. Other bots are unaffected; they share the account but label every order
with their own name.

**D. Delete an instance (admin page, /admin/instances; or `sudo autotrade-ctl delete-check|delete <name>`).** Needs the
unit stopped, no instance lock, and 0 positions / 0 orders at the broker. Config, unit, state and logs move to
`/root/axioma-archive/<name>-<UTC>/` (nothing is destroyed). The helper also handles the old default instance
(`config.toml`, unit `ctrader-autotrade.service`, ax5m): none exists now, and `ax5m` and its old label `axq-poc4h-v1`
stay reserved names (no deploy can reuse them). Afterwards remove the instance's lines, if any, from
`/etc/cron.d/axioma-trades-report` and `axioma-trades-live` (a cron line naming a missing config would run the
defaults; see CHANGELOG 2026-11-23). The config files `config.<name>.toml` are untracked, so there is nothing to `git rm`.

---

## 4. Change the symbol a bot trades

The symbol list is in the bot's config file (`symbols = [...]`, plus an `[aliases]` entry that maps each symbol to
the names the broker may use, and a `[signal]` entry that names where its data comes from). The bot configs are
untracked and gitignored (`ctrader_autotrade/.gitignore`: `/config.*.toml`); they are written by the deploy helper
(`autotrade-ctl deploy`, from the admin deploy page) from a catalog strategy (`research/strategy_catalog/`). Example:
make `eurusd-bot` trade `GBPUSD` instead.

Which route is intended for changing the symbol of a running instance (edit the untracked config in place, as below,
or deploy a new instance for the new symbol on `/admin/deploy` and delete the old one) is not stated anywhere in the
repo; the steps below edit in place. (The deploy helper refuses a name that already exists, `ctrader_autotrade/ops/autotrade_ctl.py:45`.)

**Prerequisites (check first)**
1. **The symbol is being collected** (section 1 for a Binance signal, section 2 for a cTrader signal) and has history:
   the bots need warm-up bars (1m about 3 h; longer timeframes need more, up to 34 h for 1h). QuestDB holds 47 h and is
   the only source (`[data] source = "questdb"` for a cTrader signal, `"questdb_binance"` for a Binance signal; no KQL),
   so a brand-new symbol trades only after its warm-up period has been collected. Add its `[signal]` entry
   (`SYMBOL = { venue = "ctrader", account = "48449283", symbol_id = <id> }` or
   `SYMBOL = { venue = "binance", symbol = "BTCUSDT" }`) and check coverage:
   `cd ctrader_autotrade && .venv/bin/autotrade --config config.eurusd-bot.toml data-check --minutes 60 --verify`.
2. **The broker resolves the symbol:** `.venv/bin/autotrade --config config.eurusd-bot.toml probe` is read-only and prints, for each
   configured symbol, digits, lot, min, step and max volume and the spread. Run it after editing the symbols
   in a scratch copy of the config, or after the change, before the first slot.
3. **Sizing and limits fit the new symbol.** `base_size_x_min` (a multiple of the broker minimum volume),
   `max_positions` (at most the number of symbols), `max_trades_day`, `stop_k` and `spread_guard_x_median` come from
   the catalog strategy's research for its own symbol. A different symbol is untested: demo account only, small
   size, and review its first week in `autotrade trades-report`.
4. **A Binance-signal bot** (`btcusd-bot`, `ethusd-bot`, `xauusd-bn-signal`) trades one cTrader symbol on the demo
   account while its signal is the Binance symbol in `[signal]` (BTCUSD from BTCUSDT). Change both together, and the
   Binance symbol must be collected (a `binance-collector@` unit).

**Procedure**
1. Stop only when the bot is flat (the `flat()` helper in section 3). A position in a symbol you remove would no
   longer be managed.
2. Edit `/root/axioma-analytics/ctrader_autotrade/config.<name>.toml` in place (it is untracked, so no worktree or
   merge applies; keep a copy of the old file): `symbols = [...]`, the `[aliases]` line for each symbol, the
   `[signal]` entry and the limits from prerequisite 3. Validate: `.venv/bin/autotrade --config config.<name>.toml check`.
   A change to the bot's code (not its config) goes through a worktree, `cd ctrader_autotrade && .venv/bin/python -m pytest -q`
   and a merge to `main`.
3. **Restart:** `systemctl restart ctrader-autotrade-<name>`. The restart time is the moment the change takes effect;
   record it.
4. **Verify** over the next two slots:
   ```bash
   journalctl -u ctrader-autotrade-<name> --since '-5min' -o cat --no-pager | grep -E 'warm-up|subscribed|slot '
   ```
   Look for `trade 48664595 EURUSD, signal ctrader 48449283 id <id>`, `warm-up EURUSD: N buckets` (not 0),
   `subscribed to spots for [...]`, and a `slot` line per symbol with `data=qdb` instead of `qdb_stale` or `qdb_gap`.
5. **Docs:** update the autotrade-instances table in SYSTEM_MAP section 5 and add a CHANGELOG entry with the restart time.

State carried over: the journal keeps the old symbol's rows; nothing needs migrating. To go back, restore the old
config file and restart when flat.

---

## 5. Retire a cTrader data source (done for 48664595 on 2026-11-23)

The steps the 48664595 retirement used; the same for any collected account.

1. **Nothing reads it any more:** no bot `[signal]` entry (`grep -n '"48664595"' ctrader_autotrade/config*.toml` shows
   only `[execution]` lines), `EXPORT_FLAT_SOURCE` / `WEBAPP_RAW_SOURCE` read every collected stream generically.
2. **Stop the collectors:** `systemctl disable --now ctrader-collector@icmarketssc-48664595-XAUUSD
   ctrader-collector@icmarketssc-48664595-BTCUSD`. Keep the env files (the daily tick backfill uses
   `icmarketssc-48664595-XAUUSD.env`).
3. **Mark it retired** in `deploy/ctrader_streams.toml` (`retired = "<date>"`).
4. **Fabric holds the history:** `cd /root/axioma-analytics && nice -n 10 venv/bin/python -m
   tools.fabric_sink.ct_depth_history --since <first day> --verify-only` (read-only; exit 0 = no stream-day has
   fewer rows in `market.ct_depth` than keys in `agg_dom`; "extra" lines are bus-only rows and are fine).
5. **Event Hub ingestion.** With no `SINK=both`/`eventhub` collector left (`grep -H '^SINK' /etc/ctrader-collector/*.env`
   shows only `bus`), nothing sends to Event Hub. The Eventstream `dom_stream` and Eventhouse `dom_ctrader` (with
   `agg_dom`, `dom_book_snapshot`, `metrics_5m`) are Fabric items: pausing or deleting them is done in the Fabric UI
   by the owner (deletion needs the owner's final OK; the history is already in `market.ct_depth`). Eventhouse status:
it receives nothing, and the owner plans to retire it once nothing reads it; code that still reads Kusto is
`webapp/build_vap.py`, `webapp/export_vap_run.py`, `tools/trade_warehouse` (`--quotes kusto`, the default of
`scorecard` and `report`), `tools/fabric_sink/ct_depth_history.py` and `archive.py`, `research/leadlag`,
`research/binance1m`, `research/binance_wide`, and the bot's `kql-check` / `qdb-check --against-kql`.
6. **Leftover bus consumer.** The retired `es_forwarder` durable on `MD_CTRADER` is not provisioned any more but
   `provision()` never deletes. It is already gone on this host (`python -m dataplane status` lists no `es_forwarder`
   consumer). The idle Python `MD_CTRADER/qdb_writer` durable remains, with its backlog of unwritten messages
   (the Rust `ct_writer` is the live consumer); delete it only after a deliberate decision. The command that
   removes a durable, kept for reference (root, read-write on the bus):
   ```bash
   cd /root/axioma-analytics && venv/bin/python -c "import asyncio, nats
   async def m():
       nc = await nats.connect('nats://127.0.0.1:4222'); js = nc.jetstream()
       print(await js.delete_consumer('MD_CTRADER', 'es_forwarder')); await nc.close()
   asyncio.run(m())"
   ```

---

## 6. cTrader access tokens (collectors and bots)

**Flow.** One token pair per account lives in `/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json`
(axioma:axioma 0600; fields `accessToken`, `refreshToken`, `expiresIn`, `obtained_at_epoch`, `account_id`,
`is_live`, `broker`, `trader_login`). The admin page writes it (OAuth callback); `token-refresh-accounts.timer`
(daily 00:00 + up to 1 h random delay, user axioma, `python -m token_refresh --accounts`; `deploy/token-refresh-accounts.timer`) refreshes every pair with
less than **72 h** left (`admin_app/account_tokens.py` `THRESHOLD_S`; two runs can be 25 h apart, so 72 h gives at
least two attempts before expiry) and writes the new pair under an exclusive flock on `<id>.json.lock`.

- **Collectors** (`ctrader-collector@`) read the access token from that file at every start (shared flock, read
  only, never refresh; `ctrader_collector/README.md` "Access token"). The env `access_token` is used only when the
  account has no store file, or when the env file sets `TOKEN_SOURCE=env`. A rejected or invalidated token
  (including the invalidation cTrader sends after a refresh) makes the collector exit 1; systemd restarts it 10 s
  later on the store's token (about 10-20 s of missing data). Every 10 min it also checks the store and, if its own
  token expires within 1 h and the store already holds a newer one, exits 0 to switch before expiry.
- **Bots** with `[execution] account` read the same file at every handshake and refresh over their own connection
  only when the broker rejects the token and the file still holds the pair they used
  (`ctrader_autotrade/autotrade/account_store.py`). Every bot config has `[execution] account = "48664595"`; the
  bot's `.env` then needs only `clientID` and `clientSecret` (plus `KUSTO_*` / `AZURE_*` for a `source = "kql"`
  instance, which no current bot uses) and no longer reads `access_token`, `refresh_token`,
  `access_token_expires_in`, `obtained_at_epoch` or `ctidTradeAccountId`.
- **Tick backfill** (`tools/ctrader_backfill`, daily 03:23, root) takes the access token from the same file for the
  env file's `ctidTraderAccountId` (read only, shared flock; the env `access_token` only when there is no store
  file or `TOKEN_SOURCE=env`) and logs `access token from account store ... fingerprint <fp>`. It runs as root, which
  reads the 0700 store dir. Its default account is 48449283 (live host, XAUUSD 41), env file
  `/etc/ctrader-collector/icmarketssc-48449283-XAUUSD.env`.
- **Legacy copies are gone.** The static token lines in `ctrader_autotrade/.env` and `/etc/ctrader-collector/*.env`,
  the legacy stores `/etc/axioma/tokens/{collector,autotrade}.json` and the `token-refresh-collector` /
  `token-refresh-autotrade` units were removed on 2026-11-23 (SYSTEM_MAP section 4). Their unit files remain in
  `deploy/` (`token-refresh-collector.*`, `token-refresh-autotrade.*`) and `token_refresh.py --consumer` still
  exists, for the rollback lever below only.

**Check** (no token values; fingerprints only):

```bash
systemctl list-timers token-refresh-accounts.timer --no-pager
cat /etc/axioma/tokens/accounts/48449283.status.json            # last_attempt, ok, error_class
journalctl -u 'ctrader-collector@*' --since today --no-pager | grep -E 'access token|RESTART|FATAL'
```

The collector's start line reads `access token from account store /etc/axioma/tokens/accounts/<id>.json fingerprint
<fp>, expires <UTC>`; the admin page shows the store's expiry.

**Stale store** (journal: `the account store still holds the rejected token` or `holds no newer token`): refresh the
account by hand, `cd /root/axioma-analytics && sudo -u axioma venv/bin/python -m token_refresh --accounts --force`
(or reconnect the account on the admin page). The collector picks the new token up at its next restart (within 10 s
when it is in the reject loop).

**Force the old env token** (rollback lever, root; only while the env file still holds the token lines): add `TOKEN_SOURCE=env` to
`/etc/ctrader-collector/<instance>.env` and restart the instance; remove the line to return to the store.

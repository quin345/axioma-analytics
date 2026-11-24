# Operations runbook: symbols and bots

How to add a symbol to a collector, switch a trading bot off, and change the symbol a bot trades. Every command
runs as root on the host. Paths are real as of 2026-11-23; the current list of services is in
[SYSTEM_MAP.md](SYSTEM_MAP.md). Never print or copy `.env` or `/etc/ctrader-collector/*.env` (they hold secrets):
edit single lines with `sed`, and read only key names.

Rule of the repo (CLAUDE.md): a change to a file in the repo is made in its own git worktree and merged to `main`;
`/etc` files are edited in place. Production runs from `/root/axioma-analytics`, so a code or config change takes
effect only after it is merged and the service restarted.

Services and state dirs of the bots:

| Instance | systemd unit | Config | State dir (`ctrader_autotrade/`) |
|---|---|---|---|
| ax5m | `ctrader-autotrade` | `config.toml` | `state/` |
| ax1m | `ctrader-autotrade-1m` | `config.1m.toml` | `state/ax1m` |
| ax15m | `ctrader-autotrade-15m` | `config.15m.toml` | `state/ax15m` |
| ax30m | `ctrader-autotrade-30m` | `config.30m.toml` | `state/ax30m` |
| ax1h | `ctrader-autotrade-1h` | `config.1h.toml` | `state/ax1h` |
| ax5m-bn | `ctrader-autotrade-5m-bn` | `config.5m-bn.toml` | `state/ax5m-bn` |
| ax1m-bn | `ctrader-autotrade-1m-bn` | `config.1m-bn.toml` | `state/ax1m-bn` |
| ax15m-bn | `ctrader-autotrade-ax15m-bn` | `config.ax15m-bn.toml` (deploy page, untracked) | `state/ax15m-bn` |

Since 2026-11-23 the cTrader market data comes from **one collected account, 48449283** (icmarketssc, live login,
bus-only); every bot trades on the DEMO account 48664595 and takes its signal from 48449283 through `[signal]`.

---

## 1. Add a symbol to the Binance collector

One systemd instance per symbol: `binance-collector@<SYMBOL>` (the instance name is the Binance USD-M futures
symbol, e.g. `SOLUSDT`). The unit sets `BINANCE_SYMBOLS=%i` and reads `/etc/binance-collector/<SYMBOL>.env`.

**Normal way: the admin page.** On `/admin/collectors` ("Add a collector") type the symbol and press *Add Binance
collector*. The admin app checks Binance exchangeInfo (a TRADING USD-M perpetual; near names are suggested when it is
not), then the root helper `binance-collector-ctl` writes the env file (`SINK=bus`), enables the unit and rolls it back
if it fails or restarts within 15 s. The same page stops (disable --now, env kept), starts and removes (typed name;
env file and drop-in archived under `/root/axioma-archive/`) collectors; Stop and Remove are refused while a running
bot takes its signal from the collector. Install: `deploy/admin-app/INSTALL.md` ("Binance collector control").
Still do steps 3 (CPU drop-in for busy symbols, then `systemctl restart binance-collector@<SYMBOL>`), 6-9 by hand.

**Fallback: by hand** (when the admin app or the helper is unavailable):

1. **Check the symbol exists**
 as a USD-M perpetual: `curl -s https://fapi.binance.com/fapi/v1/exchangeInfo | grep -o '"symbol":"SOLUSDT"'`.
2. **Create its env file** from a working one: `cp /etc/binance-collector/XAUUSDT.env /etc/binance-collector/SOLUSDT.env`
   and confirm it holds `SINK=bus` (the single-write path since 2026-11-21): `grep -H '^SINK' /etc/binance-collector/SOLUSDT.env`.
3. **Busy symbols need more CPU.** The default unit has `CPUQuota=50%`. A symbol as busy as BTCUSDT or ETHUSDT
   (about 1 k book-ticker updates per second) was throttled at 50 % and stalled the bus publisher, so give it a drop-in:
   ```bash
   mkdir -p /etc/systemd/system/binance-collector@SOLUSDT.service.d
   printf '[Service]\nCPUQuota=150%%\n' > /etc/systemd/system/binance-collector@SOLUSDT.service.d/cpu.conf
   systemctl daemon-reload
   ```
   Quiet symbols (gold, silver) are fine with the default.
4. **Start and enable:** `systemctl enable --now binance-collector@SOLUSDT`.
5. **Nothing else in the pipeline changes.** The symbol is a column; the writer, the Fabric shipper, the table
   schemas, the DEDUP keys and the bus subjects (`md.binance.>`) already cover any symbol. The status page finds
   `binance-collector@` units by itself.
6. **Verify** (after a minute):
   ```bash
   journalctl -u binance-collector@SOLUSDT -n 20 --no-pager          # "starting ... sink=bus", "sink stats" with md_acked rising
   curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select count(), max(ts) from bn_book_ticker where symbol='SOLUSDT'"
   cd /root/axioma-analytics && venv/bin/python -m dataplane status   # qdb_writer and fabric_shipper pending near 0
   ```
7. **Watch capacity.** Each busy symbol adds QuestDB commits. Compare before and after: `uptime`,
   `docker stats --no-stream`, and the writer's `visible_ms_p50_p99` (limit 500 ms p99) in
   `journalctl -u dataplane-qdb-writer`. Measured cost on 2026-11-21: about 7-14 % of one core per active collector.
8. **To see it in the webapp**, add it to `SYMBOLS` in `webapp/binance_source.py` (asset class, `historical: False`) and,
   if a cTrader twin exists, to `PAIRS` (broker, account, cTrader symbol id, name). That is a code change: worktree,
   tests, merge, `systemctl restart axioma`. The terminal reads `/api/symbols`, so no frontend rebuild is needed.
9. **Docs:** update the service row in `SYSTEM_MAP.md` and add a CHANGELOG entry.

**Remove a symbol:** Stop on `/admin/collectors` (or by hand `systemctl disable --now binance-collector@SOLUSDT`; keep
the env file if you may restart it); Remove there archives the env file and drop-in.
History stays in Fabric (`market.bn_*`); QuestDB drops its copy within 47 h. Remove it from `SYMBOLS` in the webapp or
mark it `historical: True` (as XAGUSDT and PAXGUSDT are).

---

## 2. Add a symbol to the cTrader collector

One systemd instance per broker, account and symbol: `ctrader-collector@<broker>-<account>-<SYMBOL>`, for example
`ctrader-collector@icmarketssc-48449283-EURUSD` (48449283 is the collected account since 2026-11-23). The instance
name must equal `<broker>-<account>-<symbols joined by +>` (it is also the bus producer id). The unit runs the
collector from `/root/axioma-analytics/ctrader_collector/` (vendored; `/root/data-mining-project/collector/` is the
identical original).

1. **Create its env file** from the sibling of the same account (it holds the app credentials and settings, so
   copy it, do not print it; the access token itself comes from the account store, section 6):
   `cp /etc/ctrader-collector/icmarketssc-48449283-BTCUSD.env /etc/ctrader-collector/icmarketssc-48449283-EURUSD.env`
2. **Set the symbol name.** Edit only the `symbols=` line, using the symbol name exactly as the cTrader account
   spells it (the collector stops with `Symbol 'X' not found on this account` otherwise):
   `sed -i 's/^symbols=.*/symbols="EURUSD"/' /etc/ctrader-collector/icmarketssc-48449283-EURUSD.env`
   and confirm `SINK=bus` (`grep -H '^SINK' ...`): the bus is the only path (Event Hub / Kusto retired 2026-11-23).
3. **Start and enable:** `systemctl enable --now ctrader-collector@icmarketssc-48449283-EURUSD`. The unit allows
   25 % CPU and 256 MB; that is enough for one symbol.
4. **Verify:**
   ```bash
   journalctl -u ctrader-collector@icmarketssc-48449283-EURUSD -n 30 --no-pager   # "Resolved symbols: {'EURUSD': <id>}", "starting ... sink=bus", bus stats with depth_acked rising
   curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select broker, account, symbol_id, count(), max(ts) from ct_depth group by broker, account, symbol_id"
   ```
   The `Resolved symbols` line gives the numeric symbol id you will need elsewhere. Rows reach QuestDB
   `ct_depth`/`ct_spot` and Fabric `market.ct_depth` with no pipeline change (keys are account plus symbol id).
   Add the stream to `deploy/ctrader_streams.toml` (labels for the admin deploy page and the status page) with all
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
8. **Restart cost:** restarting a collector drops about 10-20 s of events for that symbol.
9. **Docs:** SYSTEM_MAP service row and a CHANGELOG entry.

**Remove a symbol:** `systemctl disable --now ctrader-collector@<instance>`, then mark the stream
`retired = "<date>"` in `deploy/ctrader_streams.toml` (the status page shows it n/a instead of down, the deploy page
stops offering it). Keep the env file if a tool still uses its credentials (the tick backfill reads
`icmarketssc-48664595-XAUUSD.env`). Do not remove a stream a bot's `[signal]` still reads (its data would go stale and
the bot would stop entering).

---

## 3. Turn off a trading bot

Pick the level you need. All bots are on the demo account and hold their own journal in their state dir, so
stopping a bot never loses history. Use the table at the top for unit and state-dir names.

**A. Pause new entries only (the bot keeps running and still exits open positions on schedule):**
```bash
touch /root/axioma-analytics/ctrader_autotrade/state/ax1m/PAUSE        # resume: rm that file
```

**B. Stop the bot cleanly** (preferred when it is flat; `close_on_shutdown = true` in every config means a stop
flattens any open position, which closes a forward-test trade early):
```bash
cd /root/axioma-analytics/ctrader_autotrade
flat() { .venv/bin/python -c "import sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'/autotrade.db?mode=ro', uri=True); print(sys.argv[1], c.execute('SELECT symbol_id, to_state FROM transitions WHERE id IN (SELECT max(id) FROM transitions GROUP BY symbol_id)').fetchall())" "$1"; }
flat state/ax1m                   # want every symbol IDLE or CLOSED; for ax5m the dir is just `state`
systemctl stop ctrader-autotrade-1m
systemctl disable ctrader-autotrade-1m    # only if it must stay off after a reboot
```
Turn it back on: `systemctl enable --now ctrader-autotrade-1m`. The journal, parity and risk history continue where
they stopped.

**C. Emergency stop** (cancel its orders, flatten, exit with code 0 so systemd does not restart it):
```bash
touch /root/axioma-analytics/ctrader_autotrade/state/ax1m/KILL
```
To re-arm: `rm state/ax1m/KILL && .venv/bin/autotrade --config config.1m.toml kill-reset && systemctl start ctrader-autotrade-1m`
(deleting `KILL` alone is not enough; the loss limits are recomputed from the journal. The no-config command acts on
ax5m.)

Notes: the trade-warehouse sync and reports keep reading a stopped bot's journal (no new rows). If a bot is retired for
good, remove it from the cron lists (`/etc/cron.d/axioma-trades-report`) and from SYSTEM_MAP section 5.
Other bots are unaffected; they share the account but label every order with their own name.

**D. Delete an instance (admin page, /admin/instances; or `sudo autotrade-ctl delete-check|delete <name>`).** Needs the
unit stopped, no instance lock, and 0 positions / 0 orders at the broker. Config, unit, state and logs move to
`/root/axioma-archive/<name>-<UTC>/` (nothing is destroyed). This works for the default instance ax5m too: its
`state/` and `logs/` hold the other instances' dirs, so only `config.toml`, `ctrader-autotrade.service` and the
top-level regular files of `state/` and `logs/` (autotrade.db and its -wal/-shm, CONTROL.json, INSTANCE.json,
instance.lock, kill_*.json) are archived; sub-directories stay. `ax5m` and its old label `axq-poc4h-v1` stay reserved
names (no deploy can reuse them). Afterwards `autotrade` without `--config` stops with "config.toml not found; pass
--config". Then: `git rm` the moved tracked config (`config.toml`) in the main checkout and remove the instance's
lines from `/etc/cron.d/axioma-trades-report` and `axioma-trades-live` (a cron line naming a missing config would
run the defaults, i.e. report on ax5m's name; see CHANGELOG 2026-11-23).

---

## 4. Change the symbol a bot trades

The symbol list is in the bot's config file (`symbols = [...]`, plus an `[aliases]` entry that maps each symbol to
the names the broker may use). Example: make ax1m trade `["BTCUSD"]` only, or swap in `EURUSD`.

**Prerequisites (check first)**
1. **The symbol is being collected** (section 2) and has history: the bots need warm-up bars (1m about 3 h, 5m 16.5 h,
   15m 16 h, 30m 22 h, 1h 34 h). QuestDB holds 47 h and is the only source (`source = "questdb"`, no KQL), so a
   brand-new symbol trades only after its warm-up period has been collected. Add its `[signal]` entry
   (`SYMBOL = { venue = "ctrader", account = "48449283", symbol_id = <id> }`) and check coverage:
   `cd ctrader_autotrade && .venv/bin/autotrade --config config.1m.toml data-check --minutes 60 --verify`.
2. **The broker resolves the symbol:** `.venv/bin/autotrade --config config.1m.toml probe` is read-only and prints, for each
   configured symbol, digits, lot, min, step and max volume and the spread. Run it after editing the symbols
   in a scratch copy of the config, or after the change, before the first slot.
3. **Sizing and limits fit the new symbol.** `base_size_x_min` (a multiple of the broker minimum volume),
   `max_positions` (at most the number of symbols), `max_trades_day`, `stop_k` and `spread_guard_x_median` were set and
   researched for XAUUSD and BTCUSD only. A new symbol is untested: demo account only, small size, and review its
   first week in `autotrade trades-report`.
4. **ax5m-bn is different:** it trades exactly one cTrader symbol, and the Binance data symbol is `[data] binance_symbol`
   (BTCUSDT for BTCUSD). Change both together, and the pair must be collected (a `binance-collector@` for the Binance
   side).

**Procedure**
1. Make a worktree: `git worktree add .claude/worktrees/bot-symbol -b chore/bot-symbol main`.
2. Edit `ctrader_autotrade/config.<tf>.toml`: `symbols = [...]`, the `[aliases]` line for each symbol, and the limits
   from prerequisite 3.
3. Run the bot tests from the worktree: `cd ctrader_autotrade && .venv/bin/python -m pytest -q` (the venv lives in the
   main checkout; run it from the worktree directory).
4. Commit, merge to `main`, remove the worktree.
5. **Restart only when the bot is flat** (check with the `flat()` helper in section 3). A position in a symbol you
   remove would no longer be managed. The restart time is the moment the change takes effect; record it.
   `systemctl restart ctrader-autotrade-1m`
6. **Verify** over the next two slots:
   ```bash
   journalctl -u ctrader-autotrade-1m --since '-5min' -o cat --no-pager | grep -E 'warm-up|subscribed|slot '
   ```
   Look for `trade 48664595 EURUSD, signal ctrader 48449283 id <id>`, `warm-up EURUSD: N buckets` (not 0),
   `subscribed to spots for [...]`, and a `slot` line per symbol with `data=qdb` instead of `qdb_stale` or `qdb_gap`.
7. **Docs:** update the autotrade-instances table in SYSTEM_MAP section 5 and add a CHANGELOG entry with the restart time.

State carried over: the journal keeps the old symbol's rows; nothing needs migrating. To go back, restore the old
`symbols` line, merge, and restart when flat.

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
   by the owner (deletion needs the owner's final OK; the history is already in `market.ct_depth`).
6. **Leftover bus consumer.** The retired `es_forwarder` durable on `MD_CTRADER` is not provisioned any more but
   `provision()` never deletes; remove it once (root, read-write on the bus):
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
(daily 00:00 + up to 1 h random delay, user axioma, `python -m token_refresh --accounts`) refreshes every pair with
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
  (`ctrader_autotrade/autotrade/account_store.py`). Since 2026-11-23 every bot config (`config*.toml`, all eight)
  has `[execution] account = "48664595"`; the bot's `.env` then needs only `clientID` and `clientSecret` (plus
  `KUSTO_*` / `AZURE_*` for a `source = "kql"` instance) and no longer reads `access_token`, `refresh_token`,
  `access_token_expires_in`, `obtained_at_epoch` or `ctidTradeAccountId`.
- **Tick backfill** (`tools/ctrader_backfill`, daily 03:23, root) takes the access token from the same file for the
  env file's `ctidTraderAccountId` (read only, shared flock; the env `access_token` only when there is no store
  file or `TOKEN_SOURCE=env`) and logs `access token from account store ... fingerprint <fp>`. It runs as root, which
  reads the 0700 store dir. Its default account is 48449283 (live host, XAUUSD 41), env file
  `/etc/ctrader-collector/icmarketssc-48449283-XAUUSD.env`.
- **Retiring the static copies.** The token lines (`access_token`, `refresh_token`, `access_token_expires_in`,
  `obtained_at_epoch`) in `ctrader_autotrade/.env` and in `/etc/ctrader-collector/*.env`, and the legacy stores
  `/etc/axioma/tokens/{collector,autotrade}.json` (+ `.lock`, `.migrated.json`), are read by nothing once the bots
  and the backfill run on this change; delete them (commands in CHANGELOG 2026-11-23). The disabled
  `token-refresh-collector` / `token-refresh-autotrade` timers only drive the legacy `--consumer` mode and can be
  removed.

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

# Operations runbook: symbols and bots

How to add a symbol to a collector, switch a trading bot off, and change the symbol a bot trades. Every command
runs as root on the host. Paths are real as of 2026-11-22; the current list of services is in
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

---

## 1. Add a symbol to the Binance collector

One systemd instance per symbol: `binance-collector@<SYMBOL>` (the instance name is the Binance USD-M futures
symbol, e.g. `SOLUSDT`). The unit sets `BINANCE_SYMBOLS=%i` and reads `/etc/binance-collector/<SYMBOL>.env`.

1. **Check the symbol exists** as a USD-M perpetual: `curl -s https://fapi.binance.com/fapi/v1/exchangeInfo | grep -o '"symbol":"SOLUSDT"'`.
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

**Remove a symbol:** `systemctl disable --now binance-collector@SOLUSDT` (keep the env file if you may restart it).
History stays in Fabric (`market.bn_*`); QuestDB drops its copy within 47 h. Remove it from `SYMBOLS` in the webapp or
mark it `historical: True` (as XAGUSDT and PAXGUSDT are).

---

## 2. Add a symbol to the cTrader collector

One systemd instance per broker, account and symbol: `ctrader-collector@<broker>-<account>-<SYMBOL>`, for example
`ctrader-collector@icmarketssc-48664595-EURUSD`. The instance name must equal `<broker>-<account>-<symbols joined
by +>` (it is also the bus producer id). The collector code is in `/root/data-mining-project/collector/`.

1. **Create its env file** from the sibling of the same account (it holds the account token and Event Hub
   settings, so copy it, do not print it):
   `cp /etc/ctrader-collector/icmarketssc-48664595-BTCUSD.env /etc/ctrader-collector/icmarketssc-48664595-EURUSD.env`
2. **Set the symbol name.** Edit only the `symbols=` line, using the symbol name exactly as the cTrader account
   spells it (the collector stops with `Symbol 'X' not found on this account` otherwise):
   `sed -i 's/^symbols=.*/symbols=EURUSD/' /etc/ctrader-collector/icmarketssc-48664595-EURUSD.env`
   Leave `SINK=both` while Eventhouse is still fed (Event Hub **and** bus). After the Eventhouse is retired the value
   becomes `bus`.
3. **Start and enable:** `systemctl enable --now ctrader-collector@icmarketssc-48664595-EURUSD`. The unit allows
   25 % CPU and 256 MB; that is enough for one symbol.
4. **Verify:**
   ```bash
   journalctl -u ctrader-collector@icmarketssc-48664595-EURUSD -n 30 --no-pager   # "Resolved symbols: {'EURUSD': <id>}", "starting ... sink=both", bus stats with depth_acked rising
   curl -s -G 127.0.0.1:9000/exec --data-urlencode "query=select account, symbol_id, count(), max(ts) from ct_depth group by account, symbol_id"
   ```
   The `Resolved symbols` line gives the numeric symbol id you will need elsewhere. Rows reach Kusto `agg_dom`, QuestDB
   `ct_depth`/`ct_spot` and Fabric `market.ct_depth` with no pipeline change (keys are account plus symbol id).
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

**Remove a symbol:** `systemctl disable --now ctrader-collector@<instance>`. Do not remove a symbol a bot still
trades (its data would go stale and the bot would stop entering).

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

---

## 4. Change the symbol a bot trades

The symbol list is in the bot's config file (`symbols = [...]`, plus an `[aliases]` entry that maps each symbol to
the names the broker may use). Example: make ax1m trade `["BTCUSD"]` only, or swap in `EURUSD`.

**Prerequisites (check first)**
1. **The symbol is being collected** (section 2) and has history: the bots need warm-up bars (1m about 3 h, 5m 16.5 h,
   15m 16 h, 30m 22 h, 1h 34 h). QuestDB holds 47 h and the bots' `source = "auto"` fills anything older from KQL, so a
   brand-new symbol trades only after its warm-up period has been collected. Check coverage:
   `cd ctrader_autotrade && .venv/bin/autotrade --config config.1m.toml qdb-check --hours 6 --symbol-ids <id>`.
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
   Look for `warm-up EURUSD: N buckets` (not 0), `subscribed to spots for [...]`, and a `slot` line per symbol with
   `data=qdb` (or `kql` on fallback) instead of `qdb_stale` or `qdb_gap`.
7. **Docs:** update the autotrade-instances table in SYSTEM_MAP section 5 and add a CHANGELOG entry with the restart time.

State carried over: the journal keeps the old symbol's rows; nothing needs migrating. To go back, restore the old
`symbols` line, merge, and restart when flat.

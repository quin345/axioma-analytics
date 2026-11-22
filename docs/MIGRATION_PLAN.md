# Migration plan: prototype workstation to a production host

Status: plan (2026-11-22). Nothing here is executed. It describes how to move the whole system off the
current single Vultr VM (8 vCPU, 30 GB RAM, 600 GB disk) to a production environment with no data gap and
no double trading. The current state is in [SYSTEM_MAP.md](SYSTEM_MAP.md); the design in
[DATA_PLATFORM.md](DATA_PLATFORM.md); day-to-day procedures in [OPERATIONS.md](OPERATIONS.md).

## 1. What makes this move easy, and what makes it risky

Easy:
- **No bulk data copy.** Fabric SQL (`axioma-research`) is the permanent store. QuestDB holds only the last
  47 h and the bus (NATS) 72 h, both rebuilt by running the collectors on the new host.
- **Data writes are idempotent.** QuestDB tables use DEDUP UPSERT KEYS and Fabric tables use `IGNORE_DUP_KEY`
  primary keys, so two hosts can collect the same stream at the same time without corrupting anything.
- **Everything is systemd units + env files + cron**, no hand-run processes. Deployment is "merge to main,
  restart".

Risky:
- **Two bots on one cTrader account.** Only one instance may trade per account and label. A second copy
  started "to test" can open duplicate positions. The cutover below is strictly stop-old-then-start-new, per bot.
- **Host-only configuration.** Several things live only on this machine, not in git: `/etc/*` env files
  (secrets), systemd drop-ins (`cpu.conf`, `priority.conf`, `fabric.conf`), the `docker run` commands for
  QuestDB and NATS, QuestDB server config, the nginx site `axioma`, the TLS certificate, cron files as
  installed, and `/root/axioma-premerge-backup-20261120/`. Phase 1 captures them.
- **One unpushed repository.** `/root/data-mining-project` (the cTrader collector) has a local merge that
  was never pushed. Push it (or archive it) before anything else, or the new host cannot build it.
- **Fabric trial.** The capacity ends about 2027-01-16. Buy an F SKU first or the migration lands on a dead
  database.
- **Eventhouse is still a fallback** for the bots. Migrating it would drag Kusto dependencies along.

## 2. Decisions needed from the owner (before phase 0 ends)

| # | Decision | Options | Recommendation |
|---|---|---|---|
| M1 | Target | same provider larger VM / another cloud VM / two nodes (collect + trade) | One VM first, sized like today (8 vCPU, 32 GB, NVMe); split later. Today's load is 9 to 12 on 8 cores, so add headroom: 16 vCPU. |
| M2 | Region | near Binance futures (Tokyo or Singapore) vs near the cTrader/IC Markets servers vs near Fabric (Southeast Asia) | Measure round-trip times from candidates to `fstream.binance.com`, the cTrader host and the Fabric endpoint, then choose; collector latency and bot order latency matter more than the web app. |
| M3 | Demo or live | stay on the demo account vs go live at the same time | Migrate on demo first. Going live is a separate, later step (needs `allow_live_host`, risk review, loss limits; the daily loss limit is currently unlimited). |
| M4 | Secrets | `.env` files as today vs a secrets manager | Keep files (root, 0600) for the first move; move to a manager in a later pass. |
| M5 | Access | public nginx on 80/443 as today vs private behind VPN/Cloudflare Access | Put the web app behind an access gate; it exposes trading state. |
| M6 | Order | finish Eventhouse retirement first, or migrate first | Retire first (P5 cutover, 2026-11-24 onward), so Kusto is not carried over. |

## 3. Phases

### Phase 0: Prepare (no change to production)
1. Push `data-mining-project` (needs an owner decision on where; this session can push only this repo).
2. Buy the Fabric F SKU, or confirm the trial end date is beyond the move.
3. Finish the pending bot move to QuestDB (`source = "auto"`) and the P5 cutover; decide Eventhouse retirement.
4. Measure latencies (M2), pick the target, order it.
5. Write down the maintenance window. Gold (XAUUSD) is closed from Friday about 22:00 UTC to Sunday about
   22:00 UTC, which is the best window for the bot cutover. BTCUSD trades all week, so the BTC legs must be
   flat (they are checked by the flat-restart helper) at that moment.

### Phase 1: Make the prototype reproducible
Goal: a new host can be built from git plus a secrets bundle, with no step remembered from memory.
- Add to the repo under `deploy/host/`: the systemd drop-ins, the `ctrader-autotrade.service` copy, env
  **templates** (keys only, no values) for `/etc/binance-collector`, `/etc/ctrader-collector`,
  `/etc/dataplane`, the `docker run` lines (or a compose file) for `questdb` (10.1.0, ports bound to
  127.0.0.1, `/var/lib/questdb`) and `nats` (2.15.2, `deploy/nats/nats-server.conf`, `/var/lib/nats`), QuestDB
  server config, the nginx site, logrotate and cron files, and a `bootstrap.sh` that installs packages,
  Python venvs, pnpm build, users, directories and units, then prints what is still manual.
- Drift check: diff `/etc/systemd/system`, `/etc/cron.d`, `/etc/logrotate.d` and `docker inspect` output against
  `deploy/` and fix the repo until the diff is empty.
- A secrets inventory (names only): cTrader OAuth client/token/refresh per account, Fabric service principal
  or login, Binance (none needed for public streams), Flask secret, any API keys in `.env`. Plan how each is
  moved (encrypted transfer, never through git or chat).
- Restore test: build the bootstrap in a scratch VM and run the unit tests there.

### Phase 2: Stand up the new host in shadow
1. Run `bootstrap.sh`, start `nats` and `questdb`, create the streams and tables with the repo tools
   (`python -m dataplane ...`, `qdb_recreate`).
2. Start the **collectors, qdb_writer and fabric_shipper** on the new host. Do **not** start any bot, any
   `autotrade` unit, or the cTrader trade connection. Two writers into Fabric are safe (primary keys ignore
   duplicates), but give the new shipper its own `ship_offset` consumer name so offsets do not clash.
3. Let it collect for at least 3 days including one weekend. Compare old and new with the existing check
   tools (`check_p3`, `check_p4`, `check_p5`, `check_p9`) and row counts per minute: counts, keys and gaps
   must match; the visibility p99 (< 500 ms) must hold on the new hardware.
4. Run the web app on the new host against the new QuestDB and Fabric (read-only view). Compare `/api/compare`
   and `/api/status` against the old host. Do not enable the trade-report cron there yet.
5. Dry-run bots: `autotrade` in `DRY_RUN` mode with a separate state directory and **no** broker order
   permission is not possible on a shared account, so only run `qdb-check` and `data-check` there.

Exit gate: 3 days parity, no confirmed gaps, resource use under 60 % of the new host, backups verified.

### Phase 3: Bot cutover (weekend window, one bot at a time)
For each of ax1m, ax5m, ax15m, ax30m, ax1h, ax5m-bn:
1. On the old host, wait until flat (journal's last transition per symbol is IDLE or CLOSED; the
   `flat_restart.sh` helper does this check), then `touch state/PAUSE` and stop the unit
   (`close_on_shutdown = true` flattens anything left).
2. Verify on the broker side that no position with this bot's label remains (a probe command or the cTrader
   UI). The broker is the source of truth, not the journal.
3. Copy the state directory consistently: SQLite journals with `sqlite3 .backup` (or stop first, then copy
   including `-wal`/`-shm`), `INSTANCE.json`, and the config. The `instance.lock` is per host.
4. Start the unit on the new host. Check: it connects, logs the bar warm-up from QuestDB (needs the 240 min
   window, so start at least 4 h after the new QuestDB began collecting), no `data_source` fallback events.
5. Record the time in `docs/DATA_SOURCE_TRANSITIONS.md` (a new "host" column) and keep the old unit **disabled
   but intact** (`systemctl disable`, state directory frozen) until phase 5.
Rollback of one bot: stop the new unit, copy its state back, start the old unit. Never run both.

### Phase 4: Everything else, then DNS
1. Enable the cron files on the new host (flat export, trades report, live trades report, warehouse) and
   disable them on the old one the same minute (the exports write the same Fabric tables; keep one writer).
2. Move the web app: copy `webapp/data/axioma.db` (SQLite `.backup`, 29 MB), copy `ctrader_autotrade/reports`
   or regenerate them, switch the DNS record (lower the TTL to 60 s a day earlier). TLS: new certificate or
   transferred one.
3. Stop the old collectors, writer and shipper only after the new ones have run through one full report
   cycle (the 00:20 UTC job).

### Phase 5: Soak and decommission
- Keep the old VM powered and untouched for 7 days (rollback target), then snapshot it and delete.
- After the soak: remove the Eventhouse and Eventstream (owner OK needed), remove the old host's secrets,
  rotate the cTrader tokens and the Fabric credential, since both hosts held them.

## 4. Backups and recovery (set up in phase 1, required before phase 3)
| Item | Method | Frequency | Restore target |
|---|---|---|---|
| Fabric SQL | Fabric's own point-in-time restore; confirm retention | built in | minutes |
| Bot journals and state | `sqlite3 .backup` + rsync off-host | hourly | minutes |
| `axioma.db` | `.backup` + off-host | daily | minutes |
| QuestDB | none needed (rebuilt from bus and Fabric); a disk snapshot is a convenience | weekly snapshot | hours |
| NATS | none (72 h window); if the host is lost the gap is bounded by the collectors' reconnect | none | n/a |
| Host config and secrets | git `deploy/host/` + encrypted secrets bundle | on change | the bootstrap |

Recovery target after losing the host: new VM, bootstrap, restore secrets, start collectors (data gap = time
to rebuild), restore journals, bots restart flat-only.

## 5. Monitoring to have before cutover
- Alerts on: collector start events, `dp_gap` confirmed gaps, writer visibility p99, shipper lag
  (`meta.ship_offset` vs stream head), bot heartbeat, `state/KILL`, open positions with no running bot,
  disk usage per volume, Fabric trial/SKU expiry.
- The existing status page (`/status`) already shows most of these; wire its failures to a notifier.

## 6. Risks and mitigations
| Risk | Mitigation |
|---|---|
| Duplicate trading during cutover | One bot at a time, stop-verify-copy-start; broker-side position check; old unit disabled |
| Missing config on the new host | Phase 1 drift check; bootstrap run in a scratch VM first |
| Data gap during the move | Collect in parallel on both hosts for 3+ days; dedup keys make it safe |
| New host slower than expected | Visibility p99 gate in phase 2; keep the load margin (16 vCPU) |
| Fabric not reachable from the new region or IP | Test the connection in phase 0; check any firewall/allow list |
| Journals corrupted by a hot copy | Stop first, or `.backup`; verify with `PRAGMA integrity_check` |
| cTrader token invalidated by a second login | Refresh tokens are per account; do not start the new host's trader connection until the old one is stopped |
| Weekend window missed | Bots can also be moved on a weekday when flat; the process is the same, just shorter margins |

## 7. Rough effort and order
Phase 0 and 1: 2 to 3 working days (mostly capturing and testing host config). Phase 2: 3 to 4 days elapsed
(mostly waiting for parity data, little work). Phase 3 and 4: one weekend. Phase 5: 7 days of soak.
Earliest sensible start is after the Eventhouse retirement review (about 2026-11-24), so a realistic
cutover weekend is 2026-12-05/06 or the following one.

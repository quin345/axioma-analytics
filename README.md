# AXIOMA Analytics

Market microstructure analytics: a Flask API over the order-book feeds (cTrader depth and Binance USD-M
futures, collected through a NATS bus into QuestDB with Fabric as the permanent store), a React analytics
terminal, an admin app, the cTrader demo autotraders, and a product landing page (public; the rest is behind
the pilot login). What runs where is in [docs/SYSTEM_MAP.md](docs/SYSTEM_MAP.md); how to operate it is in
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Repository layout

```
.
├── run.py              # Local dev launcher (Flask's built-in server)
├── gunicorn.conf.py    # Production server settings (gunicorn on 127.0.0.1:8000)
├── vercel.json         # Vercel deployment (landing static + api/index.py), see "Deploying to Vercel"
├── api/                # Vercel function entry (index.py runs webapp/app.py) and its requirements.txt
├── deploy/             # systemd units and drop-ins, cron files, logrotate, NATS container script, admin app install notes
│                       #   (axioma.service is a reference unit: adjust User, paths and EnvironmentFile to the host)
├── dataplane/          # NATS JetStream bus tooling: streams, Python qdb-writer (OPS stream), fabric-shipper, QuestDB retention
├── rust/               # bn-collector, ct-collector (production collectors), bn-qdb-writer (binary of bn-writer and ct-writer)
├── binance_collector/  # Python Binance collector, kept for rollback; ops/binance_collector_ctl.py (root helper)
├── ctrader_collector/  # Python cTrader collector, kept for rollback; ops/collector_ctl.py (root helper)
├── ctrader_autotrade/  # cTrader demo autotrader (config.<name>.toml per instance); ops/autotrade_ctl.py (root helper)
├── admin_app/          # admin app (admin.axiomanalytics.info): cTrader ID login, collectors, bots, deploy, status
├── tools/              # fabric_sink, trade_warehouse, ctrader_backfill
├── webapp/             # Flask backend: API, page serving, cron jobs
│   ├── app.py          #   routes (pages + /api/*)
│   ├── config.py       #   environment-driven Config
│   ├── analytics.py    #   pure analytics (VAP, order flow, volatility, ...)
│   ├── queries.py      #   KQL builders (legacy Kusto path, only with WEBAPP_RAW_SOURCE=kusto or questdb)
│   ├── kusto_client.py #   Kusto reader (legacy; no new rows are written to Kusto)
│   ├── depth_source.py #   cTrader ct_depth from QuestDB (47 h) / Fabric market.ct_depth (WEBAPP_RAW_SOURCE)
│   ├── binance_source.py # Binance USD-M venue: QuestDB bn_* (47 h) + Fabric market.bn_* history
│   ├── db.py           #   local SQLite record store (webapp/data/, untracked)
│   ├── build_vap.py    #   volume-at-price job (reads Kusto; no cron entry on this host, see docs/volume-at-price.md)
│   ├── export_vap_run.py / sql_mirror.py  # daily Fabric SQL mirror
│   ├── export_flat.py  #   5-minute research table `metrics_5m` in axioma.db (docs/flat-export.md)
│   ├── snapshot_symbols.py
│   ├── load_symbols.py / symbols_manual.csv  # hand-maintained instrument names (symbol_manual)
│   ├── static/maintenance.html  # holding page (MAINTENANCE_MODE)
│   ├── static/login.html        # standalone sign-in page (/login)
│   └── tests/test_backend.py
├── terminal/           # React + Vite analytics terminal  -> served at /terminal/
├── landing/            # React + Vite product landing page -> served at /
├── research/           # Quant research pipeline over webapp/data/axioma.db (research/README.md)
└── docs/
    ├── SYSTEM_MAP.md   # what runs where (current state); CHANGELOG.md is the history
    ├── OPERATIONS.md   # runbook: collectors, bots, tokens
    ├── EXECUTION_PLAYBOOK.md
    ├── DATA_PLATFORM.md
    ├── volume-at-price.md
    ├── flat-export.md
    └── system-status.md
```

## Routes

Every route is behind the pilot login except the landing page and the ones
marked public (deny by
default: new routes and unknown paths need a session too). Signed-out page
requests redirect to `/login?next=<path>`; `/api/*` answers 401.

| Path | Serves |
| --- | --- |
| `/login` | Standalone sign-in page (public); redirects on if already signed in |
| `/` | Landing page (`landing/dist/index.html`, public) |
| `/assets/*` | Landing page bundle and images (public) |
| `/favicon.*`, `/icon-*.png` | Landing page icons (public) |
| `/terminal/` | Analytics terminal (holding page with 503 when `MAINTENANCE_MODE=1`) |
| `/terminal/*` | Terminal bundle, images and icons (built with `base: '/terminal/'`) |
| `/research/` | Published research report (`research/site/`, built by `research/studies/build_report.py`) |
| `/unavailable` | Holding page preview |
| `/api/status` | The status as JSON (see [System status](#system-status)); login required, or the admin app's localhost proxy call |
| `/analytics/` | Trade analytics page: a card per autotrader instance, day history with a cumulative P&L chart, one day's full report (read-only, linkable with `#i=<instance>&d=<YYYY-MM-DD>`) |
| `/api/analytics` | Instances found under the reports dir, each with its `index.json` (empty list when there is none) |
| `/api/analytics/<instance>/<YYYY-MM-DD>` | One day report (JSON schema in `ctrader_autotrade/README.md`, "Daily trades report"); 400 for a malformed name or date, 404 when absent |
| `/api/*` | JSON API used by the terminal (401 without a session) |
| `/api/compare` | Cross-venue comparison: a Binance perpetual against its paired cTrader instrument, both mids per 10 s bucket and the basis in bp (see [Binance venue](#binance-venue)) |
| `/api/login`, `/api/logout`, `/api/session` | Sign-in endpoints (public) |

## Binance venue

The Binance USD-M futures the collector records (Rust `rust/bn-collector`; the Python `binance_collector/` is kept
for rollback) are a second venue in the terminal, next to the cTrader order-book feed. `webapp/binance_source.py`
serves them.

- **Identity.** Broker `binance`, account `usdm`, symbol id = the exchange symbol: `BTCUSDT`, `ETHUSDT`,
  `XAUUSDT` are collected (one `binance-collector@<SYMBOL>` unit each, managed from the admin app's
  `/admin/collectors`). `XAUTUSDT`, `XAGUSDT` and `PAXGUSDT` are no longer collected; `XAGUSDT` and `PAXGUSDT` are listed
  as `... (historical)`. A collected symbol that is not in the list below (SOLUSDT today) is stored but not served
  by the webapp. The list is `binance_source.SYMBOLS` (a whitelist: it is the only way a symbol
  reaches SQL). `/api/symbols` appends them after the cTrader triples (with `venue`, `venueLabel`,
  `historical`, `pair`); `/api/asset-classes` counts them. Every per-instrument route takes them as
  `?symbol=BTCUSDT&account=usdm`.
- **Data.** Prices are plain decimals (no `PRICE_SCALE`), time is exchange time `ts`.
  `bn_book_ticker` (top of book) -> series, kpis, spread, volatility, acf, impact, tick gaps, activity;
  `bn_book_l5` -> book (5 levels); `bn_agg_trade` -> ticks (trades, aggressor side from the buyer-maker
  flag, with the prevailing top of book), order flow (real signed quantity, `basis: "trades"`, not the
  tick-rule proxy) and volume-at-price (traded quantity per trade price, computed on request and never
  written to `vap_run`); `bn_mark_price` -> funding on the comparison. An "event" on this venue is a
  book-ticker update. `rel_vwap_spread` is null (no VWAP on Binance).
- **Routing.** QuestDB (`QUESTDB_URL`, default `http://127.0.0.1:9000`) holds 47 h (hourly partitions, TTL 47 hours;
  the retention backstop keeps the oldest row under 48 h). A window is split at
  the symbol's oldest QuestDB row (ceiled to the hour): the older part is read from Fabric
  `market.bn_*` (same credentials as the status page: `.env`, or for the service user
  `FABRIC_SERVER`/`FABRIC_DATABASE` from `axioma.service.d/fabric.conf` plus the `AZURE_*` values).
  Every query aggregates server-side (QuestDB `SAMPLE BY` / `lag()`, Fabric `GROUP BY`), so no raw
  tick stream leaves the store; tick gaps come from a server-side gap histogram. QuestDB down -> all
  from Fabric. Results are cached per worker (QuestDB pieces 3 s, Fabric pieces 10 min).
- **Degradation.** Fabric missing or failing: the QuestDB part is served and the
  `X-Binance-Note` header says what is missing (`X-Binance-Source` names the stores used). When
  nothing is left the route answers `{"na": "n/a for Binance: ..."}` with HTTP 200 and the terminal shows
  an N/A state. No store answering at all: 503.
- **Comparison.** `GET /api/compare?symbol=..&account=..&minutes=..` (either side of a pair:
  `BTCUSDT` / `BTCUSD` 10026 and `XAUUSDT` / `XAUUSD` 41, both `icmarketssc` 48664595,
  `binance_source.PAIRS`; account 48664595 is no longer collected, so its cTrader side has no rows newer than the
  2026-11-23 cutover). The window is the cTrader instrument's lookback through the current cTrader
  source path (`_series_rows`: with `WEBAPP_RAW_SOURCE=platform`, production, QuestDB `ct_depth` then Fabric
  `market.ct_depth`); the
  Binance side is read over exactly that range. Returns both mids per 10 s bucket, `basis_bp =
  (binance_mid / ctrader_mid - 1) * 10000` with a summary (n, last, mean, median, min, max, std) and
  the `bn_mark_price` row at the window end (funding rate, next funding, mark premium). An unpaired
  instrument answers `{"na": ...}`.

## System status

The admin app's `/admin/status` page (admin.axiomanalytics.info, admin login) and
`/api/status` (JSON) show, live and read-only, whether the data pipeline is
healthy. `/api/status` is behind the login wall (signed out: 401) except for the
admin app's proxy call: from 127.0.0.1, no `X-Forwarded-For`, header
`X-Status-Proxy` equal to the secret in `/etc/axioma/status_proxy.key`. The page
polls `/admin/api/status` (which proxies it) every 15 s; the server collects at most once per 10 s per gunicorn
worker and never answers 500 (a failing check becomes `unknown`). The
collection is `webapp/status.py`; permissions and operations are in
`docs/system-status.md`. The status page has no start/stop buttons; other admin pages do
(see [Admin app](#admin-app)).

```text
{ checked_at, overall: ok|warn|down, notes: [...],
  sections: {
    units:       [ {name, status, detail, ActiveState, SubState, LoadState, UnitFileState,
                    since, uptime_s, NRestarts, MainPID, Result, ExecMainStatus, configured} ],
    collectors:  [ {name (instance), status, detail, unit_status, data_status, broker, account,
                    symbol, symbolId, rows_15m, last_event, last_event_age_s, ingestion_lag_s,
                    ActiveState, SubState, since, uptime_s, NRestarts, MainPID, configured} ],
    autotraders: [ {name (unit), status, detail, unit fields, mode, config, instance, timeframe,
                    slot_s, kill_file, pause_file, run_id, run_mode, is_live, last_decision,
                    last_decision_age_s, last_decision_value, last_slot_end, open_positions,
                    last_data_event: {kind, at, age_s, symbolId, summary} | null, log_age_s} ],
    kql:         {name (the depth-stream store: QuestDB `ct_depth` in production), status, detail, database, table, latency_s, error?,
                  streams: [ {name, status, detail, broker, account, symbolId, symbol, rows_15m,
                              last_event, last_event_age_s, ingestion_lag_s, collector} ]},
    cron:        {name, status, detail, service: {cron.service unit},
                  jobs: [ {name (table), status, detail, schedule, user, runs_as, command,
                           source, table, expected_interval_s, warn_after_s, down_after_s,
                           log, last_log, last_log_age_s, last_wrote, last_wrote_rows,
                           last_run_errors, table_written, table_age_s} ],
                  sources: [ {path, readable, relevant_lines?} ]},
    app:         [ axioma.service, nginx.service, cron.service (unit fields), {name: "record store"} ],
    bus:                [ {name: "nats" | "stream <S>" | "consumer <S>/<C>", status, detail, msgs, bytes,
                           max_bytes, fill, oldest_age_s, pending, ack_pending, ack_floor_age_s} ],
    qdb_writer:         [ dataplane-qdb-writer.service, dataplane-bn-writer.service, {name: "visibility", p50_ms, p99_ms, probes},
                          {name: "gaps", gaps} ],
    binance_collectors: [ {name (symbol), status, detail, unit_status, data_status, last_row_age_s} ],
    fabric_shipper:     [ dataplane-fabric-shipper.service, {name: "ship offset (MD_BINANCE)", updated_age_s, offsets} ],
    qdb_retention:      [ {name (table), status, detail, oldest_age_s, oldest} ],
    fabric:             [ {name: "last shipped event (MD_BINANCE)", data_age_s, last_load_age_s, last_ts} ] } }
```

`status` is `ok`, `warn`, `down`, `unknown` (the check itself failed) or `n/a`
(nothing to check: not configured, or deliberately disabled and stopped).
`overall` is the worst status anywhere, with `unknown` counted as `warn` and
`n/a` as `ok`. A field the web user cannot read is the string `"not readable"`.

Rules (constants at the top of `webapp/status.py`):

| Check | ok | warn | down |
| --- | --- | --- | --- |
| systemd unit | `active`/`running` | `activating`/`reloading`, started < 60 s ago, or `NRestarts` > 0 and started < 10 min ago (flapping), or `active` but not `running` | `inactive`/`failed` (including enabled but not running), not installed |
| | | collector env file present but unit not enabled | (disabled and stopped: `n/a`) |
| depth stream (per collector) | last event < 60 s | 60 s - 30 min ("idle / market closed?"); silent inside the gold/silver daily break or weekend (Fri 20:55 - Sun 23:10 UTC, daily 20:55-23:10 UTC) | silent > 30 min outside those windows; collector active but no row in 24 h |
| depth-stream store (`kql` section) | query < 5 s | query >= 5 s | error or 10 s timeout (error class only) |
| cron job `metrics_5m` (every 5 min) | table written <= 10 min ago | 10-20 min | > 20 min, table empty/missing, or `cron.service` not active |
| cron job `metrics_1m` (every minute) | <= 3 min | 3-10 min | > 10 min, or as above |
| | | | job not in cron: `n/a` |
| cron job `trades-report <instance>` (daily 00:20 UTC, `/etc/cron.d/axioma-trades-report`) | newest `reports/<instance>/YYYY-MM-DD.json` is today's or yesterday's (UTC) | 2 days old; no daily file yet | 3 or more days old, or `cron.service` not active; reports exist but the job is not in cron: `n/a` |
| autotrader | unit ok | `PAUSE` file; no decision for 3 slots + 60 s while active; last data gate not `ok` within 2 slots | `KILL` file; unit down |

Data platform checks (docs/DATA_PLATFORM.md section 3.6; constants in the "Data platform" block of
`status.py`):

| Check | ok | warn | down |
| --- | --- | --- | --- |
| bus (`nats`) | monitor `/healthz` ok | | monitor unreachable or unhealthy |
| bus stream | < 50 % of `max_bytes` | 50-80 % | >= 80 % (oldest events are being discarded); never used: `n/a` |
| bus consumer (`qdb_writer`, `bn_writer`, `fabric_shipper`; `ct_writer` is not checked yet, `status.py:124`) | nothing pending, or ack floor moved < 1 min (writer) / 15 min (others) ago | 1-5 min / 15 min-2 h | >= 5 min / 2 h; a consumer that never acked is judged by the stream's oldest message |
| qdb-writer `visibility` (Python writer, OPS only now) | p99 < 500 ms over 15 min | p99 >= 500 ms, or no probes | p99 >= 5 s, QuestDB unreachable |
| qdb-writer `gaps` | none confirmed in 24 h | | any (`dp_gap`) |
| `binance-collector@<SYM>` (Rust `bn-collector`) | unit ok and newest `bn_book_ticker` row < 30 s | 30-120 s | >= 120 s or no row in 30 min |
| fabric-shipper `ship offset` | `meta.ship_offset` updated < 5 min ago | 5 min-2 h | >= 2 h |
| QuestDB retention (per table) | oldest partition <= 48 h | > 48 h (`RETENTION_ENFORCED = True`) | |
| Fabric `last shipped event` | newest shipped event < 15 min old | 15 min-2 h | >= 2 h |

The Fabric checks read `meta.ship_offset` over one short-lived connection (12 s timeout, cached
60 s). The web service runs as `axioma` and cannot read `.env`: it needs `FABRIC_SERVER`,
`FABRIC_DATABASE`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` in its environment (the last two
come from `EnvironmentFile`; the first two are not exported from the hyphenated `ADONET-...` key).
Without them the Fabric checks show `n/a (no credentials in the service environment)`. The bus is
read from the NATS monitor (127.0.0.1:8222) and QuestDB from 127.0.0.1:9000 (3 s timeouts; the
partition scan is cached 5 min; a dead QuestDB is asked once per collection).

Cost per collection: three `systemctl` calls (`list-units`, `list-unit-files`,
one `show` for every unit; 3 s timeout each, argument lists only, unit names
whitelisted), one KQL query over 24 h of `agg_dom` (about 0.1-0.6 s), a few
read-only SQLite reads and file stats. The response never carries env-file
contents, unit command lines, secrets or full cron commands (cron commands are
reduced to script and options, e.g. `export_flat.py --timeframe 1m --recent 5`).

## Data path

```text
cTrader Open API  -> ctrader-collector@<broker>-<account>-<SYMBOL>  (Rust ct-collector)  -> NATS MD_CTRADER ->
Binance USD-M WS  -> binance-collector@<SYMBOL>                      (Rust bn-collector)  -> NATS MD_BINANCE ->
    dataplane-ct-writer / dataplane-bn-writer (Rust bn-qdb-writer) -> QuestDB ct_depth ct_spot / bn_*   (TTL 47 h)
    dataplane-qdb-writer (Python; OPS stream only)                 -> QuestDB bn_collector_event, dp_writer_event
    dataplane-fabric-shipper (Python)                               -> Fabric SQL market.* (permanent store)
QuestDB ct_depth --export_flat cron (1m, 5m, 15m, 30m, 1h)          -> SQLite webapp/data/axioma.db metrics_* and Fabric bars.*
```

- **Collectors** are one systemd instance per stream, started by the templates `ctrader-collector@.service` and
  `binance-collector@.service`. The Rust binaries (`/usr/local/bin/ct-collector`, `/usr/local/bin/bn-collector`) are
  selected by the template drop-in `rust.conf` (`deploy/ctrader-collector-rust.conf`,
  `deploy/binance-collector-rust.conf`); the Python collectors in `ctrader_collector/` and `binance_collector/` stay
  in the repo only for rollback (delete `rust.conf`, `systemctl daemon-reload`, restart). Both collectors need
  `SINK=bus` in their env file (`/etc/ctrader-collector/<instance>.env`, `/etc/binance-collector/<SYMBOL>.env`).
- **Bus.** NATS JetStream in a docker container (`deploy/nats/run.sh`, config `deploy/nats/nats-server.conf`, client port
  127.0.0.1:4222, monitor 127.0.0.1:8222). Streams are defined in `dataplane/streams.py` (`python -m dataplane
  provision | status`).
- **QuestDB** (docker, 127.0.0.1:9000) is the hot store: hourly partitions, `TTL 47 HOURS`, plus the 10-minute backstop
  `dataplane-qdb-retention.timer` (`dataplane/p9.py`: `QDB_RETENTION_HOURS = 48`, `TTL_H = 47`). Anything older is read
  from Fabric.
- **Fabric** (SQL database, schemas `market`, `bars`, `trading`, `archive`) is the permanent store, written by
  `dataplane-fabric-shipper` and the export and trade-warehouse crons.
- **Eventhouse / Kusto** receives no new rows since 2026-11-23 and the Event Hub forwarder
  (`dataplane/es_forwarder.py`, unit file `deploy/dataplane-es-forwarder.service`) is not installed. The history is in
  Fabric `market.ct_depth`. The owner plans to retire the Eventhouse once nothing reads it; the remaining readers are
  listed in `docs/SYSTEM_MAP.md` (open decisions).

## Admin app

`admin_app/` (gunicorn on 127.0.0.1:8100, unit `axioma-admin`, nginx host `admin.axiomanalytics.info`, its own login;
install notes `deploy/admin-app/INSTALL.md`). Pages: `/admin/` (cTrader ID login and account tokens),
`/admin/status`, `/admin/collectors` (add, stop, start and remove cTrader and Binance collectors),
`/admin/instances` (pause, resume, start, stop, flatten, delete the bots), `/admin/catalog`, `/admin/deploy`
(deploy a catalog strategy as a bot), `/admin/research`. The app runs as the unprivileged `axioma` user and changes
the system only through three fixed-argument root helpers called with `sudo` (sudoers in `deploy/admin-app/sudoers.d/`):
`/usr/local/sbin/autotrade-ctl`, `/usr/local/sbin/collector-ctl` and `/usr/local/sbin/binance-collector-ctl`
(sources `ctrader_autotrade/ops/autotrade_ctl.py`, `ctrader_collector/ops/collector_ctl.py`,
`binance_collector/ops/binance_collector_ctl.py`; audit logs `/var/log/axioma/<helper>.log`). The installed copy of a helper
is a copy: install it again after changing the repo file.

## Configuration (`.env`)

| Variable | Required | Purpose |
| --- | --- | --- |
| `KUSTO_CLUSTER_URI`, `KUSTO_DATABASE`, `KUSTO_TABLE` | unless `WEBAPP_RAW_SOURCE=platform` | Legacy Kusto order-book source. Optional with `WEBAPP_RAW_SOURCE=platform` (no Kusto reader is built then); required for every other source; `build_vap.py` and `export_vap_run.py` still read it. Kusto holds history only and is to be retired by the owner once nothing reads it |
| `PRICE_SCALE` | yes | Integer price -> decimal divisor |
| `TERMINAL_DIST` | yes | Path to `terminal/dist` (legacy name `FRONTEND_DIST` still accepted) |
| `LANDING_DIST` | no | Path to `landing/dist` (defaults to `<repo>/landing/dist`) |
| `TERMINAL_USERNAME`, `TERMINAL_PASSWORD` | no | Shared pilot login for the whole site; both blank = no login wall |
| `SECRET_KEY` | with login | Signs the session cookie; must be long, random and the same for every worker |
| `SESSION_COOKIE_SECURE` | no | Default `1` (HTTPS-only cookie); set `0` only for plain-HTTP local testing |
| `RESEARCH_DIST` | no | Path to the published research site (defaults to `<repo>/research/site`) |
| `ANALYTICS_DIR` | no | Directory of the autotraders' daily trade reports, `<instance>/YYYY-MM-DD.json` (defaults to `<repo>/ctrader_autotrade/reports`; served read-only at `/analytics/`) |
| `MAINTENANCE_MODE` | no | `1` swaps `/terminal/` for the holding page |
| `DB_PATH`, `VAP_*`, `CACHE_REFRESH_MINUTES` | no | Record store and VAP job tuning, see `docs/volume-at-price.md` |
| `SQL_SERVER`, `SQL_DATABASE`, `SQL_SCHEMA`, `SQL_TABLE` | no | Fabric SQL mirror |
| `WEBAPP_RAW_SOURCE` | no | `platform` (production, set in `deploy/axioma.service.d/raw-source.conf`): every cTrader read from QuestDB `ct_depth` (47 h) and Fabric `market.ct_depth`, Kusto is never queried. `questdb`: series / tick gaps from QuestDB within 47 h, older or failing reads fall back to Kusto. Default `kusto` (legacy: Kusto no longer receives new rows) |
| `QUESTDB_URL` | no | QuestDB HTTP endpoint for `ct_depth` and the Binance venue (default `http://127.0.0.1:9000`) |
| `WEBAPP_BINANCE` | no | `0` removes the Binance venue (default on; see [Binance venue](#binance-venue)) |
| `WEBAPP_BINANCE_FABRIC` | no | `0` keeps the Binance venue to QuestDB (no Fabric history) |

## Terminal login

The landing page is public; everything else is behind the login. A signed-out
visitor to any other page lands on
`/login`; the server checks the credentials and sets a signed, HttpOnly session
cookie that lasts 12 hours, then sends them on to the page they asked for.
The check is server-side, so deep links redirect to `/login?next=...` and the
API answers 401. Only `/` and `/assets/*` (the landing page and its bundle), `/login`, the
sign-in endpoints and the landing icons are public; with `TERMINAL_USERNAME`/`TERMINAL_PASSWORD` blank there is no wall.
To change the credentials, edit `.env` and
`sudo systemctl restart axioma`; changing `SECRET_KEY` signs everyone out.

## Build and run

```bash
# Frontends (Node 22, pnpm; see each app's .mise.toml)
(cd landing  && pnpm install && pnpm build)
(cd terminal && pnpm install && pnpm build)

# Backend, local development
venv/bin/python3 run.py --host 127.0.0.1 --port 8000
```

## Production

nginx terminates TLS for `axiomanalytics.info`, `www.` and `app.` and proxies
everything to gunicorn on `127.0.0.1:8000`, run by the `axioma` systemd unit
(`deploy/axioma.service` is the reference; the installed unit runs as user `axioma` from `/root/axioma-analytics`).
Server tuning is in `gunicorn.conf.py`
(`GUNICORN_WORKERS`, `GUNICORN_THREADS` and `GUNICORN_BIND` override it). The admin app is a separate unit
(`axioma-admin`, `deploy/admin-app/axioma-admin.service`).

Production runs from the main checkout `/root/axioma-analytics` (units, cron files and the webapp point there): a
change takes effect only after it is merged into `main` and the service restarted. The other units are listed in
`docs/SYSTEM_MAP.md`; the runbook for adding collectors, stopping bots and tokens is `docs/OPERATIONS.md`.

```bash
venv/bin/pip install -r requirements.txt            # once
(cd landing && pnpm build) && (cd terminal && pnpm build)
sudo systemctl restart axioma                        # or: reload, for a graceful worker swap
sudo systemctl restart axioma-admin                  # after an admin_app/ change
journalctl -u axioma -f                              # access and error logs
```

Development servers: `pnpm dev` in `terminal/` (port 5173, proxies `/api` to
:8000) and in `landing/` (port 5174).

## Deploying to Vercel

The public site can run on Vercel instead of the VM (`vercel.json`, `api/index.py`, `api/requirements.txt`,
`.vercelignore`). What moves and what does not:

| Part | On Vercel |
| --- | --- |
| Landing page (`/`, `/assets/*`, icons) | Static, from Vercel's CDN (`landing/dist`) |
| Terminal (`/terminal/`) | Static, from Vercel's CDN: the build copies `terminal/dist` to `landing/dist/terminal`, so the pilot login and `MAINTENANCE_MODE` do not apply to it on Vercel |
| Login, API (`/api/*`), `/research/`, `/analytics/` | One Python function (`api/index.py` runs `webapp/app.py`); every path that is not a landing file is rewritten to it, so the pilot login still gates the API |
| Market data | Fabric SQL `market.*` only (history). QuestDB, NATS, the collectors and the writers stay on the VM, so **no new data arrives once the VM is off** |
| SQLite record store | `/tmp/axioma.db`, rebuilt on each cold start; `webapp/symbols_manual.csv` is loaded into it so instruments keep their names. Volume-at-price records are not kept between instances |
| Research report, autotrader reports | Not in the repository, so `/research/` shows its "not published" page and `/analytics/` an empty list |
| Cron jobs, autotrade bots, collectors, token refresh, admin app | Not hostable on Vercel (long-running processes, systemd, local disk); they stop with the VM |

### Steps

1. In Vercel, **Add New > Project**, import `quin345/axioma-analytics` and keep the **Root Directory** at the repo
   root. `vercel.json` sets the install and build commands and the output directory, so leave the Framework
   Preset on **Other** and the build settings as they are. Node 22 (Project Settings > Build and Deployment).
2. Add the environment variables below (Project Settings > Environment Variables), then deploy.
3. Point `axiomanalytics.info` (and `www.`, `app.`) at the project under Project Settings > Domains, and update
   the DNS records there when you are ready to switch from the VM.

| Variable | Needed | Value |
| --- | --- | --- |
| `PRICE_SCALE` | yes | Same as the VM's `.env` |
| `TERMINAL_USERNAME`, `TERMINAL_PASSWORD` | for the login wall | Same as the VM's `.env` (both blank = no wall) |
| `SECRET_KEY` | with the login | A long random string |
| `MAINTENANCE_MODE` | no | Has no effect on Vercel, where `/terminal/` is static |
| `FABRIC_SERVER`, `FABRIC_DATABASE` | for terminal data | The Fabric SQL endpoint host and the full database name (`axioma-research-<id>`), as in the connection string's Data Source and Initial Catalog |
| `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_TENANT_ID` | for terminal data | The service principal from the VM's `.env`. With the tenant id set, the token comes from `azure-identity` and goes to the driver as an access token (`tools/fabric_sink/config.py` `connect`) |
| `QUESTDB_URL` | no | Only if a QuestDB stays reachable over the internet; otherwise leave unset |
| `WEBAPP_RAW_SOURCE`, `DB_PATH`, `TERMINAL_DIST`, `LANDING_DIST` | no | Defaulted by `api/index.py` (`platform`, `/tmp/axioma.db`, the built apps) |

Without the Fabric variables the site still serves the landing page and the login; the terminal lists only the
Binance instruments with no data, so the Fabric variables are needed for the terminal to show data. Fabric capacity is
billed by Azure separately from the VM. The function's time limit is 60 s (`vercel.json`); a cold Fabric read
takes 5 to 10 s.

Fabric SQL is read with `mssql-python` and the Microsoft ODBC Driver 18 it installs. That driver needs libltdl and
MIT Kerberos, which Vercel's Python runtime does not have, so `native/linux-x86_64/` carries copies and
`api/index.py` loads them at cold start when the runtime has none (the log then shows "loaded bundled ...").
Sources and licenses: `native/linux-x86_64/README.md`.

Vercel's free Hobby plan is for non-commercial use; a site used for paying clients needs the Pro plan.

The function runs on Python 3.12 (`.python-version`; Vercel reads it, the VM's venv ignores it).

Local check of the Vercel build (needs the Vercel CLI): `vercel build`, then look in `.vercel/output/`.

## Tests

```bash
cd webapp && ../venv/bin/python3 tests/test_backend.py
```

The suite is self-contained (Kusto and ODBC are faked) and needs no credentials.

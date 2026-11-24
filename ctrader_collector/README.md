# ctrader_collector

cTrader depth-of-market collector, one process per broker, account and symbol.
It connects to the cTrader Open API, keeps a local order book, and publishes one aggregate row
per depth event and every spot tick.

**Production runs the Rust port, `rust/ct-collector/` (binary `/usr/local/bin/ct-collector`), on all six
instances with `SINK=bus`.** It is selected by the unit drop-in `ctrader-collector@.service.d/rust.conf`
(`deploy/ctrader-collector-rust.conf`) on the same `ctrader-collector@<instance>` units and the same
`/etc/ctrader-collector/<instance>.env` files. This Python version is kept for rollback (delete `rust.conf`,
`systemctl daemon-reload`, restart the instance) and as the reference the Rust code is tested against; see
`rust/ct-collector/README.md` for the Rust behaviour, build and deploy. The Rust binary accepts only `SINK=bus`
(it exits 78 for `eventhub` or `both`). The Python version also still has the Event Hub sink (legacy path to
Fabric Eventstream and KQL `dom_ctrader.agg_dom`; no production instance uses it). Data flow today: bus
(NATS `MD_CTRADER`) -> `dataplane-ct-writer` -> QuestDB `ct_depth` / `ct_spot`, and the fabric shipper -> Fabric
`market.ct_depth`. The cTrader client library is vendored in `collector/ctrader_open_api/` (imports unchanged), so
nothing outside this repo is needed.

Streams are keyed by `(broker, account, symbol_id)` everywhere (bus subject
`md.ctrader.depth|spot.<broker>.<account>.<symbolId>`, the `broker`, `account` and `symbol_id` columns of
`ct_depth`, `deploy/ctrader_streams.toml`): a symbol id is only unique within a broker and account. Any account
with a token file under `/etc/axioma/tokens/accounts/` can be collected.

Instances are created, stopped, started and removed from the admin page `/admin/collectors` (helper
`ops/collector_ctl.py`, installed as `/usr/local/sbin/collector-ctl`; see `deploy/admin-app/INSTALL.md`), or by
hand as below. The helper always writes `SINK=bus`.

## Configuration

Settings come from the environment (systemd: `EnvironmentFile=/etc/ctrader-collector/<instance>.env`,
mode 0600, never committed). Instance name: `<broker>-<ctidTraderAccountId>-<SYMBOL>` (for example `icmarketssc-48449283-XAUUSD`, `acgmarkets-49208255-NAS100.pro`).
Names read by `collector/config.py`:

    ctrader_client_id  ctrader_client_secret  ctidTraderAccountId
    access_token (fallback only, see Access token)  TOKEN_DIR  TOKEN_SOURCE (auto|env)
    CTRADER_HOST (demo|live)  broker  symbols
    eventhub_namespace  eventhub_endpoint
    AZURE_TENANT_ID  AZURE_CLIENT_ID  AZURE_CLIENT_SECRET
    stall_seconds (default 300, 0 = off)

Output selection, env `SINK` (the code default is `eventhub`; every instance env file on the host says `SINK=bus`):

- `bus`: NATS bus only (production; the only value the Rust binary accepts).
- `eventhub` (code default): Azure Event Hub only (legacy).
- `both`: Event Hub plus the local NATS bus (legacy).

Optional bus settings: `NATS_URL`, `BUS_BUFFER_MSGS`, `BUS_BUFFER_MB`, `BUS_FATAL_SECONDS`,
`DATAPLANE_ROOT` (default `/root/axioma-analytics`, where the `dataplane` package lives).

## Access token

The cTrader access token is read at every (re)start by `collector/token_source.py`:

- **Account store (normal case):** `<TOKEN_DIR>/accounts/<ctidTraderAccountId>.json` (`TOKEN_DIR`, else
  `AXIOMA_TOKEN_DIR`, else `/etc/axioma/tokens`), written by the admin app and refreshed by
  `token-refresh-accounts.timer` (`admin_app/account_tokens.py`; it refreshes a pair when less than 72 h remain).
  The collector only reads it (shared flock on `<id>.json.lock` when that file exists; it never creates, writes or
  refreshes anything, and never uses the refresh token). Its `account_id` must equal `ctidTraderAccountId`; a store
  file that exists but is unreadable, malformed or for another account stops the start (no silent fallback).
- **Env fallback:** the env `access_token` is used only when there is no store file for the account
  (`TOKEN_SOURCE=env` forces it, e.g. as a rollback lever). Optional `obtained_at_epoch` and
  `access_token_expires_in` in the env file give its expiry for the log.

The journal names the source and a fingerprint (sha256, first 16 hex), never the value:
`access token from account store /etc/axioma/tokens/accounts/48449283.json fingerprint <fp>, expires <UTC>`.

The token is never swapped in place; the process exits and systemd restarts it 10 s later with whatever the store
then holds:

- **Rejected or invalidated token** (`ProtoOAErrorRes` with `CH_ACCESS_TOKEN_INVALID` / `OA_AUTH_TOKEN_EXPIRED`,
  `ProtoOAAccountsTokenInvalidatedEvent` for this account, e.g. when the pair is refreshed elsewhere, or
  `ProtoOAAccountDisconnectEvent`): flush, exit 1. The log says whether the store already holds a newer token
  ("the restart will use it") or still the rejected one ("the store is stale": refresh the account; systemd keeps
  retrying every 10 s, no faster).
- **Proactive:** every 10 min the store is re-read; when the token in use expires within 1 h and the store holds
  a different token that does not, the collector flushes and exits 0 (`RESTART ...` in the journal) so the restart
  picks up the new token before expiry. If the store has no newer token by then, an error is logged every check.

## Run

    systemctl enable --now ctrader-collector@<instance>      # unit: deploy/ctrader-collector@.service
                                                             # (runs the Rust binary when rust.conf is installed)
    cd ctrader_collector && /root/axioma-analytics/venv/bin/python collector/main.py   # Python version, with env set

There is no reconnect logic: a disconnect, cTrader error (a rejected or invalidated token included), send failure
or depth stall exits 1 and systemd (`Restart=always`) restarts it. SIGTERM and the planned token restart flush
pending events and exit 0 (the Rust binary has the same exit codes; 78 = `SINK` is not `bus`).

Unverified: a long-run comparison of the Rust collector against the broker's live behaviour (TLS, heartbeats and
token-rejection sequences were tested only against a fake server per `docs/SYSTEM_MAP.md`). Check with
`journalctl -u 'ctrader-collector@*' --since -24h | grep -c 'FATAL'`.

## Tests

No broker or Event Hub needed:

    cd ctrader_collector && /root/axioma-analytics/venv/bin/python -m unittest discover -s tests

# ctrader_collector

Self-contained cTrader depth-of-market collector (one process per broker, account and symbol).
It connects to the cTrader Open API, keeps a local order book, and publishes one aggregate row
per depth event (and, for the bus sinks, every spot tick). Event Hub rows feed Fabric Eventstream
and KQL `dom_ctrader.agg_dom`. The cTrader client library is vendored in
`collector/ctrader_open_api/` (imports unchanged), so nothing outside this repo is needed.

## Configuration

Settings come from the environment (systemd: `EnvironmentFile=/etc/ctrader-collector/<instance>.env`,
mode 0600, never committed). Instance name: `<broker>-<ctidTraderAccountId>-<SYMBOL>`.
Names read by `collector/config.py`:

    ctrader_client_id  ctrader_client_secret  access_token  ctidTraderAccountId
    CTRADER_HOST (demo|live)  broker  symbols
    eventhub_namespace  eventhub_endpoint
    AZURE_TENANT_ID  AZURE_CLIENT_ID  AZURE_CLIENT_SECRET
    stall_seconds (default 300, 0 = off)

Output selection, env `SINK`:

- `eventhub` (default): Azure Event Hub only.
- `both`: Event Hub plus the local NATS bus (`ctrader.depth`, `ctrader.spot`).
- `bus`: NATS bus only; `dataplane-es-forwarder` re-sends to Event Hub.

Optional bus settings: `NATS_URL`, `BUS_BUFFER_MSGS`, `BUS_BUFFER_MB`, `BUS_FATAL_SECONDS`,
`DATAPLANE_ROOT` (default `/root/axioma-analytics`, where the `dataplane` package lives).

## Run

    systemctl enable --now ctrader-collector@<instance>      # unit: deploy/ctrader-collector@.service
    cd ctrader_collector && /root/axioma-analytics/venv/bin/python collector/main.py   # with env set

There is no reconnect logic: a disconnect, cTrader error, send failure or depth stall exits 1
and systemd (`Restart=always`) restarts it. SIGTERM flushes pending events and exits 0.

## Tests

No broker or Event Hub needed:

    cd ctrader_collector && /root/axioma-analytics/venv/bin/python -m unittest discover -s tests

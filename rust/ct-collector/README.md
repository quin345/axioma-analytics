# ct-collector

Rust rewrite of the cTrader depth collector (`ctrader_collector/collector/`, Python + Twisted + the vendored
`ctrader_open_api` client) for `SINK=bus`. A drop-in on the bus: same JetStream subjects
(`md.ctrader.depth|spot.<broker>.<account>.<symbolId>` on MD_CTRADER), `Nats-Msg-Id`, envelope v1 bytes,
payloads, and per-stream `(src, run, pseq)` numbering (two publishers: `ctrader-collector@<instance>` for depth,
`.../spot` for spots, each with its own run id), so the qdb-writer and the fabric-shipper need no change. The
cTrader collector publishes no OPS events (there is no `ctrader.collector_event` type), and neither does this.

Standalone crate (no workspace at `rust/`), binary `ct-collector`, plus the tool `ct-replay` (equivalence
harness, not needed in production). Layout and bus code follow `rust/bn-collector` (`bus.rs`, `nats.rs`,
`log.rs`, `pyjson.rs` are copies).

## Build

    cd rust/ct-collector
    /root/.cargo/bin/cargo build --release        # target/release/ct-collector (target/ is gitignored)
    /root/.cargo/bin/cargo test --release

`Cargo.lock` pins every dependency; after the first fetch `cargo build --release --offline` works. TLS is
rustls with ring and the webpki root store (no OpenSSL).

### Protocol schema

The `.proto` sources are not in the repo; every `ctrader_open_api/messages/*_pb2.py` embeds its serialized
`FileDescriptorProto`. `tools/gen_descriptors.py` extracts the four of them (read-only) into
`proto/openapi.fds` (a FileDescriptorSet, committed); `build.rs` compiles it with `prost-build`
(`compile_fds`, no protoc). Regenerate after a vendored-client update:

    /root/axioma-analytics/venv/bin/python rust/ct-collector/tools/gen_descriptors.py

## Run (same environment as the Python unit)

Same variables, defaults, validation order and messages as `collector/config.py` (its README, "Configuration"):
`ctrader_client_id`, `ctrader_client_secret`, `ctidTraderAccountId`, `access_token` (fallback only),
`TOKEN_DIR` / `AXIOMA_TOKEN_DIR`, `TOKEN_SOURCE` (auto|env), `CTRADER_HOST` (demo|live), `broker`, `symbols`,
`stall_seconds` (300, 0 = off), `SINK`, `NATS_URL`, `BUS_BUFFER_MSGS` (100000), `BUS_BUFFER_MB` (48),
`BUS_FATAL_SECONDS` (0), `BUS_INFLIGHT_BATCHES` (4, read by the Python Publisher too). `DATAPLANE_ROOT`,
`eventhub_*` and `AZURE_*` are accepted and ignored.

| env | default | |
|---|---|---|
| SINK | eventhub | must be `bus`. `eventhub` / `both` (and an unset SINK, which means eventhub) exit **78** with a clear message: Event Hub is not ported. Any other value exits 1, as in Python |
| BUS_BATCH | 1000 | Rust only: publish batch (ack window = BUS_INFLIGHT_BATCHES x this) |
| BUS_LINGER_MS | 0 | Rust only: wait up to this long for a batch to fill |
| STATS_INTERVAL_S | 60 | Rust only: period of the `bus stats` line |
| CTRADER_ENDPOINT | (unset) | Rust only, **for tests**: `tcp://HOST:PORT` (plain TCP) or `tls://HOST:PORT` instead of `<demo or live>.ctraderapi.com:5035` |

Logs: one JSON object per line (`{"t", "level", "msg", ...}`, the bn-collector shape); `msg` carries the
Python log messages word for word (`starting <instance> sink=bus token=<source>:<fingerprint>`,
`access token from account store ... fingerprint ..., expires ...`, `FATAL, exiting with code 1: ...`,
`RESTART, exiting with code 0: ...`, `bus stats`, `bus stopped`). Nothing parses the collector journal
(`webapp/status.py` uses unit state and the newest `ct_depth` rows).

## Behaviour (port of main.py, ctrader_session.py, token_source.py and the vendored client)

- One process per instance, a single-threaded tokio runtime. TLS to `demo|live.ctraderapi.com:5035`,
  frames = 4-byte big-endian length + `ProtoMessage` (max 15 000 000 bytes).
- Handshake `ProtoOAApplicationAuthReq` -> `ProtoOAAccountAuthReq` -> `ProtoOASymbolsListReq` ->
  `ProtoOASubscribeDepthQuotesReq` + `ProtoOASubscribeSpotsReq` (spot timestamps on); the request bytes are
  identical to Python's. Requests go through a queue drained once a second, at most 5 per second
  (TcpProtocol); a heartbeat is sent at connect, queued every 10 s, sent at once when idle for 20 s and in
  answer to a server heartbeat. No reply within 5 s to the auth or symbol-list request is fatal.
- Connect attempts are retried with Twisted's backoff (1.5^n s, max 60 s, plus jitter); once connected there
  is no reconnect: any disconnect is fatal and systemd restarts the process.
- Fatal (exit 1): disconnect, `ProtoOAErrorRes` / `ProtoErrorRes`, `ProtoOAClientDisconnectEvent`, a token
  error (`CH_ACCESS_TOKEN_INVALID` / `OA_AUTH_TOKEN_EXPIRED`, `ProtoOAAccountsTokenInvalidatedEvent` naming this
  account or none, `ProtoOAAccountDisconnectEvent` for this account; the log first says whether the store
  already holds a newer token), an unknown payload type, an undecodable message, a configured symbol missing
  from the account, a depth stall (`stall_seconds`), a bus outage longer than `BUS_FATAL_SECONDS` (when > 0),
  a configuration error, and messages left unacked on the bus after the 10 s drain at exit.
  Exit 0: SIGTERM/SIGINT or the planned token restart (with nothing left unsent). Exit 78: SINK is not bus.
- Access token (`token.rs` = `token_source.py`): the account store `<TOKEN_DIR>/accounts/<id>.json` when it
  exists (shared flock on `<id>.json.lock` if that file exists, opened read-only with `O_NOFOLLOW`, waiting up
  to 30 s at start for a writer), else the env `access_token`; `TOKEN_SOURCE=env` forces env. Never writes,
  never refreshes, never reads the refresh token; logs the sha256 fingerprint only. Every 10 min the store is
  re-read; when the token in use expires within 1 h and the store holds a different token that does not,
  the process flushes and exits 0 (systemd restarts it onto the new token).
- Depth/spot path: `book.rs` = `order_book.py`, `aggregate.rs` = `aggregate.build_aggregate`, `core.rs` =
  `Collector.on_depth/on_spot` + `BusSink.send/send_spot`. The aggregates use Python int semantics on
  cTrader's raw integers (exact sums in i128, correctly rounded int / int true division, `float(int)`), the
  timestamps CPython's `datetime.fromtimestamp` rounding. eventSeq and the spot seq start at wall-clock
  microseconds per symbol, as in Python.
- Bus: `bus.rs` / `nats.rs` from bn-collector: `publish()` never blocks; a bounded outbox per publisher
  (BUS_BUFFER_MSGS / BUS_BUFFER_MB); JetStream acks with `Nats-Msg-Id`, retries in pseq order.

## Known differences from the Python collector

| | Python | Rust | why |
|---|---|---|---|
| Event Hub (`SINK=eventhub`/`both`) | supported | exits 78 | not ported (bus only; Event Hub / Eventstream are retired) |
| Full outbox | drops the OLDEST buffered message | drops the NEWEST | bn-collector policy: queued messages are never touched; either way a counted `(run, pseq)` gap. At about 10 msgs/s with a 100 k buffer this needs a NATS outage of hours |
| Hand-off queue overflow (20 000) | fatal with SINK=bus | no such queue | the Rust outbox is the only buffer |
| Bus connections | two (one per publisher, names `src` and `src/spot`) | one, name `src` | one client carries both publishers |
| Log format | text (`logging.basicConfig`) | JSON lines, same messages | bn-collector convention |
| Heartbeats | each queued heartbeat registers a 5 s reply timeout, so `No reply to ProtoHeartbeatEvent within timeout` is logged every 10 s | no clientMsgId, no reply expected | that line is noise (the server never answers heartbeats) |
| Malformed message of a type the collector ignores | DecodeError, fatal | ignored (only handled types are decoded) | prost decodes per type; handled types give the same fatal text |
| TLS | Twisted `ssl:` endpoint (no certificate verification) | rustls, verifies against the webpki roots | stricter; see the risks in the changelog entry |
| Frames after a fatal in the same TCP read | still processed before the reactor stops | stops at the first fatal | same exit code |
| Bus task dies | `flush()` health check makes it fatal | not watched (a dead publisher only fills the outbox, then drops) | the publisher tasks do not end before shutdown |
| Config errors | traceback, exit 1 | one log line + stderr, exit 1 | same code |

## Contract evidence

- `tests/golden.rs`: the envelopes built from the `golden_cases.py` inputs equal
  `dataplane/tests/golden/ctrader.{depth,spot}.v1.json` byte for byte.
- `tools/equivalence.py`: `tools/gen_fixture.py` writes serialized `ProtoMessage` frames (built with the pb2
  classes: handshake, depth with bid/ask/both/neither quotes, overwrites, deletes, empty and one-sided books,
  sizes up to 2^63, spots without timestamp / with 0 / without sides, other and unknown symbols, heartbeats,
  every fatal and token message, unknown payload types, corrupt payloads, stall checks with clock jumps).
  `tools/py_replay.py` feeds them to the real Python `CTraderSession._on_message` + `Collector` + `BusSink`
  (only the Twisted client, the hand-off thread and the clocks are replaced), `ct-replay replay` to the Rust
  `Session` + `Core`; every output line is diffed: requests (payload bytes), fatal / token-error reasons, and
  bus messages (stream, subject, Msg-Id, pseq, envelope bytes). Plus 200 000 random int true divisions and
  20 token-store cases (`token_source.load_access_token` vs `token.rs`).

      /root/axioma-analytics/venv/bin/python rust/ct-collector/tools/equivalence.py

- `tools/e2e_bus.py`: the binary and the unchanged Python collector (`tools/run_py_collector.py`, endpoint
  redirected) against a local fake cTrader server, publishing to a throwaway JetStream; every message is
  checked with `Envelope.from_bytes` + `validate`, `qdb_rows`, the Msg-Id header and pseq continuity, then
  Rust and Python are compared (clock-derived seq starts and ts_recv normalised). With a throwaway NATS:

      docker run -d --rm --name ctc-test-nats -p 127.0.0.1:14223:4222 nats:2.15.2 -js
      /root/axioma-analytics/venv/bin/python rust/ct-collector/tools/e2e_bus.py --nats nats://127.0.0.1:14223
      docker rm -f ctc-test-nats

- `tests/e2e.rs` (the driver against an in-process fake server), `tests/exit.rs` (exit codes of the binary),
  `tests/token.rs` (TokenWatch, lock, read-only).

## Deploy and production state

In production for all six cTrader collector instances since 2026-11-24 00:15-00:17 UTC (EURUSD canary first):
`icmarketssc-48449283-{XAUUSD,EURUSD}`, `icmarketssc-21643149-GBPUSD`, `acgmarkets-49208255-{NAS100,US500,USOIL}.pro`.
Binary `/usr/local/bin/ct-collector`; one template drop-in `/etc/systemd/system/ctrader-collector@.service.d/rust.conf`
(identical to `deploy/ctrader-collector-rust.conf`) applies to every instance, including ones added later from the admin
page. Zero systemd restarts on 2026-11-24. **Unverified beyond about a day of uptime:** behaviour against the broker's live
server over a long run (reconnect storms, token rejection and invalidation sequences, server-side heartbeats were
exercised against a fake server only). Check with `journalctl -u 'ctrader-collector@*' --since -24h | grep -c FATAL` and
`systemctl show -p NRestarts ctrader-collector@<instance>`.

To rebuild and install a new binary:

1. Build on the host: `cd /root/axioma-analytics/rust/ct-collector && cargo build --release --offline`.
2. Install the binary atomically:
   `install -m 755 target/release/ct-collector /usr/local/bin/ct-collector.new && mv /usr/local/bin/ct-collector.new /usr/local/bin/ct-collector`
3. `/etc/ctrader-collector/<instance>.env` must say `SINK=bus` (otherwise ct-collector exits 78 and systemd does not restart it).
4. Restart the least critical instance first (EURUSD): `systemctl restart ctrader-collector@icmarketssc-48449283-EURUSD`, then
   `journalctl -u ctrader-collector@icmarketssc-48449283-EURUSD -n 30 -o cat` (`starting ... "impl": "rust"`,
   `access token from account store ...`, `Subscribed to depth and spots`, after 60 s `bus stats` with `depth_acked` and
   `spot_acked` rising and `depth_dropped` 0); `ct_depth` / `ct_spot` rows for the symbol keep arriving; the writer logs no rejects.
5. Then the other instances.

Rollback to the Python collector: remove the `rust.conf` drop-in, `systemctl daemon-reload`, `systemctl restart
ctrader-collector@<instance>`: the unchanged Python unit runs again. A restart (either way) starts new run ids and new
eventSeq bases, like any restart.

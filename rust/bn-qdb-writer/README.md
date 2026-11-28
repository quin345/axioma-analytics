# bn-qdb-writer

The data-plane QuestDB writer, in Rust. In production it runs as two instances of the same binary
(`/usr/local/bin/bn-qdb-writer`): `dataplane-bn-writer` pulls the `MD_BINANCE` JetStream stream (durable `bn_writer`)
and writes the `bn_*` tables, and `dataplane-ct-writer` pulls `MD_CTRADER` (durable `ct_writer`) and writes `ct_depth` /
`ct_spot`. Both write over QuestDB ILP/HTTP with the same rows the Python `dataplane-qdb-writer`
(`dataplane/qdb_writer.py`) writes. The Python writer handles **OPS only** (collector events, `bn_collector_event`;
`WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER` in `/etc/dataplane/qdb-writer.env`) and is the rollback path for the
other two.

Why: on 2026-11-23 a market burst (BTCUSDT/ETHUSDT agg trades ~40x) took the Python writer past its ~5 k msgs/s
(one core, `CPUQuota=100%`) and the MD_BINANCE backlog past 2.3 M on a CPU-starved host. This writer uses about a
tenth of the CPU per message and bounds the lag instead of the completeness (owner decision: losing minutes to
hours of data is acceptable).

With `WRITE_CTRADER=1` the binary also writes the cTrader tables `ct_depth` / `ct_spot` (rows identical to the Python
writer); the `ct_writer` instance runs with `BN_STREAM=MD_CTRADER`, `WRITE_CTRADER=1`, no lag cap
(`deploy/dataplane-ct-writer.service`). Production state: `dataplane-bn-writer` since 2026-11-23 16:05 UTC,
`dataplane-ct-writer` since 2026-11-24 00:14 UTC. The installed binary (replaced 2026-11-24 00:14) has `WRITE_CTRADER`;
the running `dataplane-bn-writer` process still runs the older build, which writes identical MD_BINANCE rows, until its
next restart.

Standalone crate (no workspace at `rust/`), binary `bn-qdb-writer`, unit `deploy/dataplane-bn-writer.service`.

Since 2026-11-28 (branch `feat/bn-extra-streams`) it also writes the bn-collector-only types: `binance.forceorder` ->
`bn_force_order`, `binance.trading_session` -> `bn_trading_session`, `binance.book_l20` -> `bn_book_l20`, and creates
them at start (DDL identical to `dataplane/rows/questdb.py` `BN_EXTRA_DDL`; HOUR partitions, TTL 47 h). Trading sessions
are stored on change only (`src/session.rs`): the writer keeps the last stored (session_type, start, end) per market,
seeds it at start from `LATEST ON ts PARTITION BY market`, and acks repeats without writing them (sink metric
`session_unchanged`). Only the dumps used by the parity tests skip that filter (the Python builders are stateless).

## Design

```
JetStream pull (async-nats, durable bn_writer, AckPolicy::All)
  -> decode + validate (envelope v1, same accept/reject rules as dataplane/envelope.py)
     invalid -> copied to ops.reject.md_binance (headers Reject-Reason / Reject-Subject), acked with the batch
  -> gap tracking per (src, run, pseq)  (GapTracker + GapReporter: 30 s grace, dp_gap rows)
  -> ILP lines straight into one buffer per table (byte-identical to rows/questdb.py + rows/ilp.py)
  -> batch: QDB_LINGER_MS (200) or BN_MAX_BATCH_MSGS (50 000)
  -> writer thread: per table, stable sort by ts, QDB_BATCH_ROWS (50 000) rows per POST /write?precision=u
     2xx: done | 4xx: bisect to the bad rows, drop + count them | else: retry in place, 1 s .. 30 s backoff
  -> ack (one double-ack of the last message: AckAll covers the batch) only after every chunk returned 2xx
```

* **One process, two threads plus a probe thread.** A current-thread tokio runtime does NATS, decoding and row
  building; one OS thread owns the HTTP client and writes. One batch is written while the next is collected (at
  most two batches in memory: bounded by `BN_MAX_BATCH_MSGS`, and `BN_MAX_ACK_PENDING` must be at least twice it).
* **Ack after flush, in order.** Batches are written and acked strictly in order, one in flight. A failed write
  is retried in place; nothing later is acked meanwhile, so the ack floor never passes unwritten data. The tables
  have `DEDUP UPSERT KEYS`, so a redelivery or a retry of a partly written batch cannot duplicate rows.
* **AckPolicy::All** (default, `BN_ACK_POLICY=explicit` for one ack per message): one ack per batch instead of one
  publish per message (the Python writer acks every message). Caveat: after a crash (not a SIGTERM), the server
  redelivers the unacked batch only after `BN_ACK_WAIT_S` (60 s); if a later batch is acked first, the AckAll
  ack also covers those redelivery candidates, so up to one batch (< 1 s of data) can be lost on a crash.
  Accepted: the owner prefers bounded lag over completeness.
* **Lag cap** (default on). For every message the writer knows, from the ack reply subject, when the server stored
  it and how many messages wait behind it. If the age exceeds `LAG_CAP_S` (120 s) or the pending count exceeds
  `LAG_CAP_PENDING` (2 000 000; 0 disables either), it writes and acks the batch in hand, reads the ack floor and
  the stream last sequence, deletes the durable and re-creates it with `DeliverPolicy::ByStartSequence(last + 1)`
  (JetStream cannot move a durable cursor in place). The skipped range is recorded as a `dp_gap` row with
  `src = lagskip:MD_BINANCE`, `run = bn_writer`, `from_pseq..to_pseq` = the skipped **stream sequences** (they stay
  replayable from the stream for its 72 h retention), plus a `dp_writer_event` row `kind = lag_skip`, a log
  warning and the `lag_skips` / `lag_skipped_msgs` counters. Producer gap tracking is reset (the hole is not a
  producer loss). At most one skip per `LAG_CAP_MIN_INTERVAL_S` (30 s).
* **Gap tracking and visibility** are kept: both are cheap (a hash lookup per message; one SQL probe every
  `PROBE_INTERVAL_S` on its own thread, the newest `bn_book_ticker` row of a batch, else `bn_agg_trade`, as in Python;
  with `WRITE_CTRADER=1` the newest `ct_depth` row is probed in its own slot by account, symbol_id and event_seq, as
  `qdb_writer.PROBE_GROUP` does).
* **SIGTERM**: stop pulling, write and ack the batch in hand within `STOP_TIMEOUT_S` (20 s), write a
  `dp_writer_event` stop row, exit. If QuestDB does not answer in time, the batch stays unacked (redelivered) and
  the exit code is 1. Measured: 0.01 s normally, 20.0 s with QuestDB down.
* **Startup**: `CREATE TABLE IF NOT EXISTS` for the five `bn_*` tables it writes, `bn_collector_event`, with
  `WRITE_CTRADER=1` also `ct_depth` / `ct_spot`, and the three `dp_*` tables (DDL identical to
  `qdb_writer.ddl_statements`; `ENSURE_TABLES=0` skips it), a `dp_writer_event` start
  row (`detail` starts with `writer=bn-qdb-writer`), then the durable: created on first start with
  `BN_DELIVER_POLICY` (`new` default: skips any backlog; `all`, `last`), resumed from its cursor afterwards.

### ILP: hand-rolled lines over HTTP, not the questdb-rs client

Row parity is the contract (bots, webapp and research read these tables), so the writer must produce the same
values and types as the Python formatter, including its quirks: ints vs floats as they come out of `orjson`
(`price=3578i` when a producer sends an int), `repr(float)` digits, `str(v)` symbols, None/NaN fields dropped.
Hand-rolled lines make that byte-for-byte checkable against the Python output (it is, see Parity); the
`questdb` client crate formats doubles its own way (and with ILP protocol v2 sends them binary), which can only be
compared value by value. The HTTP side is `ureq` (plain HTTP, no TLS) on the writer thread: one request per table
and chunk, QuestDB answers 204 after the WAL commit, 4xx bodies name the bad line. No new runtime dependency on
QuestDB client protocol versions.

### Python parity details

* Floats: CPython `repr` = shortest round-trip digits with exponent form below 1e-4 and from 1e16, ties to even;
  Ryu digits plus a half-even re-rounding for >= 15-digit values. Fuzzed: 0 mismatches in 4.2 M random doubles.
* Accept/reject: the same envelope rules and order (missing fields, `v`, `type`, int fields, strings,
  `payload` object, `ts_recv`, `ts_exch` range and nullability, `ts_exch_src`, instrument fields); reasons match
  except the JSON parser messages.
* Known, deliberate differences (none reachable from the collectors):
  a list or object in a column or symbol is a bad message here (Python writes `str(list)`: QuestDB rejects it in
  a numeric column, so that table ends the same, but would store it as a symbol value); the JSON integer `-0` is read as `-0.0` (orjson: `0`);
  duplicate JSON keys are an error here (orjson: last wins); a non-string `type` is a reject here (Python raises
  TypeError and the consumer task dies). Without `WRITE_CTRADER` (default) `ctrader.*` envelopes are counted as
  `skipped_msgs` instead of written to `ct_*`; with it, a JSON object inside the ct_depth levels is a bad message
  (Python writes `json.dumps` of it; the parser here does not keep object content; the collector sends
  `[price, size]` number pairs only).
* Request order (not rows): the per-table requests of one batch go out in the order the tables first appear in it.
  Here a table whose first message in the batch is bad (or dropped by QDB_SKIP) already takes its place; Python
  orders by the first row kept. Each request body is still byte-identical, the tables end the same.

## Configuration (environment; `/etc/dataplane/bn-writer.env` under systemd)

| variable | default | meaning |
|---|---|---|
| `NATS_URL` | `nats://127.0.0.1:4222` | bus |
| `QUESTDB_HTTP` | `http://127.0.0.1:9000` | ILP `/write` and SQL `/exec` |
| `TABLE_PREFIX` / `TABLE_SUFFIX` | empty | physical names as in qdb_writer.Config: `bn_*` get prefix + suffix, `dp_*` the prefix only |
| `QDB_SKIP` | empty | `SYMBOL:table,...` as in the Python writer (rows dropped, message acked, `skipped_rows`) |
| `BN_STREAM` / `BN_DURABLE` | `MD_BINANCE` / `bn_writer` (`ct_writer` when `BN_STREAM=MD_CTRADER`) | the durable this writer owns (independent of the Python `qdb_writer`) |
| `WRITE_CTRADER` | 0 | 1 = also write `ctrader.depth` / `ctrader.spot` to `ct_depth` / `ct_spot` (prefix only, never the suffix) and create them; required with `BN_STREAM=MD_CTRADER` (refused otherwise: every message would be acked unwritten) |
| `BN_DELIVER_POLICY` | `new` | start policy when the durable is created: `new` (skip any backlog), `all`, `last` |
| `BN_ACK_POLICY` | `all` | on creation: `all` (one ack per batch) or `explicit` (one per message) |
| `BN_ACK_WAIT_S` | 60 | on creation: redelivery after this long unacked |
| `BN_MAX_ACK_PENDING` | 200 000 | on creation; must be >= 2 x `BN_MAX_BATCH_MSGS` |
| `BN_FETCH_BATCH` | 2 000 | messages per pull request |
| `QDB_LINGER_MS` | 200 | collect this long after the first message of a batch |
| `BN_MAX_BATCH_MSGS` | 50 000 | flush early at this many messages (bounds memory) |
| `QDB_BATCH_ROWS` | 50 000 | rows per ILP request (one WAL commit per table and chunk) |
| `LAG_CAP_S` | 120 | skip to the end when a message is older than this (server store time); 0 = off |
| `LAG_CAP_PENDING` | 2 000 000 | ... or when more messages than this wait behind it; 0 = off |
| `LAG_CAP_MIN_INTERVAL_S` | 30 | at most one skip per interval |
| `GAP_GRACE_S` | 30 | a producer gap is reported (dp_gap) after staying open this long |
| `PROBE_INTERVAL_S` / `PROBE_TIMEOUT_S` | 2 / 3 | visibility probe (dp_visibility); 0 = off |
| `METRICS_INTERVAL_S` | 10 | metrics log line |
| `STOP_TIMEOUT_S` | 20 | SIGTERM: time to write and ack the batch in hand |
| `ENSURE_TABLES` | 1 | create missing tables at startup |

Every 10 s: `INFO bn_qdb_writer: metrics {"sink":{...},"visible_ms_p50_p99":[p50,p99],"MD_BINANCE":{...}}`, the
shape of the Python line. `sink`: `rows`, `rows.<table>`, `commits.<table>`, `batches`, `msgs`, `bad_msgs`,
`bad_rows`, `skipped_msgs`, `skipped_rows`, `write_errors`, `write_ms_last`, `ilp_lag_ms_last`, `visible_ms_last`,
`gaps_reported`, `probe_timeouts`, `lag_skips`, `lag_skipped_msgs`. `MD_BINANCE`: `fetched`, `processed`,
`rejected`, `redelivered`, `sink_errors`, `ack_errors`, `fetch_errors`, `gaps`, `gap_msgs`, `late`, `dups`,
`open_gaps`, `lag_ms_last` (now - ts_pub of the newest acked message), `recv_lag_ms_last`, `pending_last` (from
the last delivery), `num_pending`, `num_ack_pending`, `num_redelivered_server`, `ack_floor_age_s` (consumer info
every 5 s).

The status page (`webapp/status.py`) shows the unit `dataplane-bn-writer.service` in the qdb_writer section (it does not
yet show `dataplane-ct-writer` or the `ct_writer` durable), the durable `MD_BINANCE/bn_writer` in the bus section (warn 60 s / down 300 s without ack-floor
progress while work is pending), counts `dp_gap` producer gaps without the `lagskip:*` rows, and has a "lag skips"
item (warn when the lag cap fired in the last 24 h).

## Tests

```
cd rust/bn-qdb-writer && cargo test --release                     # unit, fixture parity, loop with fake bus + sink
cd ../.. && venv/bin/python -m pytest rust/bn-qdb-writer/tests/parity -q   # live parity against dataplane/
```

The bn-collector-only types have their own fixtures (`tests/fixtures/extra_parity_*`, `pyref.py xcases`), so the
existing `parity_*` fixtures are unchanged.

* `src/*` unit tests: envelope decode and every reject rule, float repr, JSON types, gap tracker and reporter
  (the Python test scenarios), sort/chunk/bisect of the ILP write, config, DDL, ack-subject parsing.
* `tests/parity.rs`: the committed fixtures (4 043 envelopes: the six `binance.*` goldens compact and as stored,
  4 000 synthetic ones with edge values, symbols needing escapes, ints in float columns, missing and extra keys,
  0-6 levels, legacy types, and every reject rule) against the Python output, per message and as the exact
  request bodies of one batch.
* `tests/ct_parity.rs`: `WRITE_CTRADER=1` against the Python output on 3 020 cTrader cases
  (`tests/fixtures/ct_parity_*`: the two `ctrader.*` goldens compact and as stored, the `golden_cases` /
  `test_ct_writer` adapter inputs with the raw integer levels, synthetic depth and spot envelopes with edge values,
  escapes and unicode in symbols and levels, nulls, ints in float columns, missing keys, some Binance messages, the
  cTrader reject rules); per-table request bodies; prefix without suffix; with the switch off every ct message is
  `UNSUPPORTED` exactly as before; with it on the Binance fixtures are unchanged.
* `tests/writer_loop.rs`: the loop with a fake bus and a fake QuestDB: no ack before the write of every message
  it covers (AckAll and explicit), retry in place, lag cap by age and by pending (batch in hand written first,
  skip recorded), rejects, bad and legacy messages, producer gaps, stop row; a ct instance (rows, acks, one
  visibility probe per group) and ct messages skipped with the switch off.
* `tests/parity/e2e_ct.py QDB_URL NATS_URL`: end to end against a **throwaway** QuestDB and NATS (refuses ports
  9000 / 4222): the Python writer code and the binary (over a fresh MD_CTRADER stream) write the ct cases; compares
  columns, DEDUP keys and every row of `ct_depth` / `ct_spot`. Throwaway instances from the local images:
  `docker run -d --rm --name zz-ctw-test-qdb -p 127.0.0.1:19900:9000 questdb/questdb:10.1.0` and
  `docker run -d --rm --name zz-ctw-test-nats -p 127.0.0.1:14222:4222 nats:2.15.2 -js`, `docker stop` both after.
* `tests/parity/test_parity.py`: regenerates the cases and compares the binary with the current Python code live
  (plain, prefix + suffix, QDB_SKIP), reject reasons, DDL, 200 k float reprs, and that the committed fixtures are
  current (also the ct ones, and the ct DDL with `WRITE_CTRADER=1`). Regenerate the fixtures after an intentional
  change: `pyref.py cases`, `pyref.py dump`, `pyref.py batch`, and `pyref.py ctcases` with `dump` / `batch` on its
  output for `ct_parity_*` (see its docstring).

## Benchmark (2026-11-23, this host, 8 cores at load ~18)

Same synthetic messages for both (`pyref.py synth`): the live MD_BINANCE mix of 13:15-14:15 UTC from the QuestDB
row counts (book_ticker 91.8 %, agg_trade 7.0 %, book_l5 1.0 %, mark_price 0.12 %, depth_snapshot 0.07 %). The
journal metrics lines only carry commit counts per table, not rows, so the row counts give the mix.

| | Python qdb_writer | Rust bn-qdb-writer | ratio |
|---|---|---|---|
| hot path, no I/O (decode + validate + gaps + rows + bodies), msgs per CPU-s | 21 700 | 202 000 | 9.3x |
| end to end, 500 k msgs through a throwaway NATS (2.15.2) to a fake QuestDB, msgs per CPU-s | 9 500 | 103 000 | 10.9x |
| same run, msgs per wall-second | 6 700 | 54 000 | 8x |

End to end into the real QuestDB (scratch `zz_bench_*` tables, dropped afterwards): 30 k current messages and the
4 043 parity cases, written once by each writer, gave identical tables (columns, types, every row).

## Cutover runbook (MD_BINANCE; executed 2026-11-23, kept as the reinstall and rollback reference)

Production runs from the main checkout. Commands as root. Steps 1-6 are how the writer was installed; to reinstall
a binary use steps 1 and 4a only.

**1. Build and install the binary** (from `main`):

```
cd /root/axioma-analytics/rust/bn-qdb-writer
/root/.cargo/bin/cargo build --release --locked        # offline after the first fetch: add --offline
./target/release/bn-qdb-writer ddl | head -c 200        # smoke test, prints the DDL as JSON
install -m 0755 target/release/bn-qdb-writer /usr/local/bin/bn-qdb-writer
```

**2. Install the unit** (not enabled yet). An env file is optional; the defaults are the production values
(`TABLE_SUFFIX` empty: the live `bn_*` tables).

```
cp /root/axioma-analytics/deploy/dataplane-bn-writer.service /etc/systemd/system/
systemctl daemon-reload
```

**3. Tell the Python writer to drop MD_BINANCE** (takes effect at its next restart, step 4b):

```
printf "WRITER_EXCLUDE_STREAMS=MD_BINANCE\n" | tee -a /etc/dataplane/qdb-writer.env
```

**4. Start order**: the Rust writer first, so fresh data never pauses; the overlap is harmless (both write the
same rows into DEDUP tables, and the Python writer is behind anyway).

```
systemctl enable --now dataplane-bn-writer        # a: creates MD_BINANCE/bn_writer (deliver new) and writes
journalctl -u dataplane-bn-writer -n 20 --no-pager  #    "creating durable", "starting", then metrics lines
systemctl restart dataplane-qdb-writer            # b: SIGTERM finishes its batch; restarts on OPS + MD_CTRADER
journalctl -u dataplane-qdb-writer -n 5 --no-pager  #    starting: ... consumers=[('OPS', ...), ('MD_CTRADER', ...)]
```

**5. Verify** (within 5 minutes):

```
journalctl -u dataplane-bn-writer --since -2min --no-pager | grep metrics | tail -1
#   MD_BINANCE.processed growing, lag_ms_last below ~1000, sink.write_errors 0, sink.lag_skips absent
curl -sG localhost:9000/exec --data-urlencode "query=SELECT symbol, max(ts), count() FROM bn_book_ticker WHERE ts > dateadd('m', -2, now())"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT symbol, max(ts), count() FROM bn_agg_trade WHERE ts > dateadd('m', -2, now())"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT ts, kind, detail FROM dp_writer_event WHERE ts > dateadd('h', -1, now()) ORDER BY ts DESC LIMIT 5"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT target, count(), avg(latency_us) / 1000 FROM dp_visibility WHERE ts > dateadd('m', -10, now())"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT * FROM dp_gap WHERE ts > dateadd('h', -1, now())"
curl -s "localhost:8222/jsz?consumers=true" | /root/axioma-analytics/venv/bin/python -c "import json,sys; [print(s['name'], c['name'], c['num_pending'], c['num_ack_pending']) for a in json.load(sys.stdin)['account_details'] for s in a['stream_detail'] for c in s.get('consumer_detail') or []]"
```

Every collector symbol should have rows less than a few seconds old (book_ticker `max(ts)`), `bn_writer` pending
near 0, the newest `dp_writer_event` a `start` with `writer=bn-qdb-writer`, and the status page qdb_writer section
showing `dataplane-bn-writer.service` ok and "lag skips" ok. Compare rates with the previous hour if in doubt
(the rows written per table are also in the metrics line, `rows.<table>`).

**6. Delete the old Python durable `MD_BINANCE/qdb_writer`** (done 2026-11-23 16:43). Its cursor was hours behind and
only grew; it is of no use for a rollback (see below, a rollback starts a fresh one).

```
/root/axioma-analytics/venv/bin/python -c "
import asyncio, nats
async def main():
    nc = await nats.connect('nats://127.0.0.1:4222')
    await nc.jetstream().delete_consumer('MD_BINANCE', 'qdb_writer')
    await nc.close()
asyncio.run(main())"
```

`dataplane/streams.py` no longer provisions a consumer on MD_BINANCE, so `python -m dataplane provision` does not
re-create it. (Do not run `provision` before `streams.py` is fixed: it still says MD_BINANCE `max_bytes` 150 GB while
the live stream is 200 GiB, and would lower it.)

A P9 table swap of a `bn_*` table (`dataplane/qdb_recreate.py`) must stop `dataplane-bn-writer`, not only
`dataplane-qdb-writer`: `p9.writer_of` names `dataplane-bn-writer` for the bn_* market tables. A dp_* swap must stop both writers (see the ct caveat below).

### Rollback

```
systemctl disable --now dataplane-bn-writer
sed -i "/^WRITER_EXCLUDE_STREAMS=/d" /etc/dataplane/qdb-writer.env
# the Python writer needs MD_BINANCE/qdb_writer; (re)create it at the end of the stream, then restart:
/root/axioma-analytics/venv/bin/python -c "
import asyncio, nats
from nats.js.api import ConsumerConfig, AckPolicy, DeliverPolicy
async def main():
    nc = await nats.connect('nats://127.0.0.1:4222'); js = nc.jetstream()
    try:
        await js.delete_consumer('MD_BINANCE', 'qdb_writer')
    except Exception:
        pass
    await js.add_consumer('MD_BINANCE', ConsumerConfig(name='qdb_writer', durable_name='qdb_writer',
        ack_policy=AckPolicy.EXPLICIT, deliver_policy=DeliverPolicy.NEW, ack_wait=30.0, max_ack_pending=20000, max_deliver=-1))
    await nc.close()
asyncio.run(main())"
systemctl restart dataplane-qdb-writer
```

The data written by the Rust writer stays (same rows). The `bn_writer` durable can stay for a later attempt (it
then accumulates pending messages and shows as down on the status page: delete it the same way as in step 6 with
`'bn_writer'` if the Rust writer is not coming back soon).

## cTrader cutover runbook (executed 2026-11-24 00:14 UTC, kept as the reinstall and rollback reference)

Moved MD_CTRADER (`ct_depth` / `ct_spot`) from `dataplane-qdb-writer` to the second Rust instance,
`dataplane-ct-writer` (same binary, `BN_STREAM=MD_CTRADER`, `WRITE_CTRADER=1`, durable `ct_writer`, no lag cap).
Commands as root.

**1. Build and install the binary.** The running `dataplane-bn-writer` keeps the old inode until it is restarted;
the new binary writes byte-identical MD_BINANCE rows, so restarting it is optional (do it to run one version).

```
cd /root/axioma-analytics/rust/bn-qdb-writer
/root/.cargo/bin/cargo build --release --locked
BN_STREAM=MD_CTRADER WRITE_CTRADER=1 ./target/release/bn-qdb-writer ddl | grep -c ct_depth   # 1: the ct DDL is there
install -m 0755 target/release/bn-qdb-writer /usr/local/bin/bn-qdb-writer
cp /root/axioma-analytics/deploy/dataplane-ct-writer.service /etc/systemd/system/ && systemctl daemon-reload
```

**2. Start the Rust ct writer first.** It creates `MD_CTRADER/ct_writer` with deliver new (nothing is replayed); the
overlap with the Python writer is harmless (both write the same rows into DEDUP tables).

```
systemctl enable --now dataplane-ct-writer
journalctl -u dataplane-ct-writer -n 20 --no-pager   # creating durable MD_CTRADER/ct_writer, starting: ... ctrader=1
```

**3. Then drop MD_CTRADER from the Python writer** (it keeps OPS, i.e. `bn_collector_event`):

```
sed -i "/^WRITER_EXCLUDE_STREAMS=/c WRITER_EXCLUDE_STREAMS=MD_BINANCE,MD_CTRADER" /etc/dataplane/qdb-writer.env
grep WRITER_EXCLUDE_STREAMS /etc/dataplane/qdb-writer.env      # MD_BINANCE,MD_CTRADER
systemctl restart dataplane-qdb-writer
journalctl -u dataplane-qdb-writer -n 5 --no-pager    # starting: ... consumers=[(OPS, qdb_writer)]
```

**4. Verify** (within 5 minutes): `MD_CTRADER.processed` growing and `sink.write_errors` 0 in the
`dataplane-ct-writer` metrics line; `ct_depth` / `ct_spot` rows less than a few seconds old for every collected
symbol; `dp_visibility` rows with `target = ct_depth`; `ct_writer` pending near 0 (jsz command of the Binance
runbook, step 5).

```
journalctl -u dataplane-ct-writer --since -2min --no-pager | grep metrics | tail -1
curl -sG localhost:9000/exec --data-urlencode "query=SELECT account, symbol_id, max(ts), count() FROM ct_depth WHERE ts > dateadd('m', -5, now())"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT account, symbol_id, max(ts), count() FROM ct_spot WHERE ts > dateadd('m', -5, now())"
curl -sG localhost:9000/exec --data-urlencode "query=SELECT target, count(), avg(latency_us) / 1000 FROM dp_visibility WHERE ts > dateadd('m', -10, now())"
```

**5. Open follow-ups** (code changes, not done; checked against the repo on 2026-11-24):
- `dataplane/streams.py` still provisions `MD_CTRADER/qdb_writer`. The durable exists and nothing consumes it (2.95 M
  pending on 2026-11-24). Remove it from `streams.py`, then delete the durable as in step 6 of the Binance runbook
  (stream `MD_CTRADER`, durable `qdb_writer`).
- `dataplane/p9.py` `writer_of` (lines 69-70) still maps `ct_depth` / `ct_spot` to `dataplane-qdb-writer`; a P9 swap of a
  ct table must stop `dataplane-ct-writer`, and a dp_* swap must stop every writer.
- `webapp/status.py` (`BUS_CONSUMERS`, `PLATFORM_UNITS`) lists `bn_writer` and `dataplane-bn-writer` but not `ct_writer`
  or `dataplane-ct-writer`.

### Rollback (cTrader)

```
sed -i "/^WRITER_EXCLUDE_STREAMS=/c WRITER_EXCLUDE_STREAMS=MD_BINANCE" /etc/dataplane/qdb-writer.env
systemctl restart dataplane-qdb-writer          # resumes MD_CTRADER/qdb_writer from its cursor (it still exists)
systemctl disable --now dataplane-ct-writer
```

Restart the Python writer before stopping the Rust one so there is no hole. If `MD_CTRADER/qdb_writer` was already
deleted, re-create it first as in the Binance rollback (stream `MD_CTRADER`, deliver new). The rows the Rust writer
wrote stay (identical). Delete `MD_CTRADER/ct_writer` if the Rust writer is not coming back soon.

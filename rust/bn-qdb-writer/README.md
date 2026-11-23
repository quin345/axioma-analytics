# bn-qdb-writer

The MD_BINANCE half of the data-plane QuestDB writer, in Rust. It pulls the `MD_BINANCE` JetStream stream
(durable `bn_writer`) and writes the `bn_*` tables over QuestDB ILP/HTTP, with the same rows the Python
`dataplane-qdb-writer` (`dataplane/qdb_writer.py`) writes. The Python writer keeps `OPS` (collector events) and
`MD_CTRADER` and drops `MD_BINANCE` with `WRITER_EXCLUDE_STREAMS=MD_BINANCE`.

Why: on 2026-11-23 a market burst (BTCUSDT/ETHUSDT agg trades ~40x) took the Python writer past its ~5 k msgs/s
(one core, `CPUQuota=100%`) and the MD_BINANCE backlog past 2.3 M on a CPU-starved host. This writer uses about a
tenth of the CPU per message and bounds the lag instead of the completeness (owner decision: losing minutes to
hours of data is acceptable).

Standalone crate (no workspace at `rust/`), binary `bn-qdb-writer`, unit `deploy/dataplane-bn-writer.service`.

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
  `PROBE_INTERVAL_S` on its own thread, the newest `bn_book_ticker` row of a batch, else `bn_agg_trade`, as in Python).
* **SIGTERM**: stop pulling, write and ack the batch in hand within `STOP_TIMEOUT_S` (20 s), write a
  `dp_writer_event` stop row, exit. If QuestDB does not answer in time, the batch stays unacked (redelivered) and
  the exit code is 1. Measured: 0.01 s normally, 20.0 s with QuestDB down.
* **Startup**: `CREATE TABLE IF NOT EXISTS` for the five `bn_*` tables it writes, `bn_collector_event` and the three
  `dp_*` tables (DDL identical to `qdb_writer.ddl_statements`; `ENSURE_TABLES=0` skips it), a `dp_writer_event` start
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
  duplicate JSON keys are an error here (orjson: last wins); `ctrader.*` envelopes (never on MD_BINANCE) are
  counted as `skipped_msgs` instead of written to `ct_*`; a non-string `type` is a reject here (Python raises
  TypeError and the consumer task dies).

## Configuration (environment; `/etc/dataplane/bn-writer.env` under systemd)

| variable | default | meaning |
|---|---|---|
| `NATS_URL` | `nats://127.0.0.1:4222` | bus |
| `QUESTDB_HTTP` | `http://127.0.0.1:9000` | ILP `/write` and SQL `/exec` |
| `TABLE_PREFIX` / `TABLE_SUFFIX` | empty | physical names as in qdb_writer.Config: `bn_*` get prefix + suffix, `dp_*` the prefix only |
| `QDB_SKIP` | empty | `SYMBOL:table,...` as in the Python writer (rows dropped, message acked, `skipped_rows`) |
| `BN_STREAM` / `BN_DURABLE` | `MD_BINANCE` / `bn_writer` | the durable this writer owns (independent of the Python `qdb_writer`) |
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

The status page (`webapp/status.py`) shows the unit `dataplane-bn-writer.service` in the qdb_writer section (n/a
until installed), the durable `MD_BINANCE/bn_writer` in the bus section (warn 60 s / down 300 s without ack-floor
progress while work is pending), counts `dp_gap` producer gaps without the `lagskip:*` rows, and has a "lag skips"
item (warn when the lag cap fired in the last 24 h).

## Tests

```
cd rust/bn-qdb-writer && cargo test --release                     # unit, fixture parity, loop with fake bus + sink
cd ../.. && venv/bin/python -m pytest rust/bn-qdb-writer/tests/parity -q   # live parity against dataplane/
```

* `src/*` unit tests: envelope decode and every reject rule, float repr, JSON types, gap tracker and reporter
  (the Python test scenarios), sort/chunk/bisect of the ILP write, config, DDL, ack-subject parsing.
* `tests/parity.rs`: the committed fixtures (4 043 envelopes: the six `binance.*` goldens compact and as stored,
  4 000 synthetic ones with edge values, symbols needing escapes, ints in float columns, missing and extra keys,
  0-6 levels, legacy types, and every reject rule) against the Python output, per message and as the exact
  request bodies of one batch.
* `tests/writer_loop.rs`: the loop with a fake bus and a fake QuestDB: no ack before the write of every message
  it covers (AckAll and explicit), retry in place, lag cap by age and by pending (batch in hand written first,
  skip recorded), rejects, bad and legacy messages, producer gaps, stop row.
* `tests/parity/test_parity.py`: regenerates the cases and compares the binary with the current Python code live
  (plain, prefix + suffix, QDB_SKIP), reject reasons, DDL, 200 k float reprs, and that the committed fixtures are
  current. Regenerate the fixtures after an intentional change: `pyref.py cases`, `pyref.py dump`,
  `pyref.py batch` (see its docstring).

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

## Cutover runbook

Production runs from the main checkout; nothing here is done by the branch itself. Commands as root.

**1. Build and install the binary** (after the branch is merged into `main`):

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

**6. Delete the old Python durable `MD_BINANCE/qdb_writer`** once step 5 looks right (about 30 minutes in). Its
cursor is hours behind and only grows; the status page reports it as down until it is gone, and it is of no use
for a rollback (see below, a rollback starts a fresh one).

```
/root/axioma-analytics/venv/bin/python -c "
import asyncio, nats
async def main():
    nc = await nats.connect('nats://127.0.0.1:4222')
    await nc.jetstream().delete_consumer('MD_BINANCE', 'qdb_writer')
    await nc.close()
asyncio.run(main())"
```

Until `dataplane/streams.py` drops `qdb_writer` from MD_BINANCE (follow-up), `python -m dataplane provision`
re-creates it (deliver all = the whole 72 h stream as pending): do not run provision before that change, or
delete the durable again after it.

Also after the cutover: a P9 table swap of a `bn_*` table (`dataplane/qdb_recreate.py`) must stop
`dataplane-bn-writer`, not only `dataplane-qdb-writer` (`p9.writer_of` names `dataplane-bn-writer` for the bn_* market tables; a dp_* swap must stop both writers).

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

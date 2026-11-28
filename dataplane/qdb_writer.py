"""qdb-writer: durable bus consumers -> QuestDB (docs/DATA_PLATFORM.md section 3.1, phase P3).

    python -m dataplane.qdb_writer           # configuration by environment, see Config

One `Consumer` per (stream, durable) pair, default MD_BINANCE/qdb_writer, OPS/qdb_writer and (P5)
MD_CTRADER/qdb_writer. With QDB_LINGER_MS > 0 (default 150)
fetches are collected for that long (or QDB_BATCH_ROWS messages, at most 15 000, below the durable's
max_ack_pending) and written as one ILP request per table, sorted by ts: far fewer WAL commits.
A batch is acked only after QuestDB answered 2xx to the ILP write (rows.qdb_rows, the same row builders and
the same table layout as binance_collector). A failure raises, the consumer naks, the batch comes
back: every write is idempotent because the tables have DEDUP UPSERT KEYS (bn_collector_event gets
keys in the writer's copy, see binance_collector.schema.EVENT_DEDUP_KEYS).

TABLE_SUFFIX / TABLE_PREFIX name the physical tables: `_v2` writes the P3 shadow tables bn_*_v2 next to
the collector's own bn_* tables; empty writes bn_* (after the cutover). The suffix applies to the bn_* tables
only: the cTrader tables ct_depth / ct_spot (P5) are new, nobody else writes them, so they never get the
shadow suffix (TABLE_PREFIX still applies, for scratch tests).

WRITER_EXCLUDE_STREAMS = comma list of streams to leave out of WRITER_CONSUMERS (default: none). The cutover to
the Rust writer of MD_BINANCE (rust/bn-qdb-writer, unit dataplane-bn-writer, durable MD_BINANCE/bn_writer) sets
WRITER_EXCLUDE_STREAMS=MD_BINANCE: this writer then keeps OPS and MD_CTRADER only.

QDB_SKIP = comma list of SYMBOL:table pairs (e.g. BTCUSDT:bn_agg_trade): matching rows are not
written; the message is still acked, so the bus cursor advances (counted as skipped_rows). Other
symbols and tables are untouched. Mirrors the collector's QDB_SKIP_TABLES for the P3 comparison. Retired tables
(bn_depth_update, bn_book_l2) are still accepted and ignored.

Beside the data it writes three small tables (names get TABLE_PREFIX only):
  dp_gap         (ts, src, run, from_pseq, to_pseq)  pseq ranges still missing GAP_GRACE_S after the jump
  dp_visibility  (ts, target, recv_ts, latency_us)   probe: how long after recv_ts a row is queryable
  dp_writer_event(ts, kind, detail)                  start / stop
"""
import asyncio
import json
import logging
import os
import signal
import sys
import time
from collections import deque
from dataclasses import dataclass

import requests

from binance_collector.schema import TABLES, ddl_for

from .consumer import Consumer
from .gaps import GapTracker
from .metrics import Metrics
from .p9 import TTL_H
from .rows import KEYS, Row, format_rows, qdb_rows, supported
from .rows.questdb import BN_EXTRA_TABLES, CT_TABLES, bn_extra_ddl, ct_ddl

log = logging.getLogger("dataplane.qdb_writer")

DP_DDL = {
    "dp_gap": ("CREATE TABLE IF NOT EXISTS {t} (ts TIMESTAMP, src SYMBOL, run SYMBOL, from_pseq LONG, "
               f"to_pseq LONG) TIMESTAMP(ts) PARTITION BY HOUR TTL {TTL_H} HOURS WAL DEDUP UPSERT KEYS(ts, src, run, from_pseq)"),
    "dp_visibility": ("CREATE TABLE IF NOT EXISTS {t} (ts TIMESTAMP, target SYMBOL, recv_ts TIMESTAMP, "
                      f"latency_us LONG) TIMESTAMP(ts) PARTITION BY HOUR TTL {TTL_H} HOURS WAL"),
    "dp_writer_event": ("CREATE TABLE IF NOT EXISTS {t} (ts TIMESTAMP, kind SYMBOL, detail STRING) "
                        f"TIMESTAMP(ts) PARTITION BY HOUR TTL {TTL_H} HOURS WAL"),
}

# Visibility probe: logical table -> (natural-key column, symbol columns); with ts they find one row.
# Each target is probed on its own every PROBE_INTERVAL_S (a ct_depth probe is not starved by Binance volume).
PROBE_KEYS = {"bn_book_ticker": ("update_id", ("symbol",)), "bn_agg_trade": ("agg_id", ("symbol",)),
              "ct_depth": ("event_seq", ("account", "symbol_id"))}
# bn_book_ticker and bn_agg_trade share one probe slot (as before P5); ct_depth has its own
PROBE_GROUP = {"bn_book_ticker": "bn", "bn_agg_trade": "bn", "ct_depth": "ct"}


@dataclass(frozen=True)
class Config:
    nats_url: str = "nats://127.0.0.1:4222"
    questdb_http: str = "http://127.0.0.1:9000"
    prefix: str = ""
    suffix: str = ""
    consumers: tuple = (("MD_BINANCE", "qdb_writer"), ("OPS", "qdb_writer"), ("MD_CTRADER", "qdb_writer"))
    batch: int = 500
    chunk_rows: int = 20_000        # rows per ILP request (QDB_BATCH_ROWS)
    linger_ms: float = 150.0        # collect fetches this long before one write (QDB_LINGER_MS); 0 = per fetch
    max_batch_msgs: int = 15_000    # flush early at this many messages: below the durable's max_ack_pending (20 000)
    probe_interval_s: float = 2.0
    probe_timeout_s: float = 3.0
    gap_grace_s: float = 30.0
    metrics_interval_s: float = 10.0
    event_dedup: bool = True
    skip: frozenset = frozenset()   # {(SYMBOL, logical table)} acked without writing

    def table(self, logical):
        """Physical name of a logical table (the suffix is for the bn_* shadow tables only)."""
        if logical in CT_TABLES:
            return f"{self.prefix}{logical}"
        return f"{self.prefix}{logical}{self.suffix}"

    def dp_table(self, name):
        return f"{self.prefix}{name}"

    @property
    def names(self):
        """logical -> physical for every table the row builders can emit (rows.qdb_rows names=)."""
        return {t: self.table(t) for t in KEYS}


# Tables the writer no longer writes at all (2026-11-21); QDB_SKIP may still name them, so an
# env file that was not cleaned up does not stop the writer from starting.
RETIRED_TABLES = frozenset({"bn_depth_update", "bn_book_l2"})


def parse_skip(text):
    """'BTCUSDT:bn_depth_update, ...' -> frozenset({('BTCUSDT', 'bn_depth_update')}); SystemExit if malformed."""
    out = set()
    for item in (text or "").split(","):
        item = item.strip()
        if not item:
            continue
        sym, _, table = item.partition(":")
        sym, table = sym.strip().upper(), table.strip()
        if not sym or (table not in KEYS and table not in RETIRED_TABLES):
            raise SystemExit(f"QDB_SKIP: expected SYMBOL:table with a known bn_* table, got {item!r}")
        out.add((sym, table))
    return frozenset(out)


def _nonneg(e, name, default):
    try:
        v = float(e.get(name, default))
    except ValueError:
        raise SystemExit(f"{name} must be a number >= 0, got {e.get(name)!r}")
    if v < 0:
        raise SystemExit(f"{name} must be >= 0, got {v}")
    return v


def _pos_int(e, name, default):
    try:
        v = int(e.get(name, default))
    except ValueError:
        raise SystemExit(f"{name} must be an integer >= 1, got {e.get(name)!r}")
    if v < 1:
        raise SystemExit(f"{name} must be >= 1, got {v}")
    return v


DEFAULT_CONSUMERS = "MD_BINANCE:qdb_writer,OPS:qdb_writer,MD_CTRADER:qdb_writer"


def exclude_streams(pairs, text):
    """WRITER_EXCLUDE_STREAMS: drop the (stream, durable) pairs of these streams, e.g. "MD_BINANCE" once the
    Rust bn-qdb-writer (rust/bn-qdb-writer, unit dataplane-bn-writer) writes the bn_* tables. Empty = keep all.
    SystemExit if a name is not among the consumers (a typo would silently keep two writers on the stream)
    or nothing would be left."""
    drop = {s.strip() for s in (text or "").split(",") if s.strip()}
    if not drop:
        return pairs
    have = [s for s, _ in pairs]
    unknown = sorted(drop - set(have))
    if unknown:
        raise SystemExit(f"WRITER_EXCLUDE_STREAMS: {unknown} not among the writer's streams {have}")
    left = tuple(p for p in pairs if p[0] not in drop)
    if not left:
        raise SystemExit("WRITER_EXCLUDE_STREAMS excludes every stream: nothing left to consume")
    return left


def load_config(env=None):
    e = os.environ if env is None else env
    pairs = tuple(tuple(p.strip().split(":", 1)) for p in
                  e.get("WRITER_CONSUMERS", DEFAULT_CONSUMERS).split(",") if p.strip())
    pairs = exclude_streams(pairs, e.get("WRITER_EXCLUDE_STREAMS", ""))
    return Config(
        nats_url=e.get("NATS_URL", "nats://127.0.0.1:4222"),
        questdb_http=e.get("QUESTDB_HTTP", "http://127.0.0.1:9000").rstrip("/"),
        prefix=e.get("TABLE_PREFIX", ""), suffix=e.get("TABLE_SUFFIX", ""), consumers=pairs,
        batch=int(e.get("BATCH", 500)),
        linger_ms=_nonneg(e, "QDB_LINGER_MS", 150.0), chunk_rows=_pos_int(e, "QDB_BATCH_ROWS", 20_000),
        max_batch_msgs=min(_pos_int(e, "QDB_BATCH_ROWS", 20_000), 15_000),
        probe_interval_s=float(e.get("PROBE_INTERVAL_S", 2)),
        gap_grace_s=float(e.get("GAP_GRACE_S", 30)),
        metrics_interval_s=float(e.get("METRICS_INTERVAL_S", 10)),
        event_dedup=e.get("EVENT_DEDUP", "1") not in ("0", "false", "no"),
        skip=parse_skip(e.get("QDB_SKIP", "")))


def ddl_statements(cfg):
    """[(physical table, DDL)]: the bn_* layout of binance_collector.schema under the configured names,
    the cTrader tables ct_depth / ct_spot (rows.questdb.DDL: HOUR partitions, TTL p9.TTL_H HOURS, DEDUP),
    plus the dp_* bookkeeping tables."""
    out = [(cfg.table(t), ddl_for(t, cfg.table(t), dedup_events=cfg.event_dedup)) for t in TABLES]
    out += [(cfg.table(t), bn_extra_ddl(t, cfg.table(t))) for t in BN_EXTRA_TABLES]
    out += [(cfg.table(t), ct_ddl(t, cfg.table(t))) for t in CT_TABLES]
    out += [(cfg.dp_table(n), d.format(t=cfg.dp_table(n))) for n, d in DP_DDL.items()]
    return out


# -- gap detection --------------------------------------------------------------------------------
class GapReporter:
    """GapTracker (by (src, run, pseq)) that only reports a gap once it has stayed open for
    `grace_s`: a producer retry can deliver a message after later ones (reported by the tracker as
    gap, then late), which is not a loss. Pass one per consumer as `Consumer(gaps=...)`."""

    def __init__(self, grace_s=30.0, clock=time.monotonic, tracker=None):
        self.tracker = tracker or GapTracker()
        self.grace_s = grace_s
        self.clock = clock
        self._seen = {}          # (src, run, lo, hi) -> first time seen missing
        self._reported = {}      # (src, run) -> [(lo, hi)] already reported

    def observe(self, src, run, pseq):
        res = self.tracker.observe(src, run, pseq)
        if res[0] == "gap":
            self._seen[(src, run, res[1], res[2])] = self.clock()
        return res

    def missing(self, *a, **k):
        return self.tracker.missing(*a, **k)

    def due(self):
        """-> [(src, run, lo, hi)] gaps open for >= grace_s and not reported before."""
        now = self.clock()
        cur = set(self.tracker.missing())
        self._seen = {k: t for k, t in self._seen.items() if k in cur}
        out = []
        for k in sorted(cur):
            t = self._seen.setdefault(k, now)
            if now - t < self.grace_s:
                continue
            src, run, lo, hi = k
            if any(a <= lo and hi <= b for a, b in self._reported.get((src, run), ())):
                continue
            self._reported.setdefault((src, run), []).append((lo, hi))
            out.append(k)
        return out

    def open_count(self):
        return len(self.tracker.missing())


# -- the sink ---------------------------------------------------------------------------------------
class QdbSink:
    """Sink for Consumer: envelopes -> rows -> ILP/HTTP, raising on anything but a confirmed write.

    `send(rows) -> (status, text)` (blocking, run in a thread) is the QuestDB write; the default
    posts ILP lines to /write. 4xx (QuestDB refuses the data) is isolated down to the offending rows
    by bisection: those rows are logged and counted (`bad_rows`) and the rest is written, so one
    poison row cannot stall the stream. 5xx, timeouts and refused connections raise.
    """

    def __init__(self, cfg, send=None, query=None, metrics=None):
        self.cfg = cfg
        self.names = cfg.names
        self._rev = {v: k for k, v in cfg.names.items()}
        self.metrics = metrics or Metrics()
        self._session = None
        self._send = send or self._http_send
        self._query = query or self._http_query
        self._extra = []            # bookkeeping rows (dp_visibility, dp_writer_event) for the next write
        self._probe = None          # running probe task (the newest one)
        self._probes = {}           # probe group -> running task
        self._last_probe = {}       # probe group -> monotonic time of the last probe
        self.latencies = deque(maxlen=1000)    # recent visibility latencies, ms

    # -- QuestDB I/O (blocking; called through asyncio.to_thread) ------------------------------------
    def _http(self):
        if self._session is None:
            self._session = requests.Session()
        return self._session

    def _http_send(self, rows):
        r = self._http().post(self.cfg.questdb_http + "/write?precision=u",
                              data=format_rows(rows).encode(), timeout=15)
        return r.status_code, r.text[:300]

    def _http_query(self, sql):
        r = self._http().get(self.cfg.questdb_http + "/exec", params={"query": sql}, timeout=10)
        return r.json()

    # -- Sink contract ---------------------------------------------------------------------------------
    async def write(self, envs):
        rows = []
        for env in envs:
            if not supported(env.type):
                self.metrics.inc("skipped_msgs")
                continue
            try:
                built = qdb_rows(env, self.names)
                if self.cfg.skip:
                    kept = [r for r in built if (str(r.symbols.get("symbol", "")).upper(),
                                                 self._rev.get(r.table)) not in self.cfg.skip]
                    self.metrics.inc("skipped_rows", len(built) - len(kept))
                    built = kept
                rows += built
            except (KeyError, TypeError, ValueError, IndexError) as e:
                self.metrics.inc("bad_msgs")
                log.error("cannot build rows for %s (%r), skipped", env.msg_id, e)
        extra, self._extra = self._extra, []
        t0 = time.monotonic()
        try:
            await self.write_rows(rows + extra)
        except BaseException:
            self._extra = extra + self._extra      # bookkeeping rows ride along with the retry
            raise
        self.metrics.set("write_ms_last", round((time.monotonic() - t0) * 1000, 2))
        self.metrics.inc("msgs", len(envs))
        if envs:
            self.metrics.set("ilp_lag_ms_last", round((time.time_ns() // 1000 - envs[-1].ts_recv) / 1000, 2))
        self._maybe_probe(rows)

    async def write_rows(self, rows):
        """Write rows, one ILP request (= one WAL commit) per table and chunk_rows, each table sorted by
        its designated timestamp; raises unless QuestDB confirmed all of them (bad rows excepted)."""
        n = self.cfg.chunk_rows
        by_table = {}
        for r in rows:
            by_table.setdefault(r.table, []).append(r)
        for table, rs in by_table.items():
            rs.sort(key=lambda r: r.at_us)          # stable: equal ts keep arrival order
            for i in range(0, len(rs), n):
                await self._write_chunk(rs[i:i + n])

    async def _write_chunk(self, rows):
        if not rows:
            return
        try:
            code, text = await asyncio.to_thread(self._send, rows)
        except Exception as e:
            self.metrics.inc("write_errors")
            raise RuntimeError(f"questdb write failed: {e!r}") from e
        if code in (200, 204):
            self.metrics.inc("rows", len(rows))
            self.metrics.inc("batches")
            self.metrics.inc(f"commits.{rows[0].table}")
            return
        if 400 <= code < 500:
            if len(rows) == 1:
                self.metrics.inc("bad_rows")
                log.error("questdb rejected a row, skipped: status=%s body=%s table=%s ts=%s", code, text,
                          rows[0].table, rows[0].at_us)
                return
            mid = len(rows) // 2
            await self._write_chunk(rows[:mid])
            await self._write_chunk(rows[mid:])
            return
        self.metrics.inc("write_errors")
        raise RuntimeError(f"questdb write error: status={code} body={text}")

    def add_extra(self, rows):
        self._extra += rows

    # -- visibility probe ---------------------------------------------------------------------------------
    def _maybe_probe(self, rows):
        if self.cfg.probe_interval_s <= 0:
            return
        now = time.monotonic()
        for logical, (keycol, symcols) in PROBE_KEYS.items():
            group = PROBE_GROUP[logical]
            running = self._probes.get(group)
            if (running is not None and not running.done()) or \
                    now - self._last_probe.get(group, -1e18) < self.cfg.probe_interval_s:
                continue
            table = self.names[logical]
            for r in reversed(rows):
                if r.table == table:
                    self._last_probe[group] = now
                    self._probe = self._probes[group] = asyncio.create_task(
                        self._probe_row(table, keycol, r, symcols))
                    break

    async def _probe_row(self, table, keycol, row, symcols=("symbol",)):
        """Poll until the row is returned by a query; record now - recv_ts."""
        where = " AND ".join("%s = '%s'" % (c, str(row.symbols[c]).replace("'", "")) for c in symcols)
        sql = (f"SELECT 1 FROM {table} WHERE ts = cast({row.at_us} as timestamp) AND {where} "
               f"AND {keycol} = {int(row.columns[keycol])} LIMIT 1")
        recv_ts = row.columns.get("recv_ts", row.columns.get("ts_recv"))
        end = time.monotonic() + self.cfg.probe_timeout_s
        try:
            while time.monotonic() < end:
                body = await asyncio.to_thread(self._query, sql)
                visible_us = time.time_ns() // 1000
                if body.get("count", 0) >= 1 or body.get("dataset"):
                    lat = visible_us - recv_ts
                    self.latencies.append(lat / 1000)
                    self.metrics.set("visible_ms_last", round(lat / 1000, 2))
                    self._extra.append(Row(self.cfg.dp_table("dp_visibility"), {"target": table},
                                           {"recv_ts": recv_ts, "latency_us": lat}, visible_us))
                    return
                await asyncio.sleep(0.01)
            self.metrics.inc("probe_timeouts")
        except Exception as e:
            self.metrics.inc("probe_errors")
            log.debug("probe failed: %r", e)

    def visibility_ms(self):
        """(p50, p99) over the recent probes, or None."""
        if not self.latencies:
            return None
        v = sorted(self.latencies)
        return v[len(v) // 2], v[min(len(v) - 1, int(len(v) * 0.99))]


# -- start-up: tables ------------------------------------------------------------------------------------
def ensure_tables(cfg, retry_for=300.0, query=None):
    """CREATE TABLE IF NOT EXISTS for every table; waits for QuestDB to come up."""
    end = time.monotonic() + retry_for
    delay = 1.0
    for name, ddl in ddl_statements(cfg):
        while True:
            try:
                if query:
                    body = query(ddl)
                else:
                    body = requests.get(cfg.questdb_http + "/exec", params={"query": ddl}, timeout=15).json()
                if "error" in body:
                    raise RuntimeError(body["error"])
                break
            except Exception as e:
                if time.monotonic() > end:
                    raise SystemExit(f"cannot create {name}: {e!r}")
                log.warning("schema setup failed for %s (%r), retrying", name, e)
                time.sleep(delay)
                delay = min(delay * 2, 15)
    log.info("tables ready: %s", ", ".join(n for n, _ in ddl_statements(cfg)))


# -- the service -----------------------------------------------------------------------------------------
async def connect(cfg, stop):
    import nats
    while not stop.is_set():
        try:
            return await nats.connect(cfg.nats_url, name="dataplane-qdb-writer", connect_timeout=3,
                                      max_reconnect_attempts=-1, reconnect_time_wait=0.5)
        except Exception as e:
            log.warning("cannot connect to NATS (%r), retrying", e)
            await asyncio.sleep(2)
    return None


async def run(cfg):
    from nats.js.errors import NotFoundError
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await asyncio.to_thread(ensure_tables, cfg)
    nc = await connect(cfg, stop)
    if nc is None:
        return 0
    js = nc.jetstream()
    sink = QdbSink(cfg)
    reporters, consumers = {}, {}
    for stream, durable in cfg.consumers:
        try:
            await js.consumer_info(stream, durable)
        except NotFoundError:
            log.error("consumer %s/%s does not exist: run `python -m dataplane provision`", stream, durable)
            await nc.close()
            return 2
        reporters[stream] = GapReporter(cfg.gap_grace_s)
        consumers[stream] = Consumer(js, stream, durable, sink, nc=nc, batch=cfg.batch, gaps=reporters[stream],
                                     linger_s=cfg.linger_ms / 1000, max_batch_msgs=cfg.max_batch_msgs)
    await sink.write_rows([Row(cfg.dp_table("dp_writer_event"), {"kind": "start"},
                               {"detail": f"suffix={cfg.suffix!r} prefix={cfg.prefix!r} consumers={list(cfg.consumers)} "
                                          f"skip={sorted(f'{s}:{t}' for s, t in cfg.skip)}"},
                               time.time_ns() // 1000)])
    log.info("starting: suffix=%r prefix=%r consumers=%s questdb=%s skip=%s", cfg.suffix, cfg.prefix,
             list(cfg.consumers), cfg.questdb_http, sorted(f"{s}:{t}" for s, t in cfg.skip))

    async def gap_loop():
        while True:
            await asyncio.sleep(5)
            rows = []
            for stream, rep in reporters.items():
                for src, run_, lo, hi in rep.due():
                    log.error("gap confirmed: stream=%s src=%s run=%s pseq %d..%d missing (%d messages)",
                              stream, src, run_[:8], lo, hi, hi - lo + 1)
                    rows.append(Row(cfg.dp_table("dp_gap"), {"src": src, "run": run_},
                                    {"from_pseq": lo, "to_pseq": hi}, time.time_ns() // 1000))
            if rows:
                sink.metrics.inc("gaps_reported", len(rows))
                try:
                    await sink.write_rows(rows)
                except Exception as e:
                    log.error("cannot record gaps (%r), will retry", e)
                    sink.add_extra(rows)

    async def metrics_loop():
        while True:
            await asyncio.sleep(cfg.metrics_interval_s)
            out = {"sink": sink.metrics.snapshot()}
            vis = sink.visibility_ms()
            if vis:
                out["visible_ms_p50_p99"] = [round(vis[0], 1), round(vis[1], 1)]
            for stream, c in consumers.items():
                out[stream] = c.metrics.snapshot()
                out[stream]["open_gaps"] = reporters[stream].open_count()
            log.info("metrics %s", json.dumps(out, default=str, separators=(",", ":")))

    tasks = [asyncio.create_task(c.run(), name=f"consumer-{s}") for s, c in consumers.items()]
    aux = [asyncio.create_task(gap_loop()), asyncio.create_task(metrics_loop())]
    waiter = asyncio.create_task(stop.wait())
    code = 0
    try:
        done, _ = await asyncio.wait(tasks + [waiter], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t is not waiter:
                code = 1
                log.error("consumer task ended: %r", t.exception())
    finally:
        for c in consumers.values():
            c.stop()                                  # finish and ack the batch in flight
        await asyncio.gather(*[asyncio.wait_for(t, 20) for t in tasks], return_exceptions=True)
        for t in aux + [waiter]:
            t.cancel()
        await asyncio.gather(*aux, waiter, return_exceptions=True)
        for t in sink._probes.values():
            t.cancel()
        try:
            sink.add_extra([Row(cfg.dp_table("dp_writer_event"), {"kind": "stop"}, {"detail": f"exit={code}"},
                                time.time_ns() // 1000)])
            await sink.write_rows(sink._extra)
        except Exception:
            pass
        await nc.close()
        log.info("stopped: exit=%d %s", code, json.dumps(sink.metrics.snapshot()))
    return code


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.ERROR)
    return asyncio.run(run(load_config()))


if __name__ == "__main__":
    sys.exit(main())

"""fabric-shipper: durable bus consumers -> Fabric SQL market.* (docs/DATA_PLATFORM.md section 3.2, phase P4).

    python -m dataplane.fabric_shipper [--backfill-from ISO]     # configuration by environment, see Config

One `Consumer` per stream (default MD_BINANCE, OPS and MD_CTRADER, durable `fabric_shipper`). Messages are collected for
SHIP_INTERVAL_S (default 60, decision D2) or SHIP_MAX_MSGS (flush early, below the durable's max_ack_pending
of 500 000), turned into rows with the same builders as the qdb-writer, converted to Arrow with
`rows.arrow.to_arrow` and bulk-copied (`cursor.bulkcopy_arrow`) into the PK rowstore tables the P1 dump
created (PRIMARY KEY CLUSTERED on the natural key, IGNORE_DUP_KEY = ON, PAGE compression: mirrored to OneLake, a
replayed row is dropped by the engine). One worker thread and one connection per table. The batch is
acked only after every table copy and the `meta.ship_offset` upsert succeeded (at-least-once); on any failure the
sink raises, the Consumer naks the whole batch with a growing delay and nothing is acked, so the data is
redelivered and shipped again (idempotent).

Column layout = the P1 dump's: the bn_* tables keep the QuestDB names `event_ts` / `recv_ts` (arrow.py uses
the section 3.2 names `ts_event` / `ts_recv`; renamed here for the bn_* tables only). `market.bn_book_l5` did
not exist in the dump and is created at start-up in the same style. `market.bn_collector_event` is a heap in the
dump (no key, mirrored as is); it is made idempotent by an anti-join INSERT per row on (ts, symbol, kind,
detail), cheap because collector events are a few hundred a day.

Retired types (binance.depth_update, binance.book_l2, no longer produced since 2026-11-21 but retained in the stream
for 72 h) are shipped into the dump's market.bn_depth_update / market.bn_book_l2 (rows.legacy; PKs (ts, symbol,
final_update_id, side, price) / (ts, symbol, final_update_id)); `python -m dataplane.tools.replay_legacy` re-reads
the retained ones that an older shipper skipped. Types without a Fabric layout are acked and skipped
(`skipped_msgs`). TR is not shipped before P7a.

Transient Fabric errors (40197, 40613, link failures, throttling) are retried with backoff inside the write
(`SHIP_RETRIES`, kept well below the durable's ack_wait of 600 s); a still failing write raises. A permanent
error (bad data for a column, permissions) also raises and so blocks the stream with an ERROR log every retry:
never acking is deliberate, the alternative is silent data loss.

Environment: NATS_URL, SHIP_STREAMS (default MD_BINANCE,OPS,MD_CTRADER: all market data in QuestDB), SHIP_CONSUMER
(fabric_shipper), SHIP_INTERVAL_S (60), SHIP_MAX_MSGS (100 000), BATCH (1000 messages per fetch), SHIP_RETRIES (4),
SHIP_SCHEMA (market) / SHIP_META_SCHEMA (meta) for scratch runs, SHIP_BACKFILL_FROM, METRICS_INTERVAL_S (60).
Fabric credentials: the repo .env, parsed in-process by tools.fabric_sink.config, never exported or logged.
"""
import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pyarrow as pa

from .consumer import Consumer
from .metrics import Metrics
from .rows import qdb_rows, supported
from .rows.legacy import legacy_rows, legacy_supported
from .rows.arrow import SPECS, to_arrow

log = logging.getLogger("dataplane.fabric_shipper")

# logical table -> Fabric table name (inside cfg.schema)
TARGETS = {
    "bn_book_ticker": "bn_book_ticker", "bn_agg_trade": "bn_agg_trade", "bn_depth_snapshot": "bn_depth_snapshot",
    "bn_book_l5": "bn_book_l5", "bn_mark_price": "bn_mark_price", "bn_collector_event": "bn_collector_event",
    "ct_depth": "ct_depth", "ct_spot": "ct_spot",
    "bn_depth_update": "bn_depth_update", "bn_book_l2": "bn_book_l2",     # retired types, see LEGACY_TABLES
}
# tables each stream can produce; also what ensure_schema creates for the configured streams
STREAM_TABLES = {
    "MD_BINANCE": ("bn_book_ticker", "bn_agg_trade", "bn_depth_snapshot", "bn_book_l5", "bn_mark_price"),
    "OPS": ("bn_collector_event",),
    "MD_CTRADER": ("ct_depth", "ct_spot"),
}
# bn-collector-only types (2026-11-28) with a QuestDB layout but NO Fabric table yet. Documentation of the planned
# shipping (Fabric market.bn_force_order / market.bn_trading_session / market.bn_book_l20 are created in a later step,
# not by this code): until then the shipper acks and skips these messages (counted in skipped_msgs) instead of failing
# the batch on a table it has no Arrow layout for. To ship them: add rows.arrow.SPECS and TARGETS entries, add the
# tables to STREAM_TABLES["MD_BINANCE"] (ensure_schema creates them), then delete their entry here. Liquidations are
# only available live: what is skipped before then exists only in QuestDB (47 h TTL) and the MD_BINANCE stream.
NOT_SHIPPED_YET = {"binance.forceorder": "bn_force_order", "binance.trading_session": "bn_trading_session",
                   "binance.book_l20": "bn_book_l20"}
# Tables of the retired types (binance.depth_update, binance.book_l2): they exist in Fabric from the P1 dump, the
# shipper only appends to them (not in STREAM_TABLES: no ensure_schema, not compared with QuestDB by check_p4)
LEGACY_TABLES = ("bn_depth_update", "bn_book_l2")
# Arrow column -> Fabric column. The P1 dump kept the QuestDB names for the bn_* tables.
BN_RENAME = {"ts_event": "event_ts", "ts_recv": "recv_ts"}
# heap table without a primary key: idempotent through an anti-join insert on these columns
HEAP_KEYS = {"bn_collector_event": ("ts", "symbol", "kind", "detail")}
EVENT_MAX_ROWS = 5_000          # anti-join inserts are one statement per row: refuse (raise) beyond this per batch

OFFSET_DDL = """IF OBJECT_ID(N'{s}.ship_offset', N'U') IS NULL
CREATE TABLE {s}.ship_offset (
  stream varchar(64) NOT NULL,
  consumer varchar(64) NOT NULL,
  last_seq bigint NOT NULL,
  last_ts datetime2(6) NULL,
  [rows] bigint NOT NULL,
  updated_at datetime2(3) NOT NULL,
  CONSTRAINT pk_ship_offset PRIMARY KEY CLUSTERED (stream, consumer)
)"""


@dataclass(frozen=True)
class Config:
    nats_url: str = "nats://127.0.0.1:4222"
    streams: tuple = ("MD_BINANCE", "OPS", "MD_CTRADER")
    consumer: str = "fabric_shipper"
    interval_s: float = 60.0
    max_msgs: int = 100_000
    batch: int = 1000
    retries: int = 4
    schema: str = "market"
    meta_schema: str = "meta"
    backfill_from: str = ""
    metrics_interval_s: float = 60.0


def _num(e, name, default, cast=float, minimum=0):
    try:
        v = cast(e.get(name, default))
    except ValueError:
        raise SystemExit(f"{name} must be a number, got {e.get(name)!r}")
    if v < minimum:
        raise SystemExit(f"{name} must be >= {minimum}, got {v}")
    return v


def load_config(env=None):
    e = os.environ if env is None else env
    streams = tuple(s.strip() for s in e.get("SHIP_STREAMS", "MD_BINANCE,OPS,MD_CTRADER").split(",") if s.strip())
    bad = [s for s in streams if s not in STREAM_TABLES]
    if bad:
        raise SystemExit(f"SHIP_STREAMS: no Fabric layout for {bad} (known: {sorted(STREAM_TABLES)}; TR waits for P7a)")
    return Config(
        nats_url=e.get("NATS_URL", "nats://127.0.0.1:4222"), streams=streams,
        consumer=e.get("SHIP_CONSUMER", "fabric_shipper"),
        interval_s=_num(e, "SHIP_INTERVAL_S", 60.0), max_msgs=_num(e, "SHIP_MAX_MSGS", 100_000, int, 1),
        batch=_num(e, "BATCH", 1000, int, 1), retries=_num(e, "SHIP_RETRIES", 4, int, 0),
        schema=e.get("SHIP_SCHEMA", "market"), meta_schema=e.get("SHIP_META_SCHEMA", "meta"),
        backfill_from=e.get("SHIP_BACKFILL_FROM", ""),
        metrics_interval_s=_num(e, "METRICS_INTERVAL_S", 60.0))


def us_to_dt(us):
    return datetime(1970, 1, 1) + timedelta(microseconds=int(us))


# -- table layout -------------------------------------------------------------------------------------
def fabric_columns(logical):
    """[(fabric column name, arrow type)] of a logical table (arrow.py layout, bn_* names of the dump)."""
    ren = BN_RENAME if logical.startswith("bn_") else {}
    return [(ren.get(n, n), t) for n, t in SPECS[logical].columns]


def fabric_pk(logical):
    if logical in HEAP_KEYS:
        return ()
    ren = BN_RENAME if logical.startswith("bn_") else {}
    return tuple(ren.get(c, c) for c in SPECS[logical].pk)


def table_ddl(logical, schema="market"):
    """CREATE TABLE ... IF OBJECT_ID IS NULL with the layout of the dump (PK rowstore IGNORE_DUP_KEY PAGE,
    or a PAGE heap for HEAP_KEYS tables), through the tools.fabric_sink helpers."""
    from tools.fabric_sink.schema import Col, create_table_sql
    q = {pa.timestamp("us"): "TIMESTAMP", pa.float64(): "DOUBLE", pa.int64(): "LONG", pa.int32(): "INT",
         pa.bool_(): "BOOLEAN"}
    cols = []
    for name, typ in fabric_columns(logical):
        if typ == pa.string():
            if name in ("detail",):
                cols.append(Col(name, "STRING", 128))        # varchar(256), as in the dump
            elif name in ("bids", "asks"):
                cols.append(Col(name, "STRING", 4001))       # varchar(max)
            else:
                cols.append(Col(name, "SYMBOL", 16))         # varchar(32), as in the dump
        else:
            cols.append(Col(name, q[typ]))
    return create_table_sql(schema, TARGETS[logical], cols, fabric_pk(logical))


def build_tables(envs, metrics=None, now_us=None):
    """[Envelope] -> {logical table: pa.Table} in the Fabric layout, sorted by the table's key.
    Rows without a designated timestamp are dropped (bad_rows): a NULL in a key column would fail the whole copy."""
    from .rows.arrow import group_by_table
    rows, n_skip = [], 0
    for env in envs:
        legacy = legacy_supported(env.type)
        if env.type in NOT_SHIPPED_YET or (not legacy and not supported(env.type)):
            n_skip += 1
            continue
        try:
            rows += legacy_rows(env) if legacy else qdb_rows(env)
        except (KeyError, TypeError, ValueError, IndexError) as e:
            if metrics:
                metrics.inc("bad_msgs")
            log.error("cannot build rows for %s (%r), skipped", env.msg_id, e)
    if metrics and n_skip:
        metrics.inc("skipped_msgs", n_skip)
    out = {}
    for logical, rs in group_by_table(rows).items():
        good = [r for r in rs if r.at_us is not None]
        if len(good) != len(rs):
            if metrics:
                metrics.inc("bad_rows", len(rs) - len(good))
            log.error("%s: %d rows without ts dropped", logical, len(rs) - len(good))
        if not good:
            continue
        tb = to_arrow(logical, good)
        if logical.startswith("bn_"):
            tb = tb.rename_columns([BN_RENAME.get(n, n) for n in tb.schema.names])
        pk = fabric_pk(logical) or ("ts",)
        out[logical] = tb.sort_by([(c, "ascending") for c in pk])
    return out


# -- Fabric I/O (blocking; called through asyncio.to_thread) -----------------------------------------
class FabricWriter:
    """Bulk copy and bookkeeping against Fabric. One connection per key (table / meta), reconnected after
    a dropped link; every call is retried on transient errors and safe to repeat (idempotent targets)."""

    def __init__(self, cfg, fabric_cfg=None, sleep=time.sleep):
        self.cfg = cfg
        self._fabric_cfg = fabric_cfg
        self._conns = {}
        self._sleep = sleep

    def _fab(self, key):
        from tools.fabric_sink.db import Fabric
        if self._fabric_cfg is None:
            from tools.fabric_sink.config import load_config as load_fabric
            self._fabric_cfg = load_fabric()
        if key not in self._conns:
            self._conns[key] = Fabric(self._fabric_cfg, log=log.warning)
        return self._conns[key]

    def _retry(self, key, fn, what):
        from tools.fabric_sink.db import retry
        fab = self._fab(key)

        def wrapped():
            try:
                return fn(fab)
            except Exception:
                try:
                    fab.conn.execute("SELECT 1")
                except Exception:           # noqa: BLE001 - link is dead: new connection for the retry
                    try:
                        fab.connect()
                    except Exception:       # noqa: BLE001
                        pass
                raise
        return retry(wrapped, attempts=self.cfg.retries, base=2.0, cap=30.0, log=log.warning, what=what,
                     sleep=self._sleep)

    def _target(self, logical):
        return f"{self.cfg.schema}.{TARGETS[logical]}"

    def ensure_schema(self, logical_tables):
        from tools.fabric_sink.schema import check_ident
        fab = self._fab("meta")
        for s in {self.cfg.schema, self.cfg.meta_schema}:
            check_ident(s)
            fab.execute(f"IF SCHEMA_ID(N'{s}') IS NULL EXEC(N'CREATE SCHEMA {s} AUTHORIZATION dbo')")
        fab.execute(OFFSET_DDL.format(s=check_ident(self.cfg.meta_schema)))
        for t in logical_tables:
            fab.execute(table_ddl(t, self.cfg.schema))

    def copy(self, logical, tb):
        target = self._target(logical)
        if logical in HEAP_KEYS:
            return self._insert_new(logical, tb)

        def go(fab):
            cur = fab.cursor()
            try:
                cur.bulkcopy_arrow(target, tb, batch_size=0, timeout=180, column_mappings=tb.schema.names)
            finally:
                cur.close()
        self._retry(logical, go, f"bulkcopy {target}")
        return tb.num_rows

    def _insert_new(self, logical, tb):
        """Heap table: INSERT ... WHERE NOT EXISTS on the natural key, one statement per row."""
        if tb.num_rows > EVENT_MAX_ROWS:
            raise RuntimeError(f"{logical}: {tb.num_rows} rows in one batch (> {EVENT_MAX_ROWS}), refusing "
                               f"the per-row anti-join path")
        target = self._target(logical)
        keys = HEAP_KEYS[logical]
        cols = tb.schema.names
        cond = " AND ".join(f"ISNULL(t.[{c}], '') = ISNULL(?, '')" if c == "detail" else f"t.[{c}] = ?" for c in keys)
        sql = (f"INSERT INTO {target} ({', '.join(f'[{c}]' for c in cols)}) "
               f"SELECT {', '.join('?' for _ in cols)} WHERE NOT EXISTS (SELECT 1 FROM {target} t WHERE {cond})")
        data = tb.to_pylist()

        def go(fab):
            for r in data:
                vals = [r[c] for c in cols]
                fab.execute(sql, tuple(vals) + tuple(r[c] for c in keys))
        self._retry(logical, go, f"insert {target}")
        return tb.num_rows

    def record_offset(self, stream, consumer, last_seq, last_ts_us, rows):
        s = self.cfg.meta_schema
        ts = us_to_dt(last_ts_us) if last_ts_us else None
        upd = (f"UPDATE {s}.ship_offset SET last_ts = CASE WHEN ? > last_seq THEN ? ELSE last_ts END, "
               f"last_seq = CASE WHEN ? > last_seq THEN ? ELSE last_seq END, [rows] = [rows] + ?, "
               f"updated_at = SYSUTCDATETIME() WHERE stream = ? AND consumer = ?")
        ins = (f"INSERT INTO {s}.ship_offset (stream, consumer, last_seq, last_ts, [rows], updated_at) "
               f"VALUES (?, ?, ?, ?, ?, SYSUTCDATETIME())")

        def go(fab):
            n = fab.execute(upd, (last_seq, ts, last_seq, last_seq, rows, stream, consumer))
            if not n or n < 1:
                fab.execute(ins, (stream, consumer, last_seq, ts, rows))
        self._retry("meta", go, f"ship_offset {stream}")

    def close(self):
        for f in self._conns.values():
            try:
                f.close()
            except Exception:               # noqa: BLE001
                pass
        self._conns = {}


# -- the sink ----------------------------------------------------------------------------------------------
class FabricSink:
    """Sink for Consumer: envelopes -> Arrow per table -> bulk copy (threads) -> offset; raises on any failure."""

    def __init__(self, cfg, stream, writer, metrics=None):
        self.cfg, self.stream, self.writer = cfg, stream, writer
        self.metrics = metrics or Metrics()

    async def write(self, envs):
        t0 = time.monotonic()
        tables = await asyncio.to_thread(build_tables, envs, self.metrics)
        names = list(tables)
        results = await asyncio.gather(*(asyncio.to_thread(self.writer.copy, t, tables[t]) for t in names),
                                       return_exceptions=True)
        errs = [(n, r) for n, r in zip(names, results) if isinstance(r, BaseException)]
        for n, r in zip(names, results):
            if not isinstance(r, BaseException):
                self.metrics.inc("rows", tables[n].num_rows)
                self.metrics.inc(f"rows.{n}", tables[n].num_rows)
        if errs:
            self.metrics.inc("copy_errors", len(errs))
            for n, r in errs:
                log.error("fabric copy of %s failed: %r", n, r)
            raise RuntimeError(f"fabric copy failed for {[n for n, _ in errs]}: {errs[0][1]!r}") from errs[0][1]
        last = max(envs, key=lambda e: e.stream_seq)
        n_rows = sum(t.num_rows for t in tables.values())
        try:
            await asyncio.to_thread(self.writer.record_offset, self.stream, self.cfg.consumer, last.stream_seq,
                                    last.ts_recv, n_rows)
        except Exception as e:
            self.metrics.inc("offset_errors")
            raise RuntimeError(f"ship_offset update failed: {e!r}") from e
        self.metrics.inc("batches")
        self.metrics.inc("msgs", len(envs))
        self.metrics.set("last_seq", last.stream_seq)
        self.metrics.set("write_s_last", round(time.monotonic() - t0, 2))
        self.metrics.set("ship_lag_s_last", round(time.time() - last.ts_recv / 1e6, 1))


# -- the service --------------------------------------------------------------------------------------------
async def connect(cfg, stop):
    import nats
    while not stop.is_set():
        try:
            return await nats.connect(cfg.nats_url, name="dataplane-fabric-shipper", connect_timeout=3,
                                      max_reconnect_attempts=-1, reconnect_time_wait=0.5)
        except Exception as e:
            log.warning("cannot connect to NATS (%r), retrying", e)
            await asyncio.sleep(2)
    return None


async def check_bridge(js, stream, durable, backfill_from):
    """Log where the stream starts and which deliver policy the durable has; with backfill_from (ISO) return
    False when the oldest retained message is newer than that (the gap must be loaded another way)."""
    info = await js.stream_info(stream)
    cinfo = await js.consumer_info(stream, durable)
    policy = getattr(cinfo.config.deliver_policy, "value", cinfo.config.deliver_policy)
    first = None
    if info.state.messages:
        try:
            first = (await js.get_msg(stream, seq=info.state.first_seq)).time
        except Exception as e:
            log.warning("cannot read the first message of %s: %r", stream, e)
    log.info("%s: deliver_policy=%s, retained from seq %s (%s), consumer ack floor seq %s, pending %s",
             stream, policy, info.state.first_seq, first, cinfo.ack_floor.stream_seq, cinfo.num_pending)
    if backfill_from:
        want = datetime.fromisoformat(backfill_from.replace("Z", "+00:00"))
        if want.tzinfo is None:
            want = want.replace(tzinfo=timezone.utc)
        if first is not None and first > want and cinfo.ack_floor.stream_seq == 0:
            log.error("%s: oldest retained message %s is newer than --backfill-from %s: load the gap with "
                      "`python -m tools.fabric_sink load` first", stream, first, want)
            return False
    return True


async def run(cfg):
    from nats.js.errors import NotFoundError
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    tables = sorted({t for s in cfg.streams for t in STREAM_TABLES[s]})
    setup = FabricWriter(cfg)
    try:
        await asyncio.to_thread(setup.ensure_schema, tables)
    except Exception as e:
        log.error("cannot prepare the Fabric schema: %r", e)
        return 1
    finally:
        setup.close()
    nc = await connect(cfg, stop)
    if nc is None:
        return 0
    js = nc.jetstream()
    sinks, consumers, writers = {}, {}, []
    for stream in cfg.streams:
        try:
            if not await check_bridge(js, stream, cfg.consumer, cfg.backfill_from):
                await nc.close()
                return 3
        except NotFoundError:
            log.error("consumer %s/%s does not exist: run `python -m dataplane provision`", stream, cfg.consumer)
            await nc.close()
            return 2
        writer = FabricWriter(cfg)
        writers.append(writer)
        sinks[stream] = FabricSink(cfg, stream, writer)
        consumers[stream] = Consumer(js, stream, cfg.consumer, sinks[stream], nc=nc, batch=cfg.batch,
                                     linger_s=cfg.interval_s, max_batch_msgs=cfg.max_msgs,
                                     nak_delay=5.0, max_nak_delay=60.0)
    log.info("starting: streams=%s consumer=%s interval=%ss max_msgs=%d schema=%s", list(cfg.streams),
             cfg.consumer, cfg.interval_s, cfg.max_msgs, cfg.schema)

    async def metrics_loop():
        while True:
            await asyncio.sleep(cfg.metrics_interval_s)
            out = {s: {**sinks[s].metrics.snapshot(), **{"c." + k: v for k, v in consumers[s].metrics.snapshot().items()}}
                   for s in cfg.streams}
            log.info("metrics %s", json.dumps(out, default=str, separators=(",", ":")))

    tasks = [asyncio.create_task(c.run(), name=f"consumer-{s}") for s, c in consumers.items()]
    aux = [asyncio.create_task(metrics_loop())]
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
            c.stop()                                  # write and ack the batch in flight
        await asyncio.gather(*[asyncio.wait_for(t, 75) for t in tasks], return_exceptions=True)
        for t in aux + [waiter]:
            t.cancel()
        await asyncio.gather(*aux, waiter, return_exceptions=True)
        for w in writers:
            w.close()
        await nc.close()
        log.info("stopped: exit=%d %s", code, json.dumps({s: k.metrics.snapshot() for s, k in sinks.items()}))
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.fabric_shipper", description=__doc__.split("\n\n")[0])
    ap.add_argument("--backfill-from", default=None, metavar="ISO",
                    help="exit 3 unless the bus still holds everything since this UTC time (a fresh consumer "
                         "delivers ALL retained messages, 72 h); env SHIP_BACKFILL_FROM")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.ERROR)
    cfg = load_config()
    if a.backfill_from:
        cfg = Config(**{**cfg.__dict__, "backfill_from": a.backfill_from})
    return asyncio.run(run(cfg))


if __name__ == "__main__":
    sys.exit(main())

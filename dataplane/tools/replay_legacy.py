"""One-off replay of the retired Binance types (binance.depth_update, binance.book_l2) from MD_BINANCE into Fabric.

    python -m dataplane.tools.replay_legacy --since 2026-11-21T08:00:00Z [--until ISO] [--dry-run]

Why: the fabric-shipper skipped these types (acked, `skipped_msgs`) until it learned to ship them, and the
QuestDB writer never stored BTCUSDT depth diffs from 09:35 UTC; the stream (72 h) is then the only copy. This tool
reads the retained messages with an EPHEMERAL pull consumer (no durable name, AckNone, in-memory, filtered to the
legacy subjects, started by time): it has no effect on the durables `qdb_writer` / `fabric_shipper` (their ack
state, pending counts and redeliveries are untouched) and is deleted when the run ends or the inactive threshold
(60 s) passes after a crash. Rows go through the shipper's own code (`fabric_shipper.build_tables` and
`FabricWriter.copy`: bulk copy into the PK rowstore tables with IGNORE_DUP_KEY), so a repeated run, an overlap with
the P1 dump or with the live shipper only drops duplicates. `meta.ship_offset` is NOT touched.

--dry-run reads and decodes everything but writes nothing. Both modes print the row counts per table / symbol /
hour (hour of the row's `ts`) at the end; in a real run the counts are rows submitted (rows that already existed are
dropped by the engine without a count). --until is compared with each message's `ts_recv` (exclusive); the
stream is ordered, so the run stops at the first later message. Environment as the shipper: NATS_URL, SHIP_SCHEMA,
SHIP_RETRIES; Fabric credentials come from the repo .env (never logged). Exit 0 ok, 1 a write failed.
"""
import argparse
import asyncio
import logging
import sys
import time
from collections import Counter
from datetime import datetime, timezone

from ..envelope import Envelope, EnvelopeError
from ..fabric_shipper import FabricWriter, build_tables, load_config
from ..metrics import Metrics
from ..pull import PullClient
from ..rows.legacy import legacy_rows
from ..types import LEGACY, TYPES

log = logging.getLogger("dataplane.replay_legacy")

STREAM = "MD_BINANCE"
INACTIVE_S = 1800.0   # a Fabric copy round can take minutes with no pull in between


def parse_iso(text):
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def legacy_subjects():
    return sorted(f"{TYPES[t].prefix}.{TYPES[t].venue}.{TYPES[t].kind}.>" for t in LEGACY)


def consumer_config(since):
    """Ephemeral consumer: no durable_name, no acks, memory storage, start at `since`, legacy subjects only."""
    from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, ReplayPolicy
    return ConsumerConfig(
        deliver_policy=DeliverPolicy.BY_START_TIME,
        opt_start_time=since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        ack_policy=AckPolicy.NONE, replay_policy=ReplayPolicy.INSTANT,
        filter_subjects=legacy_subjects(), inactive_threshold=INACTIVE_S, mem_storage=True)


async def stream_messages(nc, js, stream, since, batch=2000, idle_s=3.0):
    """Async generator of lists of raw nats messages from a throw-away consumer, until the stream is drained."""
    info = await js.add_consumer(stream, consumer_config(since))
    name = info.name
    log.info("ephemeral consumer %s/%s: %s pending from %s", stream, name, info.num_pending, since)
    pc = await PullClient(nc, stream, name).start()
    try:
        while True:
            try:
                yield await pc.fetch(batch, timeout=idle_s)
            except asyncio.TimeoutError:
                if (await js.consumer_info(stream, name)).num_pending == 0:
                    return
    finally:
        await pc.unsubscribe()
        try:
            await js.delete_consumer(stream, name)
        except Exception as e:                  # noqa: BLE001 - the inactive threshold removes it anyway
            log.warning("cannot delete the ephemeral consumer %s: %r", name, e)


def hour_of(at_us):
    return datetime.fromtimestamp(at_us // 1_000_000, timezone.utc).strftime("%Y-%m-%dT%H")


def count_rows(envs, counts):
    """counts[(table, symbol, hour)] += rows of each envelope (the rows build_tables would ship)."""
    for env in envs:
        for r in legacy_rows(env):
            if r.at_us is not None:
                counts[(r.table, r.symbols["symbol"], hour_of(r.at_us))] += 1


async def ship(writer, tables):
    names = list(tables)
    res = await asyncio.gather(*(asyncio.to_thread(writer.copy, t, tables[t]) for t in names),
                               return_exceptions=True)
    errs = [(n, r) for n, r in zip(names, res) if isinstance(r, BaseException)]
    if errs:
        raise RuntimeError(f"fabric copy failed for {[n for n, _ in errs]}: {errs[0][1]!r}") from errs[0][1]
    return sum(t.num_rows for t in tables.values())


async def replay(batches, writer, until=None, dry_run=False, flush_msgs=20_000, metrics=None):
    """Consume `batches` (iterable of lists of messages with .data), ship per `flush_msgs`; returns
    (Counter[(table, symbol, hour)], Metrics). A failed write raises: nothing is retried beyond the writer's own
    transient-error retries, and the run is safe to start again (idempotent)."""
    m = metrics or Metrics()
    counts = Counter()
    until_us = int(until.timestamp() * 1_000_000) if until else None
    pend = []

    async def flush():
        nonlocal pend
        if not pend:
            return
        envs, pend = pend, []
        count_rows(envs, counts)
        if not dry_run:
            tables = await asyncio.to_thread(build_tables, envs, m)
            m.inc("rows_sent", await ship(writer, tables))
        m.inc("flushes")
        log.info("flushed %d msgs (total %d msgs, %d rows)%s", len(envs), m.get("msgs"), sum(counts.values()),
                 " [dry-run]" if dry_run else "")

    done = False
    async for msgs in _aiter(batches):
        for msg in msgs:
            m.inc("fetched")
            try:
                env = Envelope.from_bytes(msg.data)
            except EnvelopeError as e:
                m.inc("bad_msgs")
                log.error("undecodable message skipped: %r", e)
                continue
            if env.type not in LEGACY:
                m.inc("other_type")             # the subject filter should make this impossible
                continue
            if until_us is not None and env.ts_recv >= until_us:
                done = True
                break
            m.inc("msgs")
            pend.append(env)
        if len(pend) >= flush_msgs:
            await flush()
        if done:
            break
    await flush()
    return counts, m


async def _aiter(it):
    if hasattr(it, "__aiter__"):
        async for x in it:
            yield x
    else:
        for x in it:
            yield x


def report(counts, m, dry_run):
    by_table = Counter()
    for (t, _s, _h), n in counts.items():
        by_table[t] += n
    lines = ["table symbol hour rows"]
    lines += [f"{t} {s} {h} {n}" for (t, s, h), n in sorted(counts.items())]
    lines += ["", "totals per table:"] + [f"  {t}: {n} rows" for t, n in sorted(by_table.items())]
    snap = m.snapshot()
    lines.append(f"messages: {snap.get('msgs', 0)} legacy of {snap.get('fetched', 0)} fetched, "
                 f"bad {snap.get('bad_msgs', 0)}, other types {snap.get('other_type', 0)}")
    lines.append("DRY RUN: nothing written" if dry_run else f"rows submitted to Fabric: {snap.get('rows_sent', 0)} "
                 "(duplicates are dropped by the PK, so inserted <= submitted)")
    return "\n".join(lines)


async def run(args):
    import nats
    cfg = load_config()
    since, until = parse_iso(args.since), parse_iso(args.until) if args.until else None
    nc = await nats.connect(cfg.nats_url, name="dataplane-replay-legacy", connect_timeout=3)
    writer = None if args.dry_run else FabricWriter(cfg)
    t0 = time.monotonic()
    try:
        counts, m = await replay(stream_messages(nc, nc.jetstream(), STREAM, since, args.batch), writer, until,
                                 args.dry_run, args.flush_msgs)
    finally:
        if writer:
            writer.close()
        await nc.close()
    print(report(counts, m, args.dry_run))
    log.info("done in %.0f s", time.monotonic() - t0)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.tools.replay_legacy",
                                 description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", required=True, metavar="ISO", help="start time of the replay (UTC if no zone)")
    ap.add_argument("--until", default=None, metavar="ISO", help="stop before messages received at/after this time")
    ap.add_argument("--dry-run", action="store_true", help="read and count only, write nothing")
    ap.add_argument("--batch", type=int, default=2000, help="messages per pull request")
    ap.add_argument("--flush-msgs", type=int, default=20_000, help="messages per Fabric copy round")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.ERROR)
    try:
        return asyncio.run(run(args))
    except RuntimeError as e:
        log.error("%s", e)
        return 1


if __name__ == "__main__":
    sys.exit(main())

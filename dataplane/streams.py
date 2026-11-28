"""Stream and consumer definitions (docs/DATA_PLATFORM.md section 3.1) and idempotent provisioning.

provision() creates what is missing and updates what differs; it never deletes a stream or
consumer and never lowers retention on its own beyond what the definitions say. Re-running it is
a no-op.
"""
from collections import namedtuple

from nats.js.api import (AckPolicy, ConsumerConfig, DeliverPolicy, DiscardPolicy, ReplayPolicy,
                         RetentionPolicy, StorageType, StoreCompression, StreamConfig)
from nats.js.errors import NotFoundError

GB = 1024 ** 3
GiB = 1024 ** 3
HOUR = 3600.0
DAY = 24 * HOUR
DUP_WINDOW_S = 120.0

StreamSpec = namedtuple("StreamSpec", "name subjects max_age_s max_bytes consumers")
ConsumerSpec = namedtuple("ConsumerSpec", "durable ack_wait_s max_ack_pending filter_subject")

# Pull consumers, explicit ack. max_ack_pending is sized for the batches each sink uses:
# qdb_writer flushes sub-second (20 k in flight), fabric_shipper holds a 60 s batch (up to
# 200 k rows; 500 k messages in flight at the 5 k/s peak), es_forwarder sends small batches.
_QDB = ConsumerSpec("qdb_writer", 30.0, 20_000, None)
# OPS also receives ops.reject.<stream> (the consumers' copies of invalid messages). The qdb_writer
# only wants collector events: without a filter it would re-reject its own rejects forever.
_QDB_OPS = ConsumerSpec("qdb_writer", 30.0, 20_000, "ops.*.collector_event.>")
_FABRIC = ConsumerSpec("fabric_shipper", 600.0, 500_000, None)
# es_forwarder (bus -> Event Hub -> Kusto agg_dom) is retired (owner 2026-11-23: Eventstream/Kusto retire, the bus ->
# QuestDB / Fabric path is the only one); the spec stays for dataplane/es_forwarder.py, but MD_CTRADER no longer
# provisions the consumer. provision() never deletes: the existing durable is removed once by hand (OPERATIONS.md).
_ES = ConsumerSpec("es_forwarder", 60.0, 5_000, "md.ctrader.depth.>")

STREAMS = {
    "MD_CTRADER": StreamSpec("MD_CTRADER", ["md.ctrader.>"], 72 * HOUR, 10 * GB, [_QDB, _FABRIC]),
    # md.binance.> also carries the bn-collector-only subjects (2026-11-28): md.binance.forceorder.<SYMBOL>,
    # md.binance.trading_session.<MARKET> (one instance per host), md.binance.book_l20.<SYMBOL> (BOOK_LEVELS_STORED > 5)
    "MD_BINANCE": StreamSpec("MD_BINANCE", ["md.binance.>"], 72 * HOUR, 200 * GiB, []),   # since 2026-11-23 no provisioned consumer: the Rust bn-qdb-writer creates its own durable (bn_writer, deliver new); the fabric_shipper durable is created outside this spec
      # live max_bytes raised to 200 GiB on 2026-11-24 (BTCUSDT alone ~38 GB/day logical, keep the full 72 h)
    "OPS": StreamSpec("OPS", ["ops.>"], 7 * DAY, 1 * GB, [_QDB_OPS, _FABRIC]),
    "TR": StreamSpec("TR", ["tr.>"], 7 * DAY, 2 * GB, [_QDB, _FABRIC]),
}


def stream_config(spec, name=None, subjects=None):
    return StreamConfig(
        name=name or spec.name, subjects=subjects or spec.subjects,
        retention=RetentionPolicy.LIMITS, storage=StorageType.FILE,
        compression=StoreCompression.S2, discard=DiscardPolicy.OLD,
        max_age=spec.max_age_s, max_bytes=spec.max_bytes, max_msgs=-1, max_msgs_per_subject=-1,
        max_consumers=-1, num_replicas=1, duplicate_window=DUP_WINDOW_S, allow_direct=True)


def consumer_config(c):
    return ConsumerConfig(
        name=c.durable, durable_name=c.durable, ack_policy=AckPolicy.EXPLICIT,
        deliver_policy=DeliverPolicy.ALL, replay_policy=ReplayPolicy.INSTANT,
        ack_wait=c.ack_wait_s, max_ack_pending=c.max_ack_pending, max_deliver=-1,
        filter_subject=c.filter_subject)


# fields compared to decide whether an update is needed
_STREAM_FIELDS = ("subjects", "retention", "storage", "compression", "discard", "max_age",
                  "max_bytes", "max_msgs", "duplicate_window", "num_replicas")
_CONSUMER_FIELDS = ("ack_policy", "ack_wait", "max_ack_pending", "max_deliver", "filter_subject",
                    "deliver_policy", "replay_policy")


def _norm(v):
    return v.value if hasattr(v, "value") else v


def diff(want, have, fields):
    out = {}
    for f in fields:
        w, h = _norm(getattr(want, f, None)), _norm(getattr(have, f, None))
        if f == "filter_subject" and not w and not h:
            continue
        if f == "subjects":
            w, h = sorted(w or []), sorted(h or [])
        if w != h:
            out[f] = (h, w)
    return out


async def ensure_stream(js, cfg):
    """-> ("created" | "updated" | "unchanged", diff)."""
    try:
        info = await js.stream_info(cfg.name)
    except NotFoundError:
        await js.add_stream(cfg)
        return "created", {}
    d = diff(cfg, info.config, _STREAM_FIELDS)
    if not d:
        return "unchanged", {}
    await js.update_stream(cfg)
    return "updated", d


async def ensure_consumer(js, stream, cfg):
    try:
        info = await js.consumer_info(stream, cfg.durable_name)
    except NotFoundError:
        await js.add_consumer(stream, cfg)
        return "created", {}
    # deliver_policy is fixed when a durable is created and the server refuses to change it: a durable made at a
    # chosen start point (tools/ship_durable.py, the shipper after a pause) is not drift, and updating it would fail
    d = diff(cfg, info.config, tuple(f for f in _CONSUMER_FIELDS if f != "deliver_policy"))
    if not d:
        return "unchanged", {}
    await js.add_consumer(stream, cfg)     # same durable name: server updates it in place
    return "updated", d


async def provision(js, specs=None):
    """Idempotent. Returns [(kind, name, action, diff)] for printing."""
    out = []
    for spec in (specs or STREAMS).values():
        action, d = await ensure_stream(js, stream_config(spec))
        out.append(("stream", spec.name, action, d))
        for c in spec.consumers:
            action, d = await ensure_consumer(js, spec.name, consumer_config(c))
            out.append(("consumer", f"{spec.name}/{c.durable}", action, d))
    return out

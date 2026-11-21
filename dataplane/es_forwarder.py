"""es-forwarder: MD_CTRADER (ctrader.depth) -> the existing Eventstream custom endpoint (Event Hub protocol)
-> Eventhouse dom_ctrader.agg_dom. Phase P5 of docs/DATA_PLATFORM.md (section 3.2).

    python -m dataplane.es_forwarder                 # the service (configuration by environment)
    python -m dataplane.es_forwarder --cutover-seq   # print the ES_FROM_SEQ to use at the cutover

Each message's payload is exactly the agg_dom record the collector used to send itself, so the body is
re-created byte for byte as json.dumps(payload) (the collector's EventHubSink does json.dumps(record);
the payload keeps the key order and the raw integer levels, see adapters.ctrader_depth). Events go out in
stream order with the same partition key <ctidTraderAccountId>-<symbolId>, as EventData(body) without
properties: the same bytes, key and endpoint as today, so agg_dom and its consumers see no change.

Ack semantics (consumer.Consumer): a batch is acked only after every send_batch of it returned. A failure
naks the whole batch (redelivered with backoff, JetStream holds the backlog: 72 h). Event Hub is at-least-once
anyway; to keep replays small, the ids of events already confirmed by Event Hub are remembered (bounded LRU),
so a batch that failed half-way does not re-send its first half. Only a crash between send and ack can
duplicate an event in agg_dom (consumers already dedup by eventId).

Messages are forwarded whatever their timestamps (shape-checked only): the old direct path did not filter
either, and agg_dom must receive what the collector produced.

Cutover safety: while the collector runs SINK=both it sends to Event Hub itself AND publishes, so the
durable es_forwarder accumulates messages that are already in agg_dom. ES_FROM_SEQ (a MD_CTRADER stream
sequence) is therefore mandatory: messages below it are acked without sending. Set it to the stream's
last_seq + 1 after stopping the SINK=both collectors (--cutover-seq prints it), or 0 to forward everything.

Environment (the Event Hub names are the ones the collector's env file uses; credentials via
DefaultAzureCredential, i.e. AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET):
  eventhub_namespace   bare FQDN, e.g. <ns>.servicebus.windows.net       (required)
  eventhub_endpoint    the event hub (Eventstream custom endpoint) name  (required)
  ES_FROM_SEQ          see above                                        (required)
  NATS_URL             nats://127.0.0.1:4222
  ES_CONSUMER          MD_CTRADER:es_forwarder
  ES_LINGER_MS         100   collect fetches this long before one send round (latency vs batch size)
  ES_BATCH             500   messages per fetch (the durable allows 5 000 unacked)
"""
import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass

from .consumer import Consumer
from .envelope import now_us
from .gaps import GapTracker
from .metrics import Metrics

log = logging.getLogger("dataplane.es_forwarder")

FORWARD_TYPES = frozenset(["ctrader.depth"])


@dataclass(frozen=True)
class Config:
    namespace: str = ""
    hub: str = ""
    from_seq: int = -1               # -1 = not set (refuse to start)
    nats_url: str = "nats://127.0.0.1:4222"
    stream: str = "MD_CTRADER"
    durable: str = "es_forwarder"
    linger_ms: float = 100.0
    batch: int = 500
    metrics_interval_s: float = 30.0
    sent_cache: int = 200_000


def load_config(env=None):
    e = os.environ if env is None else env
    stream, _, durable = (e.get("ES_CONSUMER", "") or "MD_CTRADER:es_forwarder").partition(":")
    raw_from = (e.get("ES_FROM_SEQ", "") or "").strip()
    try:
        from_seq = int(raw_from) if raw_from else -1
    except ValueError:
        raise SystemExit("ES_FROM_SEQ must be an integer >= 0, got %r" % raw_from)
    return Config(namespace=(e.get("eventhub_namespace", "") or "").strip(),
                  hub=(e.get("eventhub_endpoint", "") or "").strip(), from_seq=from_seq,
                  nats_url=e.get("NATS_URL", "nats://127.0.0.1:4222"), stream=stream.strip(),
                  durable=(durable or "es_forwarder").strip(),
                  linger_ms=float(e.get("ES_LINGER_MS", 100)), batch=int(e.get("ES_BATCH", 500)))


def body(env):
    """The Event Hub body for one ctrader.depth envelope: the collector's json.dumps(record), byte for byte."""
    return json.dumps(env.payload)


def partition_key(env):
    p = env.payload
    return "%s-%s" % (p["ctidTraderAccountId"], p["symbolId"])


class EventHubSender:
    """Blocking Event Hub I/O (run in a thread). Mirrors the collector's EventHubSink._send_key."""

    def __init__(self, namespace, hub, producer=None, event_data=None):
        if producer is None:
            from azure.eventhub import EventHubProducerClient
            from azure.identity import DefaultAzureCredential
            producer = EventHubProducerClient(fully_qualified_namespace=namespace, eventhub_name=hub,
                                              credential=DefaultAzureCredential())
        if event_data is None:
            from azure.eventhub import EventData as event_data
        self._producer = producer
        self._event_data = event_data

    def send_key(self, key, bodies):
        """Send bodies (in order) with one partition key; returns the number of send_batch calls."""
        batch = self._producer.create_batch(partition_key=key)
        in_batch = sends = 0
        for b in bodies:
            try:
                batch.add(self._event_data(b))
            except ValueError:
                if in_batch == 0:
                    raise
                self._producer.send_batch(batch)
                sends += 1
                batch = self._producer.create_batch(partition_key=key)
                batch.add(self._event_data(b))
                in_batch = 0
            in_batch += 1
        if in_batch:
            self._producer.send_batch(batch)
            sends += 1
        return sends

    def close(self):
        self._producer.close()


class ForwarderSink:
    """Consumer sink: envelopes -> Event Hub. Returns only when Event Hub confirmed every event."""

    def __init__(self, cfg, sender, metrics=None, to_thread=asyncio.to_thread):
        self.cfg = cfg
        self.sender = sender
        self.metrics = metrics or Metrics()
        self._to_thread = to_thread
        self._sent = OrderedDict()      # msg_id -> None, events Event Hub already confirmed (bounded)

    def _remember(self, ids):
        for i in ids:
            self._sent[i] = None
            self._sent.move_to_end(i)
        while len(self._sent) > self.cfg.sent_cache:
            self._sent.popitem(last=False)

    async def write(self, envs):
        by_key = OrderedDict()          # partition key -> [(msg_id, body)] in stream order
        for env in envs:
            if env.type not in FORWARD_TYPES:
                self.metrics.inc("skipped_type")
                continue
            if env.stream_seq and env.stream_seq < self.cfg.from_seq:
                self.metrics.inc("skipped_before_cutover")
                continue
            if env.msg_id in self._sent:
                self.metrics.inc("skipped_already_sent")
                continue
            try:
                item = (env.msg_id, body(env))
                key = partition_key(env)
            except (KeyError, TypeError, ValueError) as e:
                self.metrics.inc("bad_msgs")
                log.error("cannot forward %s (%r), skipped", env.msg_id, e)
                continue
            by_key.setdefault(key, []).append(item)
        t0 = time.monotonic()
        for key, items in by_key.items():
            try:
                sends = await self._to_thread(self.sender.send_key, key, [b for _, b in items])
            except Exception as e:
                self.metrics.inc("send_errors")
                raise RuntimeError("event hub send failed for %s: %r" % (key, e)) from e
            self._remember(i for i, _ in items)
            self.metrics.inc("events", len(items))
            self.metrics.inc("sends", sends)
        if by_key:
            self.metrics.set("send_ms_last", round((time.monotonic() - t0) * 1000, 2))
            self.metrics.set("recv_to_sent_ms_last", round((now_us() - envs[-1].ts_recv) / 1000, 2))


def _shape_only(env):
    """Forward what the collector produced: no ts range checks (Envelope.from_bytes already checked shape)."""
    return env


async def cutover_seq(nats_url, stream="MD_CTRADER"):
    import nats
    nc = await nats.connect(nats_url, connect_timeout=3)
    try:
        info = await nc.jetstream().stream_info(stream)
        return info.state.last_seq + 1
    finally:
        await nc.close()


async def run(cfg, sender=None):
    import nats
    from nats.js.errors import NotFoundError
    if cfg.from_seq < 0:
        log.error("ES_FROM_SEQ is not set: messages from the SINK=both period are already in agg_dom. Stop the "
                  "collectors, set ES_FROM_SEQ to what --cutover-seq prints, or to 0 to forward everything retained")
        return 2
    if sender is None:
        if not cfg.namespace or not cfg.hub:
            log.error("eventhub_namespace and eventhub_endpoint are required")
            return 2
        sender = await asyncio.to_thread(EventHubSender, cfg.namespace, cfg.hub)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    nc = None
    while nc is None and not stop.is_set():
        try:
            nc = await nats.connect(cfg.nats_url, name="dataplane-es-forwarder", connect_timeout=3,
                                    max_reconnect_attempts=-1, reconnect_time_wait=0.5)
        except Exception as e:
            log.warning("cannot connect to NATS (%r), retrying", e)
            await asyncio.sleep(2)
    if nc is None:
        return 0
    js = nc.jetstream()
    try:
        await js.consumer_info(cfg.stream, cfg.durable)
    except NotFoundError:
        log.error("consumer %s/%s does not exist: run python -m dataplane provision", cfg.stream, cfg.durable)
        await nc.close()
        return 2
    sink = ForwarderSink(cfg, sender)
    consumer = Consumer(js, cfg.stream, cfg.durable, sink, nc=nc, batch=cfg.batch, gaps=GapTracker(),
                        validate_fn=_shape_only, linger_s=cfg.linger_ms / 1000,
                        max_batch_msgs=min(4000, max(cfg.batch, 1)))
    log.info("starting: %s/%s -> event hub %s, from_seq=%d", cfg.stream, cfg.durable, cfg.hub, cfg.from_seq)

    async def metrics_loop():
        while True:
            await asyncio.sleep(cfg.metrics_interval_s)
            snap = dict(sink=sink.metrics.snapshot(), consumer=consumer.metrics.snapshot())
            log.info("metrics %s", json.dumps(snap, default=str, separators=(",", ":")))

    task = asyncio.create_task(consumer.run())
    aux = asyncio.create_task(metrics_loop())
    waiter = asyncio.create_task(stop.wait())
    code = 0
    try:
        done, _ = await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            code = 1
            log.error("consumer task ended: %r", task.exception())
    finally:
        consumer.stop()                      # finish and ack the batch in flight
        await asyncio.gather(asyncio.wait_for(task, 30), return_exceptions=True)
        for t in (aux, waiter):
            t.cancel()
        await asyncio.gather(aux, waiter, return_exceptions=True)
        await nc.close()
        try:
            await asyncio.to_thread(sender.close)
        except Exception:
            pass
        log.info("stopped: exit=%d %s", code, json.dumps(sink.metrics.snapshot()))
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.es_forwarder")
    ap.add_argument("--cutover-seq", action="store_true", help="print MD_CTRADER last_seq + 1 and exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.ERROR)
    logging.getLogger("azure").setLevel(logging.WARNING)
    cfg = load_config()
    if a.cutover_seq:
        print(asyncio.run(cutover_seq(cfg.nats_url, cfg.stream)))
        return 0
    return asyncio.run(run(cfg))


if __name__ == "__main__":
    sys.exit(main())

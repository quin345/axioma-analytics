"""Throughput check of the fabric-shipper's bus side (no Fabric involved).

    python -m dataplane.tools.ship_bench --url nats://127.0.0.1:14224 [--msgs 600000] [--copy-s-per-100k 3.0]

Needs a THROWAWAY JetStream server (it creates and deletes its own stream `MD_BINANCE` there); it refuses
127.0.0.1:4222. Publishes N synthetic MD_BINANCE messages in the production mix (about 94 % book_ticker, 3 %
agg_trade, 2 % book_l5, a little mark_price / depth_snapshot), then drains them through the real `Consumer` +
`FabricSink` (decode, validate, Arrow build, per-table worker threads) into a writer that only sleeps
`--copy-s-per-100k` seconds per 100 000 rows (the Fabric bulk copy, measured about 3 s in production) and
reports msgs/s. The catch-up rate of a backfill is that rate minus the live rate (about 2.2 k/s for MD_BINANCE).
"""
import argparse
import asyncio
import json
import resource
import sys
import time

from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, ReplayPolicy, StreamConfig

from .. import fabric_shipper as fs
from ..consumer import Consumer
from ..tests import golden_cases as g
from .common import connect

MIX = (("binance.book_ticker", 940), ("binance.agg_trade", 34), ("binance.book_l5", 22),
       ("binance.mark_price", 2), ("binance.depth_snapshot", 2))


class SleepWriter:
    """Fabric stand-in: counts rows and sleeps like a bulk copy (blocking, called from worker threads)."""

    def __init__(self, copy_s_per_100k):
        self.k = copy_s_per_100k / 100_000
        self.copies = []

    def copy(self, logical, tb):
        time.sleep(self.k * tb.num_rows)
        self.copies.append((logical, tb.num_rows))
        return tb.num_rows

    def record_offset(self, *a):
        pass


def synthetic(n):
    """n messages (bytes, subject, msg id) with distinct keys in the production type mix."""
    names = [nm for nm, w in MIX for _ in range(w)]
    base = {nm: g.envelope(nm) for nm, _ in MIX}
    for i in range(n):
        e = base[names[i % len(names)]]
        e.pseq = i + 1
        e.ts_recv = g.RECV_US + i * 400
        e.ts_pub = e.ts_recv + 150
        if e.ts_event is not None:
            e.ts_event = e.ts_recv - 2000
        if e.ts_exch is not None:
            e.ts_exch = e.ts_recv - 3000
        yield e.to_bytes(), e.subject, f"{e.type}:{e.key}:{i}"


async def main_async(a):
    nc, js = await connect(a.url, "ship-bench")
    try:
        try:
            await js.delete_stream("MD_BINANCE")
        except Exception:                                    # noqa: BLE001 - not there
            pass
        await js.add_stream(StreamConfig(name="MD_BINANCE", subjects=["md.binance.>"], max_age=3600.0,
                                         duplicate_window=0.1))
        await js.add_consumer("MD_BINANCE", ConsumerConfig(
            name="fabric_shipper", durable_name="fabric_shipper", ack_policy=AckPolicy.EXPLICIT,
            deliver_policy=DeliverPolicy.ALL, replay_policy=ReplayPolicy.INSTANT, ack_wait=600.0,
            max_ack_pending=500_000))
        t0 = time.monotonic()
        pending = []
        for data, subj, mid in synthetic(a.msgs):
            pending.append(asyncio.ensure_future(js.publish(subj, data, headers={"Nats-Msg-Id": mid})))
            if len(pending) >= 2000:
                await asyncio.gather(*pending)
                pending = []
        await asyncio.gather(*pending)
        print(f"published {a.msgs} msgs in {time.monotonic() - t0:.1f}s")

        cfg = fs.Config(interval_s=a.interval_s, max_msgs=a.max_msgs, batch=a.batch)
        writer = SleepWriter(a.copy_s_per_100k)
        sink = fs.FabricSink(cfg, "MD_BINANCE", writer)
        cons = Consumer(js, "MD_BINANCE", "fabric_shipper", sink, nc=nc, batch=cfg.batch, linger_s=cfg.interval_s,
                        max_batch_msgs=cfg.max_msgs, nak_delay=5.0, max_nak_delay=60.0)
        task = asyncio.create_task(cons.run())
        rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
        cpu0, t0, peak = time.process_time(), time.monotonic(), 0
        while sink.metrics.snapshot().get("msgs", 0) < a.msgs:
            await asyncio.sleep(0.5)
            peak = max(peak, cons.metrics.snapshot().get("num_ack_pending", 0))
            if time.monotonic() - t0 > a.timeout:
                break
        wall, cpu = time.monotonic() - t0, time.process_time() - cpu0
        cons.stop()
        await asyncio.wait_for(task, 30)
        snap = sink.metrics.snapshot()
        out = {"msgs": snap.get("msgs"), "seconds": round(wall, 1), "msgs_per_s": round(snap.get("msgs", 0) / wall),
               "msgs_per_min": round(snap.get("msgs", 0) / wall * 60), "batches": snap.get("batches"),
               "cpu_s": round(cpu, 1), "cpu_pct_of_one_core": round(100 * cpu / wall),
               "peak_ack_pending": peak, "rows_by_table": {k: v for k, v in snap.items() if k.startswith("rows.")},
               "rss_mb_before_consume": rss0, "max_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
               "write_s_last": snap.get("write_s_last"), "params": vars(a)}
        print(json.dumps(out, default=str))
    finally:
        try:
            await js.delete_stream("MD_BINANCE")
        except Exception:                                    # noqa: BLE001
            pass
        await nc.close()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.tools.ship_bench", description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", required=True, help="a THROWAWAY nats-server with JetStream (not 4222)")
    ap.add_argument("--msgs", type=int, default=600_000)
    ap.add_argument("--copy-s-per-100k", type=float, default=0.0)
    ap.add_argument("--max-msgs", type=int, default=100_000)
    ap.add_argument("--interval-s", type=float, default=60.0)
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--timeout", type=float, default=900.0)
    a = ap.parse_args(argv)
    if a.url.rstrip("/").endswith(":4222"):
        sys.exit("refusing to run against the production bus (port 4222)")
    return asyncio.run(main_async(a))


if __name__ == "__main__":
    sys.exit(main())

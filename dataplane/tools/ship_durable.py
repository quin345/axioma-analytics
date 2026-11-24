"""Create the fabric_shipper durable of one stream at a chosen start point (never updates or deletes one).

    python -m dataplane.tools.ship_durable --stream MD_BINANCE --start-seq 227657337            # dry run
    python -m dataplane.tools.ship_durable --stream MD_BINANCE --start-seq 227657337 --apply
    python -m dataplane.tools.ship_durable --stream MD_BINANCE --start-time 2026-11-23T14:04:00Z --apply
    python -m dataplane.tools.ship_durable --stream MD_BINANCE --consumer fabric_backfill --start-seq N --apply

`python -m dataplane provision` creates the durable with deliver policy ALL (everything the stream retains, 72 h),
which is wrong when Fabric already holds most of that: the shipper would re-send it all (idempotent, but hours of
work). The right start is the message after `meta.ship_offset.last_seq` of the stream (read-only query:
`SELECT last_seq FROM meta.ship_offset WHERE stream = 'MD_BINANCE'`), so nothing is skipped and nothing repeats.
An existing durable is reported and left alone (the deliver policy of a durable cannot be changed anyway).
The consumer settings are the ones of the `fabric_shipper` spec in streams.py (ack_wait 600 s, max_ack_pending 500 000).
"""
import argparse
import asyncio
import sys
from datetime import datetime, timezone

from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy, ReplayPolicy
from nats.js.errors import NotFoundError

from ..streams import _FABRIC
from .common import DEFAULT_URL, connect


def shipper_consumer_config(name, start_seq=None, start_time=None):
    """ConsumerConfig of a shipper durable (same limits as streams._FABRIC), delivering from a sequence or a time."""
    if (start_seq is None) == (start_time is None):
        raise ValueError("exactly one of start_seq / start_time")
    kw = ({"deliver_policy": DeliverPolicy.BY_START_SEQUENCE, "opt_start_seq": int(start_seq)} if start_seq is not None
          else {"deliver_policy": DeliverPolicy.BY_START_TIME, "opt_start_time": start_time})
    return ConsumerConfig(name=name, durable_name=name, ack_policy=AckPolicy.EXPLICIT,
                          replay_policy=ReplayPolicy.INSTANT, ack_wait=_FABRIC.ack_wait_s,
                          max_ack_pending=_FABRIC.max_ack_pending, max_deliver=-1, **kw)


def parse_time(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


async def run(url, stream, consumer, start_seq, start_time, apply):
    nc, js = await connect(url, "dataplane-ship-durable")
    try:
        info = await js.stream_info(stream)
        st = info.state
        print(f"{stream}: seq {st.first_seq}..{st.last_seq}, {st.messages} messages")
        try:
            c = await js.consumer_info(stream, consumer)
            print(f"{stream}/{consumer} already exists (ack floor {c.ack_floor.stream_seq}, pending {c.num_pending}): "
                  f"left unchanged")
            return 0
        except NotFoundError:
            pass
        if start_seq is not None and not st.first_seq <= start_seq <= st.last_seq + 1:
            print(f"start seq {start_seq} is outside the retained range {st.first_seq}..{st.last_seq + 1}: "
                  f"the data is gone (or the number is wrong), nothing created")
            return 2
        cfg = shipper_consumer_config(consumer, start_seq, start_time)
        what = f"seq {start_seq}" if start_seq is not None else f"time {start_time.isoformat()}"
        if not apply:
            print(f"dry run: would create {stream}/{consumer} delivering from {what} (add --apply)")
            return 0
        await js.add_consumer(stream, cfg)
        c = await js.consumer_info(stream, consumer)
        print(f"created {stream}/{consumer} from {what}: pending {c.num_pending}, "
              f"max_ack_pending {c.config.max_ack_pending}, ack_wait {c.config.ack_wait}")
        return 0
    finally:
        await nc.close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.tools.ship_durable", description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--stream", required=True)
    ap.add_argument("--consumer", default="fabric_shipper")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--start-seq", type=int, help="first stream sequence to deliver (last shipped + 1)")
    g.add_argument("--start-time", type=parse_time, help="ISO UTC time: deliver messages published from then on")
    ap.add_argument("--apply", action="store_true", help="create it (default: dry run)")
    a = ap.parse_args(argv)
    return asyncio.run(run(a.url, a.stream, a.consumer, a.start_seq, a.start_time, a.apply))


if __name__ == "__main__":
    sys.exit(main())

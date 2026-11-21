"""python -m dataplane <provision|status|soak|restart-test>"""
import argparse
import asyncio
import logging
import sys

from .tools.common import DEFAULT_URL


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("provision", help="create/update streams and consumers (idempotent)")
    st = sub.add_parser("status", help="streams, consumers, pending, bytes")
    st.add_argument("--json", action="store_true")
    so = sub.add_parser("soak", help="synthetic publisher + consumer, verifies no loss/dup")
    so.add_argument("--rate", type=int, default=10_000)
    so.add_argument("--seconds", type=int, default=120)
    so.add_argument("--dup-frac", type=float, default=0.0, help="re-publish this fraction with the same Msg-Id")
    so.add_argument("--max-load", type=float, default=30.0, help="abort if 1-min load average exceeds this")
    so.add_argument("--consumers", type=int, default=2, help="consumer processes sharing the durable")
    so.add_argument("--publishers", type=int, default=4, help="publisher processes (rate is split between them)")
    so.add_argument("--keep", action="store_true", help="keep the SOAK stream afterwards")
    rt = sub.add_parser("restart-test", help="kill nats and the consumer mid-soak, verify no loss")
    rt.add_argument("--rate", type=int, default=2000)
    rt.add_argument("--seconds", type=int, default=60)
    rt.add_argument("--max-load", type=float, default=30.0)
    sp = sub.add_parser("_soak_publisher")
    sp.add_argument("--index", type=int, required=True)
    sp.add_argument("--rate", type=int, required=True)
    sp.add_argument("--total", type=int, required=True)
    sp.add_argument("--run", required=True)
    sp.add_argument("--dup-frac", type=float, default=0.0)
    sc = sub.add_parser("_soak_consumer")
    sc.add_argument("--stream", required=True)
    sc.add_argument("--log", required=True)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("nats").setLevel(logging.CRITICAL)   # reconnect noise during chaos tests

    if a.cmd == "provision":
        from .tools import provision
        return asyncio.run(provision.run(a.url))
    if a.cmd == "status":
        from .tools import status
        return asyncio.run(status.run(a.url, a.json))
    if a.cmd == "soak":
        from .tools import soak
        return asyncio.run(soak.run_soak(a.url, a.rate, a.seconds, a.dup_frac, a.max_load, a.keep, a.consumers, a.publishers))
    if a.cmd == "restart-test":
        from .tools import soak
        return asyncio.run(soak.run_restart_test(a.url, a.rate, a.seconds, a.max_load))
    if a.cmd == "_soak_publisher":
        from .tools import soak
        return asyncio.run(soak.publisher_main(a.url, a.index, a.rate, a.total, a.run, a.dup_frac))
    if a.cmd == "_soak_consumer":
        from .tools import soak
        return asyncio.run(soak.consumer_main(a.url, a.stream, a.log))


if __name__ == "__main__":
    sys.exit(main())

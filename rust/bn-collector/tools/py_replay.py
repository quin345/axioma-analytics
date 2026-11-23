"""Run the PYTHON collector (binance_collector + dataplane, SINK=bus) over an ops.jsonl fixture and print
every message it would publish, in the format of `bn-replay replay`. Clocks are taken from the ops,
ts_pub is 1 and the run ids are md-run / ops-run, so the output is deterministic.

    venv/bin/python rust/bn-collector/tools/py_replay.py ops.jsonl > py.jsonl
    venv/bin/python rust/bn-collector/tools/py_replay.py --bench ops.jsonl 3
"""
import asyncio
import json
import os
import resource
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)

from binance_collector import collector as C          # noqa: E402
from binance_collector import log as L                # noqa: E402
from binance_collector import outputs as O            # noqa: E402
from binance_collector.config import load             # noqa: E402
from dataplane import publisher as P                  # noqa: E402

CLOCK = {"wall_us": 0, "mono": 1000.0}


class FakeTime:
    @staticmethod
    def time_ns():
        return CLOCK["wall_us"] * 1000

    @staticmethod
    def monotonic():
        return CLOCK["mono"]

    @staticmethod
    def time():
        return CLOCK["wall_us"] / 1e6


O.time = FakeTime
C.time = FakeTime
P.now_us = lambda: 1
L.log = lambda *a, **k: None


async def _nosleep(*a, **k):
    return None


C.asyncio.sleep = _nosleep


def build(cfg_op):
    runs = iter(["md-run", "ops-run"])

    def pub(src, url, **kw):
        return P.Publisher(src, url, run=next(runs), **kw)

    cfg = load({"SINK": "bus", "BINANCE_SYMBOLS": ",".join(cfg_op["symbols"]), "BOOK_LEVELS": str(cfg_op.get("levels", 5)),
                "BUS_BUFFER_MSGS": "100000000", "BUS_BUFFER_MB": "100000"})
    bus = O.BusSink(cfg, publisher_cls=pub)
    outs = O.Outputs(None, bus)
    return C.Collector(cfg, outs), outs, bus


def apply(col, outs, op):
    if "wall_us" in op:
        CLOCK["wall_us"] = op["wall_us"]
    if "mono" in op:
        CLOCK["mono"] = op["mono"]
    k = op["op"]
    if k == "public":
        col._handle(col.on_public, op["raw"], op["recv_ns"])
    elif k == "market":
        col._handle(col.on_market, op["raw"], op["recv_ns"])
    elif k == "snapshot":
        snap = json.loads(op["body"])
        C.fetch_snapshot = lambda cfg, sym, _s=snap, _r=op["recv_us"]: (_s, _r)
        asyncio.run(col.sync_once(op["symbol"]))
    elif k == "disconnect_public":
        for sy in col.syncs.values():
            sy.reset()
            sy.buffer = []
    elif k == "event":
        outs.event(op["symbol"], op["kind"], op["detail"])
    else:
        raise ValueError(k)


def emit(out, stream, pub):
    q = pub.buffer.q
    while q:
        subj, mid, data, pseq, _ = q.popleft()
        out.write(json.dumps({"stream": stream, "subject": subj, "msg_id": mid, "pseq": pseq, "data": data.decode()},
                             separators=(",", ":")) + "\n")
    pub.buffer.bytes = 0


def main():
    args = sys.argv[1:]
    bench = args and args[0] == "--bench"
    if bench:
        args = args[1:]
    with open(args[0]) as f:
        ops = [json.loads(line) for line in f]
    col, outs, bus = build(ops[0])
    if not bench:
        out = sys.stdout
        for op in ops[1:]:
            apply(col, outs, op)
            emit(out, "md", bus.md)
            emit(out, "ops", bus.ops)
        return
    loops = int(args[1]) if len(args) > 1 else 3
    n = sum(1 for o in ops if o["op"] in ("public", "market")) * loops
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    published = 0
    for _ in range(loops):
        for op in ops[1:]:
            apply(col, outs, op)
        for p in (bus.md, bus.ops):
            published += len(p.buffer.q)
            p.buffer.q.clear()
            p.buffer.bytes = 0
        for sy in col.syncs.values():
            sy.reset()
            sy.buffer = []
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    cpu = (r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)
    print(json.dumps({"impl": "python", "ws_msgs": n, "published": published, "cpu_s": round(cpu, 4),
                      "us_per_msg": round(cpu * 1e6 / n, 3)}))


if __name__ == "__main__":
    main()

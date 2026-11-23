"""Run the PYTHON collector modules (ctrader_session.CTraderSession, main.Collector, order_book, aggregate,
bus_sink.BusSink, dataplane.Publisher) over an ops.jsonl fixture and print every request it would send,
every fatal / token error and every bus message, in the format of `ct-replay replay`.

Clocks come from the ops, ts_pub is 1 and the run ids are depth-run / spot-run, so the output is
deterministic. Only the I/O edges are replaced: the Twisted client (mocked), the bus hand-off thread
(BusSink._put publishes directly, as BusSink._drain does) and the clocks.

    venv/bin/python rust/ct-collector/tools/py_replay.py ops.jsonl > py.jsonl
"""
import dataclasses
import json
import logging
import os
import sys
from unittest import mock

sys.dont_write_bytecode = True
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "ctrader_collector", "collector"))
logging.disable(logging.CRITICAL)

import bus_sink  # noqa: E402
import config as C  # noqa: E402
import ctrader_session as S  # noqa: E402
import main as M  # noqa: E402
import order_book  # noqa: E402
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoMessage  # noqa: E402
from dataplane import adapters  # noqa: E402
from dataplane import publisher as P  # noqa: E402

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


order_book.time = FakeTime
bus_sink.time = FakeTime
P.now_us = lambda: 1
OUT = sys.stdout


def emit(**kw):
    OUT.write(json.dumps(kw, separators=(",", ":")) + "\n")


class Bus(bus_sink.BusSink):
    """The real BusSink.send / send_spot (adapters, spot seq, _opt) with the hand-off thread replaced
    by what BusSink._drain does on the loop thread."""

    def __init__(self, src):
        self.adapters = adapters
        self.src = src
        self._spot_seq = {}
        kw = dict(max_buffer_msgs=10**12, max_buffer_bytes=10**15)
        self._depth_pub = P.Publisher(src, run="depth-run", **kw)
        self._spot_pub = P.Publisher(src + "/spot", run="spot-run", **kw)

    def _put(self, kind, ev, recv_us):
        pub = self._depth_pub if kind == "depth" else self._spot_pub
        try:
            pub.publish_event(ev, recv_us)
        except (ValueError, KeyError, TypeError):
            pass


def drain(name, pub):
    q = pub.buffer.q
    while q:
        subj, mid, data, pseq, _ = q.popleft()
        emit(stream=name, subject=subj, msg_id=mid, pseq=pseq, data=data.decode())
    pub.buffer.bytes = 0


def main():
    with open(sys.argv[1]) as f:
        ops = [json.loads(line) for line in f if line.strip()]
    c = ops[0]
    cfg = C.Config(eventhub_namespace="", eventhub_name="", ctrader_client_id=c["client_id"],
                   ctrader_client_secret=c["client_secret"], access_token=c["access_token"],
                   ctid_trader_account_id=c["account"], symbols=c["symbols"], broker=c["broker"],
                   ctrader_host="demo", sink="bus", token_source="store", token_fp=c["token_fp"])
    bus = Bus(f"ctrader-collector@{cfg.instance}")
    col = M.Collector(cfg, None, lambda: None, clock=lambda: CLOCK["mono"], bus=bus,
                      wall_us=lambda: CLOCK["wall_us"], bus_strict=True)
    col.fatal = lambda reason: emit(kind="fatal", reason=reason)
    with mock.patch.object(S, "Client"):
        sess = S.CTraderSession(cfg, col.on_depth, col.on_spot, lambda r: emit(kind="fatal", reason=r),
                                on_token_error=lambda r: emit(kind="token_error", reason=r))
    sess._send = lambda msg, fatal_on_timeout=False: emit(kind="send", name=type(msg).__name__,
                                                         payload=msg.SerializeToString().hex())
    for op in ops[1:]:
        if "wall_us" in op:
            CLOCK["wall_us"] = op["wall_us"]
        if "mono" in op:
            CLOCK["mono"] = op["mono"]
        k = op["op"]
        if k == "connected":
            sess._on_connected(None)
            sess._heartbeat.stop()
        elif k == "frame":
            msg = ProtoMessage()
            try:
                msg.ParseFromString(bytes.fromhex(op["hex"]))
            except Exception as exc:     # Twisted drops the connection: fatal "Disconnected from cTrader"
                emit(kind="disconnect", reason=str(exc))
            else:
                sess._on_message(None, msg)
        elif k == "stall":
            col._cfg = dataclasses.replace(cfg, stall_seconds=op["stall_seconds"])
            col.check_stall()
        else:
            raise ValueError(k)
        drain("depth", bus._depth_pub)
        drain("spot", bus._spot_pub)


if __name__ == "__main__":
    main()

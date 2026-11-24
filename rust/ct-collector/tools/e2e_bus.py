"""End to end on a THROWAWAY JetStream (never the production NATS on :4222): a local fake cTrader server
(built from the vendored pb2 classes) plays the handshake and a seeded stream of spot/depth events to
  1. the Rust ct-collector binary (CTRADER_ENDPOINT=tcp://...), then
  2. the unchanged Python collector (tools/run_py_collector.py),
each with SINK=bus. Every message is read back from MD_CTRADER and checked with the dataplane's own code
(Envelope.from_bytes + validate, the QuestDB row builders, Nats-Msg-Id header, subject, contiguous pseq per
(src, run)); then Rust and Python are compared message by message. Clock-derived values (eventSeq / spot seq
start, eventId / key, ts_recv, ts_pub, run) are normalised; everything else must be byte-identical.
How to start and remove the throwaway NATS: see README.md ("Tests").

    venv/bin/python rust/ct-collector/tools/e2e_bus.py --nats nats://127.0.0.1:14223
"""
import argparse
import asyncio
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.dirname(HERE)
ROOT = os.path.abspath(os.path.join(CRATE, "..", ".."))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "ctrader_collector", "collector"))

import nats  # noqa: E402

from ctrader_open_api.messages import OpenApiCommonMessages_pb2 as CM  # noqa: E402
from ctrader_open_api.messages import OpenApiMessages_pb2 as M  # noqa: E402
from dataplane.envelope import Envelope, validate  # noqa: E402
from dataplane.rows.questdb import qdb_rows  # noqa: E402
from dataplane.streams import STREAMS, stream_config  # noqa: E402

ACC = 48449283
SYMS = {"XAUUSD": (41, 263015000), "EURUSD": (1, 115234)}
BIN = os.path.join(CRATE, "target", "release", "ct-collector")


def events(seed, n):
    """Deterministic (payloadType, payload bytes) list: spots with timestamps first, then a mix."""
    r = random.Random(seed)
    ts = 1_795_184_745_000
    out = []
    for i in range(n):
        name = r.choice(list(SYMS))
        sid, base = SYMS[name]

        def px():
            return base + r.randrange(-30, 31) * max(1, base // 100000)

        if i < 2 or r.random() < 0.45:
            ts += r.randrange(1, 400)
            ev = M.ProtoOASpotEvent(ctidTraderAccountId=ACC, symbolId=sid, timestamp=ts)
            if r.random() < 0.9:
                ev.bid = px()
            if r.random() < 0.9:
                ev.ask = px() + 20
        else:
            ev = M.ProtoOADepthEvent(ctidTraderAccountId=ACC, symbolId=sid)
            for _ in range(r.choice([1, 2, 4, 8])):
                q = ev.newQuotes.add(id=r.randrange(1, 40), size=r.choice([100, 10_000, 1_000_000, 50_000_000]))
                if r.random() < 0.5:
                    q.bid = px()
                else:
                    q.ask = px() + 20
            ev.deletedQuotes.extend(r.randrange(1, 45) for _ in range(r.choice([0, 1, 3])))
        out.append((ev.payloadType, ev.SerializeToString()))
    return out


class FakeCTrader:
    def __init__(self, evs):
        self.evs = evs
        self.done = asyncio.Event()
        self.requests = []

    async def handle(self, reader, writer):
        async def send(msg, cid=None):
            pm = CM.ProtoMessage(payloadType=msg.payloadType, payload=msg.SerializeToString())
            if cid:
                pm.clientMsgId = cid
            b = pm.SerializeToString()
            writer.write(len(b).to_bytes(4, "big") + b)
            await writer.drain()

        subs = 0
        try:
            while True:
                n = int.from_bytes(await reader.readexactly(4), "big")
                pm = CM.ProtoMessage.FromString(await reader.readexactly(n))
                t, cid = pm.payloadType, pm.clientMsgId or None
                if t != 51:
                    self.requests.append(t)
                if t == 2100:
                    await send(M.ProtoOAApplicationAuthRes(), cid)
                elif t == 2102:
                    req = M.ProtoOAAccountAuthReq.FromString(pm.payload)
                    assert req.ctidTraderAccountId == ACC and req.accessToken == "fake-e2e-token"
                    await send(M.ProtoOAAccountAuthRes(ctidTraderAccountId=ACC), cid)
                elif t == 2114:
                    res = M.ProtoOASymbolsListRes(ctidTraderAccountId=ACC)
                    for name, (sid, _) in SYMS.items():
                        res.symbol.add(symbolId=sid, symbolName=name)
                    await send(res, cid)
                elif t in (2156, 2127):
                    if t == 2156:
                        await send(M.ProtoOASubscribeDepthQuotesRes(ctidTraderAccountId=ACC), cid)
                    else:
                        await send(M.ProtoOASubscribeSpotsRes(ctidTraderAccountId=ACC), cid)
                    subs += 1
                    if subs == 2:
                        asyncio.get_running_loop().create_task(self.stream(writer))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    async def stream(self, writer):
        for i, (t, payload) in enumerate(self.evs):
            b = CM.ProtoMessage(payloadType=t, payload=payload).SerializeToString()
            writer.write(len(b).to_bytes(4, "big") + b)
            if i % 50 == 49:
                await writer.drain()
                await asyncio.sleep(0.02)
        await writer.drain()
        self.done.set()


async def run_impl(impl, js, evs, tmp, nats_url):
    srv = FakeCTrader(evs)
    server = await asyncio.start_server(srv.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    env = {"PATH": "/usr/bin:/bin", "CTRADER_HOST": "demo", "symbols": ",".join(SYMS), "ctidTraderAccountId": str(ACC),
           "TOKEN_SOURCE": "env", "access_token": "fake-e2e-token", "SINK": "bus", "NATS_URL": nats_url,
           "ctrader_client_id": "fake-cid", "ctrader_client_secret": "fake-secret", "broker": "icmarketssc",
           "DATAPLANE_ROOT": ROOT, "PYTHONUNBUFFERED": "1"}
    if impl == "rust":
        cmd = [BIN]
        env["CTRADER_ENDPOINT"] = f"tcp://127.0.0.1:{port}"
    else:
        cmd = [sys.executable, "-B", os.path.join(HERE, "run_py_collector.py")]
        env["FAKE_CTRADER"] = f"127.0.0.1:{port}"
    log = open(os.path.join(tmp, impl + ".log"), "w")
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        await asyncio.wait_for(srv.done.wait(), 60)
        await asyncio.sleep(3)
        proc.send_signal(signal.SIGTERM)
        for _ in range(300):
            if proc.poll() is not None:
                break
            await asyncio.sleep(0.1)
    finally:
        if proc.poll() is None:
            proc.kill()
        server.close()
    code = proc.wait()
    info = await js.stream_info("MD_CTRADER")
    msgs = []
    for seq in range(info.state.first_seq, info.state.last_seq + 1):
        m = await js.get_msg("MD_CTRADER", seq)
        msgs.append((m.subject, (m.headers or {}).get("Nats-Msg-Id"), m.data))
    await js.purge_stream("MD_CTRADER")
    return dict(impl=impl, exit=code, seconds=round(time.monotonic() - t0, 1), msgs=msgs, requests=srv.requests)


def check(res):
    """dataplane validation of every message; returns (envelopes per (src, run), report)."""
    by = {}
    errors = []
    rows = 0
    for subj, mid, data in res["msgs"]:
        env = Envelope.from_bytes(data)
        try:
            validate(env)
        except Exception as e:      # noqa: BLE001
            errors.append(f"validate: {e!r}")
        if mid != env.msg_id:
            errors.append(f"msg id {mid} != {env.msg_id}")
        if subj != env.subject:
            errors.append(f"subject {subj} != {env.subject}")
        rows += len(qdb_rows(env))
        by.setdefault((env.src, env.run), []).append(env)
    for (src, _run), envs in by.items():
        ps = [e.pseq for e in envs]
        if ps != list(range(1, len(ps) + 1)):
            errors.append(f"pseq not contiguous for {src}")
    rep = dict(impl=res["impl"], exit=res["exit"], seconds=res["seconds"], messages=len(res["msgs"]), qdb_rows=rows,
               streams={src: len(v) for (src, _), v in by.items()}, n_errors=len(errors), errors=errors[:5],
               requests=res["requests"])
    return by, rep


def normalise(envs):
    """Payload JSON with the clock-derived counters (eventSeq / spot seq: wall-clock us at the first event
    of each symbol, +1 per event) made relative to the first message of each symbol."""
    out = []
    first = {}
    for e in envs:
        p = dict(e.payload)
        if e.type == "ctrader.depth":
            f = first.setdefault(p["symbolId"], p["eventSeq"] - 1)
            p["eventSeq"] -= f
            p["eventId"] = p["eventId"].rsplit("-", 1)[0] + "-" + str(p["eventSeq"])
            p.pop("ts_recv")
            key = p["eventId"]
        else:
            f = first.setdefault(p["symbol_id"], p["seq"] - 1)
            p["seq"] -= f
            key = e.key.rsplit("-", 1)[0] + "-" + str(p["seq"])
        out.append((e.type, key, e.ts_exch, e.ts_exch_src, json.dumps(p, separators=(",", ":"))))
    return out


async def amain(a):
    if a.nats.rstrip("/").endswith(":4222"):
        sys.exit("refusing to run against :4222 (production NATS); use a throwaway server")
    nc = await nats.connect(a.nats)
    js = nc.jetstream()
    try:
        await js.delete_stream("MD_CTRADER")
    except Exception:       # noqa: BLE001
        pass
    await js.add_stream(stream_config(STREAMS["MD_CTRADER"]))
    evs = events(a.seed, a.events)
    reports, norm = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        for impl in a.impl.split(","):
            res = await run_impl(impl, js, evs, tmp, a.nats)
            by, rep = check(res)
            reports.append(rep)
            print(json.dumps(rep))
            norm[impl] = {src.split("@", 1)[1]: normalise(v) for (src, _), v in by.items()}
            if a.keep_logs:
                os.makedirs(a.keep_logs, exist_ok=True)
                shutil.copy(os.path.join(tmp, impl + ".log"), a.keep_logs)
    await nc.close()
    ok = all(r["n_errors"] == 0 for r in reports)
    if "rust" in norm and "python" in norm:
        same = norm["rust"] == norm["python"]
        n = {k: len(v) for k, v in norm["rust"].items()}
        if not same:
            for k in set(norm["rust"]) | set(norm["python"]):
                ra, pa = norm["rust"].get(k, []), norm["python"].get(k, [])
                for i, (x, y) in enumerate(zip(ra, pa)):
                    if x != y:
                        print(f"first difference in {k} #{i}:\n  rust   {x}\n  python {y}")
                        break
                if len(ra) != len(pa):
                    print(f"{k}: rust {len(ra)} messages, python {len(pa)}")
        print(json.dumps({"rust_vs_python_identical_after_normalisation": same, "messages_per_stream": n}))
        ok = ok and same
    print("E2E OK" if ok else "E2E FAILED")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nats", required=True)
    ap.add_argument("--impl", default="rust,python")
    ap.add_argument("--events", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--keep-logs")
    sys.exit(asyncio.run(amain(ap.parse_args())))


if __name__ == "__main__":
    main()

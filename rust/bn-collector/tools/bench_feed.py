"""Local Binance stand-in for benchmarks: a websocket server (/public/stream, /market/stream) that
replays synthetic traffic at a fixed rate, and a REST /fapi/v1/depth endpoint whose snapshots are
consistent with the depth stream. No connection to Binance.

    venv/bin/python rust/bn-collector/tools/bench_feed.py --rate 10000 --symbol BTCUSDT --port 18765
    (REST on port+1). Point a collector at it with BN_PUBLIC_URL / BN_MARKET_URL / BN_REST_URL.
"""
import argparse
import asyncio
import json
import os
import random
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_fixture import Sim  # noqa: E402
from websockets.asyncio.server import serve  # noqa: E402


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=int, default=10000, help="websocket messages per second (all kinds)")
    ap.add_argument("--symbol", default="BTCUSDT")
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--depth-changes", type=int, default=100, help="levels changed per 100 ms depth diff")
    ap.add_argument("--seed", type=int, default=11)
    a = ap.parse_args()
    r = random.Random(a.seed)
    sim = Sim(r, a.symbol, 98765.4, 0.1, 3)
    # ids unique per seed: equal Nats-Msg-Ids within the 120 s duplicate window would be dropped
    sim.agg += a.seed * 10_000_000
    sim.trade += a.seed * 100_000_000
    sim.bt += a.seed * 1_000_000_000
    sim.u += a.seed * 1_000_000
    clients = {"public": set(), "market": set()}
    sent = {"public": 0, "market": 0, "snapshots": 0}

    async def handler(ws):
        kind = "public" if ws.request.path.startswith("/public") else "market"
        clients[kind].add(ws)
        try:
            await ws.wait_closed()
        finally:
            clients[kind].discard(ws)

    async def rest(reader, writer):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                    pass
                t = int(time.time() * 1000)
                body = json.dumps(sim.snapshot(sim.u + 1, t)).encode()
                sent["snapshots"] += 1
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            return
        finally:
            writer.close()

    async def send(kind, msg):
        text = json.dumps(msg, separators=(",", ":"))
        for ws in list(clients[kind]):
            try:
                await ws.send(text)
                sent[kind] += 1
            except Exception:
                clients[kind].discard(ws)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with serve(handler, "127.0.0.1", a.port, max_size=2 ** 22, compression=None):
        srv = await asyncio.start_server(rest, "127.0.0.1", a.port + 1)
        per_tick = a.rate / 100.0
        tick = 0
        acc = 0.0
        t0 = time.monotonic()
        while not stop.is_set():
            tick += 1
            now_ms = int(time.time() * 1000)
            acc += per_tick
            n = int(acc)
            acc -= n
            if tick % 10 == 0:          # depth@100ms
                await send("public", {"stream": a.symbol.lower() + "@depth@100ms", "data": sim.depth(now_ms, changes=a.depth_changes)["data"]})
                n -= 1
            if tick % 100 == 0:         # markPrice@1s
                await send("market", sim.mark(now_ms))
                n -= 1
            for _ in range(max(0, n)):
                if r.random() < 0.55:
                    await send("public", sim.book_ticker(now_ms))
                else:
                    await send("market", sim.agg_trade(now_ms))
            delay = t0 + tick * 0.01 - time.monotonic()
            # always yield, so the REST endpoint is served even when the feed runs behind schedule
            await asyncio.sleep(max(0.0, delay))
        srv.close()
    el = time.monotonic() - t0
    print(json.dumps({"elapsed_s": round(el, 1), "sent": sent, "rate_actual": round((sent["public"] + sent["market"]) / el)}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

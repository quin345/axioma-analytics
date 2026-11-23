"""End-to-end CPU benchmark: tools/bench_feed.py (local fake Binance) -> collector (Rust or Python)
-> a throwaway NATS JetStream server (never the production 4222). Measures the collector process
CPU (utime+stime of all its threads, /proc/PID/stat) over a window after warm-up, and the messages
that reached the bus in that window (stream message counts).

    venv/bin/python rust/bn-collector/tools/bench_e2e.py --impl rust --rate 10000 --nats nats://127.0.0.1:14222
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.dirname(HERE)
ROOT = os.path.abspath(os.path.join(CRATE, "..", ".."))
TCK = os.sysconf("SC_CLK_TCK")


def cpu_s(pid):
    with open(f"/proc/{pid}/stat") as f:
        rest = f.read().rsplit(")", 1)[1].split()
    return (int(rest[11]) + int(rest[12])) / TCK


def hwm_mb(pid):
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024
    return None


async def bus_count(url):
    import nats
    nc = await nats.connect(url)
    js = nc.jetstream()
    n = (await js.stream_info("MD_BINANCE")).state.messages + (await js.stream_info("OPS")).state.messages
    await nc.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--impl", choices=["rust", "python"], required=True)
    ap.add_argument("--rate", type=int, default=10000)
    ap.add_argument("--warmup", type=float, default=10)
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--nats", required=True)
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--symbol", default="BTCUSDT")
    a = ap.parse_args()
    if a.nats.rstrip("/").endswith(":4222"):
        sys.exit("refusing to benchmark against port 4222 (production NATS)")
    py = sys.executable
    # a fresh seed per run: the same message keys within the 120 s duplicate window would be dropped by the server
    feed = subprocess.Popen([py, os.path.join(HERE, "bench_feed.py"), "--rate", str(a.rate), "--port", str(a.port), "--symbol", a.symbol,
                             "--seed", str(int(time.time()))],
                            stdout=subprocess.PIPE, text=True)
    time.sleep(1.5)
    env = {"PATH": "/usr/bin:/bin", "BINANCE_SYMBOLS": a.symbol, "SINK": "bus", "NATS_URL": a.nats,
           "BN_PUBLIC_URL": f"ws://127.0.0.1:{a.port}/public/stream", "BN_MARKET_URL": f"ws://127.0.0.1:{a.port}/market/stream",
           "BN_REST_URL": f"http://127.0.0.1:{a.port + 1}", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    cmd = [os.path.join(CRATE, "target", "release", "bn-collector")] if a.impl == "rust" else [py, os.path.join(HERE, "run_py_collector.py")]
    log_path = os.path.join(os.environ.get("BENCH_LOG_DIR", "/tmp"), f"bench-{a.impl}-{a.rate}.log")
    with open(log_path, "w") as log:
        col = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT)
        time.sleep(a.warmup)
        c0, f0, n0, t0 = cpu_s(col.pid), cpu_s(feed.pid), asyncio.run(bus_count(a.nats)), time.monotonic()
        time.sleep(a.seconds)
        c1, f1, n1, t1 = cpu_s(col.pid), cpu_s(feed.pid), asyncio.run(bus_count(a.nats)), time.monotonic()
        rss = hwm_mb(col.pid)
        col.send_signal(signal.SIGTERM)
        code = col.wait(30)
    feed.send_signal(signal.SIGTERM)
    fout, _ = feed.communicate(timeout=30)
    el = t1 - t0
    rate = (n1 - n0) / el
    cpu = (c1 - c0) / el
    with open(log_path) as f:
        lines = [x for x in f if "\"stopped\"" in x or "\"sink stats\"" in x]
    out = {"impl": a.impl, "target_rate": a.rate, "window_s": round(el, 1), "bus_msgs_per_s": round(rate),
           "collector_cpu_pct_of_core": round(cpu * 100, 1),
           "cpu_pct_per_10k_msgs_s": round(cpu * 100 * 10000 / rate, 1) if rate else None,
           "us_cpu_per_msg": round(cpu * 1e6 / rate, 2) if rate else None,
           "feed_cpu_pct": round((f1 - f0) / el * 100, 1), "max_rss_mb": rss, "exit_code": code,
           "feed": json.loads(fout.strip().splitlines()[-1]) if fout.strip() else None,
           "last_stats": lines[-1].strip()[:400] if lines else None}
    print(json.dumps(out))


if __name__ == "__main__":
    main()

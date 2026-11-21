"""Soak and restart-survival tests against a real NATS server.

A synthetic publisher (the real Publisher, depth_update-shaped messages) writes N messages at a
fixed rate to a throw-away stream `SOAK` (subjects soak.>, never the production streams). A
consumer subprocess (the real Consumer base class) appends one record per delivered message to a
binary log (pseq, delivery count, stream seq, publish->consume latency) BEFORE it acks, which is
the sink "confirmed" point. The verdict is computed from that log: loss, duplicate deliveries
(same stored message redelivered, expected after a kill) and duplicate stores (two copies in the
stream, must be 0 inside the dedup window), and latency percentiles.

Run it `nice -n 10`; it aborts when the load average or free memory crosses the thresholds.
"""
import asyncio
import json
import os
import random
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from ..consumer import Consumer, Sink
from ..envelope import now_us
from ..publisher import Publisher
from ..streams import ConsumerSpec, StreamSpec, consumer_config, ensure_consumer, ensure_stream, stream_config
from .common import connect, human, monitor

STREAM = "SOAK"
DURABLE = "soak"
SYMBOL = "SOAKUSDT"
REC = struct.Struct("<IIQqI")     # pseq, delivery count, stream seq, latency us, producer index
DTYPE = np.dtype([("pseq", "<u4"), ("deliv", "<u4"), ("sseq", "<u8"), ("lat", "<i8"), ("src", "<u4")])
ROOT = Path(__file__).resolve().parents[2]
MIN_AVAIL_GB = 3.0


# -- consumer side --------------------------------------------------------------------------
class FileSink(Sink):
    """Appends one record per message and flushes to the OS before returning (= confirmed)."""

    def __init__(self, path):
        self.f = open(path, "ab")

    async def write(self, envs):
        now = now_us()
        self.f.write(b"".join(REC.pack(e.pseq, e.delivered, e.stream_seq, now - e.ts_pub, int(e.src.rsplit('@', 1)[1])) for e in envs))
        self.f.flush()


async def consumer_main(url, stream, log_path):
    nc, js = await connect(url, "soak-consumer")
    cons = Consumer(js, stream, DURABLE, FileSink(log_path), nc=nc, batch=500, fetch_timeout=0.5)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, cons.stop)
    try:
        await cons.run()
    finally:
        print(json.dumps({"consumer_metrics": cons.metrics.snapshot()}), flush=True)
        try:
            await nc.close()
        except Exception:
            pass
    return 0


# -- verdict --------------------------------------------------------------------------------
def analyze(arr, per, nsrc=1):
    """arr: structured array of delivery records. Producer i (0..nsrc-1) published pseq 1..per."""
    total = per * nsrc
    n = len(arr)
    out = {"published": total, "producers": nsrc, "delivery_records": n}
    if n == 0:
        out.update(unique=0, missing=total, dup_redelivered=0, dup_stored_twice=0, latency_ms=None)
        return out
    gid = arr["src"].astype(np.int64) * (per + 1) + arr["pseq"].astype(np.int64)
    uniq = np.unique(gid)
    pairs = np.unique(np.stack([gid, arr["sseq"].astype(np.int64)], axis=1), axis=0)
    in_range = int(((uniq % (per + 1) >= 1) & (uniq // (per + 1) < nsrc)).sum())
    out.update(unique=len(uniq), missing=total - in_range,
               dup_redelivered=n - len(pairs),          # same stored message delivered again
               dup_stored_twice=len(pairs) - len(uniq))  # two stored copies: dedup failure
    first = arr["lat"][arr["deliv"] == 1] / 1000.0
    if len(first):
        out["latency_ms"] = {"p50": round(float(np.percentile(first, 50)), 2),
                             "p99": round(float(np.percentile(first, 99)), 2),
                             "p99.9": round(float(np.percentile(first, 99.9)), 2),
                             "max": round(float(first.max()), 2), "n": int(len(first))}
    else:
        out["latency_ms"] = None
    return out


# -- environment guards ----------------------------------------------------------------------
def mem_available_gb():
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    return 99.0


class Monitor:
    """Samples nats CPU/RAM (monitoring port), host load and consumer progress every 5 s."""

    def __init__(self, url, log_paths, per, nsrc, max_load, abort):
        self.log_paths, self.per, self.nsrc, self.max_load, self.abort = log_paths, per, nsrc, max_load, abort
        self.total = per * nsrc
        self.seen = np.zeros(nsrc * (per + 1) + 1, dtype=bool)
        self.offsets = {p: 0 for p in log_paths}
        self.samples = []
        self.last_progress = time.monotonic()
        self.unique = 0
        self.abort_reason = None
        self._prev_cpu = None

    def poll_log(self):
        for path in self.log_paths:
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            usable = (size - self.offsets[path]) // REC.size * REC.size
            if usable <= 0:
                continue
            with open(path, "rb") as f:
                f.seek(self.offsets[path])
                rec = np.frombuffer(f.read(usable), dtype=DTYPE)
            self.offsets[path] += usable
            gid = rec["src"].astype(np.int64) * (self.per + 1) + rec["pseq"].astype(np.int64)
            self.seen[gid[(rec["pseq"] <= self.per) & (rec["src"] < self.nsrc)]] = True
        u = int(self.seen.sum())
        if u != self.unique:
            self.last_progress = time.monotonic()
        self.unique = u

    def sample(self):
        s = {"t": round(time.time()), "load1": os.getloadavg()[0], "avail_gb": round(mem_available_gb(), 1),
             "unique": self.unique}
        try:
            v = monitor("/varz")
            s.update(nats_cpu_pct=v.get("cpu"), nats_mem_mb=round(v.get("mem", 0) / 1024 / 1024, 1),
                     nats_in_msgs=v.get("in_msgs"))
        except Exception:
            pass
        self.samples.append(s)
        if s["load1"] > self.max_load and not self.abort.is_set():
            self.abort_reason = f"load average {s['load1']:.1f} > {self.max_load}"
            self.abort.set()
        if s["avail_gb"] < MIN_AVAIL_GB and not self.abort.is_set():
            self.abort_reason = f"MemAvailable {s['avail_gb']} GB < {MIN_AVAIL_GB}"
            self.abort.set()

    async def run(self, stop):
        last = 0.0
        while not stop.is_set():
            self.poll_log()
            if time.monotonic() - last >= 5:
                last = time.monotonic()
                self.sample()
            await asyncio.sleep(0.5)

    def summary(self):
        def col(k, f):
            vals = [s[k] for s in self.samples if s.get(k) is not None]
            return f(vals) if vals else None
        return {"samples": len(self.samples),
                "nats_cpu_pct_max": col("nats_cpu_pct", max),
                "nats_cpu_pct_avg": col("nats_cpu_pct", lambda v: round(sum(v) / len(v), 1)),
                "nats_mem_mb_max": col("nats_mem_mb", max),
                "load1_max": col("load1", max), "load1_start": self.samples[0]["load1"] if self.samples else None,
                "avail_gb_min": col("avail_gb", min)}


# -- publisher side ---------------------------------------------------------------------------
def _templates(n=1024):
    rnd = random.Random(7)
    out = []
    for _ in range(n):
        base = round(rnd.uniform(2300, 2400), 2)
        lv = lambda sgn: [[round(base + sgn * i * 0.01 * rnd.randint(1, 9), 2), round(rnd.uniform(0, 50), 3)]
                          for i in range(rnd.randint(1, 5))]   # about 6 levels per message, as measured
        out.append((lv(-1), lv(1)))
    return out


async def publish_run(url, total, rate, run_id, dup_frac, abort, idx=0):
    pub = Publisher(f"soak@{idx}", url, run=run_id, batch=500)
    await pub.start()
    tpl = _templates()
    rnd = random.Random(11)
    t0 = time.monotonic()
    sent = injected = max_buf = 0
    while sent < total and not abort.is_set():
        target = min(total, int((time.monotonic() - t0) * rate) + 1)
        while sent < target:
            sent += 1
            now = now_us()
            bids, asks = tpl[sent % len(tpl)]
            u = 10_000_000 + sent
            pub.publish("binance.depth_update", f"{SYMBOL}{idx}:{u}", {
                "symbol": f"{SYMBOL}{idx}", "first_update_id": u - 1, "final_update_id": u,
                "prev_final_update_id": u - 2, "bids": bids, "asks": asks},
                ts_exch=now // 1000 * 1000, ts_event=now // 1000 * 1000, ts_recv=now,
                subject=f"soak.depth_update.{SYMBOL}{idx}")
            if dup_frac and rnd.random() < dup_frac:
                pub.buffer.push(pub.buffer.q[-1])      # a retry after a lost ack: same bytes, same Msg-Id
                injected += 1
        max_buf = max(max_buf, pub.buffered)
        await asyncio.sleep(0.005)
    elapsed = time.monotonic() - t0
    drained = await pub.flush(120)
    left = await pub.close(5)
    return {"sent": sent, "target_rate": rate, "achieved_rate": round(sent / elapsed),
            "publish_seconds": round(elapsed, 1), "buffer_drained": drained, "left_unsent": left,
            "injected_dups": injected, "max_buffered_msgs": max_buf, "publisher_metrics": pub.metrics.snapshot()}


async def publisher_main(url, idx, rate, total, run_id, dup_frac):
    abort = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, abort.set)
    res = await publish_run(url, total, rate, run_id, dup_frac, abort, idx)
    res["index"] = idx
    print(json.dumps({"publisher_result": res}), flush=True)
    return 0


# -- orchestration ----------------------------------------------------------------------------
async def _setup(js):
    try:
        await js.delete_stream(STREAM)
    except Exception:
        pass
    spec = StreamSpec(STREAM, ["soak.>"], 900.0, 4 * 1024 ** 3, [])
    await ensure_stream(js, stream_config(spec))
    await ensure_consumer(js, STREAM, consumer_config(ConsumerSpec(DURABLE, 10.0, 20_000, None)))


def _spawn_consumer(url, log_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return subprocess.Popen([sys.executable, "-m", "dataplane", "--url", url, "_soak_consumer",
                             "--stream", STREAM, "--log", log_path], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)


async def _spawn_publisher(url, idx, rate, total, run_id, dup_frac):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    return await asyncio.create_subprocess_exec(
        sys.executable, "-m", "dataplane", "--url", url, "_soak_publisher", "--index", str(idx),
        "--rate", str(rate), "--total", str(total), "--run", run_id, "--dup-frac", str(dup_frac),
        cwd=ROOT, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)


def _merge_publishers(results):
    keys_sum = ("sent", "achieved_rate", "injected_dups", "left_unsent")
    out = {k: sum(r[k] for r in results) for k in keys_sum}
    out.update(target_rate=sum(r["target_rate"] for r in results), publishers=len(results),
               publish_seconds=max(r["publish_seconds"] for r in results),
               buffer_drained=all(r["buffer_drained"] for r in results),
               max_buffered_msgs=max(r["max_buffered_msgs"] for r in results))
    metrics = {}
    for r in results:
        for k, v in r["publisher_metrics"].items():
            if k not in ("buffered", "ack_ms_last"):
                metrics[k] = metrics.get(k, 0) + v
    out["publisher_metrics"] = metrics
    return out


async def _docker(*args):
    p = await asyncio.create_subprocess_exec("docker", *args, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.STDOUT)
    out, _ = await p.communicate()
    return out.decode().strip()


async def _port_up(host="127.0.0.1", port=4222, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            _r, w = await asyncio.open_connection(host, port)
            w.close()
            return True
        except OSError:
            await asyncio.sleep(0.3)
    return False


async def run_scenario(url, rate, seconds, dup_frac, max_load, keep, chaos=(), title="soak", consumers=1,
                       publishers=1):
    per_rate = rate // publishers
    per = per_rate * seconds
    total = per * publishers
    uptime0 = os.getloadavg()
    print(f"[{title}] rate={rate}/s ({publishers} publishers) seconds={seconds} total={total} load={uptime0} "
          f"avail={mem_available_gb():.1f}GB", flush=True)
    nc, js = await connect(url, "soak-control")
    await _setup(js)
    log_dir = tempfile.mkdtemp(prefix="dp-soak-")
    log_paths = [os.path.join(log_dir, f"deliveries{i}.bin") for i in range(consumers)]
    for lp in log_paths:
        Path(lp).touch()
    abort, stop_mon = asyncio.Event(), asyncio.Event()
    mon = Monitor(url, log_paths, per, publishers, max_load, abort)
    mon_task = asyncio.create_task(mon.run(stop_mon))
    # several consumers share the one durable (JetStream distributes messages between them)
    consumer = {"procs": [_spawn_consumer(url, lp) for lp in log_paths], "logs": log_paths, "restarts": 0}
    for _ in range(60):          # wait until every consumer's first pull request is parked on the server
        ci = await js.consumer_info(STREAM, DURABLE)
        if ci.num_waiting >= consumers:
            break
        await asyncio.sleep(0.25)
    chaos_log = []
    run_id = f"soak{int(time.time())}"

    async def run_chaos(at, fn):
        await asyncio.sleep(at)
        t = time.monotonic()
        res = await fn(consumer, url)
        chaos_log.append({"at_s": at, "took_s": round(time.monotonic() - t, 1), **res})

    pubs = [await _spawn_publisher(url, i, per_rate, per, run_id, dup_frac) for i in range(publishers)]
    ctasks = [asyncio.create_task(run_chaos(at, fn)) for at, fn in chaos]

    async def stop_on_abort():
        await abort.wait()
        for p in pubs:
            if p.returncode is None:
                p.terminate()
    abort_task = asyncio.create_task(stop_on_abort())
    pub_results = []
    for p in pubs:
        out, _ = await p.communicate()
        for line in out.decode().splitlines():
            if line.startswith("{"):
                pub_results.append(json.loads(line)["publisher_result"])
    abort_task.cancel()
    pub_res = _merge_publishers(pub_results) if len(pub_results) == publishers else {
        "error": "a publisher died", "sent": 0, "left_unsent": 0, "publisher_metrics": {}}
    for t in ctasks:
        await t
    # wait for the consumer to catch up (or stall)
    t_end = time.monotonic()
    while mon.unique < total and time.monotonic() - mon.last_progress < 20 and time.monotonic() - t_end < 300:
        await asyncio.sleep(0.5)
    stop_mon.set()
    await mon_task
    mon.poll_log()
    cons_metrics = []
    for proc in consumer["procs"]:
        proc.send_signal(signal.SIGTERM)
    for proc in consumer["procs"]:
        try:
            out, _ = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        for line in (out or "").splitlines():
            if line.startswith("{"):
                cons_metrics.append(json.loads(line).get("consumer_metrics"))
    arr = np.concatenate([np.fromfile(lp, dtype=DTYPE) for lp in log_paths])
    res = analyze(arr, per, publishers)
    stream_state = None
    try:
        si = await js.stream_info(STREAM)
        stream_state = {"msgs": si.state.messages, "bytes": si.state.bytes}
        ci = await js.consumer_info(STREAM, DURABLE)
        stream_state.update(consumer_pending=ci.num_pending, consumer_ack_pending=ci.num_ack_pending)
    except Exception as e:
        stream_state = {"error": repr(e)}
    docker_stats = await _docker("stats", "nats", "--no-stream", "--format", "{{.CPUPerc}} {{.MemUsage}}")
    if not keep:
        try:
            await js.delete_stream(STREAM)
        except Exception:
            pass
    await nc.close()
    for lp in log_paths:
        os.remove(lp)
    os.rmdir(log_dir)
    report = {"title": title, "result": res, "publisher": pub_res, "consumers": consumers, "consumer_metrics": cons_metrics,
              "stream": stream_state, "chaos": chaos_log, "monitor": mon.summary(),
              "docker_stats_at_end": docker_stats, "aborted": mon.abort_reason,
              "load_end": os.getloadavg()}
    return report


def verdict(report, expect_dups=False):
    r = report["result"]
    problems = []
    if report["aborted"]:
        problems.append(f"aborted: {report['aborted']}")
    if r["missing"]:
        problems.append(f"loss: {r['missing']} messages never delivered")
    if r["dup_stored_twice"]:
        problems.append(f"{r['dup_stored_twice']} messages stored twice (dedup failed)")
    if not expect_dups and r["dup_redelivered"]:
        problems.append(f"{r['dup_redelivered']} unexpected redeliveries")
    if report["publisher"]["left_unsent"]:
        problems.append(f"{report['publisher']['left_unsent']} messages left unsent")
    if report["publisher"].get("error"):
        problems.append(report["publisher"]["error"])
    if report["publisher"]["publisher_metrics"].get("dropped"):
        problems.append("publisher buffer dropped messages")
    return problems


def _print(report, problems, expect_dups):
    print(json.dumps(report, indent=2, default=str))
    r = report["result"]
    print(f"\n== {report['title']}: published {r['published']:,}  unique delivered {r['unique']:,}  "
          f"loss {r['missing']}  redelivered dups {r['dup_redelivered']}  stored twice {r['dup_stored_twice']}")
    if r["latency_ms"]:
        l = r["latency_ms"]
        print(f"   publish->consume latency ms: p50 {l['p50']}  p99 {l['p99']}  p99.9 {l['p99.9']}  max {l['max']}")
    print("   after sink dedup on (run, pseq): unique == published" if not r["missing"]
          else "   after sink dedup: INCOMPLETE")
    print("   " + ("PASS" if not problems else "FAIL: " + "; ".join(problems)))


async def run_soak(url, rate, seconds, dup_frac, max_load, keep, consumers=2, publishers=4):
    report = await run_scenario(url, rate, seconds, dup_frac, max_load, keep, title="soak", consumers=consumers,
                                publishers=publishers)
    problems = verdict(report)
    _print(report, problems, False)
    return 1 if problems else 0


# -- restart test ---------------------------------------------------------------------------
async def chaos_kill_nats(consumer, url):
    """Crash the nats server (SIGKILL of its process, i.e. exit 137) and see whether docker's
    `--restart unless-stopped` brings it back; if not within 20 s, start it by hand."""
    pid = int(await _docker("inspect", "-f", "{{.State.Pid}}", "nats"))
    os.kill(pid, signal.SIGKILL)
    t0 = time.monotonic()
    restarted = False
    while time.monotonic() - t0 < 20:
        await asyncio.sleep(0.5)
        new = int(await _docker("inspect", "-f", "{{.State.Pid}}", "nats") or 0)
        if new and new != pid and await _port_up(timeout=0.5):
            restarted = True
            break
    action = "restarted by docker restart policy" if restarted else "started manually"
    if not restarted:
        await _docker("start", "nats")
    up = await _port_up()
    return {"event": "SIGKILL nats server process", "action": action, "port_back": up,
            "down_s": round(time.monotonic() - t0, 1)}


async def chaos_kill_consumer(consumer, url):
    """SIGKILL the (first) consumer process mid-batch and start a fresh one on the same log."""
    consumer["procs"][0].kill()
    consumer["procs"][0].wait()
    consumer["procs"][0] = _spawn_consumer(url, consumer["logs"][0])
    consumer["restarts"] += 1
    return {"event": "SIGKILL consumer, restarted"}


async def run_restart_test(url, rate, seconds, max_load):
    chaos = [(seconds * 0.25, chaos_kill_nats), (seconds * 0.6, chaos_kill_consumer)]
    report = await run_scenario(url, rate, seconds, 0.0, max_load, False, chaos=chaos,
                                title="restart-test", consumers=1, publishers=2)
    problems = verdict(report, expect_dups=True)
    if not all(c.get("port_back", True) for c in report["chaos"]):
        problems.append("nats did not come back")
    _print(report, problems, True)
    return 1 if problems else 0

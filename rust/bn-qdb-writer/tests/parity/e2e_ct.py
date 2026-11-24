"""End-to-end check of the cTrader tables against a THROWAWAY QuestDB and NATS (never the live ones).

    venv/bin/python rust/bn-qdb-writer/tests/parity/e2e_ct.py QDB_URL NATS_URL [BIN]

The Python writer code (QdbSink, ensure_tables; prefix py_) writes the pyref.ct_cases() envelopes; the same raw
messages go through a fresh MD_CTRADER stream on NATS_URL to the bn-qdb-writer binary (BN_STREAM=MD_CTRADER,
WRITE_CTRADER=1, durable ct_writer, prefix rs_). Then ct_depth / ct_spot are compared: the column layout
(table_columns), the DEDUP keys and every row. Refuses the production ports (9000 / 4222).
"""
import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pyref  # noqa: E402
from dataplane.envelope import Envelope, EnvelopeError, validate  # noqa: E402
from dataplane.qdb_writer import QdbSink, ensure_tables, load_config  # noqa: E402
from dataplane.streams import STREAMS, stream_config  # noqa: E402
from dataplane.types import TYPES  # noqa: E402

CRATE = os.path.abspath(os.path.join(HERE, "..", ".."))
ORDER = {"ct_depth": "ts, account, symbol_id, event_seq", "ct_spot": "ts, account, symbol_id, seq"}


def q(base, sql):
    body = requests.get(base + "/exec", params={"query": sql}, timeout=30).json()
    if "error" in body:
        raise RuntimeError("%s: %s" % (sql, body["error"]))
    return body


def count(base, t):
    try:
        return q(base, "SELECT count() FROM %s" % t)["dataset"][0][0]
    except RuntimeError:
        return -1


def python_side(base, raws):
    cfg = load_config({"TABLE_PREFIX": "py_", "QUESTDB_HTTP": base, "PROBE_INTERVAL_S": "0"})
    ensure_tables(cfg, retry_for=60)
    envs = []
    for raw in raws:
        try:
            env = Envelope.from_bytes(raw)
            validate(env)
        except EnvelopeError:
            continue
        envs.append(env)
    sink = QdbSink(cfg)
    for i in range(0, len(envs), 500):
        asyncio.run(sink.write(envs[i:i + 500]))
    return sink.metrics.snapshot()


async def publish(nats_url, raws):
    import nats
    nc = await nats.connect(nats_url)
    js = nc.jetstream()
    await js.add_stream(stream_config(STREAMS["MD_CTRADER"]))
    await js.add_stream(stream_config(STREAMS["OPS"]))     # rejects go to ops.reject.md_ctrader
    for raw in raws:
        try:
            env = Envelope.from_bytes(raw)
            subject = env.subject if TYPES[env.type].stream == "MD_CTRADER" else "md.ctrader.other.x"
        except Exception:
            subject = "md.ctrader.bad.x"
        await js.publish(subject, raw)
    await nc.close()


async def consumer_state(nats_url):
    import nats
    nc = await nats.connect(nats_url)
    try:
        ci = await nc.jetstream().consumer_info("MD_CTRADER", "ct_writer")
        return ci.num_pending, ci.num_ack_pending, ci.config.ack_policy
    finally:
        await nc.close()


def rust_side(base, nats_url, binary, n_msgs):
    env = dict(os.environ, NATS_URL=nats_url, QUESTDB_HTTP=base, TABLE_PREFIX="rs_", BN_STREAM="MD_CTRADER",
               WRITE_CTRADER="1", BN_DELIVER_POLICY="all", LAG_CAP_S="0", LAG_CAP_PENDING="0",
               PROBE_INTERVAL_S="0.2", METRICS_INTERVAL_S="2", BN_MAX_BATCH_MSGS="1000")
    for k in ("TABLE_SUFFIX", "QDB_SKIP", "BN_DURABLE"):
        env.pop(k, None)
    log = tempfile.TemporaryFile(mode="w+")     # not a pipe: an unread pipe fills up and blocks the writer
    p = subprocess.Popen([binary], env=env, stderr=log, text=True)
    end = time.time() + 120
    state = None
    while time.time() < end:
        time.sleep(1)
        try:
            state = asyncio.run(consumer_state(nats_url))
        except Exception:
            continue
        if state[0] == 0 and state[1] == 0:
            break
    time.sleep(1)
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=40)
    log.seek(0)
    return p.returncode, state, log.read()


def compare(base):
    out = {}
    for t in ORDER:
        py, rs = "py_" + t, "rs_" + t
        cols_py = [(c[0], c[1]) for c in q(base, "SELECT \"column\", type, upsertKey FROM table_columns('%s')" % py)["dataset"]]
        cols_rs = [(c[0], c[1]) for c in q(base, "SELECT \"column\", type, upsertKey FROM table_columns('%s')" % rs)["dataset"]]
        keys_py = [c[0] for c in q(base, "SELECT \"column\", upsertKey FROM table_columns('%s')" % py)["dataset"] if c[1]]
        keys_rs = [c[0] for c in q(base, "SELECT \"column\", upsertKey FROM table_columns('%s')" % rs)["dataset"] if c[1]]
        a = q(base, "SELECT * FROM %s ORDER BY %s" % (py, ORDER[t]))["dataset"]
        b = q(base, "SELECT * FROM %s ORDER BY %s" % (rs, ORDER[t]))["dataset"]
        out[t] = {"columns_equal": cols_py == cols_rs, "columns": cols_rs, "dedup_keys_py": keys_py,
                  "dedup_keys_rs": keys_rs, "rows_py": len(a), "rows_rs": len(b), "rows_equal": a == b,
                  "first_diff": next(([x, y] for x, y in zip(a, b) if x != y), None)}
    vis = q(base, "SELECT target, count() FROM rs_dp_visibility")["dataset"]
    ev = q(base, "SELECT kind, detail FROM rs_dp_writer_event ORDER BY ts")["dataset"]
    return out, vis, ev


def main(argv):
    base, nats_url = argv[1].rstrip("/"), argv[2]
    binary = argv[3] if len(argv) > 3 else os.path.join(CRATE, "target", "release", "bn-qdb-writer")
    if base.endswith(":9000") or nats_url.endswith(":4222"):
        raise SystemExit("refusing the production ports: use a throwaway QuestDB / NATS")
    raws = pyref.ct_cases()
    py_metrics = python_side(base, raws)
    asyncio.run(publish(nats_url, raws))
    code, state, err = rust_side(base, nats_url, binary, len(raws))
    # wait for the WAL of both sides to be applied
    end = time.time() + 60
    while time.time() < end:
        c = [count(base, p + t) for p in ("py_", "rs_") for t in ORDER]
        time.sleep(2)
        if c == [count(base, p + t) for p in ("py_", "rs_") for t in ORDER]:
            break
    out, vis, ev = compare(base)
    metrics = [l for l in err.splitlines() if " metrics " in l or "stopped" in l]
    print(json.dumps({"python_sink": py_metrics, "rust_exit": code, "consumer_state": [str(x) for x in (state or ())],
                      "tables": out, "rs_dp_visibility": vis, "rs_dp_writer_event": ev,
                      "rust_last_metrics": metrics[-1][-900:] if metrics else None}, indent=1, default=str))
    ok = code == 0 and all(v["rows_equal"] and v["columns_equal"] and v["dedup_keys_py"] == v["dedup_keys_rs"]
                           for v in out.values())
    print("E2E", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

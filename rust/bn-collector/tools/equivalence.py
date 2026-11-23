"""Rust vs Python equivalence: feed the same synthetic websocket/REST inputs to the Python collector
modules and to the Rust Core (bn-replay) and diff every published message (subject, Nats-Msg-Id,
pseq and the envelope bytes). Also checks the float formatting against Python repr on random doubles.

    cargo build --release      (in rust/bn-collector)
    venv/bin/python rust/bn-collector/tools/equivalence.py [--steps 20000]

Exit status 0 only if everything is identical. The only normalisation: the exception text inside
"bad message JSONDecodeError(...): <raw>" collector_event details (Python and serde_json word
their parse errors differently); the raw message part is still compared.
"""
import argparse
import json
import os
import random
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.dirname(HERE)
ROOT = os.path.abspath(os.path.join(CRATE, "..", ".."))
REPLAY = os.path.join(CRATE, "target", "release", "bn-replay")
PY = sys.executable


def norm(line):
    """Forgive only the JSON decoder wording inside a bad-message event detail
    ("bad message JSONDecodeError(<wording>): <raw>"); KeyError details and the raw part must match."""
    d = json.loads(line)
    env = json.loads(d["data"])
    p = env["payload"]
    det = p.get("detail", "") if env["type"] == "binance.collector_event" else ""
    if det.startswith("bad message JSONDecodeError("):
        p["detail"] = "bad message JSONDecodeError(<wording>): " + det.split("): ", 1)[1]
        d["data"] = env
    return d


def compare(py_lines, rs_lines):
    diffs = []
    if len(py_lines) != len(rs_lines):
        diffs.append(f"count differs: python {len(py_lines)} rust {len(rs_lines)}")
    exact = 0
    for i, (a, b) in enumerate(zip(py_lines, rs_lines)):
        if a == b:
            exact += 1
            continue
        na, nb = norm(a), norm(b)
        if na == nb:
            continue
        diffs.append(f"line {i}:\n  python {a.strip()[:600]}\n  rust   {b.strip()[:600]}")
        if len(diffs) > 10:
            break
    return exact, diffs


def run_case(name, gen_args):
    with tempfile.TemporaryDirectory() as tmp:
        ops = os.path.join(tmp, "ops.jsonl")
        with open(ops, "w") as f:
            subprocess.run([PY, os.path.join(HERE, "gen_fixture.py")] + gen_args, stdout=f, check=True)
        with open(ops) as f:
            n_ops = sum(1 for _ in f) - 1
        py = subprocess.run([PY, os.path.join(HERE, "py_replay.py"), ops], capture_output=True, text=True, check=True).stdout
        with open(ops) as f:
            rs = subprocess.run([REPLAY, "replay"], stdin=f, capture_output=True, text=True, check=True).stdout
    py_lines, rs_lines = py.splitlines(), rs.splitlines()
    exact, diffs = compare(py_lines, rs_lines)
    kinds = {}
    for line in py_lines:
        t = json.loads(json.loads(line)["data"])
        k = t["type"] + ("/" + t["payload"]["kind"] if t["type"].endswith("collector_event") else "")
        kinds[k] = kinds.get(k, 0) + 1
    ok = not diffs
    print(json.dumps({"case": name, "ops": n_ops, "published_python": len(py_lines), "published_rust": len(rs_lines),
                      "byte_identical": exact, "identical_after_normalisation": len(py_lines) - exact if ok else None,
                      "ok": ok, "by_type": dict(sorted(kinds.items()))}))
    for d in diffs:
        print(d)
    return ok


def float_check(n):
    r = random.Random(7)
    vals = []
    for _ in range(n):
        c = r.random()
        if c < 0.3:
            x = struct.unpack("<d", struct.pack("<Q", r.getrandbits(64)))[0]
        elif c < 0.6:
            x = float(f"{r.uniform(0, 100000):.{r.randint(0, 8)}f}")
        elif c < 0.8:
            x = r.uniform(-1, 1) * 10 ** r.randint(-30, 30)
        else:
            x = float(r.choice(["1e16", "1e15", "9999999999999998", "0.0001", "0.00001", "1e-05", "123456789012345678", "5e-324", "1.7976931348623157e308", "-0.0", "2.485e-05", "0.1", "0.30000000000000004"]))
        if x != x or x in (float("inf"), float("-inf")):
            continue
        vals.append(x)
    bits = "\n".join(struct.pack("<d", v)[::-1].hex() for v in vals) + "\n"
    out = subprocess.run([REPLAY, "floats"], input=bits, capture_output=True, text=True, check=True).stdout.splitlines()
    bad = [(v, repr(v), o) for v, o in zip(vals, out) if repr(v) != o]
    print(json.dumps({"case": "float repr", "values": len(vals), "mismatches": len(bad), "examples": bad[:5]}))
    return not bad and len(out) == len(vals)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=20000)
    a = ap.parse_args()
    if not os.path.exists(REPLAY):
        sys.exit(f"build first: (cd {CRATE} && cargo build --release)")
    s = str(a.steps)
    ok = all([
        run_case("XAUUSDT levels=5", ["--seed", "1", "--steps", s, "--symbols", "XAUUSDT", "--levels", "5"]),
        run_case("BTCUSDT,ETHUSDT levels=3", ["--seed", "2", "--steps", s, "--symbols", "BTCUSDT,ETHUSDT", "--levels", "3"]),
        run_case("SOLUSDT levels=1", ["--seed", "3", "--steps", s, "--symbols", "SOLUSDT", "--levels", "1"]),
        float_check(300000),
    ])
    print("EQUIVALENT" if ok else "DIFFERENT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

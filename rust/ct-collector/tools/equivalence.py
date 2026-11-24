"""Rust vs Python equivalence: feed the same synthetic cTrader frames (tools/gen_fixture.py) to the Python
collector modules (tools/py_replay.py) and to the Rust Session + Core (ct-replay) and diff every output line:
requests sent (payload bytes), fatal / token-error reasons, and every bus message (stream, subject,
Nats-Msg-Id, pseq and the envelope bytes). Also checks the int true division against Python on random
big operands.

    (cd rust/ct-collector && cargo build --release)
    venv/bin/python rust/ct-collector/tools/equivalence.py [--steps 20000]

Exit status 0 only if everything is identical. No normalisation is applied, except for undecodable OUTER
frames (kind "disconnect"), where only the kind is compared (both sides drop the connection: exit 1).
"""
import argparse
import json
import os
import random
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CRATE = os.path.dirname(HERE)
REPLAY = os.path.join(CRATE, "target", "release", "ct-replay")
PY = sys.executable
VERBOSE = "-v" in sys.argv


def norm(line):
    d = json.loads(line)
    if d.get("kind") == "disconnect":
        d["reason"] = "<wording>"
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
        if norm(a) == norm(b):
            continue
        diffs.append(f"line {i}:\n  python {a.strip()[:700]}\n  rust   {b.strip()[:700]}")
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
        d = json.loads(line)
        k = d.get("kind") or d["stream"]
        if k == "send":
            k += ":" + d["name"]
        kinds[k] = kinds.get(k, 0) + 1
    ok = not diffs
    print(json.dumps({"case": name, "ops": n_ops, "lines_python": len(py_lines), "lines_rust": len(rs_lines),
                      "byte_identical": exact, "ok": ok, "by_kind": dict(sorted(kinds.items()))}))
    for d in diffs:
        print(d)
    return ok


def div_check(n):
    r = random.Random(11)
    pairs = []
    for _ in range(n):
        c = r.random()
        if c < 0.3:
            a, b = r.randrange(-2**100, 2**100), r.randrange(1, 2**70)
        elif c < 0.6:
            a, b = r.randrange(0, 2**53), r.randrange(1, 2**53)
        elif c < 0.8:
            a, b = r.randrange(-2**120, 2**120), r.randrange(1, 2**120)
        else:
            b = r.randrange(1, 2**64)
            a = b * r.randrange(1, 2**40) + r.choice([0, 1, -1, b // 2, b // 2 + 1])
        if r.random() < 0.3:
            b = -b
        if b == 0:
            continue
        pairs.append((a, b))
    text = "".join(f"{a} {b}\n" for a, b in pairs)
    out = subprocess.run([REPLAY, "divs"], input=text, capture_output=True, text=True, check=True).stdout.splitlines()
    bad = [(a, b, repr(a / b), o) for (a, b), o in zip(pairs, out) if repr(a / b) != o]
    print(json.dumps({"case": "int true division", "pairs": len(pairs), "mismatches": len(bad), "examples": bad[:5]}))
    return not bad and len(out) == len(pairs)


TOKEN_PY = """
import json, sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import logging; logging.disable(logging.CRITICAL)
import token_source as T
try:
    t = T.load_access_token(int(sys.argv[2]), sys.argv[3], now=lambda: float(sys.argv[4]), lock_wait_s=0.3)
    print(json.dumps({"source": t.source, "fp": t.fingerprint, "expires": repr(t.expires_at)}, separators=(",", ":")))
except T.TokenSourceError as e:
    print(json.dumps({"err": str(e)}, separators=(",", ":")))
"""


def token_check():
    """token_source.load_access_token (Python) vs token.rs on the same store files and env (fake tokens)."""
    import fcntl
    acc = 48449283
    store = lambda **kw: json.dumps(dict({"accessToken": "fake-store-token", "refreshToken": "never-used",
                                          "expiresIn": 2628000, "obtained_at_epoch": 1795000000.5,
                                          "account_id": acc, "is_live": False}, **kw))
    cases = {
        "store": store(), "store account as string": store(account_id=str(acc)),
        "store expires as strings": store(expiresIn="2628000", obtained_at_epoch=" 1795000000 "),
        "store no expiry": store(expiresIn=None), "store bool expiry": store(expiresIn=True),
        "store float account": store(account_id=float(acc)), "wrong account": store(account_id=1),
        "no account": json.dumps({"accessToken": "x"}), "blank token": store(accessToken="  "),
        "token not str": store(accessToken=5), "not json": "{nope", "not object": "[1, 2]",
        "padded token": store(accessToken="  fake-padded \n"), "is_live mismatch": store(is_live=True),
        "missing file (env fallback)": None, "missing file, no env": None,
    }
    base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "access_token": "fake-env-token",
                "obtained_at_epoch": "1795000000", "access_token_expires_in": "3600"}
    env_cases = [("TOKEN_SOURCE=env", {"TOKEN_SOURCE": "env"}), ("TOKEN_SOURCE bad", {"TOKEN_SOURCE": "x"}),
                 ("relative TOKEN_DIR", {"TOKEN_DIR": "rel/dir"})]
    collector = os.path.abspath(os.path.join(CRATE, "..", "..", "ctrader_collector", "collector"))
    ok, n = True, 0
    with tempfile.TemporaryDirectory() as tmp:
        runs = []
        for name, body in cases.items():
            d = os.path.join(tmp, str(len(runs)))
            os.makedirs(os.path.join(d, "accounts"))
            if body is not None:
                with open(os.path.join(d, "accounts", f"{acc}.json"), "w") as f:
                    f.write(body)
            env = dict(base_env, TOKEN_DIR=d)
            if name == "missing file, no env":
                env.pop("access_token")
            runs.append((name, env, None))
        for name, extra in env_cases:
            runs.append((name, dict(dict(base_env, TOKEN_DIR=os.path.join(tmp, "0")), **extra), None))
        # a writer holding the exclusive lock: both give up after the wait
        d = os.path.join(tmp, "locked")
        os.makedirs(os.path.join(d, "accounts"))
        with open(os.path.join(d, "accounts", f"{acc}.json"), "w") as f:
            f.write(store())
        lockf = open(os.path.join(d, "accounts", f"{acc}.json.lock"), "w")
        fcntl.flock(lockf, fcntl.LOCK_EX)
        runs.append(("locked by a writer", dict(base_env, TOKEN_DIR=d), lockf))
        for name, env, _ in runs:
            args = [str(acc), "demo", "1797000000.0"]
            py = subprocess.run([PY, "-c", TOKEN_PY, collector] + args, env=env, capture_output=True, text=True).stdout.strip()
            rs = subprocess.run([REPLAY, "token"] + args, env=env, capture_output=True, text=True).stdout.strip()
            n += 1
            if not py or not rs:
                ok = False
                print(f"token case {name!r}: empty output (python {py!r}, rust {rs!r})")
            elif VERBOSE:
                print(f"  token {name}: {rs}")
            if py != rs:
                ok = False
                print(f"token case {name!r}:\n  python {py}\n  rust   {rs}")
        lockf.close()
    print(json.dumps({"case": "token source", "cases": n, "ok": ok}))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=20000)
    ap.add_argument("-v", action="store_true", help="print every token case")
    a = ap.parse_args()
    if not os.path.exists(REPLAY):
        sys.exit(f"build first: (cd {CRATE} && cargo build --release)")
    s = str(a.steps)
    ok = all([
        run_case("XAUUSD,EURUSD", ["--seed", "1", "--steps", s, "--symbols", "XAUUSD,EURUSD"]),
        run_case("XAUUSD", ["--seed", "2", "--steps", s, "--symbols", "XAUUSD"]),
        run_case("BTCUSD,US500,XAUUSD", ["--seed", "3", "--steps", s, "--symbols", "BTCUSD,US500,XAUUSD"]),
        run_case("missing symbol", ["--seed", "4", "--steps", "300", "--symbols", "XAUUSD,EURUSD", "--missing-symbol"]),
        div_check(200000),
        token_check(),
    ])
    print("EQUIVALENT" if ok else "DIFFERENT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

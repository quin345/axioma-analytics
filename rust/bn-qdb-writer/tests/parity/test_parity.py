"""Live Python/Rust parity: the dataplane qdb-writer code (imported) against the bn-qdb-writer binary.

    venv/bin/python -m pytest rust/bn-qdb-writer/tests/parity -q      (after cargo build --release)

BN_QDB_WRITER_BIN overrides the binary path. Skipped when the binary is not built.
"""
import json
import os
import random
import struct
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pyref  # noqa: E402

CRATE = os.path.abspath(os.path.join(HERE, "..", ".."))
BIN = os.environ.get("BN_QDB_WRITER_BIN", os.path.join(CRATE, "target", "release", "bn-qdb-writer"))
FIX = os.path.join(CRATE, "tests", "fixtures")

pytestmark = pytest.mark.skipif(not os.path.exists(BIN), reason="bn-qdb-writer not built (cargo build --release)")


def cases_text(raws):
    return "".join(json.dumps(r.decode("utf-8", "surrogatepass")) + "\n" for r in raws)


def rust(args, stdin, env=None):
    e = {k: v for k, v in os.environ.items() if k not in ("TABLE_PREFIX", "TABLE_SUFFIX", "QDB_SKIP", "WRITE_CTRADER",
                                                          "BN_STREAM", "BN_DURABLE")}
    e.update(env or {})
    return subprocess.run([BIN] + args, input=stdin.encode(), capture_output=True, env=e, check=True).stdout.decode()


def python_dump(raws, env):
    cfg = pyref.load_config(dict(env, PROBE_INTERVAL_S="0"))
    return "".join(line + "\n" for raw in raws for line in pyref.dump_one(raw, cfg))


def python_batch(raws, env):
    cfg = pyref.load_config(dict(env, PROBE_INTERVAL_S="0"))
    return "".join("--- %s %d\n%s" % b for b in pyref.batch_bodies(raws, cfg))


def norm(text):
    out = []
    for line in text.splitlines():
        for k in ("REJECT", "BAD"):
            if line.startswith(k + "\t"):
                line = k
        out.append(line)
    return out


ENVS = [{}, {"TABLE_PREFIX": "zz_", "TABLE_SUFFIX": "_v2"},
        {"QDB_SKIP": "BTCUSDT:bn_book_ticker, ethusdt:bn_book_l5, XAUUSDT:bn_depth_update"}]


@pytest.mark.parametrize("env", ENVS, ids=["plain", "prefix-suffix", "qdb-skip"])
def test_rows_and_request_bodies_match_python(env):
    raws = pyref.cases()
    text = cases_text(raws)
    now = ["--now-us", str(pyref.NOW_US)]
    want, got = norm(python_dump(raws, env)), norm(rust(["dump"] + now, text, env))
    assert len(got) == len(want)
    diffs = [(i, a, b) for i, (a, b) in enumerate(zip(got, want)) if a != b]
    assert not diffs, diffs[:3]
    assert rust(["batch-dump"] + now, text, env) == python_batch(raws, env)


def test_reject_reasons_match_except_json_parser_messages():
    raws = pyref.cases()
    cfg = pyref.env_config()
    want = [lines[0] for lines in (pyref.dump_one(r, cfg) for r in raws) if lines[0].startswith("REJECT")]
    got = [l for l in rust(["dump", "--now-us", str(pyref.NOW_US)], cases_text(raws)).splitlines() if l.startswith("REJECT")]
    assert len(got) == len(want) > 20
    differ = [(a, b) for a, b in zip(got, want) if a != b]
    assert all(a.startswith("REJECT\tnot JSON") and b.startswith("REJECT\tnot JSON") for a, b in differ), differ


def test_committed_fixtures_are_current():
    """tests/fixtures (used by cargo test) still match what the Python writer produces today."""
    with open(os.path.join(FIX, "parity_cases.jsonl")) as f:
        raws = pyref.read_cases(f)
    assert raws == pyref.cases()
    with open(os.path.join(FIX, "parity_expected.txt")) as f:
        assert f.read() == python_dump(raws, {})
    with open(os.path.join(FIX, "parity_batch_expected.txt")) as f:
        assert f.read() == python_batch(raws, {})


def test_ddl_matches_python():
    for env in ENVS[:2]:
        got = dict(map(tuple, json.loads(rust(["ddl"], "", env))))
        want = dict(pyref.load_config.__globals__["ddl_statements"](pyref.load_config(env)))
        assert len(got) == 12 and all(want[k] == v for k, v in got.items())


# -- bn-collector-only types (binance.forceorder, binance.trading_session, binance.book_l20) -------------
@pytest.mark.parametrize("env", ENVS, ids=["plain", "prefix-suffix", "qdb-skip"])
def test_extra_rows_and_request_bodies_match_python(env):
    raws = pyref.x_cases()
    text = cases_text(raws)
    now = ["--now-us", str(pyref.NOW_US)]
    want, got = norm(python_dump(raws, env)), norm(rust(["dump"] + now, text, env))
    assert len(got) == len(want)
    diffs = [(i, a, b) for i, (a, b) in enumerate(zip(got, want)) if a != b]
    assert not diffs, diffs[:3]
    assert rust(["batch-dump"] + now, text, env) == python_batch(raws, env)


def test_extra_committed_fixtures_are_current():
    with open(os.path.join(FIX, "extra_parity_cases.jsonl")) as f:
        raws = pyref.read_cases(f)
    assert raws == pyref.x_cases()
    with open(os.path.join(FIX, "extra_parity_expected.txt")) as f:
        assert f.read() == python_dump(raws, {})
    with open(os.path.join(FIX, "extra_parity_batch_expected.txt")) as f:
        assert f.read() == python_batch(raws, {})


def test_float_repr_matches_python_repr():
    rng = random.Random(5)
    bits, want = [], []
    while len(bits) < 200_000:
        b = rng.getrandbits(64) if rng.random() < 0.5 else struct.unpack("<Q", struct.pack("<d", round(rng.uniform(0, 1e5), rng.randint(0, 9))))[0]
        f = struct.unpack("<d", struct.pack("<Q", b))[0]
        if f != f or abs(f) == float("inf"):
            continue
        bits.append("%016x" % b)
        want.append(repr(f))
    got = rust(["float-repr"], "\n".join(bits) + "\n").splitlines()
    assert got == want


# -- cTrader (WRITE_CTRADER=1: ct_depth / ct_spot) ----------------------------------------------------------
CT_ENVS = [{"WRITE_CTRADER": "1"}, {"WRITE_CTRADER": "1", "TABLE_PREFIX": "zz_", "TABLE_SUFFIX": "_v2"},
           {"WRITE_CTRADER": "1", "BN_STREAM": "MD_CTRADER"}]


def blocks(text):
    """--- table n blocks of a batch dump, in request order."""
    out = []
    for line in text.splitlines(keepends=True):
        if line.startswith("--- "):
            out.append([line, ""])
        else:
            out[-1][1] += line
    return [tuple(b) for b in out]


@pytest.mark.parametrize("env", CT_ENVS, ids=["plain", "prefix-suffix", "md-ctrader"])
def test_ct_rows_and_request_bodies_match_python(env):
    raws = pyref.ct_cases()
    text = cases_text(raws)
    now = ["--now-us", str(pyref.NOW_US)]
    want, got = norm(python_dump(raws, env)), norm(rust(["dump"] + now, text, env))
    assert len(got) == len(want)
    diffs = [(i, a, b) for i, (a, b) in enumerate(zip(got, want)) if a != b]
    assert not diffs, diffs[:3]
    assert sum(1 for l in want if l.split(",")[0].endswith(("ct_depth", "ct_spot"))) > 2500
    # per table byte-identical; the order of the tables inside one batch may differ (README, known differences)
    gb, wb = blocks(rust(["batch-dump"] + now, text, env)), blocks(python_batch(raws, env))
    assert sorted(gb) == sorted(wb) and gb[:2] == wb[:2]


def test_ct_switch_off_is_the_old_behaviour():
    raws = pyref.ct_cases()
    got = rust(["dump", "--now-us", str(pyref.NOW_US)], cases_text(raws)).splitlines()
    want = python_dump(raws, {}).splitlines()
    assert not any(l.startswith("ct_") for l in got)
    assert sum(1 for l in got if l == "UNSUPPORTED") > 2500
    assert len(want) > len(got)


def test_ct_committed_fixtures_are_current():
    with open(os.path.join(FIX, "ct_parity_cases.jsonl")) as f:
        raws = pyref.read_cases(f)
    assert raws == pyref.ct_cases()
    with open(os.path.join(FIX, "ct_parity_expected.txt")) as f:
        assert f.read() == python_dump(raws, {})
    with open(os.path.join(FIX, "ct_parity_batch_expected.txt")) as f:
        assert f.read() == python_batch(raws, {})


def test_ct_ddl_matches_python():
    """WRITE_CTRADER=1: the eleven statements of qdb_writer.ddl_statements, in its order."""
    for env in CT_ENVS[:2]:
        got = [tuple(x) for x in json.loads(rust(["ddl"], "", env))]
        want = pyref.load_config.__globals__["ddl_statements"](pyref.load_config(env))
        assert got == [tuple(x) for x in want] and len(got) == 14

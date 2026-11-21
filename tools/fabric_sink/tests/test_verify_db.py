import datetime as dt

import pytest

from tools.fabric_sink import db
from tools.fabric_sink.model import DayStat
from tools.fabric_sink.verify import compare, format_results

T = dt.datetime(2026, 1, 1)


def st(n=3, total=10.0, a=T, b=T):
    return DayStat(n, a, b, total)


def test_compare_ok_and_float_tolerance():
    r = compare({(dt.date(2026, 1, 1),): st(total=1e9)}, {(dt.date(2026, 1, 1),): st(total=1e9 * (1 + 1e-12))}, "t")
    assert r.ok and r.src_rows == r.tgt_rows == 3


def test_compare_detects_every_kind_of_mismatch():
    k = (dt.date(2026, 1, 1),)
    assert any("count" in p for p in compare({k: st(3)}, {k: st(4)}, "t").problems)
    assert any("min/max" in p for p in compare({k: st()}, {k: st(b=T + dt.timedelta(microseconds=1))}, "t").problems)
    assert any("sum" in p for p in compare({k: st(total=10.0)}, {k: st(total=10.1)}, "t").problems)
    assert any("missing in target" in p for p in compare({k: st()}, {}, "t").problems)
    assert any("only in target" in p for p in compare({}, {k: st()}, "t").problems)


def test_format_marks_mismatch():
    ok = compare({(1,): st()}, {(1,): st()}, "a.b")
    bad = compare({(1,): st(3)}, {(1,): st(2)}, "a.c")
    out = format_results([ok, bad])
    assert "OK" in out and "MISMATCH (1)" in out and "TOTAL" in out


def test_transient_classification():
    assert db.is_transient(RuntimeError("Error 40501: The service is currently busy"))
    assert db.is_transient(RuntimeError("[08S01] Communication link failure"))
    assert db.is_transient(RuntimeError("Error 49918 cannot process request"))
    assert not db.is_transient(RuntimeError("Invalid column name 'x'"))
    assert not db.is_transient(RuntimeError("String or binary data would be truncated"))


def test_retry_backoff_then_success_and_nontransient_raises():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("Error 40613 database unavailable")
        return "ok"
    assert db.retry(flaky, sleep=sleeps.append, log=lambda *_: None) == "ok"
    assert len(sleeps) == 2 and sleeps[1] >= sleeps[0] * 0.5
    with pytest.raises(RuntimeError):
        db.retry(lambda: (_ for _ in ()).throw(RuntimeError("syntax error")), sleep=sleeps.append, log=lambda *_: None)
    n = []
    with pytest.raises(RuntimeError):
        db.retry(lambda: n.append(1) or (_ for _ in ()).throw(RuntimeError("40501 busy")), attempts=3,
                 sleep=lambda s: None, log=lambda *_: None)
    assert len(n) == 4                                   # 1 try + 3 retries


def test_backoff_grows_and_caps():
    d = list(db.backoff_delays(8, base=2, cap=30, jitter=False))
    assert d == [2, 4, 8, 16, 30, 30, 30, 30]

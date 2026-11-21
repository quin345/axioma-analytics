"""Gate checker logic against a fake QuestDB (SQL answered by pattern)."""
import argparse
import re
from datetime import datetime, timezone

from .. import check_p3 as c


class FakeDb:
    def __init__(self, v1, v2, lat=(10.0, 20.0), gaps=0, only=(0, 0)):
        self.v1, self.v2, self.lat, self.gaps, self.only = v1, v2, lat, gaps, only
        self.sqls = []

    def exists(self, t):
        return True

    def q(self, sql):
        self.sqls.append(sql)
        if "SAMPLE BY 1m" in sql:
            d = self.v2 if "_v2" in sql else self.v1
            return [[m, n] for m, n in d.items()]
        if "EXCEPT" in sql and sql.startswith("SELECT count()"):
            return [[self.only[0] if "FROM bn_book_ticker WHERE" in sql.split("EXCEPT")[0] else self.only[1]]]
        if "EXCEPT" in sql:
            return [["2026-11-21T11:00:00.000000Z", "XAUUSDT", 1]]
        if "latency_us" in sql:
            return [[x * 1000] for x in self.lat * 60]
        if "dp_gap" in sql:
            return [[self.gaps]] if sql.startswith("SELECT count()") else []
        if "kind = 'start'" in sql:
            return []
        raise AssertionError(sql)


def cfg(**kw):
    d = dict(hours=1, since=None, suffix="_v2", prefix="", v1_prefix="", v1_suffix="", margin_s=0, chunk_min=30,
             p99_ms=500, min_samples=100, checks=["counts", "keys", "visibility", "gaps"],
             require_restarts=False, skip_tables=[])
    d.update(kw)
    return argparse.Namespace(**d)


NOW = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)


def test_skip_excludes_symbol_on_both_sides_and_keeps_other_symbols():
    m = {"2026-11-21T11:00:00.000000Z": 5}
    skip = c.parse_skip("BTCUSDT:bn_agg_trade")
    db = FakeDb(m, dict(m))
    r = c.run_checks(cfg(skip=skip), db, now=NOW, out=lambda *_: None)
    assert r["ok"] and r["skip"] == ["BTCUSDT:bn_agg_trade"]
    for s in db.sqls:
        if "bn_agg_trade" in s and ("SAMPLE BY" in s or "EXCEPT" in s):
            assert "AND symbol NOT IN ('BTCUSDT')" in s, s
        elif ("SAMPLE BY" in s or "EXCEPT" in s):
            assert "symbol NOT IN" not in s, s
    # an EXCEPT query per side carries the filter on both FROMs
    exc = [s for s in db.sqls if "EXCEPT" in s and "bn_agg_trade" in s]
    assert exc and all(s.count("symbol NOT IN") == 2 for s in exc)
    db = FakeDb(m, dict(m))
    c.run_checks(cfg(), db, now=NOW, out=lambda *_: None)
    assert not any("symbol NOT IN" in s for s in db.sqls)


def test_skip_argument_and_env_default(monkeypatch):
    assert c.parse_skip("") == frozenset()
    monkeypatch.setenv("QDB_SKIP", "BTCUSDT:bn_agg_trade")
    seen = {}
    monkeypatch.setattr(c, "run_checks", lambda cf, out=None: seen.update(skip=cf.skip) or {"ok": True})
    assert c.main([]) == 0 and seen["skip"] == {("BTCUSDT", "bn_agg_trade")}
    assert c.main(["--skip", "XAUUSDT:bn_mark_price"]) == 0 and seen["skip"] == {("XAUUSDT", "bn_mark_price")}
    assert c.main(["--skip", ""]) == 0 and seen["skip"] == frozenset()


def test_tables_absent_on_both_sides_are_left_out_and_one_sided_is_an_error():
    m = {"2026-11-21T11:00:00.000000Z": 5}

    class Db(FakeDb):
        def exists(self, t):
            return "bn_book_l5" not in t        # the new table does not exist yet on either side

    db = Db(m, dict(m))
    lines = []
    r = c.run_checks(cfg(), db, now=NOW, out=lines.append)
    assert r["ok"] and "bn_book_l5" not in r["tables"] and "bn_agg_trade" in r["tables"]
    assert any("absent on both sides): bn_book_l5" in x for x in lines)
    assert not any(t in " ".join(db.sqls) for t in ("bn_depth_update", "bn_book_l2"))

    class OneSided(FakeDb):
        def exists(self, t):
            return not (t == "bn_book_l5_v2")

    import pytest
    with pytest.raises(RuntimeError, match="bn_book_l5_v2"):
        c.run_checks(cfg(), OneSided(m, dict(m)), now=NOW, out=lambda *_: None)


def test_equal_tables_pass():
    m = {"2026-11-21T11:00:00.000000Z": 5, "2026-11-21T11:01:00.000000Z": 7}
    r = c.run_checks(cfg(), FakeDb(m, dict(m)), now=NOW, out=lambda *_: None)
    assert r["ok"] and r["checks"] == {"counts": True, "keys": True, "visibility": True, "gaps": True}
    assert r["visibility"]["p99_ms"] == 20.0 and r["window"][0] == "2026-11-21T11:00:00.000000Z"


def test_count_mismatch_key_mismatch_slow_visibility_and_gaps_fail():
    m1 = {"2026-11-21T11:00:00.000000Z": 5, "2026-11-21T11:01:00.000000Z": 7}
    m2 = {"2026-11-21T11:00:00.000000Z": 5, "2026-11-21T11:01:00.000000Z": 6}
    r = c.run_checks(cfg(), FakeDb(m1, m2), now=NOW, out=lambda *_: None)
    assert r["checks"]["counts"] is False and not r["ok"]
    r = c.run_checks(cfg(), FakeDb(m1, dict(m1), only=(1, 0)), now=NOW, out=lambda *_: None)
    assert r["checks"]["keys"] is False
    r = c.run_checks(cfg(), FakeDb(m1, dict(m1), lat=(10.0, 900.0)), now=NOW, out=lambda *_: None)
    assert r["checks"]["visibility"] is False
    r = c.run_checks(cfg(), FakeDb(m1, dict(m1), lat=(10.0, 11.0)), now=NOW, out=lambda *_: None)
    assert r["checks"]["visibility"] is True
    r = c.run_checks(cfg(min_samples=1000), FakeDb(m1, dict(m1)), now=NOW, out=lambda *_: None)
    assert r["checks"]["visibility"] is False            # too few probes to say anything
    r = c.run_checks(cfg(), FakeDb(m1, dict(m1), gaps=2), now=NOW, out=lambda *_: None)
    assert r["checks"]["gaps"] is False


def test_main_exit_codes(monkeypatch):
    m = {"2026-11-21T11:00:00.000000Z": 5}
    monkeypatch.setattr(c, "Qdb", lambda *_a, **_k: FakeDb(m, dict(m)))
    assert c.main(["--hours", "1", "--checks", "counts"]) == 0
    monkeypatch.setattr(c, "Qdb", lambda *_a, **_k: FakeDb(m, {}))
    assert c.main(["--hours", "1", "--checks", "counts"]) == 1
    monkeypatch.setattr(c, "Qdb", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("down")))
    assert c.main(["--hours", "1"]) == 2


def test_percentile():
    assert c.percentile([], 0.5) is None
    assert c.percentile(list(range(100)), 0.99) == 99
    assert c.percentile([1, 2, 3], 0.5) == 2

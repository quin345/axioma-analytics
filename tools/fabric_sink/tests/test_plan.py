"""Chunk planning: day slices, hourly slices for the partial last day / oversized days, month slices."""
import datetime as dt

from tools.fabric_sink import sources
from tools.fabric_sink.model import Slice, parse_ts
from tools.fabric_sink.sources import QuestSource

from .fakes import FakeQuest

COLS = [("ts", "TIMESTAMP"), ("sym", "SYMBOL"), ("price", "DOUBLE")]


def src(counts, gran="day"):
    return QuestSource(FakeQuest(COLS, counts), "t", "market", gran)


def test_full_days_and_partial_last_day_hourly():
    c = {"day": [("2026-11-18T00:00:00.000000Z", 10), ("2026-11-19T00:00:00.000000Z", 20),
                 ("2026-11-20T00:00:00.000000Z", 30)],
         "hour": [("2026-11-20T00:00:00.000000Z", 12), ("2026-11-20T01:00:00.000000Z", 18)]}
    sl = src(c).plan(parse_ts("2026-11-20T02:00:00Z"))
    assert [(s.lo, s.hi, s.rows_source) for s in sl] == [
        (dt.datetime(2026, 11, 18), dt.datetime(2026, 11, 19), 10),
        (dt.datetime(2026, 11, 19), dt.datetime(2026, 11, 20), 20),
        (dt.datetime(2026, 11, 20, 0), dt.datetime(2026, 11, 20, 1), 12),
        (dt.datetime(2026, 11, 20, 1), dt.datetime(2026, 11, 20, 2), 18)]


def test_oversized_full_day_split_hourly(monkeypatch):
    monkeypatch.setattr(sources, "MAX_SLICE_ROWS", 100)
    c = {"day": [("2026-11-10T00:00:00.000000Z", 250)],
         "hour": [(f"2026-11-10T{h:02d}:00:00.000000Z", 10) for h in range(24)]}
    sl = src(c).plan(parse_ts("2026-11-12"))
    assert len(sl) == 24 and sl[0].lo == dt.datetime(2026, 11, 10) and sl[-1].hi == dt.datetime(2026, 11, 11)
    assert sum(s.rows_source for s in sl) == 240


def test_until_mid_hour_clamps_last_slice():
    c = {"day": [("2026-11-20T00:00:00.000000Z", 5)], "hour": [("2026-11-20T01:00:00.000000Z", 5)]}
    sl = src(c).plan(parse_ts("2026-11-20T01:30:00Z"))
    assert sl[0].hi == dt.datetime(2026, 11, 20, 1, 30)


def test_month_slices_include_1970_and_clamp_to_until():
    c = {"month": [("1970-01-01T00:00:00.000000Z", 1), ("2026-11-01T00:00:00.000000Z", 9)]}
    sl = src(c, "month").plan(parse_ts("2026-11-21T03:00:00Z"))
    assert [(s.lo, s.hi) for s in sl] == [(dt.datetime(1970, 1, 1), dt.datetime(1970, 2, 1)),
                                          (dt.datetime(2026, 11, 1), dt.datetime(2026, 11, 21, 3))]


def test_slice_key_changes_with_bounds_and_filters():
    a = Slice("market.t", dt.datetime(2026, 1, 1), dt.datetime(2026, 1, 2))
    b = Slice("market.t", dt.datetime(2026, 1, 1), dt.datetime(2026, 1, 1, 12))
    c = Slice("archive.k", dt.datetime(2026, 1, 1), dt.datetime(2026, 1, 2), (("symbol", "X"), ("kind", "mark")))
    assert len({a.key, b.key, c.key}) == 3 and "symbol=X,kind=mark" in c.key
    assert Slice("t", None, None).key == "-|-|"

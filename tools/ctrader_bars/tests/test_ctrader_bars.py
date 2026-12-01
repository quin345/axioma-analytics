"""Offline tests for tools/ctrader_bars: paging, decode, closed-bar rule, Fabric key conversions, collector walk.
No broker and no Fabric connection: the store and session are fakes."""
import datetime as dt
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from twisted.internet import defer  # noqa: E402

from tools.ctrader_bars.collector import fetch_range  # noqa: E402
from tools.ctrader_bars.decode import Bar, decode_bar  # noqa: E402
from tools.ctrader_bars.fabric_store import dt_to_ms, is_closed, ms_to_dt  # noqa: E402
from tools.ctrader_bars.paging import CAP_BARS, FLOOR_MS, PERIOD_MS, next_hi  # noqa: E402
from tools.ctrader_backfill.guard import ALLOWED, ForbiddenMessage, check_sendable  # noqa: E402

MIN = 60_000


class PagingTests(unittest.TestCase):
    def test_next_hi_steps_below_oldest(self):
        self.assertEqual(next_hi(oldest_open_ms=10 * MIN, hi_ms=100 * MIN, lo_ms=0), 10 * MIN - 1)

    def test_next_hi_stops_below_lower_bound(self):
        self.assertIsNone(next_hi(oldest_open_ms=5 * MIN, hi_ms=100 * MIN, lo_ms=5 * MIN))

    def test_next_hi_requires_progress(self):
        self.assertIsNone(next_hi(oldest_open_ms=101 * MIN, hi_ms=100 * MIN, lo_ms=0))

    def test_next_hi_none_page(self):
        self.assertIsNone(next_hi(None, 100 * MIN, 0))

    def test_cap_floor_and_periods(self):
        self.assertEqual(CAP_BARS, 14000)
        self.assertLess(FLOOR_MS, 1_700_000_000_000)
        self.assertEqual(set(PERIOD_MS), {"M1", "M2", "M3", "M4", "M5", "M10", "M15", "M30", "H1", "H4",
                                          "H12", "D1", "W1", "MN1"})


class DecodeTests(unittest.TestCase):
    def test_prices_are_raw_over_1e5(self):
        # XAUUSD.pro near 3,636.16: wire value 363_616_000 (x1e5), digits 2 does not change the scale
        tb = SimpleNamespace(low=363_616_000, deltaOpen=2_000, deltaClose=-3_000, deltaHigh=5_000, volume=77,
                             utcTimestampInMinutes=28_000_000)
        b = decode_bar(tb)
        self.assertEqual(b.open_ms, 28_000_000 * MIN)
        self.assertAlmostEqual(b.low, 3636.16)
        self.assertAlmostEqual(b.open, 3636.18)
        self.assertAlmostEqual(b.close, 3636.13)
        self.assertAlmostEqual(b.high, 3636.21)
        self.assertEqual(b.volume, 77)

    def test_rejects_non_positive_low(self):
        with self.assertRaises(ValueError):
            decode_bar(SimpleNamespace(low=0, deltaOpen=0, deltaClose=0, deltaHigh=0, volume=0,
                                       utcTimestampInMinutes=0))


class FabricKeyTests(unittest.TestCase):
    def test_ms_roundtrip(self):
        ms = 1_796_135_340_123
        self.assertEqual(dt_to_ms(ms_to_dt(ms)), ms)
        self.assertEqual(ms_to_dt(0), dt.datetime(1970, 1, 1))

    def test_closed_rule(self):
        self.assertTrue(is_closed(0, MIN, MIN))          # bar [0, 1m) is closed at exactly 1m
        self.assertFalse(is_closed(0, MIN, MIN - 1))     # still forming one ms earlier
        self.assertFalse(is_closed(5 * MIN, MIN, 5 * MIN))


class FakeStore:
    def __init__(self):
        self.written = []

    def write_page(self, period, bars):
        self.written.extend((period, b.open_ms) for b in bars)


class FakeSession:
    """Serves a list of bar open times, newest-first within [from, to], capped like the broker."""

    def __init__(self, opens, cap=CAP_BARS):
        self.opens = sorted(opens)
        self.cap = cap
        self.calls = []

    def get_trendbars(self, symbol_id, period, frm, to, count=CAP_BARS):
        self.calls.append((frm, to))
        pick = [t for t in self.opens if frm <= t <= to][-min(count, self.cap):]
        raw = [SimpleNamespace(low=100_000_000, deltaOpen=0, deltaClose=0, deltaHigh=0, volume=1,
                               utcTimestampInMinutes=t // MIN) for t in pick]
        return defer.succeed(raw)


class CollectorWalkTests(unittest.TestCase):
    def test_walks_back_over_cap_and_stores_only_closed(self):
        base = FLOOR_MS + 10_000 * MIN
        opens = [base + i * MIN for i in range(50)]   # 50 bars, cap 20 -> needs three pages
        session, store = FakeSession(opens, cap=20), FakeStore()
        now = base + 50 * MIN                           # the last bar (base+49m) closes exactly at now
        pages, reached_end = self.run_sync(fetch_range(session, store, 136, "M1", FLOOR_MS, now, now))
        stored = sorted(t for _, t in store.written)
        self.assertEqual(stored, opens)                  # nothing lost across the cap, nothing duplicated
        self.assertTrue(reached_end)
        self.assertGreaterEqual(pages, 3)

    def test_forming_bar_not_stored(self):
        base = FLOOR_MS + 10_000 * MIN
        opens = [base + i * MIN for i in range(3)]
        session, store = FakeSession(opens), FakeStore()
        now = base + 2 * MIN + 30_000                   # the last bar (base+2m) is still forming
        self.run_sync(fetch_range(session, store, 136, "M1", FLOOR_MS, now, now))
        self.assertEqual(sorted(t for _, t in store.written), opens[:2])

    @staticmethod
    def run_sync(d):
        out = []
        d.addCallback(out.append)
        return out[0]


class GuardTests(unittest.TestCase):
    def test_trendbar_requests_allowed_and_orders_still_refused(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAGetTrendbarsReq, ProtoOASymbolByIdReq, ProtoOANewOrderReq)
        self.assertIn(ProtoOAGetTrendbarsReq, ALLOWED)
        self.assertIn(ProtoOASymbolByIdReq, ALLOWED)
        check_sendable(ProtoOAGetTrendbarsReq())
        with self.assertRaises(ForbiddenMessage):
            check_sendable(ProtoOANewOrderReq())


if __name__ == "__main__":
    unittest.main()

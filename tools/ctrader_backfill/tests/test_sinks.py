"""P7b: Fabric tick sink (inserted vs duplicate counts, IGNORE_DUP_KEY model), sink selection by env, and the runner
reporting totals - offline, against fakes."""
import datetime as dt
import os
import tempfile
import unittest
from unittest import mock

from twisted.internet import defer

from tools.ctrader_backfill import _vendor  # noqa: F401
from tools.ctrader_backfill.checkpoint import Checkpoint
from tools.ctrader_backfill.config import Creds
from tools.ctrader_backfill.runner import Totals, day_start_ms, run
from tools.ctrader_backfill.sinks import FabricSink, QuestSink, Sinks, TickResult, build_sinks, env_on, ms_dt

D0 = dt.date(2026, 11, 18)
MS0 = day_start_ms(D0)
CREDS = Creds("icm", 48664595, "live", "i", "s", ("XAUUSD",))
NOW = MS0 + 5 * 86400000


class FakeCursor:
    def __init__(self, fab):
        self.fab = fab

    def bulkcopy_arrow(self, table, tb, **kw):
        assert table == "market.ct_tick" and kw["column_mappings"] == FabricSink.COLS
        if self.fab.fail_once:
            self.fab.fail_once = False
            raise RuntimeError("Communication link failure")
        for row in tb.to_pylist():              # PRIMARY KEY (ts, broker, symbol_id, side, price), IGNORE_DUP_KEY
            self.fab.rows.setdefault((row["ts"], row["broker"], row["symbol_id"], row["side"], row["price"]), row)

    def close(self):
        pass


class FakeFab:
    def __init__(self, preload=()):
        self.rows, self.fail_once, self.log_rows = {}, False, []
        for ts, p in preload:
            self.rows[(ms_dt(ts), "icm", "41", "bid", p / 1e5)] = {}

    def scalar(self, sql, params=None):
        if "COUNT_BIG" not in sql:
            return 1
        broker, sid, side, lo, hi = params
        return sum(1 for (ts, b, s, sd, _) in self.rows if (b, s, sd) == (broker, sid, side) and lo <= ts < hi)

    def execute(self, sql, params=None):
        self.log_rows.append(params)

    def cursor(self):
        return FakeCursor(self)


def sink(fab):
    return FabricSink(fab, retry=lambda fn, what: fn())


TICKS = [(MS0 + i * 1000, 400000000 + i) for i in range(5)]


class FabricSinkTest(unittest.TestCase):
    def write(self, s, ticks=TICKS):
        return s.write_ticks("icm", 48664595, 41, "XAUUSD", "bid", MS0, ticks)

    def test_first_write_inserts_all_rerun_inserts_none(self):
        fab = FakeFab()
        s = sink(fab)
        r = self.write(s)
        self.assertEqual((r.fetched, r.inserted, r.duplicate), (5, 5, 0))
        r = self.write(s)                       # the same window again: the P7b gate
        self.assertEqual((r.fetched, r.inserted, r.duplicate), (5, 0, 5))
        self.assertEqual(len(fab.rows), 5)

    def test_partial_overlap(self):
        s = sink(FakeFab(preload=TICKS[:3]))
        r = self.write(s)
        self.assertEqual((r.inserted, r.duplicate), (2, 3))

    def test_counts_are_per_slice(self):
        fab = FakeFab(preload=[(MS0 - 5000, 1), (MS0 + 86400000 + 5, 2)])      # rows of other days
        r = self.write(sink(fab))
        self.assertEqual((r.inserted, r.duplicate), (5, 0))

    def test_empty_day(self):
        r = self.write(sink(FakeFab()), [])
        self.assertEqual((r.fetched, r.inserted, r.duplicate), (0, 0, 0))

    def test_retry_after_failure_still_counts_right(self):
        fab = FakeFab()
        fab.fail_once = True
        calls = []

        def retry(fn, what):
            try:
                return fn()
            except RuntimeError:
                calls.append(what)
                return fn()
        r = self.write(FabricSink(fab, retry=retry))
        self.assertEqual(len(calls), 1)
        self.assertEqual((r.inserted, r.duplicate), (5, 0))

    def test_log_row(self):
        fab = FakeFab()
        sink(fab).write_log("icm", 41, "bid", MS0, 5, "ok", "pages=1 inserted=5 duplicate=0")
        broker, sid, side, day, rows, status, detail = fab.log_rows[0][1:]
        self.assertEqual((broker, sid, side, day, rows, status), ("icm", "41", "bid", ms_dt(MS0), 5, "ok"))
        self.assertIn("inserted=5", detail)


class FakeQdb:
    def __init__(self):
        self.lines = []

    def ensure_tables(self):
        pass

    def write_lines(self, lines):
        self.lines += lines


class SelectionTest(unittest.TestCase):
    def test_env_flags(self):
        for v, want in (("0", False), ("false", False), ("off", False), ("1", True), ("yes", True)):
            with mock.patch.dict(os.environ, {"X_FLAG": v}):
                self.assertEqual(env_on("X_FLAG"), want)
        self.assertTrue(env_on("X_UNSET_FLAG_P7B"))

    def test_qdb_off_gives_fabric_only(self):
        with mock.patch.dict(os.environ, {"BACKFILL_QDB": "0"}), \
                mock.patch("tools.fabric_sink.config.load_config", return_value=object()), \
                mock.patch("tools.fabric_sink.db.Fabric", return_value=FakeFab()):
            s = build_sinks("http://x")
        self.assertEqual([x.name for x in s.sinks], ["fabric"])

    def test_fabric_off_gives_qdb_only_and_none_is_an_error(self):
        with mock.patch.dict(os.environ, {"BACKFILL_FABRIC": "0", "BACKFILL_QDB": "1"}):
            self.assertEqual([x.name for x in build_sinks("http://x").sinks], ["questdb"])
        with mock.patch.dict(os.environ, {"BACKFILL_FABRIC": "0", "BACKFILL_QDB": "0"}):
            with self.assertRaises(ValueError):
                build_sinks("http://x")

    def test_fanout_reports_fabric_counts_and_writes_both(self):
        fab, q = FakeFab(), FakeQdb()
        s = Sinks([sink(fab), QuestSink(q)])
        r = s.write_ticks("icm", 1, 41, "XAUUSD", "bid", MS0, TICKS)
        self.assertEqual((r.inserted, r.duplicate), (5, 0))
        self.assertEqual(len(q.lines), 5)
        self.assertTrue(q.lines[0].startswith("ct_tick,broker=icm"))
        r = Sinks([QuestSink(FakeQdb())]).write_ticks("icm", 1, 41, "XAUUSD", "bid", MS0, TICKS)
        self.assertIsNone(r.inserted)                # QuestDB only: counts unknown


class FakeSession:
    """get_ticks answers from sorted ticks, newest first, first element absolute then deltas."""

    def __init__(self, ticks):
        self.ticks = ticks

    def open(self, name):
        return defer.succeed(41)

    def get_ticks(self, symbol_id, side, frm, to):
        inw = sorted((t for t in self.ticks if frm <= t[0] <= to), reverse=True)
        raw, prev = [], None
        for ts, p in inw:
            raw.append((ts, p) if prev is None else (ts - prev[0], p - prev[1]))
            prev = (ts, p)
        return defer.succeed((raw, False))


def go(sinks, ckpt_dir):
    return run(FakeSession(TICKS), sinks, Checkpoint(os.path.join(ckpt_dir, "c.jsonl")), CREDS, "XAUUSD", [D0],
               sides=("bid",), now_ms=NOW)


class RunnerTest(unittest.TestCase):
    def test_rerun_reports_zero_new(self):
        fab = FakeFab()
        with tempfile.TemporaryDirectory() as t1, tempfile.TemporaryDirectory() as t2:
            first = go(Sinks([sink(fab)]), t1).result
            again = go(Sinks([sink(fab)]), t2).result      # fresh checkpoint: fetched and sent again
        self.assertEqual((first.fetched, first.inserted, first.duplicate), (5, 5, 0))
        self.assertEqual((again.fetched, again.inserted, again.duplicate), (5, 0, 5))
        self.assertEqual(len(fab.rows), 5)
        self.assertIn("inserted=0 duplicate=5", fab.log_rows[-1][-1])

    def test_totals_with_unknown_sink(self):
        t = Totals()
        t.add(TickResult(4, 3, 1))
        t.add(TickResult(2))
        self.assertEqual((t.fetched, t.inserted, t.duplicate, t.unknown), (6, 3, 1, 2))
        self.assertIn("unknown", str(t))

    def test_checkpoint_not_marked_when_a_sink_fails(self):
        fab = FakeFab()
        fab.fail_once = True
        with tempfile.TemporaryDirectory() as t:
            d = go(Sinks([sink(fab)]), t)
            failures = []
            d.addErrback(failures.append)
            self.assertEqual(len(failures), 1)
            self.assertFalse(Checkpoint(os.path.join(t, "c.jsonl")).is_done("icm", "bid", D0.isoformat()))


if __name__ == "__main__":
    unittest.main()

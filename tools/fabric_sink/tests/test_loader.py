"""Idempotency: delete-then-insert per slice, count check, log decisions, retries."""
import datetime as dt
import json

import pyarrow as pa

from tools.fabric_sink import loader
from tools.fabric_sink.loader import Loader, count_sql, delete_sql, done_map, is_done, lit
from tools.fabric_sink.model import Slice

from .fakes import FakeFab

LO, HI = dt.datetime(2026, 11, 10), dt.datetime(2026, 11, 11)


class S:
    source_label = "questdb:t"
    time_col = "ts"


def tb(n):
    return pa.table({"ts": pa.array([LO] * n, pa.timestamp("us")), "px": pa.array([1.0] * n)})


def sl(rows=3, filters=()):
    return Slice("market.t", LO, HI, filters, rows, "sig")


def make():
    ld = Loader.__new__(Loader)
    ld.log = lambda *_: None
    return ld


def test_sql_literals_and_predicates():
    assert lit(dt.datetime(2026, 1, 2, 3, 4, 5, 6)) == "CAST('2026-01-02T03:04:05.000006' AS datetime2(6))"
    d = delete_sql(sl(filters=(("symbol", "X'Y"), ("kind", "mark"))), "ts")
    assert d.startswith("DELETE FROM [market].[t] WHERE [symbol] = N'X''Y' AND [kind] = N'mark' AND [ts] >= ")
    assert "[ts] < CAST('2026-11-11T00:00:00.000000'" in d
    assert delete_sql(Slice("bars.t", None, None), None) == "DELETE FROM [bars].[t]"
    assert count_sql(sl(), "ts").startswith("SELECT COUNT_BIG(*) FROM [market].[t] WHERE")


def test_ok_path_deletes_before_insert_and_logs():
    f = FakeFab()
    status, n = make().load_slice(f, S(), sl(3), tb(3))
    assert (status, n) == ("ok", 3)
    kinds = [e[0] if e[0] != "sql" else e[1] for e in f.events]
    assert kinds == ["log_start", "DELETE FROM", "bulk", ] + [k for k in kinds[3:]]
    assert any(p and p[0] == "ok" for _, p in f.log_rows)


def test_rerun_is_idempotent_same_target_rows():
    f = FakeFab()
    ld = make()
    ld.load_slice(f, S(), sl(3), tb(3))
    ld.load_slice(f, S(), sl(3), tb(3))
    assert f.rows == 3                                  # second run deleted the first run's rows


def test_count_mismatch_is_failed_not_ok():
    f = FakeFab(extra_rows=1)
    status, _ = make().load_slice(f, S(), sl(3), tb(3))
    assert status == "failed"
    assert any(p and p[0] == "failed" for _, p in f.log_rows)


def test_planned_vs_fetched_mismatch_is_failed():
    f = FakeFab()
    status, _ = make().load_slice(f, S(), sl(5), tb(3))     # source changed between plan and fetch
    assert status == "failed"


def test_transient_error_retried_then_ok(monkeypatch):
    monkeypatch.setattr(loader.time, "sleep", lambda s: None)
    f = FakeFab(fail_bulk=2)
    status, n = make().load_slice(f, S(), sl(3), tb(3))
    assert (status, n) == ("ok", 3) and f.reconnects == 2 and f.rows == 3


def test_gives_up_after_max_attempts(monkeypatch):
    monkeypatch.setattr(loader.time, "sleep", lambda s: None)
    f = FakeFab(fail_bulk=99)
    status, _ = make().load_slice(f, S(), sl(3), tb(3))
    assert status == "failed"


class LogFab:
    def __init__(self, rows):
        self.rows = rows

    def query(self, sql, params=None):
        return self.rows


def entry(s, status="ok"):
    return (status, s.rows_source, json.dumps({"key": s.key, "sig": s.sig}))


def test_done_map_latest_row_wins_and_staleness():
    s = sl(3)
    assert is_done(s, done_map(LogFab([entry(s)]), "market.t"))
    assert not is_done(s, done_map(LogFab([entry(s), entry(s, "running")]), "market.t"))   # re-load died midway
    assert is_done(s, done_map(LogFab([entry(s, "failed"), entry(s)]), "market.t"))
    assert not is_done(sl(4), done_map(LogFab([entry(s)]), "market.t"))                   # row count grew
    assert is_done(sl(2), done_map(LogFab([entry(s)]), "market.t"))                       # source shrank (TTL): keep Fabric rows
    s2 = Slice("market.t", LO, HI, (), 3, "other-sig")
    assert not is_done(s2, {s.key: ("ok", 3, "sig")})                                     # files changed
    assert not is_done(s, {})
    hi2 = Slice("market.t", LO, dt.datetime(2026, 11, 11, 6), (), 3, "sig")
    assert not is_done(hi2, done_map(LogFab([entry(s)]), "market.t"))                     # slice grew (new until)
    assert is_done(Slice("market.t", LO, HI, (), None, "sig"), done_map(LogFab([entry(s)]), "market.t"))


def test_rebuild_drops_superseded_slices_and_decides_layout():
    from tools.fabric_sink.rebuild import drop_superseded, needs_rebuild
    m = dt.datetime(2026, 11, 1)
    a, b = Slice("t", m, dt.datetime(2026, 11, 21, 3)), Slice("t", m, dt.datetime(2026, 11, 21, 4))
    h = Slice("t", dt.datetime(2026, 11, 20, 1), dt.datetime(2026, 11, 20, 2))
    x = Slice("t", m, dt.datetime(2026, 11, 21, 4), (("symbol", "A"),))
    assert drop_superseded([a, b, h, x]) == [b, x]
    assert drop_superseded([Slice("t", None, None)]) == [Slice("t", None, None)]

    class P:
        pk = ("ts",)
    class H:
        pk = ()
    assert needs_rebuild({"pk": False, "cs": True, "ci": False}, P)
    assert needs_rebuild({"pk": False, "cs": False, "ci": True}, P)
    assert not needs_rebuild({"pk": True, "cs": False, "ci": False}, P)
    assert needs_rebuild({"pk": False, "cs": False, "ci": True}, H)         # b-tree without PK -> heap
    assert not needs_rebuild({"pk": False, "cs": False, "ci": False}, H)
    assert not needs_rebuild(None, P)


def test_widen_columns_only_widens_text():
    from tools.fabric_sink.loader import widen_columns
    from tools.fabric_sink.schema import Col

    class F:
        sql = []

        def query(self, sql, params=None):
            return [("a", "varchar", 32, "NO"), ("b", "varchar", 512, "YES"), ("c", "bigint", None, "YES")]

        def execute(self, sql, params=None):
            self.sql.append(sql)
    widen_columns(F(), "trading", "t", [Col("a", "STRING", 70), Col("b", "STRING", 10), Col("c", "LONG")],
                  lambda *_: None)
    assert F.sql == ["ALTER TABLE [trading].[t] ALTER COLUMN [a] varchar(256) NOT NULL"]


class QS(S):
    never_shrink = True          # like QuestSource (P9: QuestDB keeps 47 h)


def test_never_shrink_keeps_a_fuller_target_untouched():
    f = FakeFab()
    f.rows = 5                                          # Fabric already holds 5 rows of the slice
    status, n = make().load_slice(f, QS(), sl(3), tb(3))
    assert (status, n) == ("kept", 5)
    assert f.rows == 5 and not [e for e in f.events if e[0] != "sql" or "DELETE" in e[1]]
    assert not f.log_rows                               # no load_log row, no DELETE


def test_never_shrink_still_loads_growth_and_equal_slices():
    f = FakeFab()
    f.rows = 3
    assert make().load_slice(f, QS(), sl(3), tb(3)) == ("ok", 3)
    f = FakeFab()
    f.rows = 2
    assert make().load_slice(f, QS(), sl(4), tb(4)) == ("ok", 4)


def test_sources_without_the_flag_may_shrink():
    f = FakeFab()
    f.rows = 5
    assert make().load_slice(f, S(), sl(3), tb(3)) == ("ok", 3)       # e.g. a SQLite snapshot table


def test_cli_present_skips_absent_questdb_tables():
    from tools.fabric_sink import cli

    class Src:
        def __init__(self, ok):
            self.ok = ok

        def exists(self):
            return self.ok
    got = cli.present(dict([("market.ct_tick", Src(False)), ("market.bn_book_ticker", Src(True))]))
    assert list(got) == ["market.bn_book_ticker"]


def test_questsource_is_never_shrink_and_checks_existence():
    from tools.fabric_sink.sources import QuestSource, SqliteSource

    class Q:
        def __init__(self, rows):
            self.r = rows

        def rows(self, sql):
            assert "tables()" in sql and "'ct_tick'" in sql
            return self.r
    assert QuestSource(Q([]), "ct_tick", "market").never_shrink is True
    assert QuestSource(Q([]), "ct_tick", "market").exists() is False
    assert QuestSource(Q([["ct_tick"]]), "ct_tick", "market").exists() is True
    assert SqliteSource("/nonexistent.db", "t").never_shrink is False

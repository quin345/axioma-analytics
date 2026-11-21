"""Fabric leg (P7a): idempotent upsert, incremental high-water marks, failure isolation, scorecard identity
between QuestDB and Fabric frames, and the SQL FabricStore emits (against a recording connection)."""
import datetime as dt
import sqlite3

import pandas as pd
import pytest

from tools.trade_warehouse import __main__ as cli
from tools.trade_warehouse import journal_src as js
from tools.trade_warehouse import load
from tools.trade_warehouse.fabric import FabricStore, coerce, dt_to_ms, ms_to_dt
from tools.trade_warehouse.fabric_sync import FabricSyncer
from tools.trade_warehouse.sync import SPECS, Syncer, qname

from .fakes import FakeQuestDB, add_trade, make_journal


class MemStore:
    """In-memory stand-in for FabricStore: {table: {(ts, instance, *keys): row}}."""

    def __init__(self, fail_tables=()):
        self.tables, self.cols, self.fail_tables = {}, {}, set(fail_tables)
        self.upserts = 0

    def columns(self, table, refresh=False):
        return self.cols.get(table, {})

    def create_table(self, table, jcols, keys):
        self.cols[table] = {"ts": ("datetime2", None), "instance": ("varchar", 32), "timeframe": ("varchar", 32),
                            "run_mode": ("varchar", 32), **{c: ("float", None) for c in jcols}}
        self.tables[table] = {}

    def add_columns(self, table, jcols):
        new = [c for c in jcols if c not in self.cols[table]]
        for c in new:
            self.cols[table][c] = ("float", None)
        return new

    def fit_text(self, table, rows, keys):
        pass

    def hwm(self, table, instance, kind):
        rows = [r for r in self.tables.get(table, {}).values() if r["instance"] == instance]
        if not rows:
            return None
        return max(dt_to_ms(r["ts"]) for r in rows) if kind == "ts" else max(r["id"] for r in rows)

    def upsert(self, table, keys, rows):
        if table in self.fail_tables:
            raise RuntimeError("Communication link failure")
        self.upserts += 1
        for r in rows:
            self.tables[table][tuple(r[k] for k in ("ts", "instance", *keys))] = dict(r)
        return len(rows)

    def read_table(self, table):
        rows = list(self.tables.get(table, {}).values())
        names = list(self.cols[table])
        return names, [tuple(r.get(c) for c in names) for r in rows]


@pytest.fixture
def state(tmp_path):
    a = make_journal(tmp_path / "autotrade.db", "axA", "5m")
    for i in range(3):
        add_trade(a, i, slot=300_000)
    yield tmp_path, a
    a.close()


def n(store, t):
    return len(store.tables[t])


def test_sync_twice_is_idempotent_and_incremental(state):
    root, conn = state
    inst = js.discover(root)
    st = MemStore()
    FabricSyncer(st).sync(inst)
    first = {t: n(st, t) for t in st.tables}
    assert first["at_trade"] == 3 and first["at_signal"] == 3 and first["at_run"] == 1
    FabricSyncer(st).sync(inst)
    FabricSyncer(st, window_ms=10 ** 12).sync(inst)
    assert {t: n(st, t) for t in st.tables} == first
    add_trade(conn, 3, slot=300_000)
    r = FabricSyncer(st).sync(inst)["axA"]
    assert r["trades"].written == 1 and r["fills"].written == 1      # append tables: id > high-water mark
    assert n(st, "at_trade") == 4


def test_mutable_rows_are_replaced_not_duplicated(state):
    root, conn = state
    st = MemStore()
    FabricSyncer(st).sync(js.discover(root))
    conn.execute("UPDATE orders SET status = 'ORDER_CANCELLED' WHERE client_order_id = 'E1'")
    conn.execute("UPDATE runs SET ended_ms = 1795999999999 WHERE run_id = 1")
    conn.commit()
    FabricSyncer(st, window_ms=10 ** 12).sync(js.discover(root))
    assert n(st, "at_order") == 3 and n(st, "at_run") == 1
    assert [r["status"] for r in st.tables["at_order"].values() if r["client_order_id"] == "E1"] == ["ORDER_CANCELLED"]
    assert list(st.tables["at_run"].values())[0]["ended_ms"] == 1795999999999


def test_row_mapping_matches_questdb_sync(state):
    root, _ = state
    inst = js.discover(root)
    st, db = MemStore(), FakeQuestDB()
    FabricSyncer(st).sync(inst)
    Syncer(db).sync(inst)
    assert set(st.tables) == set(db.tables)
    for t in st.tables:
        assert n(st, t) == len(db.tables[t]["rows"]), t
    row = next(iter(st.tables["at_trade"].values()))
    assert (row["instance"], row["timeframe"], row["run_mode"]) == ("axA", "5m", "DEMO")
    assert row["ts"] == ms_to_dt(row["exit_ms"])


def test_new_journal_column_is_added(state):
    root, conn = state
    st = MemStore()
    FabricSyncer(st).sync(js.discover(root))
    conn.execute("ALTER TABLE trades ADD COLUMN extra_f REAL")
    conn.commit()
    r = FabricSyncer(st).sync(js.discover(root))["axA"]
    assert r["trades"].added_columns == ["extra_f"]
    assert "extra_f" in st.cols["at_trade"]


def test_one_failing_table_does_not_stop_the_others(state):
    root, _ = state
    st = MemStore(fail_tables={"at_order"})
    r = FabricSyncer(st).sync(js.discover(root))["axA"]
    assert "Communication link failure" in r["orders"].error
    assert r["trades"].written == 3 and r["fills"].written == 3 and not r["trades"].error


def test_failed_run_catches_up_next_time(state):
    root, _ = state
    st = MemStore(fail_tables={"at_fill"})
    FabricSyncer(st).sync(js.discover(root))
    assert n(st, "at_trade") == 3 and n(st, "at_fill") == 0
    st.fail_tables.clear()
    FabricSyncer(st).sync(js.discover(root))
    assert n(st, "at_fill") == 3


class Args:
    prefix, window_h, batch = "", 6.0, 2000


def test_fabric_leg_never_raises_and_connect_failure_is_reported(state, capsys, monkeypatch):
    root, _ = state

    def boom(*a, **k):
        raise RuntimeError("Login timeout expired")
    monkeypatch.setattr(cli, "_fabric_store", boom)
    assert cli._sync_fabric(Args, js.discover(root)) is False
    assert "fabric sync FAILED" in capsys.readouterr().out
    assert cli._sync_fabric(Args, js.discover(root), store=MemStore()) is True
    assert cli._sync_fabric(Args, js.discover(root), store=MemStore(fail_tables={"at_bar"})) is False
    assert "will retry next run" in capsys.readouterr().out


def frames_from(store):
    out = {}
    for s in SPECS:
        if s.table not in store.cols:
            out[s.journal] = pd.DataFrame()
            continue
        names, rows = store.read_table(s.table)
        df = pd.DataFrame(rows, columns=names)
        out[s.journal] = df.drop(columns=["ts"])
    return out


def test_scorecard_identical_for_equal_data_and_flags_a_difference(state):
    root, conn = state
    st = MemStore()
    FabricSyncer(st).sync(js.discover(root))
    fab = frames_from(st)
    ref = load.from_journals(js.discover(root))
    week = "2026-W47"
    ok, msg = cli.compare_scorecards(ref, fab, week)
    assert ok, msg
    bad = {k: v.copy() for k, v in fab.items()}
    bad["trades"].loc[0, "pnl_net"] = bad["trades"].loc[0, "pnl_net"] + 5
    ok, msg = cli.compare_scorecards(ref, bad, week)
    assert not ok and "DIFFERENT" in msg


def test_week_bounds_and_last_complete_week():
    from tools.trade_warehouse.scorecard import week_bounds
    lo, hi = week_bounds("2026-W46")
    assert dt.datetime.fromtimestamp(lo / 1000, dt.timezone.utc) == dt.datetime(2026, 11, 9, tzinfo=dt.timezone.utc)
    assert hi - lo == 7 * 86_400_000
    assert cli.last_complete_week(dt.datetime(2026, 11, 21, tzinfo=dt.timezone.utc)) == "2026-W46"
    assert cli.last_complete_week(dt.datetime(2026, 11, 16, tzinfo=dt.timezone.utc)) == "2026-W46"


def test_coerce():
    assert coerce(float("nan"), "float") is None and coerce("3", "bigint") == 3
    assert coerce(float("nan"), "bigint") is None and coerce(5, "varchar") == "5"
    assert coerce("x", "bigint") is None


# ---- the SQL FabricStore emits ----

class RecCursor:
    def __init__(self, c):
        self.c = c

    def bulkcopy_arrow(self, table, tb, **kw):
        self.c.bulk.append((table, tb, kw))

    def close(self):
        pass


class RecFab:
    def __init__(self):
        self.sql, self.bulk, self.answers = [], [], {}

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def query(self, sql, params=None):
        self.sql.append((sql, params))
        return self.answers.get(sql.split()[1] if sql.startswith("SELECT") else "", [])

    def scalar(self, sql, params=None):
        self.sql.append((sql, params))
        return self.answers.get("scalar")

    def cursor(self):
        return RecCursor(self)


COLS = [("ts", "datetime2", None), ("instance", "varchar", 32), ("id", "bigint", None), ("pnl", "float", None),
        ("note", "varchar", 8)]


def test_store_upsert_deletes_by_key_then_bulk_inserts():
    fab = RecFab()
    fab.answers["COLUMN_NAME,"] = COLS
    st = FabricStore(fab)
    rows = [{"ts": ms_to_dt(1000 + i), "instance": "a", "id": i, "pnl": float("nan") if i == 0 else 1.5,
             "note": "x"} for i in range(3)]
    rows.append(dict(rows[1]))                   # a duplicate key inside one batch: the last version wins
    assert st.upsert("at_trade", ("id",), rows) == 3
    dele = [s for s in fab.sql if s[0].startswith("DELETE FROM [trading].[at_trade]")]
    assert len(dele) == 1 and len(dele[0][1]) == 9
    assert dele[0][0].count("OR") == 2 and "[ts] = ?" in dele[0][0] and "[id] = ?" in dele[0][0]
    table, tb, kw = fab.bulk[0]
    assert table == "trading.at_trade" and kw["column_mappings"] == ["ts", "instance", "id", "pnl", "note"]
    assert tb.num_rows == 3 and tb.column("pnl").to_pylist()[0] is None      # NaN -> NULL


def test_store_widens_and_adds_columns():
    fab = RecFab()
    fab.answers["COLUMN_NAME,"] = COLS
    st = FabricStore(fab)
    st.fit_text("at_trade", [{"note": "much too long"}, {"note": "ok"}], ("ts", "instance", "id"))
    assert any("ALTER COLUMN [note] varchar(max) NULL" in s[0] for s in fab.sql)
    st2 = FabricStore(fab)
    assert st2.add_columns("at_trade", {"id": "INTEGER", "newcol": "REAL", "txt": "TEXT"}) == ["newcol", "txt"]
    adds = [s[0] for s in fab.sql if "ADD [" in s[0]]
    assert "ADD [newcol] float NULL" in adds[0] and "ADD [txt] varchar(256) NULL" in adds[1]


def test_store_hwm_converts():
    fab = RecFab()
    st = FabricStore(fab)
    fab.answers["scalar"] = None
    assert st.hwm("at_trade", "a", "id") is None
    fab.answers["scalar"] = dt.datetime(2026, 11, 10, 0, 0, 0, 500000)
    assert st.hwm("at_trade", "a", "ts") == dt_to_ms(dt.datetime(2026, 11, 10, 0, 0, 0, 500000))
    fab.answers["scalar"] = 41
    assert st.hwm("at_trade", "a", "id") == 41

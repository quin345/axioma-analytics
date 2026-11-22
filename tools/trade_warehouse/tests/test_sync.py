"""Sync: discovery, idempotency (re-runs and overlaps never duplicate), incremental reads, schema tolerance."""
import os
import sqlite3
import time
import uuid

import pytest

from tools.trade_warehouse import journal_src as js
from tools.trade_warehouse.load import from_journals, from_questdb
from tools.trade_warehouse.questdb import QuestDB, ilp_line
from tools.trade_warehouse.sync import SPECS, Syncer

from .fakes import FakeQuestDB, add_trade, make_journal, parse_ilp


@pytest.fixture
def state(tmp_path):
    a = make_journal(tmp_path / "autotrade.db", "axA", "5m")
    (tmp_path / "axB").mkdir()
    b = make_journal(tmp_path / "axB" / "autotrade.db", "axB", "1m")
    for i in range(3):
        add_trade(a, i, slot=300_000)
        add_trade(b, i)
    yield tmp_path, a, b
    a.close()
    b.close()


def counts(db: FakeQuestDB, inst: str) -> dict:
    return {t: sum(1 for r in v["rows"].values() if r.get("instance") == inst) for t, v in db.tables.items()}


def test_discover_reads_instance_and_timeframe(state):
    root, _, _ = state
    got = {i.name: i.timeframe for i in js.discover(root)}
    assert got == {"axA": "5m", "axB": "1m"}


def test_sync_twice_is_idempotent(state):
    root, _, _ = state
    db = FakeQuestDB()
    s = Syncer(db)
    s.sync(js.discover(root))
    first = {i: counts(db, i) for i in ("axA", "axB")}
    s.sync(js.discover(root))
    Syncer(db, window_ms=10 ** 12).sync(js.discover(root))      # a huge window re-sends every mutable row
    assert {i: counts(db, i) for i in ("axA", "axB")} == first
    assert first["axB"]["at_trade"] == 3 and first["axB"]["at_signal"] == 3 and first["axB"]["at_run"] == 1


def test_incremental_reads_only_new_append_rows(state):
    root, _, b = state
    db = FakeQuestDB()
    s = Syncer(db)
    s.sync(js.discover(root))
    add_trade(b, 10)
    res = s.sync(js.discover(root))["axB"]
    assert res["trades"].read == 1 and res["fills"].read == 1 and res["transitions"].read == 1
    assert counts(db, "axB")["at_trade"] == 4


def test_updated_rows_are_upserted(state):
    root, _, b = state
    db = FakeQuestDB()
    s = Syncer(db)
    s.sync(js.discover(root))
    b.execute("UPDATE signals SET taker_exit = 101.5, maker_outcome = 'fill'")
    b.execute("UPDATE runs SET ended_ms = 1795999999999")
    b.commit()
    s.sync(js.discover(root))
    rows = [r for r in db.tables["at_signal"]["rows"].values() if r["instance"] == "axB"]
    assert len(rows) == 3 and all(r["taker_exit"] == 101.5 and r["maker_outcome"] == "fill" for r in rows)
    assert [r["ended_ms"] for r in db.tables["at_run"]["rows"].values() if r["instance"] == "axB"] == [1795999999999]


def test_new_journal_columns_appear(state):
    """The journal-enrichment branch adds columns (broker timestamps, quotes, runs.instance ...)."""
    root, _, b = state
    db = FakeQuestDB()
    s = Syncer(db)
    s.sync(js.discover(root))
    b.execute("ALTER TABLE fills ADD COLUMN broker_ts_ms INTEGER")
    b.execute("ALTER TABLE fills ADD COLUMN bid_at_fill REAL")
    b.execute("ALTER TABLE runs ADD COLUMN instance TEXT")            # clashes with the warehouse column
    b.execute("UPDATE runs SET instance = 'axB'")
    b.commit()
    add_trade(b, 20)
    b.execute("UPDATE fills SET broker_ts_ms = ts_ms - 7, bid_at_fill = 100.01 WHERE id = (SELECT MAX(id) FROM fills)")
    b.commit()
    res = s.sync(js.discover(root))["axB"]
    assert set(res["fills"].added_columns) == {"broker_ts_ms", "bid_at_fill"}
    assert "j_instance" in res["runs"].added_columns
    assert db.columns("at_fill")["broker_ts_ms"] == "LONG" and db.columns("at_fill")["bid_at_fill"] == "DOUBLE"
    new = [r for r in db.tables["at_fill"]["rows"].values() if r["instance"] == "axB" and r.get("broker_ts_ms")]
    assert len(new) == 1 and new[0]["bid_at_fill"] == 100.01
    # the frames used by the scorecard carry the new columns too
    data = from_journals(js.discover(root))
    assert "broker_ts_ms" in data["fills"].columns and "j_instance" in data["runs"].columns


def test_recreated_journal_is_resent(state):
    root, _, _ = state
    db = FakeQuestDB()
    Syncer(db).sync(js.discover(root))
    os.remove(root / "axB" / "autotrade.db")
    c = make_journal(root / "axB" / "autotrade.db", "axB", "1m")
    add_trade(c, 50)                      # ids restart at 1, below the warehouse high-water mark
    c.close()
    res = Syncer(db).sync(js.discover(root))["axB"]
    assert res["trades"].read == 1


def test_journal_is_opened_read_only(state):
    root, _, _ = state
    conn = js.connect_ro(root / "axB" / "autotrade.db")
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("DELETE FROM trades")
    conn.close()


def test_ilp_escaping_roundtrip():
    line = ilp_line("at_x", {"instance": "a b,c"}, {"detail": 'say "hi", ok\nbye', "n": 3, "f": 1.5, "nan": float("nan")},
                    {"detail": "VARCHAR", "n": "LONG", "f": "DOUBLE", "nan": "DOUBLE"}, 123)
    table, tags, vals, ts = parse_ilp(line)
    assert table == "at_x" and tags == {"instance": "a b,c"} and ts == 123
    assert vals == {"detail": 'say "hi", ok\nbye', "n": 3, "f": 1.5}


# ---- against the local QuestDB (skipped when it is not reachable) ----

def _live():
    # opt-in: the test creates and drops zz_test_* tables in the QuestDB at AT_QUESTDB (production by default)
    if os.environ.get("AT_LIVE_QDB_TEST") != "1":
        return None
    db = QuestDB(os.environ.get("AT_QUESTDB", "http://127.0.0.1:9000"), timeout_s=5)
    return db if db.ping() else None


@pytest.mark.skipif(_live() is None, reason="opt-in: set AT_LIVE_QDB_TEST=1 (and AT_QUESTDB) to run against a reachable QuestDB")
def test_live_questdb_idempotent_and_schema_tolerant(state):
    root, _, b = state
    db = _live()
    prefix = f"zz_test_{uuid.uuid4().hex[:8]}_"
    try:
        s = Syncer(db, prefix=prefix)
        s.sync(js.discover(root))
        s.sync(js.discover(root))
        assert db.wait_rows(f"SELECT count() FROM {prefix}at_trade", 6) == 6
        b.execute("ALTER TABLE trades ADD COLUMN exit_bid REAL")
        b.commit()
        add_trade(b, 30)
        b.execute("UPDATE trades SET exit_bid = 100.09 WHERE id = (SELECT MAX(id) FROM trades)")
        b.commit()
        s.sync(js.discover(root))
        s.sync(js.discover(root))
        assert db.wait_rows(f"SELECT count() FROM {prefix}at_trade", 7) == 7
        time.sleep(1.0)
        assert db.scalar(f"SELECT count() FROM {prefix}at_trade") == 7
        assert db.scalar(f"SELECT count() FROM {prefix}at_signal") == 7
        assert db.scalar(f"SELECT max(exit_bid) FROM {prefix}at_trade") == 100.09
        data = from_questdb(db, prefix)
        assert len(data["trades"]) == 7 and set(data["trades"]["instance"]) == {"axA", "axB"}
    finally:
        for sp in SPECS:
            try:
                db.exec(f"DROP TABLE IF EXISTS {prefix}{sp.table}")
            except Exception:
                pass


def test_qdb_horizon_sends_only_recent_rows(state):
    """P9: QuestDB at_* keep 47 h, so the QuestDB leg sends only rows of the last horizon (by the table's ts)."""
    root, _, b = state
    t0 = 1_795_000_060_000
    now = t0 + 2 * 600_000 + 70_000
    db = FakeQuestDB()
    s = Syncer(db, horizon_ms=610_000, now_ms=lambda: now)          # cutoff t0 + 660 000
    s.sync(js.discover(root))
    c = counts(db, "axB")
    assert c["at_trade"] == 2            # exit_ms of trades 1 and 2 are after the cutoff, trade 0 is not
    assert c["at_fill"] == 1             # fills at ts + 2.5 s: only trade 2's
    assert c.get("at_run", 0) == 0       # the run started long before
    add_trade(b, 3)                      # append-only tables stay incremental under the horizon
    res = s.sync(js.discover(root))["axB"]
    assert res["trades"].read == 1 and counts(db, "axB")["at_trade"] == 3


def test_qdb_horizon_where_clause_combines_with_the_high_water_mark():
    from tools.trade_warehouse.sync import SPEC_BY_JOURNAL
    s = Syncer(FakeQuestDB(), horizon_ms=1000, now_ms=lambda: 5000)
    s._hwm_where = lambda spec, conn, inst, jcols: ("id > ?", (7,))
    w, args = s._where(SPEC_BY_JOURNAL["trades"], None, "axB", dict(id="INT", exit_ms="INT", entry_ms="INT"))
    assert w == '(id > ?) AND COALESCE("exit_ms", "entry_ms") >= ?' and args == (7, 4000)
    s._hwm_where = lambda spec, conn, inst, jcols: ("", ())
    w, args = s._where(SPEC_BY_JOURNAL["fills"], None, "axB", dict(id="INT", ts_ms="INT"))
    assert w == '"ts_ms" >= ?' and args == (4000,)
    assert Syncer(FakeQuestDB())._where(SPEC_BY_JOURNAL["runs"], None, "axB", dict(started_ms="INT")) == ("", ())


def test_at_tables_are_created_hour_ttl():
    from tools.trade_warehouse.sync import AT_PARTITION
    seen = []

    class Rec(FakeQuestDB):
        def exec(self, sql):
            seen.append(sql)
            return super().exec(sql)
    Syncer(Rec()).ensure_table(SPECS[3], dict(id="INTEGER", ts_ms="INTEGER"))
    assert AT_PARTITION == "PARTITION BY HOUR TTL 47 HOURS WAL"
    assert any("TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL DEDUP" in q for q in seen), seen

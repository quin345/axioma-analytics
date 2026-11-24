"""Phase P9 (QuestDB <= 48 h): retention backstop, table recreation, gate checker. Offline (fake QuestDB/Fabric)."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import argparse

import pytest

from .. import check_p9, p9, qdb_recreate, qdb_retention
from .p9_fakes import NOW, FakeFabric, FakeQdb, Lazy, Table, hourly_rows

H = timedelta(hours=1)


def quiet(*_):
    pass


# --- p9 helpers ---------------------------------------------------------------------------------------------------

def test_cutoff_keeps_every_row_younger_than_47h_and_matches_the_48h_rule():
    x = p9.retention_cutoff(NOW, "HOUR")
    assert x == datetime(2026, 11, 23, 13, 0)
    # partitions starting before X are exactly those starting before now - 48 h (rounded up to the next hour)
    for start in (x - H, x - 2 * H):
        assert start < NOW - timedelta(hours=48) + H and start + H <= NOW - timedelta(hours=47)
    assert not x < NOW - timedelta(hours=48)
    assert p9.retention_cutoff(NOW, "DAY") == datetime(2026, 11, 23)
    assert p9.retention_cutoff(NOW, "MONTH") == datetime(2026, 11, 1)


def test_coverage_rules():
    assert p9.coverage_of("bn_book_ticker") == "market.bn_book_ticker"
    assert p9.coverage_of("at_fill") == "trading.at_fill"
    assert p9.coverage_of("dp_gap") is None
    assert p9.coverage_of("bn_book_ticker_old") == "market.bn_book_ticker"
    assert p9.coverage_of("bn_book_l2_v2") == "market.bn_book_l2"
    assert p9.coverage_of("ct_tick") == "market.ct_tick"
    assert p9.coverage_of("ct_backfill_log") == "market.ct_backfill_log"
    with pytest.raises(KeyError):
        p9.coverage_of("something_else")
    o = p9.parse_coverage_overrides("dp_gap=ops.dp_gap, at_run=none")
    assert o == dict(dp_gap="ops.dp_gap", at_run=None)
    assert p9.coverage_of("at_run", o) is None
    with pytest.raises(SystemExit):
        p9.parse_coverage_overrides("x=bad name")
    with pytest.raises(SystemExit):
        p9.parse_tables("ok,bad;drop")


def test_every_retention_table_has_a_rule_and_a_writer():
    for t in p9.RETENTION_TABLES:
        p9.coverage_of(t)
        assert p9.writer_of(t)[0] in ("unit", "lock")
    assert p9.writer_of("at_bar") == ("lock", p9.TW_LOCK)
    assert p9.writer_of("bn_book_ticker") == ("unit", p9.BN_WRITER_UNIT)
    assert p9.writer_of("bn_collector_event") == ("unit", p9.WRITER_UNIT)
    assert p9.writer_of("ct_depth") == ("unit", p9.CT_WRITER_UNIT)
    assert p9.writer_of("ct_spot") == ("unit", "dataplane-ct-writer.service")


def test_held_lock_is_exclusive(tmp_path):
    import fcntl
    import os
    path = str(tmp_path / "x.lock")
    with p9.held_lock(path, wait_s=1):
        fd = os.open(path, os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(fd)
    with p9.held_lock(path, wait_s=0):
        pass
    t = [0.0]
    fd = os.open(path, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    with pytest.raises(RuntimeError):
        with p9.held_lock(path, wait_s=2, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0]):
            pass
    os.close(fd)


def test_unit_active_reads_systemctl():
    class R:
        def __init__(self, out):
            self.stdout = out
    assert p9.unit_active("u", run=lambda *a, **k: R("inactive\n")) is False
    assert p9.unit_active("u", run=lambda *a, **k: R("failed\n")) is False
    assert p9.unit_active("u", run=lambda *a, **k: R("active\n")) is True

    def boom(*a, **k):
        raise OSError("no systemctl")
    assert p9.unit_active("u", run=boom) is True        # cannot tell = assume it writes


# --- qdb_retention ------------------------------------------------------------------------------------------------

START = datetime(2026, 11, 23, 10, 0)            # 50.5 h before NOW


def hour_table(name="bn_book_ticker", partition="HOUR", ttl=47, start=START, hours=51, dedup=True):
    return Table(name, partition, ttl, dedup, hourly_rows(start, hours))


def fabric_for(table, fabric_name=None, drop_hour=None):
    rows = [r[0] for r in table.rows if drop_hour is None or p9.floor_unit(r[0], "HOUR") != drop_hour]
    return dict([(fabric_name or p9.coverage_of(table.name), rows)])


def test_backstop_drops_only_partitions_older_than_47h_after_the_fabric_check():
    t = hour_table()
    db = FakeQdb([t])
    fab = FakeFabric(fabric_for(t))
    rep = qdb_retention.run_backstop(db, Lazy(fab), ["bn_book_ticker", "ct_depth"], NOW, out=quiet)
    r = rep["tables"]["bn_book_ticker"]
    x = p9.retention_cutoff(NOW, "HOUR")
    assert rep["ok"] and r["status"] == "dropped" and rep["tables"]["ct_depth"]["status"] == "absent"
    assert db.executed == [f"ALTER TABLE bn_book_ticker DROP PARTITION WHERE ts < '{p9.iso(x)}'"]
    assert min(row[0] for row in t.rows) == x
    assert r["rows"] == 3 * 3 and r["coverage"]["ok"] and r["coverage"]["rows_fabric"] == 9
    assert all(NOW - row[0] < timedelta(hours=48) for row in t.rows)
    assert len(fab.queries) == 1                          # one hourly comparison for the whole dropped range


def test_backstop_refuses_a_table_whose_hour_is_missing_in_fabric():
    t = hour_table()
    db = FakeQdb([t])
    rep = qdb_retention.run_backstop(db, Lazy(FakeFabric(fabric_for(t, drop_hour=START + H))), ["bn_book_ticker"], NOW,
                                     out=quiet)
    r = rep["tables"]["bn_book_ticker"]
    assert not rep["ok"] and r["status"] == "refused" and "NOT covered in 1 hour" in r["reason"]
    assert db.executed == [] and len(t.rows) == 51 * 3


def test_backstop_refuses_when_fabric_is_unreachable_but_still_does_tables_without_a_copy():
    t, d = hour_table(), hour_table("dp_visibility", dedup=False)
    db = FakeQdb([t, d])
    rep = qdb_retention.run_backstop(db, Lazy(None), ["bn_book_ticker", "dp_visibility"], NOW, out=quiet)
    assert rep["tables"]["bn_book_ticker"]["status"] == "refused"
    assert rep["tables"]["dp_visibility"]["status"] == "dropped" and not rep["ok"]
    assert db.executed == [f"ALTER TABLE dp_visibility DROP PARTITION WHERE ts < '{p9.iso(p9.retention_cutoff(NOW, 'HOUR'))}'"]


def test_backstop_dry_run_checks_but_changes_nothing():
    t = hour_table()
    db = FakeQdb([t], dry_run=True)
    fab = FakeFabric(fabric_for(t))
    rep = qdb_retention.run_backstop(db, Lazy(fab), ["bn_book_ticker"], NOW, out=quiet)
    assert rep["tables"]["bn_book_ticker"]["status"] == "would_drop" and rep["ok"]
    assert db.executed == [] and len(t.rows) == 153 and fab.queries


def test_backstop_on_day_partitions_never_removes_a_row_younger_than_47h():
    for minute in range(0, 24 * 60, 37):
        now = datetime(2026, 11, 26) + timedelta(minutes=minute)
        t = Table("bn_agg_trade", "DAY", 0, True, hourly_rows(datetime(2026, 11, 22), 24 * 5))
        db = FakeQdb([t])
        before = set(t.rows)
        qdb_retention.run_backstop(db, Lazy(FakeFabric(fabric_for(t))), ["bn_agg_trade"], now, out=quiet)
        gone = before - set(t.rows)
        assert all(now - r[0] > timedelta(hours=47) for r in gone)


def test_backstop_on_hour_partitions_keeps_47h_complete_and_nothing_older_than_48h():
    for minute in range(0, 120, 7):
        now = NOW + timedelta(minutes=minute)
        t = hour_table(hours=54)
        db = FakeQdb([t])
        before = set(t.rows)
        qdb_retention.run_backstop(db, Lazy(FakeFabric(fabric_for(t))), ["bn_book_ticker"], now, out=quiet)
        gone = before - set(t.rows)
        assert all(now - r[0] > timedelta(hours=47) for r in gone)
        assert all(now - r[0] < timedelta(hours=48) for r in t.rows if r[0] <= now)


def test_backstop_nothing_to_do_and_unknown_table():
    t = hour_table(start=NOW - timedelta(hours=5), hours=5)
    u = hour_table("zz_unknown")
    db = FakeQdb([t, u])
    rep = qdb_retention.run_backstop(db, Lazy(None), ["bn_book_ticker", "zz_unknown"], NOW, out=quiet)
    assert rep["tables"]["bn_book_ticker"]["status"] == "nothing"
    assert rep["tables"]["zz_unknown"]["status"] == "refused" and db.executed == []


def test_drop_table_refuses_live_tables_and_drops_covered_retired_ones():
    live, old = hour_table(), hour_table("bn_book_ticker_old", partition="DAY", ttl=0)
    db = FakeQdb([live, old])
    fab = FakeFabric(fabric_for(old, "market.bn_book_ticker"))
    assert qdb_retention.drop_table(db, Lazy(fab), "bn_book_ticker", out=quiet)["status"] == "refused"
    rep = qdb_retention.drop_table(db, Lazy(fab), "bn_book_ticker_old", out=quiet)
    assert rep["status"] == "dropped" and db.executed == ["DROP TABLE bn_book_ticker_old"]
    assert "bn_book_ticker" in db.t and "bn_book_ticker_old" not in db.t
    assert qdb_retention.drop_table(db, Lazy(fab), "bn_book_ticker_old", out=quiet)["status"] == "absent"


def test_drop_table_refuses_when_fabric_is_short_unless_forced():
    v2 = hour_table("bn_mark_price_v2", partition="DAY", ttl=0)
    db = FakeQdb([v2])
    fab = FakeFabric(fabric_for(v2, "market.bn_mark_price", drop_hour=START))
    rep = qdb_retention.drop_table(db, Lazy(fab), "bn_mark_price_v2", out=quiet)
    assert rep["status"] == "refused" and "bn_mark_price_v2" in db.t
    rep = qdb_retention.drop_table(db, Lazy(fab), "bn_mark_price_v2", out=quiet, force_no_coverage=True)
    assert rep["status"] == "dropped"


def test_drop_ct_tick_checks_by_day_and_holds_the_backfill_lock():
    tick = Table("ct_tick", "DAY", 0, True, hourly_rows(datetime(2026, 1, 1), 24 * 3))
    db = FakeQdb([tick])
    fab = FakeFabric(dict([("market.ct_tick", [r[0] for r in tick.rows])]))
    held = []

    @contextmanager
    def lock(path, wait_s):
        held.append(path)
        yield
    rep = qdb_retention.drop_table(db, Lazy(fab), "ct_tick", out=quiet, lock=lock)
    assert rep["status"] == "dropped" and rep["unit"] == "day" and held == [qdb_retention.BACKFILL_LOCK]
    assert "DATEADD(day" in fab.queries[0]


def test_drop_table_dry_run():
    old = hour_table("bn_agg_trade_old", partition="DAY", ttl=0)
    db = FakeQdb([old], dry_run=True)
    rep = qdb_retention.drop_table(db, Lazy(FakeFabric(fabric_for(old, "market.bn_agg_trade"))), "bn_agg_trade_old",
                                   out=quiet)
    assert rep["status"] == "would_drop" and db.executed == [] and "bn_agg_trade_old" in db.t


def test_retention_main_refuses_keep_below_47h(capsys):
    assert qdb_retention.main(["--keep-h", "20"]) == 2


# --- qdb_retention --set-ttl --------------------------------------------------------------------------------------

def test_one_horizon_constant_drives_ttl_and_keep():
    assert p9.QDB_RETENTION_HOURS == 48 and p9.TTL_H == 47 and p9.KEEP_H == 47


def test_set_ttl_alters_only_hour_tables_that_differ_and_is_idempotent():
    old = Table("bn_book_ticker", "HOUR", 23, True, [])
    cur = Table("bn_agg_trade", "HOUR", 47, True, [])
    day = Table("bn_mark_price", "DAY", 0, True, [])
    db = FakeQdb([old, cur, day])
    names = ["bn_book_ticker", "bn_agg_trade", "bn_mark_price", "ct_depth"]
    rep = qdb_retention.run_set_ttl(db, names, out=quiet)
    assert rep["ok"] and [rep["tables"][t]["status"] for t in names] == ["set", "already", "not_hour", "absent"]
    assert db.executed == ["ALTER TABLE bn_book_ticker SET TTL 47 HOURS"] and old.ttl == 47 and day.ttl == 0
    again = qdb_retention.run_set_ttl(db, names, out=quiet)
    assert again["counts"] == dict(already=2, not_hour=1, absent=1) and len(db.executed) == 1


def test_set_ttl_dry_run_changes_nothing_and_a_failure_is_reported_per_table():
    t = Table("bn_book_ticker", "HOUR", 23, True, [])
    db = FakeQdb([t], dry_run=True)
    rep = qdb_retention.run_set_ttl(db, ["bn_book_ticker"], out=quiet)
    assert rep["tables"]["bn_book_ticker"]["status"] == "would_set" and rep["ok"]
    assert db.executed == [] and t.ttl == 23
    bad = FakeQdb([Table("bn_book_ticker", "HOUR", 23, True, []), Table("bn_agg_trade", "HOUR", 23, True, [])],
                  fail_on="bn_book_ticker")
    rep = qdb_retention.run_set_ttl(bad, ["bn_book_ticker", "bn_agg_trade"], out=quiet)
    assert not rep["ok"] and rep["tables"]["bn_book_ticker"]["status"] == "error" \
        and rep["tables"]["bn_agg_trade"]["status"] == "set"


def test_set_ttl_default_table_list_is_every_hot_table():
    for prefix in ("bn_", "ct_", "dp_", "at_"):
        assert any(t.startswith(prefix) for t in p9.RETENTION_TABLES)


def test_components_outside_dataplane_keep_their_copy_of_the_horizon():
    """The bot venv, binance_collector, webapp and research cannot import dataplane: their copies must agree."""
    import re
    from pathlib import Path
    from binance_collector import schema
    root = Path(__file__).resolve().parents[2]

    def num(rel, pat):
        return float(re.search(pat, (root / rel).read_text()).group(1))
    assert schema.TTL_HOURS == p9.TTL_H
    assert num("webapp/depth_source.py", r"QUESTDB_HORIZON_HOURS = (\d+)") <= p9.KEEP_H
    assert num("research/common/fabric.py", r"AUTO_FABRIC_AGE = pd\.Timedelta\(hours=(\d+)\)") < p9.KEEP_H
    assert num("webapp/status.py", r"RETENTION_TARGET_S = (\d+) \* 3600") == p9.QDB_RETENTION_HOURS
    qs = (root / "ctrader_autotrade/autotrade/qdb_source.py").read_text()
    assert float(re.search(r"RETENTION_H = ([\d.]+)", qs).group(1)) == p9.TTL_H - 1       # a partition hour of slack
    assert re.search(rf"WATERMARK_LOOKBACK_MS = {p9.QDB_RETENTION_HOURS} \* 3_600_000", qs)
    qb = (root / "ctrader_autotrade/autotrade/qdb_binance_source.py").read_text()
    assert re.search(rf"WATERMARK_LOOKBACK_MS = {p9.QDB_RETENTION_HOURS} \* 3_600_000", qb)


# --- qdb_recreate -------------------------------------------------------------------------------------------------

def test_recreate_main_honours_QUESTDB_HTTP(monkeypatch):
    """Found in the P9 rehearsal: --questdb ignored QUESTDB_HTTP, so a scratch run hit the default (production) URL."""
    seen = []

    class Boom(Exception):
        pass

    def fake_admin(url, **kw):
        seen.append(url)
        raise Boom

    monkeypatch.setattr(p9, "Admin", fake_admin)
    monkeypatch.setenv("QUESTDB_HTTP", "http://127.0.0.1:19000")
    with pytest.raises(Boom):
        qdb_recreate.main(["--table", "bn_agg_trade", "--dry-run"])
    assert seen == ["http://127.0.0.1:19000"]

SHOW_DAY = ("CREATE TABLE 'bn_book_ticker' ( \n\tts TIMESTAMP,\n\tsymbol SYMBOL CAPACITY 256 CACHE,\n\tupdate_id LONG\n) "
            "timestamp(ts) PARTITION BY DAY\nDEDUP UPSERT KEYS(ts,symbol,update_id);")


def test_hour_ttl_ddl_keeps_columns_and_keys_and_only_changes_the_partitioning():
    d = qdb_recreate.hour_ttl_ddl(SHOW_DAY, "bn_book_ticker_p9new")
    assert d.startswith("CREATE TABLE 'bn_book_ticker_p9new' (")
    assert "symbol SYMBOL CAPACITY 256 CACHE" in d
    assert "PARTITION BY HOUR TTL 47 HOURS WAL\nDEDUP UPSERT KEYS(ts,symbol,update_id)" in d and not d.endswith(";")
    assert qdb_recreate.dedup_keys(d) == ("ts", "symbol", "update_id")
    l5 = SHOW_DAY.replace("PARTITION BY DAY", "PARTITION BY HOUR TTL 47 HOURS")
    assert qdb_recreate.hour_ttl_ddl(l5, "x").count("TTL") == 1
    bypass = SHOW_DAY.replace("PARTITION BY DAY", "PARTITION BY MONTH BYPASS WAL")
    assert "PARTITION BY HOUR TTL 47 HOURS WAL\n" in qdb_recreate.hour_ttl_ddl(bypass, "x")
    nokeys = "CREATE TABLE 'dp_visibility' ( \n\tts TIMESTAMP,\n\tlatency_us LONG\n) timestamp(ts) PARTITION BY DAY;"
    assert qdb_recreate.hour_ttl_ddl(nokeys, "y").endswith("PARTITION BY HOUR TTL 47 HOURS WAL")
    with pytest.raises(ValueError):
        qdb_recreate.hour_ttl_ddl("CREATE TABLE 'z' (a LONG);", "z2")


def recreator(db, table="bn_book_ticker", active=False, **kw):
    return qdb_recreate.Recreate(db, table, out=quiet, now=lambda: NOW, unit_active=lambda u: active, **kw)


def test_recreate_all_keeps_the_last_47h_and_parks_the_rest_in_old():
    t = Table("bn_book_ticker", "DAY", 0, True, hourly_rows(datetime(2026, 11, 23), 60))
    every = list(t.rows)
    db = FakeQdb([t])
    rep = recreator(db).run("all")
    c = p9.floor_unit(NOW - timedelta(hours=47), "HOUR")
    new, old = db.t["bn_book_ticker"], db.t["bn_book_ticker_old"]
    assert (new.partition, new.ttl, new.dedup) == ("HOUR", 47, True)
    assert sorted(new.rows) == sorted(r for r in every if r[0] >= c)
    assert old.rows == every and "bn_book_ticker_p9new" not in db.t
    assert rep["status"] == "done" and rep["verify"]["rows_old"] == rep["verify"]["rows_new"] > 0
    assert db.executed[-2:] == ["RENAME TABLE 'bn_book_ticker' TO 'bn_book_ticker_old'",
                                "RENAME TABLE 'bn_book_ticker_p9new' TO 'bn_book_ticker'"]


def test_recreate_refuses_to_swap_while_the_writer_runs():
    t = Table("bn_book_ticker", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 30))
    db = FakeQdb([t])
    with pytest.raises(qdb_recreate.Abort, match="stop it first"):
        recreator(db, active=True).run("all")
    assert db.executed == []


def test_copy_while_writing_then_swap_recopies_the_hours_that_changed():
    t = Table("bn_book_ticker", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 36))
    db = FakeQdb([t])
    recreator(db, active=True).run("copy")              # the writer may run during the copy
    assert "bn_book_ticker_p9new" in db.t and "bn_book_ticker_old" not in db.t
    t.add((datetime(2026, 11, 25, 11, 55), "X", 99901))   # a late row into a copied hour
    t.add((datetime(2026, 11, 25, 12, 25), "X", 99902))   # a new row
    r = recreator(db)
    r.run("swap")
    new = db.t["bn_book_ticker"]
    assert (datetime(2026, 11, 25, 11, 55), "X", 99901) in new.rows and (datetime(2026, 11, 25, 12, 25), "X", 99902) in new.rows
    recopies = [s for s in db.executed if s.startswith("INSERT") and "ts >= '2026-11-25T11:00" in s]
    assert len(recopies) == 2                           # once in the copy, once for the late row


def test_copy_step_needs_dedup_keys_and_existing_old_or_staging_blocks():
    d = Table("dp_visibility", "DAY", 0, False, hourly_rows(datetime(2026, 11, 24), 30))
    db = FakeQdb([d])
    with pytest.raises(qdb_recreate.Abort, match="no DEDUP"):
        recreator(db, "dp_visibility").run("copy")
    recreator(db, "dp_visibility").run("all")           # all-at-once is fine with the writer stopped
    assert db.t["dp_visibility"].partition == "HOUR" and not db.t["dp_visibility"].dedup
    t = Table("bn_mark_price", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 30))
    o = Table("bn_mark_price_old", "DAY", 0, True, [])
    db = FakeQdb([t, o])
    with pytest.raises(qdb_recreate.Abort, match="bn_mark_price_old exists"):
        recreator(db, "bn_mark_price").run("all")
    already = Table("bn_book_l5", "HOUR", 47, True, [])
    with pytest.raises(qdb_recreate.Abort, match="already"):
        recreator(FakeQdb([already]), "bn_book_l5").run("all")


def test_failed_second_rename_restores_the_original_name():
    t = Table("bn_agg_trade", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 30))
    db = FakeQdb([t], fail_on="RENAME TABLE 'bn_agg_trade_p9new'")
    with pytest.raises(qdb_recreate.Abort, match="rename"):
        recreator(db, "bn_agg_trade").run("all")
    assert db.t["bn_agg_trade"] is t and "bn_agg_trade_old" not in db.t


def test_at_tables_hold_the_cron_lock_instead_of_a_unit_check():
    t = Table("at_fill", "MONTH", 0, True, hourly_rows(datetime(2026, 11, 20), 24 * 5 + 12))
    db = FakeQdb([t])
    held = []

    @contextmanager
    def lock(path, wait_s):
        held.append(path)
        yield

    def no_unit(u):
        raise AssertionError("no unit check for at_*")
    qdb_recreate.Recreate(db, "at_fill", out=quiet, now=lambda: NOW, unit_active=no_unit, lock=lock).run("all")
    assert held == [p9.TW_LOCK] and db.t["at_fill"].partition == "HOUR"


def test_lock_file_override_replaces_the_cron_lock_for_rehearsals():
    t = Table("at_fill", "MONTH", 0, True, hourly_rows(datetime(2026, 11, 20), 24 * 5 + 12))
    db = FakeQdb([t])
    held = []

    @contextmanager
    def lock(path, wait_s):
        held.append(path)
        yield
    qdb_recreate.Recreate(db, "at_fill", out=quiet, now=lambda: NOW, lock=lock, lock_file="/tmp/rehearsal.lock").run("all")
    assert held == ["/tmp/rehearsal.lock"]


def test_recreate_dry_run_executes_nothing_but_lists_the_statements():
    t = Table("bn_book_ticker", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 30))
    db = FakeQdb([t], dry_run=True)
    rep = recreator(db, active=True).run("all")
    assert db.executed == [] and rep["status"] == "dry_run"
    kinds = [s.split()[0] for s in rep["sql"]]
    assert kinds[0] == "CREATE" and kinds[-2:] == ["RENAME", "RENAME"] and "INSERT" in kinds


# --- check_p9 -----------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _repo_with_shipped_configs(tmp_path, monkeypatch):
    """check_readers reads the bots' config*.toml under <repo>/ctrader_autotrade: use the test copies of the shipped
    configs (the live files are moved away when an instance is deleted from the admin page)."""
    import shutil
    from pathlib import Path
    repo = tmp_path / "repo"
    shutil.copytree(Path(check_p9.REPO) / "ctrader_autotrade" / "tests" / "fixtures" / "shipped",
                    repo / "ctrader_autotrade")
    for rel in ("webapp/depth_source.py", "research/common/fabric.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(Path(check_p9.REPO) / rel, repo / rel)
    monkeypatch.setattr(check_p9.check_readers, "__defaults__", (repo,))


def p9cfg(**kw):
    d = dict(tables=("bn_book_ticker", "bn_agg_trade", "dp_gap", "at_fill"), checks=list(check_p9.ALL_CHECKS),
             days=4.0, slack_min=10.0, allow_retired=False, questdb="http://fake")
    d.update(kw)
    return argparse.Namespace(**d)


def healthy():
    """After P9: HOUR TTL tables holding the last 47 h; Fabric holds 5 days of the continuous streams."""
    first = p9.retention_cutoff(NOW, "HOUR")
    bt = Table("bn_book_ticker", "HOUR", 47, True, hourly_rows(first, 47, symbol="BTCUSDT"))
    ag = Table("bn_agg_trade", "HOUR", 47, True, hourly_rows(first, 47))
    gap = Table("dp_gap", "HOUR", 47, True, [])
    fill = Table("at_fill", "HOUR", 47, True, hourly_rows(first + 5 * H, 2))
    fab = dict([("market.bn_book_ticker", [r[0] for r in hourly_rows(first - 72 * H, 120, symbol="BTCUSDT")]),
                ("market.bn_agg_trade", [r[0] for r in hourly_rows(first - 72 * H, 120)]),
                ("trading.at_fill", [r[0] for r in fill.rows])])
    return [bt, ag, gap, fill], fab


def test_check_p9_passes_on_a_healthy_hot_store():
    tables, fab = healthy()
    rep = check_p9.run_checks(p9cfg(), FakeQdb(tables), FakeFabric(fab), NOW, quiet, unit_active=lambda u: True)
    assert rep["ok"], rep["checks"]
    bots = rep["details"]["readers"]["bots"]
    bn = [b for b in bots.values() if b["source"].startswith("questdb")]
    assert bn and all(b["needed_h"] <= 47 for b in bn) and bn[0]["needed_h"] == 16.5
    assert all(b["ok"] for b in bots.values())
    assert rep["details"]["writers"]["ctrader_backfill BACKFILL_QDB default"] is True


def test_check_p9_fails_on_day_tables_old_partitions_retired_tables_and_fabric_holes():
    tables, fab = healthy()
    tables[1] = Table("bn_agg_trade", "DAY", 0, True, hourly_rows(NOW - timedelta(hours=60), 60))
    tables.append(Table("bn_book_ticker_v2", "DAY", 0, True, []))
    tables.append(Table("ct_tick", "DAY", 0, True, []))
    first = p9.retention_cutoff(NOW, "HOUR")
    fab["market.bn_book_ticker"] = [t for t in fab["market.bn_book_ticker"] if p9.floor_unit(t, "HOUR") != first - 3 * H]
    rep = check_p9.run_checks(p9cfg(), FakeQdb(tables), FakeFabric(fab), NOW, quiet, unit_active=lambda u: False)
    c = rep["checks"]
    assert not rep["ok"] and not c["shape"] and not c["age"] and not c["retired"] and not c["coverage"]
    assert not c["timer"]
    assert rep["details"]["retired"] == ["bn_book_ticker_v2", "ct_tick"]
    assert rep["details"]["coverage"]["bn_book_ticker"]["dropped"]["n_empty"] == 1
    # ct_tick still present: the backfill's auto default is still on, which is correct before the drop
    assert rep["details"]["writers"]["ctrader_backfill BACKFILL_QDB default"] is True
    rep = check_p9.run_checks(p9cfg(allow_retired=True, checks=["retired"]), FakeQdb(tables), None, NOW, quiet)
    assert rep["ok"]


def test_check_p9_coverage_flags_an_hour_fabric_lacks_while_questdb_still_has_it():
    tables, fab = healthy()
    first = p9.retention_cutoff(NOW, "HOUR")
    fab["market.bn_agg_trade"] = [t for t in fab["market.bn_agg_trade"] if p9.floor_unit(t, "HOUR") != first + 2 * H]
    rep = check_p9.run_checks(p9cfg(checks=["coverage"]), FakeQdb(tables), FakeFabric(fab), NOW, quiet)
    assert not rep["ok"] and not rep["details"]["coverage"]["bn_agg_trade"]["in_questdb"]["ok"]


def test_writers_create_hour_ttl_tables():
    from binance_collector.schema import TABLES
    from dataplane.qdb_writer import DP_DDL, ddl_statements, load_config
    assert all("PARTITION BY HOUR TTL 47 HOURS WAL" in d for d in TABLES.values())
    assert all("PARTITION BY HOUR TTL 47 HOURS WAL" in d.format(t="x") for d in DP_DDL.values())
    assert all("PARTITION BY HOUR TTL 47 HOURS WAL" in d for _, d in ddl_statements(load_config(dict())))


def test_readers_tell_a_young_symbol_from_a_retention_cut():
    first = p9.retention_cutoff(NOW, "HOUR")
    young = Table("bn_book_ticker", "HOUR", 47, True,
                  hourly_rows(first, 47, symbol="XAUUSDT") + hourly_rows(NOW - 10 * H, 10, symbol="BTCUSDT"))
    rep = check_p9.run_checks(p9cfg(checks=["readers"]), FakeQdb([young]), None, NOW, quiet)
    assert rep["ok"] and "not a retention effect" in rep["details"]["readers"]["bots"]["ax5m-bn"]["note"]
    cut = Table("bn_book_ticker", "HOUR", 47, True, hourly_rows(NOW - 10 * H, 10, symbol="BTCUSDT"))
    rep = check_p9.run_checks(p9cfg(checks=["readers"]), FakeQdb([cut]), None, NOW, quiet)
    assert not rep["ok"] and not rep["details"]["readers"]["bots"]["ax5m-bn"]["ok"]


def test_rerunning_a_finished_table_is_already_done_for_every_step():
    t = Table("bn_mark_price", "DAY", 0, True, hourly_rows(datetime(2026, 11, 24), 30))
    db = FakeQdb([t])
    recreator(db, "bn_mark_price").run("all")
    n = len(db.executed)
    for step in ("copy", "swap", "all"):
        with pytest.raises(qdb_recreate.AlreadyDone):
            recreator(db, "bn_mark_price").run(step)
    assert len(db.executed) == n

"""Gate checker of phase P9 (docs/DATA_PLATFORM.md sections 3.3, 10, 11 D8): QuestDB is a <= 48 h hot store (QDB_RETENTION_HOURS).

    python -m dataplane.check_p9 [--days 7] [--slack-min 10] [--checks a,b] [--allow-retired] [--json]

Checks (all by default):
  shape      every listed table that exists is PARTITION BY HOUR TTL 47 HOURS WAL
  age        the oldest partition of every listed table starts less than 48 h ago (+ --slack-min, the backstop
             period: an idle table can be at most one timer period past 48 h before the next run)
  retired    ct_tick, ct_backfill_log, bn_depth_update, bn_book_l2 and every <t>_v2 / <t>_old / <t>_p9new are gone
             (--allow-retired reports them without failing, for use during the migration)
  coverage   Fabric holds what QuestDB no longer has: (a) for every hour QuestDB still has, count(Fabric) is at
             least count(QuestDB) (completed hours only); (b) for the continuous 24/7 streams (bn_book_ticker,
             bn_agg_trade, bn_book_l5, bn_mark_price) every hour of the last --days days before QuestDB's oldest
             hour has rows in Fabric, i.e. no hour that left QuestDB is missing from Fabric
  readers    data readers fit in 47 h: bots on [data] source questdb_* need max(warmup_hours, history) <= 47 h
             and QuestDB holds that much for their symbol (ax5m-bn: 150 bars x 5 min + 240 min = 16.5 h; ax1h: 34 h); bots on
             kql are unaffected (Eventhouse); webapp QUESTDB_HORIZON_HOURS and research AUTO_FABRIC_AGE are
             at most 47 h
  writers    the code that (re)creates tables makes them HOUR TTL 47 (binance_collector.schema, qdb-writer dp_*,
             trade_warehouse sync), and the cTrader backfill resolves BACKFILL_QDB to off when ct_tick is absent
  timer      dataplane-qdb-retention.timer is active (systemctl)

Exit 0 pass, 1 a check failed, 2 the check could not run. Read-only on QuestDB and Fabric.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from datetime import timedelta

from . import p9

ALL_CHECKS = ("shape", "age", "retired", "coverage", "readers", "writers", "timer")
CONTINUOUS = ("bn_book_ticker", "bn_agg_trade", "bn_book_l5", "bn_mark_price")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# fallback when ctrader_autotrade cannot be imported: (history bars, slot minutes, VAP minutes) per timeframe
TF_FALLBACK = {"5m": (150, 5, 240), "1m": (120, 1, 60), "15m": (48, 15, 240), "30m": (36, 30, 240),
               "1h": (30, 60, 240)}


def retired_tables(names):
    return sorted(n for n in names if n in p9.FABRIC_ONLY or n in p9.LEGACY
                  or n.endswith(("_v2", p9.OLD_SUFFIX, p9.STAGING_SUFFIX, p9.ROLLBACK_SUFFIX)))


def check_shape_age(db, tables, now, slack_min, out):
    shape, age = {}, {}
    for t in tables:
        info = p9.table_info(db, t)
        if info is None:
            continue
        ok = p9.is_hour_ttl(info)
        shape[t] = dict(ok=ok, partition=info["partition"], ttl=f"{info['ttl_value']} {info['ttl_unit']}",
                        wal=info["wal"])
        first = p9.oldest(p9.partitions(db, t))
        hours = None if first is None else (now - first).total_seconds() / 3600
        aok = hours is None or hours < p9.QDB_RETENTION_HOURS + slack_min / 60
        age[t] = dict(ok=aok, oldest_partition=first and p9.iso(first), age_h=hours and round(hours, 2))
        out(f"{t:<22} {info['partition']:<6} ttl {shape[t]['ttl']:<9} {'OK ' if ok else 'BAD'}  oldest partition "
            f"{age[t]['oldest_partition'] or '-'} ({'-' if hours is None else f'{hours:.1f} h'}) {'OK' if aok else 'TOO OLD'}")
    return shape, age


def check_retired(db, out):
    names = [r[0] for r in db.q("SELECT table_name FROM tables()")]
    left = retired_tables(names)
    out("retired tables still present: " + (", ".join(left) if left else "none"))
    return left


def check_coverage(db, fab, tables, now, days, out):
    """(a) hours still in QuestDB: Fabric has at least as many rows; (b) continuous streams: no empty Fabric hour
    between the first Fabric hour of the window and QuestDB's oldest hour."""
    res = {}
    hi = p9.floor_unit(now - timedelta(minutes=10), "HOUR")      # completed hours, shipped (60 s) / synced (5 min)
    for t in tables:
        try:
            ftab = p9.coverage_of(t)
        except KeyError:
            continue
        if ftab is None or p9.table_info(db, t) is None:
            continue
        first = p9.oldest(p9.partitions(db, t))
        r = dict(fabric_table=ftab)
        if first is not None and first < hi:
            cov = p9.check_coverage(db, fab, t, ftab, first, hi, "hour")
            r["in_questdb"] = cov.as_dict()
            r["ok"] = cov.ok
            out(f"{t:<22} hours in QuestDB: {cov.summary()}")
        else:
            r["ok"] = True
        if t in CONTINUOUS and first is not None:
            lo = p9.floor_unit(now - timedelta(days=days), "HOUR")
            if lo < first:
                try:
                    f = p9.fabric_buckets(fab, ftab, lo, first, "hour")
                except Exception as e:                       # noqa: BLE001
                    r["ok"] = False
                    r["dropped"] = dict(error=f"{type(e).__name__}: {str(e)[:200]}")
                    out(f"{t:<22} dropped hours: Fabric query FAILED {r['dropped']['error']}")
                    res[t] = r
                    continue
                have = sorted(h for h, n in f.items() if n > 0)
                start = have[0] if have else first
                gaps = [h for h in p9.hours(start, first) if f.get(h, 0) == 0]
                r["dropped"] = dict(window=[p9.iso(start), p9.iso(first)], hours=len(list(p9.hours(start, first))),
                                    empty_hours=[p9.iso(h) for h in gaps[:50]], n_empty=len(gaps))
                r["ok"] = r["ok"] and not gaps
                out(f"{t:<22} hours that left QuestDB ({p9.iso(start)} .. {p9.iso(first)}): "
                    + ("all in Fabric" if not gaps else f"{len(gaps)} hour(s) EMPTY in Fabric, e.g. "
                       + ", ".join(f"{h:%m-%dT%H}" for h in gaps[:5])))
        res[t] = r
    return res


def _toml(path):
    import tomllib
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def history_hours(tf_key, warmup_h):
    try:
        sys.path.insert(0, os.path.join(REPO, "ctrader_autotrade"))
        from autotrade import timeframe as T           # noqa: N812
        tf = T.get(tf_key)
        hist = tf.history_minutes(tf.history_bars) / 60
    except Exception:                                   # noqa: BLE001 - fall back to the pinned numbers
        bars, slot, vap = TF_FALLBACK[tf_key]
        hist = (bars * slot + vap) / 60
    return max(float(warmup_h), hist)


def check_readers(db, now, out, repo=REPO):
    res = dict(bots={}, ok=True)
    for path in sorted(glob.glob(os.path.join(repo, "ctrader_autotrade", "config*.toml"))):
        cfg = _toml(path)
        data = cfg.get("data", {})
        src = str(data.get("source", "kql"))
        tf = str(cfg.get("instance", {}).get("timeframe", "5m"))
        warm = cfg.get("strategy", {}).get("warmup_hours", cfg.get("warmup_hours", 9))
        name = cfg.get("instance", {}).get("name", os.path.basename(path))
        need = history_hours(tf, warm)
        r = dict(config=os.path.basename(path), source=src, timeframe=tf, needed_h=round(need, 2))
        if src.startswith("questdb"):
            r["ok"] = need <= p9.KEEP_H
            sym = data.get("binance_symbol")
            if sym and p9.table_info(db, "bn_book_ticker") is not None:
                first = db.q(f"SELECT min(ts) FROM bn_book_ticker WHERE symbol = '{sym}'")[0][0]
                first = p9.parse_qts(first)
                have = None if first is None else (now - first).total_seconds() / 3600
                r["questdb_hours"] = have and round(have, 2)
                if have is not None and have < need:
                    # short because the symbol is collected only since then (not retention): the bot waits for its
                    # warm-up (data_start_ms); short because the table holds less: retention cut it -> fail
                    table_first = p9.oldest(p9.partitions(db, "bn_book_ticker"))
                    young = table_first is not None and first - table_first > timedelta(hours=1)
                    r["note"] = (f"{sym} collected only since {p9.iso(first)} (table from "
                                 f"{table_first and p9.iso(table_first)}): not a retention effect" if young else
                                 "the table holds less than the warm-up needs")
                    r["ok"] = r["ok"] and young
                else:
                    r["ok"] = r["ok"] and have is not None
            out(f"bot {name:<10} source {src:<16} needs {need:.1f} h of QuestDB (holds 47 h; {sym} has "
                f"{r.get('questdb_hours')} h) -> {'OK' if r['ok'] else 'FAIL'}"
                + (f" ({r['note']})" if r.get("note") else ""))
        else:
            r["ok"] = True
            out(f"bot {name:<10} source {src:<16} warm-up {need:.1f} h from KQL (Eventhouse): unaffected")
        res["bots"][name] = r
        res["ok"] = res["ok"] and r["ok"]
    for label, rel, pat in (("webapp QUESTDB_HORIZON_HOURS", "webapp/depth_source.py",
                             r"QUESTDB_HORIZON_HOURS\s*=\s*(\d+)"),
                            ("research AUTO_FABRIC_AGE", "research/common/fabric.py",
                             r"AUTO_FABRIC_AGE\s*=\s*pd\.Timedelta\(hours=(\d+)\)")):
        try:
            with open(os.path.join(repo, rel)) as fh:
                m = re.search(pat, fh.read())
            h = int(m.group(1)) if m else None
        except OSError:
            h = None
        ok = h is not None and h <= p9.KEEP_H
        res[label] = dict(hours=h, ok=ok)
        res["ok"] = res["ok"] and ok
        out(f"{label}: {h} h -> {'OK' if ok else 'FAIL (must be <= 47)'}")
    return res


def check_writers(db, out, qdb_url="http://127.0.0.1:9000"):
    want = f"PARTITION BY HOUR TTL {p9.TTL_H} HOURS"
    res = {}
    from binance_collector.schema import TABLES
    from tools.trade_warehouse.sync import AT_PARTITION
    from .qdb_writer import DP_DDL
    res["binance_collector.schema"] = all(want in d for d in TABLES.values())
    res["qdb_writer.DP_DDL"] = all(want in d for d in DP_DDL.values())
    res["trade_warehouse.sync"] = AT_PARTITION.startswith(want)
    try:
        from tools.ctrader_backfill.sinks import qdb_enabled
        absent = p9.table_info(db, "ct_tick") is None
        # the cron sets no BACKFILL_QDB: the auto default must follow the table (probe = this QuestDB)
        on = qdb_enabled(qdb_url, env=dict(), probe=lambda _u: not absent)
        res["ctrader_backfill BACKFILL_QDB default"] = (not on) if absent else True
        out(f"ctrader_backfill: ct_tick {'absent' if absent else 'present'}, BACKFILL_QDB unset resolves to "
            f"{'on' if on else 'off'}")
    except Exception as e:                              # noqa: BLE001
        res["ctrader_backfill BACKFILL_QDB default"] = False
        out(f"ctrader_backfill check failed: {e!r}")
    for k, v in res.items():
        if k.startswith("ctrader"):
            continue
        out(f"{k:<26} creates HOUR TTL 47 tables: {'OK' if v else 'NO'}")
    return res


def run_checks(cfg, db=None, fab=None, now=None, out=print, unit_active=p9.unit_active):
    db = db or p9.Admin(cfg.questdb, dry_run=True, log=out)
    now = now or p9.utcnow()
    tables = [t for t in cfg.tables]
    report = dict(now=p9.iso(now), checks={}, details={})
    c = report["checks"]
    out(f"check_p9 at {p9.iso(now)}")
    if "shape" in cfg.checks or "age" in cfg.checks:
        shape, age = check_shape_age(db, tables, now, cfg.slack_min, out)
        report["details"].update(shape=shape, age=age)
        if "shape" in cfg.checks:
            c["shape"] = bool(shape) and all(v["ok"] for v in shape.values())
        if "age" in cfg.checks:
            c["age"] = all(v["ok"] for v in age.values())
    if "retired" in cfg.checks:
        left = check_retired(db, out)
        report["details"]["retired"] = left
        c["retired"] = not left or cfg.allow_retired
    if "coverage" in cfg.checks:
        if fab is None:
            fab = p9.open_fabric()
        cov = check_coverage(db, fab, tables, now, cfg.days, out)
        report["details"]["coverage"] = cov
        c["coverage"] = all(v["ok"] for v in cov.values())
    if "readers" in cfg.checks:
        rd = check_readers(db, now, out)
        report["details"]["readers"] = rd
        c["readers"] = rd["ok"]
    if "writers" in cfg.checks:
        wr = check_writers(db, out, cfg.questdb)
        report["details"]["writers"] = wr
        c["writers"] = all(wr.values())
    if "timer" in cfg.checks:
        on = unit_active("dataplane-qdb-retention.timer")
        report["details"]["timer"] = on
        c["timer"] = on
        out(f"dataplane-qdb-retention.timer: {'active' if on else 'NOT active'}")
    failed = [k for k, v in c.items() if not v]
    report["ok"] = not failed
    out("RESULT: " + ("PASS" if not failed else "FAIL (" + ", ".join(failed) + ")"))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dataplane.check_p9", description=__doc__.split("\n\n")[0])
    ap.add_argument("--tables", default=",".join(p9.RETENTION_TABLES))
    ap.add_argument("--checks", default=",".join(ALL_CHECKS))
    ap.add_argument("--days", type=float, default=7.0, help="coverage (b): how far back to look for dropped hours")
    ap.add_argument("--slack-min", type=float, default=10.0, help="age: the backstop timer period")
    ap.add_argument("--allow-retired", action="store_true", help="retired tables still present do not fail the gate")
    ap.add_argument("--questdb", default=os.environ.get("QUESTDB_HTTP", "http://127.0.0.1:9000"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    checks = [x.strip() for x in a.checks.split(",") if x.strip()]
    bad = [x for x in checks if x not in ALL_CHECKS]
    if bad:
        print(f"unknown checks {bad}; choose from {', '.join(ALL_CHECKS)}", file=sys.stderr)
        return 2
    cfg = argparse.Namespace(tables=p9.parse_tables(a.tables), checks=checks, days=a.days, slack_min=a.slack_min,
                             allow_retired=a.allow_retired, questdb=a.questdb)
    try:
        report = run_checks(cfg, out=(lambda *_: None) if a.json else print)
    except Exception as e:                              # noqa: BLE001
        print(f"check failed to run: {e!r}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report, default=str))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

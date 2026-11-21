"""Gate checker of phase P4 (docs/DATA_PLATFORM.md section 10): hourly row counts of QuestDB bn_* against Fabric
market.* for the same hours, plus the forced-stop catch-up test.

    python -m dataplane.check_p4 --hours 72 [--suffix ""] [--since ISO] [--tables bn_book_ticker,...]

counts   per table and per hour, count(QuestDB bn_x<suffix>) == count(Fabric market.bn_x). The window is
         [end - hours, end) with end = now - (SHIP_INTERVAL_S + --margin-s), rounded down to the minute, so
         batches not yet shipped do not count. Both sides use the same [start, end).
offset   meta.ship_offset per stream (informational; OPS can be quiet for hours).
--since  the forced-stop catch-up test: `systemctl stop dataplane-fabric-shipper` at ISO, start it again later.
         The window starts at ISO and per-minute counts are compared too (a stop shows as minutes where Fabric
         is short); it requires every minute equal and MD_BINANCE last_ts within --lag-s of the window end.
Tables absent in QuestDB are left out (bn_book_l5 starts at the 2026-11-21 switch). Fabric is read with the repo
service principal (.env parsed in-process). Exit 0 pass, 1 mismatch, 2 the check failed to run.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from .check_p3 import Qdb, iso
from .fabric_shipper import STREAM_TABLES

BN_TABLES = tuple(t for s in ("MD_BINANCE", "OPS") for t in STREAM_TABLES[s])


def parse_ts(text):
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).replace(microsecond=0)


def lit(t):
    return f"CAST('{t:%Y-%m-%dT%H:%M:%S}' AS datetime2(6))"


def qdb_counts(db, table, a, b, unit):
    """{bucket start (naive UTC datetime): count} from QuestDB (SAMPLE BY 1h / 1m)."""
    by = "1h" if unit == "hour" else "1m"
    rows = db.q(f"SELECT ts, count() FROM {table} WHERE ts >= '{iso(a)}' AND ts < '{iso(b)}' SAMPLE BY {by}")
    return {datetime.strptime(r[0][:19], "%Y-%m-%dT%H:%M:%S"): r[1] for r in rows}


def fabric_counts(fab, table, a, b, unit, schema="market"):
    """Same buckets from Fabric. a, b are naive UTC datetimes."""
    base = "CAST('19700101' AS datetime2(6))"
    bucket = f"DATEADD({unit}, DATEDIFF({unit}, {base}, ts), {base})"
    rows = fab.query(f"SELECT {bucket} AS h, COUNT_BIG(*) FROM {schema}.{table} "
                     f"WHERE ts >= {lit(a)} AND ts < {lit(b)} GROUP BY {bucket}")
    return {r[0].replace(microsecond=0): int(r[1]) for r in rows}


def compare(q, f):
    """-> (rows_q, rows_f, [(bucket, q, f)] mismatches, buckets compared)."""
    keys = sorted(set(q) | set(f))
    bad = [(k, q.get(k, 0), f.get(k, 0)) for k in keys if q.get(k, 0) != f.get(k, 0)]
    return sum(q.values()), sum(f.values()), bad, len(keys)


def run_checks(cfg, db=None, fab=None, now=None, out=print):
    db = db or Qdb(cfg.questdb_http)
    if fab is None:
        from tools.fabric_sink.config import load_config
        from tools.fabric_sink.db import Fabric
        fab = Fabric(load_config(), log=lambda *_: None)
    now = now or datetime.now(timezone.utc)
    end = (now - timedelta(seconds=cfg.interval_s + cfg.margin_s)).replace(second=0, microsecond=0, tzinfo=None)
    start = parse_ts(cfg.since).replace(tzinfo=None) if cfg.since else end - timedelta(hours=cfg.hours)
    start = start.replace(second=0, microsecond=0)
    a, b = start.replace(tzinfo=timezone.utc), end.replace(tzinfo=timezone.utc)
    report = {"window": [iso(a), iso(b)], "suffix": cfg.suffix, "tables": {}}
    out(f"window {iso(a)} .. {iso(b)}  ({(end - start).total_seconds() / 3600:.1f} h)  "
        f"QuestDB suffix {cfg.suffix!r}, Fabric schema {cfg.schema}")
    for t in cfg.tables:
        qt = f"{t}{cfg.suffix}"
        if not db.exists(qt):
            out(f"not compared (absent in QuestDB): {qt}")
            continue
        res = {}
        for unit in (("hour", "minute") if cfg.since else ("hour",)):
            rq, rf, bad, n = compare(qdb_counts(db, qt, a, b, unit),
                                     fabric_counts(fab, t, start, end, unit, cfg.schema))
            res[unit] = {"rows_questdb": rq, "rows_fabric": rf, "buckets": n, "mismatches": len(bad),
                         "examples": [(iso(k.replace(tzinfo=timezone.utc)), x, y) for k, x, y in bad[:10]]}
        report["tables"][t] = res
        h = res["hour"]
        out(f"{t:<20} rows {h['rows_questdb']:>11} / {h['rows_fabric']:>11}  hours {h['buckets']:>4}  "
            f"{'OK' if not h['mismatches'] else 'MISMATCH %d h' % h['mismatches']}")
        for unit, r in res.items():
            for k, x, y in r["examples"][:5]:
                out(f"    {unit} {k}: questdb={x} fabric={y}")
        if "minute" in res:
            m = res["minute"]
            out(f"    minutes {m['buckets']}  mismatching {m['mismatches']}")
    report["offset"] = {}
    try:
        offs = fab.query(f"SELECT stream, consumer, last_seq, last_ts, [rows], updated_at FROM {cfg.meta_schema}.ship_offset")
    except Exception as e:      # the shipper has not run yet: the table is created at its first start
        out(f"ship_offset unavailable: {str(e)[:120]}")
        offs = []
    for stream, cons, seq, last_ts, nrows, upd in offs:
        age = (now.replace(tzinfo=None) - upd).total_seconds()
        lag = (end - last_ts).total_seconds() if last_ts else None
        report["offset"][f"{stream}/{cons}"] = {"last_seq": seq, "last_ts": str(last_ts), "rows": nrows,
                                                "updated_age_s": round(age), "end_minus_last_ts_s": lag}
        out(f"ship_offset {stream}/{cons}: seq {seq} last_ts {last_ts} rows {nrows} updated {age:.0f}s ago")
    report["checks"] = {"counts": all(r["hour"]["mismatches"] == 0 for r in report["tables"].values())}
    if cfg.since:
        mins = all(r["minute"]["mismatches"] == 0 for r in report["tables"].values())
        md = next((v for k, v in report["offset"].items() if k.startswith("MD_BINANCE/")), {})
        lag = md.get("end_minus_last_ts_s")
        caught = lag is not None and lag <= cfg.lag_s
        report["checks"]["catch_up"] = mins and caught
        out(f"catch-up since {cfg.since}: minute counts {'equal' if mins else 'DIFFER'}, MD_BINANCE last_ts "
            f"{'within' if caught else 'NOT within'} {cfg.lag_s:.0f}s of the window end "
            f"-> {'OK' if mins and caught else 'FAIL'}")
    failed = [k for k, v in report["checks"].items() if v is False]
    report["ok"] = not failed and bool(report["tables"])
    out("RESULT: " + ("PASS" if report["ok"] else "FAIL (" + (", ".join(failed) or "no table compared") + ")"))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.check_p4", description=__doc__.split("\n\n")[0])
    ap.add_argument("--hours", type=float, default=72.0)
    ap.add_argument("--since", help="window start (ISO, UTC); also runs the per-minute forced-stop catch-up test")
    ap.add_argument("--suffix", default="", help="QuestDB table suffix (the writer's TABLE_SUFFIX; empty after the P3 cutover)")
    ap.add_argument("--questdb", default="http://127.0.0.1:9000")
    ap.add_argument("--schema", default="market", help="Fabric schema of the shipped tables")
    ap.add_argument("--meta-schema", default="meta")
    ap.add_argument("--margin-s", type=float, default=60.0, help="extra seconds left out beyond SHIP_INTERVAL_S")
    ap.add_argument("--lag-s", type=float, default=300.0, help="catch-up: max age of MD_BINANCE last_ts vs window end")
    ap.add_argument("--tables", default=",".join(BN_TABLES))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = argparse.Namespace(hours=a.hours, since=a.since, suffix=a.suffix, questdb_http=a.questdb, schema=a.schema,
                             meta_schema=a.meta_schema, margin_s=a.margin_s, lag_s=a.lag_s,
                             interval_s=float(os.environ.get("SHIP_INTERVAL_S", 60)),
                             tables=[t.strip() for t in a.tables.split(",") if t.strip()])
    try:
        report = run_checks(cfg, out=(lambda *_: None) if a.json else print)
    except Exception as e:
        print(f"check failed to run: {e!r}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report, default=str))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

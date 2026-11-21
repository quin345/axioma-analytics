"""Gate checker of phase P3 (docs/DATA_PLATFORM.md section 10): bn_* (collector -> QuestDB directly)
against bn_*_v2 (collector -> bus -> qdb-writer) over a window.

    python -m dataplane.check_p3 --hours 48 [--suffix _v2] [--require-restarts] [--skip SYMBOL:table]

Checks (all on by default, --checks counts,keys,visibility,gaps,restarts to select):
  counts      per table and per minute, count(bn_x) == count(bn_x_v2)
  keys        the dedup key sets are equal (SQL EXCEPT in both directions, one chunk of --chunk-min
              minutes at a time so the server never holds more than one chunk)
  visibility  p50 / p99 of (row queryable - recv_ts) from the writer's probes (dp_visibility) < --p99-ms
  gaps        no (run, pseq) gap confirmed by the writer (dp_gap) in the window
  restarts    informational: collector starts (bn_collector_event kind=start) and writer starts
              (dp_writer_event) in the window; with --require-restarts at least one of each is needed
              (the gate wants a collector restart and a writer restart inside the compared window)

--skip SYMBOL:table,... (default: env QDB_SKIP, the writer's setting) leaves those rows out of counts and
keys on BOTH sides, for symbols/tables the collector (QDB_SKIP_TABLES) and the writer (QDB_SKIP) do not
write to QuestDB; every other symbol of that table is still compared. Since 2026-11-21 no skip is
needed: bn_depth_update / bn_book_l2 are no longer written (and no longer in the compared table list),
bn_book_l5 starts at the switch, so start the window there with --since. --skip-tables drops a whole table.

The window is [end - hours, end) with end = now - --margin-s (rounded down to a minute), so rows still
in flight do not count. Exit code 0 all checks pass, 1 a check failed, 2 the check itself failed.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

from binance_collector.schema import TABLES
from .qdb_writer import parse_skip
from .rows import KEYS

# key columns per logical table; the collector-event table has no dedup keys, its natural key is the row
CHECK_KEYS = {t: tuple(KEYS[t]) for t in TABLES if KEYS.get(t)}
CHECK_KEYS["bn_collector_event"] = ("ts", "symbol", "kind", "detail")

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def percentile(sorted_vals, p):
    if not sorted_vals:
        return None
    return sorted_vals[min(len(sorted_vals) - 1, int(len(sorted_vals) * p))]


class Qdb:
    def __init__(self, base, timeout=600):
        self.base, self.timeout = base.rstrip("/"), timeout
        self.s = requests.Session()

    def q(self, sql):
        r = self.s.get(self.base + "/exec", params={"query": sql}, timeout=self.timeout)
        body = r.json()
        if "error" in body:
            raise RuntimeError(f"{body['error']} :: {sql[:200]}")
        return body.get("dataset", [])

    def exists(self, table):
        return bool(self.q(f"SELECT table_name FROM tables() WHERE table_name = '{table}'"))


def skip_filter(cfg, logical):
    """' AND symbol NOT IN (...)' for the symbols skipped in this table (cfg.skip), else ''."""
    syms = sorted(s for s, t in getattr(cfg, "skip", ()) if t == logical)
    return " AND symbol NOT IN (" + ", ".join(f"'{s}'" for s in syms) + ")" if syms else ""


def minute_counts(db, table, a, b, extra=""):
    rows = db.q(f"SELECT ts, count() FROM {table} WHERE ts >= '{iso(a)}' AND ts < '{iso(b)}'{extra} SAMPLE BY 1m")
    return {r[0]: r[1] for r in rows}


def check_counts_and_keys(db, cfg, tables, start, end, do_counts, do_keys, progress):
    out = {}
    for t in tables:
        v1, v2 = f"{cfg.v1_prefix}{t}{cfg.v1_suffix}", f"{cfg.prefix}{t}{cfg.suffix}"
        res = {"v1": v1, "v2": v2, "rows_v1": 0, "rows_v2": 0, "minutes": 0, "minute_mismatches": [], "bad_minutes": 0,
               "keys_only_v1": 0, "keys_only_v2": 0, "key_examples": []}
        cols = ", ".join(CHECK_KEYS[t])
        sk = skip_filter(cfg, t)
        a = start
        step = timedelta(minutes=cfg.chunk_min)
        while a < end:
            b = min(a + step, end)
            if do_counts:
                c1, c2 = minute_counts(db, v1, a, b, sk), minute_counts(db, v2, a, b, sk)
                res["rows_v1"] += sum(c1.values())
                res["rows_v2"] += sum(c2.values())
                for m in sorted(set(c1) | set(c2)):
                    res["minutes"] += 1
                    if c1.get(m, 0) != c2.get(m, 0):
                        res["bad_minutes"] += 1
                        if len(res["minute_mismatches"]) < 20:
                            res["minute_mismatches"].append((m, c1.get(m, 0), c2.get(m, 0)))
            if do_keys:
                w1 = f"FROM {v1} WHERE ts >= '{iso(a)}' AND ts < '{iso(b)}'{sk}"
                w2 = f"FROM {v2} WHERE ts >= '{iso(a)}' AND ts < '{iso(b)}'{sk}"
                for side, x, y in (("keys_only_v1", w1, w2), ("keys_only_v2", w2, w1)):
                    n = db.q(f"SELECT count() FROM (SELECT {cols} {x} EXCEPT SELECT {cols} {y})")[0][0]
                    res[side] += n
                    if n and len(res["key_examples"]) < 5:
                        res["key_examples"] += [(side, r) for r in
                                                db.q(f"SELECT {cols} {x} EXCEPT SELECT {cols} {y} LIMIT 3")]
            a = b
            progress(t, b)
        res["ok_counts"] = (res["bad_minutes"] == 0) if do_counts else None
        res["ok_keys"] = (res["keys_only_v1"] == 0 and res["keys_only_v2"] == 0) if do_keys else None
        out[t] = res
    return out


def check_visibility(db, cfg, start, end):
    """p50/p99 over the writer's probes of the tables it writes (target = physical name)."""
    targets = ", ".join(f"'{cfg.prefix}{t}{cfg.suffix}'" for t in ("bn_book_ticker", "bn_agg_trade"))
    rows = db.q(f"SELECT latency_us FROM {cfg.prefix}dp_visibility WHERE ts >= '{iso(start)}' AND ts < '{iso(end)}' "
                f"AND target IN ({targets})")
    v = sorted(r[0] / 1000.0 for r in rows)
    res = {"samples": len(v), "p50_ms": percentile(v, 0.5), "p99_ms": percentile(v, 0.99),
           "max_ms": v[-1] if v else None}
    res["ok"] = len(v) >= cfg.min_samples and res["p99_ms"] < cfg.p99_ms
    return res


def check_gaps(db, cfg, start, end):
    rows = db.q(f"SELECT ts, src, run, from_pseq, to_pseq FROM {cfg.prefix}dp_gap WHERE ts >= '{iso(start)}' "
                f"AND ts < '{iso(end)}' ORDER BY ts LIMIT 50")
    n = db.q(f"SELECT count() FROM {cfg.prefix}dp_gap WHERE ts >= '{iso(start)}' AND ts < '{iso(end)}'")[0][0]
    return {"gaps": n, "examples": rows, "ok": n == 0}


def check_restarts(db, cfg, start, end):
    col = db.q(f"SELECT ts, symbol, detail FROM {cfg.prefix}bn_collector_event{cfg.suffix} WHERE kind = 'start' "
               f"AND ts >= '{iso(start)}' AND ts < '{iso(end)}' ORDER BY ts")
    wri = db.q(f"SELECT ts, detail FROM {cfg.prefix}dp_writer_event WHERE kind = 'start' "
               f"AND ts >= '{iso(start)}' AND ts < '{iso(end)}' ORDER BY ts")
    return {"collector_starts": [r[:2] for r in col], "writer_starts": [r[0] for r in wri],
            "ok": bool(col) and bool(wri)}


def run_checks(cfg, db=None, now=None, out=print):
    db = db or Qdb(cfg.questdb_http)
    now = now or datetime.now(timezone.utc)
    end = (now - timedelta(seconds=cfg.margin_s)).replace(second=0, microsecond=0)
    start = datetime.fromisoformat(cfg.since.replace("Z", "+00:00")) if cfg.since else end - timedelta(hours=cfg.hours)
    start = start.replace(second=0, microsecond=0)
    checks = set(cfg.checks)
    report = {"window": [iso(start), iso(end)], "suffix": cfg.suffix, "checks": {}}
    if getattr(cfg, "skip", None):
        out("excluded on both sides: " + ", ".join(sorted(f"{s}:{t}" for s, t in cfg.skip)))
        report["skip"] = sorted(f"{s}:{t}" for s, t in cfg.skip)
    out(f"window {iso(start)} .. {iso(end)}  ({(end - start).total_seconds() / 3600:.1f} h)  shadow suffix {cfg.suffix!r}")
    tables = [t for t in TABLES if t not in cfg.skip_tables]
    if checks & {"counts", "keys"}:
        # Only tables present on both sides are compared (a table missing on both, e.g. bn_book_l5 before
        # the 2026-11-21 switch, is noted and left out; missing on one side only is an error).
        present = []
        for t in tables:
            names = (f"{cfg.v1_prefix}{t}{cfg.v1_suffix}", f"{cfg.prefix}{t}{cfg.suffix}")
            have = [db.exists(n) for n in names]
            if all(have):
                present.append(t)
            elif any(have):
                raise RuntimeError(f"table {names[have.index(False)]} does not exist")
            else:
                out(f"not compared (absent on both sides): {t}")
        tables = present
    last = [0.0]

    def progress(t, b):
        if time.monotonic() - last[0] > 20:
            last[0] = time.monotonic()
            out(f"  ... {t} up to {iso(b)}")

    if checks & {"counts", "keys"}:
        res = check_counts_and_keys(db, cfg, tables, start, end, "counts" in checks, "keys" in checks, progress)
        report["tables"] = res
        for t, r in res.items():
            line = f"{t:<20} rows {r['rows_v1']:>11} / {r['rows_v2']:>11}"
            if r["ok_counts"] is not None:
                line += f"  minutes {r['minutes']:>5}  counts {'OK' if r['ok_counts'] else 'MISMATCH %d min' % r['bad_minutes']}"
            if r["ok_keys"] is not None:
                line += f"  keys {'OK' if r['ok_keys'] else 'MISMATCH only_v1=%d only_v2=%d' % (r['keys_only_v1'], r['keys_only_v2'])}"
            out(line)
            for m in r["minute_mismatches"][:5]:
                out(f"    minute {m[0]}: {r['v1']}={m[1]} {r['v2']}={m[2]}")
            for side, row in r["key_examples"][:3]:
                out(f"    {side}: {row}")
        report["checks"]["counts"] = all(r["ok_counts"] for r in res.values()) if "counts" in checks else None
        report["checks"]["keys"] = all(r["ok_keys"] for r in res.values()) if "keys" in checks else None
    if "visibility" in checks:
        v = check_visibility(db, cfg, start, end)
        report["visibility"] = v
        report["checks"]["visibility"] = v["ok"]
        out(f"visibility           samples {v['samples']}  p50 {v['p50_ms']} ms  p99 {v['p99_ms']} ms  max {v['max_ms']} ms  "
            f"(need >= {cfg.min_samples} samples, p99 < {cfg.p99_ms} ms)  {'OK' if v['ok'] else 'FAIL'}")
    if "gaps" in checks:
        g = check_gaps(db, cfg, start, end)
        report["gaps"] = g
        report["checks"]["gaps"] = g["ok"]
        out(f"gaps (dp_gap)        {g['gaps']} confirmed  {'OK' if g['ok'] else 'FAIL'}")
        for r in g["examples"][:5]:
            out(f"    {r}")
    if "restarts" in checks:
        r = check_restarts(db, cfg, start, end)
        report["restarts"] = r
        out(f"restarts             collector starts {len(r['collector_starts'])}  writer starts {len(r['writer_starts'])}"
            + ("" if cfg.require_restarts else "  (informational)"))
        for c in r["collector_starts"][:10]:
            out(f"    collector start {c[0]} {c[1]}")
        for w in r["writer_starts"][:10]:
            out(f"    writer start    {w}")
        report["checks"]["restarts"] = r["ok"] if cfg.require_restarts else None
    failed = [k for k, v in report["checks"].items() if v is False]
    report["ok"] = not failed
    out("RESULT: " + ("PASS" if not failed else "FAIL (" + ", ".join(failed) + ")"))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.check_p3", description=__doc__.split("\n\n")[0])
    ap.add_argument("--hours", type=float, default=48.0)
    ap.add_argument("--since", help="window start (ISO, UTC) instead of end - hours")
    ap.add_argument("--suffix", default="_v2", help="suffix of the shadow tables (writer TABLE_SUFFIX)")
    ap.add_argument("--prefix", default="", help="table prefix (writer TABLE_PREFIX; scratch tests)")
    ap.add_argument("--v1-prefix", default="", help="prefix of the direct tables (scratch tests)")
    ap.add_argument("--v1-suffix", default="", help="suffix of the direct tables (scratch tests)")
    ap.add_argument("--questdb", default="http://127.0.0.1:9000")
    ap.add_argument("--margin-s", type=float, default=120.0, help="leave the newest N seconds out of the window")
    ap.add_argument("--chunk-min", type=int, default=60, help="minutes per key-set comparison query")
    ap.add_argument("--p99-ms", type=float, default=500.0)
    ap.add_argument("--min-samples", type=int, default=100)
    ap.add_argument("--checks", default="counts,keys,visibility,gaps,restarts")
    ap.add_argument("--require-restarts", action="store_true")
    ap.add_argument("--skip-tables", default="", help="comma list of logical tables to leave out")
    ap.add_argument("--skip", default=None, help="SYMBOL:table pairs excluded on both sides (default: env QDB_SKIP)")
    ap.add_argument("--json", action="store_true", help="print the report as JSON instead of text")
    a = ap.parse_args(argv)
    cfg = argparse.Namespace(hours=a.hours, since=a.since, suffix=a.suffix, prefix=a.prefix, v1_prefix=a.v1_prefix, v1_suffix=a.v1_suffix, questdb_http=a.questdb,
                             margin_s=a.margin_s, chunk_min=a.chunk_min, p99_ms=a.p99_ms, min_samples=a.min_samples,
                             checks=[c.strip() for c in a.checks.split(",") if c.strip()],
                             require_restarts=a.require_restarts,
                             skip_tables=[t.strip() for t in a.skip_tables.split(",") if t.strip()],
                             skip=parse_skip(os.environ.get("QDB_SKIP", "") if a.skip is None else a.skip))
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

"""One-off (re-runnable) copy of the Kusto agg_dom history into Fabric market.ct_depth (phase P5, section 3.2).

    venv/bin/python -m tools.fabric_sink.ct_depth_history --since 2026-11-05 --until 2026-11-23 [--days 1]
        [--streams 48664595-41,...] [--dry-run] [--verify-only]

Same layout as the live path (dataplane.rows.arrow.SPECS['ct_depth'], the qdb-writer/fabric-shipper rows):
ts = agg_dom.timestamp (the last spot time), event_seq = eventSeq, bids/asks = the level arrays as compact JSON
text, ts_recv and valid NULL (agg_dom never stored them). The table is created if missing: PK clustered rowstore
(account, symbol_id, ts, event_seq) WITH (IGNORE_DUP_KEY = ON), DATA_COMPRESSION = PAGE (mirrored to OneLake).
ts is part of the key because the collector reused eventSeq after each restart until 2026-11-20 (acgmarkets 136:
465 756 reused values, icmarkets 114: 741 176); (eventSeq, timestamp) is unique, an agg_dom duplicate has both equal.

Idempotent without deletes: a replayed hour (or rows the fabric-shipper already wrote from the bus for the
same events) are dropped by IGNORE_DUP_KEY, so the loader never removes live rows (which carry ts_recv).

Ingestion-safe batching: one Kusto query per UTC hour (all streams, a few 10 k rows, well under the 64 MB /
500 k-record result limit), one Arrow bulk copy per hour on one connection; transient Fabric errors are
retried with backoff (tools.fabric_sink.db.retry), Kusto errors three times. Rows whose timestamp is null or
before 2015 (1 379 acgmarkets rows in agg_dom) are skipped and counted.

Per-day verification after each day: per stream, distinct (eventSeq, timestamp) in agg_dom (that day)
== rows in market.ct_depth with ts in that day. The result goes to meta.load_log (source kusto.agg_dom,
status ok / mismatch). Exit 0 if every verified day matched, 1 otherwise.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time

import pyarrow as pa

from dataplane.kql import Kql, kdt
from dataplane.rows.arrow import SPECS

from .config import load_config
from .db import Fabric, retry
from .loader import DATASETS_DDL, LOAD_LOG_DDL
from .schema import Col, create_schemas_sql, create_table_sql

TARGET = SPECS["ct_depth"].fabric_table                   # market.ct_depth
PK = SPECS["ct_depth"].pk                                  # (account, symbol_id, ts, event_seq)
SOURCE = "kusto.agg_dom"
EPOCH = dt.datetime(1970, 1, 1)
TS_MIN = dt.datetime(2015, 1, 1)
HOUR = dt.timedelta(hours=1)
DAY = dt.timedelta(days=1)

_QTYPE = dict([(pa.timestamp("us"), "TIMESTAMP"), (pa.float64(), "DOUBLE"), (pa.int64(), "LONG"),
               (pa.int32(), "INT"), (pa.bool_(), "BOOLEAN")])
# text sizes: ids are short (SYMBOL -> varchar(32)); the level arrays are JSON text of any length (varchar(max))
_TEXT_LEN = dict(account=16, symbol_id=16, broker=16, bids=5000, asks=5000)
FLOATS = ("total_bid", "total_ask", "best_bid", "best_ask", "imbalance", "imbalance_ratio", "vwap_bid",
          "vwap_ask", "vwap_spread", "rel_spread", "rel_vwap_spread")


def fabric_cols(table="ct_depth"):
    """Col list for the Fabric DDL of a dataplane Arrow spec (ct_depth / ct_spot)."""
    out = []
    for name, typ in SPECS[table].columns:
        if typ == pa.string():
            n = _TEXT_LEN.get(name, 16)
            out.append(Col(name, "SYMBOL" if n < 100 else "VARCHAR", max_len=n))
        else:
            out.append(Col(name, _QTYPE[typ], nullable=(name != "ts")))
    return out


def create_sql(table="ct_depth"):
    """The fabric-shipper DDL (one source of truth for the table; the test checks fabric_cols agrees)."""
    from dataplane.fabric_shipper import table_ddl
    return table_ddl(table)


def _us(t):
    if t is None:
        return None
    if t.tzinfo is not None:
        t = t.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return (t - EPOCH) // dt.timedelta(microseconds=1)


def _levels(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = json.loads(v)
    return json.dumps(v, separators=(",", ":"))


def _f(v):
    return None if v is None else float(v)


def to_table(rows):
    """Kusto agg_dom rows (dicts) -> (pa.Table in the market.ct_depth layout, skipped bad-timestamp rows)."""
    names = [n for n, _ in SPECS["ct_depth"].columns]
    cols = dict((n, list()) for n in names)
    bad = 0
    min_us = _us(TS_MIN)
    for r in rows:
        ts = _us(r.get("timestamp"))
        if ts is None or ts < min_us:
            bad += 1
            continue
        cols["ts"].append(ts)
        cols["ts_recv"].append(None)
        cols["account"].append(str(r["ctidTraderAccountId"]))
        cols["symbol_id"].append(str(r["symbolId"]))
        cols["broker"].append(r.get("broker"))
        cols["event_seq"].append(int(r["eventSeq"]))
        for k in FLOATS:
            cols[k].append(_f(r.get(k)))
        cols["valid"].append(r.get("valid"))
        cols["bids"].append(_levels(r.get("bids")))
        cols["asks"].append(_levels(r.get("asks")))
    arrays = dict((n, pa.array(cols[n], type=t)) for n, t in SPECS["ct_depth"].columns)
    return pa.table(arrays), bad


def stream_filter(streams):
    if not streams:
        return ""
    return " | where " + " or ".join("(ctidTraderAccountId == '%s' and symbolId == '%s')" % s for s in streams)


def hour_query(a, b, streams):
    return ("{TABLE} | where timestamp >= %s and timestamp < %s%s | project timestamp, eventSeq, "
            "ctidTraderAccountId, symbolId, broker, total_bid, total_ask, best_bid, best_ask, imbalance, "
            "imbalance_ratio, vwap_bid, vwap_ask, vwap_spread, rel_spread, rel_vwap_spread, bids, asks"
            % (kdt(_us(a)), kdt(_us(b)), stream_filter(streams)))


def day_counts_kql(kql, day, streams):
    rows = kql.query("{TABLE} | where timestamp >= %s and timestamp < %s%s"
                     " | summarize by ctidTraderAccountId, symbolId, eventSeq, timestamp"
                     " | summarize n=count() by ctidTraderAccountId, symbolId"
                     % (kdt(_us(day)), kdt(_us(day + DAY)), stream_filter(streams)), timeout_s=600)
    return dict(((str(r["ctidTraderAccountId"]), str(r["symbolId"])), int(r["n"])) for r in rows)


def lit(t):
    return "CAST('%s' AS datetime2(6))" % t.strftime("%Y-%m-%dT%H:%M:%S.%f")


def day_counts_fabric(fab, day, streams):
    where = ""
    if streams:
        where = " AND (" + " OR ".join("(account = '%s' AND symbol_id = '%s')" % s for s in streams) + ")"
    rows = fab.query("SELECT account, symbol_id, COUNT_BIG(1) FROM market.ct_depth WHERE ts >= %s AND ts < %s%s "
                     "GROUP BY account, symbol_id" % (lit(day), lit(day + DAY), where))
    return dict(((str(a), str(s)), int(n)) for a, s, n in rows)


def init(fab):
    for s in create_schemas_sql():
        fab.execute(s)
    fab.execute(LOAD_LOG_DDL)
    fab.execute(DATASETS_DDL)
    fab.execute(create_sql("ct_depth"))


def bulk_insert(fab, tb, log):
    """Arrow bulk copy into the IGNORE_DUP_KEY table: a retry or a replay cannot duplicate anything."""
    def go():
        cur = fab.cursor()
        try:
            cur.bulkcopy_arrow(TARGET, tb, batch_size=0, timeout=0, column_mappings=tb.schema.names)
        finally:
            cur.close()

    def wrapped():
        try:
            return go()
        except Exception:
            try:
                fab.connect()
            except Exception:       # noqa: BLE001
                pass
            raise
    retry(wrapped, log=log, what="bulkcopy " + TARGET)


def kql_rows(kql, q, log, attempts=3):
    for i in range(attempts):
        try:
            return kql.query(q, timeout_s=600)
        except Exception as e:          # noqa: BLE001
            if i == attempts - 1:
                raise
            log("[retry] kusto: %s: %s" % (type(e).__name__, str(e)[:160]))
            time.sleep(5 * (i + 1))


def log_day(fab, day, n_src, n_tgt, status, detail):
    fab.execute("INSERT INTO meta.load_log (source, target_table, slice_from, slice_to, rows_source, rows_target, "
                "status, started_at, finished_at, detail) VALUES (?, ?, %s, %s, ?, ?, ?, SYSUTCDATETIME(), "
                "SYSUTCDATETIME(), ?)" % (lit(day), lit(day + DAY)),
                (SOURCE, TARGET, n_src, n_tgt, status, json.dumps(detail)[:4000]))


def load_day(kql, fab, day, streams, log, dry_run=False):
    """Load the 24 hours of `day`, then verify the day. Returns a summary dict."""
    rows = bad = 0
    t0 = time.monotonic()
    for h in range(24):
        a = day + h * HOUR
        tb, nbad = to_table(kql_rows(kql, hour_query(a, a + HOUR, streams), log))
        bad += nbad
        if tb.num_rows and not dry_run:
            bulk_insert(fab, tb, log)
        rows += tb.num_rows
    src = day_counts_kql(kql, day, streams)
    tgt = day_counts_fabric(fab, day, streams) if not dry_run else dict()
    per = dict(("%s-%s" % k, [src.get(k, 0), tgt.get(k, 0)]) for k in sorted(set(src) | set(tgt)))
    ok = dry_run or all(a == b for a, b in per.values())
    status = "dry-run" if dry_run else ("ok" if ok else "mismatch")
    summary = dict(day=day.strftime("%Y-%m-%d"), rows_fetched=rows, bad_ts=bad, streams=per, status=status,
                   seconds=round(time.monotonic() - t0, 1))
    if not dry_run:
        log_day(fab, day, sum(src.values()), sum(tgt.values()), status,
                dict(key="ct_depth_history:" + summary["day"], streams=per, bad_ts=bad))
    return summary


def verify_day(kql, fab, day, streams):
    """Read-only: per stream, distinct agg_dom keys vs market.ct_depth rows of `day`. Status per stream: "ok"
    (equal), "extra" (Fabric has more: rows that only took the bus path, e.g. the bus-only 48449283 streams),
    "GAP" (Fabric has fewer: agg_dom rows missing in Fabric; reload the day without --verify-only)."""
    src, tgt = day_counts_kql(kql, day, streams), day_counts_fabric(fab, day, streams)
    per = dict()
    for k in sorted(set(src) | set(tgt)):
        a, b = src.get(k, 0), tgt.get(k, 0)
        per["%s-%s" % k] = [a, b, "ok" if a == b else ("extra" if b > a else "GAP")]
    return per


def parse_day(s):
    return dt.datetime.strptime(s[:10], "%Y-%m-%d")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tools.fabric_sink.ct_depth_history", description=__doc__.split("\n\n")[0])
    ap.add_argument("--since", default="2026-11-05", help="first UTC day (inclusive)")
    ap.add_argument("--until", default=None, help="last UTC day (exclusive); default today")
    ap.add_argument("--days", type=int, default=None, help="load at most this many days (smoke test: 1)")
    ap.add_argument("--streams", default="", help="comma list <account>-<symbolId> (default: all)")
    ap.add_argument("--dry-run", action="store_true", help="query Kusto and convert, write nothing")
    ap.add_argument("--verify-only", action="store_true",
                    help="read-only completeness check per day and stream (agg_dom keys vs Fabric rows); no load, "
                         "no meta.load_log row; exit 1 if any stream of any day has a GAP")
    a = ap.parse_args(argv)

    def log(msg):
        print("%s %s" % (dt.datetime.now(dt.timezone.utc).strftime("%H:%M:%S"), msg), flush=True)

    streams = []
    for s in a.streams.split(","):
        if s.strip():
            acct, _, sid = s.strip().partition("-")
            streams.append((acct, sid))
    day = parse_day(a.since)
    until = parse_day(a.until) if a.until else dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    until = until.replace(hour=0, minute=0, second=0, microsecond=0)
    kql = Kql()
    cfg = load_config()
    log("target %s on %s; days %s .. %s (exclusive)%s" % (TARGET, cfg.redacted(), day.date(), until.date(),
                                                         " DRY RUN" if a.dry_run else ""))
    fab = Fabric(cfg, log)
    bad_days = 0
    n = 0
    if a.verify_only:
        try:
            while day < until and (a.days is None or n < a.days):
                per = verify_day(kql, fab, day, streams)
                gap = any(v[2] == "GAP" for v in per.values())
                log("%s  %s  %s" % (day.strftime("%Y-%m-%d"), "GAP" if gap else "ok", json.dumps(per)))
                bad_days += gap
                day += DAY
                n += 1
        finally:
            fab.close()
        log("verify-only: %d day(s), %d with a gap" % (n, bad_days))
        return 1 if bad_days else 0
    try:
        if not a.dry_run:
            init(fab)
        while day < until and (a.days is None or n < a.days):
            s = load_day(kql, fab, day, streams, log, a.dry_run)
            log("%s  fetched %d rows (%d bad ts) in %.0fs  %s  %s" % (s["day"], s["rows_fetched"], s["bad_ts"],
                                                                 s["seconds"], s["status"].upper(),
                                                                 json.dumps(s["streams"])))
            bad_days += s["status"] == "mismatch"
            day += DAY
            n += 1
    finally:
        fab.close()
    log("done: %d day(s), %d mismatch" % (n, bad_days))
    return 1 if bad_days else 0


if __name__ == "__main__":
    sys.exit(main())

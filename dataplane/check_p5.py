"""Gate checker of phase P5 (docs/DATA_PLATFORM.md section 10): Kusto agg_dom (Event Hub path: the collector
itself with SINK=both, the es-forwarder with SINK=bus) against QuestDB ct_depth (bus -> qdb-writer).

    python -m dataplane.check_p5 --hours 20 [--since ISO] [--streams 48664595-41,...]
                                 [--baseline-since ISO --baseline-until ISO]

Checks (all on by default; --checks counts,keys,lag to select):
  counts  per stream (ctidTraderAccountId-symbolId) and per minute: distinct eventIds in agg_dom ==
          rows in ct_depth (Kusto is at-least-once, so its duplicates are reported, not failed)
  keys    the eventSeq sets per stream are equal, one --chunk-min chunk at a time
  lag     Kusto ingestion lag p50/p90/p99 per stream (ingestion_time() - timestamp, the same measure as
          section 1). With a baseline window (e.g. the SINK=both days before the cutover) the gate is
          p50(window) - p50(baseline) <= --max-p50-increase-ms (50) for every stream in both windows.
          Also, informational: ingestion_time() - ts_recv (true receipt-to-Kusto lag), joined on eventSeq
          for the rows that are in both stores (ct_depth keeps 47 h: TTL)

Streams without an agg_dom reference are not compared. A stream written only to the bus (SINK=bus, e.g. the
second account 48449283 since 2026-11-22) has no Event Hub path, so it has no agg_dom rows to match: the
checker lists it under "no reference" with its ct_depth row count, and it neither passes nor fails the counts
and keys checks. A stream that agg_dom has but ct_depth lacks still fails. If no stream of the window has a
reference, the window is not checked (RESULT FAIL, "reference").

ct_depth has a 47 h TTL: a window older than that cannot be compared (the start is clipped to the oldest
ct_depth row and a note is printed), so for the 48 h gate run this at least every 20 h, with --since.
The window is [end - hours, end), end = now - --margin-s (300 s: Kusto ingestion lag) rounded down to a
minute. Exit code 0 = all checks pass, 1 = a check failed, 2 = the check itself failed.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone

from .check_p3 import Qdb, iso, percentile
from .kql import Kql, kdt

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def us(dt):
    return int((dt - EPOCH).total_seconds()) * 1_000_000 + dt.microsecond


def minute_key(v):
    """Kusto datetime or QuestDB ISO string -> 'YYYY-MM-DDTHH:MM' (UTC)."""
    if isinstance(v, datetime):
        v = v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    return str(v)[:16]


def to_dt(v):
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def parse_streams(text):
    out = []
    for s in (text or "").split(","):
        s = s.strip()
        if s:
            acct, _, sid = s.partition("-")
            if not acct.isdigit() or not sid.isdigit():
                raise SystemExit("--streams: expected <account>-<symbolId>, got %r" % s)
            out.append((acct, sid))
    return out


def kql_stream_filter(streams):
    if not streams:
        return ""
    return " | where " + " or ".join(
        "(ctidTraderAccountId == '%s' and symbolId == '%s')" % s for s in streams)


def qdb_stream_filter(streams):
    if not streams:
        return ""
    return " AND (" + " OR ".join("(account = '%s' AND symbol_id = '%s')" % s for s in streams) + ")"


def kql_window(a, b):
    return "{TABLE} | where timestamp >= %s and timestamp < %s" % (kdt(us(a)), kdt(us(b)))


def kql_minute_counts(kql, a, b, streams):
    rows = kql.query(kql_window(a, b) + kql_stream_filter(streams) +
                     " | summarize raw=count() by ctidTraderAccountId, symbolId, eventId, m=bin(timestamp, 1m)"
                     " | summarize n=count(), raw=sum(raw) by ctidTraderAccountId, symbolId, m", timeout_s=600)
    out, raw = dict(), dict()
    for r in rows:
        k = (str(r["ctidTraderAccountId"]), str(r["symbolId"]), minute_key(r["m"]))
        out[k] = out.get(k, 0) + int(r["n"])
        raw[k] = raw.get(k, 0) + int(r["raw"])
    return out, raw


def qdb_minute_counts(db, table, a, b, streams):
    rows = db.q("SELECT account, symbol_id, timestamp_floor('m', ts) m, count() n FROM %s WHERE ts >= '%s' "
                "AND ts < '%s'%s GROUP BY account, symbol_id, m" % (table, iso(a), iso(b), qdb_stream_filter(streams)))
    return dict(((str(r[0]), str(r[1]), minute_key(r[2])), int(r[3])) for r in rows)


def kql_reference_streams(kql, a, b, streams):
    """(account, symbolId) pairs that have agg_dom rows in the window (the streams the gate can compare)."""
    rows = kql.query(kql_window(a, b) + kql_stream_filter(streams) +
                     " | summarize n=count() by ctidTraderAccountId, symbolId", timeout_s=600)
    return set((str(r["ctidTraderAccountId"]), str(r["symbolId"])) for r in rows)


def qdb_stream_rows(db, table, a, b, streams):
    """(account, symbol_id) -> row count in ct_depth over the window."""
    rows = db.q("SELECT account, symbol_id, count() FROM %s WHERE ts >= '%s' AND ts < '%s'%s "
                "GROUP BY account, symbol_id" % (table, iso(a), iso(b), qdb_stream_filter(streams)))
    return dict(((str(r[0]), str(r[1])), int(r[2])) for r in rows)


def kql_keys(kql, a, b, streams):
    """(account, symbolId) -> eventSeq -> first ingestion time (datetime)."""
    rows = kql.query(kql_window(a, b) + kql_stream_filter(streams) +
                     " | summarize ing=min(ingestion_time()) by ctidTraderAccountId, symbolId, eventSeq",
                     timeout_s=600)
    out = dict()
    for r in rows:
        out.setdefault((str(r["ctidTraderAccountId"]), str(r["symbolId"])), dict())[int(r["eventSeq"])] = r["ing"]
    return out


def qdb_keys(db, table, a, b, streams):
    """(account, symbol_id) -> event_seq -> ts_recv (ISO string or None)."""
    rows = db.q("SELECT account, symbol_id, event_seq, ts_recv FROM %s WHERE ts >= '%s' AND ts < '%s'%s"
                % (table, iso(a), iso(b), qdb_stream_filter(streams)))
    out = dict()
    for r in rows:
        out.setdefault((str(r[0]), str(r[1])), dict())[int(r[2])] = r[3]
    return out


def kql_lag(kql, a, b, streams):
    """stream -> dict(n, p50, p90, p99) of ingestion_time() - timestamp, in ms."""
    rows = kql.query(kql_window(a, b) + kql_stream_filter(streams) +
                     " | extend lag_ms = (ingestion_time() - timestamp) / 1ms"
                     " | summarize n=count(), p50=percentile(lag_ms, 50), p90=percentile(lag_ms, 90),"
                     " p99=percentile(lag_ms, 99) by ctidTraderAccountId, symbolId", timeout_s=600)
    return dict(((str(r["ctidTraderAccountId"]), str(r["symbolId"])),
                 dict(n=int(r["n"]), p50=float(r["p50"]), p90=float(r["p90"]), p99=float(r["p99"]))) for r in rows)


def sname(s):
    return "%s-%s" % s


def check_counts_and_keys(kql, db, cfg, start, end, do_counts, do_keys, progress):
    res = dict(minutes=0, bad_minutes=0, mismatches=[], rows_kql=0, rows_kql_raw=0, rows_qdb=0,
               keys_only_kql=0, keys_only_qdb=0, key_examples=[], recv_lag_ms=[], per_stream=dict())
    step = timedelta(minutes=cfg.chunk_min)
    a = start
    while a < end:
        b = min(a + step, end)
        if do_counts:
            kc, kraw = kql_minute_counts(kql, a, b, cfg.streams)
            qc = qdb_minute_counts(db, cfg.table, a, b, cfg.streams)
            res["rows_kql"] += sum(kc.values())
            res["rows_kql_raw"] += sum(kraw.values())
            res["rows_qdb"] += sum(qc.values())
            for k in sorted(set(kc) | set(qc)):
                st = res["per_stream"].setdefault(sname(k[:2]), dict(kql=0, kql_raw=0, qdb=0, bad_minutes=0))
                st["kql"] += kc.get(k, 0)
                st["kql_raw"] += kraw.get(k, 0)
                st["qdb"] += qc.get(k, 0)
                res["minutes"] += 1
                if kc.get(k, 0) != qc.get(k, 0):
                    res["bad_minutes"] += 1
                    st["bad_minutes"] += 1
                    if len(res["mismatches"]) < 20:
                        res["mismatches"].append((sname(k[:2]), k[2], kc.get(k, 0), qc.get(k, 0)))
        if do_keys:
            kk = kql_keys(kql, a, b, cfg.streams)
            qk = qdb_keys(db, cfg.table, a, b, cfg.streams)
            for s in sorted(set(kk) | set(qk)):
                ks, qs = kk.get(s, dict()), qk.get(s, dict())
                only_k = sorted(set(ks) - set(qs))
                only_q = sorted(set(qs) - set(ks))
                res["keys_only_kql"] += len(only_k)
                res["keys_only_qdb"] += len(only_q)
                for side, seqs in (("only_kql", only_k), ("only_qdb", only_q)):
                    if seqs and len(res["key_examples"]) < 10:
                        res["key_examples"].append((side, sname(s), seqs[:3]))
                for seq in set(ks) & set(qs):
                    if qs[seq]:
                        res["recv_lag_ms"].append((to_dt(ks[seq]) - to_dt(qs[seq])).total_seconds() * 1000)
        a = b
        progress(b)
    res["ok_counts"] = (res["bad_minutes"] == 0) if do_counts else None
    res["ok_keys"] = (res["keys_only_kql"] == 0 and res["keys_only_qdb"] == 0) if do_keys else None
    return res


def check_lag(kql, cfg, start, end):
    cur = kql_lag(kql, start, end, cfg.streams)
    out = dict(window=dict((sname(s), v) for s, v in cur.items()), baseline=None, ok=None)
    if cfg.baseline_since:
        bs = to_dt(cfg.baseline_since)
        be = to_dt(cfg.baseline_until) if cfg.baseline_until else start
        base = kql_lag(kql, bs, be, cfg.streams)
        out["baseline"] = dict((sname(s), v) for s, v in base.items())
        out["baseline_window"] = [iso(bs), iso(be)]
        diffs = dict((sname(s), round(cur[s]["p50"] - base[s]["p50"], 1)) for s in cur if s in base)
        out["p50_increase_ms"] = diffs
        out["ok"] = bool(diffs) and all(d <= cfg.max_p50_increase_ms for d in diffs.values())
    return out


def run_checks(cfg, kql=None, db=None, now=None, out=print):
    kql = kql or Kql()
    db = db or Qdb(cfg.questdb_http)
    now = now or datetime.now(timezone.utc)
    end = (now - timedelta(seconds=cfg.margin_s)).replace(second=0, microsecond=0)
    start = to_dt(cfg.since) if cfg.since else end - timedelta(hours=cfg.hours)
    start = start.replace(second=0, microsecond=0)
    checks = set(cfg.checks)
    report = dict(window=[iso(start), iso(end)], streams=[sname(s) for s in cfg.streams] or "all", checks=dict())
    if checks & set(["counts", "keys"]):
        if not db.exists(cfg.table):
            raise RuntimeError("QuestDB table %s does not exist (is the qdb-writer consuming MD_CTRADER?)" % cfg.table)
        oldest = db.q("SELECT min(ts) FROM %s" % cfg.table)
        if oldest and oldest[0][0]:
            o = to_dt(oldest[0][0])
            first = o.replace(second=0, microsecond=0)
            if first != o:
                first += timedelta(minutes=1)            # first whole minute in ct_depth
            if first > start:
                out("note: %s starts at %s (TTL 47 h / bus start): window start moved from %s"
                    % (cfg.table, oldest[0][0], iso(start)))
                start = first
                report["window"][0] = iso(start)
    out("window %s .. %s  (%.1f h)  streams %s" % (iso(start), iso(end), (end - start).total_seconds() / 3600,
                                                 report["streams"]))
    last = [0.0]

    def progress(b):
        if time.monotonic() - last[0] > 20:
            last[0] = time.monotonic()
            out("  ... up to %s" % iso(b))

    r = None
    if checks & set(["counts", "keys"]) and start < end:
        ref = kql_reference_streams(kql, start, end, cfg.streams)
        qrows = qdb_stream_rows(db, cfg.table, start, end, cfg.streams)
        no_ref = dict((sname(s), n) for s, n in sorted(qrows.items()) if s not in ref)
        compare = sorted(s for s in (cfg.streams or ref) if s in ref)
        report["no_reference"] = no_ref
        for s, n in no_ref.items():
            out("no reference         %-16s %9d rows in ct_depth, no agg_dom rows in the window: not compared (bus-only)"
                % (s, n))
        if not compare:
            out("reference            no stream with an agg_dom reference in the window: nothing compared")
            report["checks"]["reference"] = False
            cmp_cfg = None
        else:
            cmp_cfg = argparse.Namespace(**dict(vars(cfg), streams=compare))
        r = check_counts_and_keys(kql, db, cmp_cfg, start, end, "counts" in checks, "keys" in checks, progress) \
            if cmp_cfg else None
    if r is not None:
        lags = sorted(r.pop("recv_lag_ms"))
        r["recv_to_kusto_ms"] = dict(n=len(lags), p50=percentile(lags, 0.5), p90=percentile(lags, 0.9),
                                     p99=percentile(lags, 0.99))
        report["compare"] = r
        for s, st in sorted(r["per_stream"].items()):
            out("%-16s agg_dom %9d distinct (%d raw)  ct_depth %9d  bad minutes %d"
                % (s, st["kql"], st["kql_raw"], st["qdb"], st["bad_minutes"]))
        if r["ok_counts"] is not None:
            out("counts               minutes %d  %s" % (r["minutes"], "OK" if r["ok_counts"] else
                                                          "MISMATCH %d min" % r["bad_minutes"]))
            for m in r["mismatches"][:10]:
                out("    %s %s agg_dom=%d ct_depth=%d" % m)
        if r["ok_keys"] is not None:
            out("keys                 %s" % ("OK" if r["ok_keys"] else "MISMATCH only_agg_dom=%d only_ct_depth=%d"
                                             % (r["keys_only_kql"], r["keys_only_qdb"])))
            for e in r["key_examples"][:6]:
                out("    %s %s eventSeq %s" % e)
            rl = r["recv_to_kusto_ms"]
            out("recv->kusto lag      n %d  p50 %s ms  p90 %s ms  p99 %s ms  (informational: ingestion_time - ts_recv)"
                % (rl["n"], rl["p50"], rl["p90"], rl["p99"]))
        report["checks"]["counts"] = r["ok_counts"]
        report["checks"]["keys"] = r["ok_keys"]
    if "lag" in checks:
        lg = check_lag(kql, cfg, start, end)
        report["lag"] = lg
        for s, v in sorted(lg["window"].items()):
            b = (lg["baseline"] or dict()).get(s)
            line = "lag %-16s window p50 %7.0f p90 %7.0f p99 %7.0f ms (n %d)" % (s, v["p50"], v["p90"], v["p99"], v["n"])
            if b:
                line += "  baseline p50 %7.0f  increase %+.0f ms" % (b["p50"], lg["p50_increase_ms"][s])
            out(line)
        if lg["ok"] is None:
            out("lag                  informational (no --baseline-since)")
        else:
            out("lag                  p50 increase <= %.0f ms: %s" % (cfg.max_p50_increase_ms, "OK" if lg["ok"] else "FAIL"))
        report["checks"]["lag"] = lg["ok"]
    failed = [k for k, v in report["checks"].items() if v is False]
    report["ok"] = not failed
    out("RESULT: " + ("PASS" if not failed else "FAIL (" + ", ".join(failed) + ")"))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m dataplane.check_p5", description=__doc__.split("\n\n")[0])
    ap.add_argument("--hours", type=float, default=20.0)
    ap.add_argument("--since", help="window start (ISO, UTC) instead of end - hours")
    ap.add_argument("--streams", default="", help="comma list <account>-<symbolId> (default: all)")
    ap.add_argument("--table", default="ct_depth", help="QuestDB table (scratch tests: a prefixed name)")
    ap.add_argument("--questdb", default="http://127.0.0.1:9000")
    ap.add_argument("--margin-s", type=float, default=300.0)
    ap.add_argument("--chunk-min", type=int, default=60)
    ap.add_argument("--checks", default="counts,keys,lag")
    ap.add_argument("--baseline-since", help="start of the lag baseline window (e.g. the SINK=both period)")
    ap.add_argument("--baseline-until", help="end of the lag baseline window (default: the window start)")
    ap.add_argument("--max-p50-increase-ms", type=float, default=50.0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    cfg = argparse.Namespace(hours=a.hours, since=a.since, streams=parse_streams(a.streams), table=a.table,
                             questdb_http=a.questdb, margin_s=a.margin_s, chunk_min=a.chunk_min,
                             checks=[c.strip() for c in a.checks.split(",") if c.strip()],
                             baseline_since=a.baseline_since, baseline_until=a.baseline_until,
                             max_p50_increase_ms=a.max_p50_increase_ms)
    try:
        report = run_checks(cfg, out=(lambda *_: None) if a.json else print)
    except Exception as e:
        print("check failed to run: %r" % (e,), file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report, default=str))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

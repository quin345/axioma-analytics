"""autotrade qdb-check: read-only parity check of QuestDB ct_depth against the KQL path (P6, qdb_source.py).

For the account's streams and the last N hours (end = now - margin, on a bucket boundary):
  - QuestDB: buckets, events, watermark lag, gaps, the account horizon (oldest row: the window is clipped to it);
  - --verify: the QuestDB bucket SQL against kql_source.reference_rows recomputed from the raw ct_depth rows;
  - --against-kql: the KQL agg_dom buckets (the query the bot runs) against the QuestDB buckets, bucket by
    bucket, on the part both stores have complete. Event-count-only differences are checked against Kusto
    duplicates (agg_dom is at-least-once; ct_depth deduplicates on (ts, account, symbol_id, event_seq)).
No cTrader connection, nothing written. Exit code 0 = all compared buckets equal.
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from . import kql_source as kq
from . import qdb_source as qs
from .kql_source import BUCKET_MS

MARGIN_MS = 30_000      # leave the newest 30 s out: KQL ingestion lag


def _hm(ms: Optional[int]) -> str:
    if ms is None:
        return "n/a"
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ms / 1000))


def kusto_duplicates(kreader, table: str, account: str, sid: int, from_ms: int, to_ms: int) -> dict:
    """bucket start -> (raw rows, distinct eventSeq) in agg_dom, for the buckets that hold a duplicate."""
    q = (f"{table}\n| where ctidTraderAccountId == '{int(account)}' and symbolId == '{int(sid)}' "
         f"and timestamp >= {kq._kdt(from_ms)} and timestamp < {kq._kdt(to_ms)}\n"
         f"| summarize n = count() by eventSeq, b = bin(timestamp, 10s)\n"
         f"| summarize raw = sum(n), uniq = count() by b\n| where raw > uniq\n"
         f"| project ms = datetime_diff('millisecond', b, datetime(1970-01-01)), raw, uniq")
    return dict((int(r["ms"]), (int(r["raw"]), int(r["uniq"]))) for r in kreader.run(q))


def signal_account(st) -> tuple:
    """(account, source) the bot's market data is keyed by in ct_depth: the [signal] venue = "ctrader" account, else
    the execution (.env) account. Raises ValueError for [signal] entries on several accounts (one check per account)."""
    accts = sorted(set(str(e["account"]) for e in st.signal_ctrader().values()))
    if len(accts) > 1:
        raise ValueError(f"[signal] uses several cTrader accounts {accts}: qdb-check reads one account per run")
    if accts:
        return accts[0], "[signal] account"
    return str(st.secrets.account_id), "execution account (no cTrader [signal])"


def run(settings, symbol_ids, hours: float = 1.0, verify: bool = False, against_kql: bool = False,
        out: Callable = print, qreader=None, kreader=None, kql_table: Optional[str] = None,
        now_ms: Optional[int] = None) -> int:
    st = settings
    acct, acct_src = signal_account(st)      # market data only; orders/positions would use the execution account
    ids = tuple(sorted(int(s) for s in symbol_ids))
    qreader = qreader or qs.QuestDBReader(st.data_qdb_url, max(10.0, st.data_timeout_s))
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    end = (now - MARGIN_MS) // BUCKET_MS * BUCKET_MS
    start = end - int(hours * 3600_000)
    start -= start % BUCKET_MS
    req = qs.CtRequest(acct, ids, start, end)
    t0 = time.time()
    try:
        q = qs.fetch_blocking(qreader, req)
    except Exception as exc:
        out(f"QuestDB fetch failed: {type(exc).__name__}: {str(exc)[:300]}")
        return 1
    out(f"instance {st.instance_name}: account {acct} ({acct_src}), symbolIds {list(ids)}, window {_hm(start)} .. {_hm(end)} "
        f"({hours:g} h; QuestDB fetch {time.time() - t0:.2f}s)")
    out(f"QuestDB {qs.TABLE}: oldest row of the account {_hm(q.horizon_ms)}"
        + (f" (window compared from {_hm(q.data_start_ms)})" if q.data_start_ms else ""))
    code = 0
    for sid in ids:
        bks, wm = q.buckets[sid], q.watermark[sid]
        gaps = kq.window_gaps([b.start_ms for b in bks], max(start, q.data_start_ms or start), end,
                              st.data_gap_max_s * 1000)
        lag = "n/a" if wm is None else f"{(now - wm) / 1000:.1f}s"
        out(f"  symbolId {sid}: {len(bks)} buckets, {sum(b.events for b in bks)} events, watermark lag {lag}, "
            f"gaps > {st.data_gap_max_s:g}s: {len(gaps)} (session schedule not applied)")
    if verify:
        raw = []
        for a, b in req.chunks():
            raw.extend(qreader.run(req.raw_query(a, b)))
        ref = qs.reference_buckets(req, raw)
        for sid in ids:
            c = qs.compare(q.buckets[sid], ref[sid], start, end)
            bad = c["n_differ"] + c["n_only_primary"] + c["n_only_shadow"]
            out(f"  verify symbolId {sid}: {c['n_primary']} QuestDB buckets vs {c['n_shadow']} recomputed from "
                f"{sum(1 for r in raw if int(r['symbol_id']) == sid)} raw rows (kql_source.reference_rows): "
                f"{bad} differ")
            code = code or (1 if bad else 0)
    if against_kql:
        code = max(code, _against_kql(st, acct, ids, start, end, q, out, kreader, kql_table))
    return code


def _against_kql(st, acct, ids, start, end, q, out, kreader=None, table=None) -> int:
    try:
        if kreader is None:
            cfg = kq.load_kql_config(st.data_env_path())
            kreader, table = kq.KustoReader(cfg, 60), cfg.table
        table = table or "agg_dom"
        kreq = kq.KqlRequest(table, acct, ids, start, end)
        t0 = time.time()
        k = kq.parse_result(kreq, kreader.rows(kreq))
    except Exception as exc:
        out(f"KQL not usable: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    out(f"KQL {table}: the bot's bucket query for the same window ({time.time() - t0:.2f}s)")
    code = 0
    for sid in ids:
        wk, wq = k.watermark.get(sid), q.watermark.get(sid)
        lo, hi = qs.parity_window(start, end, q.horizon_ms, wk, wq)
        c = qs.compare(k.buckets[sid], q.buckets[sid], lo, hi, examples=5)
        bad = c["n_differ"] + c["n_only_primary"] + c["n_only_shadow"]
        out(f"  parity symbolId {sid} [{_hm(lo)} .. {_hm(hi)}): {c['status'].upper()}  KQL {c['n_primary']} / "
            f"QuestDB {c['n_shadow']} buckets, equal {c['n_equal']}, differ {c['n_differ']} "
            f"(price {c['n_price_differ']}, events only {c['n_events_only_differ']}), only KQL "
            f"{c['n_only_primary']}, only QuestDB {c['n_only_shadow']}; watermarks KQL {_hm(wk)}, QuestDB {_hm(wq)}")
        for e in c["examples"]:
            out(f"    {_hm(e['start_ms'])}: KQL {e['primary']}  QuestDB {e['shadow']}  (bid, ask, events)")
        if c["n_events_only_differ"]:
            try:
                dup = kusto_duplicates(kreader, table, acct, sid, lo, hi)
            except Exception as exc:
                out(f"    Kusto duplicate check failed: {type(exc).__name__}: {str(exc)[:150]}")
            else:
                qd = dict((b.start_ms, b) for b in q.buckets[sid])
                kd = dict((b.start_ms, b) for b in k.buckets[sid])
                explained = sum(1 for t, (raw, uniq) in dup.items()
                                if t in qd and t in kd and kd[t].events - qd[t].events == raw - uniq)
                out(f"    events-only differences explained by Kusto duplicate rows: {explained} of "
                    f"{c['n_events_only_differ']}")
        if bad:
            code = 1
    return code

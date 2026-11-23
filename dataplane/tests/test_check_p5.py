"""check_p5 gate logic with fake Kusto and QuestDB (no network)."""
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from .. import check_p5 as c
from ..kql import Kql, kdt, parse_env

T0 = datetime(2026, 11, 23, 10, 0, tzinfo=timezone.utc)


def ev(acct, sid, seq, ts, ing_ms=800, recv_ms=50):
    return dict(acct=acct, sid=sid, seq=seq, ts=ts, ing=ts + timedelta(milliseconds=ing_ms),
                recv=ts + timedelta(milliseconds=recv_ms))


def _kql_pairs(q):
    return set(re.findall(r"ctidTraderAccountId == '(\d+)' and symbolId == '(\d+)'", q))


def _qdb_pairs(sql):
    return set(re.findall(r"account = '(\d+)' AND symbol_id = '(\d+)'", sql))


class FakeKusto:
    """Answers the three query shapes of check_p5 from a list of agg_dom events (duplicates allowed)."""

    def __init__(self, events, lag_p50=None):
        self.events, self.queries, self.lag_p50 = events, [], lag_p50 or dict()

    def _window(self, q):
        lo = q.split("timestamp >= datetime(")[1].split(")")[0]
        hi = q.split("timestamp < datetime(")[1].split(")")[0]
        p = lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        pairs = _kql_pairs(q)
        evs = [e for e in self.events if p(lo) <= e["ts"] < p(hi) and (not pairs or (e["acct"], e["sid"]) in pairs)]
        return evs, p(lo)

    def __call__(self, q):
        self.queries.append(q)
        evs, lo = self._window(q)
        if "summarize raw=count()" in q:
            agg = dict()
            seen = set()
            for e in evs:
                k = (e["acct"], e["sid"], e["ts"].replace(second=0, microsecond=0))
                n, raw = agg.get(k, (0, 0))
                fresh = (e["acct"], e["sid"], e["seq"]) not in seen
                seen.add((e["acct"], e["sid"], e["seq"]))
                agg[k] = (n + fresh, raw + 1)
            return [dict(ctidTraderAccountId=k[0], symbolId=k[1], m=k[2], n=v[0], raw=v[1]) for k, v in agg.items()]
        if "summarize ing=" in q:
            out = dict()
            for e in evs:
                out.setdefault((e["acct"], e["sid"], e["seq"]), e["ing"])
            return [dict(ctidTraderAccountId=k[0], symbolId=k[1], eventSeq=k[2], ing=v) for k, v in out.items()]
        if "lag_ms" in q:
            streams = sorted(set((e["acct"], e["sid"]) for e in evs))
            base = self.lag_p50.get(lo, 800.0)
            return [dict(ctidTraderAccountId=a, symbolId=s, n=10, p50=base, p90=base * 1.5, p99=base * 3)
                    for a, s in streams]
        if "summarize n=count() by ctidTraderAccountId, symbolId" in q:
            return [dict(ctidTraderAccountId=a, symbolId=s, n=1) for a, s in sorted(set((e["acct"], e["sid"]) for e in evs))]
        raise AssertionError(q)


class FakeQdb:
    def __init__(self, rows, exists=True):
        self.rows, self._exists, self.queries = rows, exists, []

    def exists(self, t):
        return self._exists

    def _window(self, sql):
        lo = sql.split("ts >= '")[1].split("'")[0]
        hi = sql.split("ts < '")[1].split("'")[0]
        p = lambda s: datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        pairs = _qdb_pairs(sql)
        return [e for e in self.rows if p(lo) <= e["ts"] < p(hi) and (not pairs or (e["acct"], e["sid"]) in pairs)]

    def q(self, sql):
        self.queries.append(sql)
        if sql.startswith("SELECT min(ts)"):
            return [[min(e["ts"] for e in self.rows).strftime("%Y-%m-%dT%H:%M:%S.%fZ")]] if self.rows else [[None]]
        rows = self._window(sql)
        if "count() n" in sql:
            agg = dict()
            for e in rows:
                k = (e["acct"], e["sid"], e["ts"].strftime("%Y-%m-%dT%H:%M:00.000000Z"))
                agg[k] = agg.get(k, 0) + 1
            return [[k[0], k[1], k[2], v] for k, v in agg.items()]
        if "GROUP BY account, symbol_id" in sql:
            agg = dict()
            for e in rows:
                agg[(e["acct"], e["sid"])] = agg.get((e["acct"], e["sid"]), 0) + 1
            return [[k[0], k[1], v] for k, v in sorted(agg.items())]
        if "event_seq, ts_recv" in sql:
            return [[e["acct"], e["sid"], e["seq"], e["recv"].strftime("%Y-%m-%dT%H:%M:%S.%fZ")] for e in rows]
        raise AssertionError(sql)


def cfg(**kw):
    base = dict(hours=2.0, since=None, streams=[], table="ct_depth", questdb_http="x", margin_s=300.0, chunk_min=30,
                checks=["counts", "keys", "lag"], baseline_since=None, baseline_until=None, max_p50_increase_ms=50.0)
    base.update(kw)
    return SimpleNamespace(**base)


def events():
    out = []
    for i in range(240):            # 2 streams, one event every 30 s from T0 - 2 h
        ts = T0 - timedelta(hours=2) + timedelta(seconds=30 * i)
        out.append(ev("48664595", "41" if i % 2 else "10026", 1000 + i, ts))
    return out


def run(kusto_events, qdb_rows, now=T0 + timedelta(minutes=5), **kw):
    lines = []
    rep = c.run_checks(cfg(**kw), kql=Kql(runner=FakeKusto(kusto_events, kw.pop("lag", None) if "lag" in kw else None)),
                       db=FakeQdb(qdb_rows), now=now, out=lines.append)
    return rep, lines


def test_identical_stores_pass_and_kusto_duplicates_are_only_reported():
    e = events()
    rep, lines = run(e + e[:5], e)               # Kusto got 5 events twice (at-least-once)
    assert rep["ok"], lines
    assert rep["checks"] == dict(counts=True, keys=True, lag=None)
    cmp = rep["compare"]
    assert cmp["rows_kql"] == cmp["rows_qdb"] == 240 and cmp["rows_kql_raw"] == 245
    assert cmp["recv_to_kusto_ms"]["n"] == 240 and cmp["recv_to_kusto_ms"]["p50"] == pytest.approx(750.0)


def test_a_missing_event_fails_counts_and_keys_on_the_right_side():
    e = events()
    rep, lines = run(e[:100] + e[101:], e)       # agg_dom lost one event
    assert not rep["ok"] and rep["checks"]["counts"] is False and rep["checks"]["keys"] is False
    assert rep["compare"]["keys_only_qdb"] == 1 and rep["compare"]["keys_only_kql"] == 0
    assert rep["compare"]["bad_minutes"] == 1
    rep, _ = run(e, e[:7] + e[8:])               # ct_depth lost one
    assert rep["compare"]["keys_only_kql"] == 1 and rep["compare"]["keys_only_qdb"] == 0


def test_same_count_but_different_ids_fails_keys_only():
    e = events()
    other = [dict(x) for x in e]
    other[10]["seq"] = 999999
    rep, _ = run(e, other)
    assert rep["checks"]["counts"] is True and rep["checks"]["keys"] is False


def bus_only(n=30):
    """Rows of a bus-only stream (no agg_dom path): 48449283-114, one per 30 s."""
    return [ev("48449283", "114", 5000 + i, T0 - timedelta(hours=2) + timedelta(seconds=30 * i)) for i in range(n)]


def test_bus_only_stream_is_listed_not_compared():
    e = events()
    rep, lines = run(e, e + bus_only())
    assert rep["ok"] and rep["checks"]["counts"] is True and rep["checks"]["keys"] is True, lines
    assert rep["no_reference"] == {"48449283-114": 30}
    assert rep["compare"]["rows_qdb"] == 240            # the bus-only rows are not in the comparison
    assert any(l.startswith("no reference") and "48449283-114" in l for l in lines)


def test_explicitly_requested_bus_only_stream_is_not_a_pass():
    e = events()
    rep, lines = run(e, e + bus_only(), streams=[("48449283", "114")])
    assert not rep["ok"] and rep["checks"]["reference"] is False, lines
    assert any("nothing compared" in l for l in lines)


def test_kusto_stream_missing_from_ct_depth_still_fails_with_a_reference_present():
    e = events()
    qdb = [x for x in e if x["sid"] != "41"]           # ct_depth lost all XAUUSD rows
    rep, _ = run(e, qdb)
    assert rep["checks"]["counts"] is False and rep["checks"]["keys"] is False
    assert rep["no_reference"] == {}


def test_window_is_clipped_to_the_oldest_ct_depth_row():
    e = events()
    rep, lines = run(e, e[120:])                 # QuestDB only has the last hour (TTL / bus start)
    assert rep["ok"], lines
    assert any(l.startswith("note: ct_depth starts at") for l in lines)
    assert rep["compare"]["rows_qdb"] == rep["compare"]["rows_kql"]


def test_lag_gate_against_a_baseline_window():
    e = events()
    base_start = T0 - timedelta(hours=2)
    k = FakeKusto(e + [ev("48664595", "41", 1, base_start - timedelta(hours=1)),
                       ev("48664595", "10026", 2, base_start - timedelta(hours=1))],
                  lag_p50=dict())
    k.lag_p50[base_start - timedelta(hours=2)] = 780.0     # baseline p50
    lines = []
    conf = cfg(checks=["lag"], baseline_since=(base_start - timedelta(hours=2)).isoformat(),
               baseline_until=base_start.isoformat())
    rep = c.run_checks(conf, kql=Kql(runner=k), db=FakeQdb(e), now=T0 + timedelta(minutes=5), out=lines.append)
    assert rep["checks"]["lag"] is True and rep["lag"]["p50_increase_ms"] == dict([("48664595-10026", 20.0),
                                                                                   ("48664595-41", 20.0)])
    k.lag_p50[base_start - timedelta(hours=2)] = 700.0
    rep = c.run_checks(conf, kql=Kql(runner=k), db=FakeQdb(e), now=T0 + timedelta(minutes=5), out=lines.append)
    assert rep["checks"]["lag"] is False


def test_stream_filter_and_parsing():
    assert c.parse_streams("48664595-41, 48664595-10026") == [("48664595", "41"), ("48664595", "10026")]
    with pytest.raises(SystemExit):
        c.parse_streams("XAUUSD")
    assert "ctidTraderAccountId == '1' and symbolId == '2'" in c.kql_stream_filter([("1", "2")])
    assert c.qdb_stream_filter([("1", "2")]) == " AND ((account = '1' AND symbol_id = '2'))"
    e = events()
    k = FakeKusto(e)
    c.run_checks(cfg(streams=[("48664595", "41")], checks=["counts"]), kql=Kql(runner=k), db=FakeQdb(e),
                 now=T0 + timedelta(minutes=5), out=lambda *_: None)
    assert all("symbolId == '41'" in q for q in k.queries)


def test_missing_table_is_an_error():
    with pytest.raises(RuntimeError):
        c.run_checks(cfg(), kql=Kql(runner=FakeKusto([])), db=FakeQdb([], exists=False), now=T0, out=lambda *_: None)


def test_kql_helpers():
    assert kdt(1_795_168_801_234_567) == "datetime(2026-11-20T10:00:01.234567Z)"
    assert parse_env("A=1\n# x\nexport B='two'\nC=a=b\n") == dict(A="1", B="two", C="a=b")
    assert Kql(runner=lambda q: q).query("{TABLE} | take 1") == "agg_dom | take 1"

"""Per-symbol signal sources ([signal] table): data collection is independent of execution.

`symbols` are the cTrader symbols the instance TRADES (resolved by name on the .env account's broker; orders,
quotes and stops always go there). The `[signal]` table says where each traded symbol's signal bars come from:

  BTCUSD = { venue = "binance", symbol = "BTCUSDT" }                      Binance USD-M book ticker in QuestDB
  XAUUSD = { venue = "ctrader", account = "48664595", symbol_id = 41 }    a collected cTrader account (KQL /
                                                                          QuestDB ct_depth, per [data] source)

The collection account and symbol id of a venue = "ctrader" entry are explicit config, never read from .env,
so the collected account can differ from the trading account. SignalSource fans one fetch out to the
per-account / per-venue sources, rewrites the collected symbol id back to the traded symbolId, and returns one
KqlFetch-shaped result (buckets + watermark per traded symbolId), so the runner's freshness and gap gates apply
per symbol unchanged. Without a [signal] table this module is not used.
"""
from __future__ import annotations

import dataclasses
from typing import Mapping, Optional

from twisted.internet import defer

from .kql_source import KqlSource
from .qdb_binance_source import QdbBinanceSource, QdbError
from .qdb_source import AutoSource, QdbFetch, QdbSource


def _unwrap(f):
    if f.check(defer.FirstError):
        return f.value.subFailure
    return f


class SignalSource:
    """fetch(symbol_ids, from_ms, to_ms) -> Deferred[QdbFetch] over the parts; any part's failure fails it.

    parts: [(source, {traded symbolId: the source's own symbolId})]"""

    name = "signal"

    def __init__(self, parts: list, timeout_s: float = 10.0):
        self.parts = parts
        self.timeout_s = timeout_s
        self.calls = 0

    @classmethod
    def from_settings(cls, settings, names: Mapping[int, str], reactor=None) -> "SignalSource":
        """names: traded symbolId -> cTrader symbol name (the runner's resolved specs)."""
        by_name = {n: int(sid) for sid, n in names.items()}
        sig = settings.signal or {}
        parts: list = []
        bn = {by_name[c]: e["symbol"] for c, e in sig.items() if e["venue"] == "binance" and c in by_name}
        if bn:
            src = QdbBinanceSource(None, settings.data_qdb_url, timeout_s=settings.data_timeout_s, reactor=reactor,
                                   by_id=bn)
            parts.append((src, {sid: sid for sid in bn}))
        cls_of = {"kql": KqlSource, "questdb": QdbSource, "auto": AutoSource}
        by_acct: dict = {}
        for c, e in sig.items():
            if e["venue"] == "ctrader" and c in by_name:
                by_acct.setdefault(e["account"], {})[by_name[c]] = int(e["symbol_id"])
        for acct, idmap in sorted(by_acct.items()):
            src = cls_of[settings.data_source].from_settings(settings, reactor=reactor, account=acct)
            parts.append((src, idmap))
        return cls(parts, settings.data_timeout_s)

    def fetch(self, symbol_ids, from_ms: int, to_ms: int, timeout_s: Optional[float] = None) -> defer.Deferred:
        self.calls += 1
        want = {int(s) for s in symbol_ids}
        known = {sid for _, m in self.parts for sid in m}
        if want - known:
            return defer.fail(QdbError(f"[signal] has no source for symbolId {sorted(want - known)}"))
        jobs = []
        for src, idmap in self.parts:
            mine = {sid: ssid for sid, ssid in idmap.items() if sid in want}
            if mine:
                jobs.append((src, mine))
        ds = [defer.maybeDeferred(src.fetch, sorted(set(m.values())), from_ms, to_ms, timeout_s) for src, m in jobs]
        d = defer.gatherResults(ds, consumeErrors=True)
        d.addErrback(_unwrap)
        d.addCallback(lambda results: _merge(results, [m for _, m in jobs]))
        return d


def _merge(results: list, maps: list) -> QdbFetch:
    out = QdbFetch(results[0].request, {}, {})
    out.accounts = {}                      # symbolId -> stream owner label for the runner's log lines
    starts = []
    for res, m in zip(results, maps):
        acct = getattr(res.request, "account", "")
        used, why, accts = getattr(res, "used", None) or {}, getattr(res, "why", None) or {}, \
            getattr(res, "accounts", None) or {}
        for sid, ssid in m.items():
            bks = res.buckets.get(ssid, [])
            out.buckets[sid] = bks if ssid == sid else [dataclasses.replace(b, symbol_id=sid) for b in bks]
            out.watermark[sid] = res.watermark.get(ssid)
            if ssid in used:
                out.used[sid] = used[ssid]
            if ssid in why:
                out.why[sid] = why[ssid]
            out.accounts[sid] = accts.get(ssid) or (f"ctrader:{acct}" if acct else "")
        ds = getattr(res, "data_start_ms", None)
        if ds is not None:
            starts.append(ds)
    out.data_start_ms = max(starts) if starts else None
    return out

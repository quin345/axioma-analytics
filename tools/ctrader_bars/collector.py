"""Long-running, read-only trendbar collector for one symbol.

Each cycle, per period (M1 .. MN1):
  1. backfill, if not finished: walk back from the oldest stored bar (or now) to FLOOR_MS, page by page, until an
     empty window. Progress is stored after every page, so a restart resumes where it stopped.
  2. live: fetch [newest stored - period, now] and upsert (re-fetches the forming bar).
Requests go through ReadOnlySession, which spaces sends at MAX_RPS (2/s, under the 5/s historical-data limit) and
backs off on REQUEST_FREQUENCY_EXCEEDED. Any other error propagates: the process exits 1 and systemd restarts it.
"""
import logging
import time

from tools.ctrader_backfill import _vendor  # noqa: F401  (vendored ctrader_open_api)
from twisted.internet import defer, reactor, task
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAGetTrendbarsReq, ProtoOAGetTrendbarsRes, ProtoOASymbolByIdReq, ProtoOASymbolByIdRes)
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import ProtoOATrendbarPeriod

from tools.ctrader_backfill.session import BACKOFF_S, RATE_LIMIT_CODES, CTraderError, ReadOnlySession

from .decode import decode_bar
from .fabric_store import is_closed
from .paging import CAP_BARS, FLOOR_MS, PERIOD_MS, next_hi

log = logging.getLogger(__name__)
CYCLE_S = 60


class BarSession(ReadOnlySession):
    @defer.inlineCallbacks
    def symbol_digits(self, symbol_id):
        r = yield self._request(ProtoOASymbolByIdReq(ctidTraderAccountId=self.creds.account_id, symbolId=[symbol_id]))
        assert isinstance(r, ProtoOASymbolByIdRes)
        if not r.symbol:
            raise CTraderError(f"symbol {symbol_id} not returned by ProtoOASymbolByIdReq")
        return r.symbol[0].digits

    @defer.inlineCallbacks
    def get_trendbars(self, symbol_id, period, frm_ms, to_ms, count=CAP_BARS):
        """One page: the newest bars in [frm_ms, to_ms], as raw ProtoOATrendbar messages. Backs off on rate limits."""
        req = ProtoOAGetTrendbarsReq(ctidTraderAccountId=self.creds.account_id, symbolId=symbol_id,
                                     period=ProtoOATrendbarPeriod.Value(period),
                                     fromTimestamp=frm_ms, toTimestamp=to_ms, count=count)
        attempt = 0
        while True:
            try:
                res = yield self._request(req)
                break
            except CTraderError as e:
                if any(code in str(e) for code in RATE_LIMIT_CODES) and attempt < len(BACKOFF_S):
                    log.warning("rate limited on trendbars %s, backing off %ss", period, BACKOFF_S[attempt])
                    yield task.deferLater(reactor, BACKOFF_S[attempt], lambda: None)
                    attempt += 1
                    continue
                raise
        assert isinstance(res, ProtoOAGetTrendbarsRes)
        return list(res.trendbar)


@defer.inlineCallbacks
def fetch_range(session, store, symbol_id, period, lo_ms, hi_ms, now_ms):
    """Page backwards from hi_ms until an empty window, or until the walk passes lo_ms. Only closed bars are stored.
    Returns (pages fetched, reached the end of the window)."""
    pages = 0
    cur_hi = hi_ms
    while cur_hi is not None:
        raw = yield session.get_trendbars(symbol_id, period, lo_ms, cur_hi)
        pages += 1
        if not raw:
            return pages, True  # nothing older in the window: history start reached (backfill) or no new bars
        bars = [decode_bar(tb) for tb in raw]
        bars = [b for b in bars if b.open_ms >= lo_ms]
        store.write_page(period, [b for b in bars if is_closed(b.open_ms, PERIOD_MS[period], now_ms)])
        if not bars:
            return pages, True
        oldest = min(b.open_ms for b in bars)
        cur_hi = next_hi(oldest, cur_hi, lo_ms)
        if pages > 100000:
            raise RuntimeError(f"{period}: too many pages")
    return pages, False


@defer.inlineCallbacks
def backfill_period(session, store, symbol_id, period, now_ms):
    p = store.progress(period)
    if p["backfill_done"]:
        return
    hi = (p["oldest_ms"] - 1) if p["oldest_ms"] is not None else now_ms
    pages, _ = yield fetch_range(session, store, symbol_id, period, FLOOR_MS, hi, now_ms)
    store.mark_backfill_done(period)
    log.info("backfill %s done: pages=%d bars=%d", period, pages, store.count(period))


@defer.inlineCallbacks
def live_period(session, store, symbol_id, period, now_ms):
    p = store.progress(period)
    if not p["backfill_done"] or p["newest_ms"] is None:
        return
    lo = p["newest_ms"] - PERIOD_MS[period]  # re-fetch the last stored bar (it may still be forming)
    yield fetch_range(session, store, symbol_id, period, lo, now_ms, now_ms)


@defer.inlineCallbacks
def run(session, store, symbol_name, periods, cycle_s=CYCLE_S, once=False):
    symbol_id = yield session.open(symbol_name)
    digits = yield session.symbol_digits(symbol_id)  # logged for the record; prices are scaled by 1e5 regardless
    log.info("symbol %s id=%s digits=%s periods=%s", symbol_name, symbol_id, digits, ",".join(periods))
    while True:
        now_ms = int(time.time() * 1000)
        for period in periods:
            yield backfill_period(session, store, symbol_id, period, now_ms)
            yield live_period(session, store, symbol_id, period, now_ms)
        log.info("cycle done")
        if once:
            return
        yield task.deferLater(reactor, cycle_s, lambda: None)

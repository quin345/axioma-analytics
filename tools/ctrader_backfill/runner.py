"""Backfill driver: per broker / side / UTC day, resumable via the checkpoint."""
import datetime as dt
import logging
from dataclasses import dataclass

from twisted.internet import defer

from .decode import decode_ticks
from .pagination import next_window

log = logging.getLogger(__name__)
DAY_MS = 86400000
SAFETY_LAG_MS = 3600 * 1000  # a day ending within 1h of now is "partial": not checkpointed


@dataclass
class Totals:
    """What a run did: rows fetched from the broker, and (Fabric) how many were new vs already there."""
    fetched: int = 0
    inserted: int = 0
    duplicate: int = 0
    unknown: int = 0         # fetched rows whose sink could not say new vs duplicate

    def add(self, r):
        self.fetched += r.fetched
        if r.inserted is None:
            self.unknown += r.fetched
        else:
            self.inserted += r.inserted
            self.duplicate += r.duplicate

    def __str__(self):
        s = f"fetched={self.fetched} inserted={self.inserted} duplicate={self.duplicate}"
        return s + (f" (new/duplicate unknown for {self.unknown})" if self.unknown else "")


def day_start_ms(d):
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp() * 1000)


def days_between(first, last):
    d = first
    while d <= last:
        yield d
        d += dt.timedelta(days=1)


@defer.inlineCallbacks
def fetch_day(session, symbol_id, side, day_ms, now_ms):
    """Returns (sorted [(ts_ms, price_int)], pages, complete)."""
    frm, to = day_ms, day_ms + DAY_MS - 1
    seen, pages = set(), 0
    cur = (frm, to)
    while cur is not None:
        raw, has_more = yield session.get_ticks(symbol_id, side, *cur)
        pages += 1
        ticks = decode_ticks(raw)
        seen.update(t for t in ticks if frm <= t[0] <= to)
        cur = next_window(cur[0], cur[1], ticks, has_more)
        if pages > 20000:
            raise RuntimeError("too many pages in one day")
    return sorted(seen), pages, to < now_ms - SAFETY_LAG_MS


@defer.inlineCallbacks
def run(session, sink, ckpt, creds, symbol_name, days, store_symbol="XAUUSD", sides=("bid", "ask"), now_ms=None, deadline=None,
        call=None):
    """call(fn, *args) -> Deferred runs the (blocking) sink writes; main passes threads.deferToThread so a slow
    Fabric bulk insert does not stall the reactor (and with it the broker connection)."""
    call = call or defer.maybeDeferred
    import time
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    symbol_id = yield session.open(symbol_name)
    log.info("account %s: %s -> symbol_id %s", creds.account_id, symbol_name, symbol_id)
    total = Totals()
    for d in days:
        dms = day_start_ms(d)
        if dms > now_ms:
            break
        todo = [side for side in sides if not ckpt.is_done(creds.broker, side, d.isoformat())]
        if not todo:
            continue
        # both sides of a day in flight together: 2 requests/s in total, the API limit we respect
        results = yield defer.gatherResults(
            [fetch_day(session, symbol_id, side, dms, now_ms) for side in todo], consumeErrors=True)
        for side, (ticks, pages, complete) in zip(todo, results):
            key = d.isoformat()
            res = yield call(sink.write_ticks, creds.broker, creds.account_id, symbol_id,
                                            store_symbol, side, dms, ticks)
            status = ("ok" if ticks else "empty") if complete else "partial"
            counts = "" if res.inserted is None else f" inserted={res.inserted} duplicate={res.duplicate}"
            yield call(sink.write_log, creds.broker, symbol_id, side, dms, len(ticks), status,
                       f"pages={pages}{counts}")
            if complete:
                ckpt.mark(creds.broker, side, key, len(ticks))
            total.add(res)
            log.info("%s %s %s rows=%d%s pages=%d %s", creds.broker, side, key, len(ticks), counts, pages, status)
    return total

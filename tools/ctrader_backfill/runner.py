"""Backfill driver: per broker / side / UTC day, resumable via the checkpoint."""
import datetime as dt
import logging

from twisted.internet import defer

from .decode import decode_ticks
from .ilp import log_line, tick_line
from .pagination import next_window

log = logging.getLogger(__name__)
DAY_MS = 86400000
SAFETY_LAG_MS = 3600 * 1000  # a day ending within 1h of now is "partial": not checkpointed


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
def run(session, qdb, ckpt, creds, symbol_name, days, store_symbol="XAUUSD", sides=("bid", "ask"), now_ms=None, deadline=None):
    import time
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    symbol_id = yield session.open(symbol_name)
    log.info("account %s: %s -> symbol_id %s", creds.account_id, symbol_name, symbol_id)
    total = 0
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
            lines = [tick_line(creds.broker, creds.account_id, symbol_id, store_symbol, side, ts, p)
                     for ts, p in ticks]
            yield defer.maybeDeferred(qdb.write_lines, lines)
            status = ("ok" if ticks else "empty") if complete else "partial"
            qdb.write_lines([log_line(creds.broker, symbol_id, side, dms, len(ticks), status, f"pages={pages}")])
            if complete:
                ckpt.mark(creds.broker, side, key, len(ticks))
            total += len(ticks)
            log.info("%s %s %s rows=%d pages=%d %s", creds.broker, side, key, len(ticks), pages, status)
    return total

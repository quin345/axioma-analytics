"""Window pagination for ProtoOAGetTickDataReq.

The server returns at most N ticks per response and sets hasMore when the window holds
more. Ordering is detected from the decoded batch (descending = newest first, which is
what cTrader does): the next request shrinks `to` to the oldest tick seen. If ascending,
`from` is advanced to the newest tick seen. Both bounds are inclusive, so the boundary
tick is fetched again; the QuestDB DEDUP keys absorb it and we drop it here too.
"""


class PaginationError(RuntimeError):
    pass


def next_window(frm, to, ticks, has_more):
    """ticks: decoded [(ts_ms, price)] of the last response. Returns the next (frm, to)
    or None when the window is exhausted."""
    if not has_more:
        return None
    if not ticks:
        raise PaginationError("hasMore=true with an empty page")
    first, last = ticks[0][0], ticks[-1][0]
    lo, hi = min(first, last), max(first, last)
    if first >= last:  # descending (newest first)
        new_to = lo if lo < to else lo - 1  # guarantee progress on a single-ms page
        if new_to < frm:
            return None
        return frm, new_to
    new_frm = hi if hi > frm else hi + 1
    if new_frm > to:
        return None
    return new_frm, to


def fetch_all(fetch_page, frm, to, max_pages=100000):
    """fetch_page(frm, to) -> (ticks, has_more). Returns sorted de-duplicated
    [(ts_ms, price_int)] within [frm, to]."""
    seen = set()
    pages = 0
    cur = (frm, to)
    while cur is not None:
        pages += 1
        if pages > max_pages:
            raise PaginationError("too many pages")
        ticks, has_more = fetch_page(*cur)
        for t in ticks:
            if frm <= t[0] <= to:
                seen.add(t)
        cur = next_window(cur[0], cur[1], ticks, has_more)
    return sorted(seen)

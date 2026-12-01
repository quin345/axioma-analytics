"""Pure helpers for ProtoOAGetTrendbarsReq paging. No network, no Twisted.

Observed behaviour (XAUUSD.pro, acgmarkets demo, M1, 2026-12): a request returns the NEWEST bars whose open time
lies in [fromTimestamp, toTimestamp], capped at 14000 (count above the cap is clipped to it). So history is walked
backwards: request [floor, to], then move `to` to the oldest bar returned minus 1 ms. A window that comes back empty
means there is no older history; that is the only end condition used, because a short page does not prove the cap
was not hit.
"""

CAP_BARS = 14000  # documented per-request maximum; the request asks for this many
MINUTE_MS = 60_000
PERIOD_MS = {
    "M1": MINUTE_MS, "M2": 2 * MINUTE_MS, "M3": 3 * MINUTE_MS, "M4": 4 * MINUTE_MS, "M5": 5 * MINUTE_MS,
    "M10": 10 * MINUTE_MS, "M15": 15 * MINUTE_MS, "M30": 30 * MINUTE_MS, "H1": 60 * MINUTE_MS,
    "H4": 240 * MINUTE_MS, "H12": 720 * MINUTE_MS, "D1": 1440 * MINUTE_MS,
    "W1": 7 * 1440 * MINUTE_MS, "MN1": 31 * 1440 * MINUTE_MS,  # approximate: used only as a live-overlap margin
}
# Lower bound for "all history": 2000-01-01 UTC. Nothing older is expected from the broker.
FLOOR_MS = 946_684_800_000


def next_hi(oldest_open_ms, hi_ms, lo_ms):
    """Next `to` when paging backwards, or None when the walk must stop.

    oldest_open_ms: earliest bar open time in the page just received (the page was non-empty).
    """
    if oldest_open_ms is None:
        return None
    new_hi = oldest_open_ms - 1
    if new_hi >= hi_ms or new_hi < lo_ms:
        return None  # no progress, or already below the requested lower bound
    return new_hi

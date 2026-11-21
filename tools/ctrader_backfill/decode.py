"""Decode ProtoOAGetTickDataRes.tickData.

Wire format: the first element carries an absolute timestamp (ms) and absolute price
(1e-5 units); every following element carries a delta relative to the PREVIOUS decoded
element (deltas are negative when the server returns newest-first).
"""

PRICE_SCALE = 100000


def decode_ticks(tick_data):
    """Iterable of objects with .timestamp/.tick (or (ts, tick) pairs) -> [(ts_ms, price_int)]
    in wire order."""
    out = []
    ts = price = 0
    for i, t in enumerate(tick_data):
        t_ts, t_tick = (t.timestamp, t.tick) if hasattr(t, "timestamp") else t
        if i == 0:
            ts, price = t_ts, t_tick
        else:
            ts += t_ts
            price += t_tick
        out.append((ts, price))
    return out


def price_of(price_int):
    return round(price_int / PRICE_SCALE, 5)

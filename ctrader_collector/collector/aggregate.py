from datetime import datetime, timezone


def build_aggregate(bids, asks, *, seq, timestamp_ms, broker,
                    account_id, symbol_id, valid):
    """
    bids, asks:    lists of (price, size), best first, from OrderBook.snapshot()
    seq:           event sequence number
    timestamp_ms:  event timestamp from cTrader, in milliseconds
    """
    total_bid = sum(size for _, size in bids)
    total_ask = sum(size for _, size in asks)

    # Snapshot is sorted best-first, so the top level is the best price.
    best_bid = bids[0][0] if bids else None
    best_ask = asks[0][0] if asks else None

    vwap_bid = _vwap(bids, total_bid)
    vwap_ask = _vwap(asks, total_ask)

    imbalance = total_bid - total_ask
    imbalance_ratio = _safe_div(imbalance, total_bid + total_ask)

    vwap_spread = _diff(vwap_ask, vwap_bid)
    mid = _mid(best_bid, best_ask)
    rel_spread = _safe_div(_diff(best_ask, best_bid), mid)
    rel_vwap_spread = _safe_div(vwap_spread, mid)

    return {
        "eventId": f"{account_id}-{symbol_id}-{seq}",
        "timestamp": _iso_utc(timestamp_ms),
        "eventSeq": seq,
        "eventDate": _date_utc(timestamp_ms),
        "total_bid": float(total_bid),
        "total_ask": float(total_ask),
        "best_bid": _float_or_none(best_bid),
        "best_ask": _float_or_none(best_ask),
        "imbalance": float(imbalance),
        "imbalance_ratio": _float_or_none(imbalance_ratio),
        "vwap_bid": _float_or_none(vwap_bid),
        "vwap_ask": _float_or_none(vwap_ask),
        "vwap_spread": _float_or_none(vwap_spread),
        "rel_spread": _float_or_none(rel_spread),
        "rel_vwap_spread": _float_or_none(rel_vwap_spread),
        "broker": broker,
        "ctidTraderAccountId": str(account_id),
        "symbolId": str(symbol_id),
        "valid": valid,
    }


# ---- helpers ----

def _vwap(levels, total_size):
    if total_size == 0:
        return None
    return sum(price * size for price, size in levels) / total_size


def _mid(best_bid, best_ask):
    if best_bid is None or best_ask is None:
        return None
    return (best_bid + best_ask) / 2


def _diff(a, b):
    if a is None or b is None:
        return None
    return a - b


def _safe_div(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def _float_or_none(x):
    return None if x is None else float(x)


def _iso_utc(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def _date_utc(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
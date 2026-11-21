"""Row builders for the retired Binance types (binance.depth_update, binance.book_l2; types.LEGACY).

No longer produced since 2026-11-21 and not in rows.questdb (the qdb-writer must keep skipping them), but the
stream retains them for 72 h and for part of that window they are the only copy: the Fabric shipper and
tools.replay_legacy turn them into market.bn_depth_update / market.bn_book_l2 rows, in the layout of the P1 dump
(PK (ts, symbol, final_update_id, side, price) resp. (ts, symbol, final_update_id), levels 1..10).
"""
from .ilp import Row

BOOK_L2_LEVELS = 10


def _depth_update(env):
    p = env.payload
    rows = []
    for side, levels in (("bid", p["bids"]), ("ask", p["asks"])):
        for px, qty in levels:
            rows.append(Row("bn_depth_update", {"symbol": p["symbol"], "side": side}, {
                "event_ts": env.ts_event, "recv_ts": env.ts_recv,
                "first_update_id": p["first_update_id"], "final_update_id": p["final_update_id"],
                "prev_final_update_id": p["prev_final_update_id"], "price": px, "qty": qty},
                env.ts_exch))
    return rows


def _book_l2(env):
    p = env.payload
    cols = {"event_ts": env.ts_event, "recv_ts": env.ts_recv, "final_update_id": p["final_update_id"]}
    for side, levels in (("bid", p["bids"]), ("ask", p["asks"])):
        for i, (px, qty) in enumerate(levels[:BOOK_L2_LEVELS], 1):
            cols[f"{side}_px_{i}"] = px
            cols[f"{side}_qty_{i}"] = qty
    cols["bid_qty_sum_10"] = p["bid_qty_sum_10"]
    cols["ask_qty_sum_10"] = p["ask_qty_sum_10"]
    for k in ("mid", "microprice"):
        if k in p:
            cols[k] = p[k]
    return [Row("bn_book_l2", {"symbol": p["symbol"]}, cols, env.ts_exch)]


_BUILDERS = {"binance.depth_update": _depth_update, "binance.book_l2": _book_l2}


def legacy_supported(type_):
    return type_ in _BUILDERS


def legacy_rows(env):
    """Envelope of a retired type -> [Row] (logical tables bn_depth_update / bn_book_l2)."""
    return _BUILDERS[env.type](env)

"""Deployability gap: which roles / features of a strategy the live bot (ctrader_autotrade, main) can compute.

The bot today (autotrade/features.py, strategy.py): 10 s buckets of one feed per traded symbol (kql agg_dom,
questdb ct_depth, or questdb_binance bn_book_ticker of one Binance symbol) -> mid OHLC, spread, realised vol,
quote-update count, a quote-weighted VAP. Roles are hard-wired: direction = z of poc_reversion (POC window per
timeframe, 60 min at 1m), confirm = z of range_reversal_12m (journal or sign gate), size = half size when
events_z > vol_shrink_z; hold = one bar with same-side rollover; no filter role. Anything else needs bot work.
"""
from . import registry as R

BOT_DIRECTION = dict(C05="poc_reversion_1h on 1m (quote-update-weighted VAP of 10 s mids, not traded volume)")
BOT_CONFIRM = dict()            # range_reversal_12m only; C04 here is a 60-bar range: not the same feature
BOT_SIZE = dict(C12="events_z (quote updates; the registry's trade count is a different input)")


def gaps(sp, symbol):
    """(bot_gaps, live_ok) lists of strings for a strategy spec."""
    by = R.by_key(symbol)
    need, ok = [], []
    roles = sp.get("roles") or dict()
    if not roles.get("direction"):
        return ["no direction role: nothing to deploy"], ok
    for role, r in roles.items():
        h = by.get(r["key"])
        if h is None:
            continue
        live = h.live
        if role == "direction" and r["key"] in BOT_DIRECTION:
            ok.append("direction " + r["key"] + ": " + BOT_DIRECTION[r["key"]])
            if not live.startswith("yes"):
                need.append("direction " + r["key"] + " " + h.name + ": " + live)
        elif role == "size" and r["key"] in BOT_SIZE:
            ok.append("size " + r["key"] + ": " + BOT_SIZE[r["key"]])
            need.append("size " + r["key"] + " " + h.name + ": " + live)
        else:
            need.append(role + " " + r["key"] + " " + h.name + ": bot role is hard-wired to another signal; "
                        + "feature " + ("computable from bars today" if live.startswith("yes") else live))
    if roles.get("filter"):
        need.append("filter role: the bot has no filter gate (spread_guard compares the CFD spread only)")
    if sp.get("hold_bars") and sp["hold_bars"] > 1:
        need.append("hold " + str(sp["hold_bars"]) + " bars: the bot exits after one bar (min-hold setting needed, "
                    "EXECUTION_PLAYBOOK lever 2)")
    if symbol == "XAUUSDT":
        ok.append("signal feed: [data] source questdb_binance with binance_symbols XAUUSD = XAUUSDT exists (ax15m-bn)")
    return need, ok

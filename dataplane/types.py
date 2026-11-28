"""Registry of event types: which stream and subject each type uses.

Subjects follow section 3.7: md.<venue>.<kind>.<instrument...>, ops.<venue>.<kind>.<instrument>.
"""
import re
from collections import namedtuple

# subject_fn(payload) -> list of subject tokens after "<prefix>.<venue>.<kind>"
TypeSpec = namedtuple("TypeSpec", "name stream prefix venue kind instrument ts_exch_required")

_BAD = re.compile(r"[^A-Za-z0-9_\-]")


def token(s):
    """Make one subject token: NATS forbids '.', '*', '>' and whitespace inside a token."""
    t = _BAD.sub("_", str(s))
    return t or "_"


def _sym(p):
    return [token(p["symbol"])]


def _market(p):
    # binance.trading_session: one message per underlying market, not per symbol
    return [token(p["market"])]


def _ct(p):
    # depth keeps today's agg_dom field names; spot uses snake_case
    if "ctidTraderAccountId" in p:
        return [token(p["broker"]), token(p["ctidTraderAccountId"]), token(p["symbolId"])]
    return [token(p["broker"]), token(p["account"]), token(p["symbol_id"])]


def _spec(name, stream, prefix, instrument, ts_exch_required=True):
    venue, kind = name.split(".", 1)
    return TypeSpec(name, stream, prefix, venue, kind, instrument, ts_exch_required)


TYPES = {t.name: t for t in (
    _spec("binance.book_ticker", "MD_BINANCE", "md", _sym),
    _spec("binance.book_l5", "MD_BINANCE", "md", _sym),
    # legacy: no longer produced (2026-11-21), kept so retained stream messages still decode; the
    # qdb-writer skips them (rows.questdb has no builder)
    _spec("binance.depth_update", "MD_BINANCE", "md", _sym),
    _spec("binance.agg_trade", "MD_BINANCE", "md", _sym),
    _spec("binance.mark_price", "MD_BINANCE", "md", _sym),
    _spec("binance.depth_snapshot", "MD_BINANCE", "md", _sym),
    _spec("binance.book_l2", "MD_BINANCE", "md", _sym),     # legacy, see above
    _spec("binance.collector_event", "OPS", "ops", _sym, ts_exch_required=False),
    # bn-collector only (2026-11-28; the Python rollback collector does not produce them):
    # liquidations (md.binance.forceorder.<SYMBOL>), the per-host trading session
    # (md.binance.trading_session.<MARKET>) and the optional top-20 book (BOOK_LEVELS_STORED > 5)
    _spec("binance.forceorder", "MD_BINANCE", "md", _sym),
    _spec("binance.trading_session", "MD_BINANCE", "md", _market),
    _spec("binance.book_l20", "MD_BINANCE", "md", _sym),
    _spec("ctrader.depth", "MD_CTRADER", "md", _ct),
    _spec("ctrader.spot", "MD_CTRADER", "md", _ct),
)}


# Types no longer produced (still decodable): they have no golden sample / QuestDB layout.
LEGACY = frozenset({"binance.depth_update", "binance.book_l2"})


def subject_for(type_, payload):
    t = TYPES[type_]
    return ".".join([t.prefix, t.venue, t.kind] + t.instrument(payload))

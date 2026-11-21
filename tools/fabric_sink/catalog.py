"""The target layout (contract): which sources land in which schema.table."""
from __future__ import annotations

import os

from .archive import ArchiveSource, all_specs
from .questdb import QuestDB
from .sources import QuestSource, SqliteSource

SQLITE_PATH = os.environ.get("FABRIC_SQLITE", "/root/axioma-analytics/webapp/data/axioma.db")

# (table, granularity)
MARKET = [
    ("ct_tick", "day"), ("ct_backfill_log", "month"), ("bn_book_ticker", "day"),
    ("bn_agg_trade", "day"), ("bn_depth_update", "day"), ("bn_depth_snapshot", "day"),
    ("bn_book_l2", "day"), ("bn_book_l5", "day"), ("bn_mark_price", "day"), ("bn_collector_event", "month"),
]
TRADING = ["at_run", "at_signal", "at_order", "at_fill", "at_trade", "at_risk_event", "at_transition",
           "at_bar", "at_schema_version"]
_MK = ("ctid_trader_account", "symbol_id", "slot_end")
# (table, text time column for meta.datasets, primary key = the SQLite PK; vap_level has none -> heap)
BARS = [("metrics_1m", "slot_end", _MK), ("metrics_5m", "slot_end", _MK), ("metrics_15m", "slot_end", _MK),
        ("metrics_30m", "slot_end", _MK), ("metrics_1h", "slot_end", _MK), ("vap_level", None, ()),
        ("vap_run", "as_of", ("id",)), ("symbol_manual", "updated_at", ("broker", "ctid_trader_account", "symbol_id"))]


def build_sources(qdb: QuestDB | None = None) -> dict:
    """{'market.ct_tick': Source, ...} in load order (market, trading, bars, archive)."""
    qdb = qdb or QuestDB()
    out = {}
    for t, gran in MARKET:
        out[f"market.{t}"] = QuestSource(qdb, t, "market", gran, f"QuestDB {t} (collector/ctrader tick store)")
    for t in TRADING:
        out[f"trading.{t}"] = QuestSource(qdb, t, "trading", "month",
                                          f"QuestDB {t} (autotrade journal warehouse)")
    for t, tc, pk in BARS:
        out[f"bars.{t}"] = SqliteSource(SQLITE_PATH, t, "bars", tc, f"SQLite webapp record store: {t}", pk)
    for name, spec in all_specs().items():
        out[f"archive.{name}"] = ArchiveSource(spec)
    return out

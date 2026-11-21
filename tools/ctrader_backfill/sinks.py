"""Where the backfilled ticks go (docs/DATA_PLATFORM.md P7b).

Fabric `market.ct_tick` is the primary target; QuestDB `ct_tick` is optional while it still exists (dropped in P9):
    BACKFILL_FABRIC=0   no Fabric writes (QuestDB only; default on)
    BACKFILL_QDB=0      no QuestDB writes; =1 force them; unset = auto: on only while QuestDB has ct_tick (off after P9)

Fabric's PRIMARY KEY (ts, broker, symbol_id, side, price) WITH (IGNORE_DUP_KEY = ON) makes a re-run harmless. To
*report* it, `FabricSink.write_ticks` counts the rows of the (broker, symbol_id, side, UTC day) slice before and
after the bulk insert: inserted = after - before, duplicate = fetched - inserted. A re-run of a window that is
already loaded therefore reports inserted=0 (the P7b gate). QuestDB DEDUP cannot say, so its sink reports None.
"""
from __future__ import annotations

import datetime as dt
import logging
import math
import os
from dataclasses import dataclass
from typing import Optional

from .decode import price_of
from .ilp import log_line, tick_line

log = logging.getLogger(__name__)
EPOCH = dt.datetime(1970, 1, 1)
DAY_MS = 86400000


@dataclass
class TickResult:
    fetched: int
    inserted: Optional[int] = None       # None: the sink cannot tell (QuestDB DEDUP UPSERT)
    duplicate: Optional[int] = None


def ms_dt(ms: int) -> dt.datetime:
    return EPOCH + dt.timedelta(milliseconds=int(ms))


def env_on(name: str, default: bool = True) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() not in ("0", "false", "no", "off", "")


class QuestSink:
    name = "questdb"

    def __init__(self, qdb):
        self.qdb = qdb

    def ensure(self):
        self.qdb.ensure_tables()

    def write_ticks(self, broker, account, symbol_id, symbol, side, day_ms, ticks) -> TickResult:
        self.qdb.write_lines([tick_line(broker, account, symbol_id, symbol, side, ts, p) for ts, p in ticks])
        return TickResult(len(ticks))

    def write_log(self, broker, symbol_id, side, day_ms, rows, status, detail):
        self.qdb.write_lines([log_line(broker, symbol_id, side, day_ms, rows, status, detail)])


class FabricSink:
    name = "fabric"
    TICK = "market.ct_tick"
    LOG = "market.ct_backfill_log"
    COLS = ["ts", "broker", "account", "symbol_id", "symbol", "side", "price"]

    def __init__(self, fab, retry=None):
        self.fab = fab
        if retry is None:
            from tools.fabric_sink.db import retry as retry_fn
            retry = lambda fn, what: retry_fn(fn, attempts=4, base=5.0, cap=60.0, log=log.warning, what=what)  # noqa: E731
        self.retry = retry

    def ensure(self):
        """Both tables come from the P1 dump (fabric_sink init); fail early when they are missing."""
        for t in (self.TICK, self.LOG):
            self.fab.scalar(f"SELECT TOP 1 1 FROM {t}")

    def count(self, broker, symbol_id, side, day_ms) -> int:
        return int(self.fab.scalar(
            f"SELECT COUNT_BIG(*) FROM {self.TICK} WHERE broker = ? AND symbol_id = ? AND side = ? "
            "AND ts >= ? AND ts < ?", (broker, str(symbol_id), side, ms_dt(day_ms), ms_dt(day_ms + DAY_MS))))

    def write_ticks(self, broker, account, symbol_id, symbol, side, day_ms, ticks) -> TickResult:
        if not ticks:
            return TickResult(0, 0, 0)
        import pyarrow as pa
        for ts, p in ticks:
            if not math.isfinite(price_of(p)):
                raise ValueError("non-finite price")
        n = len(ticks)
        tb = pa.table({
            "ts": pa.array([ms_dt(ts) for ts, _ in ticks], pa.timestamp("us")),
            "broker": pa.array([broker] * n, pa.string()),
            "account": pa.array([str(account)] * n, pa.string()),
            "symbol_id": pa.array([str(symbol_id)] * n, pa.string()),
            "symbol": pa.array([symbol] * n, pa.string()),
            "side": pa.array([side] * n, pa.string()),
            "price": pa.array([price_of(p) for _, p in ticks], pa.float64()),
        })
        before = self.count(broker, symbol_id, side, day_ms)

        def bulk():
            cur = self.fab.cursor()
            try:
                cur.bulkcopy_arrow(self.TICK, tb, batch_size=0, timeout=0, column_mappings=self.COLS)
            finally:
                cur.close()
        self.retry(bulk, f"ct_tick {broker} {side} {ms_dt(day_ms):%Y-%m-%d}")
        inserted = self.count(broker, symbol_id, side, day_ms) - before
        return TickResult(n, inserted, n - inserted)

    def write_log(self, broker, symbol_id, side, day_ms, rows, status, detail):
        self.fab.execute(f"INSERT INTO {self.LOG} (ts, broker, symbol_id, side, day, rows, status, detail) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None), broker, str(symbol_id), side,
                          ms_dt(day_ms), int(rows), status, str(detail)[:250]))


class Sinks:
    """Fan-out in order (Fabric first). Any sink failing raises, so the day is not checkpointed and is redone."""

    def __init__(self, sinks):
        if not sinks:
            raise ValueError("no sink enabled (BACKFILL_FABRIC=0 and BACKFILL_QDB=0)")
        self.sinks = list(sinks)

    def ensure(self):
        for s in self.sinks:
            s.ensure()

    def write_ticks(self, *a) -> TickResult:
        results = [s.write_ticks(*a) for s in self.sinks]
        return next((r for r in results if r.inserted is not None), results[0])

    def write_log(self, *a):
        for s in self.sinks:
            s.write_log(*a)


def build_sinks(questdb_url: str, fabric_cfg=None):
    """Sinks from the environment. fabric_cfg: a FabricConfig (default: load from the repo .env)."""
    out = []
    if env_on("BACKFILL_FABRIC"):
        from tools.fabric_sink.config import load_config
        from tools.fabric_sink.db import Fabric
        out.append(FabricSink(Fabric(fabric_cfg or load_config(), log.info)))
    if qdb_enabled(questdb_url):
        from .ilp import QuestDB
        out.append(QuestSink(QuestDB(questdb_url)))
    return Sinks(out)


def _qdb_has_tick(questdb_url: str) -> bool:
    import requests
    r = requests.get(questdb_url.rstrip("/") + "/exec", timeout=10,
                     params={"query": "SELECT table_name FROM tables() WHERE table_name = 'ct_tick'"})
    r.raise_for_status()
    return bool(r.json().get("dataset"))


def qdb_enabled(questdb_url: str, env=None, probe=None) -> bool:
    """Whether to write QuestDB ct_tick. BACKFILL_QDB set: as set (0/false/no/off = off). Unset: AUTO, on only
    while QuestDB still has the ct_tick table. P9 drops it (history is Fabric-only), and the auto default keeps the
    owner-installed cron line unchanged: without it the QuestDB sink would CREATE ct_tick again on the next run.
    QuestDB unreachable in auto mode = off (Fabric is the primary target)."""
    e = os.environ if env is None else env
    v = e.get("BACKFILL_QDB")
    if v is not None:
        return v.strip().lower() not in ("0", "false", "no", "off", "")
    try:
        on = (probe or _qdb_has_tick)(questdb_url)
    except Exception as exc:                 # noqa: BLE001
        log.warning("BACKFILL_QDB unset and QuestDB not reachable (%s): QuestDB target off", type(exc).__name__)
        return False
    log.info("BACKFILL_QDB unset: QuestDB ct_tick %s, QuestDB target %s", "present" if on else "absent (P9)",
             "on" if on else "off")
    return on

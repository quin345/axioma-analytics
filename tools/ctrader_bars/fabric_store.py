"""Fabric SQL store for collected trendbars: `bars.ctrader_ohlcv` (closed bars only) and `bars.ctrader_ohlcv_progress`.

Only CLOSED bars are written (open + period <= now). A bar that is still forming changes until it closes, so the
table stays append-only: PK (broker, account, symbol, period, ts) WITH (IGNORE_DUP_KEY = ON), loaded with
bulkcopy_arrow, so a retry or an overlapping live window cannot duplicate a row (same pattern as market.ct_tick).

Resume state: the oldest and newest stored bar per period come from MIN/MAX(ts) on the table; `backfill_done` is the
only extra state, in the progress table.
"""
import calendar
import datetime as dt

import pyarrow as pa

from tools.fabric_sink.db import retry

TABLE = "bars.ctrader_ohlcv"
PROGRESS = "bars.ctrader_ohlcv_progress"
EPOCH = dt.datetime(1970, 1, 1)

DDL = [
    f"""IF OBJECT_ID('{TABLE}') IS NULL
CREATE TABLE {TABLE} (
    broker varchar(32)  NOT NULL,
    account bigint      NOT NULL,
    symbol varchar(32)  NOT NULL,
    period varchar(4)   NOT NULL,
    ts datetime2(6)     NOT NULL,
    [open] float        NOT NULL,
    high float          NOT NULL,
    low float           NOT NULL,
    [close] float       NOT NULL,
    volume bigint       NOT NULL,
    CONSTRAINT pk_ctrader_ohlcv PRIMARY KEY CLUSTERED (broker, account, symbol, period, ts) WITH (IGNORE_DUP_KEY = ON)
) WITH (DATA_COMPRESSION = PAGE)""",
    f"""IF OBJECT_ID('{PROGRESS}') IS NULL
CREATE TABLE {PROGRESS} (
    broker varchar(32)  NOT NULL,
    account bigint      NOT NULL,
    symbol varchar(32)  NOT NULL,
    period varchar(4)   NOT NULL,
    backfill_done bit   NOT NULL,
    updated_at datetime2(6) NOT NULL,
    CONSTRAINT pk_ctrader_ohlcv_progress PRIMARY KEY (broker, account, symbol, period)
)""",
]


def ms_to_dt(ms):
    return EPOCH + dt.timedelta(milliseconds=int(ms))


def dt_to_ms(d):
    return calendar.timegm(d.timetuple()) * 1000 + d.microsecond // 1000


def is_closed(open_ms, period_ms, now_ms):
    return open_ms + period_ms <= now_ms


class FabricBarStore:
    def __init__(self, fab, broker, account, symbol, retry_fn=None):
        self.fab = fab
        self.broker = broker
        self.account = int(account)
        self.symbol = symbol
        self._retry = retry_fn or (lambda fn, what: retry(fn, attempts=6, base=5.0, cap=120.0, log=print, what=what))

    def ensure_schema(self):
        for stmt in DDL:
            self.fab.execute(stmt)

    def _key(self, period):
        return (self.broker, self.account, self.symbol, period)

    def progress(self, period):
        oldest, newest = self.fab.query(
            f"SELECT MIN(ts), MAX(ts) FROM {TABLE} WHERE broker=? AND account=? AND symbol=? AND period=?",
            self._key(period))[0]
        done = self.fab.query(
            f"SELECT backfill_done FROM {PROGRESS} WHERE broker=? AND account=? AND symbol=? AND period=?",
            self._key(period))
        return {
            "oldest_ms": dt_to_ms(oldest) if oldest is not None else None,
            "newest_ms": dt_to_ms(newest) if newest is not None else None,
            "backfill_done": bool(done and done[0][0]),
        }

    def write_page(self, period, bars):
        """bulkcopy of closed Bar objects; duplicates are dropped by the table's IGNORE_DUP_KEY."""
        if not bars:
            return 0
        n = len(bars)
        tb = pa.table({
            "broker": pa.array([self.broker] * n, pa.string()),
            "account": pa.array([self.account] * n, pa.int64()),
            "symbol": pa.array([self.symbol] * n, pa.string()),
            "period": pa.array([period] * n, pa.string()),
            "ts": pa.array([ms_to_dt(b.open_ms) for b in bars], pa.timestamp("us")),
            "open": pa.array([b.open for b in bars], pa.float64()),
            "high": pa.array([b.high for b in bars], pa.float64()),
            "low": pa.array([b.low for b in bars], pa.float64()),
            "close": pa.array([b.close for b in bars], pa.float64()),
            "volume": pa.array([b.volume for b in bars], pa.int64()),
        })
        columns = ["broker", "account", "symbol", "period", "ts", "open", "high", "low", "close", "volume"]

        def bulk():
            cur = self.fab.cursor()
            try:
                cur.bulkcopy_arrow(TABLE, tb, batch_size=0, timeout=0, column_mappings=columns)
            finally:
                cur.close()
        self._retry(bulk, f"bulkcopy {TABLE} {period}")
        return n

    def mark_backfill_done(self, period):
        self.fab.execute(
            f"""MERGE {PROGRESS} AS t
USING (SELECT ? AS broker, ? AS account, ? AS symbol, ? AS period) AS s
ON t.broker = s.broker AND t.account = s.account AND t.symbol = s.symbol AND t.period = s.period
WHEN MATCHED THEN UPDATE SET backfill_done = 1, updated_at = SYSUTCDATETIME()
WHEN NOT MATCHED THEN INSERT (broker, account, symbol, period, backfill_done, updated_at)
    VALUES (s.broker, s.account, s.symbol, s.period, 1, SYSUTCDATETIME());""", self._key(period))

    def count(self, period=None):
        if period is None:
            return self.fab.scalar(f"SELECT COUNT_BIG(*) FROM {TABLE} WHERE broker=? AND account=? AND symbol=?",
                                   (self.broker, self.account, self.symbol))
        return self.fab.scalar(f"SELECT COUNT_BIG(*) FROM {TABLE} WHERE broker=? AND account=? AND symbol=? AND period=?",
                               self._key(period))

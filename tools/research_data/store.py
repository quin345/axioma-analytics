"""Fabric SQL tables for the research inputs. Created if missing.

market.fred_daily           (series_id, obs_date) PK; generic FRED daily series. Revisions update in place.
market.cftc_disagg_weekly   (contract_code, report_date) PK; CFTC disaggregated positioning. Immutable history:
                            the PK carries IGNORE_DUP_KEY so a re-run cannot duplicate a week.
"""
import datetime as dt

import pyarrow as pa

from tools.fabric_sink.db import retry

FRED = "market.fred_daily"
CFTC = "market.cftc_disagg_weekly"
TFF = "market.cftc_tff_weekly"

DDL = [
    f"""IF OBJECT_ID('{FRED}') IS NULL
CREATE TABLE {FRED} (
    series_id varchar(32)   NOT NULL,
    obs_date date           NOT NULL,
    [value] float           NOT NULL,
    source varchar(32)      NOT NULL,
    fetched_at datetime2(6) NOT NULL,
    CONSTRAINT pk_fred_daily PRIMARY KEY CLUSTERED (series_id, obs_date)
) WITH (DATA_COMPRESSION = PAGE)""",
    f"""IF OBJECT_ID('{CFTC}') IS NULL
CREATE TABLE {CFTC} (
    contract_code varchar(16) NOT NULL,
    report_date date          NOT NULL,
    market_name varchar(128)  NOT NULL,
    open_interest bigint      NOT NULL,
    mm_long bigint            NOT NULL,
    mm_short bigint           NOT NULL,
    mm_spread bigint          NOT NULL,
    prod_long bigint          NOT NULL,
    prod_short bigint         NOT NULL,
    swap_long bigint          NOT NULL,
    swap_short bigint         NOT NULL,
    fetched_at datetime2(6)   NOT NULL,
    CONSTRAINT pk_cftc_disagg_weekly PRIMARY KEY CLUSTERED (contract_code, report_date) WITH (IGNORE_DUP_KEY = ON)
) WITH (DATA_COMPRESSION = PAGE)""",
    f"""IF OBJECT_ID('{TFF}') IS NULL
CREATE TABLE {TFF} (
    contract_code varchar(16) NOT NULL,
    report_date date          NOT NULL,
    market_name varchar(128)  NOT NULL,
    open_interest bigint      NOT NULL,
    lev_long bigint           NOT NULL,
    lev_short bigint          NOT NULL,
    am_long bigint            NOT NULL,
    am_short bigint           NOT NULL,
    dealer_long bigint        NOT NULL,
    dealer_short bigint       NOT NULL,
    fetched_at datetime2(6)   NOT NULL,
    CONSTRAINT pk_cftc_tff_weekly PRIMARY KEY CLUSTERED (contract_code, report_date) WITH (IGNORE_DUP_KEY = ON)
) WITH (DATA_COMPRESSION = PAGE)""",
]


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


class ResearchStore:
    def __init__(self, fab, retry_fn=None):
        self.fab = fab
        self._retry = retry_fn or (lambda fn, what: retry(fn, attempts=6, base=5.0, cap=120.0, log=print, what=what))

    def ensure(self):
        for stmt in DDL:
            self.fab.execute(stmt)

    def sync_fred(self, series_id, series):
        """series: {date: float}. Inserts new dates, updates revised values. Returns (inserted, updated)."""
        existing = {d: v for d, v in self.fab.query(
            f"SELECT obs_date, [value] FROM {FRED} WHERE series_id=?", (series_id,))}
        now = _now()
        new = [(d, v) for d, v in sorted(series.items()) if d not in existing]
        changed = [(d, v) for d, v in sorted(series.items()) if d in existing and abs(existing[d] - v) > 1e-12]
        if new:
            n = len(new)
            tb = pa.table({
                "series_id": pa.array([series_id] * n, pa.string()),
                "obs_date": pa.array([d for d, _ in new], pa.date32()),
                "value": pa.array([v for _, v in new], pa.float64()),
                "source": pa.array([f"FRED:{series_id}"] * n, pa.string()),
                "fetched_at": pa.array([now] * n, pa.timestamp("us")),
            })
            self._bulk(FRED, tb, ["series_id", "obs_date", "value", "source", "fetched_at"], f"fred {series_id}")
        if changed:
            def upd():
                cur = self.fab.cursor()
                try:
                    cur.executemany(f"UPDATE {FRED} SET [value]=?, fetched_at=? WHERE series_id=? AND obs_date=?",
                                    [(v, now, series_id, d) for d, v in changed])
                finally:
                    cur.close()
            self._retry(upd, f"update fred {series_id}")
        return len(new), len(changed)

    def insert_cftc(self, rows):
        """rows: list of dicts with the table's columns (except fetched_at). Duplicates are ignored by the PK."""
        if not rows:
            return 0
        now = _now()
        n = len(rows)
        cols = ["contract_code", "report_date", "market_name", "open_interest", "mm_long", "mm_short", "mm_spread",
                "prod_long", "prod_short", "swap_long", "swap_short"]
        arrays = {}
        for c in cols:
            if c == "report_date":
                arrays[c] = pa.array([r[c] for r in rows], pa.date32())
            elif c in ("contract_code", "market_name"):
                arrays[c] = pa.array([r[c] for r in rows], pa.string())
            else:
                arrays[c] = pa.array([int(r[c]) for r in rows], pa.int64())
        arrays["fetched_at"] = pa.array([now] * n, pa.timestamp("us"))
        self._bulk(CFTC, pa.table(arrays), cols + ["fetched_at"], "cftc")
        return n

    def insert_tff(self, rows):
        if not rows:
            return 0
        now = _now()
        n = len(rows)
        cols = ["contract_code", "report_date", "market_name", "open_interest", "lev_long", "lev_short",
                "am_long", "am_short", "dealer_long", "dealer_short"]
        arrays = {}
        for c in cols:
            if c == "report_date":
                arrays[c] = pa.array([r[c] for r in rows], pa.date32())
            elif c in ("contract_code", "market_name"):
                arrays[c] = pa.array([r[c] for r in rows], pa.string())
            else:
                arrays[c] = pa.array([int(r[c]) for r in rows], pa.int64())
        arrays["fetched_at"] = pa.array([now] * n, pa.timestamp("us"))
        self._bulk(TFF, pa.table(arrays), cols + ["fetched_at"], "tff")
        return n

    def _bulk(self, table, tb, columns, what):
        def bulk():
            cur = self.fab.cursor()
            try:
                cur.bulkcopy_arrow(table, tb, batch_size=0, timeout=0, column_mappings=columns)
            finally:
                cur.close()
        self._retry(bulk, f"bulkcopy {table} {what}")

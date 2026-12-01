"""Fabric writes for the daily macro tables. Each table: obs_date date PRIMARY KEY, one value column, source,
fetched_at. Sync is a diff: new dates are bulk-copied, changed values are updated (FRED revises rarely), unchanged rows
are not touched. The series are small (about 10k rows for VIX), so reading the existing keys is cheap."""
import datetime as dt

import pyarrow as pa

from tools.fabric_sink.db import retry


def ddl(table, value_col):
    name = table.split(".", 1)[1]
    return f"""IF OBJECT_ID('{table}') IS NULL
CREATE TABLE {table} (
    obs_date date        NOT NULL PRIMARY KEY,
    [{value_col}] float  NOT NULL,
    source varchar(32)   NOT NULL,
    fetched_at datetime2(6) NOT NULL
)"""


class MacroStore:
    def __init__(self, fab, retry_fn=None):
        self.fab = fab
        self._retry = retry_fn or (lambda fn, what: retry(fn, attempts=6, base=5.0, cap=120.0, log=print, what=what))

    def ensure(self, table, value_col):
        self.fab.execute(ddl(table, value_col))

    def sync(self, table, value_col, source, series):
        """series: {date: float}. Returns (inserted, updated)."""
        existing = {d: v for d, v in self.fab.query(f"SELECT obs_date, [{value_col}] FROM {table}")}
        now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        new = [(d, v) for d, v in sorted(series.items()) if d not in existing]
        changed = [(d, v) for d, v in sorted(series.items()) if d in existing and abs(existing[d] - v) > 1e-12]
        if new:
            n = len(new)
            tb = pa.table({
                "obs_date": pa.array([d for d, _ in new], pa.date32()),
                value_col: pa.array([v for _, v in new], pa.float64()),
                "source": pa.array([source] * n, pa.string()),
                "fetched_at": pa.array([now] * n, pa.timestamp("us")),
            })

            def bulk():
                cur = self.fab.cursor()
                try:
                    cur.bulkcopy_arrow(table, tb, batch_size=0, timeout=0,
                                       column_mappings=["obs_date", value_col, "source", "fetched_at"])
                finally:
                    cur.close()
            self._retry(bulk, f"bulkcopy {table}")
        if changed:
            def upd():
                cur = self.fab.cursor()
                try:
                    cur.executemany(f"UPDATE {table} SET [{value_col}]=?, fetched_at=? WHERE obs_date=?",
                                    [(v, now, d) for d, v in changed])
                finally:
                    cur.close()
            self._retry(upd, f"update {table}")
        return len(new), len(changed)

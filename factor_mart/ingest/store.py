"""Landing zone and raw table.

1. The payload is written untouched to <landing>/<source>/<series>/<fetched_at>.<ext> (the local stand-in for S3:
   any table can be rebuilt from these files).
2. Parsed rows go to raw.observations in DuckDB, change-data-capture style: a row is inserted only when the
   (source, series_id, obs_date) is new or its value differs from the latest stored vintage. Re-loading the same
   file inserts nothing, and a revised value becomes a second vintage instead of overwriting the first.
   That is what makes the point-in-time models possible.
"""
from __future__ import annotations

import datetime as dt
import pathlib

import duckdb

DDL = """
CREATE SCHEMA IF NOT EXISTS raw;
CREATE TABLE IF NOT EXISTS raw.observations (
    source      VARCHAR   NOT NULL,   -- fred | yahoo
    series_id   VARCHAR   NOT NULL,
    obs_date    DATE      NOT NULL,
    value       DOUBLE    NOT NULL,
    fetched_at  TIMESTAMP NOT NULL,   -- UTC; when this vintage was first seen
    landing_file VARCHAR  NOT NULL,   -- the file it was parsed from (lineage)
    PRIMARY KEY (source, series_id, obs_date, fetched_at)
);
CREATE TABLE IF NOT EXISTS raw.load_log (
    source VARCHAR, series_id VARCHAR, fetched_at TIMESTAMP, landing_file VARCHAR,
    rows_in_file INTEGER, rows_inserted INTEGER, loaded_at TIMESTAMP
);
"""
EXT = {"fred": "csv", "yahoo": "json"}


def stamp(ts: dt.datetime) -> str:
    return ts.strftime("%Y%m%dT%H%M%SZ")


def unstamp(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y%m%dT%H%M%SZ")


def land(landing: pathlib.Path, source: str, series: str, payload: bytes, fetched_at: dt.datetime) -> pathlib.Path:
    safe = series.replace("/", "_").replace("=", "_")
    path = landing / source / safe / f"{stamp(fetched_at)}.{EXT[source]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():  # a landed file is never rewritten
        path.write_bytes(payload)
    return path


def connect(db_path: str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(db_path)
    con.execute(DDL)
    return con


def load(con, source: str, series: str, rows: dict[dt.date, float], fetched_at: dt.datetime, landing_file: str) -> int:
    """Insert new or changed vintages; returns the number of rows inserted."""
    con.execute("CREATE OR REPLACE TEMP TABLE _in (obs_date DATE, value DOUBLE)")
    if rows:
        con.executemany("INSERT INTO _in VALUES (?, ?)", sorted(rows.items()))
    before = con.execute("SELECT count(*) FROM raw.observations").fetchone()[0]
    con.execute(
        """
        INSERT INTO raw.observations
        SELECT ?, ?, i.obs_date, i.value, ?, ?
        FROM _in i
        LEFT JOIN (
            SELECT obs_date, value FROM raw.observations
            WHERE source = ? AND series_id = ?
            QUALIFY row_number() OVER (PARTITION BY obs_date ORDER BY fetched_at DESC) = 1
        ) last USING (obs_date)
        WHERE last.obs_date IS NULL OR last.value <> i.value
        ON CONFLICT DO NOTHING
        """,
        [source, series, fetched_at, landing_file, source, series],
    )
    inserted = con.execute("SELECT count(*) FROM raw.observations").fetchone()[0] - before
    con.execute("INSERT INTO raw.load_log VALUES (?, ?, ?, ?, ?, ?, ?)",
                [source, series, fetched_at, landing_file, len(rows), inserted,
                 dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)])
    return inserted

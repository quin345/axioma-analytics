"""Read-only QuestDB client: SQL over /exec, CSV streaming over /exp into Arrow record batches.

Only SELECT statements are ever issued (the guard below refuses anything else).
"""
from __future__ import annotations

import io

import pyarrow as pa
import pyarrow.csv as pacsv
import requests

DEFAULT_URL = "http://127.0.0.1:9000"


class QuestDBError(RuntimeError):
    pass


def _check_select(sql: str):
    if not sql.lstrip().lower().startswith(("select", "show")):
        raise QuestDBError("read-only client: only SELECT/SHOW allowed")


class QuestDB:
    def __init__(self, url: str = DEFAULT_URL, timeout: int = 600):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.s = requests.Session()

    def exec(self, sql: str) -> dict:
        _check_select(sql)
        r = self.s.get(f"{self.url}/exec", params={"query": sql}, timeout=self.timeout)
        j = r.json()
        if r.status_code != 200 or "error" in j:
            raise QuestDBError(j.get("error", r.text[:200]))
        return j

    def rows(self, sql: str) -> list:
        return self.exec(sql)["dataset"]

    def scalar(self, sql: str):
        r = self.rows(sql)
        return r[0][0] if r else None

    def columns(self, table: str) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self.rows(f"show columns from {table}")]

    def export_batches(self, sql: str, arrow_schema: pa.Schema, block_size: int = 16 << 20):
        """Stream `sql` as CSV and yield Arrow RecordBatches typed by `arrow_schema` (column names must
        match the query's). Empty fields are NULL. One request open at a time (caller iterates fully)."""
        _check_select(sql)
        conv = pacsv.ConvertOptions(
            column_types={f.name: f.type for f in arrow_schema},
            null_values=[""], strings_can_be_null=True, true_values=["true"], false_values=["false"])
        with self.s.get(f"{self.url}/exp", params={"query": sql}, stream=True, timeout=self.timeout) as r:
            if r.status_code != 200:
                raise QuestDBError(f"export failed: HTTP {r.status_code} {r.text[:200]}")
            reader = pacsv.open_csv(_RawStream(r.raw), read_options=pacsv.ReadOptions(block_size=block_size),
                                    convert_options=conv)
            for b in reader:
                yield b


class _RawStream(io.RawIOBase):
    """Adapt urllib3's response (transparent gzip/chunked decoding on) to a readable stream for Arrow."""

    def __init__(self, raw):
        self.raw = raw
        self.raw.decode_content = True

    def readable(self):
        return True

    def readinto(self, b):
        data = self.raw.read(len(b))
        n = len(data)
        b[:n] = data
        return n

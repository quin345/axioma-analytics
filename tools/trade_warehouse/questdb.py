"""Minimal QuestDB client: SQL over /exec and ILP over HTTP (/write?precision=u).

The ILP formatting follows binance_collector/sink.py. Values are typed by the QuestDB column type
(not guessed from the Python value), so a column keeps one type for its whole life.
"""
from __future__ import annotations

import math
import time
from typing import Iterable, Optional

import requests

DEFAULT_URL = "http://127.0.0.1:9000"
_KEY_ESC = str.maketrans({" ": "\\ ", ",": "\\,", "=": "\\=", "\n": "\\n", "\r": "\\r", "\\": "\\\\"})
_STR_ESC = str.maketrans({'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r"})


class QuestDBError(RuntimeError):
    pass


def ilp_field(name: str, qtype: str, v) -> Optional[str]:
    """One ILP field for a QuestDB column of type qtype, or None (null / non-finite / unparsable)."""
    if v is None:
        return None
    k = name.translate(_KEY_ESC)
    t = qtype.upper()
    try:
        if t in ("LONG", "INT", "SHORT", "BYTE"):
            if isinstance(v, float) and not math.isfinite(v):
                return None
            return f"{k}={int(v)}i"
        if t in ("DOUBLE", "FLOAT"):
            f = float(v)
            return f"{k}={f!r}" if math.isfinite(f) else None
        if t == "BOOLEAN":
            return f"{k}={'t' if v else 'f'}"
        if t == "TIMESTAMP":
            return f"{k}={int(v)}t"
    except (TypeError, ValueError):
        return None
    return f'{k}="{str(v).translate(_STR_ESC)}"'


def ilp_line(table: str, symbols: dict, fields: dict, types: dict, ts_us: int) -> Optional[str]:
    head = table.translate(_KEY_ESC)
    for k, v in symbols.items():
        if v is not None and str(v) != "":
            head += f",{k.translate(_KEY_ESC)}={str(v).translate(_KEY_ESC)}"
    body = [f for f in (ilp_field(k, types.get(k, "VARCHAR"), v) for k, v in fields.items()) if f]
    if not body:
        body = ["_empty=t"]
    return f"{head} {','.join(body)} {int(ts_us)}"


class QuestDB:
    def __init__(self, url: str = DEFAULT_URL, timeout_s: float = 15.0, session=None):
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self.s = session or requests.Session()

    def exec(self, sql: str) -> dict:
        r = self.s.get(self.url + "/exec", params={"query": sql}, timeout=self.timeout_s)
        try:
            d = r.json()
        except ValueError as exc:
            raise QuestDBError(f"HTTP {r.status_code}: {r.text[:200]}") from exc
        if r.status_code != 200 or "error" in d:
            raise QuestDBError(d.get("error") or f"HTTP {r.status_code}")
        return d

    def rows(self, sql: str) -> list[dict]:
        d = self.exec(sql)
        cols = [c["name"] for c in d.get("columns", [])]
        return [dict(zip(cols, row)) for row in d.get("dataset", [])]

    def scalar(self, sql: str):
        d = self.exec(sql)
        ds = d.get("dataset") or []
        return ds[0][0] if ds and ds[0] else None

    def ping(self) -> bool:
        try:
            self.exec("SELECT 1")
            return True
        except Exception:
            return False

    def write(self, lines: Iterable[str], chunk: int = 2000) -> int:
        buf, n = [], 0
        for ln in lines:
            if ln:
                buf.append(ln)
            if len(buf) >= chunk:
                n += self._post(buf)
                buf = []
        if buf:
            n += self._post(buf)
        return n

    def _post(self, lines: list[str], retries: int = 3) -> int:
        body = ("\n".join(lines) + "\n").encode()
        for attempt in range(retries):
            try:
                r = self.s.post(self.url + "/write?precision=u", data=body, timeout=self.timeout_s)
            except requests.RequestException:
                if attempt == retries - 1:
                    raise
                time.sleep(1 + attempt)
                continue
            if r.status_code in (200, 204):
                return len(lines)
            if 400 <= r.status_code < 500:
                raise QuestDBError(f"ILP rejected ({r.status_code}): {r.text[:300]}")
            time.sleep(1 + attempt)
        raise QuestDBError("ILP write failed after retries")

    def columns(self, table: str) -> dict[str, str]:
        """{column: TYPE} of an existing table, {} when it does not exist."""
        try:
            d = self.exec(f"SHOW COLUMNS FROM {table}")
        except QuestDBError:
            return {}
        return {r[0]: str(r[1]).upper() for r in d.get("dataset", [])}

    def wait_rows(self, sql: str, want: int, timeout_s: float = 20.0) -> int:
        """Poll a COUNT query until it reaches want (WAL tables apply asynchronously)."""
        end = time.monotonic() + timeout_s
        n = -1
        while time.monotonic() < end:
            try:
                n = int(self.scalar(sql) or 0)
            except QuestDBError:
                n = -1
            if n >= want:
                return n
            time.sleep(0.3)
        return n

"""Fabric connection + retry. Transient/throttling errors are retried with exponential backoff."""
from __future__ import annotations

import random
import re
import time

TRANSIENT_CODES = ("40501", "40613", "49918", "49919", "49920", "10928", "10929", "40197", "40540",
                   "40143", "40545", "10053", "10054", "10060", "4060", "233", "64", "121", "1205")
TRANSIENT_TEXT = ("communication link failure", "connection reset", "timeout", "timed out", "throttl",
                  "temporarily", "try again", "server is busy", "deadlock", "tcp provider", "connection is closed",
                  "connection broken", "08s01", "hyt00", "hyt01", "08001", "08006")


def is_transient(exc: BaseException) -> bool:
    msg = str(exc).lower()
    if any(t in msg for t in TRANSIENT_TEXT):
        return True
    return any(re.search(rf"(?<!\d){c}(?!\d)", msg) for c in TRANSIENT_CODES[:9])


def backoff_delays(attempts: int, base: float = 2.0, cap: float = 120.0, jitter: bool = True):
    for i in range(attempts):
        d = min(cap, base * (2 ** i))
        yield d * (0.5 + random.random() / 2) if jitter else d


def retry(fn, *, attempts: int = 8, base: float = 2.0, cap: float = 120.0, log=print, what="op",
          sleep=time.sleep, jitter=True):
    """Call fn(); on a transient error back off and retry (fn must be safe to re-run)."""
    last = None
    delays = list(backoff_delays(attempts, base, cap, jitter))
    for i in range(attempts + 1):
        try:
            return fn()
        except Exception as e:          # noqa: BLE001
            if not is_transient(e) or i == attempts:
                raise
            last = e
            log(f"[retry] {what}: transient error ({type(e).__name__}: {str(e)[:160]}); "
                f"attempt {i + 1}/{attempts}, sleeping {delays[i]:.0f}s")
            sleep(delays[i])
    raise last  # pragma: no cover


class Fabric:
    """One autocommit connection. `reconnect()` after a dropped link."""

    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self.log = log
        self.conn = None
        self.connect()

    def connect(self):
        import mssql_python
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:           # noqa: BLE001
                pass
        self.conn = retry(lambda: mssql_python.connect(self.cfg.connection_string(), autocommit=True),
                          log=self.log, what="connect")
        return self.conn

    def cursor(self):
        return self.conn.cursor()

    def execute(self, sql, params=None):
        def go():
            cur = self.conn.cursor()
            try:
                cur.execute(sql, params) if params is not None else cur.execute(sql)
                return cur.rowcount
            finally:
                cur.close()
        return self._run(go, sql[:60])

    def query(self, sql, params=None):
        def go():
            cur = self.conn.cursor()
            try:
                cur.execute(sql, params) if params is not None else cur.execute(sql)
                return [tuple(r) for r in cur.fetchall()]
            finally:
                cur.close()
        return self._run(go, sql[:60])

    def scalar(self, sql, params=None):
        rows = self.query(sql, params)
        return rows[0][0] if rows else None

    def _run(self, go, what):
        def wrapped():
            try:
                return go()
            except Exception:
                try:
                    self.conn.execute("SELECT 1")
                except Exception:       # noqa: BLE001
                    self.connect()
                raise
        return retry(wrapped, log=self.log, what=what)

    def close(self):
        if self.conn is not None:
            self.conn.close()
            self.conn = None

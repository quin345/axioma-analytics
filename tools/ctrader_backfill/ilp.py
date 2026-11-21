"""ILP-over-HTTP to QuestDB (hand-rolled, same approach as binance_collector/sink.py)."""
import math
import time

import requests

from .decode import price_of

TICK_DDL = ("CREATE TABLE IF NOT EXISTS ct_tick (ts TIMESTAMP, broker SYMBOL, account SYMBOL, "
            "symbol_id SYMBOL, symbol SYMBOL, side SYMBOL, price DOUBLE) TIMESTAMP(ts) "
            "PARTITION BY DAY WAL DEDUP UPSERT KEYS(ts, broker, symbol_id, side, price)")
LOG_DDL = ("CREATE TABLE IF NOT EXISTS ct_backfill_log (ts TIMESTAMP, broker SYMBOL, symbol_id SYMBOL, "
           "side SYMBOL, day TIMESTAMP, rows LONG, status SYMBOL, detail STRING) "
           "TIMESTAMP(ts) PARTITION BY MONTH WAL")

_TAG_ESC = str.maketrans({" ": "\\ ", ",": "\\,", "=": "\\=", "\n": "\\n", "\r": "\\r", "\\": "\\\\"})
_STR_ESC = str.maketrans({'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r"})


def tick_line(broker, account, symbol_id, symbol, side, ts_ms, price_int):
    tags = ",".join(f"{k}={str(v).translate(_TAG_ESC)}" for k, v in (
        ("broker", broker), ("account", account), ("symbol_id", symbol_id),
        ("symbol", symbol), ("side", side)))
    price = price_of(price_int)
    if not math.isfinite(price):
        raise ValueError("non-finite price")
    return f"ct_tick,{tags} price={price!r} {ts_ms * 1000}\n"


def log_line(broker, symbol_id, side, day_ms, rows, status, detail="", now_us=None):
    now_us = time.time_ns() // 1000 if now_us is None else now_us
    tags = ",".join(f"{k}={str(v).translate(_TAG_ESC)}" for k, v in (
        ("broker", broker), ("symbol_id", symbol_id), ("side", side), ("status", status)))
    d = str(detail).translate(_STR_ESC)
    return f'ct_backfill_log,{tags} day={day_ms * 1000}t,rows={int(rows)}i,detail="{d}" {now_us}\n'


class QuestDB:
    def __init__(self, base="http://127.0.0.1:9000", session=None, batch_rows=50000):
        self.base = base.rstrip("/")
        self.session = session or requests.Session()
        self.batch_rows = batch_rows

    def exec(self, sql):
        r = self.session.get(self.base + "/exec", params={"query": sql}, timeout=30)
        r.raise_for_status()
        return r.json()

    def ensure_tables(self):
        self.exec(TICK_DDL)
        self.exec(LOG_DDL)

    def write_lines(self, lines):
        """Ship ILP lines in batches; raises on any non-2xx (caller stops the run)."""
        for i in range(0, len(lines), self.batch_rows):
            body = "".join(lines[i:i + self.batch_rows]).encode()
            r = self.session.post(self.base + "/write?precision=u", data=body, timeout=60)
            if r.status_code not in (200, 204):
                raise RuntimeError(f"questdb write failed: {r.status_code} {r.text[:200]}")

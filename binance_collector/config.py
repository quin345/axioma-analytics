"""Environment configuration (see README.md)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    symbols: tuple = ("XAUUSDT",)
    questdb_http: str = "http://127.0.0.1:9000"
    book_levels: int = 10
    snapshot_interval_s: float = 900.0
    stall_s: float = 60.0               # no depth / no message on a connection
    fatal_after_s: float = 600.0        # failing this long -> exit 1
    max_conn_age_s: float = 23 * 3600.0  # proactive reconnect (Binance cuts at 24h)
    flush_interval_s: float = 0.25
    flush_rows: int = 5000
    max_buffer_rows: int = 2_000_000    # drop-oldest beyond this
    public_url: str = "wss://fstream.binance.com/public/stream"
    market_url: str = "wss://fstream.binance.com/market/stream"
    rest_url: str = "https://fapi.binance.com"
    sink: str = "questdb"               # questdb | both (parallel run) | bus
    nats_url: str = "nats://127.0.0.1:4222"
    bus_buffer_msgs: int = 300_000      # drop-oldest beyond this (pseq gap downstream); ~150 MB
    bus_buffer_mb: int = 160
    qdb_skip_tables: tuple = ()        # tables the direct QuestDB sink does not write (bus unaffected)


SINKS = ("questdb", "both", "bus")


def _f(name, default):
    return type(default)(os.environ.get(name, default))


def load(env=None):
    e = os.environ if env is None else env
    syms = tuple(s.strip().upper() for s in e.get("BINANCE_SYMBOLS", "XAUUSDT").split(",") if s.strip())
    levels = int(e.get("BOOK_LEVELS", 10))
    if not 1 <= levels <= 10:
        raise SystemExit("BOOK_LEVELS must be 1..10 (bn_book_l2 has 10 fixed levels)")
    sink = e.get("SINK", "questdb").strip().lower() or "questdb"
    if sink not in SINKS:
        raise SystemExit(f"SINK must be one of {'|'.join(SINKS)}, got {sink!r}")
    return Config(
        symbols=syms or ("XAUUSDT",),
        questdb_http=e.get("QUESTDB_HTTP", "http://127.0.0.1:9000").rstrip("/"),
        book_levels=levels,
        snapshot_interval_s=float(e.get("SNAPSHOT_INTERVAL_S", 900)),
        sink=sink,
        nats_url=e.get("NATS_URL", "nats://127.0.0.1:4222"),
        bus_buffer_msgs=int(e.get("BUS_BUFFER_MSGS", 300_000)),
        bus_buffer_mb=int(e.get("BUS_BUFFER_MB", 160)),
        qdb_skip_tables=tuple(t.strip() for t in e.get("QDB_SKIP_TABLES", "").split(",") if t.strip()),
    )

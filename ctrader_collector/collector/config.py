import os
from dataclasses import dataclass, field
from typing import Optional

import token_source

SINKS = ("eventhub", "both", "bus")


@dataclass(frozen=True)
class Config:
    eventhub_namespace: str
    eventhub_name: str
    ctrader_client_id: str
    ctrader_client_secret: str = field(repr=False)
    access_token: str = field(repr=False)   # the token this process uses (token_source.py)
    ctid_trader_account_id: int
    symbols: list
    broker: str
    ctrader_host: str
    stall_seconds: int = 300   # 0 disables the depth stall check
    # Where events go (phase P5 of axioma-analytics docs/DATA_PLATFORM.md):
    #   eventhub  Event Hub only, exactly as before (default; the bus code is not even imported)
    #   both      Event Hub unchanged (+ the additive ts_recv field) AND the local NATS bus
    #   bus       the bus only; dataplane.es_forwarder re-sends the same JSON to Event Hub
    sink: str = "eventhub"
    nats_url: str = "nats://127.0.0.1:4222"
    bus_buffer_msgs: int = 100_000
    bus_buffer_mb: int = 48
    bus_fatal_seconds: int = 0  # SINK=bus: a bus outage longer than this is fatal (0 = never; it buffers)
    # Where access_token came from (token_source.py; logged by fingerprint only). token_store_path: the account
    # store file TokenWatch re-reads while running (None with TOKEN_SOURCE=env: no store involved).
    token_source: str = "env"
    token_fp: str = ""
    token_expires_at: Optional[float] = None
    token_store_path: Optional[str] = None

    @property
    def uses_eventhub(self):
        return self.sink in ("eventhub", "both")

    @property
    def uses_bus(self):
        return self.sink in ("both", "bus")

    @property
    def instance(self):
        """<broker>-<account>-<SYMBOLS>, the systemd instance name; the bus producer id (src)."""
        return f"{self.broker}-{self.ctid_trader_account_id}-{'+'.join(self.symbols)}"


def _require(name):
    """Return the environment variable's value, or stop with a clear error."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _int(name, default, minimum=0):
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None
    if value < minimum:
        raise RuntimeError(f"{name} must be >= {minimum}")
    return value


def load_config():
    host = _require("CTRADER_HOST").lower()
    if host not in ("live", "demo"):
        raise RuntimeError("CTRADER_HOST must be 'live' or 'demo'")

    symbols = [s.strip() for s in _require("symbols").split(",") if s.strip()]
    account = int(_require("ctidTraderAccountId"))
    # The account store file when it exists, else the env access_token (token_source.py); read at every start.
    try:
        token = token_source.load_access_token(account, host)
        store = (None if token_source.token_mode() == "env"
                 else str(token_source.store_path(token_source.token_dir(), account)))
    except token_source.TokenSourceError as exc:
        raise RuntimeError(str(exc)) from None

    stall_seconds = int(os.environ.get("stall_seconds", "").strip() or 300)
    if stall_seconds < 0:
        raise RuntimeError("stall_seconds must be >= 0")

    sink = (os.environ.get("SINK", "").strip() or "eventhub").lower()
    if sink not in SINKS:
        raise RuntimeError(f"SINK must be one of {', '.join(SINKS)}, got {sink!r}")
    # SINK=bus does not talk to Event Hub, so its settings are optional there.
    eh = _require if sink != "bus" else (lambda n: os.environ.get(n, "").strip())

    return Config(
        eventhub_namespace=eh("eventhub_namespace"),
        eventhub_name=eh("eventhub_endpoint"),
        ctrader_client_id=_require("ctrader_client_id"),
        ctrader_client_secret=_require("ctrader_client_secret"),
        access_token=token.value,
        ctid_trader_account_id=account,
        symbols=symbols,
        broker=_require("broker"),
        ctrader_host=host,
        stall_seconds=stall_seconds,
        sink=sink,
        nats_url=os.environ.get("NATS_URL", "").strip() or "nats://127.0.0.1:4222",
        bus_buffer_msgs=_int("BUS_BUFFER_MSGS", 100_000, 1),
        bus_buffer_mb=_int("BUS_BUFFER_MB", 48, 1),
        bus_fatal_seconds=_int("BUS_FATAL_SECONDS", 0, 0),
        token_source=token.source,
        token_fp=token.fingerprint,
        token_expires_at=token.expires_at,
        token_store_path=store,
    )

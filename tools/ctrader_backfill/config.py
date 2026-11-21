"""Credentials from a collector .env file, parsed in-process. Secrets never get logged."""
from dataclasses import dataclass, field

_REQUIRED = ("ctrader_client_id", "ctrader_client_secret", "access_token",
             "ctidTraderAccountId", "CTRADER_HOST", "broker")


def parse_env_file(path):
    d = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                d[k.strip()] = v.strip().strip("\"'")
    return d


@dataclass(frozen=True)
class Creds:
    broker: str
    account_id: int
    host: str  # live | demo
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    access_token: str = field(repr=False)
    symbols: tuple = ()  # broker-side symbol names from the env file


def load_creds(path):
    d = parse_env_file(path)
    missing = [k for k in _REQUIRED if not d.get(k)]
    if missing:
        raise RuntimeError(f"{path}: missing keys {missing}")  # key names only
    host = d["CTRADER_HOST"].lower()
    if host not in ("live", "demo"):
        raise RuntimeError("CTRADER_HOST must be 'live' or 'demo'")
    return Creds(broker=d["broker"], account_id=int(d["ctidTraderAccountId"]), host=host,
                 client_id=d["ctrader_client_id"], client_secret=d["ctrader_client_secret"],
                 access_token=d["access_token"],
                 symbols=tuple(x.strip() for x in d.get("symbols", "").split(",") if x.strip()))

"""Credentials from a collector .env file, parsed in-process. Secrets never get logged.

The access token is not read from the env file when the per-account store file
/etc/axioma/tokens/accounts/<ctidTraderAccountId>.json exists (TOKEN_DIR / AXIOMA_TOKEN_DIR, TOKEN_SOURCE=env to force
the env file): the same rule as the collector (ctrader_collector/collector/token_source.py, loaded from there; read-only
shared lock, account_id check, logs source and sha256 fingerprint, never the value). The env file's access_token is only
the fallback when there is no store file.
"""
import importlib.util
import os
from dataclasses import dataclass, field
from pathlib import Path

_REQUIRED = ("ctrader_client_id", "ctrader_client_secret",
             "ctidTraderAccountId", "CTRADER_HOST", "broker")
_TOKEN_SOURCE = Path(__file__).resolve().parents[2] / "ctrader_collector" / "collector" / "token_source.py"


def _load_token_source():
    spec = importlib.util.spec_from_file_location("axioma_token_source", _TOKEN_SOURCE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
    token_source: str = "env"  # "store" (account token store) or "env" (fallback); logged by token_source.py
    token_fp: str = ""  # sha256 fingerprint of the token in use


def load_creds(path, environ=None):
    """environ (default os.environ) wins over the env file for TOKEN_DIR / TOKEN_SOURCE."""
    d = parse_env_file(path)
    missing = [k for k in _REQUIRED if not d.get(k)]
    if missing:
        raise RuntimeError(f"{path}: missing keys {missing}")  # key names only
    host = d["CTRADER_HOST"].lower()
    if host not in ("live", "demo"):
        raise RuntimeError("CTRADER_HOST must be 'live' or 'demo'")
    ts = _load_token_source()
    try:
        tok = ts.load_access_token(int(d["ctidTraderAccountId"]), host,
                                   env={**d, **(os.environ if environ is None else environ)})
    except ts.TokenSourceError as exc:
        raise RuntimeError(f"{path}: {exc}") from None  # the message holds no token value
    return Creds(broker=d["broker"], account_id=int(d["ctidTraderAccountId"]), host=host,
                 client_id=d["ctrader_client_id"], client_secret=d["ctrader_client_secret"],
                 access_token=tok.value, token_source=tok.source, token_fp=tok.fingerprint,
                 symbols=tuple(x.strip() for x in d.get("symbols", "").split(",") if x.strip()))

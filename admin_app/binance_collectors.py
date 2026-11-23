"""Binance collector controls for the admin app: fixed argv for the root helper
(binance_collector/ops/binance_collector_ctl.py, installed as /usr/local/sbin/binance-collector-ctl), its
listing, and the symbol check against Binance (the helper itself does no network access).

Everything goes through the helper via sudo with a fixed argv (shell=False); nothing here reads or writes
/etc/binance-collector. The page shows the helper's one-line outcome only (instances.run_helper).
"""
from __future__ import annotations

import difflib
import json
import re
import subprocess
from typing import Callable, Optional

SUDO = "/usr/bin/sudo"
HELPER = "/usr/local/sbin/binance-collector-ctl"
ACTIONS = ("stop", "start", "remove")
CREATE_TIMEOUT_S = 60
LIST_TIMEOUT_S = 20
EXCHANGE_INFO_URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"
EXCHANGE_INFO_TIMEOUT_S = 10
MAX_SUGGESTIONS = 10

# the helper's own pattern (binance_collector/ops/binance_collector_ctl.py)
SYMBOL_RE = re.compile(r"[A-Z0-9]{1,16}(?:USDT|USDC)")


class ExchangeInfoError(Exception):
    """Binance could not be asked or answered with something unexpected (the message is safe to show)."""


def _ok(value) -> bool:
    return isinstance(value, str) and SYMBOL_RE.fullmatch(value) is not None


def list_argv() -> list:
    return [SUDO, "-n", HELPER, "list"]


def create_argv(symbol: str) -> list:
    if not _ok(symbol):
        raise ValueError("symbol")
    return [SUDO, "-n", HELPER, "create", symbol]


def action_argv(action: str, symbol: str) -> list:
    if action not in ACTIONS:
        raise ValueError("action")
    if not _ok(symbol):
        raise ValueError("symbol")
    return [SUDO, "-n", HELPER, action, symbol]


def list_collectors(run: Callable = subprocess.run, timeout: float = LIST_TIMEOUT_S) -> Optional[list]:
    """The helper's rows, or None when the helper is missing, fails or answers with anything else."""
    try:
        r = run(list_argv(), shell=False, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        rows = json.loads((r.stdout or "").strip().splitlines()[-1])["collectors"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if not isinstance(rows, list) or not all(isinstance(x, dict) and _ok(x.get("symbol")) for x in rows):
        return None
    return rows


def tradable_perpetuals(http, url: str = EXCHANGE_INFO_URL, timeout: float = EXCHANGE_INFO_TIMEOUT_S) -> set:
    """Symbols of the USD-M PERPETUAL contracts in status TRADING (GET exchangeInfo, no key needed)."""
    try:
        resp = http.get(url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:  # noqa: BLE001 - only the class name is shown
        raise ExchangeInfoError(f"Binance exchangeInfo could not be read ({type(exc).__name__})")
    syms = data.get("symbols") if isinstance(data, dict) else None
    if not isinstance(syms, list):
        raise ExchangeInfoError("Binance exchangeInfo has no symbol list")
    out = set()
    for s in syms:
        if isinstance(s, dict) and isinstance(s.get("symbol"), str) and s.get("contractType") == "PERPETUAL" \
                and s.get("status") == "TRADING":
            out.add(s["symbol"])
    return out


def suggestions(symbol: str, tradable: set, limit: int = MAX_SUGGESTIONS) -> list:
    """Near names: close matches first, then the same 3-letter prefix; only names the helper would accept."""
    pool = sorted(s for s in tradable if _ok(s))
    near = difflib.get_close_matches(symbol, pool, n=limit, cutoff=0.6)
    prefix = symbol[:3]
    near += [s for s in pool if prefix and s.startswith(prefix) and s not in near]
    return near[:limit]

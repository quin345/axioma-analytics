"""Collector controls for the admin app: fixed argv for the root helper (ctrader_collector/ops/collector_ctl.py,
installed as /usr/local/sbin/collector-ctl) and the read-only collector listing.

Everything goes through the helper via sudo with a fixed argv (shell=False); nothing here reads
/etc/ctrader-collector. The page shows the helper's one-line outcome only (instances.run_helper).
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Callable, Optional

SUDO = "/usr/bin/sudo"
HELPER = "/usr/local/sbin/collector-ctl"
ACTIONS = ("stop", "start", "remove")
CREATE_TIMEOUT_S = 60
LIST_TIMEOUT_S = 20
MAX_SYMBOLS = 4

# the helper's own patterns (ctrader_collector/ops/collector_ctl.py)
ACCOUNT_RE = re.compile(r"[1-9][0-9]{0,17}")
BROKER_RE = re.compile(r"[a-z0-9]{2,32}")
SYMBOL_RE = re.compile(r"[A-Za-z0-9._]{1,24}")
INSTANCE_RE = re.compile(r"([a-z0-9]{2,32})-([1-9][0-9]{0,17})-([A-Za-z0-9._]{1,24})")
HOSTS = ("demo", "live")


def _ok(rx: re.Pattern, value) -> bool:
    return isinstance(value, str) and rx.fullmatch(value) is not None


def list_argv() -> list:
    return [SUDO, "-n", HELPER, "list"]


def create_argv(account: str, host: str, broker: str, symbols: list) -> list:
    """The exact argv for `create`; ValueError for anything the helper would not accept."""
    if not _ok(ACCOUNT_RE, account):
        raise ValueError("account")
    if host not in HOSTS:
        raise ValueError("host")
    if not _ok(BROKER_RE, broker):
        raise ValueError("broker")
    if not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= MAX_SYMBOLS:
        raise ValueError("symbols")
    pairs, names = [], set()
    for item in symbols:
        try:
            name, sid = item
        except (TypeError, ValueError):
            raise ValueError("symbol")
        if not _ok(SYMBOL_RE, name) or isinstance(sid, bool) or not isinstance(sid, int) \
                or not 0 < sid < 10 ** 10 or name in names:
            raise ValueError("symbol")
        names.add(name)
        pairs.append(f"{name}:{sid}")
    return [SUDO, "-n", HELPER, "create", account, host, broker, *pairs]


def action_argv(action: str, instance: str) -> list:
    if action not in ACTIONS:
        raise ValueError("action")
    if not _ok(INSTANCE_RE, instance):
        raise ValueError("instance")
    return [SUDO, "-n", HELPER, action, instance]


def list_collectors(run: Callable = subprocess.run, timeout: float = LIST_TIMEOUT_S) -> Optional[list]:
    """The helper's collector rows, or None when the helper is missing, fails or answers with anything else."""
    try:
        r = run(list_argv(), shell=False, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        data = json.loads((r.stdout or "").strip().splitlines()[-1])
        rows = data["collectors"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if not isinstance(rows, list) or not all(isinstance(x, dict) and _ok(INSTANCE_RE, x.get("instance"))
                                             for x in rows):
        return None
    return rows


def by_account(rows: Optional[list]) -> Optional[dict]:
    """{"<account>": [row, ...]}; None (unknown) when the listing is unavailable."""
    if rows is None:
        return None
    out: dict = dict()
    for row in rows:
        out.setdefault(str(row.get("account")), []).append(row)
    return out

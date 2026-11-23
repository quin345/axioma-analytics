"""Token stores: legacy one JSON file per consumer, and (Phase 1) one JSON file per cTrader account.

Store format: {accessToken, refreshToken, expiresIn, obtained_at_epoch, consumer, host}.
Writes are atomic (temp file in the same dir, fsync file and dir, mode 0600, os.replace) and keep
<name>.prev. Read-modify-write cycles hold an exclusive flock on <name>.lock (`locked`).
`store_summary` never returns token values.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone

DEFAULT_DIR = "/etc/axioma/tokens"
CONSUMERS = ("collector", "autotrade")


def store_path(consumer: str, base_dir: str | None = None) -> str:
    if consumer not in CONSUMERS:
        raise ValueError("unknown consumer")
    base = base_dir or os.environ.get("AXIOMA_TOKEN_DIR", DEFAULT_DIR)
    return os.path.join(base, f"{consumer}.json")


@contextlib.contextmanager
def locked(path: str):
    """Exclusive flock on <name>.lock for a read-modify-write."""
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _fsync_dir(d: str) -> None:
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def atomic_write(path: str, payload: str, mode: int = 0o600) -> None:
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            os.fchmod(f.fileno(), mode)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(d)


def _write_locked(path: str, data: dict) -> None:
    """write_store body for callers that already hold `locked(path)`."""
    if not data.get("accessToken") or not data.get("refreshToken"):
        raise ValueError("refusing to write a store with an empty token")
    if os.path.exists(path):
        with open(path) as f:
            atomic_write(path + ".prev", f.read())
    atomic_write(path, json.dumps(data, indent=2))


def write_store(path: str, data: dict) -> None:
    """Atomically write the store, keeping the previous one as <name>.prev. Refuses empty tokens."""
    with locked(path):
        _write_locked(path, data)


def read_store(path: str) -> dict | None:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def store_summary(path: str, now: float | None = None) -> dict | None:
    """Token-free summary, or None when the store is missing/unreadable."""
    try:
        s = read_store(path)
        if not s:
            return None
        now = time.time() if now is None else now
        obtained = float(s["obtained_at_epoch"])
        exp = obtained + float(s["expiresIn"])
        return {"consumer": s.get("consumer"), "expires_at": _iso(exp),
                "days_left": round((exp - now) / 86400, 2), "obtained_at": _iso(obtained)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ---- per-account stores (Phase 1) -------------------------------------------------------------
# <token_dir>/accounts/<ctidTraderAccountId>.json holds
#   {accessToken, refreshToken, expiresIn, obtained_at_epoch, account_id, is_live, broker, trader_login,
#    broker_name, ctid_user_id}  (the last two optional; no ctid_user_id = "unassigned", see ctid_store).
# Several files may hold the same token pair (one OAuth login authorizing several accounts).
# Side files: <id>.json.prev, <id>.json.lock and <id>.status.json (no secrets).
ACCOUNTS_SUBDIR = "accounts"
_ACCOUNT_FILE = re.compile(r"^(\d+)\.json$")


def accounts_dir(base_dir: str | None = None) -> str:
    base = base_dir or os.environ.get("AXIOMA_TOKEN_DIR", DEFAULT_DIR)
    return os.path.join(base, ACCOUNTS_SUBDIR)


def _account_id(account_id) -> int:
    if isinstance(account_id, bool):
        raise ValueError("invalid account id")
    s = str(account_id)
    if not s.isdigit() or int(s) <= 0:
        raise ValueError("invalid account id")
    return int(s)


def account_path(account_id, base_dir: str | None = None) -> str:
    return os.path.join(accounts_dir(base_dir), f"{_account_id(account_id)}.json")


def account_status_path(path: str) -> str:
    """<dir>/<id>.json -> <dir>/<id>.status.json"""
    return path[:-len(".json")] + ".status.json"


def list_account_paths(base_dir: str | None = None) -> list[str]:
    d = accounts_dir(base_dir)
    try:
        names = os.listdir(d)
    except FileNotFoundError:
        return []
    ids = sorted(int(m.group(1)) for m in map(_ACCOUNT_FILE.match, names) if m)
    return [os.path.join(d, f"{i}.json") for i in ids]


def ensure_accounts_dir(base_dir: str | None = None) -> str:
    d = accounts_dir(base_dir)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def account_record(account: dict, tokens: dict, obtained_at_epoch, ctid_user_id: int | None = None) -> dict:
    rec = {"accessToken": tokens["accessToken"], "refreshToken": tokens["refreshToken"],
           "expiresIn": tokens["expiresIn"], "obtained_at_epoch": int(obtained_at_epoch),
           "account_id": _account_id(account["account_id"]), "is_live": bool(account.get("is_live")),
           "broker": account.get("broker"), "trader_login": account.get("trader_login")}
    if account.get("broker_name") is not None:
        rec["broker_name"] = account["broker_name"]
    if ctid_user_id is not None:
        rec["ctid_user_id"] = int(ctid_user_id)
    return rec


def write_account_stores(base_dir: str | None, accounts: list[dict], tokens: dict, obtained_at_epoch,
                         keep_newer: bool = False) -> dict:
    """Write one file per account, all with the same token pair, each under its own lock.

    keep_newer=True (migration) leaves an existing file alone when it was obtained at or after
    `obtained_at_epoch`. Returns {"written": [ids], "kept": [ids]}.
    """
    ensure_accounts_dir(base_dir)
    out = {"written": [], "kept": []}
    for acc in accounts:
        rec = account_record(acc, tokens, obtained_at_epoch)
        path = account_path(rec["account_id"], base_dir)
        with locked(path):
            if keep_newer:
                cur = read_store(path)
                try:
                    newer = cur is not None and float(cur["obtained_at_epoch"]) >= float(obtained_at_epoch)
                except (KeyError, TypeError, ValueError):
                    newer = False
                if newer:
                    out["kept"].append(rec["account_id"])
                    continue
            _write_locked(path, rec)
        out["written"].append(rec["account_id"])
    return out


def account_summary(path: str, now: float | None = None) -> dict | None:
    """Token-free row for the dashboard, or None when the file is missing/unreadable."""
    try:
        s = read_store(path)
        if not s:
            return None
        now = time.time() if now is None else now
        obtained = float(s["obtained_at_epoch"])
        exp = obtained + float(s["expiresIn"])
        return {"account_id": int(s["account_id"]), "is_live": bool(s.get("is_live")),
                "broker": s.get("broker"), "trader_login": s.get("trader_login"),
                "broker_name": s.get("broker_name"), "ctid_user_id": s.get("ctid_user_id"),
                "expires_at": _iso(exp), "days_left": round((exp - now) / 86400, 2),
                "obtained_at": _iso(obtained)}
    except (OSError, ValueError, KeyError, TypeError):
        return None

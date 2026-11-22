"""Token stores: one JSON file per consumer, never shared.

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

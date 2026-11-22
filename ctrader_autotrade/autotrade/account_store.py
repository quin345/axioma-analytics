"""Per-account token store ([execution] account): <token_dir>/accounts/<ctidTraderAccountId>.json.

The file is written by the admin app (OAuth callback) and refreshed daily by token-refresh-accounts.timer
(admin_app/account_tokens.py); fields: accessToken, refreshToken, expiresIn, obtained_at_epoch, account_id,
is_live, broker, trader_login. Writers coordinate with an exclusive flock on <id>.json.lock. The bot reads its
pair from here (never from .env) and, only when the broker rejects its token and the file still holds the pair
the bot used, refreshes over its own connection and writes the new pair back with the same writer semantics as
admin_app/token_store.py: temp file in the same dir, fsync, rename, <id>.json.prev kept, mode 0600, the file's
owner (axioma) kept when the bot runs as root. It never writes .env and never another account's file.

Token values are never logged or put into an exception message.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

DEFAULT_TOKEN_DIR = "/etc/axioma/tokens"
ACCOUNTS_SUBDIR = "accounts"
ACCOUNT_RE = re.compile(r"^[1-9][0-9]{0,17}$")
_ACCOUNT_FILE = re.compile(r"^([0-9]+)\.json$")


class AccountStoreError(Exception):
    """The account file is missing, unreadable or malformed (message holds no token value)."""


class LockBusy(Exception):
    """The account lock is held by another process (non-blocking attempt)."""


def validate_account(account) -> str:
    if isinstance(account, bool):
        raise AccountStoreError("execution.account must be the ctidTraderAccountId (digits)")
    if isinstance(account, int) and account > 0:
        account = str(account)
    if not isinstance(account, str) or not ACCOUNT_RE.match(account):
        raise AccountStoreError(f"execution.account must be the ctidTraderAccountId (digits), got {account!r}")
    return account


class AccountStore:
    def __init__(self, token_dir: str, account: str):
        self.account = validate_account(account)
        self.dir = Path(token_dir) / ACCOUNTS_SUBDIR
        self.path = self.dir / f"{self.account}.json"
        self.lock_path = self.dir / f"{self.account}.json.lock"
        self.prev_path = self.dir / f"{self.account}.json.prev"

    # ---- read ----

    def read(self) -> dict:
        """The validated record. AccountStoreError without any token value in the message."""
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            raise AccountStoreError(f"account file {self.path} not found (connect the account on the admin "
                                    f"page first)") from None
        except OSError as exc:
            raise AccountStoreError(f"account file {self.path} unreadable ({type(exc).__name__})") from None
        try:
            rec = json.loads(raw)
        except ValueError:
            raise AccountStoreError(f"account file {self.path} is not valid JSON") from None
        if not isinstance(rec, dict):
            raise AccountStoreError(f"account file {self.path} is not a JSON object")
        for k in ("accessToken", "refreshToken"):
            if not isinstance(rec.get(k), str) or not rec.get(k):
                raise AccountStoreError(f"account file {self.path} has no {k}")
        if str(rec.get("account_id")) != self.account:
            raise AccountStoreError(f"account file {self.path} names another account id")
        if not isinstance(rec.get("is_live"), bool):
            raise AccountStoreError(f"account file {self.path} has no is_live flag")
        return rec

    @staticmethod
    def pair(rec: dict) -> tuple:
        return rec["accessToken"], rec["refreshToken"]

    def shared_with(self) -> list:
        """Other account ids whose file holds the same refresh token (read only; never written here)."""
        try:
            mine = self.read()["refreshToken"]
        except AccountStoreError:
            return []
        out = []
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            return []
        for n in names:
            m = _ACCOUNT_FILE.match(n)
            if not m or m.group(1) == self.account:
                continue
            try:
                other = json.loads((self.dir / n).read_text())
            except (OSError, ValueError):
                continue
            if isinstance(other, dict) and other.get("refreshToken") == mine:
                out.append(m.group(1))
        return out

    # ---- lock ----

    def _owner(self) -> Optional[tuple]:
        try:
            st = os.stat(self.path)
        except OSError:
            try:
                st = os.stat(self.dir)
            except OSError:
                return None
        return st.st_uid, st.st_gid

    def acquire(self, blocking: bool = True) -> int:
        """Exclusive flock on <id>.json.lock; returns the fd (release() it). LockBusy when non-blocking and held.
        A lock file created here (as root) gets the account file's owner, so the daily timer (user axioma) can
        still open it."""
        existed = self.lock_path.exists()
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            if not existed and os.geteuid() == 0:
                own = self._owner()
                if own is not None:
                    os.fchown(fd, *own)
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise LockBusy() from None
            raise
        return fd

    @staticmethod
    def release(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def locked(self):
        fd = self.acquire(blocking=True)
        try:
            yield
        finally:
            self.release(fd)

    # ---- write (caller holds the lock) ----

    def _atomic_write(self, path: Path, payload: str, owner: Optional[tuple]) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                os.fchmod(f.fileno(), 0o600)
                if owner is not None and os.geteuid() == 0:
                    os.fchown(f.fileno(), *owner)
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        dfd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def write_locked(self, rec: dict) -> None:
        """Write the record (keeping .prev). The caller holds the lock. Refuses an empty token."""
        if not rec.get("accessToken") or not rec.get("refreshToken"):
            raise AccountStoreError("refusing to write an account file with an empty token")
        if str(rec.get("account_id")) != self.account:
            raise AccountStoreError("refusing to write another account's file")
        owner = self._owner()
        if self.path.exists():
            self._atomic_write(self.prev_path, self.path.read_text(), owner)
        self._atomic_write(self.path, json.dumps(rec, indent=2), owner)

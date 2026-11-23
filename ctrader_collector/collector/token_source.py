"""Where the collector's cTrader access token comes from, and when it must restart to change it.

Source (decided once per process start, i.e. at every systemd (re)start):
  - the per-account token store <TOKEN_DIR>/accounts/<ctidTraderAccountId>.json when that file exists
    (TOKEN_DIR, else AXIOMA_TOKEN_DIR, else /etc/axioma/tokens). It is written by the admin app (OAuth callback)
    and refreshed by token-refresh-accounts.timer (admin_app/account_tokens.py); fields accessToken,
    refreshToken, expiresIn, obtained_at_epoch, account_id, is_live, broker, trader_login. The collector only
    READS it: under a shared flock on <id>.json.lock when that lock file exists (writers take it exclusively),
    never creating or writing anything (the unit runs with ProtectSystem=strict, /etc is read-only). The
    timer is the only refresher; the collector never spends the refresh token.
  - the env access_token only when no store file exists (or TOKEN_SOURCE=env forces it). A store file that
    exists but is unreadable, malformed or names another account is an error, never a silent fallback.

The process never swaps tokens in place (the collector has no reconnect logic): it exits and systemd restarts
it 10 s later with whatever the store then holds. TokenWatch decides when: before the token in use expires
(when the store already holds a newer one) and, for the log, after cTrader rejects the token.

Token values are never logged and never put into exceptions or reprs: only fingerprint() (sha256, 16 hex),
the same fingerprint the bot uses (ctrader_autotrade/autotrade/session.py _env_fp).
"""
import errno
import fcntl
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger("token")

DEFAULT_TOKEN_DIR = "/etc/axioma/tokens"
ACCOUNTS_SUBDIR = "accounts"
MODES = ("auto", "env")
# cTrader error codes that mean "this access token is not (or no longer) valid"
TOKEN_ERROR_CODES = frozenset({"CH_ACCESS_TOKEN_INVALID", "OA_AUTH_TOKEN_EXPIRED"})
CHECK_SECONDS = 600           # how often TokenWatch re-reads the store
EXPIRY_MARGIN_S = 3600        # restart onto a refreshed store token when the one in use has less than this left
STARTUP_LOCK_WAIT_S = 30      # at start, wait this long for a refresh in progress (lock held) to finish
LOCK_RETRY_S = 0.25
REFRESH_HINT = ("refresh the account: as user axioma in the repo root run "
                "'venv/bin/python -m token_refresh --accounts --force', or reconnect it on the admin page")


class TokenSourceError(RuntimeError):
    """The token cannot be obtained. The message never holds a token value."""


class StoreBusy(Exception):
    """The store's lock is held by a writer (refresh in progress)."""


def fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def iso(epoch: Optional[float]) -> str:
    if epoch is None:
        return "unknown"
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _expiry(obtained, expires_in) -> Optional[float]:
    try:
        return float(obtained) + float(expires_in)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class AccessToken:
    value: str = field(repr=False)
    source: str                       # "store" or "env"
    fingerprint: str
    expires_at: Optional[float] = None
    path: Optional[str] = None        # the store file (source "store")


def token_dir(env=os.environ) -> str:
    d = env.get("TOKEN_DIR", "").strip() or env.get("AXIOMA_TOKEN_DIR", "").strip() or DEFAULT_TOKEN_DIR
    if not os.path.isabs(d):
        raise TokenSourceError(f"TOKEN_DIR must be an absolute path, got {d!r}")
    return d


def token_mode(env=os.environ) -> str:
    mode = (env.get("TOKEN_SOURCE", "").strip() or "auto").lower()
    if mode not in MODES:
        raise TokenSourceError(f"TOKEN_SOURCE must be one of {', '.join(MODES)}, got {mode!r}")
    return mode


def store_path(directory: str, account) -> Path:
    return Path(directory) / ACCOUNTS_SUBDIR / f"{int(account)}.json"


def _shared_lock(lock_path: Path, wait_s: float):
    """fd holding a shared flock on lock_path, or None when there is no lock file to take. StoreBusy if a writer
    still holds it after wait_s. Opened read-only and never created (the collector writes nothing)."""
    try:
        fd = os.open(lock_path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("token store lock %s not usable (%s); reading without it", lock_path, type(exc).__name__)
        return None
    deadline = time.monotonic() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return fd
        except OSError as exc:
            if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                os.close(fd)
                log.warning("token store lock %s not usable (%s); reading without it", lock_path,
                            type(exc).__name__)
                return None
            if time.monotonic() >= deadline:
                os.close(fd)
                raise StoreBusy(str(lock_path)) from None
            time.sleep(LOCK_RETRY_S)


def read_store(path, account, wait_s: float = 0.0) -> dict:
    """The validated store record. FileNotFoundError if there is no store file, StoreBusy if a writer holds the
    lock longer than wait_s, TokenSourceError (no token value in the message) for anything else."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    fd = _shared_lock(Path(str(path) + ".lock"), wait_s)
    try:
        try:
            raw = path.read_text()
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise TokenSourceError(f"account store {path} unreadable ({type(exc).__name__})") from None
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
    try:
        rec = json.loads(raw)
    except ValueError:
        raise TokenSourceError(f"account store {path} is not valid JSON") from None
    if not isinstance(rec, dict):
        raise TokenSourceError(f"account store {path} is not a JSON object")
    if not isinstance(rec.get("accessToken"), str) or not rec["accessToken"].strip():
        raise TokenSourceError(f"account store {path} has no accessToken")
    if str(rec.get("account_id")) != str(int(account)):
        raise TokenSourceError(f"account store {path} names account {rec.get('account_id')!r}, "
                               f"expected ctidTraderAccountId {int(account)}")
    return rec


def _from_record(rec: dict, path) -> AccessToken:
    value = rec["accessToken"].strip()
    return AccessToken(value=value, source="store", fingerprint=fingerprint(value),
                       expires_at=_expiry(rec.get("obtained_at_epoch"), rec.get("expiresIn")), path=str(path))


def _from_env(env) -> AccessToken:
    value = env.get("access_token", "").strip()
    if not value:
        raise TokenSourceError("Missing required environment variable: access_token")
    return AccessToken(value=value, source="env", fingerprint=fingerprint(value),
                       expires_at=_expiry(env.get("obtained_at_epoch", "").strip() or None,
                                          env.get("access_token_expires_in", "").strip() or None))


def load_access_token(account, host: str, env=os.environ, now=time.time,
                      lock_wait_s: float = STARTUP_LOCK_WAIT_S) -> AccessToken:
    """The token for this process: the account store when its file exists, else the env access_token."""
    mode = token_mode(env)
    if mode == "env":
        tok = _from_env(env)
        log.warning("access token from env access_token (TOKEN_SOURCE=env) fingerprint %s, expires %s",
                    tok.fingerprint, iso(tok.expires_at))
        return tok
    path = store_path(token_dir(env), account)
    try:
        rec = read_store(path, account, wait_s=lock_wait_s)
    except FileNotFoundError:
        tok = _from_env(env)
        log.warning("no account store file %s: access token from env access_token (fallback) fingerprint %s, "
                    "expires %s", path, tok.fingerprint, iso(tok.expires_at))
        return tok
    except StoreBusy:
        raise TokenSourceError(f"account store {path} is locked by a writer for more than {lock_wait_s:g} s "
                               f"(refresh in progress?)") from None
    tok = _from_record(rec, path)
    is_live = rec.get("is_live")
    if isinstance(is_live, bool) and is_live != (host == "live"):
        log.warning("account store %s says is_live=%s but CTRADER_HOST=%s", path, is_live, host)
    log.info("access token from account store %s fingerprint %s, expires %s", path, tok.fingerprint,
             iso(tok.expires_at))
    if tok.expires_at is not None and tok.expires_at <= now():
        log.error("the account store token %s expired at %s, cTrader will reject it: %s", tok.fingerprint,
                  iso(tok.expires_at), REFRESH_HINT)
    return tok


class TokenWatch:
    """Periodic (CHECK_SECONDS) look at the store while running; never writes, never blocks on the lock.

    restart(reason) is called (once) when the token in use expires within margin_s and the store holds a
    different token that does not: the caller exits cleanly and systemd restarts onto the new token.
    """

    def __init__(self, in_use: AccessToken, account, path, restart, now=time.time,
                 margin_s: float = EXPIRY_MARGIN_S):
        self._tok = in_use
        self._account = account
        self._path = Path(path)
        self._restart = restart
        self._now = now
        self._margin = margin_s
        self._announced = None   # fingerprint of a newer store token already logged
        self._done = False

    def _read(self):
        """The store record, or None (missing, busy or invalid; logged)."""
        try:
            return read_store(self._path, self._account, wait_s=0)
        except FileNotFoundError:
            return None
        except StoreBusy:
            log.info("account store %s locked by a writer; checking again later", self._path)
            return None
        except TokenSourceError as exc:
            log.warning("account store check: %s", exc)
            return None

    def check(self):
        try:
            self._check()
        except Exception:     # a bug here must not stop data collection
            log.exception("token check failed")

    def _check(self):
        if self._done:
            return
        now = self._now()
        left = None if self._tok.expires_at is None else self._tok.expires_at - now
        rec = self._read()
        new = _from_record(rec, self._path) if rec is not None else None
        if new is not None and new.fingerprint != self._tok.fingerprint:
            if self._announced != new.fingerprint:
                self._announced = new.fingerprint
                log.info("account store now holds a newer token fingerprint %s (expires %s); in use %s (expires "
                         "%s): switching at the next restart, or %d min before expiry", new.fingerprint,
                         iso(new.expires_at), self._tok.fingerprint, iso(self._tok.expires_at), self._margin // 60)
            if left is not None and left <= self._margin:
                new_left = None if new.expires_at is None else new.expires_at - now
                if new_left is None or new_left > self._margin:
                    self._done = True
                    self._restart(f"access token {self._tok.fingerprint} expires in {left / 60:.0f} min; "
                                  f"restarting onto the refreshed store token {new.fingerprint}")
                else:
                    log.error("access token %s expires in %.0f min and the store token %s too (%s): %s",
                              self._tok.fingerprint, left / 60, new.fingerprint, iso(new.expires_at), REFRESH_HINT)
        elif left is not None and left <= self._margin:
            log.error("access token %s (%s) expires in %.0f min and the account store %s holds no newer token: %s",
                      self._tok.fingerprint, self._tok.source, left / 60, self._path, REFRESH_HINT)

    def explain_rejection(self):
        """Log what the restart after a token rejection will use (it cannot fix a stale store itself)."""
        try:
            rec = self._read()
            if rec is None:
                if self._tok.source == "env":
                    log.error("access token %s (env) rejected and no usable account store file %s: connect the "
                              "account on the admin page", self._tok.fingerprint, self._path)
                return
            new = _from_record(rec, self._path)
            if new.fingerprint != self._tok.fingerprint:
                log.info("account store holds a newer token %s (expires %s): the restart will use it",
                         new.fingerprint, iso(new.expires_at))
            else:
                log.error("the account store still holds the rejected token %s (expires %s): the store is stale "
                          "and systemd retries every 10 s until it is refreshed; %s", new.fingerprint,
                          iso(new.expires_at), REFRESH_HINT)
        except Exception:
            log.exception("token rejection check failed")

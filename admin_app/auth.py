"""Admin accounts: scrypt hashes in a JSON file {username: {salt, hash}} (hex)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time

USERS_PATH = "/etc/axioma/admin_users.json"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
RATE_MAX_FAILS, RATE_WINDOW_S = 5, 900


def hash_password(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                          maxmem=128 * 1024 * 1024).hex()


def make_record(password: str) -> dict:
    salt = os.urandom(16)
    return {"salt": salt.hex(), "hash": hash_password(password, salt)}


def load_users(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def verify(users: dict, username: str, password: str) -> bool:
    rec = users.get(username)
    salt = bytes.fromhex(rec["salt"]) if rec else b"\0" * 16
    good = rec["hash"] if rec else "0" * 64
    ok = hmac.compare_digest(hash_password(password, salt), good)  # same work for unknown users
    return bool(rec) and ok


class RateLimiter:
    """Failed logins per IP inside a sliding window (in-memory, per worker)."""

    def __init__(self, max_fails=RATE_MAX_FAILS, window=RATE_WINDOW_S, clock=time.time):
        self.max, self.window, self.clock, self.fails = max_fails, window, clock, {}

    def _recent(self, ip):
        now = self.clock()
        self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < self.window]
        return self.fails[ip]

    def blocked(self, ip) -> bool:
        return len(self._recent(ip)) >= self.max

    def record_fail(self, ip) -> None:
        self._recent(ip).append(self.clock())

    def reset(self, ip) -> None:
        self.fails.pop(ip, None)

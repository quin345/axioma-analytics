"""Refresh a consumer's cTrader token store before it expires.

    python -m token_refresh --consumer collector|autotrade [--force]

Takes the store lock, reloads the store, refreshes only when less than 24 h remain (or --force),
writes the new store atomically (keeping <store>.prev). On failure the old store is kept and
<store>.status.json gets {last_attempt, ok, error_class} - no secrets anywhere.
"""
from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import time

from admin_app import ctrader_oauth, token_store

log = logging.getLogger("token_refresh")
THRESHOLD_S = 86400


def needs_refresh(store: dict | None, now: float, threshold: float = THRESHOLD_S) -> bool:
    if not store:
        return False
    try:
        expires = float(store["obtained_at_epoch"]) + float(store["expiresIn"])
    except (KeyError, TypeError, ValueError):
        return True
    return expires - now < threshold


def _status(path: str, now: float, ok: bool, error_class: str | None) -> None:
    token_store.atomic_write(path + ".status.json", json.dumps(
        {"last_attempt": int(now), "ok": ok, "error_class": error_class}), mode=0o600)


def run(consumer: str, force: bool = False, *, base_dir: str | None = None, creds_path: str | None = None,
        http=None, now: float | None = None) -> str:
    """Returns "refreshed", "skipped", "missing" or "failed"."""
    path = token_store.store_path(consumer, base_dir)
    now = time.time() if now is None else now
    try:
        with token_store.locked(path):
            store = token_store.read_store(path)
            if store is None:
                return "missing"
            if not force and not needs_refresh(store, now):
                return "skipped"
            creds = ctrader_oauth.load_app_creds(creds_path or ctrader_oauth.APP_CREDS_PATH)
            resp = ctrader_oauth.refresh(http, creds, store["refreshToken"])
            new = {"accessToken": resp["accessToken"], "refreshToken": resp["refreshToken"],
                   "expiresIn": resp["expiresIn"], "obtained_at_epoch": int(now),
                   "consumer": consumer, "host": socket.gethostname()}
            # write_store re-takes the lock; flock on a separate fd would deadlock, so write inline.
            token_store._write_locked(path, new)
            _status(path, now, True, None)
            return "refreshed"
    except Exception as e:
        try:
            _status(path, now, False, type(e).__name__)
        except Exception:
            pass
        return "failed"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--consumer", required=True, choices=token_store.CONSUMERS)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    outcome = run(a.consumer, a.force)
    log.info("token refresh consumer=%s outcome=%s", a.consumer, outcome)
    return 1 if outcome == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())

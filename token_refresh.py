"""Refresh cTrader token stores before they expire, and migrate the legacy stores to account files.

    python -m token_refresh --accounts [--force]          # all <token_dir>/accounts/<id>.json (Phase 1)
    python -m token_refresh --consumer collector|autotrade [--force]   # legacy per-consumer stores
    python -m token_refresh --migrate [--host demo|live]   # one-shot: legacy stores -> account files

Refresh takes the store lock, reloads the store, refreshes only when less than 72 h remain
(account_tokens.THRESHOLD_S; or --force),
writes the new store atomically (keeping <store>.prev). On failure the old store is kept and a status
file gets {last_attempt, ok, error_class} - no secrets anywhere.

A legacy store that has been migrated (<consumer>.migrated.json exists) is no longer refreshed by
--consumer: its pair now belongs to the account files, and refreshing it twice would invalidate it.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import time

from admin_app import account_tokens, ctrader_oauth, token_store

log = logging.getLogger("token_refresh")
THRESHOLD_S = account_tokens.THRESHOLD_S
needs_refresh = account_tokens.needs_refresh


def _status(path: str, now: float, ok: bool, error_class: str | None) -> None:
    token_store.atomic_write(path + ".status.json", json.dumps(
        {"last_attempt": int(now), "ok": ok, "error_class": error_class}), mode=0o600)


def run(consumer: str, force: bool = False, *, base_dir: str | None = None, creds_path: str | None = None,
        http=None, now: float | None = None) -> str:
    """Legacy per-consumer refresh. Returns "refreshed", "skipped", "missing", "migrated" or "failed"."""
    path = token_store.store_path(consumer, base_dir)
    now = time.time() if now is None else now
    try:
        with token_store.locked(path):
            if account_tokens.is_migrated(consumer, base_dir):
                return "migrated"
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


def _refuse_root() -> bool:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        log.error("run this as the axioma user (sudo -u axioma ...), not as root: files must stay owned by axioma")
        return True
    return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--consumer", choices=token_store.CONSUMERS)
    mode.add_argument("--accounts", action="store_true", help="refresh all account token files")
    mode.add_argument("--migrate", action="store_true", help="copy collector.json/autotrade.json to account files")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--host", choices=("demo", "live"), default="demo",
                    help="Open API host used to list the accounts during --migrate")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.consumer:
        outcome = run(a.consumer, a.force)
        log.info("token refresh consumer=%s outcome=%s", a.consumer, outcome)
        return 1 if outcome == "failed" else 0
    if _refuse_root():
        return 2
    if a.accounts:
        outcomes = account_tokens.refresh_accounts(force=a.force)
        for name, outcome in sorted(outcomes.items()):
            log.info("token refresh account_file=%s outcome=%s", name, outcome)
        return 1 if "failed" in outcomes.values() else 0
    from admin_app.ctrader_accounts import OpenApiAccountLister
    report = account_tokens.migrate_consumer_stores(lister=OpenApiAccountLister(), host=a.host)
    for consumer, r in report.items():
        log.info("token migrate consumer=%s %s", consumer, json.dumps(r, sort_keys=True))
    return 1 if any(r["outcome"] == "list_failed" for r in report.values()) else 0


if __name__ == "__main__":
    sys.exit(main())

"""Per-account token jobs: refresh over all account files, and the one-shot consumer migration.

Refresh: account files are grouped by their refreshToken value (one OAuth login authorizing several
accounts gives several files with the same pair). Each group is refreshed once: all its files are
locked (sorted, so concurrent runs cannot deadlock), re-read under the locks, the pair is refreshed
with one token call and the new pair is written to every file of the group (keeping .prev).
<id>.status.json gets {last_attempt, ok, error_class} - no secrets.

Migration: copies the legacy <token_dir>/collector.json and autotrade.json into account files after
listing the accounts their access token authorizes. The old files are never deleted or modified;
a <consumer>.migrated.json marker (account ids only) makes the legacy per-consumer refresh stop
refreshing that file, so the old and new jobs never refresh (and so invalidate) the same pair.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import time

from . import ctrader_oauth, token_store

log = logging.getLogger("account_tokens")
# Refresh when less than this is left. The timer is OnCalendar=daily + RandomizedDelaySec=1h (re-drawn per run), so
# two runs can be up to 25 h apart: with 24 h a pair holding 24-25 h at one run expired before the next one (and a
# single failed run meant expiry). 72 h gives every pair at least two attempts (>= 47 h and >= 22 h left) before it
# expires; the cost is one rotation about two days earlier per ~30-day token life.
THRESHOLD_S = 3 * 86400


def needs_refresh(store: dict | None, now: float, threshold: float = THRESHOLD_S) -> bool:
    if not store:
        return False
    try:
        expires = float(store["obtained_at_epoch"]) + float(store["expiresIn"])
    except (KeyError, TypeError, ValueError):
        return True
    return expires - now < threshold


def write_status(path: str, now: float, ok: bool, error_class: str | None) -> None:
    token_store.atomic_write(token_store.account_status_path(path), json.dumps(
        {"last_attempt": int(now), "ok": ok, "error_class": error_class}), mode=0o600)


def _safe_status(path, now, ok, error_class):
    try:
        write_status(path, now, ok, error_class)
    except Exception:
        log.error("status write failed account_file=%s", os.path.basename(path))


def _group_by_refresh_token(paths: list[str], now: float, outcomes: dict) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for p in paths:
        try:
            s = token_store.read_store(p)
            rt = s["refreshToken"] if isinstance(s, dict) else None
            if not rt:
                raise ValueError("no refresh token")
        except Exception as e:
            outcomes[os.path.basename(p)] = "failed"
            _safe_status(p, now, False, type(e).__name__)
            continue
        groups.setdefault(rt, []).append(p)
    return groups


def _lock_group(stack: contextlib.ExitStack, rt: str, paths: list[str], base_dir) -> list[str]:
    """Lock `paths` (sorted) and make sure no unlocked file holds `rt`.

    Grouping reads the files without locks, so a concurrent login may since have written this pair to
    files outside the group; refreshing only part of it would split the pair. If such files exist the
    locks are released and the whole set is locked again (always in ascending order)."""
    paths = list(paths)
    for attempt in range(5):
        for p in sorted(paths):
            stack.enter_context(token_store.locked(p))
        extra = []
        for p in token_store.list_account_paths(base_dir):
            if p in paths:
                continue
            try:
                s = token_store.read_store(p)
            except (OSError, ValueError):
                continue
            if isinstance(s, dict) and s.get("refreshToken") == rt:
                extra.append(p)
        if not extra or attempt == 4:
            return paths
        stack.close()
        paths = sorted(set(paths) | set(extra))


def refresh_accounts(base_dir: str | None = None, force: bool = False, *, creds_path: str | None = None,
                     http=None, now: float | None = None, only_ids: set[int] | None = None) -> dict[str, str]:
    """Refresh every account token pair that needs it. Returns {"<id>.json": outcome} with outcome in
    refreshed / skipped / failed. Token values never appear in the result, logs or status files.
    only_ids limits the run to the token groups that contain one of those accounts; a group is still
    refreshed as a whole, so a file sharing the pair is never left holding a spent refresh token."""
    now = time.time() if now is None else now
    outcomes: dict[str, str] = {}
    groups = _group_by_refresh_token(token_store.list_account_paths(base_dir), now, outcomes)
    if only_ids is not None:
        def wanted(p):
            return int(os.path.basename(p)[:-len(".json")]) in only_ids
        groups = {rt: ps for rt, ps in groups.items() if any(wanted(p) for p in ps)}
        outcomes = {n: o for n, o in outcomes.items() if int(n[:-len(".json")]) in only_ids}
    creds = None
    for rt, paths in groups.items():
        names = [os.path.basename(p) for p in paths]
        with contextlib.ExitStack() as stack:
            paths = _lock_group(stack, rt, paths, base_dir)
            # Re-read under the locks: a concurrent callback may have replaced a file's pair.
            members = []
            for p in paths:
                s = token_store.read_store(p)
                if isinstance(s, dict) and s.get("refreshToken") == rt:
                    members.append((p, s))
                else:
                    outcomes[os.path.basename(p)] = "skipped"
            if not members:
                continue
            if not force and not any(needs_refresh(s, now) for _, s in members):
                for p, _ in members:
                    outcomes[os.path.basename(p)] = "skipped"
                continue
            try:
                if creds is None:
                    creds = ctrader_oauth.load_app_creds(creds_path or ctrader_oauth.APP_CREDS_PATH)
                resp = ctrader_oauth.refresh(http, creds, rt)
            except Exception as e:
                for p, _ in members:
                    outcomes[os.path.basename(p)] = "failed"
                    _safe_status(p, now, False, type(e).__name__)
                log.warning("account refresh group=%s outcome=failed class=%s", ",".join(names), type(e).__name__)
                continue
            # The old refresh token is now spent: write the new pair to every file of the group,
            # continuing past a single failed write so the others are not left with a dead pair.
            for p, s in members:
                new = dict(s, accessToken=resp["accessToken"], refreshToken=resp["refreshToken"],
                           expiresIn=resp["expiresIn"], obtained_at_epoch=int(now))
                try:
                    token_store._write_locked(p, new)
                except Exception as e:
                    outcomes[os.path.basename(p)] = "failed"
                    _safe_status(p, now, False, type(e).__name__)
                    log.error("account refresh write failed account_file=%s class=%s",
                              os.path.basename(p), type(e).__name__)
                    continue
                outcomes[os.path.basename(p)] = "refreshed"
                _safe_status(p, now, True, None)
            log.info("account refresh group=%s outcome=refreshed", ",".join(names))
    return outcomes


# ---- migration --------------------------------------------------------------------------------

def migrated_marker_path(consumer: str, base_dir: str | None = None) -> str:
    return token_store.store_path(consumer, base_dir)[:-len(".json")] + ".migrated.json"


def is_migrated(consumer: str, base_dir: str | None = None) -> bool:
    return os.path.exists(migrated_marker_path(consumer, base_dir))


def migrate_consumer_stores(token_dir: str | None = None, *, lister, creds_path: str | None = None,
                            host: str = "demo", now: float | None = None) -> dict:
    """Copy collector.json and autotrade.json into account files. Never deletes the old files.

    Per consumer: missing / already_migrated / list_failed (old file untouched, nothing written) /
    no_accounts / migrated (with the account ids written and the ids kept because a newer file was
    already there). The report holds no token values.
    """
    now = time.time() if now is None else now
    report: dict = {}
    creds = None
    for consumer in token_store.CONSUMERS:
        path = token_store.store_path(consumer, token_dir)
        if is_migrated(consumer, token_dir):
            report[consumer] = {"outcome": "already_migrated"}
            continue
        # Hold the legacy lock so the legacy refresh cannot rotate the pair while it is copied.
        with token_store.locked(path):
            s = token_store.read_store(path)
            if s is None:
                report[consumer] = {"outcome": "missing"}
                continue
            try:
                if creds is None:
                    creds = ctrader_oauth.load_app_creds(creds_path or ctrader_oauth.APP_CREDS_PATH)
                accounts = lister.list_accounts(host, creds, s["accessToken"])
            except Exception as e:
                report[consumer] = {"outcome": "list_failed", "error_class": type(e).__name__}
                continue
            if not accounts:
                report[consumer] = {"outcome": "no_accounts"}
                continue
            res = token_store.write_account_stores(token_dir, accounts, s, s["obtained_at_epoch"],
                                                   keep_newer=True)
            token_store.atomic_write(migrated_marker_path(consumer, token_dir), json.dumps(
                {"migrated_at": int(now), "host": host, "accounts": res["written"], "kept_newer": res["kept"]}))
            report[consumer] = {"outcome": "migrated", "accounts": res["written"], "kept_newer": res["kept"]}
    return report

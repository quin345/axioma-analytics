"""cTrader ID records and membership on top of the per-account token files.

An account file (<token_dir>/accounts/<id>.json) is a member of a cTrader ID when its `ctid_user_id`
equals that ID (single source of truth; a file without it is "unassigned"). A cTrader ID record
<token_dir>/ctids/<userId>.json (0600, dir 0700) holds no secrets:
{user_id, label, created_epoch, last_login_epoch, last_listed, details}.

Lock order: ctid_locked(uid) first, then account locks in ascending id (ExitStack). refresh_accounts
only takes account locks, sorted, so the two never deadlock. Metadata-only writes (apply_details,
adopt_group) bypass token_store._write_locked so a .prev holding the previous pair is not overwritten.
Token values never appear in view(), logs or exceptions.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re

from . import token_store

log = logging.getLogger("ctid_store")
CTIDS_SUBDIR = "ctids"
_USER_ID = re.compile(r"^[1-9][0-9]{0,18}$")
_CTID_FILE = re.compile(r"^([1-9][0-9]{0,18})\.json$")
LABEL_MAX = 40


def ctids_dir(base_dir: str | None = None) -> str:
    base = base_dir or os.environ.get("AXIOMA_TOKEN_DIR", token_store.DEFAULT_DIR)
    return os.path.join(base, CTIDS_SUBDIR)


def _user_id(user_id) -> int:
    if isinstance(user_id, bool) or not _USER_ID.match(str(user_id)):
        raise ValueError("invalid cTrader ID")
    return int(user_id)


def ctid_path(user_id, base_dir: str | None = None) -> str:
    return os.path.join(ctids_dir(base_dir), f"{_user_id(user_id)}.json")


def _ensure_dir(base_dir: str | None) -> str:
    d = ctids_dir(base_dir)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


@contextlib.contextmanager
def ctid_locked(user_id, base_dir: str | None = None):
    path = ctid_path(user_id, base_dir)
    _ensure_dir(base_dir)
    with token_store.locked(path):
        yield


def read_ctid(user_id, base_dir: str | None = None) -> dict | None:
    return token_store.read_store(ctid_path(user_id, base_dir))


def list_ctid_ids(base_dir: str | None = None) -> list[int]:
    try:
        names = os.listdir(ctids_dir(base_dir))
    except FileNotFoundError:
        return []
    return sorted(int(m.group(1)) for m in map(_CTID_FILE.match, names) if m)


def _new_record(user_id: int, now: float) -> dict:
    return {"user_id": user_id, "label": None, "created_epoch": int(now), "last_login_epoch": None,
            "last_listed": [], "details": {}}


def _write_record(base_dir, rec: dict) -> None:
    _ensure_dir(base_dir)
    token_store.atomic_write(ctid_path(rec["user_id"], base_dir), json.dumps(rec, indent=2))


def _read_account(base_dir, account_id) -> dict | None:
    try:
        s = token_store.read_store(token_store.account_path(account_id, base_dir))
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) else None


def _members(base_dir, user_id: int) -> list[int]:
    out = []
    for p in token_store.list_account_paths(base_dir):
        try:
            s = token_store.read_store(p)
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and s.get("ctid_user_id") == user_id:
            out.append(int(os.path.basename(p)[:-len(".json")]))
    return out


def member_account_ids(base_dir: str | None, user_id) -> list[int]:
    return _members(base_dir, _user_id(user_id))


def access_token_for(base_dir: str | None, user_id) -> str | None:
    """Access token of the member file obtained last. For in-process use only; never render it."""
    best, best_t = None, None
    for i in member_account_ids(base_dir, user_id):
        s = _read_account(base_dir, i)
        try:
            t = float(s["obtained_at_epoch"])
            tok = s["accessToken"]
        except (KeyError, TypeError, ValueError):
            continue
        if tok and (best_t is None or t > best_t):
            best, best_t = tok, t
    return best


@contextlib.contextmanager
def _account_locks(base_dir, ids):
    token_store.ensure_accounts_dir(base_dir)
    with contextlib.ExitStack() as stack:
        for i in sorted(set(ids)):
            stack.enter_context(token_store.locked(token_store.account_path(i, base_dir)))
        yield


def _merge(new, old):
    return new if new is not None else old


def _load_record(base_dir, uid: int, now: float) -> dict:
    rec = read_ctid(uid, base_dir)
    if not isinstance(rec, dict):
        rec = _new_record(uid, now)
    rec.setdefault("details", {})
    return rec


def apply_login(base_dir: str | None, user_id: int, accounts: list[dict], tokens: dict, now: float) -> dict:
    """Write the new token pair to every listed account and make them members of `user_id`.

    Unlisted current members keep their file and pair. Metadata: a new non-None value wins, else the
    existing one is kept. Returns {"written": [ids], "moved": {id: old_uid}, "not_listed": [ids]}.
    """
    uid = _user_id(user_id)
    by_id = {}
    for a in accounts:
        by_id[token_store._account_id(a["account_id"])] = a
    listed = sorted(by_id)
    with ctid_locked(uid, base_dir):
        union = set(listed) | set(_members(base_dir, uid))
        with _account_locks(base_dir, union):
            members_now = _members(base_dir, uid)  # re-read under the locks
            res = {"written": [], "moved": {}, "not_listed": sorted(set(members_now) - set(listed))}
            rec = _load_record(base_dir, uid, now)
            for i in listed:
                a = by_id[i]
                path = token_store.account_path(i, base_dir)
                cur = _read_account(base_dir, i) or {}
                merged = dict(a)
                for k in ("broker", "broker_name", "trader_login"):
                    merged[k] = _merge(a.get(k), cur.get(k))
                new = token_store.account_record(merged, tokens, now, uid)
                old_uid = cur.get("ctid_user_id")
                if old_uid is not None and old_uid != uid:
                    res["moved"][i] = old_uid
                token_store._write_locked(path, new)
                res["written"].append(i)
                rec["details"][str(i)] = {"epoch": int(now), "error": a.get("details_error")}
            rec["last_login_epoch"] = int(now)
            rec["last_listed"] = listed
            _write_record(base_dir, rec)
    log.info("ctid login user=%s written=%s moved=%s not_listed=%s", uid, res["written"],
             sorted(res["moved"]), res["not_listed"])
    return res


def apply_details(base_dir: str | None, user_id: int, details: dict, now: float) -> list[int]:
    """Store broker metadata for member accounts: {id: {"broker","broker_name","details_error"}}.
    Tokens and .prev are untouched. Returns the ids updated."""
    uid = _user_id(user_id)
    ids = sorted(token_store._account_id(i) for i in details)
    updated = []
    with ctid_locked(uid, base_dir):
        with _account_locks(base_dir, ids):
            members = set(_members(base_dir, uid))
            rec = _load_record(base_dir, uid, now)
            for i in ids:
                if i not in members:
                    continue
                d = details.get(i, details.get(str(i))) or {}
                cur = _read_account(base_dir, i)
                if cur is None:
                    continue
                for k in ("broker", "broker_name"):
                    if d.get(k) is not None:
                        cur[k] = d[k]
                token_store.atomic_write(token_store.account_path(i, base_dir), json.dumps(cur, indent=2))
                rec["details"][str(i)] = {"epoch": int(now), "error": d.get("details_error")}
                updated.append(i)
            if updated:
                _write_record(base_dir, rec)
    return updated


def _unassigned(base_dir) -> list[tuple[int, dict]]:
    out = []
    for p in token_store.list_account_paths(base_dir):
        try:
            s = token_store.read_store(p)
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and s.get("ctid_user_id") is None:
            out.append((int(os.path.basename(p)[:-len(".json")]), s))
    return out


def unassigned_groups(base_dir: str | None) -> list[dict]:
    """Unassigned account files grouped by refreshToken: [{"account_ids", "access_token"}] (the newest
    member's access token, for in-process use only)."""
    groups: dict[str, list] = {}
    for i, s in _unassigned(base_dir):
        if s.get("refreshToken") and s.get("accessToken"):
            groups.setdefault(s["refreshToken"], []).append((i, s))
    out = []
    for members in groups.values():
        def obtained(m):
            try:
                return float(m[1]["obtained_at_epoch"])
            except (KeyError, TypeError, ValueError):
                return 0.0
        newest = max(members, key=obtained)
        out.append({"account_ids": sorted(i for i, _ in members), "access_token": newest[1]["accessToken"]})
    return sorted(out, key=lambda g: g["account_ids"])


def adopt_group(base_dir: str | None, account_ids: list[int], user_id: int, accounts_meta: list[dict],
                now: float) -> list[int]:
    """Assign still-unassigned files in `account_ids` that appear in `accounts_meta` to `user_id`,
    filling is_live / trader_login / broker / broker_name. Never creates files or touches tokens."""
    uid = _user_id(user_id)
    meta = {token_store._account_id(a["account_id"]): a for a in accounts_meta}
    ids = sorted(token_store._account_id(i) for i in account_ids)
    adopted = []
    with ctid_locked(uid, base_dir):
        with _account_locks(base_dir, ids):
            rec = _load_record(base_dir, uid, now)
            for i in ids:
                a = meta.get(i)
                cur = _read_account(base_dir, i)
                if a is None or cur is None or cur.get("ctid_user_id") is not None:
                    continue
                cur["ctid_user_id"] = uid
                cur["is_live"] = bool(a.get("is_live"))
                for k in ("broker", "broker_name", "trader_login"):
                    cur[k] = _merge(a.get(k), cur.get(k))
                token_store.atomic_write(token_store.account_path(i, base_dir), json.dumps(cur, indent=2))
                rec["details"][str(i)] = {"epoch": int(now), "error": a.get("details_error")}
                adopted.append(i)
            if adopted or read_ctid(uid, base_dir) is None:
                rec["last_listed"] = sorted(set(rec.get("last_listed") or []) | set(adopted))
                _write_record(base_dir, rec)
    log.info("ctid adopt user=%s accounts=%s", uid, adopted)
    return adopted


def set_label(base_dir: str | None, user_id, label: str) -> None:
    uid = _user_id(user_id)
    if not isinstance(label, str) or len(label) > LABEL_MAX or (label and not label.isprintable()):
        raise ValueError("invalid label")
    with ctid_locked(uid, base_dir):
        rec = read_ctid(uid, base_dir)
        if not isinstance(rec, dict):
            raise ValueError("unknown cTrader ID")
        rec["label"] = label or None
        _write_record(base_dir, rec)


# ---- dashboard view (no token values, no fingerprints) ------------------------------------------

def _status(path: str) -> dict | None:
    try:
        st = token_store.read_store(token_store.account_status_path(path))
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict):
        return None
    return {"ok": st.get("ok"), "error_class": st.get("error_class"), "last_attempt": st.get("last_attempt")}


def _expiry(s: dict, now: float):
    try:
        exp = float(s["obtained_at_epoch"]) + float(s["expiresIn"])
    except (KeyError, TypeError, ValueError):
        return None
    return exp


def _row(base_dir, i, s, now, bots, collectors, rec, listed) -> dict:
    exp = _expiry(s, now)
    det = ((rec or {}).get("details") or {}).get(str(i)) or {}
    return {"account_id": i, "trader_login": s.get("trader_login"), "is_live": bool(s.get("is_live")),
            "broker": s.get("broker"), "broker_name": s.get("broker_name"), "details_error": det.get("error"),
            "expires_at": token_store._iso(exp) if exp is not None else None,
            "days_left": round((exp - now) / 86400, 2) if exp is not None else None,
            "status": _status(token_store.account_path(i, base_dir)), "listed": listed,
            "bots": list((bots or {}).get(str(i), [])),
            "collectors": None if collectors is None else list(collectors.get(str(i), []))}


def view(base_dir: str | None, now: float, bots: dict, collectors: dict | None) -> dict:
    """{"ctids": [...], "unassigned": [...]} for the dashboard. Contains no token values."""
    ctids = []
    for uid in list_ctid_ids(base_dir):
        try:
            rec = read_ctid(uid, base_dir)
        except (OSError, ValueError):
            rec = None
        if not isinstance(rec, dict):
            continue
        listed_ids = {int(x) for x in rec.get("last_listed") or []}
        rows, refresh_tokens, exps = [], {}, []
        for i in _members(base_dir, uid):
            s = _read_account(base_dir, i)
            if s is None:
                continue
            listed = i in listed_ids
            rows.append(_row(base_dir, i, s, now, bots, collectors, rec, listed))
            if listed:
                refresh_tokens[i] = s.get("refreshToken")
                e = _expiry(s, now)
                if e is not None:
                    exps.append(e)
        pair_count = len(set(refresh_tokens.values()))
        first = min(exps) if exps else None
        ll = rec.get("last_login_epoch")
        ctids.append({"user_id": uid, "label": rec.get("label"),
                      "last_login": token_store._iso(ll) if ll else None,
                      "unified": pair_count == 1, "pair_count": pair_count,
                      "expires_at": token_store._iso(first) if first is not None else None,
                      "days_left": round((first - now) / 86400, 2) if first is not None else None,
                      "accounts": rows})
    unassigned = [_row(base_dir, i, s, now, bots, collectors, None, False) for i, s in _unassigned(base_dir)]
    return {"ctids": ctids, "unassigned": unassigned}


# ---- delete / forget ----------------------------------------------------------------------------

def delete_blockers(account_ids: list[int], bots: dict, collectors: dict | None) -> list[str]:
    out = []
    for i in account_ids:
        for name in (bots or {}).get(str(i), []):
            out.append(f"bot {name} trades account {i}")
    if collectors is None:
        out.append("collector list unavailable: cannot verify")
        return out
    for i in account_ids:
        for c in collectors.get(str(i), []):
            state = "active" if c.get("active") else "stopped"
            out.append(f"collector {c.get('instance')} ({state}) on account {i}")
            if c.get("backfill"):
                out.append(f"tick backfill reads {c.get('instance')}.env")
    return out


def _unlink(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


def _unlink_account_files(base_dir, i: int) -> str:
    path = token_store.account_path(i, base_dir)
    for p in (path, path + ".prev", token_store.account_status_path(path)):
        _unlink(p)
    return path + ".lock"


def delete_ctid(base_dir: str | None, user_id) -> list[int]:
    """Destroy the record and every member account's token files. Returns the member ids."""
    uid = _user_id(user_id)
    locks = [ctid_path(uid, base_dir) + ".lock"]
    with ctid_locked(uid, base_dir):
        ids = _members(base_dir, uid)
        with _account_locks(base_dir, ids):
            ids = _members(base_dir, uid)
            for i in ids:
                locks.append(_unlink_account_files(base_dir, i))
            _unlink(ctid_path(uid, base_dir))
    for p in locks:
        _unlink(p)
    log.info("ctid delete user=%s accounts=%s", uid, ids)
    return ids


def forget_account(base_dir: str | None, user_id, account_id) -> None:
    """Remove a member's files. ValueError when the account is still listed or not a member."""
    uid = _user_id(user_id)
    aid = token_store._account_id(account_id)
    lock = None
    if aid not in _members(base_dir, uid):  # cheap pre-check: no lock file litter for bad requests
        raise ValueError("not a member")
    with ctid_locked(uid, base_dir):
        with _account_locks(base_dir, [aid]):
            if aid not in _members(base_dir, uid):
                raise ValueError("not a member")
            rec = read_ctid(uid, base_dir) or {}
            if aid in {int(x) for x in rec.get("last_listed") or []}:
                raise ValueError("account is still listed")
            lock = _unlink_account_files(base_dir, aid)
            rec.get("details", {}).pop(str(aid), None)
            if rec:
                _write_record(base_dir, rec)
    _unlink(lock)
    log.info("ctid forget user=%s account=%s", uid, aid)

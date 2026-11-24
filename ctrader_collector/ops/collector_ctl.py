#!/usr/bin/python3 -I
"""collector_ctl: the admin app's narrow root helper for the cTrader collectors (run ONLY via sudo).

    collector_ctl list
    collector_ctl create <account> <demo|live> <broker> <SYMBOL>:<symbol_id> [... up to 4]
    collector_ctl stop|start|remove <instance>        instance = <broker>-<account>-<SYMBOL>

Every collector is the unit ctrader-collector@<instance>.service with its settings in
/etc/ctrader-collector/<instance>.env (root 0600). All inputs are validated against fixed patterns; no path is
ever taken from the caller. Prints ONE line (list: one JSON line); exit 0 = done, 1 = refused or failed,
2 = usage. Every action is logged to /var/log/axioma/collector-ctl.log (time, action, args, outcome).

Secrets: the app client id/secret are read from /etc/axioma/ctrader-app.env and written only into the new
instance env file. Nothing here prints or logs them, and no env file is ever sourced or executed: the files are
parsed line by line for the few keys named below. The account token file is opened O_NOFOLLOW and only its
account_id and is_live are read.

- list: instances from ENV_DIR/*.env (disabled/ is not scanned) with systemctl show state, one JSON line.
  "backfill" = XAUUSD and "<broker>-<account>" appears in a file the daily tick backfill reads.
- create: refused above MAX_COLLECTORS env files. The overlay is validated first; then per symbol writes the env
  (SINK=bus), upserts a [[stream]] into STREAMS_LOCAL, enable --now, then polls all new units for 15 s. Any error
  (or a systemctl timeout) rolls back every symbol done so far; a unit that fails, is in auto-restart or has
  restarted is rolled back too (disabled, env and entry removed).
- Every action except list runs under an exclusive flock on LOCK_PATH.
- stop: disable --now and mark the stream retired in STREAMS_LOCAL. start: unmark, enable --now, poll.
- remove: refused unless the unit is inactive or failed, or while the tick backfill reads the env; moves the env into
  /root/axioma-archive/collector-<instance>-<UTC>/ (0700), marks the stream retired and disables the unit.
"""
from __future__ import annotations

import argparse
import fcntl
import grp
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

REPO = Path("/root/axioma-analytics")
ENV_DIR = Path("/etc/ctrader-collector")
APP_ENV = Path("/etc/axioma/ctrader-app.env")
APP_ENV_KEYS = ("CTRADER_APP_CLIENT_ID", "CTRADER_APP_CLIENT_SECRET")
TOKEN_ACCOUNTS = Path("/etc/axioma/tokens/accounts")
STREAMS_LOCAL = Path("/etc/axioma/ctrader_streams.local.toml")
STREAMS_REPO = REPO / "deploy" / "ctrader_streams.toml"
ARCHIVE_ROOT = Path("/root/axioma-archive")
BACKFILL_REFS = (REPO / "tools" / "ctrader_backfill" / "run_all.sh", Path("/etc/cron.d/axioma-ctrader-backfill"))
LOG_PATH = Path("/var/log/axioma/collector-ctl.log")
LOCK_PATH = "/run/collector-ctl.lock"
SYSTEMCTL = "/usr/bin/systemctl"
UNIT = "ctrader-collector@{}.service"
STREAMS_GROUP = "axioma"

ACTIONS = ("list", "create", "stop", "start", "remove")
ACCOUNT_RE = re.compile(r"[1-9][0-9]{0,17}")
BROKER_RE = re.compile(r"[a-z0-9]{2,32}")
SYMBOL_RE = re.compile(r"[A-Za-z0-9._]{1,24}")
INSTANCE_RE = re.compile(r"([a-z0-9]{2,32})-([1-9][0-9]{0,17})-([A-Za-z0-9._]{1,24})")
APP_VALUE_RE = re.compile(r"[A-Za-z0-9_\-]+")
HOSTS = ("demo", "live")
MAX_SYMBOLS = 4
MAX_COLLECTORS = 16
MAX_READ = 65536
ACTIVE_STATES = ("active", "activating", "reloading", "deactivating")
POLL_S = 15
POLL_STEP_S = 1
SYSTEMCTL_TIMEOUT_S = 20
BACKFILL_SYMBOL = "XAUUSD"
LIST_KEYS = ("ctidTraderAccountId", "CTRADER_HOST", "broker", "symbols", "SINK")


class Refused(Exception):
    """The action is not done; the message is the outcome line."""


# ---- arguments: a fixed argv, never a path ----

def _fullmatch(rx: re.Pattern, what: str) -> Callable:
    def conv(text: str) -> str:
        if not rx.fullmatch(text):
            raise argparse.ArgumentTypeError(f"not a valid {what}")
        return text
    return conv


def _symbol_pair(text: str) -> tuple:
    name, sep, sid = text.partition(":")
    if not sep or not SYMBOL_RE.fullmatch(name) or not re.fullmatch(r"[1-9][0-9]{0,9}", sid):
        raise argparse.ArgumentTypeError("not a valid SYMBOL:symbol_id")
    return name, int(sid)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="collector_ctl", allow_abbrev=False,
                                description="admin helper for the cTrader collectors (run via sudo)")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    c = sub.add_parser("create")
    c.add_argument("account", type=_fullmatch(ACCOUNT_RE, "account id"))
    c.add_argument("host", choices=HOSTS)
    c.add_argument("broker", type=_fullmatch(BROKER_RE, "broker slug"))
    c.add_argument("symbols", nargs="+", type=_symbol_pair)
    for a in ("stop", "start", "remove"):
        s = sub.add_parser(a)
        s.add_argument("instance", type=_fullmatch(INSTANCE_RE, "instance name"))
    return p


def parse_args(argv) -> argparse.Namespace:
    p = build_parser()
    args = p.parse_args(argv)
    if args.action == "create":
        names = [n for n, _ in args.symbols]
        if len(names) > MAX_SYMBOLS:
            p.error(f"at most {MAX_SYMBOLS} symbols")
        if len(set(names)) != len(names):
            p.error("a symbol is listed twice")
    return args


# ---- plumbing without side effects on the system ----

def _stamp(now: float, fmt: str = "%Y-%m-%dT%H:%M:%SZ") -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime(fmt)


def parse_env(text: str, keys=None) -> dict:
    """KEY=VALUE lines only (comments and anything else ignored; never sourced). Quotes are stripped."""
    out: dict = dict()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if keys is not None and k not in keys:
            continue
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k] = v
    return out


def _write_atomic(path: Path, text: str, mode: int, group: Optional[str] = None) -> None:
    """tmp file in the same dir (O_EXCL, final mode from the start) -> fsync -> rename."""
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if group and os.geteuid() == 0:
            os.chown(tmp, 0, grp.getgrnam(group).gr_gid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_nofollow(path: Path, limit: int = MAX_READ, root: Optional[Path] = None) -> str:
    """Regular file only (O_NOFOLLOW, O_NONBLOCK, fstat S_ISREG, size <= limit). With `root`, every component
    below it is opened with O_DIRECTORY|O_NOFOLLOW through a dir_fd, so no symlink is followed on the way."""
    path = Path(path)
    parts = None
    if root is not None:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            parts = None
    dfd = None
    try:
        if parts:
            dfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            for comp in parts[:-1]:
                nxt = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dfd)
                os.close(dfd)
                dfd = nxt
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        else:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    finally:
        if dfd is not None:
            os.close(dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise OSError("not a regular file or too large")
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "r") as f:
        return f.read(limit)


# ---- streams overlay (STREAMS_LOCAL): [[stream]] broker, account, symbol_id, name, retired ----
#
# A stream is identified by (broker, account, symbol_id): a symbol id is per broker and account, so the same id
# can be another symbol elsewhere. Every entry needs a valid broker. A legacy entry without `broker` (written
# before 2026-11-24) is never guessed: in the overlay (strict) it refuses every write until the owner migrates
# the file by hand (docs/CHANGELOG.md 2026-11-24); in the repo file it is skipped.

def _toml_str(s: str) -> str:
    return json.dumps(s)


def _clean_entry(e) -> Optional[dict]:
    if not isinstance(e, dict):
        return None
    b, a, sid, n = e.get("broker"), str(e.get("account", "")), e.get("symbol_id"), e.get("name")
    if not isinstance(b, str) or not BROKER_RE.fullmatch(b):
        return None
    if not ACCOUNT_RE.fullmatch(a) or isinstance(sid, bool) or not isinstance(sid, int) or sid <= 0 \
            or not isinstance(n, str) or not SYMBOL_RE.fullmatch(n):
        return None
    out = dict(broker=b, account=a, symbol_id=sid, name=n)
    r = e.get("retired")
    if isinstance(r, str) and r:
        out["retired"] = r
    return out


def load_entries(path: Path, strict: bool = False) -> list:
    """Valid [[stream]] entries of a streams file; a missing file is empty, a broken one is refused. strict (the
    overlay we rewrite): an entry that fails validation is refused instead of silently dropped."""
    try:
        text = Path(path).read_text()
    except FileNotFoundError:
        return []
    except OSError:
        raise Refused(f"refused: cannot read {Path(path).name}")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise Refused(f"refused: {Path(path).name} is not valid TOML")
    raw = data.get("stream", [])     # an empty overlay (no [[stream]] yet) is a valid, empty list
    if not isinstance(raw, list):
        raise Refused(f"refused: {Path(path).name} has no valid [[stream]] list")
    out = [_clean_entry(e) for e in raw]
    if strict and any(isinstance(e, dict) and "broker" not in e for e in raw):
        raise Refused(f"refused: {Path(path).name} has entries without broker (legacy); add broker to each "
                      f"entry by hand (docs/CHANGELOG.md 2026-11-24)")
    if strict and any(c is None for c in out):
        raise Refused(f"refused: {Path(path).name} has entries that fail validation; fix it by hand")
    return [c for c in out if c]


def render_entries(entries: list) -> str:
    out = ["# cTrader streams added by collector-ctl (overlay on deploy/ctrader_streams.toml; no secrets).\n"]
    for e in entries:
        out.append("\n[[stream]]\n")
        out.append(f"broker = {_toml_str(e['broker'])}\n")
        out.append(f"account = {_toml_str(e['account'])}\n")
        out.append(f"symbol_id = {e['symbol_id']}\n")
        out.append(f"name = {_toml_str(e['name'])}\n")
        if e.get("retired"):
            out.append(f"retired = {_toml_str(e['retired'])}\n")
    return "".join(out)


def _key(e: dict) -> tuple:
    return e["broker"], e["account"], e["symbol_id"]


class Ctl:
    """The actions. Paths, subprocess runner, clocks and sleep are injectable for tests (temp dirs, fakes)."""

    def __init__(self, env_dir: Path = ENV_DIR, app_env: Path = APP_ENV, token_accounts: Path = TOKEN_ACCOUNTS,
                 streams_local: Path = STREAMS_LOCAL, streams_repo: Path = STREAMS_REPO,
                 archive_root: Path = ARCHIVE_ROOT, backfill_refs=BACKFILL_REFS,
                 run: Callable = subprocess.run, now: Callable = time.time,
                 clock: Callable = time.monotonic, sleep: Callable = time.sleep,
                 group: Optional[str] = STREAMS_GROUP, lock_path=LOCK_PATH):
        self.env_dir, self.app_env, self.token_accounts = Path(env_dir), Path(app_env), Path(token_accounts)
        self.streams_local, self.streams_repo = Path(streams_local), Path(streams_repo)
        self.archive_root, self.backfill_refs = Path(archive_root), tuple(Path(p) for p in backfill_refs)
        self.run, self.now, self.clock, self.sleep, self.group = run, now, clock, sleep, group
        self.lock_path = lock_path

    # -- systemd --
    def _systemctl(self, *args) -> int:
        r = self.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT_S)
        return r.returncode

    def unit_state(self, instance: str) -> dict:
        st = dict(ActiveState="unknown", SubState="n/a", UnitFileState="n/a", NRestarts=0)
        try:
            r = self.run([SYSTEMCTL, "show", UNIT.format(instance),
                          "--property=ActiveState,SubState,UnitFileState,NRestarts"],
                         capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            return st
        for line in (r.stdout or "").splitlines():
            k, _, v = line.partition("=")
            if k in ("ActiveState", "SubState", "UnitFileState"):
                st[k] = v or "n/a"
            elif k == "NRestarts":
                st[k] = int(v) if v.isdigit() else 0
        return st

    def _enable(self, instance: str) -> None:
        if self._systemctl("enable", "--now", UNIT.format(instance)) != 0:
            raise Refused(f"failed: systemctl enable --now {UNIT.format(instance)}")

    def _disable(self, instance: str, now_flag: bool = True) -> int:
        return self._systemctl("disable", *(("--now",) if now_flag else ()), UNIT.format(instance))

    # -- files --
    def env_path(self, instance: str) -> Path:
        return self.env_dir / f"{instance}.env"

    def _backfill_ref(self, broker: str, account: str) -> bool:
        """The exact token <broker>-<account>[-XAUUSD], bounded by non-alphanumerics, in a backfill file."""
        rx = re.compile(r"(?<![A-Za-z0-9])" + re.escape(f"{broker}-{account}") + r"(?![A-Za-z0-9])")
        for p in self.backfill_refs:
            try:
                if rx.search(p.read_text()):
                    return True
            except OSError:
                continue
        return False

    def _read_env(self, instance: str) -> dict:
        try:
            return parse_env(_read_nofollow(self.env_path(instance)), LIST_KEYS)
        except OSError:
            return dict()

    def _is_backfill(self, instance: str) -> bool:
        """From the instance NAME (never the env content): an XAUUSD instance the daily backfill reads."""
        m = INSTANCE_RE.fullmatch(instance)
        return bool(m) and m.group(3) == BACKFILL_SYMBOL and self._backfill_ref(m.group(1), m.group(2))

    def _local(self) -> list:
        return load_entries(self.streams_local, strict=True)

    def _save_local(self, entries: list) -> None:
        _write_atomic(self.streams_local, render_entries(entries), 0o640, self.group)

    def _set_retired(self, broker: str, account: str, name: str, retired: Optional[str]) -> str:
        """Mark (date) or unmark (None) every stream of (broker, account, name); a repo-only entry is copied to the
        overlay first. Returns a short note."""
        local = self._local()
        have = {_key(e): e for e in local}

        def mine(e):
            return e["broker"] == broker and e["account"] == account and e["name"] == name
        for e in load_entries(self.streams_repo):
            if mine(e) and _key(e) not in have:
                have[_key(e)] = dict(e)
                local.append(have[_key(e)])
        hit = [e for e in local if mine(e)]
        if not hit:
            return "no streams entry"
        for e in hit:
            if retired:
                e["retired"] = retired
            else:
                e.pop("retired", None)
        self._save_local(local)
        return "streams entry retired" if retired else "streams entry active"

    def _upsert_stream(self, broker: str, account: str, name: str, sid: int) -> Optional[dict]:
        """Add or replace the overlay entry of (broker, account, sid) (no retired); returns the previous overlay
        entry (or None). Entries of other brokers or accounts with the same symbol id are left alone."""
        local = self._local()
        k = (broker, account, sid)
        prev = next((dict(e) for e in local if _key(e) == k), None)
        local = [e for e in local if _key(e) != k]
        local.append(dict(broker=broker, account=account, symbol_id=sid, name=name))
        self._save_local(local)
        return prev

    def _restore_stream(self, broker: str, account: str, sid: int, prev: Optional[dict]) -> None:
        local = [e for e in self._local() if _key(e) != (broker, account, sid)]
        if prev:
            local.append(prev)
        self._save_local(local)

    # -- credentials (never printed) --
    def _app_creds(self) -> tuple:
        try:
            # Same file and keys as admin_app/ctrader_oauth.load_app_creds (values may be quoted).
            env = parse_env(_read_nofollow(self.app_env), APP_ENV_KEYS)
        except OSError:
            raise Refused("refused: cannot read the app credentials file")
        cid, sec = env.get(APP_ENV_KEYS[0], ""), env.get(APP_ENV_KEYS[1], "")
        if not APP_VALUE_RE.fullmatch(cid) or not APP_VALUE_RE.fullmatch(sec):
            raise Refused("refused: app credentials missing or contain characters that are not allowed")
        return cid, sec

    def _check_token_file(self, account: str, host: str) -> None:
        try:
            data = json.loads(_read_nofollow(self.token_accounts / f"{account}.json", root=self.app_env.parent))
        except (OSError, ValueError):
            raise Refused(f"refused: no readable token file for account {account}")
        if not isinstance(data, dict) or str(data.get("account_id")) != account:
            raise Refused(f"refused: token file does not belong to account {account}")
        live = data.get("is_live")
        if not isinstance(live, bool) or live != (host == "live"):
            raise Refused(f"refused: account {account} is not a {host} account")

    # -- list --
    def list(self, args) -> str:
        rows = []
        for f in sorted(self.env_dir.glob("*.env")) if self.env_dir.is_dir() else ():
            inst = f.name[:-4]
            m = INSTANCE_RE.fullmatch(inst)
            if not m or not f.is_file():
                continue
            env = self._read_env(inst)
            st = self.unit_state(inst)
            rows.append(dict(instance=inst, account=env.get("ctidTraderAccountId") or m.group(2),
                             host=env.get("CTRADER_HOST"), broker=env.get("broker") or m.group(1),
                             symbol=env.get("symbols") or m.group(3), sink=env.get("SINK"),
                             active=st["ActiveState"] in ACTIVE_STATES, sub=st["SubState"],
                             enabled=st["UnitFileState"] == "enabled", backfill=self._is_backfill(inst)))
        return json.dumps(dict(collectors=rows), separators=(",", ":"))

    # -- create --
    def _env_text(self, instance: str, cid: str, sec: str, account: str, host: str, broker: str,
                  symbol: str) -> str:
        return (f"# written by collector-ctl {_stamp(self.now())}; ctrader-collector@{instance}\n"
                f"ctrader_client_id={cid}\nctrader_client_secret={sec}\n"
                f"ctidTraderAccountId={account}\nCTRADER_HOST={host}\nbroker={broker}\n"
                f"symbols={symbol}\nSINK=bus\n")

    def _poll(self, instances: list) -> dict:
        """instance -> final unit state, after up to POLL_S seconds (stops early only when EVERY unit is bad)."""
        deadline = self.clock() + POLL_S
        states: dict = dict()
        while True:
            for i in instances:
                states[i] = self.unit_state(i)
            bad = [i for i in instances if _is_bad(states[i])]
            if len(bad) == len(instances) or self.clock() >= deadline:
                return states
            self.sleep(POLL_STEP_S)

    def create(self, args) -> str:
        account, host, broker = args.account, args.host, args.broker
        self._check_token_file(account, host)
        cid, sec = self._app_creds()
        plan = [(f"{broker}-{account}-{n}", n, sid) for n, sid in args.symbols]
        for inst, _, _ in plan:
            if self.env_path(inst).exists() or self.env_path(inst).is_symlink():
                raise Refused(f"refused: {inst} already exists (use start)")
        existing = len(list(self.env_dir.glob("*.env"))) if self.env_dir.is_dir() else 0
        if existing + len(plan) > MAX_COLLECTORS:
            raise Refused(f"refused: at most {MAX_COLLECTORS} collectors ({existing} exist)")
        self._local()         # validate the overlay once, before anything is written
        done: list = []       # (instance, broker, account, sid, previous overlay entry)
        cur = None
        try:
            for inst, name, sid in plan:
                cur = inst
                _write_atomic(self.env_path(inst), self._env_text(inst, cid, sec, account, host, broker, name),
                              0o600)
                prev = self._upsert_stream(broker, account, name, sid)
                done.append((inst, broker, account, sid, prev))
                self._enable(inst)
        except (Refused, OSError, subprocess.SubprocessError) as exc:
            if cur is not None and cur not in [d[0] for d in done]:
                try:
                    self.env_path(cur).unlink(missing_ok=True)
                except OSError:
                    pass
            self._rollback(done)
            if isinstance(exc, Refused):
                raise
            raise Refused(f"failed: {type(exc).__name__} creating {cur}; all symbols rolled back")
        states = self._poll([d[0] for d in done])
        parts, failed = [], False
        for inst, brk, acct, sid, prev in done:
            st = states[inst]
            if _is_bad(st):
                failed = True
                self._rollback([(inst, brk, acct, sid, prev)])
                parts.append(f"rolled back {inst} ({_state_word(st)})")
            else:
                parts.append(f"created {inst} ({_state_word(st)})")
        outcome = "; ".join(parts)
        if failed:
            raise Refused("failed: " + outcome)
        return outcome

    def _rollback(self, done: list) -> None:
        for inst, brk, acct, sid, prev in done:
            try:
                self._disable(inst)
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                self.env_path(inst).unlink(missing_ok=True)
            except OSError:
                pass
            try:
                self._restore_stream(brk, acct, sid, prev)
            except (OSError, Refused):
                pass

    # -- stop / start / remove --
    def _need_env(self, instance: str) -> dict:
        if not self.env_path(instance).is_file():
            raise Refused(f"refused: {instance} has no env file")
        return self._read_env(instance)

    def _stream_ident(self, instance: str, env: dict) -> tuple:
        """(broker, account, symbol) of a collector: the env values (what the collector writes into ct_depth),
        else the instance name's. A broker that is not a valid slug falls back to the instance name's."""
        m = INSTANCE_RE.fullmatch(instance)
        b = env.get("broker") or ""
        return (b if BROKER_RE.fullmatch(b) else m.group(1), env.get("ctidTraderAccountId") or m.group(2),
                env.get("symbols") or m.group(3))

    def stop(self, args) -> str:
        inst = args.instance
        env = self._need_env(inst)
        self._local()         # the overlay must be valid before the unit changes
        if self._disable(inst) != 0:
            raise Refused(f"failed: systemctl disable --now {UNIT.format(inst)}")
        note = self._set_retired(*self._stream_ident(inst, env), _stamp(self.now(), "%Y-%m-%d"))
        return f"stopped {inst} ({note})"

    def start(self, args) -> str:
        inst = args.instance
        env = self._need_env(inst)
        self._local()
        note = self._set_retired(*self._stream_ident(inst, env), None)
        self._enable(inst)
        st = self._poll([inst])[inst]
        return f"started {inst} ({_state_word(st)}; {note})"

    def remove(self, args) -> str:
        inst = args.instance
        env = self._need_env(inst)
        st = self.unit_state(inst)
        if st["ActiveState"] not in ("inactive", "failed"):
            raise Refused(f"refused: {inst} is {st['ActiveState']}: stop it first")
        if self._is_backfill(inst):
            raise Refused(f"refused: the tick backfill reads {inst}.env")
        self._local()
        dest = self.archive_root / f"collector-{inst}-{_stamp(self.now(), '%Y%m%dT%H%M%SZ')}"
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(dest, 0o700)
        note = self._set_retired(*self._stream_ident(inst, env), _stamp(self.now(), "%Y-%m-%d"))
        self._disable(inst, now_flag=False)
        shutil.move(str(self.env_path(inst)), str(dest / f"{inst}.env"))
        return f"removed {inst}: env archived in {dest} ({note})"

    def _locked(self, fn, args):
        if args.action == "list":
            return fn(args)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return fn(args)
        finally:
            os.close(fd)

    def do(self, args) -> tuple:
        try:
            return 0, self._locked(getattr(self, args.action), args)
        except Refused as exc:
            msg = str(exc)
            return 1, msg if msg.startswith(("refused", "failed")) else "refused: " + msg
        except subprocess.TimeoutExpired:
            return 1, "failed: systemctl did not answer in time"
        except OSError as exc:
            return 1, f"failed: {type(exc).__name__}"
        except Exception as exc:    # last resort: only the type name leaves this process
            return 1, f"failed: {type(exc).__name__}"


def _is_bad(st: dict) -> bool:
    return st.get("ActiveState") == "failed" or st.get("SubState") == "auto-restart" \
        or st.get("NRestarts", 0) > 0


def _state_word(st: dict) -> str:
    return f"{st.get('ActiveState', 'unknown')}/{st.get('SubState', 'n/a')}"


def log_outcome(action: str, args: list, outcome: str, path: Path = LOG_PATH, now: Callable = time.time) -> None:
    line = (f"{_stamp(now())} action={action} args={' '.join(args)} "
            f"outcome={' '.join(outcome.split())}\n")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        with os.fdopen(fd, "a") as f:
            f.write(line)
    except OSError:
        pass


def _log_args(args: argparse.Namespace) -> list:
    if args.action == "create":
        return [args.account, args.host, args.broker, *(f"{n}:{i}" for n, i in args.symbols)]
    return [args.instance] if hasattr(args, "instance") else []


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if os.geteuid() != 0:
        print("refused: run via sudo (root only)")
        return 1
    code, outcome = Ctl().do(args)
    if args.action != "list":
        log_outcome(args.action, _log_args(args), outcome)
    else:
        log_outcome("list", [], "ok" if code == 0 else outcome)
    print(" ".join(outcome.split()))
    return code


if __name__ == "__main__":
    sys.exit(main())

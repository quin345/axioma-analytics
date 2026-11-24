#!/usr/bin/python3 -I
"""binance_collector_ctl: the admin app's narrow root helper for the Binance collectors (run ONLY via sudo).

    binance_collector_ctl list
    binance_collector_ctl create <SYMBOL>
    binance_collector_ctl stop|start|remove <SYMBOL>

SYMBOL is a Binance USD-M futures symbol: [A-Z0-9]{1,16} followed by USDT or USDC (5-20 characters, e.g.
SOLUSDT, 1000PEPEUSDT). The admin app checks that it is a TRADING perpetual on Binance before it calls this
helper; this helper does no network access at all.

Every collector is the template unit binance-collector@<SYMBOL>.service (/etc/systemd/system/binance-collector@
.service sets BINANCE_SYMBOLS=%i and reads EnvironmentFile=-/etc/binance-collector/%i.env). No path is ever taken
from the caller: the symbol is validated and only ever used as <SYMBOL>.env, binance-collector@<SYMBOL>.service
and binance-collector@<SYMBOL>.service.d. Prints ONE line (list: one JSON line); exit 0 = done, 1 = refused or
failed, 2 = usage. Every action (list only when it fails) is logged to /var/log/axioma/binance-collector-ctl.log
(time, action, args, outcome). There are no secrets in these env files.

- list: the union of ENV_DIR/<SYMBOL>.env (regular files), the loaded binance-collector@ units and the enabled
  ones in multi-user.target.wants, each with its systemctl show state; one JSON line.
- create: refused when the env file exists (use start), when the unit is already running, without the unit
  template, or above MAX_COLLECTORS. Writes the env file from FIXED content (ENV_TEXT: QUESTDB_HTTP, SINK=bus;
  O_CREAT|O_EXCL|O_NOFOLLOW through a dir fd of ENV_DIR, root 0644), enable --now, then polls the unit for 15 s.
  A unit that fails, is in auto-restart or has restarted (or an enable error / systemctl timeout) is rolled back:
  disable --now and the env file removed. No CPU drop-in is written (busy symbols: see docs/OPERATIONS.md).
- stop: disable --now (the env file and any drop-in are kept, so start brings it back).
- start: needs the env file; refused while running; enable --now, poll; a unit that comes up bad is stopped
  again (disable --now) and reported as failed.
- remove: refused unless the unit is inactive or failed; disables it, moves the env file and the drop-in dir
  binance-collector@<SYMBOL>.service.d into /root/axioma-archive/binance-collector-<SYMBOL>-<UTC>/ (0700),
  daemon-reload when a drop-in moved, reset-failed.
- ENV_DIR must be a real directory (not a symlink) owned by root and not world-writable; an env file or drop-in
  that is a symlink is refused, never followed.
- Every action except list runs under an exclusive flock on LOCK_PATH.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

ENV_DIR = Path("/etc/binance-collector")
UNIT_DIR = Path("/etc/systemd/system")
WANTS_DIR = UNIT_DIR / "multi-user.target.wants"
TEMPLATE = "binance-collector@.service"
ARCHIVE_ROOT = Path("/root/axioma-archive")
LOG_PATH = Path("/var/log/axioma/binance-collector-ctl.log")
LOCK_PATH = "/run/binance-collector-ctl.lock"
SYSTEMCTL = "/usr/bin/systemctl"
UNIT = "binance-collector@{}.service"
UNIT_PREFIX = "binance-collector@"

ACTIONS = ("list", "create", "stop", "start", "remove")
SYMBOL_RE = re.compile(r"[A-Z0-9]{1,16}(?:USDT|USDC)")
UNIT_RE = re.compile(r"binance-collector@([A-Z0-9]{1,16}(?:USDT|USDC))\.service")
ENV_RE = re.compile(r"([A-Z0-9]{1,16}(?:USDT|USDC))\.env")
ENV_TEXT = "QUESTDB_HTTP=http://127.0.0.1:9000\nSINK=bus\n"
ENV_MODE = 0o644
MAX_COLLECTORS = 12
ACTIVE_STATES = ("active", "activating", "reloading", "deactivating")
POLL_S = 15
POLL_STEP_S = 1
SYSTEMCTL_TIMEOUT_S = 20


class Refused(Exception):
    """The action is not done; the message is the outcome line."""


# ---- arguments: a fixed argv, never a path ----

def _symbol(text: str) -> str:
    if not SYMBOL_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("not a valid Binance USD-M symbol (e.g. SOLUSDT)")
    return text


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="binance_collector_ctl", allow_abbrev=False,
                                description="admin helper for the Binance collectors (run via sudo)")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    for a in ("create", "stop", "start", "remove"):
        s = sub.add_parser(a)
        s.add_argument("symbol", type=_symbol)
    return p


def parse_args(argv) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def _stamp(now: float, fmt: str = "%Y-%m-%dT%H:%M:%SZ") -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime(fmt)


def _is_bad(st: dict) -> bool:
    return st.get("ActiveState") == "failed" or st.get("SubState") == "auto-restart" \
        or st.get("NRestarts", 0) > 0


def _state_word(st: dict) -> str:
    return f"{st.get('ActiveState', 'unknown')}/{st.get('SubState', 'n/a')}"


class Ctl:
    """The actions. Paths, subprocess runner, clocks, sleep and the required owner of ENV_DIR are injectable
    for tests (temp dirs, fakes)."""

    def __init__(self, env_dir: Path = ENV_DIR, unit_dir: Path = UNIT_DIR, wants_dir: Path = WANTS_DIR,
                 archive_root: Path = ARCHIVE_ROOT, run: Callable = subprocess.run, now: Callable = time.time,
                 clock: Callable = time.monotonic, sleep: Callable = time.sleep, owner_uid: int = 0,
                 lock_path=LOCK_PATH):
        self.env_dir, self.unit_dir, self.wants_dir = Path(env_dir), Path(unit_dir), Path(wants_dir)
        self.archive_root = Path(archive_root)
        self.run, self.now, self.clock, self.sleep = run, now, clock, sleep
        self.owner_uid, self.lock_path = owner_uid, lock_path

    # -- systemd --
    def _systemctl(self, *args):
        return self.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT_S)

    def unit_state(self, symbol: str) -> dict:
        st = dict(ActiveState="unknown", SubState="n/a", UnitFileState="n/a", NRestarts=0)
        try:
            r = self._systemctl("show", UNIT.format(symbol),
                                "--property=ActiveState,SubState,UnitFileState,NRestarts")
        except (OSError, subprocess.SubprocessError):
            return st
        for line in (r.stdout or "").splitlines():
            k, _, v = line.partition("=")
            if k in ("ActiveState", "SubState", "UnitFileState"):
                st[k] = v or "n/a"
            elif k == "NRestarts":
                st[k] = int(v) if v.isdigit() else 0
        return st

    def _enable(self, symbol: str) -> None:
        if self._systemctl("enable", "--now", UNIT.format(symbol)).returncode != 0:
            raise Refused(f"failed: systemctl enable --now {UNIT.format(symbol)}")

    def _disable(self, symbol: str, now_flag: bool = True) -> int:
        return self._systemctl("disable", *(("--now",) if now_flag else ()), UNIT.format(symbol)).returncode

    def _poll(self, symbol: str) -> dict:
        """The final unit state after up to POLL_S seconds (stops early when the unit is bad)."""
        deadline = self.clock() + POLL_S
        while True:
            st = self.unit_state(symbol)
            if _is_bad(st) or self.clock() >= deadline:
                return st
            self.sleep(POLL_STEP_S)

    def _loaded_units(self) -> set:
        """Symbols of the loaded binance-collector@ units (list-units --all) and of the enabled ones."""
        out: set = set()
        try:
            r = self._systemctl("list-units", "--all", "--plain", "--no-legend", "--no-pager", "--full",
                                "--type=service", UNIT_PREFIX + "*")
            for line in (r.stdout or "").splitlines():
                tok = line.split()
                m = UNIT_RE.fullmatch(tok[0]) if tok else None
                if m:
                    out.add(m.group(1))
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            for n in os.listdir(self.wants_dir):
                m = UNIT_RE.fullmatch(n)
                if m:
                    out.add(m.group(1))
        except OSError:
            pass
        return out

    # -- files (ENV_DIR through a dir fd; never a symlink) --
    def _env_dir_fd(self) -> int:
        try:
            fd = os.open(self.env_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise Refused(f"refused: {self.env_dir} is missing or not a directory")
        st = os.fstat(fd)
        if st.st_uid != self.owner_uid or st.st_mode & stat.S_IWOTH:
            os.close(fd)
            raise Refused(f"refused: {self.env_dir} must be owned by root and not world-writable")
        return fd

    @staticmethod
    def _lstat_at(dfd: int, name: str):
        try:
            return os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def _env_kind(self, symbol: str) -> Optional[str]:
        """None (no env file), "file" (a regular file) or "other" (a symlink or anything else: refused)."""
        dfd = self._env_dir_fd()
        try:
            st = self._lstat_at(dfd, f"{symbol}.env")
        finally:
            os.close(dfd)
        if st is None:
            return None
        return "file" if stat.S_ISREG(st.st_mode) else "other"

    def _env_symbols(self) -> set:
        dfd = self._env_dir_fd()
        try:
            out = set()
            for n in os.listdir(dfd):
                m = ENV_RE.fullmatch(n)
                st = self._lstat_at(dfd, n) if m else None
                if st is not None and stat.S_ISREG(st.st_mode):
                    out.add(m.group(1))
            return out
        finally:
            os.close(dfd)

    def _write_env(self, symbol: str) -> None:
        """Fixed content, O_EXCL (never replaces or follows an existing name), fsync, root 0644."""
        dfd = self._env_dir_fd()
        try:
            fd = os.open(f"{symbol}.env", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, ENV_MODE,
                         dir_fd=dfd)
            try:
                os.fchmod(fd, ENV_MODE)
                os.write(fd, (f"# written by binance-collector-ctl {_stamp(self.now())} (no secrets)\n"
                              + ENV_TEXT).encode())
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(dfd)

    def _unlink_env(self, symbol: str) -> None:
        dfd = self._env_dir_fd()
        try:
            os.unlink(f"{symbol}.env", dir_fd=dfd)
        except FileNotFoundError:
            pass
        finally:
            os.close(dfd)

    def dropin_path(self, symbol: str) -> Path:
        return self.unit_dir / f"{UNIT.format(symbol)}.d"

    def _dropin_kind(self, symbol: str) -> Optional[str]:
        try:
            st = os.lstat(self.dropin_path(symbol))
        except FileNotFoundError:
            return None
        return "dir" if stat.S_ISDIR(st.st_mode) else "other"

    def _known(self) -> set:
        return self._env_symbols() | self._loaded_units()

    # -- list --
    def list(self, args) -> str:
        env = self._env_symbols()
        rows = []
        for sym in sorted(env | self._loaded_units()):
            st = self.unit_state(sym)
            rows.append(dict(symbol=sym, unit=UNIT.format(sym), env=sym in env,
                             dropin=self._dropin_kind(sym) == "dir", active=st["ActiveState"] in ACTIVE_STATES,
                             state=st["ActiveState"], sub=st["SubState"], enabled=st["UnitFileState"] == "enabled",
                             unit_file=st["UnitFileState"], restarts=st["NRestarts"]))
        return json.dumps(dict(collectors=rows), separators=(",", ":"))

    # -- create --
    def _check_template(self) -> None:
        if not (self.unit_dir / TEMPLATE).is_file():
            raise Refused(f"refused: the unit template {TEMPLATE} is not installed")

    def _rollback(self, symbol: str) -> None:
        try:
            self._disable(symbol)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            self._unlink_env(symbol)
        except (OSError, Refused):
            pass

    def create(self, args) -> str:
        sym = args.symbol
        self._check_template()
        kind = self._env_kind(sym)
        if kind == "other":
            raise Refused(f"refused: {sym}.env is not a regular file; fix it by hand")
        if kind == "file":
            raise Refused(f"refused: {sym} already exists (use start)")
        st = self.unit_state(sym)
        if st["ActiveState"] in ACTIVE_STATES:
            raise Refused(f"refused: {UNIT.format(sym)} is already {st['ActiveState']}")
        known = self._known()
        if len(known | {sym}) > MAX_COLLECTORS:
            raise Refused(f"refused: at most {MAX_COLLECTORS} Binance collectors ({len(known)} exist)")
        try:
            self._write_env(sym)
        except FileExistsError:
            raise Refused(f"refused: {sym} already exists (use start)")
        try:
            self._enable(sym)
        except (Refused, OSError, subprocess.SubprocessError) as exc:
            self._rollback(sym)
            if isinstance(exc, Refused):
                raise Refused(f"{exc}; rolled back")
            raise Refused(f"failed: {type(exc).__name__} creating {sym}; rolled back")
        st = self._poll(sym)
        if _is_bad(st):
            self._rollback(sym)
            raise Refused(f"failed: rolled back {sym} ({_state_word(st)}, {st.get('NRestarts', 0)} restarts)")
        return f"created {sym} ({_state_word(st)})"

    # -- stop / start / remove --
    def stop(self, args) -> str:
        sym = args.symbol
        st = self.unit_state(sym)
        if self._env_kind(sym) is None and st["ActiveState"] not in ACTIVE_STATES \
                and st["UnitFileState"] != "enabled":
            raise Refused(f"refused: no Binance collector {sym}")
        if self._disable(sym) != 0:
            raise Refused(f"failed: systemctl disable --now {UNIT.format(sym)}")
        return f"stopped {sym} (env kept: start brings it back)"

    def start(self, args) -> str:
        sym = args.symbol
        kind = self._env_kind(sym)
        if kind is None:
            raise Refused(f"refused: {sym} has no env file (use create)")
        if kind != "file":
            raise Refused(f"refused: {sym}.env is not a regular file; fix it by hand")
        self._check_template()
        st = self.unit_state(sym)
        if st["ActiveState"] in ACTIVE_STATES:
            raise Refused(f"refused: {UNIT.format(sym)} is already {st['ActiveState']}")
        self._enable(sym)
        st = self._poll(sym)
        if _is_bad(st):
            try:
                self._disable(sym)
            except (OSError, subprocess.SubprocessError):
                pass
            raise Refused(f"failed: {sym} did not come up ({_state_word(st)}, {st.get('NRestarts', 0)} restarts); "
                          f"stopped again")
        return f"started {sym} ({_state_word(st)})"

    def remove(self, args) -> str:
        sym = args.symbol
        env, dropin = self._env_kind(sym), self._dropin_kind(sym)
        if env == "other" or dropin == "other":
            raise Refused(f"refused: the env file or drop-in of {sym} is not a regular file/dir; fix it by hand")
        if env is None and dropin is None:
            raise Refused(f"refused: {sym} has no env file or drop-in to remove")
        st = self.unit_state(sym)
        if st["ActiveState"] not in ("inactive", "failed"):
            raise Refused(f"refused: {sym} is {st['ActiveState']}: stop it first")
        if self.archive_root.is_symlink():
            raise Refused("refused: the archive root is a symlink")
        dest = self.archive_root / f"binance-collector-{sym}-{_stamp(self.now(), '%Y%m%dT%H%M%SZ')}"
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(dest, 0o700)
        self._disable(sym, now_flag=False)
        moved = []
        if env == "file":
            shutil.move(str(self.env_dir / f"{sym}.env"), str(dest / f"{sym}.env"))
            moved.append("env")
        if dropin == "dir":
            shutil.move(str(self.dropin_path(sym)), str(dest / self.dropin_path(sym).name))
            moved.append("drop-in")
            self._systemctl("daemon-reload")
        self._systemctl("reset-failed", UNIT.format(sym))
        return f"removed {sym}: {' and '.join(moved)} archived in {dest}"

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


def log_outcome(action: str, args: list, outcome: str, path: Path = LOG_PATH, now: Callable = time.time) -> None:
    line = (f"{_stamp(now())} action={action} args={' '.join(args)} "
            f"outcome={' '.join(outcome.split())}\n")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o640)
        with os.fdopen(fd, "a") as f:
            f.write(line)
    except OSError:
        pass


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if os.geteuid() != 0:
        print("refused: run via sudo (root only)")
        return 1
    code, outcome = Ctl().do(args)
    if args.action != "list":
        log_outcome(args.action, [args.symbol], outcome)
    elif code != 0:          # a successful list is not logged: the collectors page asks every 60 s
        log_outcome("list", [], outcome)
    print(" ".join(outcome.split()))
    return code


if __name__ == "__main__":
    sys.exit(main())

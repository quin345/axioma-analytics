#!/usr/bin/python3 -I
"""autotrade_ctl: the admin app's narrow root helper for the autotrade instances (run ONLY via sudo).

    autotrade_ctl <action> <instance-name> [--close-positions | --cancel-pending | --leave-orders]
    action: pause | resume | start | stop | flatten | delete-check | delete | deploy

The instance name must equal the [instance] name of one ctrader_autotrade/config*.toml (exact match); the
config path, state dir, log dir and unit are resolved from that match. No path is ever taken from the caller.
Prints ONE outcome line; exit 0 = done, 1 = refused or failed, 2 = usage. Every action is logged to
/var/log/axioma/autotrade-ctl.log (time, action, instance, outcome only). Nothing here prints a secret: the
bot's own output (account, balance) is never relayed.

Semantics (checked against autotrade/runner.py, control.py and __main__.py):

- pause / resume: write / remove state/PAUSE (no new entries; open positions still exit on schedule).
- start: systemctl start of a stopped unit. Already running: nothing done. Refused without an installed unit, while
  another process holds the instance lock, and while state/KILL exists (a bot with KILL exits at once; the
  operator removes KILL first, this helper never does). PAUSE is kept: a paused bot starts paused.
- stop [--leave-orders]  (default): stop the unit; the bot sends nothing to the broker (STOP_MODE=leave).
  stop --cancel-pending: the bot cancels its own resting orders on the way down, positions stay (cancel).
  stop --close-positions: the bot cancels its resting orders and closes its positions (close = its flatten).
  A stop mode needs a running process that has the stop-mode code (state/CONTROL.json pid == MainPID). An
  older process always cancels its resting orders and, with close_on_shutdown = true, closes its positions
  on SIGTERM: then only the mode equal to that default is allowed, the others are refused.
- flatten: close own positions and cancel own pending orders. Running: stop with STOP_MODE=close (the bot
  flattens in-process, as KILL does, but without leaving a KILL file) and start the unit again. Stopped:
  "autotrade --config <cfg> flatten" (connects, cancels own resting orders, closes own positions).
- delete-check / delete: refused while the unit runs (stop it first), while another process
  holds the instance lock, when the broker shows own positions or pending orders ("autotrade open-count",
  read-only) or when that count cannot be obtained. The journal's last state per symbol is reported too;
  when it disagrees with the broker (a position closed by its server-side stop while the bot was down) the
  broker decides. delete then disables the unit and moves the unit file, config, state dir and log dir into
  /root/axioma-archive/<name>-<UTC timestamp>/ (0700 root) and reloads systemd. Nothing is destroyed.
  The DEFAULT instance (ax5m, config.toml, unit ctrader-autotrade.service) is deletable too: its state/ and
  logs/ dirs also hold the other instances' dirs (state/<name>/, logs/<name>/), so only its own config.toml,
  its unit and the TOP-LEVEL REGULAR FILES of state/ and logs/ (autotrade.db, -wal, -shm, CONTROL.json,
  INSTANCE.json, instance.lock, kill_*.json, ...) are archived; subdirectories and symlinks stay. The same
  preconditions apply. ax5m and its pre-instance label axq-poc4h-v1 stay reserved names (RESERVED_NAMES: the
  deploy page and the helper's deploy refuse them), and the "autotrade" CLI without --config then reports
  "config.toml not found; pass --config".
- deploy <name>: installs a NEW instance staged by the admin deploy page. Reads ONLY
  ctrader_autotrade/staging/<name>.toml (the name is the only input; no symlink, regular file, at most 64 KiB),
  checks its structure (check_staged: [instance] name = <name>, state/<name> and logs/<name>, demo host, an
  [execution] account, [strategy] keys from the known list, no other path or URL), refuses when config.<name>.toml, the unit
  ctrader-autotrade-<name>.service, an instance of that name or its state/log dir already exists, validates the
  exact bytes with the bot's loader ("autotrade --config <copy> check", connects to nothing), writes
  config.<name>.toml and the unit from deploy/ctrader-autotrade-template.service, daemon-reload, then
  "autotrade --config config.<name>.toml probe --require-symbols" (read-only broker check: every symbol resolves
  on the execution account). A failed probe rolls back (config and unit removed, daemon-reload). Then
  enable --now. The staged file is removed after a successful deploy.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

CT_DIR = Path("/root/axioma-analytics/ctrader_autotrade")
UNIT_DIR = Path("/etc/systemd/system")
ARCHIVE_ROOT = Path("/root/axioma-archive")
LOG_PATH = Path("/var/log/axioma/autotrade-ctl.log")
SYSTEMCTL = "/usr/bin/systemctl"
STREAMS_LOCAL = Path("/etc/axioma/ctrader_streams.local.toml")   # = ops/deploy_catalog.py STREAMS_LOCAL (overlay)

ACTIONS = ("pause", "resume", "start", "stop", "flatten", "delete-check", "delete", "deploy")
DEPLOY_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]+$")   # with DEPLOY_NAME_LEN: = ops/deploy_catalog.py DEPLOY_NAME_RE
DEPLOY_NAME_LEN = (3, 16)                               # 16 = the bot's [instance] name limit
# [strategy] keys a deploy may write: = ops/deploy_catalog.py SECTION_KEYS["strategy"] (the role keys of
# docs/STRATEGY_ARTIFACTS.md "Bot keys" included; the bot's loader checks their values)
STRATEGY_KEYS = frozenset(("entry_z", "vol_shrink_z", "confirm_range", "exec", "limit_ttl_s", "rollover_same_side",
                           "exit_mode", "stop_k", "grace_s", "warmup_hours", "direction", "confirm", "confirm_mode",
                           "zwindow_bars", "hold_bars", "journal", "size", "filter", "filter_z", "stop_sigma"))
STAGING_SUBDIR = "staging"
STAGING_MAX_BYTES = 65536
TEMPLATE_UNIT = "ctrader-autotrade-template.service"    # in <repo>/deploy/
DEMO_HOST, DEMO_PORT, QDB_URL = "demo.ctraderapi.com", 5035, "http://127.0.0.1:9000"
CHECK_TIMEOUT_S = 20
PROBE_TIMEOUT_S = 65         # the bot's probe gives up after 60 s; the admin app waits 85 s for a deploy
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,16}$")          # = autotrade/config.py _NAME_RE
UNIT_RE = re.compile(r"^ctrader-autotrade(-[A-Za-z0-9_.-]+)?\.service$")
DEFAULT_INSTANCE = "ax5m"
# names no deploy may take, also after the default instance is deleted (config.toml gone): its old positions and
# history (archive, broker, trade_warehouse) must never be confused with a new instance. = ops/deploy_catalog.py
# RESERVED_NAMES
RESERVED_NAMES = frozenset(("ax5m", "axq-poc4h-v1"))
ACTIVE_STATES = ("active", "activating", "reloading", "deactivating")
STOP_TIMEOUT_S = 50          # unit TimeoutStopSec is 45; the admin app waits 60 s for this helper
START_TIMEOUT_S = 20
FLATTEN_TIMEOUT_S = 55
OPEN_COUNT_TIMEOUT_S = 35    # autotrade open-count gives up after 30 s
SYSTEMCTL_TIMEOUT_S = 20

# journal transitions (autotrade/execution.py State): the last state per symbol of the latest DEMO runs
OPEN_STATES = ("OPEN", "PARTIAL", "EXIT_PENDING", "RECONCILING")
PENDING_STATES = ("PENDING_NEW", "WORKING", "PARTIAL", "CANCEL_PENDING")


class Refused(Exception):
    """The action is not done; the message is the outcome line."""


@dataclass
class Instance:
    name: str
    config: Path
    state_dir: Path
    log_dir: Path
    close_on_shutdown: bool = True
    unit: Optional[str] = None
    unit_path: Optional[Path] = None
    meta: dict = field(default_factory=dict)      # timeframe, symbols, source, host: display only, no secrets

    @property
    def is_default(self) -> bool:
        return self.name == DEFAULT_INSTANCE or self.config.name == "config.toml"


# ---- arguments: a fixed argv, never a path ----

def _instance_name(text: str) -> str:
    if not NAME_RE.match(text) or text in (".", ".."):
        raise argparse.ArgumentTypeError("not an instance name")
    return text


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autotrade_ctl", allow_abbrev=False,
                                description="admin helper for the autotrade instances (run via sudo)")
    p.add_argument("action", choices=ACTIONS)
    p.add_argument("name", type=_instance_name, help="[instance] name of one config*.toml")
    orders = p.add_mutually_exclusive_group()
    orders.add_argument("--close-positions", dest="orders", action="store_const", const="close",
                        help="stop: cancel own pending orders and close own positions (the bot's flatten)")
    orders.add_argument("--cancel-pending", dest="orders", action="store_const", const="cancel",
                        help="stop: cancel own pending orders, leave positions open")
    orders.add_argument("--leave-orders", dest="orders", action="store_const", const="leave",
                        help="stop: send nothing to the broker (default)")
    return p


def parse_args(argv) -> argparse.Namespace:
    p = build_parser()
    args = p.parse_args(argv)
    if args.orders is not None and args.action != "stop":
        p.error("--close-positions / --cancel-pending / --leave-orders go with stop only")
    if args.action == "stop" and args.orders is None:
        args.orders = "leave"
    return args


# ---- discovery: config*.toml -> instances, unit files -> units ----

def _inside(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
    except ValueError:
        return False
    return child != parent


def _flat(data: dict) -> dict:
    """The bot's one-level flattening (config._flatten) for the keys read here."""
    out: dict = dict()
    for k, v in data.items():
        if isinstance(v, dict) and k not in ("kill", "data", "instance", "aliases", "signal", "execution"):
            out.update(v)
        elif not isinstance(v, dict):
            out[k] = v
    return out


def stream_brokers(ct_dir: Path, local: Path = None) -> dict:
    """(account str, symbol_id int) -> broker label from the collected-stream table (deploy/ctrader_streams.toml
    plus the host overlay), which is keyed by (broker, account, symbol_id) as deploy_catalog.load_streams reads it.
    Self-contained (this helper runs root-side with -I and cannot import deploy_catalog). The bot's [signal] has
    no broker, so a pair collected under two brokers is ambiguous and a legacy entry without a broker names
    nothing: both give no entry here (shown as "?", never a guessed broker). Read-only; unreadable = none."""
    seen: dict = dict()
    for f in (Path(ct_dir).parent / "deploy" / "ctrader_streams.toml", STREAMS_LOCAL if local is None else local):
        try:
            data = tomllib.loads(Path(f).read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        for e in data.get("stream") or ():
            if isinstance(e, dict) and isinstance(e.get("broker"), str) and e["broker"] \
                    and isinstance(e.get("symbol_id"), int) and not isinstance(e.get("symbol_id"), bool):
                seen.setdefault((str(e.get("account", "")), e["symbol_id"]), set()).add(e["broker"])
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def _signal_label(sym: str, spec, brokers: dict) -> str:
    """<broker/venue>-<traded symbol>; "?-<symbol> (account A id S)" when no stream row names the broker."""
    spec = spec if isinstance(spec, dict) else dict()
    if spec.get("venue") == "binance":
        return f"binance-{spec.get('symbol', sym)}"
    acct, sid = str(spec.get("account", "")), spec.get("symbol_id")
    broker = brokers.get((acct, sid))
    return f"{broker}-{sym}" if broker else f"?-{sym} (account {acct} id {sid})"


def _meta(data: dict, flat: dict, brokers: dict = None) -> dict:
    inst, dat = data.get("instance") or dict(), data.get("data") or dict()
    source = dat.get("source", "kql")
    bn = dat.get("binance_symbols")
    if isinstance(bn, dict) and bn:
        source = f"{source} (" + ", ".join(f"{k}<-{v}" for k, v in sorted(bn.items())) + ")"
    elif isinstance(data.get("signal"), dict):
        source = ", ".join(_signal_label(k, v, brokers or dict()) for k, v in sorted(data["signal"].items()))
    syms = flat.get("symbols")
    ex = data.get("execution") if isinstance(data.get("execution"), dict) else dict()
    acct = ex.get("account")
    return dict(timeframe=str(inst.get("timeframe", "5m")),
                symbols=[str(s) for s in syms] if isinstance(syms, list) else [],
                source=str(source), host=str(flat.get("host", "demo.ctraderapi.com")),
                account=str(acct) if isinstance(acct, (str, int)) and str(acct).isdigit() else None)


def unit_configs(unit_dir: Path, ct_dir: Path) -> dict:
    """resolved config path -> (unit name, unit file) from the ExecStart --config of ctrader-autotrade*.service."""
    out: dict = dict()
    if not unit_dir.is_dir():
        return out
    for f in sorted(unit_dir.iterdir()):
        if not UNIT_RE.match(f.name) or not f.is_file():
            continue
        try:
            text = f.read_text()
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("ExecStart="):
                continue
            toks = line.split("=", 1)[1].split()
            cfg = None
            for i, t in enumerate(toks):
                if t == "--config" and i + 1 < len(toks):
                    cfg = toks[i + 1]
                elif t.startswith("--config="):
                    cfg = t.split("=", 1)[1]
            if cfg is None:
                cfg = "config.toml"                    # the bot's default config
            p = Path(cfg)
            p = (p if p.is_absolute() else ct_dir / p).resolve()
            out.setdefault(p, (f.name, f))
    return out


def discover(ct_dir: Path = CT_DIR, unit_dir: Path = UNIT_DIR, brokers: dict = None) -> dict:
    """name -> Instance. A name defined by two configs is ambiguous and dropped (every action refuses it)."""
    found: dict = dict()
    dup: set = set()
    units = unit_configs(unit_dir, ct_dir)
    if brokers is None:
        brokers = stream_brokers(ct_dir)
    ct_dir = ct_dir.resolve()
    for cfg in sorted(ct_dir.glob("config*.toml")):
        if cfg.is_symlink() or not cfg.is_file():
            continue
        try:
            data = tomllib.loads(cfg.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue
        flat = _flat(data)
        name = (data.get("instance") or dict()).get("name", DEFAULT_INSTANCE)
        if not isinstance(name, str) or not NAME_RE.match(name):
            continue
        sd, ld = Path(str(flat.get("state_dir", "state"))), Path(str(flat.get("log_dir", "logs")))
        sd = (sd if sd.is_absolute() else ct_dir / sd).resolve()
        ld = (ld if ld.is_absolute() else ct_dir / ld).resolve()
        unit, upath = units.get(cfg.resolve(), (None, None))
        inst = Instance(name, cfg.resolve(), sd, ld, bool(flat.get("close_on_shutdown", True)), unit, upath,
                        _meta(data, flat, brokers))
        if name in found:
            dup.add(name)
        found[name] = inst
    for n in dup:
        found.pop(n, None)
    return found


def resolve(name: str, ct_dir: Path = CT_DIR, unit_dir: Path = UNIT_DIR) -> Instance:
    inst = discover(ct_dir, unit_dir).get(name)
    if inst is None:
        raise Refused(f"unknown instance {name!r} (no single config*.toml has this [instance] name)")
    return inst


# ---- read-only state: journal, control files, unit ----

def _open_journal_ro(db: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return conn
    except sqlite3.Error:
        # a WAL journal of a stopped bot (no -wal left) in a dir this user cannot write: read the file as is
        if Path(f"{db}-wal").exists():
            raise
        conn = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        return conn


def journal_counts(state_dir: Path) -> dict:
    """The bot's own view from its journal (read-only): per symbol, the last state-machine transition of a DEMO
    run. open_positions = symbols whose last state holds a position, pending_orders = symbols with an entry
    order in flight or resting. Trades rows are written only when a position closes, so they cannot show
    open trades. ok False when there is no readable journal (counts None)."""
    db = Path(state_dir) / "autotrade.db"
    res = dict(ok=False, open_positions=None, pending_orders=None, account_id=None, is_live=None,
               last_run_ms=None, error=None)
    if not db.is_file():
        res["error"] = "no journal"
        return res
    try:
        conn = _open_journal_ro(db)
    except sqlite3.Error as exc:
        res["error"] = type(exc).__name__
        return res
    try:
        rows = conn.execute(
            "SELECT t.symbol_id, t.to_state FROM transitions t JOIN ("
            " SELECT x.symbol_id, MAX(x.id) AS m FROM transitions x JOIN runs r ON r.run_id = x.run_id"
            " WHERE r.mode = 'DEMO' GROUP BY x.symbol_id) last ON last.m = t.id").fetchall()
        run = conn.execute("SELECT account_id, is_live, started_ms FROM runs WHERE mode = 'DEMO' "
                           "ORDER BY run_id DESC LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        res["error"] = type(exc).__name__
        return res
    finally:
        conn.close()
    res.update(ok=True, open_positions=sum(1 for _, s in rows if s in OPEN_STATES),
               pending_orders=sum(1 for _, s in rows if s in PENDING_STATES))
    if run is not None:
        res.update(account_id=run[0], is_live=None if run[1] is None else bool(run[1]), last_run_ms=run[2])
    return res


def unit_status(unit: Optional[str], run: Callable = subprocess.run) -> dict:
    """systemctl show (read-only). Without a unit file: installed False."""
    st = dict(installed=bool(unit), ActiveState="n/a", SubState="n/a", UnitFileState="n/a", MainPID=0)
    if not unit:
        return st
    try:
        r = run([SYSTEMCTL, "show", unit, "--property=ActiveState,SubState,UnitFileState,MainPID"],
                capture_output=True, text=True, timeout=SYSTEMCTL_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        st["ActiveState"] = "unknown"
        return st
    for line in (r.stdout or "").splitlines():
        k, _, v = line.partition("=")
        if k in ("ActiveState", "SubState", "UnitFileState"):
            st[k] = v or "n/a"
        elif k == "MainPID":
            st[k] = int(v) if v.isdigit() else 0
    return st


def is_running(st: dict) -> bool:
    return st.get("ActiveState") in ACTIVE_STATES


def read_caps(state_dir: Path) -> dict:
    try:
        caps = json.loads((Path(state_dir) / "CONTROL.json").read_text())
        return caps if isinstance(caps, dict) else dict()
    except (OSError, ValueError):
        return dict()


def lock_held(state_dir: Path) -> bool:
    """True when some process holds the instance lock (autotrade run, inside or outside its unit)."""
    p = Path(state_dir) / "instance.lock"
    if not p.is_file():
        return False
    try:
        fh = open(p, "r")
    except OSError:
        return True
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        fh.close()
    return False


def control_files(state_dir: Path) -> dict:
    sd = Path(state_dir)
    return dict(paused=(sd / "PAUSE").exists(), killed=(sd / "KILL").exists())


def move_top_files(src: Path, dest: Path) -> int:
    """Move the top-level regular files of src (not symlinks, not subdirectories) into dest (created 0700).
    The default instance's state/ and logs/ also hold the other instances' dirs: those are never touched."""
    if not src.is_dir():
        return 0
    files = []
    for f in sorted(src.iterdir()):
        try:
            if stat.S_ISREG(os.lstat(f).st_mode):
                files.append(f)
        except OSError:
            continue
    if not files:
        return 0
    dest.mkdir(mode=0o700)
    for f in files:
        shutil.move(str(f), str(dest / f.name))
    return len(files)


# ---- deploy: the staged config ----

def deploy_name_ok(name: str) -> bool:
    lo, hi = DEPLOY_NAME_LEN
    return isinstance(name, str) and bool(DEPLOY_NAME_RE.match(name)) and lo <= len(name) <= hi


def read_staged(staging: Path, name: str) -> str:
    """<staging>/<name>.toml: a real directory, no symlink, a regular file of at most STAGING_MAX_BYTES."""
    try:
        st = os.lstat(staging)
    except OSError:
        raise Refused("refused: no staging directory (ctrader_autotrade/staging)")
    if not stat.S_ISDIR(st.st_mode):
        raise Refused("refused: ctrader_autotrade/staging is not a directory")
    try:
        fd = os.open(staging / f"{name}.toml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Refused(f"refused: nothing staged for {name} (staging/{name}.toml missing or a symlink)")
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > STAGING_MAX_BYTES:
            raise Refused(f"refused: staging/{name}.toml is not a regular file of at most {STAGING_MAX_BYTES} bytes")
        raw = os.read(fd, STAGING_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > STAGING_MAX_BYTES:
        raise Refused(f"refused: staging/{name}.toml is too large")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused(f"refused: staging/{name}.toml is not UTF-8")


def check_staged(text: str, name: str) -> dict:
    """Structure of a deploy-page config (ops/deploy_catalog.py render): nothing else may be installed as root."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise Refused(f"refused: staged config is not valid TOML ({exc})")
    allowed = ("symbols", "host", "port", "state_dir", "log_dir", "instance", "execution", "strategy", "risk",
               "kill", "data", "signal")
    extra = sorted(set(data) - set(allowed))
    if extra:
        raise Refused(f"refused: staged config has keys a deploy never writes: {extra}")
    inst = data.get("instance")
    if not isinstance(inst, dict) or inst.get("name") != name or set(inst) - set(("name", "timeframe")):
        raise Refused(f"refused: staged [instance] must be exactly name = {name!r} and timeframe")
    if data.get("state_dir") != f"state/{name}" or data.get("log_dir") != f"logs/{name}":
        raise Refused(f"refused: staged state_dir/log_dir must be state/{name} and logs/{name}")
    if data.get("host", DEMO_HOST) != DEMO_HOST or data.get("port", DEMO_PORT) != DEMO_PORT:
        raise Refused(f"refused: staged host must be {DEMO_HOST}:{DEMO_PORT}")
    ex = data.get("execution")
    if not isinstance(ex, dict) or set(ex) != set(("account",)) or not isinstance(ex["account"], str) \
            or not re.match(r"^[1-9][0-9]+$", ex["account"]) or len(ex["account"]) > 18:
        raise Refused("refused: staged [execution] must be exactly account = \"<digits>\"")
    dat = data.get("data")
    if not isinstance(dat, dict) or "env_file" in dat or "shadow" in dat \
            or dat.get("qdb_url", QDB_URL) != QDB_URL:
        raise Refused(f"refused: staged [data] may not set env_file or shadow, and qdb_url must be {QDB_URL}")
    for sec in ("strategy", "risk", "kill", "signal"):
        if not isinstance(data.get(sec), dict):
            raise Refused(f"refused: staged config has no [{sec}] table")
    bad = sorted(set(data["strategy"]) - STRATEGY_KEYS)
    if bad:
        raise Refused(f"refused: staged [strategy] has keys a deploy never writes: {bad}")
    syms = data.get("symbols")
    if not isinstance(syms, list) or not syms or not all(isinstance(x, str) for x in syms):
        raise Refused("refused: staged symbols must be a non-empty list of names")
    return data


# ---- actions ----

def _counts_text(c: dict) -> str:
    if not c.get("ok"):
        return f"journal unreadable ({c.get('error')})"
    return f"journal: {c['open_positions']} open, {c['pending_orders']} pending"


def _write_atomic(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, p)


class Ctl:
    """The actions. Paths, subprocess runner and clock are injectable for tests (temp dirs, fakes)."""

    def __init__(self, ct_dir: Path = CT_DIR, unit_dir: Path = UNIT_DIR, archive_root: Path = ARCHIVE_ROOT,
                 run: Callable = subprocess.run, now: Callable = time.time, template: Optional[Path] = None):
        self.ct_dir, self.unit_dir, self.archive_root = Path(ct_dir), Path(unit_dir), Path(archive_root)
        self.run, self.now = run, now
        self.autotrade = self.ct_dir / ".venv" / "bin" / "autotrade"
        self.template = Path(template) if template else self.ct_dir.parent / "deploy" / TEMPLATE_UNIT

    # -- plumbing --
    def _env(self) -> dict:
        return dict(PATH="/usr/bin:/bin", HOME="/root", LANG="C.UTF-8", PYTHONUNBUFFERED="1",
                    PYTHONDONTWRITEBYTECODE="1")

    def _systemctl(self, *args, timeout=SYSTEMCTL_TIMEOUT_S) -> int:
        r = self.run([SYSTEMCTL, *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode

    def _bot(self, inst: Instance, *args, timeout: float):
        """Run the instance's own CLI (output captured and never relayed: it names the account)."""
        return self.run([str(self.autotrade), "--config", str(inst.config), *args], cwd=str(self.ct_dir),
                        env=self._env(), capture_output=True, text=True, timeout=timeout)

    def _status(self, inst: Instance) -> dict:
        return unit_status(inst.unit, self.run)

    def _need_state_dir(self, inst: Instance) -> Path:
        if not inst.state_dir.is_dir():
            raise Refused(f"state dir of {inst.name} does not exist (never run?)")
        return inst.state_dir

    # -- pause / resume --
    def pause(self, inst: Instance, args) -> str:
        sd = self._need_state_dir(inst)
        if (sd / "PAUSE").exists():
            return "already paused (PAUSE present)"
        stamp = datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        _write_atomic(sd / "PAUSE", f"admin pause {stamp}\n")
        return "paused: PAUSE written (no new entries; open positions still exit on schedule)"

    def resume(self, inst: Instance, args) -> str:
        sd = self._need_state_dir(inst)
        try:
            (sd / "PAUSE").unlink()
        except FileNotFoundError:
            return "not paused (no PAUSE file)"
        note = "; KILL is present, the bot stays stopped" if (sd / "KILL").exists() else ""
        return f"resumed: PAUSE removed{note}"

    # -- start --
    def start(self, inst: Instance, args) -> str:
        if not inst.unit:
            raise Refused(f"refused: {inst.name} has no installed unit")
        st = self._status(inst)
        if is_running(st):
            return "already running; nothing done"
        if lock_held(inst.state_dir):
            raise Refused(f"refused: {inst.name} runs outside its unit (instance lock held); stop that process first")
        if (inst.state_dir / "KILL").exists():
            raise Refused(f"refused: {inst.name} has a KILL file; a bot with KILL exits at once. "
                          f"Remove {inst.state_dir / 'KILL'} first, then start it")
        try:
            code = self._systemctl("start", inst.unit, timeout=START_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise Refused(f"failed: systemctl start {inst.unit} did not return within {START_TIMEOUT_S} s")
        if code != 0:
            raise Refused(f"failed: systemctl start {inst.unit} exited {code}")
        paused = "; PAUSE is present, no new entries" if (inst.state_dir / "PAUSE").exists() else ""
        return f"started {inst.unit}{paused}; {_counts_text(journal_counts(inst.state_dir))}"

    # -- stop --
    def _stop_with_mode(self, inst: Instance, st: dict, mode: str) -> str:
        """Stop a running unit so that its shutdown does exactly `mode` (leave | cancel | close); refuse when
        the running process cannot. Returns how the mode was obtained."""
        sd = self._need_state_dir(inst)
        caps = read_caps(sd)
        pid = st.get("MainPID") or 0
        if pid and caps.get("pid") == pid and mode in (caps.get("stop_modes") or ()):
            _write_atomic(sd / "STOP_MODE", mode + "\n")
            how = "stop mode"
        else:
            legacy = "close" if inst.close_on_shutdown else "cancel"
            if mode != legacy:
                raise Refused(f"refused: the running {inst.name} process predates stop modes; a plain stop would "
                              f"{'cancel its pending orders and close its positions' if legacy == 'close' else 'cancel its pending orders'}. "
                              f"Choose that option, or restart it on the current code first")
            how = "plain stop (close_on_shutdown)" if legacy == "close" else "plain stop"
        try:
            code = self._systemctl("stop", inst.unit, timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise Refused(f"failed: systemctl stop {inst.unit} did not return within {STOP_TIMEOUT_S} s")
        finally:
            leftover = (sd / "STOP_MODE").exists()
            if leftover:
                (sd / "STOP_MODE").unlink(missing_ok=True)
        if code != 0:
            raise Refused(f"failed: systemctl stop {inst.unit} exited {code}")
        if how == "stop mode" and leftover:
            how = "stop mode NOT read by the bot (it was not running any more?)"
        return how

    def stop(self, inst: Instance, args) -> str:
        if not inst.unit:
            raise Refused(f"refused: {inst.name} has no installed unit")
        st = self._status(inst)
        if not is_running(st):
            return f"already stopped ({inst.unit} {st['ActiveState']}); nothing sent to the broker"
        mode = args.orders or "leave"
        how = self._stop_with_mode(inst, st, mode)
        what = dict(leave="nothing sent to the broker", cancel="own pending orders cancelled, positions left open",
                    close="own pending orders cancelled and own positions closed")[mode]
        after = journal_counts(inst.state_dir)
        return f"stopped {inst.unit} ({mode}: {what}; {how}); {_counts_text(after)}"

    # -- flatten --
    def flatten(self, inst: Instance, args) -> str:
        st = self._status(inst)
        if is_running(st):
            how = self._stop_with_mode(inst, st, "close")
            try:
                code = self._systemctl("start", inst.unit, timeout=START_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                code = -1
            after = journal_counts(inst.state_dir)
            restart = "started again" if code == 0 else f"NOT started again (systemctl start exited {code})"
            kill = "; KILL is present, so it exits at once" if (inst.state_dir / "KILL").exists() else ""
            return (f"flattened by a stop with close ({how}), {restart}{kill}; "
                    f"{_counts_text(after)}")
        if lock_held(inst.state_dir):
            raise Refused(f"refused: {inst.name} runs outside its unit (instance lock held); stop that process first")
        try:
            r = self._bot(inst, "flatten", timeout=FLATTEN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise Refused(f"failed: autotrade flatten did not finish within {FLATTEN_TIMEOUT_S} s; check the account")
        msg = {0: "flat: own positions closed and own pending orders cancelled",
               1: "NOT confirmed flat (error, timeout or positions still open); check the account",
               2: "refused by the bot (not a demo account or wrong host)",
               3: "bot in SAFE mode (token or account problem); nothing done"}.get(r.returncode,
                                                                                f"exited {r.returncode}")
        if r.returncode != 0:
            raise Refused(f"failed: autotrade flatten: {msg}")
        return f"{msg} (bot was stopped; autotrade flatten)"

    # -- delete --
    def _broker_counts(self, inst: Instance) -> dict:
        try:
            r = self._bot(inst, "open-count", timeout=OPEN_COUNT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise Refused("refused: the broker-side count timed out; cannot confirm there is nothing open")
        if r.returncode != 0:
            raise Refused(f"refused: the broker-side count failed (exit {r.returncode}); cannot confirm there is "
                          f"nothing open")
        for line in reversed((r.stdout or "").strip().splitlines()):
            try:
                c = json.loads(line)
            except ValueError:
                continue
            if isinstance(c, dict) and isinstance(c.get("positions"), int) and isinstance(c.get("orders"), int):
                return c
        raise Refused("refused: the broker-side count gave no answer; cannot confirm there is nothing open")

    def _delete_preflight(self, inst: Instance) -> tuple:
        others = [i for i in discover(self.ct_dir, self.unit_dir).values() if i.name != inst.name]
        for d in (inst.state_dir, inst.log_dir):
            if not _inside(d, self.ct_dir.resolve()):
                raise Refused(f"refused: a state or log dir of {inst.name} lies outside ctrader_autotrade")
            for o in others:
                if d in (o.state_dir, o.log_dir):
                    raise Refused(f"refused: {inst.name} shares a state or log dir with {o.name}")
                # the default instance's dirs (state/, logs/) hold the others' dirs: its delete moves only the
                # top-level files (move_top_files); any other instance owning a sub-path of a dir is a refusal
                if not inst.is_default and (_inside(o.state_dir, d) or _inside(o.log_dir, d)):
                    raise Refused(f"refused: {inst.name} shares a state or log dir with {o.name}")
        st = self._status(inst)
        if is_running(st):
            raise Refused(f"refused: {inst.name} is running; stop it first (choose what happens to its orders)")
        if lock_held(inst.state_dir):
            raise Refused(f"refused: {inst.name} runs outside its unit (instance lock held)")
        j = journal_counts(inst.state_dir)
        b = self._broker_counts(inst)
        if b["positions"] or b["orders"]:
            raise Refused(f"refused: {b['positions']} open position(s) and {b['orders']} pending order(s) at the "
                          f"broker; flatten first")
        note = ""
        if j.get("ok") and (j["open_positions"] or j["pending_orders"]):
            note = (f"; the journal still showed {j['open_positions']} open / {j['pending_orders']} pending "
                    f"(stale: closed while the bot was down), the broker shows none")
        return st, note

    def delete_check(self, inst: Instance, args) -> str:
        _, note = self._delete_preflight(inst)
        return f"delete allowed: stopped, broker shows 0 open positions and 0 pending orders{note}"

    def delete(self, inst: Instance, args) -> str:
        st, note = self._delete_preflight(inst)
        stamp = datetime.fromtimestamp(self.now(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.archive_root.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.archive_root, 0o700)
        dest = self.archive_root / f"{inst.name}-{stamp}"
        dest.mkdir(mode=0o700)
        done = []
        try:
            if inst.unit:
                self._systemctl("disable", inst.unit)          # removes the wants/ symlink; ok if not enabled
                if inst.unit_path is not None and inst.unit_path.is_file():
                    (dest / "unit").mkdir(mode=0o700)
                    shutil.move(str(inst.unit_path), str(dest / "unit" / inst.unit_path.name))
                    done.append("unit file")
                self._systemctl("daemon-reload")
                self._systemctl("reset-failed", inst.unit)
            (dest / "config").mkdir(mode=0o700)
            shutil.move(str(inst.config), str(dest / "config" / inst.config.name))
            done.append("config")
            for label, d in (("state", inst.state_dir), ("logs", inst.log_dir)):
                if inst.is_default:
                    n = move_top_files(d, dest / label)
                    if n:
                        done.append(f"{label} ({n} top-level files; subdirectories stay)")
                elif d.exists():
                    shutil.move(str(d), str(dest / label))
                    done.append(label)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused(f"failed part-way ({type(exc).__name__}): moved {', '.join(done) or 'nothing'} to "
                          f"{dest}")
        return f"deleted: archived {', '.join(done)} to {dest}{note}"

    # -- deploy --
    def _autotrade_cfg(self, config: Path, *args, timeout: float):
        """The bot's CLI on a config path the helper chose (output captured, never relayed: it names the account)."""
        return self.run([str(self.autotrade), "--config", str(config)] + list(args), cwd=str(self.ct_dir),
                        env=self._env(), capture_output=True, text=True, timeout=timeout)

    def _rollback(self, cfg: Path, unit_path: Path) -> str:
        undone = []
        for f, what in ((unit_path, "unit"), (cfg, "config")):
            try:
                f.unlink()
                undone.append(what)
            except FileNotFoundError:
                pass
            except OSError:
                undone.append(f"{what} NOT")
        try:
            self._systemctl("daemon-reload")
        except (OSError, subprocess.SubprocessError):
            undone.append("(daemon-reload failed)")
        return "rolled back: " + (", ".join(undone) or "nothing") + " removed"

    def _deploy_preflight(self, name: str):
        if not deploy_name_ok(name):
            raise Refused("refused: deploy names are 3-16 characters of a-z 0-9 - (starting with a letter or digit)")
        if name in RESERVED_NAMES:
            raise Refused(f"refused: {name} is a reserved name (the default instance and its pre-instance label)")
        staging = self.ct_dir / STAGING_SUBDIR
        text = read_staged(staging, name)
        check_staged(text, name)
        cfg = self.ct_dir / f"config.{name}.toml"
        unit = f"ctrader-autotrade-{name}.service"
        unit_path = self.unit_dir / unit
        if cfg.exists() or cfg.is_symlink():
            raise Refused(f"refused: {cfg.name} already exists")
        if unit_path.exists() or unit_path.is_symlink():
            raise Refused(f"refused: {unit} already exists")
        if name in discover(self.ct_dir, self.unit_dir):
            raise Refused(f"refused: an instance named {name} already exists")
        for d in (self.ct_dir / "state" / name, self.ct_dir / "logs" / name):
            if d.exists() or d.is_symlink():
                raise Refused(f"refused: {d.relative_to(self.ct_dir)} already exists (a previous instance's data)")
        try:
            tmpl = self.template.read_text()
        except OSError:
            raise Refused("failed: the unit template deploy/ctrader-autotrade-template.service is missing")
        if "@NAME@" not in tmpl:
            raise Refused("failed: the unit template has no @NAME@")
        unit_text = tmpl.replace("@CT_DIR@", str(self.ct_dir)).replace("@NAME@", name)
        return staging, text, cfg, unit, unit_path, unit_text

    def _validate_copy(self, name: str, text: str, cfg: Path) -> None:
        """Validate the exact bytes with the bot's loader from a root-owned copy, then move it to cfg."""
        tmp = self.ct_dir / f".deploy-{name}.toml"
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        try:
            try:
                r = self._autotrade_cfg(tmp, "check", timeout=CHECK_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                raise Refused(f"failed: autotrade check did not finish within {CHECK_TIMEOUT_S} s")
            if r.returncode != 0:
                lines = (r.stderr or "").strip().splitlines() or ["?"]
                why = " ".join(lines[-1].split())[:300]
                raise Refused(f"refused: the staged config does not validate: {why}")
            os.replace(tmp, cfg)
        finally:
            tmp.unlink(missing_ok=True)

    PROBE_FAIL = dict([(None, f"timed out after {PROBE_TIMEOUT_S} s"),
                       (1, "error, timeout or a symbol not resolved on the execution account"),
                       (2, "refused (not a demo account, or the account is not in the token's list)"),
                       (3, "SAFE mode (token problem)")])

    def deploy(self, name: str) -> str:
        staging, text, cfg, unit, unit_path, unit_text = self._deploy_preflight(name)
        self._validate_copy(name, text, cfg)
        try:
            _write_atomic(unit_path, unit_text)
            os.chmod(unit_path, 0o644)
            self._systemctl("daemon-reload")
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refused(f"failed: unit not installed ({type(exc).__name__}); {self._rollback(cfg, unit_path)}")
        try:
            code = self._autotrade_cfg(cfg, "probe", "--require-symbols", timeout=PROBE_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            code = None
        if code != 0:
            why = self.PROBE_FAIL.get(code, f"exit {code}")
            raise Refused(f"failed: probe {why}; {self._rollback(cfg, unit_path)}")
        try:
            code = self._systemctl("enable", "--now", unit, timeout=START_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            code = -1
        if code != 0:
            raise Refused(f"failed: {cfg.name} and {unit} installed and the probe passed, but enable --now exited "
                          f"{code}; see journalctl -u {unit}")
        try:
            (staging / f"{name}.toml").unlink()
        except OSError:
            pass
        return f"deployed {name}: {cfg.name} and {unit} installed, probe ok, enabled and started"

    def do(self, args) -> tuple:
        """(exit code, outcome line)."""
        try:
            if args.action == "deploy":
                return 0, self.deploy(args.name)
            inst = resolve(args.name, self.ct_dir, self.unit_dir)
            fn = dict(pause=self.pause, resume=self.resume, start=self.start, stop=self.stop, flatten=self.flatten)
            fn["delete-check"], fn["delete"] = self.delete_check, self.delete
            return 0, fn[args.action](inst, args)
        except Refused as exc:
            return 1, str(exc)
        except Exception as exc:                                  # never a traceback to the caller
            return 1, f"failed: {type(exc).__name__}"


def log_outcome(action: str, name: str, outcome: str, path: Path = LOG_PATH, now: Callable = time.time) -> None:
    stamp = datetime.fromtimestamp(now(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} action={action} instance={name} outcome={' '.join(outcome.split())}\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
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
    log_outcome(args.action, args.name, outcome)
    print(" ".join(outcome.split()))
    return code


if __name__ == "__main__":
    sys.exit(main())

"""Autotrade instances for the admin page: a read-only listing, and the argv for the root helper.

Listing (as user axioma, no sudo): ctrader_autotrade/config*.toml (names, state dirs, display fields; the
trading .env is never read), the unit of each config (ExecStart --config of ctrader-autotrade*.service),
systemctl show (ActiveState, SubState, UnitFileState, MainPID), PAUSE / KILL, and open positions / pending
orders from the instance journal (read-only, sqlite mode=ro). The discovery and journal code is the helper's
own (ctrader_autotrade/ops/autotrade_ctl.py, loaded from the repo), so the page and the helper agree on names.

Actions go through the helper installed as /usr/local/sbin/autotrade-ctl, via sudo, with a fixed argv
(shell=False, 60 s timeout). The page shows the helper's one-line outcome only.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

REPO = Path(__file__).resolve().parents[1]
HELPER_SRC = REPO / "ctrader_autotrade" / "ops" / "autotrade_ctl.py"
HELPER = "/usr/local/sbin/autotrade-ctl"
SUDO = "/usr/bin/sudo"
HELPER_TIMEOUT_S = 60
POST_ACTIONS = ("pause", "resume", "stop", "flatten", "delete")
STOP_OPTIONS = dict(leave="--leave-orders", cancel="--cancel-pending", close="--close-positions")
STOP_LABELS = dict(leave="Leave orders and positions as they are (default)",
                   cancel="Cancel pending orders, keep positions open",
                   close="Close open positions and cancel pending orders")

_ctl = None


def ctl():
    """The helper module, loaded from the repo (read-only code; never executed as root from here)."""
    global _ctl
    if _ctl is None:
        spec = importlib.util.spec_from_file_location("autotrade_ctl", HELPER_SRC)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["autotrade_ctl"] = mod
        spec.loader.exec_module(mod)
        _ctl = mod
    return _ctl


def _delete_block(inst, running: bool, j: dict) -> Optional[str]:
    if inst.is_default:
        return "default instance (its state and log dirs hold the other instances')"
    if running:
        return "running: stop it first"
    if not j.get("ok"):
        return None          # no journal: the helper's broker-side count decides
    if j["open_positions"] or j["pending_orders"]:
        return f"{j['open_positions']} open position(s), {j['pending_orders']} pending order(s)"
    return None


def list_instances(ct_dir: Optional[Path] = None, unit_dir: Optional[Path] = None,
                   run: Callable = subprocess.run) -> list:
    m = ctl()
    found = m.discover(Path(ct_dir) if ct_dir else m.CT_DIR, Path(unit_dir) if unit_dir else m.UNIT_DIR)
    rows = []
    for name in sorted(found):
        inst = found[name]
        st = m.unit_status(inst.unit, run)
        j = m.journal_counts(inst.state_dir)
        cf = m.control_files(inst.state_dir)
        running = m.is_running(st)
        host = inst.meta.get("host", "")
        rows.append(dict(
            name=name, config=inst.config.name, timeframe=inst.meta.get("timeframe"),
            symbols=", ".join(inst.meta.get("symbols") or []), source=inst.meta.get("source"), host=host,
            live=("live" in host.lower()) or bool(j.get("is_live")),
            account_id=j.get("account_id") or inst.meta.get("account"),
            unit=inst.unit or "not installed", active=st["ActiveState"], sub=st["SubState"],
            unit_file=st["UnitFileState"], running=running, paused=cf["paused"], killed=cf["killed"],
            journal_ok=bool(j.get("ok")), open_positions=j.get("open_positions"),
            pending_orders=j.get("pending_orders"), delete_block=_delete_block(inst, running, j)))
    return rows


def helper_argv(action: str, name: str, stop_option: Optional[str] = None) -> list:
    """The exact argv for the helper; ValueError for anything outside the fixed set."""
    if action not in POST_ACTIONS:
        raise ValueError("action")
    if not ctl().NAME_RE.match(name or ""):
        raise ValueError("name")
    argv = [SUDO, "-n", HELPER, action, name]
    if action == "stop":
        opt = STOP_OPTIONS.get(stop_option or "leave")
        if opt is None:
            raise ValueError("stop option")
        argv.append(opt)
    elif stop_option is not None:
        raise ValueError("stop option")
    return argv


def run_helper(argv: list, run: Callable = subprocess.run, timeout: float = HELPER_TIMEOUT_S) -> tuple:
    """(ok, one-line outcome). Never raises; the helper's stderr is not shown."""
    try:
        r = run(argv, shell=False, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, (f"no answer within {int(timeout)} s: the action may still be completing; "
                       f"reload the instances page")
    except OSError as exc:
        return False, f"helper not runnable ({type(exc).__name__})"
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip()]
    if lines:
        return r.returncode == 0, lines[-1][:500]
    if r.returncode != 0:
        return False, f"helper failed (exit {r.returncode}; sudo not allowed or helper not installed?)"
    return True, "done"

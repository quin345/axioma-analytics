"""Operator stop modes for a SIGTERM shutdown (used by the admin helper ops/autotrade_ctl.py).

Without a stop mode a SIGTERM ("systemctl stop") shuts down as it always has: cancel own resting orders and,
with close_on_shutdown = true, close own positions. The helper can ask for another shutdown by writing
state/STOP_MODE just before it stops the unit:

- "leave":  nothing is sent to the broker (resting orders and positions stay; positions keep their
            server-side stops; the next start reconciles: adopts own positions, cancels own resting orders);
- "cancel": cancel own resting entry orders only, positions stay open;
- "close":  cancel own resting orders and close own positions (the bot's flatten, as KILL does).

The file is read once (and removed) by the shutdown, and removed at start so a stale one never applies.
At start the bot also writes state/CONTROL.json {"pid", "stop_modes"}: the helper honours a stop mode only
when that pid is the unit's MainPID, i.e. the running process has this code.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

STOP_MODE_FILE = "STOP_MODE"
CAPS_FILE = "CONTROL.json"
STOP_MODES = ("leave", "cancel", "close")


def clear_stop_mode(state_dir) -> None:
    try:
        (Path(state_dir) / STOP_MODE_FILE).unlink()
    except FileNotFoundError:
        pass


def write_caps(state_dir, pid: int) -> None:
    p = Path(state_dir) / CAPS_FILE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(pid=int(pid), stop_modes=list(STOP_MODES)), sort_keys=True) + "\n")
    os.replace(tmp, p)


def take_stop_mode(state_dir) -> Optional[str]:
    """The requested stop mode (file removed), or None when there is none or it is not a known mode."""
    p = Path(state_dir) / STOP_MODE_FILE
    try:
        text = p.read_text().strip()
    except OSError:
        return None
    clear_stop_mode(state_dir)
    return text if text in STOP_MODES else None


def shutdown_args(mode: Optional[str]) -> tuple[str, dict]:
    """(reason, Bot.shutdown keyword arguments) for a stop mode; None keeps the default shutdown."""
    if mode == "leave":
        return "signal_leave", dict(flatten=False, orders=False)
    if mode == "cancel":
        return "signal_cancel", dict(flatten=False, orders=True)
    if mode == "close":
        return "signal_close", dict(flatten=True, orders=True)
    return "signal", dict()


def own_open_counts(positions, orders, owns) -> dict:
    """Broker-side counts of one instance from a reconcile: own positions and own pending orders (a
    position's server-side stop, orderType STOP_LOSS_TAKE_PROFIT, belongs to the position and is not
    a pending order). owns(label) -> bool is Settings.owns_label."""
    return dict(positions=sum(1 for p in positions if owns(p.label)),
                orders=sum(1 for o in orders if owns(o.label) and o.order_type != "STOP_LOSS_TAKE_PROFIT"))

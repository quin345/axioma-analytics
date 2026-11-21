"""Tier boundaries and the guard that keeps confirmation-tier data unread until its date.

Every loader in this package that takes a date range calls `guard(end, tier)`. Outside
`--tier confirm` nothing on or after TIER_B_START (2026-11-21 00:00 UTC) is ever requested, from
any source (archives, Kusto, QuestDB, SQLite). `--tier confirm` refuses to run before the
sealed confirmation date and checks the seal's SHA-256.
"""
import datetime as dt
import hashlib
import json
import pathlib

import pandas as pd

from .registry import TIER_B_START

SEAL_DIR = pathlib.Path(__file__).resolve().parent / "sealed"


class TierViolation(RuntimeError):
    pass


def guard(end, tier):
    """Raise if a non-confirm run asks for data at or after Tier B's start."""
    if tier == "confirm":
        return
    e = pd.Timestamp(end)
    e = e.tz_localize("UTC") if e.tzinfo is None else e
    if e >= pd.Timestamp(TIER_B_START, tz="UTC"):
        raise TierViolation(f"tier {tier!r} may not read data at or after {TIER_B_START} (asked up to {end})")


def guard_day_inclusive(end_day, tier):
    """`end_day` is an inclusive UTC day: data runs to end_day + 1 day."""
    guard(pd.Timestamp(end_day) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1), tier)


def load_seal(name):
    p = SEAL_DIR / name
    blob = p.read_bytes()
    want = (SEAL_DIR / (name + ".sha256")).read_text().split()[0]
    got = hashlib.sha256(blob).hexdigest()
    if got != want:
        raise TierViolation(f"seal {name} was modified after sealing (sha256 {got} != {want})")
    return json.loads(blob)


def confirm_allowed(seal, today=None):
    today = today or dt.datetime.now(dt.timezone.utc).date()
    return today >= dt.date.fromisoformat(seal["confirm_date"])

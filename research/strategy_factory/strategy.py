"""Strategy construction from the top 3 (PREREGISTRATION.md section 6) and its role signals.

spec(picks, symbol) -> dict with the roles (direction / confirm / filter / size / journal), the frozen hold,
the registered z, stop and size settings. signals(F, spec) adds z_dir, z_confirm, z_filter, z_size: rolling z
of the oriented role features over ZWINDOW bars (= the ax1m z-window), all point in time.
"""
import numpy as np

from . import registry as R
from .features import rz


def spec(picks, symbol):
    roles = dict()
    journal = []
    for p in picks:
        if p["role"] == "journal":
            journal.append(p["key"])
        elif p["role"] != "none":
            roles[p["role"]] = dict(key=p["key"], name=p["name"], slug=p["slug"], feature=p["feature"],
                                    horizon=p["horizon"], family=p["family"])
    has_dir = "direction" in roles
    return dict(
        symbol=symbol, timeframe=R.TIMEFRAME, roles=roles, journal=journal, tradeable=has_dir,
        hold_bars=roles["direction"]["horizon"] if has_dir else None,
        zwindow=R.ZWINDOW, zmin_periods=R.ZMIN_PERIODS, entry_z=None, entry_z_grid=list(R.ENTRY_Z_GRID),
        confirm_rule=R.CONFIRM_RULE, filter_z=R.FILTER_Z, size_z=R.SIZE_Z, size_shrink=0.5,
        stop_k=R.STOP_K, vol_bars=R.VOL_BARS, max_stop_bp=R.MAX_STOP_BP, fallback_stop_bp=R.FALLBACK_STOP_BP,
        rollover_same_side=True, exec="taker", primary_path=R.PRIMARY_PATH[symbol])


def signals(F, sp):
    """z columns of every role (NaN where the role is absent)."""
    out = F.copy()
    for role, col in (("direction", "z_dir"), ("confirm", "z_confirm"), ("filter", "z_filter"), ("size", "z_size")):
        r = sp["roles"].get(role)
        out[col] = rz(out[r["feature"]].astype(float), sp["zwindow"], sp["zmin_periods"]) if r else np.nan
    return out

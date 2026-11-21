"""Write the next sealed confirmation list from a Tier A run, by the rule fixed in
PREREGISTRATION.md section 5 (no Tier B data is read here).

    python research/binance_wide/seal.py --tier-dir research/output/binance_wide/cfd --name confirm_v2.json

Candidates: discovery BH q <= 0.10, frozen best cell with the same sign and one-sided p < 0.05 on
validation, walk-forward OOS IC > 0 (panel cells). Ranked by validation t; deployable (a stated use)
and panel cells first; at most K_CONFIRM minus the hypotheses already sealed. The confirmation
window of the new seal starts on the UTC day after it is written.
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import sys

import pandas as pd

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    __package__ = "binance_wide"

from . import tiers                                     # noqa: E402
from .registry import ALPHA_CONFIRM, BY_KEY, K_CONFIRM  # noqa: E402

PANEL_CONFIRM = ("2027-01-07", "2027-01-08")      # (window end, confirmation date) for panel cells
EVENT_CONFIRM = ("2027-03-04", "2027-03-05")      # F7 / event cells need more calendar time


def use_of(hyp, target):
    tk = target.split("_")[0]
    if tk in ("absret", "rv"):
        return "bots: size_mult / stop distance (volatility forecast), next to events_z"
    if tk in ("spr", "tick"):
        return "bots: spread guard / entry timing (liquidity forecast)"
    if BY_KEY[hyp].family == "F7":
        return "bots: reopen rule (skip or direction after a closure)"
    return "bots: entry filter (skip trades against the forecast); direction too small to trade alone"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier-dir", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--max-new", type=int, default=None)
    ap.add_argument("--exclude", default="", help="comma-separated hypotheses failing rule 5 (no stated use)")
    ap.add_argument("--exclude-reason", default="")
    a = ap.parse_args(argv)
    d = pathlib.Path(a.tier_dir)
    H = pd.read_csv(d / "hypotheses.csv")
    T = pd.read_csv(d / "cells_discovery.csv")
    res = json.loads((d / "results.json").read_text())
    already = []
    for p in sorted(tiers.SEAL_DIR.glob("confirm_v*.json")):
        already += [h["registry"] for h in tiers.load_seal(p.name)["hypotheses"]]
    room = K_CONFIRM - len(already)
    if a.max_new is not None:
        room = min(room, a.max_new)
    excl = [x for x in a.exclude.split(",") if x]
    C = H[H["candidate"].fillna(False).astype(bool) & ~H["hyp"].isin(already) & ~H["hyp"].isin(excl)].copy()
    C["is_panel"] = C["best_src"] == "panel"
    C = C.sort_values(["is_panel", "val_t"], ascending=[False, False]).head(room)
    now = dt.datetime.now(dt.timezone.utc)
    start = (now + dt.timedelta(days=1)).date().isoformat()
    n0 = len(already)
    entries = []
    for i, (_, h) in enumerate(C.iterrows()):
        c = T[(T["hyp"] == h["hyp"]) & (T["variant"] == h["best_variant"]) & (T["target"] == h["best_target"])
              & (T["src"] == h["best_src"]) & (T["h"] == h["best_h"])].iloc[0]
        panel = c["src"] == "panel"
        end, cdate = PANEL_CONFIRM if panel else EVENT_CONFIRM
        entries.append({
            "id": f"C{n0 + i + 1:02d}", "registry": h["hyp"], "family": h["family"],
            "statement": BY_KEY[h["hyp"]].statement,
            "engine": "panel" if panel else ("closure" if str(c["src"]).startswith("closure") else "funding"),
            "variant": c["variant"], "target": c["target"], "src": c["src"],
            "mask": "" if pd.isna(c["mask"]) else c["mask"], "h": int(c["h"]),
            "controls": [x for x in str(c["controls"]).split(",") if x and x != "nan"],
            "flip": int(h["frozen_sign"]),
            "cfd": "Kusto agg_dom icmarketssc/41 (traded broker), clean_cfd dup_policy=last; own = CfdQuotes",
            "window": {"start": start, "end": end}, "confirm_date": cdate,
            "statistic": ("partial block rank IC (hour blocks, day-cluster t, one-sided)" if panel
                          else "OLS slope with HC3 errors across closures of this type (one-sided)"),
            "pass": f"t > 0 and one-sided p < {ALPHA_CONFIRM:.5f}",
            "evidence": {"tier": res["tier"], "broker": res.get("broker"), "disc_stat": h["best_stat"],
                         "disc_t": h["best_t"], "q_bh": h["q_bh"], "val_stat": h["val_stat"], "val_t": h["val_t"],
                         "val_p": h["val_p"], "oos_ic": h.get("oos_ic")},
            "use": use_of(h["hyp"], c["target"]),
        })
    seal = {"seal": a.name.replace(".json", "").replace("confirm_", "SEAL-").upper(), "sealed_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "basis": f"Tier A run {d.name} (window {res['window']}); selection rule PREREGISTRATION.md section 5",
            "excluded_candidates": {"hypotheses": excl, "reason": a.exclude_reason},
            "candidates_already_sealed": sorted(set(H.loc[H["candidate"].fillna(False).astype(bool), "hyp"]) & set(already)),
            "k_total": K_CONFIRM, "alpha_each": ALPHA_CONFIRM, "already_sealed": already,
            "confirm_date": min((e["confirm_date"] for e in entries), default=PANEL_CONFIRM[1]),
            "window": {"start": start, "end": EVENT_CONFIRM[0], "inclusive_days": True},
            "hypotheses": entries}
    p = tiers.SEAL_DIR / a.name
    if p.exists():
        raise SystemExit(f"{p} exists; seals are never overwritten")
    blob = json.dumps(seal, indent=2).encode()
    p.write_bytes(blob)
    (tiers.SEAL_DIR / (a.name + ".sha256")).write_text(f"{hashlib.sha256(blob).hexdigest()}  {a.name}\n")
    print(f"sealed {len(entries)} hypotheses into {p}; sha256 {hashlib.sha256(blob).hexdigest()}")


if __name__ == "__main__":
    main()

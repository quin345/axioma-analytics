"""The screen: every registered cell on a slice, the hypothesis hierarchy (Simes -> BH), the frozen
best cell per hypothesis on validation, walk-forward, and the selection rule of PREREGISTRATION.md
section 5."""
import numpy as np
import pandas as pd

from . import stats as S
from .registry import BH_Q, DUPLICATES, RET_CONTROLS, SPR_CONTROLS, VOL_CONTROLS, for_tier, target_ok

EVENT_TARGET_CONTROLS = {}
F7_TYPES = ("weekend", "break")


def controls_for(target_kind):
    if target_kind in ("ret", "pre_settle_ret"):
        return RET_CONTROLS
    if target_kind in ("absret", "rv"):
        return VOL_CONTROLS
    if target_kind in ("spr", "tick"):
        return SPR_CONTROLS
    return ()


def _cells_for(h, tier, P, D7, DF):
    """(spec dicts) of every cell of hypothesis h that the tier's data can score."""
    out = []
    if h.kind == "panel" or (h.kind == "event" and h.mask):
        for v in h.variants:
            if v not in P:
                continue
            for tk in h.targets:
                if not target_ok(tk, tier):
                    continue
                for k in h.horizons:
                    col = f"{tk}_{k}"
                    if col not in P:
                        continue
                    out.append({"hyp": h.key, "family": h.family, "variant": v, "target": col, "tk": tk, "h": k,
                                "src": "panel" if h.kind == "panel" else "panel_event", "mask": h.mask, "sign": h.sign,
                                "ctrl": controls_for(tk)})
    elif h.key == "H24":
        if DF is not None and len(DF):
            out.append({"hyp": h.key, "family": h.family, "variant": "neg_pred_funding", "target": "pre_settle_ret",
                        "tk": "pre_settle_ret", "h": 30, "src": "funding", "mask": "", "sign": h.sign, "ctrl": ()})
    elif h.family == "F7":
        if D7 is None or not len(D7):
            return out
        tgts = [t.replace("drift1_", "drift_") for t in h.targets]
        for v in h.variants:
            for t in tgts:
                if not target_ok(t, tier) or t not in D7 or D7[t].notna().sum() == 0:
                    continue
                for typ in F7_TYPES:
                    out.append({"hyp": h.key, "family": h.family, "variant": v, "target": t, "tk": t, "h": 0,
                                "src": f"closure:{typ}", "mask": "", "sign": h.sign, "ctrl": ()})
            if h.key == "H43":
                for typ in F7_TYPES:
                    out.append({"hyp": h.key, "family": h.family, "variant": "cl_btc_ret", "target": "gap",
                                "tk": "gap", "h": 0, "src": f"closure:{typ}", "mask": "", "sign": 0, "ctrl": ()})
    return out


def run_cell(c, P, D7, DF, sign_override=None, flip=1):
    sign = c["sign"] if sign_override is None else sign_override
    if c["src"] == "panel":
        rows = P if not c["mask"] else P[P[c["mask"]].astype(bool)]
        if flip != 1:
            rows = rows.assign(**{c["variant"]: rows[c["variant"]] * flip})
        r = S.panel_test(rows, c["variant"], c["target"], c["ctrl"], sign)
        return {"n": r.get("n"), "stat": r.get("pic"), "t": r.get("pic_t"), "p": r.get("p"), "raw": r.get("ic"),
                "raw_t": r.get("ic_t"), "t_hour": r.get("pic_t_hour"), "days": r.get("days")}
    if c["src"] == "panel_event":
        d = P[P[c["variant"]].notna()]
        if flip != 1:
            d = d.assign(**{c["variant"]: d[c["variant"]] * flip})
        r = S.event_test(d, c["variant"], c["target"], c["ctrl"], sign)
    elif c["src"] == "funding":
        d = DF.assign(**{c["variant"]: DF[c["variant"]] * flip})
        r = S.event_test(d, c["variant"], c["target"], (), sign)
    else:
        typ = c["src"].split(":")[1]
        d = D7[D7["type"] == typ]
        d = d.assign(**{c["variant"]: d[c["variant"]] * flip})
        r = S.event_test(d, c["variant"], c["target"], (), sign)
    return {"n": r.get("n"), "stat": r.get("rho"), "t": r.get("t"), "p": r.get("p"), "raw": r.get("beta_sd"),
            "raw_t": np.nan, "boot_lo": r.get("boot_lo"), "boot_hi": r.get("boot_hi"),
            "sign_agree": r.get("sign_agree")}


def screen(P, D7, DF, tier, log=print):
    rows = []
    hyps = [h for h in for_tier(tier) if h.kind != "overlay"]
    for h in hyps:
        for c in _cells_for(h, tier, P, D7, DF):
            r = run_cell(c, P, D7, DF)
            rows.append({**{k: v for k, v in c.items() if k != "ctrl"}, "controls": ",".join(c["ctrl"]), **r})
        log(f"  {h.key}: {sum(1 for x in rows if x['hyp'] == h.key)} cells")
    T = pd.DataFrame(rows)
    T["q_flat"] = S.bh(T["p"].fillna(1.0).to_numpy())
    return T


def hierarchy(T):
    """Hypothesis p by Simes over its cells, BH across hypotheses, best cell (frozen)."""
    out = []
    for key, g in T.groupby("hyp", sort=False):
        g = g.dropna(subset=["t"])
        if g.empty:
            out.append({"hyp": key, "cells": 0})
            continue
        ps = g["p"].to_numpy()
        sign = int(g["sign"].iloc[0])
        best = g.loc[g["t"].abs().idxmax()] if sign == 0 else g.loc[g["t"].idxmax()]
        out.append({"hyp": key, "family": g["family"].iloc[0], "cells": len(g), "p_simes": S.simes(ps),
                    "best_variant": best["variant"], "best_target": best["target"], "best_src": best["src"],
                    "best_h": best["h"], "best_stat": best["stat"], "best_t": best["t"], "best_p": best["p"],
                    "best_n": best["n"], "frozen_sign": int(np.sign(best["t"])) if sign == 0 else 1,
                    "n_cells_p05": int((g["p"] < 0.05).sum()), "n_cells_wrong_sign_t2": int((g["t"] < -2).sum()) if sign else 0})
    H = pd.DataFrame(out)
    H["duplicate_of"] = H["hyp"].map(DUPLICATES)
    ok = (H["p_simes"].notna() & H["duplicate_of"].isna()) if "p_simes" in H else pd.Series(False, index=H.index)
    H["q_bh"] = np.nan
    if ok.any():
        H.loc[ok, "q_bh"] = S.bh(H.loc[ok, "p_simes"].to_numpy())
    H["disc_pass"] = H["q_bh"] <= BH_Q
    return H


def validate(H, T, Pd, Pv, D7v, DFv, Pall, log=print):
    """Frozen best cell of every hypothesis on the validation slice (+ walk-forward and HAC)."""
    rows = []
    for _, h in H.iterrows():
        if not h.get("cells"):
            continue
        c = T[(T["hyp"] == h["hyp"]) & (T["variant"] == h["best_variant"]) & (T["target"] == h["best_target"])
              & (T["src"] == h["best_src"]) & (T["h"] == h["best_h"])].iloc[0].to_dict()
        c["ctrl"] = tuple(x for x in str(c["controls"]).split(",") if x)
        flip = int(h["frozen_sign"])
        r = run_cell(c, Pv, D7v, DFv, sign_override=1, flip=flip)
        rec = {"hyp": h["hyp"], "val_n": r["n"], "val_stat": r["stat"], "val_t": r["t"], "val_p": r["p"]}
        if c["src"] == "panel" and Pall is not None:
            d = Pall if not c["mask"] else Pall[Pall[c["mask"]].astype(bool)]
            d = d.assign(**{c["variant"]: d[c["variant"]] * flip})
            rec.update(S.walk_forward(d, c["variant"], c["target"], c["ctrl"]))
            hv = S.hac(Pv.assign(**{c["variant"]: Pv[c["variant"]] * flip}), c["variant"], c["target"], c["ctrl"], c["h"])
            rec.update({"val_beta": hv["beta"], "val_beta_t": hv["beta_t"]})
            if c["tk"] == "ret":
                rec.update(gross_edge(Pd, Pv, c["variant"], c["target"], flip))
        rows.append(rec)
    V = pd.DataFrame(rows)
    H = H.merge(V, on="hyp", how="left")
    is_panel = H["best_src"] == "panel"
    H["val_pass"] = (H["val_t"] > 0) & (H["val_p"] < 0.05)
    H["oos_pass"] = np.where(is_panel, H.get("oos_ic", pd.Series(np.nan, index=H.index)) > 0, True)
    H["candidate"] = H["disc_pass"] & H["val_pass"] & H["oos_pass"]
    return H


def gross_edge(Pd, Pv, sig, target, flip, thr=1.0):
    """Validation gross bp per signal: mean of sign(z) * y over rows with |z| > thr, z standardised
    with the discovery mean/sd (rows overlap: a per-signal average, not a strategy)."""
    d = Pd[[sig]].replace([np.inf, -np.inf], np.nan).dropna()
    mu, sd = d[sig].mean() * flip, d[sig].std() or 1.0
    v = Pv[[sig, target]].replace([np.inf, -np.inf], np.nan).dropna()
    z = (v[sig].to_numpy() * flip - mu) / sd
    m = np.abs(z) > thr
    if m.sum() < 30:
        return {"val_gross_bp": np.nan, "val_signals": int(m.sum())}
    g = np.sign(z[m]) * v[target].to_numpy()[m]
    out = {"val_gross_bp": float(g.mean()), "val_signals": int(m.sum()), "val_hit": float((g > 0).mean())}
    if "own_spr_0" in Pv:
        # taker in and out at the touch costs one spread (spread at T as the estimate)
        spr = Pv.loc[v.index, "own_spr_0"].to_numpy()[m]
        out["val_net_bp"] = float(np.nanmean(g - spr))
        out["val_spread_bp"] = float(np.nanmedian(spr))
    return out

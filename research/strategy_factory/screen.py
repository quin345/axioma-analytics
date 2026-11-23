"""Screen the 20 registered hypotheses of one symbol and pick the top 3 (PREREGISTRATION.md sections 2-5).

Statistic: research/binance_wide/stats.panel_test (partial Spearman IC per 1-hour block of residuals on the
controls, day-cluster t, one-sided p) and stats.hac (Newey-West slope t). Hypothesis p = Simes over horizons,
BH over the scored hypotheses. Every number here is computed on discovery, except the validation test of the
frozen best cell and the test-window IC of the picks (reported, never used to choose).
"""
import math

import numpy as np
import pandas as pd

from . import registry as R


def _stats():
    from binance_wide import stats as S
    return S


def tcol(h, k):
    return f"fwd_{h.target}_{k}"


def need_cols(h, horizons=R.HORIZONS):
    return [h.feature] + [tcol(h, k) for k in horizons] + list(h.controls)


def valid_day_counts(F, h, mask=None):
    """Valid days (>= MIN_BARS_PER_DAY bars with feature, all targets and controls finite) -> sorted list."""
    cols = need_cols(h)
    d = F if mask is None else F[mask]
    ok = np.isfinite(d[cols].to_numpy(float)).all(axis=1)
    per = pd.Series(ok, index=d.index).groupby(d["day"].to_numpy()).sum()
    return sorted(pd.Timestamp(x) for x in per[per >= R.MIN_BARS_PER_DAY].index)


def coverage(F, seg, h):
    """dict(discovery=n, validation=n, test=n, sufficient=bool) on the fixed calendar split."""
    out = dict()
    for s in ("discovery", "validation", "test"):
        out[s] = len(valid_day_counts(F, h, (seg == s).to_numpy()))
    out["sufficient"] = all(out[s] >= R.MIN_DAYS[s] for s in ("discovery", "validation", "test"))
    return out


def late_split(F, h):
    """Own chronological split for tiers that start after discovery (sections 2): None if < MIN_LATE_DAYS."""
    days = valid_day_counts(F, h)
    info = dict(valid_days=len(days), first=str(days[0].date()) if days else None,
                last=str(days[-1].date()) if days else None)
    if len(days) < R.MIN_LATE_DAYS:
        last = days[-1] if days else pd.Timestamp.now().floor("D")
        info["eligible_from"] = str((last + pd.Timedelta(days=R.MIN_LATE_DAYS - len(days) + 1)).date())
        return None, info
    d0, v0 = days[R.MIN_DAYS["discovery"] - 1], days[R.MIN_DAYS["discovery"] + 1]
    v1 = days[R.MIN_DAYS["discovery"] + R.MIN_DAYS["validation"]]
    seg = pd.Series("embargo", index=F.index, dtype=object)
    day = pd.to_datetime(F["day"])
    seg[(day <= d0).to_numpy()] = "discovery"
    seg[((day >= v0) & (day <= v1)).to_numpy()] = "validation"
    seg[(day >= v1 + pd.Timedelta(days=2)).to_numpy()] = "test"
    return seg, info


def score_cell(P, h, k):
    S = _stats()
    y = tcol(h, k)
    r = S.panel_test(P, h.feature, y, list(h.controls), sign=h.sign)
    if "pic" not in r:
        return dict(h=k, n=r.get("n", 0))
    hc = S.hac(P, h.feature, y, list(h.controls), k)
    return dict(h=k, n=r["n"], ic=r["ic"], ic_t=r["ic_t"], pic=r["pic"], t=r["pic_t"], t_hour=r["pic_t_hour"],
                p=r["p"], blocks=r["blocks"], days=r["days"], hac_beta=hc["beta"], hac_t=hc["beta_t"])


def simes(ps):
    p = np.sort(np.asarray([x for x in ps if x is not None and np.isfinite(x)], float))
    if len(p) == 0:
        return float("nan")
    return float(np.min(p * len(p) / np.arange(1, len(p) + 1)))


def bh(p):
    p = pd.Series(p, dtype=float)
    ok = p.dropna().sort_values()
    n = len(ok)
    if n == 0:
        return pd.Series(np.nan, index=p.index)
    q = (ok * n / np.arange(1, n + 1))[::-1].cummin()[::-1].clip(upper=1.0)
    return q.reindex(p.index)


def _best(cells):
    good = [c for c in cells if c.get("t") is not None and np.isfinite(c.get("t", np.nan))]
    return max(good, key=lambda c: c["t"]) if good else None


def screen(F, seg, hyps, late=None, log=None):
    """One row (dict) per hypothesis: coverage / status, discovery cells, best cell, q, pass flags, validation."""
    rows = []
    for idx, h in enumerate(hyps + [R.BASELINE]):
        usable = R.TIERS[h.tier][1]
        frame, sg = F, seg
        row = dict(key=h.key, name=h.name, slug=h.slug, family=h.family, tier=h.tier, feature=h.feature,
                   target=h.target, sign=h.sign, controls=list(h.controls), order=idx,
                   baseline=h.key == R.BASELINE.key, statement=h.statement, formula=h.formula, live=h.live)
        if usable:
            cov = coverage(F, seg, h)
            row["coverage"] = cov
            ok = cov["sufficient"]
        else:
            if late is None:
                sg, info = None, dict(valid_days=0, eligible_from=None)
            else:
                sg, info = late_split(late, h)
            frame = late
            row["coverage"] = info
            ok = sg is not None
        if not ok:
            row["status"] = "insufficient_sample"
            rows.append(row)
            continue
        disc = frame[(sg == "discovery").to_numpy()]
        cells = [score_cell(disc, h, k) for k in R.HORIZONS]
        row["status"] = "scored"
        row["cells"] = cells
        row["p_simes"] = simes([c.get("p") for c in cells])
        b = _best(cells)
        row["best"] = b
        if b is not None:
            val = frame[(sg == "validation").to_numpy()]
            row["validation"] = score_cell(val, h, b["h"])
        row["_frame"] = "late" if not usable else "main"
        if log:
            bt = f"h={b['h']} pIC {b['pic']:+.4f} t {b['t']:+.2f}" if b else "no cell"
            log(f"  {h.key} {h.name}: {bt}")
        rows.append(row)
    scored = [r for r in rows if r["status"] == "scored" and not r["baseline"]]
    q = bh([r["p_simes"] for r in scored])
    for r, qq in zip(scored, q):
        r["q"] = float(qq) if np.isfinite(qq) else None
    for r in rows:
        if r["status"] != "scored":
            r["pass_discovery"] = r["pass_validation"] = False
            continue
        b, v = r.get("best"), r.get("validation") or dict()
        r["pass_discovery"] = bool(not r["baseline"] and b is not None and r.get("q") is not None
                                   and r["q"] <= R.FDR_Q and b["pic"] > 0 and np.isfinite(b.get("hac_t", np.nan))
                                   and b["hac_t"] > 0)
        vp, vic = v.get("p", np.nan), v.get("pic", np.nan)
        r["pass_validation"] = bool(r["pass_discovery"] and np.isfinite(vp) and vic > 0 and vp < R.VALIDATION_ALPHA)
        r["confirmed"] = bool(r["pass_validation"] and vp < R.CONFIRM_ALPHA)
    return rows


def redundancy_matrix(F, seg, keys_features, sample=R.CORR_SAMPLE, seed=R.SEED):
    """abs Spearman rho between features on discovery rows (fixed-seed sample)."""
    cols = [f for _, f in keys_features]
    d = F.loc[(seg == "discovery").to_numpy(), cols]
    if len(d) > sample:
        d = d.sample(sample, random_state=seed)
    c = d.rank().corr()
    return c.rename(index=dict((f, k) for k, f in keys_features), columns=dict((f, k) for k, f in keys_features))


def select(rows, corr=None):
    """Top-3 picks with roles (section 5 and 6). Returns (picks, notes)."""
    surv = [r for r in rows if r.get("pass_validation")]
    surv.sort(key=lambda r: (-r["best"]["t"], -(r["validation"].get("t") or -1e9), r["order"]))
    direction = [r for r in surv if r["family"] == "direction"]
    picks, notes = [], []
    if direction:
        picks.append(direction[0])

    def redundant(r):
        if corr is None:
            return None
        for p in picks:
            if r["key"] in corr.index and p["key"] in corr.columns:
                rho = corr.loc[r["key"], p["key"]]
                if np.isfinite(rho) and abs(rho) >= R.MAX_SIGNAL_CORR:
                    return f"{p['key']} (rho {rho:+.2f})"
        return None

    for r in surv:
        if r in picks:
            continue
        dup = redundant(r)
        if dup:
            r["redundant_with"] = dup
            notes.append(f"{r['key']} skipped: redundant with {dup}")
            continue
        if len(picks) < R.TOP:
            picks.append(r)
    roles = []
    taken = set()
    for i, r in enumerate(picks):
        if not direction:
            role = "none"
        elif i == 0:
            role = "direction"
        else:
            role = dict(direction="confirm", spread="filter").get(r["family"], "size")
            if role in taken:
                role = "journal"
        taken.add(role)
        roles.append(role)
    out = []
    for rank, (r, role) in enumerate(zip(picks, roles), 1):
        out.append(dict(rank=rank, key=r["key"], name=r["name"], slug=r["slug"], family=r["family"], role=role,
                        feature=r["feature"], horizon=r["best"]["h"], disc_pic=r["best"]["pic"],
                        disc_t=r["best"]["t"], q=r.get("q"), val_pic=r["validation"].get("pic"),
                        val_t=r["validation"].get("t"), val_p=r["validation"].get("p"),
                        confirmed=r.get("confirmed", False), frame=r.get("_frame", "main")))
    return out, notes


def test_ic(F, seg, hyps_by_key, picks):
    """Test-window IC of the picks at their frozen cells (report only)."""
    out = dict()
    T = F[(seg == "test").to_numpy()]
    for p in picks:
        if p.get("frame") != "main":
            continue
        out[p["key"]] = score_cell(T, hyps_by_key[p["key"]], p["horizon"])
    return out

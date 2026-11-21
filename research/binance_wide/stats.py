"""Statistics: fast partial block rank IC with day clusters, HAC slope, walk-forward by month,
event tests, Simes / BH hierarchy and the Li-Ji effective number of tests.

Conventions follow research/binance1m/stats.py (house screen: Spearman per 1-hour block of OLS
residuals on the controls, MIN_BLOCK_OBS 12), with t taken across UTC-day means of the block ICs
(day clusters) because hourly blocks within a day are not independent.
"""
import math

import numpy as np
import pandas as pd
from scipy import stats

from binance1m.stats import nw_ols
from leadlag.flow import bh

MIN_BLOCK_OBS = 12
MIN_DAYS = 5


def p_from_t(t, df, sign):
    if not np.isfinite(t):
        return np.nan
    if sign == 0:
        return float(2 * stats.t.sf(abs(t), df))
    return float(stats.t.sf(t, df))


def _resid(y, C):
    if C is None or C.shape[1] == 0:
        return y - y.mean()
    X = np.c_[np.ones(len(y)), C]
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    return y - X @ b


def clean(P, cols):
    d = P[cols].replace([np.inf, -np.inf], np.nan).dropna()
    return d


def block_ic_frame(x, y, hour, day):
    """Spearman per hour block (n >= 12) via within-block ranks; returns (block ics, block day)."""
    d = pd.DataFrame({"x": x, "y": y, "h": hour, "d": day})
    g = d.groupby("h", sort=True)
    n = g["x"].transform("size").to_numpy()
    d = d[n >= MIN_BLOCK_OBS]
    if d.empty:
        return np.array([]), np.array([])
    g = d.groupby("h", sort=True)
    rx = g["x"].rank().to_numpy()
    ry = g["y"].rank().to_numpy()
    h = d["h"].to_numpy()
    u, inv = np.unique(h, return_inverse=True)
    cnt = np.bincount(inv)
    sx, sy = np.bincount(inv, rx), np.bincount(inv, ry)
    sxx, syy, sxy = np.bincount(inv, rx * rx), np.bincount(inv, ry * ry), np.bincount(inv, rx * ry)
    cov = sxy - sx * sy / cnt
    vx, vy = sxx - sx ** 2 / cnt, syy - sy ** 2 / cnt
    ok = (vx > 1e-12) & (vy > 1e-12)
    ic = np.where(ok, cov / np.sqrt(np.where(ok, vx * vy, 1)), np.nan)
    bday = pd.Series(d["d"].to_numpy()).groupby(inv).first().to_numpy()
    return ic[ok], bday[ok]


def _summ(ics, days, sign):
    out = {"blocks": len(ics)}
    if len(ics) < 3:
        return {**out, "ic": np.nan, "t_hour": np.nan, "t": np.nan, "p": np.nan, "days": 0}
    out["ic"] = float(np.mean(ics))
    sd = ics.std(ddof=1)
    out["t_hour"] = float(out["ic"] / (sd / math.sqrt(len(ics)))) if sd > 0 else np.nan
    dm = pd.Series(ics).groupby(days).mean().to_numpy()
    out["days"] = len(dm)
    if len(dm) >= MIN_DAYS and dm.std(ddof=1) > 0:
        out["t"] = float(dm.mean() / (dm.std(ddof=1) / math.sqrt(len(dm))))
        out["p"] = p_from_t(out["t"], len(dm) - 1, sign)
    else:
        out["t"], out["p"] = np.nan, np.nan
    return out


def panel_test(P, sig, target, controls, sign=1, min_n=200):
    """Raw and partial block IC (day-cluster t), plus the HAC slope of target on the
    standardised signal and controls."""
    cols = [sig, target, "hour", "day"] + list(controls)
    d = clean(P, cols)
    if len(d) < min_n or d[sig].nunique() < 3:
        return {"n": len(d)}
    x, y = d[sig].to_numpy(float), d[target].to_numpy(float)
    raw = _summ(*block_ic_frame(x, y, d["hour"].to_numpy(), d["day"].to_numpy()), sign)
    C = d[list(controls)].to_numpy(float) if controls else None
    rx, ry = _resid(x, C), _resid(y, C)
    par = _summ(*block_ic_frame(rx, ry, d["hour"].to_numpy(), d["day"].to_numpy()), sign)
    return {"n": len(d), "ic": raw["ic"], "ic_t": raw["t"], "pic": par["ic"], "pic_t": par["t"],
            "pic_t_hour": par["t_hour"], "p": par["p"], "blocks": par["blocks"], "days": par["days"]}


def hac(P, sig, target, controls, h):
    d = clean(P, [sig, target] + list(controls))
    if len(d) < 200:
        return {"beta": np.nan, "beta_t": np.nan}
    s = d[sig].to_numpy(float)
    s = (s - s.mean()) / (s.std() or 1.0)
    X = np.c_[np.ones(len(d)), s, d[list(controls)].to_numpy(float)]
    b, se = nw_ols(d[target].to_numpy(float), X, lags=int(h) + 1)
    return {"beta": float(b[1]), "beta_t": float(b[1] / se[1]) if se[1] > 0 else np.nan}


def walk_forward(P, sig, target, controls, min_train_months=2):
    """Expanding window by calendar month: OOS dR2 (controls+signal vs controls) and OOS IC."""
    d = clean(P, [sig, target, "month"] + list(controls))
    months = sorted(d["month"].unique())
    sse_c = sse_f = sse0 = 0.0
    ics, wins = [], []
    for i in range(min_train_months, len(months)):
        tr, te = d[d["month"] < months[i]], d[d["month"] == months[i]]
        if len(te) < 200:
            continue
        mu, sd = tr[sig].mean(), tr[sig].std() or 1.0
        Ctr = np.c_[np.ones(len(tr)), tr[list(controls)].to_numpy(float)]
        Cte = np.c_[np.ones(len(te)), te[list(controls)].to_numpy(float)]
        ytr, y = tr[target].to_numpy(float), te[target].to_numpy(float)
        bc, *_ = np.linalg.lstsq(Ctr, ytr, rcond=None)
        bf, *_ = np.linalg.lstsq(np.c_[Ctr, (tr[sig] - mu) / sd], ytr, rcond=None)
        pc, pf = Cte @ bc, np.c_[Cte, (te[sig] - mu) / sd] @ bf
        sse_c += ((y - pc) ** 2).sum()
        sse_f += ((y - pf) ** 2).sum()
        sse0 += ((y - ytr.mean()) ** 2).sum()
        wins.append(((y - pf) ** 2).sum() < ((y - pc) ** 2).sum())
        r = stats.spearmanr(pf - pc, y - pc)[0]
        if np.isfinite(r):
            ics.append(r)
    if not wins:
        return {"oos_months": 0, "oos_d_r2": np.nan, "oos_ic": np.nan, "oos_frac_better": np.nan}
    return {"oos_months": len(wins), "oos_d_r2": float((sse_c - sse_f) / sse0),
            "oos_ic": float(np.mean(ics)) if ics else np.nan, "oos_frac_better": float(np.mean(wins))}


def event_test(D, sig, target, controls=(), sign=1, n_boot=2000, seed=0):
    """Across events: Spearman, OLS slope (HC3) of target on the signal (+ controls), bootstrap CI."""
    d = clean(D, [sig, target] + list(controls))
    n = len(d)
    if n < 8 or d[sig].nunique() < 3:
        return {"n": n}
    x, y = d[sig].to_numpy(float), d[target].to_numpy(float)
    C = d[list(controls)].to_numpy(float) if controls else np.empty((n, 0))
    X = np.c_[np.ones(n), x, C]
    XtX = np.linalg.pinv(X.T @ X)
    b = XtX @ X.T @ y
    u = y - X @ b
    hdiag = np.einsum("ij,jk,ik->i", X, XtX, X)
    w = u ** 2 / np.clip(1 - hdiag, 1e-6, None) ** 2
    V = XtX @ (X.T * w) @ X @ XtX
    se = math.sqrt(max(V[1, 1], 0))
    t = b[1] / se if se > 0 else np.nan
    rho = stats.spearmanr(x, y)[0]
    rng = np.random.default_rng(seed)
    bs = []
    for _ in range(n_boot):
        i = rng.integers(0, n, n)
        Xi = X[i]
        try:
            bs.append(np.linalg.lstsq(Xi, y[i], rcond=None)[0][1])
        except np.linalg.LinAlgError:
            continue
    lo, hi = np.percentile(bs, [2.5, 97.5]) if bs else (np.nan, np.nan)
    sd_x = x.std() or 1.0
    return {"n": n, "rho": float(rho), "beta": float(b[1]), "beta_sd": float(b[1] * sd_x), "t": float(t),
            "p": p_from_t(t, n - X.shape[1], sign), "boot_lo": float(lo), "boot_hi": float(hi),
            "sign_agree": float(np.mean(np.sign(x) == np.sign(y)))}


def simes(p):
    p = np.sort(np.asarray([x for x in p if np.isfinite(x)]))
    if len(p) == 0:
        return np.nan
    m = len(p)
    return float(min(1.0, np.min(m * p / np.arange(1, m + 1))))


def li_ji_meff(M):
    """Effective number of independent columns (Li & Ji 2005) of a data matrix (rows = obs)."""
    d = pd.DataFrame(M).replace([np.inf, -np.inf], np.nan)
    d = d.loc[:, d.notna().mean() > 0.5]
    if d.shape[1] < 2:
        return float(d.shape[1])
    # rank correlation by one matrix product: column ranks, centred, missing values set to the centre
    r = d.rank().to_numpy(float)
    r = r - np.nanmean(r, axis=0)
    r = np.nan_to_num(r / np.nanstd(r, axis=0))
    R = (r.T @ r) / len(r)
    R = np.nan_to_num(R)
    np.fill_diagonal(R, 1.0)
    lam = np.abs(np.linalg.eigvalsh(R))
    return float(np.sum((lam >= 1).astype(float) + (lam - np.floor(lam))))


__all__ = ["panel_test", "hac", "walk_forward", "event_test", "simes", "bh", "li_ji_meff", "p_from_t"]

"""Statistics: house screen (block rank IC, partial IC, BH, session sign vote, Bonferroni holdout),
Newey-West HAC regressions and the walk-forward by day. One-sided toward a POSITIVE effect."""
import math

import numpy as np
import pandas as pd
from scipy import stats

from leadlag.flow import bh
from leadlag.prep import HOUR_US, session_of

MIN_BLOCK_OBS = 12          # pipeline/screen.py
MIN_BLOCKS = 3
SPLIT = 0.6
EMBARGO_MIN = 60


def split(df, frac=SPLIT, embargo_min=EMBARGO_MIN):
    """(disc mask, hold mask, cut) on rows with data; same cut convention as pipeline.screen.split."""
    t = np.sort(df.loc[df["has_data"].astype(bool), "T"].to_numpy())
    cut = t[min(len(t) - 1, int(len(t) * frac))]
    disc = df["T"].to_numpy() <= cut - embargo_min * 60 * 1_000_000
    hold = df["T"].to_numpy() > cut
    return disc, hold, int(cut)


def _resid(y, C):
    if C is None or C.shape[1] == 0:
        return y - y.mean()
    X = np.c_[np.ones(len(y)), C]
    b, *_ = np.linalg.lstsq(X, y, rcond=None)
    return y - X @ b


def block_ics(x, y, block, min_obs=MIN_BLOCK_OBS):
    out = []
    d = pd.DataFrame({"x": x, "y": y, "b": block})
    for _, s in d.groupby("b", sort=True):
        if len(s) < min_obs or s["x"].nunique() < 3 or s["y"].nunique() < 3:
            continue
        r = stats.spearmanr(s["x"].to_numpy(), s["y"].to_numpy())[0]
        if np.isfinite(r):
            out.append(float(r))
    return np.array(out)


def summarise(ics):
    n = len(ics)
    if n < MIN_BLOCKS:
        return {"ic": np.nan, "t": np.nan, "p": np.nan, "blocks": n}
    m, sd = ics.mean(), ics.std(ddof=1)
    t = m / (sd / math.sqrt(n)) if sd > 0 else np.nan
    return {"ic": float(m), "t": float(t), "p": float(stats.t.sf(t, n - 1)) if np.isfinite(t) else np.nan,
            "blocks": n}


def ic_test(F, sig, target, controls):
    """Raw and partial block IC (+ per-session partial IC) of `sig` vs `target`."""
    cols = [sig, target, "T"] + list(controls)
    d = F[cols].replace([np.inf, -np.inf], np.nan).dropna()
    if len(d) < 50:
        return {"n": len(d)}
    blk = d["T"].to_numpy() // HOUR_US
    raw = summarise(block_ics(d[sig].to_numpy(), d[target].to_numpy(), blk))
    C = d[list(controls)].to_numpy(float) if controls else None
    rx, ry = _resid(d[sig].to_numpy(float), C), _resid(d[target].to_numpy(float), C)
    par = summarise(block_ics(rx, ry, blk))
    sess = session_of(d["T"].to_numpy())
    by = {}
    for s in ("asia", "london", "newyork"):
        m = sess == s
        by[s] = summarise(block_ics(rx[m], ry[m], blk[m]))
    voting = {s: v["ic"] for s, v in by.items() if v["blocks"] >= MIN_BLOCKS and np.isfinite(v["ic"])}
    return {"n": len(d), "ic": raw["ic"], "ic_t": raw["t"], "ic_p": raw["p"], "pic": par["ic"],
            "pic_t": par["t"], "pic_p": par["p"], "blocks": par["blocks"],
            "sessions_voting": len(voting), "sign_consistent": bool(voting) and all(v > 0 for v in voting.values()),
            **{f"pic_{s}": by[s]["ic"] for s in by}}


def nw_ols(y, X, lags):
    """OLS with Newey-West (Bartlett) HAC standard errors. X includes the constant."""
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    b = XtX_inv @ X.T @ y
    u = y - X @ b
    Xu = X * u[:, None]
    S = Xu.T @ Xu
    for L in range(1, lags + 1):
        w = 1 - L / (lags + 1)
        G = Xu[L:].T @ Xu[:-L]
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv * n / max(n - k, 1)
    se = np.sqrt(np.clip(np.diag(V), 0, None))
    return b, se


def hac_test(F, sig, target, controls, h):
    """Slope (target units per SD of signal) and its HAC t, controls included. Rows must be in time
    order; NaN rows are dropped, which makes the lag window approximate across gaps."""
    cols = [sig, target] + list(controls)
    d = F[cols].replace([np.inf, -np.inf], np.nan).dropna()
    if len(d) < 100:
        return {"beta": np.nan, "beta_t": np.nan, "beta_p": np.nan}
    s = d[sig].to_numpy(float)
    s = (s - s.mean()) / (s.std() or 1.0)
    X = np.c_[np.ones(len(d)), s, d[list(controls)].to_numpy(float)]
    b, se = nw_ols(d[target].to_numpy(float), X, lags=h + 1)
    t = b[1] / se[1] if se[1] > 0 else np.nan
    return {"beta": float(b[1]), "beta_t": float(t), "beta_p": float(stats.norm.sf(t)) if np.isfinite(t) else np.nan}


def walk_forward(F, sig, target, controls, min_train_days=3):
    cols = [sig, target, "T"] + list(controls)
    d = F[cols].replace([np.inf, -np.inf], np.nan).dropna()
    day = d["T"].to_numpy() // (24 * HOUR_US)
    days = np.unique(day)
    sse0 = ssec = ssef = 0.0
    wins, ics = [], []
    for i in range(min_train_days, len(days)):
        tr, te = d[day < days[i]], d[day == days[i]]
        if len(te) < 100:
            continue
        mu, sd = tr[sig].mean(), tr[sig].std() or 1.0
        Ctr = np.c_[np.ones(len(tr)), tr[list(controls)].to_numpy(float)]
        Cte = np.c_[np.ones(len(te)), te[list(controls)].to_numpy(float)]
        Ftr = np.c_[Ctr, (tr[sig].to_numpy(float) - mu) / sd]
        Fte = np.c_[Cte, (te[sig].to_numpy(float) - mu) / sd]
        ytr, y = tr[target].to_numpy(float), te[target].to_numpy(float)
        bc, *_ = np.linalg.lstsq(Ctr, ytr, rcond=None)
        bf, *_ = np.linalg.lstsq(Ftr, ytr, rcond=None)
        pc, pf = Cte @ bc, Fte @ bf
        ec, ef = ((y - pc) ** 2).sum(), ((y - pf) ** 2).sum()
        sse0 += ((y - ytr.mean()) ** 2).sum()
        ssec += ec
        ssef += ef
        wins.append(ef < ec)
        r = stats.spearmanr(pf - pc, y - pc)[0]
        if np.isfinite(r):
            ics.append(r)
    if not wins:
        return {"oos_days": 0, "oos_d_r2": np.nan, "oos_frac_better": np.nan, "oos_ic": np.nan}
    return {"oos_days": len(wins), "oos_d_r2": (ssec - ssef) / sse0,
            "oos_frac_better": float(np.mean(wins)), "oos_ic": float(np.mean(ics)) if ics else np.nan}


def welch(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    if len(a) < 3 or len(b) < 3:
        return np.nan, np.nan
    r = stats.ttest_ind(a, b, equal_var=False)
    return float(r.statistic), float(r.pvalue)


__all__ = ["split", "ic_test", "hac_test", "walk_forward", "bh", "welch", "nw_ols", "block_ics", "summarise"]

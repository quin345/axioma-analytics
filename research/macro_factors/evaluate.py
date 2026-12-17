"""Statistics for the study: block Spearman IC (weekly blocks), block t, Benjamini-Hochberg, holdout helpers."""
import numpy as np
import pandas as pd
from scipy import stats

MIN_BLOCK_ROWS = 30


def block_ic(df, feature, target):
    """Spearman IC inside each calendar week with >= MIN_BLOCK_ROWS complete rows. Returns a Series indexed by week."""
    d = df[["t", feature, target]].dropna()
    d = d.assign(week=d["t"].dt.to_period("W"))
    out = {}
    for w, g in d.groupby("week"):
        if len(g) >= MIN_BLOCK_ROWS and g[feature].nunique() > 1 and g[target].nunique() > 1:
            out[w] = stats.spearmanr(g[feature], g[target]).statistic
    return pd.Series(out, dtype=float)


def summarize(ic):
    """Mean IC over blocks, t-statistic over blocks, two-sided p (t with n-1 df), block count."""
    n = len(ic)
    if n < 3:
        return {"ic": np.nan, "t": np.nan, "p": np.nan, "blocks": n}
    mean, sd = ic.mean(), ic.std(ddof=1)
    t = mean / (sd / np.sqrt(n)) if sd > 0 else np.nan
    p = 2 * stats.t.sf(abs(t), n - 1) if np.isfinite(t) else np.nan
    return {"ic": float(mean), "t": float(t), "p": float(p), "blocks": int(n)}


def bh_adjust(p):
    """Benjamini-Hochberg q-values for an array of p-values (NaN stays NaN)."""
    p = np.asarray(p, dtype=float)
    q = np.full_like(p, np.nan)
    ok = np.isfinite(p)
    pv = p[ok]
    m = len(pv)
    if m == 0:
        return q
    order = np.argsort(pv)
    ranked = pv[order] * m / np.arange(1, m + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    adj = np.empty(m)
    adj[order] = np.minimum(ranked, 1.0)
    q[ok] = adj
    return q


def bonferroni_z(alpha, k):
    """Two-sided critical z at Bonferroni level alpha / k."""
    return stats.norm.ppf(1 - alpha / (2 * k)) if k > 0 else np.inf

"""Scoring of the predictive hypotheses (hypotheses.py) on a 1-second decision grid.

House style (pipeline/screen.py): Spearman IC per 1-hour block, t across blocks, one-sided
p in the pre-registered direction, Benjamini-Hochberg (and Holm) across the grid. Added for
incremental power:

* controls: lagged Binance returns and lagged CFD returns over 1/5/30/60 s
  (price-lead hypotheses control for lagged CFD returns only, since they ARE Binance returns);
* partial IC: block Spearman of the OLS residuals of signal and target on the controls;
* OLS slope of the target on the standardised signal plus controls, cluster-robust standard
  errors by hour (dependence from overlapping forward returns is shorter than an hour, so this
  is a HAC estimator with a 1-hour kernel-free window); its one-sided p is the one corrected;
* walk-forward out of sample by day (expanding train, >= 3 train days): OOS R^2 of
  controls-only vs controls+signal, and the OOS incremental IC;
* economics on test days: trade sign(prediction) when |prediction| is in its train top
  quintile, hold h, enter after a latency, pay half the observed CFD spread at entry and exit.
"""
import numpy as np
import pandas as pd
from scipy import stats

from .prep import US, prev_tick

MIN_BLOCK_OBS = 300
MIN_CLUSTERS = 10       # fewer hour clusters than this: no cluster-robust t is reported
WINDOWS_S = (1, 5, 30, 60)
HORIZONS_S = (1, 5, 30, 60, 300)


def control_cols(kind):
    cfd = [f"cfd_ret_{w}s" for w in WINDOWS_S]
    bn = [f"bn_ret_{w}s" for w in WINDOWS_S]
    return {"both": bn + cfd, "cfd": cfd, "bn": bn, "none": []}[kind]


# --- the decision grid ------------------------------------------------------------------

def decision_grid(iv, step_s=1, warmup_s=60):
    g = [np.arange(((a + warmup_s * US) // (step_s * US) + 1) * step_s * US, b, step_s * US)
         for a, b in iv]
    ivid = [np.full(len(x), i) for i, x in enumerate(g)]
    return np.concatenate(g).astype("int64"), np.concatenate(ivid)


def base_frame(iv, cfd, bn, step_s=1):
    """g, interval id, hour, day, lagged returns (bp) of both venues, forward returns, spreads."""
    g, ivid = decision_grid(iv, step_s)
    end = iv[ivid, 1]
    F = pd.DataFrame({"g": g, "iv": ivid, "hour": g // (3600 * US), "day": g // (86400 * US)})
    ct, cl = cfd["t_us"].to_numpy(), cfd["lmid"].to_numpy()
    bt, bl = bn["t_us"].to_numpy(), bn["lmid"].to_numpy()
    c0, b0 = prev_tick(ct, cl, g), prev_tick(bt, bl, g)
    for w in WINDOWS_S:
        F[f"cfd_ret_{w}s"] = (c0 - prev_tick(ct, cl, g - w * US)) * 1e4
        F[f"bn_ret_{w}s"] = (b0 - prev_tick(bt, bl, g - w * US)) * 1e4
    for h in HORIZONS_S:
        ok = g + h * US <= end
        F[f"cfd_fwd_{h}s"] = np.where(ok, (prev_tick(ct, cl, g + h * US) - c0) * 1e4, np.nan)
        F[f"bn_fwd_{h}s"] = np.where(ok, (prev_tick(bt, bl, g + h * US) - b0) * 1e4, np.nan)
    F["cfd_spread_bp"] = prev_tick(ct, cfd["spread"].to_numpy(), g) / np.exp(c0) * 1e4
    return F


# --- statistics ---------------------------------------------------------------------------

def _rank(x):
    return stats.rankdata(x)


def block_ic(x, y, block, min_obs=MIN_BLOCK_OBS):
    """Per-block Spearman IC -> mean, t across blocks, number of blocks."""
    d = pd.DataFrame({"x": x, "y": y, "b": block}).dropna()
    ics = []
    for _, s in d.groupby("b", sort=False):
        if len(s) < min_obs or s["x"].nunique() < 3 or s["y"].nunique() < 3:
            continue
        ics.append(stats.spearmanr(s["x"].to_numpy(), s["y"].to_numpy())[0])
    ics = np.array([v for v in ics if np.isfinite(v)])
    if len(ics) < 3:
        return np.nan, np.nan, len(ics)
    return float(ics.mean()), float(ics.mean() / (ics.std(ddof=1) / np.sqrt(len(ics)))), len(ics)


def ols(y, X):
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return beta, y - X @ beta


def cluster_se(X, u, cl):
    """Cluster-robust (by `cl`) covariance of OLS coefficients, small-sample scaled."""
    n, k = X.shape
    XtX_inv = np.linalg.pinv(X.T @ X)
    _, inv = np.unique(cl, return_inverse=True)
    G = inv.max() + 1
    S = np.zeros((G, k))
    for j in range(k):
        S[:, j] = np.bincount(inv, weights=X[:, j] * u, minlength=G)
    meat = S.T @ S
    c = G / (G - 1) * (n - 1) / (n - k)
    v = np.diag(XtX_inv @ meat @ XtX_inv * c)
    return np.sqrt(np.where(v > 0, v, np.nan)), G


def _design(F, sig, controls):
    cols = ([sig] if sig else []) + list(controls)
    X = F[cols].to_numpy(float)
    if sig:
        s = X[:, 0]
        X[:, 0] = (s - np.nanmean(s)) / (np.nanstd(s) or 1.0)
    return np.c_[np.ones(len(X)), X]


def score(F, sig, target, controls, min_obs=MIN_BLOCK_OBS):
    """Raw IC, partial IC, OLS slope + cluster t. All one-sided toward a POSITIVE effect."""
    cols = [sig, target, "hour"] + list(controls)
    d = F[cols].dropna()
    y = d[target].to_numpy(float)
    ic, ic_t, nb = block_ic(d[sig].to_numpy(), y, d["hour"].to_numpy(), min_obs)
    out = {"signal": sig, "target": target, "n": len(d), "ic": ic, "ic_t": ic_t, "n_blocks": nb,
           "ic_p": float(stats.t.sf(ic_t, nb - 1)) if np.isfinite(ic_t) else np.nan}
    if controls:
        C = np.c_[np.ones(len(d)), d[list(controls)].to_numpy(float)]
        _, ry = ols(y, C)
        _, rx = ols(d[sig].to_numpy(float), C)
        pic, pic_t, _ = block_ic(rx, ry, d["hour"].to_numpy(), min_obs)
    else:
        pic, pic_t = ic, ic_t
    out.update(pic=pic, pic_t=pic_t)
    X = _design(d, sig, controls)
    beta, u = ols(y, X)
    se, G = cluster_se(X, u, d["hour"].to_numpy())
    t = float(beta[1] / se[1]) if G >= MIN_CLUSTERS else np.nan
    out.update(beta_bp_per_sd=float(beta[1]), beta_t=t,
               beta_p=float(stats.t.sf(t, G - 1)) if np.isfinite(t) else np.nan, n_clusters=int(G))
    return out


def walk_forward(F, sig, target, controls, min_train_days=3):
    """Expanding-window OOS by day: SSE of zero / controls-only / controls+signal models."""
    cols = [sig, target, "day", "hour"] + list(controls)
    d = F[cols].dropna()
    days = np.sort(d["day"].unique())
    sse0 = ssec = ssef = 0.0
    wins, oos_ic = [], []
    for i in range(min_train_days, len(days)):
        tr, te = d[d["day"] < days[i]], d[d["day"] == days[i]]
        if len(te) < 1000:
            continue
        mu, sd = tr[sig].mean(), tr[sig].std() or 1.0
        Xc_tr = np.c_[np.ones(len(tr)), tr[list(controls)].to_numpy(float)]
        Xc_te = np.c_[np.ones(len(te)), te[list(controls)].to_numpy(float)]
        Xf_tr = np.c_[Xc_tr, (tr[sig].to_numpy(float) - mu) / sd]
        Xf_te = np.c_[Xc_te, (te[sig].to_numpy(float) - mu) / sd]
        bc, _ = ols(tr[target].to_numpy(float), Xc_tr)
        bf, _ = ols(tr[target].to_numpy(float), Xf_tr)
        y = te[target].to_numpy(float)
        pc, pf = Xc_te @ bc, Xf_te @ bf
        e0, ec, ef = (y ** 2).sum(), ((y - pc) ** 2).sum(), ((y - pf) ** 2).sum()
        sse0, ssec, ssef = sse0 + e0, ssec + ec, ssef + ef
        wins.append(ef < ec)
        r = stats.spearmanr(pf - pc, y - pc)[0]
        if np.isfinite(r):
            oos_ic.append(r)
    if not wins:
        return {"oos_days": 0}
    oos_ic = np.array(oos_ic)
    return {"oos_days": len(wins), "r2_ctrl": 1 - ssec / sse0, "r2_full": 1 - ssef / sse0,
            "d_r2": (ssec - ssef) / sse0, "frac_days_better": float(np.mean(wins)),
            "oos_ic": float(oos_ic.mean()) if len(oos_ic) else np.nan,
            "oos_ic_t": float(oos_ic.mean() / (oos_ic.std(ddof=1) / np.sqrt(len(oos_ic))))
            if len(oos_ic) > 2 else np.nan}


def economics(F, sig, h, controls, cfd, latencies_s=(0.0, 0.25, 1.0), min_train_days=3, top_q=0.8):
    """Sign strategy on walk-forward test days, non-overlapping holds of h seconds."""
    target = f"cfd_fwd_{h}s"
    cols = ["g", "iv", sig, target, "day"] + list(controls)
    d = F[cols].dropna()
    days = np.sort(d["day"].unique())
    ct, cl = cfd["t_us"].to_numpy(), cfd["lmid"].to_numpy()
    csp = (cfd["spread"] / cfd["mid"]).to_numpy() * 1e4
    rows = []
    trades = {lat: [] for lat in latencies_s}
    for i in range(min_train_days, len(days)):
        tr, te = d[d["day"] < days[i]], d[d["day"] == days[i]]
        te = te[(te["g"] // US) % h == 0]           # non-overlapping decision times
        if len(te) < 10:
            continue
        mu, sd = tr[sig].mean(), tr[sig].std() or 1.0
        Xtr = np.c_[np.ones(len(tr)), tr[list(controls)].to_numpy(float), (tr[sig] - mu) / sd]
        Xte = np.c_[np.ones(len(te)), te[list(controls)].to_numpy(float), (te[sig] - mu) / sd]
        b, _ = ols(tr[target].to_numpy(float), Xtr)
        thr = np.quantile(np.abs(Xtr @ b), top_q)
        p = Xte @ b
        sel = np.abs(p) > thr
        g = te["g"].to_numpy()[sel]
        s = np.sign(p[sel])
        for lat in latencies_s:
            t0 = g + int(lat * US)
            t1 = t0 + h * US
            gross = s * (prev_tick(ct, cl, t1) - prev_tick(ct, cl, t0)) * 1e4
            cost = (prev_tick(ct, csp, t0) + prev_tick(ct, csp, t1)) / 2
            trades[lat].append(np.c_[gross, cost])
    for lat, parts in trades.items():
        if not parts:
            continue
        a = np.concatenate(parts)
        a = a[np.isfinite(a).all(1)]
        if len(a) < 2:
            continue
        net = a[:, 0] - a[:, 1]
        rows.append({"signal": sig, "h_s": h, "latency_s": lat, "trades": len(a),
                     "gross_bp": a[:, 0].mean(), "cost_bp": a[:, 1].mean(), "net_bp": net.mean(),
                     "net_t": net.mean() / (net.std(ddof=1) / np.sqrt(len(net))),
                     "hit_gross": float((a[:, 0] > 0).mean())})
    return rows


def bh(p):
    p = np.asarray(p, float)
    q = np.full(p.shape, np.nan)
    ok = np.isfinite(p)
    pv = p[ok]
    n = len(pv)
    if n == 0:
        return q
    o = np.argsort(pv)
    r = pv[o] * n / np.arange(1, n + 1)
    r = np.minimum.accumulate(r[::-1])[::-1]
    out = np.empty(n)
    out[o] = np.minimum(r, 1)
    q[ok] = out
    return q


def holm(p):
    p = np.asarray(p, float)
    q = np.full(p.shape, np.nan)
    ok = np.isfinite(p)
    pv = p[ok]
    n = len(pv)
    if n == 0:
        return q
    o = np.argsort(pv)
    adj = np.maximum.accumulate(pv[o] * (n - np.arange(n)))
    out = np.empty(n)
    out[o] = np.minimum(adj, 1)
    q[ok] = out
    return q

"""Hayashi-Yoshida lagged covariance on asynchronous ticks (no resampling).

    HY(l) = sum_{i,j} rX_i rY_j 1{ (a_i, b_i] intersects (c_j - l, d_j - l] }

X = Binance, Y = CFD, so the X interval (a, b] is paired with Y intervals overlapping
(a + l, b + l]: l > 0 means Binance LEADS. The lead is estimated as argmax_l of the
HY correlation (Hoffmann, Rosenbaum & Yoshida 2013), and the lead-lag ratio
LLR = sum_{l>0} rho^2 / sum_{l<0} rho^2 over a symmetric uniform lag grid (Huth & Abergel 2014).

Computation. For one X interval the overlapping Y intervals are contiguous, so their summed
return telescopes: Y(first tick >= b + l) - Y(last tick <= a + l). Each lag therefore costs
two searchsorted calls, O(n log n), with no pairwise loop.

Normalisation. rho(l) = HY(l) / sqrt(RV_X RV_Y) is a scaled covariance, not a correlation: it
is not bounded by 1 (with a fast X and a slow, clean Y it exceeds 1). Its argmax and the LLR
are scale-free and are what the study uses.

Gaps. Only X intervals fully inside one joint-session interval are used, and Y returns
over intervals that leave the joint session are zeroed before cumulating, so a weekend or
rollover jump in Y never enters a sum.
"""
import numpy as np

from leadlag.prep import HOUR_US, interval_id


def _degapped_levels(t, lp, iv):
    r = np.diff(lp)
    ia = interval_id(t[:-1], iv)
    ib = interval_id(t[1:], iv)
    ok = (ia >= 0) & (ia == ib)
    r = np.where(ok, r, 0.0)
    return np.r_[0.0, np.cumsum(r)], r, ok


def hy_blocks(tx, lpx, ty, lpy, iv, lags_us, block_us=HOUR_US):
    """Per-hour-block HY cross-sums for each lag.

    Returns lags_us, H (nblocks x nlags), sxx, syy (per block), block ids.
    """
    tx = np.asarray(tx, "int64")
    ty = np.asarray(ty, "int64")
    _, rx, okx = _degapped_levels(tx, np.asarray(lpx, float), iv)
    Yc, ry, oky = _degapped_levels(ty, np.asarray(lpy, float), iv)
    a, b = tx[:-1][okx], tx[1:][okx]
    rx = rx[okx]
    bx = b // block_us
    by = ty[1:][oky] // block_us
    blocks = np.unique(np.r_[bx, by])
    ix = np.searchsorted(blocks, bx)
    iy = np.searchsorted(blocks, by)
    nb = len(blocks)
    sxx = np.bincount(ix, weights=rx * rx, minlength=nb)
    syy = np.bincount(iy, weights=ry[oky] ** 2, minlength=nb)
    H = np.zeros((nb, len(lags_us)))
    last = len(ty) - 1
    for k, l in enumerate(np.asarray(lags_us, "int64")):
        hi = np.minimum(np.searchsorted(ty, b + l, side="left"), last)
        lo = np.maximum(np.searchsorted(ty, a + l, side="right") - 1, 0)
        H[:, k] = np.bincount(ix, weights=rx * (Yc[hi] - Yc[lo]), minlength=nb)
    return np.asarray(lags_us, "int64"), H, sxx, syy, blocks


def default_lags_us():
    """50 ms steps to +-10 s (the uniform LLR grid), then 1 s steps to +-60 s."""
    fine = np.arange(-10_000, 10_001, 50) * 1000
    coarse = np.r_[np.arange(-60, -10), np.arange(11, 61)] * 1_000_000
    return np.unique(np.r_[fine, coarse]).astype("int64")


def summarize(lags_us, H, sxx, syy, n_boot=1000, seed=0, llr_windows_s=(1, 2, 10)):
    """HY correlation curve, peak lag + CI, LLR on the uniform part of the grid, with CIs."""
    rng = np.random.default_rng(seed)
    nb = len(sxx)
    rho = H.sum(0) / np.sqrt(sxx.sum() * syy.sum())
    W = rng.multinomial(nb, np.full(nb, 1 / nb), size=n_boot).astype(float)
    B = (W @ H) / np.sqrt((W @ sxx) * (W @ syy))[:, None]
    lags_s = lags_us / 1e6
    peaks = lags_s[np.argmax(B, axis=1)]
    out = {"lags_s": lags_s, "rho": rho,
           "rho_lo": np.percentile(B, 2.5, 0), "rho_hi": np.percentile(B, 97.5, 0),
           "rho0": float(rho[lags_us == 0][0]),
           "peak_lag_s": float(lags_s[np.argmax(rho)]), "peak_rho": float(rho.max()),
           "peak_ci_s": (float(np.percentile(peaks, 2.5)), float(np.percentile(peaks, 97.5))),
           "p_peak_pos": float((peaks > 0).mean()), "p_peak_neg": float((peaks < 0).mean()),
           "n_blocks": int(nb)}
    uni = (np.abs(lags_us) <= 10_000_000) & (lags_us % 50_000 == 0)
    for w in llr_windows_s:
        m = uni & (np.abs(lags_s) <= w)
        pos, neg = m & (lags_s > 0), m & (lags_s < 0)
        out[f"llr_{w}s"] = float((rho[pos] ** 2).sum() / (rho[neg] ** 2).sum())
        bv = (B[:, pos] ** 2).sum(1) / (B[:, neg] ** 2).sum(1)
        out[f"llr_{w}s_ci"] = (float(np.percentile(bv, 2.5)), float(np.percentile(bv, 97.5)))
    return out

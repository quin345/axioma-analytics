"""Cross-correlation of two return series on a regular grid, with hour-block bootstrap.

rho(k) = sum_t x_t y_{t+k} / sqrt(sum x^2 sum y^2), x = Binance, y = CFD, so k > 0 means
Binance LEADS. Returns are taken as mean zero (true to << 1% of their s.d. at these scales).

Inference. Each hour block contributes its own cross-products C_b(k), sxx_b, syy_b (pairs that
straddle two blocks are dropped: at most maxlag/len of them). A bootstrap draws blocks with
replacement and re-aggregates, giving CIs on every rho(k), on the peak lag and on the lead-lag
ratio. Hours are long relative to the dependence in returns, so this is the block bootstrap
with a 1-hour block (it is also robust to heteroskedasticity across hours, unlike a plain
Bartlett / Newey-West band at a single lag).
"""
import numpy as np


def block_xcov(x, y, block, maxlag):
    """Per-block cross-products. x, y on one grid; `block` ids are contiguous runs.

    Returns lags (ints -maxlag..maxlag), C (nblocks x nlags), sxx, syy, block ids.
    """
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    block = np.asarray(block)
    cut = np.flatnonzero(np.r_[True, block[1:] != block[:-1], True])
    lags = np.arange(-maxlag, maxlag + 1)
    C = np.zeros((len(cut) - 1, len(lags)))
    sxx = np.zeros(len(cut) - 1)
    syy = np.zeros(len(cut) - 1)
    for i in range(len(cut) - 1):
        a, b = cut[i], cut[i + 1]
        xb, yb = x[a:b], y[a:b]
        n = b - a
        nfft = 1 << int(np.ceil(np.log2(n + maxlag + 1)))
        X = np.fft.rfft(xb, nfft)
        Y = np.fft.rfft(yb, nfft)
        c = np.fft.irfft(np.conj(X) * Y, nfft)      # c[k] = sum_t x_t y_{t+k}
        K = min(maxlag, n - 1)
        pos = c[:K + 1]
        neg = c[nfft - K:][::-1] if K > 0 else np.empty(0)   # k = -1..-K
        row = np.zeros(len(lags))
        row[maxlag:maxlag + K + 1] = pos
        row[maxlag - K:maxlag] = neg[::-1]
        C[i] = row
        sxx[i] = xb @ xb
        syy[i] = yb @ yb
    return lags, C, sxx, syy, block[cut[:-1]]


def rho_from(C, sxx, syy, w=None):
    if w is None:
        return C.sum(0) / np.sqrt(sxx.sum() * syy.sum())
    return (w @ C) / np.sqrt((w @ sxx) * (w @ syy))


def llr(lags, rho, max_abs=None):
    """Huth-Abergel lead-lag ratio sum_{k>0} rho^2 / sum_{k<0} rho^2 (> 1: Binance leads)."""
    m = np.ones(len(lags), bool) if max_abs is None else (np.abs(lags) <= max_abs)
    r2 = np.asarray(rho) ** 2
    return r2[..., (lags > 0) & m].sum(-1) / r2[..., (lags < 0) & m].sum(-1)


def bootstrap(C, sxx, syy, n_boot=1000, seed=0):
    """rho curves for n_boot block-resamples (n_boot x nlags)."""
    rng = np.random.default_rng(seed)
    nb = len(sxx)
    W = rng.multinomial(nb, np.full(nb, 1 / nb), size=n_boot).astype(float)
    return (W @ C) / np.sqrt((W @ sxx) * (W @ syy))[:, None]


def summarize(lags, step_s, C, sxx, syy, n_boot=1000, seed=0, llr_windows_s=(1, 5, 60)):
    """Point curve, bootstrap bands, peak lag with CI, LLRs with CI."""
    rho = rho_from(C, sxx, syy)
    B = bootstrap(C, sxx, syy, n_boot, seed)
    peak = lags[np.argmax(rho)] * step_s
    peaks = lags[np.argmax(B, axis=1)] * step_s
    out = {
        "step_s": step_s, "lags_s": lags * step_s, "rho": rho,
        "rho_lo": np.percentile(B, 2.5, axis=0), "rho_hi": np.percentile(B, 97.5, axis=0),
        "rho0": float(rho[lags == 0][0]),
        "peak_lag_s": float(peak), "peak_rho": float(rho.max()),
        "peak_ci_s": (float(np.percentile(peaks, 2.5)), float(np.percentile(peaks, 97.5))),
        "n_blocks": int(len(sxx)),
        # share of bootstrap draws whose peak lies strictly on the Binance-leads side
        "p_peak_pos": float((peaks > 0).mean()), "p_peak_neg": float((peaks < 0).mean()),
    }
    for w in llr_windows_s:
        k = int(round(w / step_s))
        if k < 1:
            continue
        v = float(llr(lags, rho, k))
        bv = llr(lags, B, k)
        out[f"llr_{w}s"] = v
        out[f"llr_{w}s_ci"] = (float(np.percentile(bv, 2.5)), float(np.percentile(bv, 97.5)))
    return out

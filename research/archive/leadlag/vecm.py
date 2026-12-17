"""Price discovery: Johansen test, VECM, Hasbrouck information share bounds, Gonzalo-Granger CS.

Model on y_t = 1e4 * [log CFD mid, log Binance mid] (bp units) sampled every `step` seconds:

    dy_t = alpha (beta' y_{t-1} + c) + sum_i Gamma_i dy_{t-i} + e_t,   Cov(e) = Sigma

with the constant restricted to the cointegrating relation (the CFD-perp basis has a level,
roughly +$10-25, that drifts with funding). For two prices of one asset beta ~ (1, -1).

* Gonzalo-Granger component share: CS = alpha_perp / sum(alpha_perp), alpha_perp = (-a2, a1).
  The venue that does NOT error-correct gets the share.
* Hasbrouck information share: psi = common row of Xi(1) = beta_perp [alpha_perp' Gamma(1)
  beta_perp]^{-1} alpha_perp', Gamma(1) = I - sum Gamma_i. IS_j = ([psi F]_j)^2 / psi Sigma psi'
  with F the Cholesky factor of Sigma; the two variable orderings give the upper/lower bounds.

Fitted per contiguous joint-session segment (VECM needs an unbroken sample), then summarised
across segments. Non-synchronous sampling at 1 s and stale CFD quotes widen the IS bounds;
that width is itself a result (it is the share of the innovation that is contemporaneous).
"""
import numpy as np

from leadlag.prep import US, prev_tick


def information_shares(alpha, gammas, sigma):
    """IS lower/upper bounds and CS for a 2-variable VECM. `gammas` is a list of 2x2."""
    a = np.asarray(alpha, float).reshape(2)
    a_perp = np.array([-a[1], a[0]])
    b_perp = np.array([1.0, 1.0])
    G1 = np.eye(2) - (sum(gammas) if len(gammas) else np.zeros((2, 2)))
    psi = (a_perp / (a_perp @ G1 @ b_perp))
    S = np.asarray(sigma, float)
    var = psi @ S @ psi
    F = np.linalg.cholesky(S)
    is_a = (psi @ F) ** 2 / var                   # ordering (0, 1)
    P = np.array([[0, 1], [1, 0]])
    Fp = np.linalg.cholesky(P @ S @ P)
    is_b = P @ ((psi @ P @ Fp) ** 2) / var        # ordering (1, 0), mapped back
    lo = np.minimum(is_a, is_b)
    hi = np.maximum(is_a, is_b)
    cs = a_perp / a_perp.sum()
    return {"is_lo": lo, "is_hi": hi, "is_mid": (lo + hi) / 2, "cs": cs, "psi": psi}


def segment_series(cfd_t, cfd_lp, bn_t, bn_lp, iv, step_s=1.0, min_hours=2.0):
    """List of (t0, Y) for each joint-session interval at least `min_hours` long."""
    out = []
    step = int(step_s * US)
    for a, b in iv:
        if (b - a) < min_hours * 3600 * US:
            continue
        g = np.arange((a // step + 1) * step, b, step)
        y = np.c_[prev_tick(cfd_t, cfd_lp, g), prev_tick(bn_t, bn_lp, g)] * 1e4
        if np.isfinite(y).all():
            out.append((int(a), y))
    return out


def fit_segment(y, k_ar_diff=10):
    """Johansen trace test + VECM(coint_rank=1, restricted constant) on one segment."""
    from statsmodels.tsa.vector_ar.vecm import VECM, coint_johansen
    jo = coint_johansen(y, det_order=0, k_ar_diff=k_ar_diff)
    res = VECM(y, k_ar_diff=k_ar_diff, coint_rank=1, deterministic="ci").fit()
    gammas = [res.gamma[:, 2 * i:2 * i + 2] for i in range(k_ar_diff)]
    sh = information_shares(res.alpha[:, 0], gammas, res.sigma_u)
    beta = res.beta[:, 0] / res.beta[0, 0]
    return {"n": len(y), "trace_r0": float(jo.lr1[0]), "crit95_r0": float(jo.cvt[0, 1]),
            "trace_r1": float(jo.lr1[1]), "crit95_r1": float(jo.cvt[1, 1]),
            "coint": bool(jo.lr1[0] > jo.cvt[0, 1]),
            "beta2": float(beta[1]), "alpha_cfd": float(res.alpha[0, 0]),
            "alpha_bn": float(res.alpha[1, 0]),
            "is_cfd_lo": float(sh["is_lo"][0]), "is_cfd_hi": float(sh["is_hi"][0]),
            "is_bn_lo": float(sh["is_lo"][1]), "is_bn_hi": float(sh["is_hi"][1]),
            "cs_cfd": float(sh["cs"][0]), "cs_bn": float(sh["cs"][1])}


def select_lag(y, maxlags=30):
    from statsmodels.tsa.vector_ar.vecm import select_order
    o = select_order(y, maxlags=maxlags, deterministic="ci")
    return {"aic": int(o.aic), "bic": int(o.bic), "hqic": int(o.hqic)}

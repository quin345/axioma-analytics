"""Event study: how one venue responds to a large 1-second move on the other.

Events on the trigger venue A at grid time t: |A(t) - A(t - 1s)| > threshold (bp), first
grid point of a crossing, de-clustered (no event within `gap_s` after the previous one), and
the whole window [t - pre, t + post] inside one joint-session interval. Paths are sign-adjusted
by the direction of A's move and measured from t - 1 s (the start of A's move), in bp.
"""
import numpy as np

from leadlag.prep import US, interval_id, prev_tick


def detect(a_t, a_lp, iv, thr_bp, step_us=100_000, look_us=1_000_000, gap_s=30,
           pre_s=10, post_s=60):
    ev_t, ev_sgn = [], []
    for a, b in iv:
        g = np.arange((a // step_us + 1) * step_us + look_us, b, step_us)
        if len(g) == 0:
            continue
        mv = (prev_tick(a_t, a_lp, g) - prev_tick(a_t, a_lp, g - look_us)) * 1e4
        hit = np.abs(mv) > thr_bp
        start = hit & ~np.r_[False, hit[:-1]]
        last = -np.inf
        for k in np.flatnonzero(start):
            t = g[k]
            if t - last < gap_s * US or t - pre_s * US < a + look_us or t + post_s * US > b:
                continue
            ev_t.append(t)
            ev_sgn.append(np.sign(mv[k]))
            last = t
    return np.array(ev_t, "int64"), np.array(ev_sgn)


def paths(ev_t, ev_sgn, x_t, x_lp, offsets_s):
    """Signed paths (bp) of series x around the events, relative to x(t - 1 s)."""
    off = (np.asarray(offsets_s) * US).astype("int64")
    base = prev_tick(x_t, x_lp, ev_t - US)
    P = prev_tick(x_t, x_lp, (ev_t[:, None] + off[None, :]).ravel()).reshape(len(ev_t), len(off))
    return (P - base[:, None]) * 1e4 * ev_sgn[:, None]


def summarize(offsets_s, resp, trig, n_boot=None, seed=0):
    """Mean paths with 95% CIs; response as a share of the trigger's 1 s move.

    Events are de-clustered, so they are treated as independent and the CI is the normal
    one, mean +- 1.96 s.e. (an event bootstrap gives the same band and would need
    n_boot x events x offsets of memory). `n_boot` is accepted for API compatibility.
    """
    n = len(resp)
    out = {"n": n, "offsets_s": np.asarray(offsets_s)}
    if n == 0:
        return out
    mr = np.nanmean(resp, 0)
    se = np.nanstd(resp, 0, ddof=1) / np.sqrt(np.isfinite(resp).sum(0))
    out.update(resp_mean=mr, resp_lo=mr - 1.96 * se, resp_hi=mr + 1.96 * se,
               trig_mean=np.nanmean(trig, 0))
    final = mr[-1]
    off = np.asarray(offsets_s)
    for q in (0.5, 0.9):
        after = (off >= -1e-9) & (mr >= q * final) if final > 0 else np.zeros_like(off, bool)
        out[f"t{int(q * 100)}_s"] = float(off[after][0]) if after.any() else float("nan")
    k0 = int(np.argmin(np.abs(off)))
    trig0 = np.nanmean(trig[:, k0])
    out["trig_move_bp"] = float(trig0)
    out["resp_at_0_share"] = float(mr[k0] / trig0)
    out["resp_final_share"] = float(final / trig0)
    return out

"""Estimator tests on synthetic data with KNOWN lead-lag.

Run from the repo root:
    venv/bin/python -m unittest discover -s research/archive/leadlag/tests -t .
"""
import pathlib
import sys
import unittest

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))

from leadlag import prep  # noqa: E402
from research.archive.leadlag import events, hy, vecm, xcorr  # noqa: E402

US = prep.US
T0 = 1_794_960_000 * US        # 2026-11-18 00:00 UTC (rollover-free until 21:50)


def lead_lag_pair(lag_ms=300, hours=2, seed=0, rate_a=8.0, rate_b=4.0, noise_bp=0.05):
    """Latent random walk on a 10 ms grid. A observes it at Poisson times; B observes it
    `lag_ms` LATER (B(t) = latent(t - lag)) at its own Poisson times, plus observation noise."""
    rng = np.random.default_rng(seed)
    n = hours * 3600 * 100
    latent = np.cumsum(rng.normal(0, 0.3e-4, n))
    tgrid = T0 + np.arange(n) * 10_000

    def observe(rate, shift_us, noise):
        k = rng.poisson(rate * hours * 3600)
        t = np.sort(rng.integers(T0 + 60 * US, T0 + hours * 3600 * US - 60 * US, k))
        t = np.unique(t)
        idx = np.searchsorted(tgrid, t - shift_us, side="right") - 1
        return t, latent[np.clip(idx, 0, None)] + rng.normal(0, noise, len(t))

    ta, pa = observe(rate_a, 0, noise_bp * 1e-4)
    tb, pb = observe(rate_b, lag_ms * 1000, noise_bp * 1e-4)
    iv = np.array([[T0 + 60 * US, T0 + hours * 3600 * US - 60 * US]], "int64")
    return ta, pa, tb, pb, iv


class TestHayashiYoshida(unittest.TestCase):
    def test_recovers_injected_lead(self):
        ta, pa, tb, pb, iv = lead_lag_pair(lag_ms=300)
        lags = np.arange(-2000, 2001, 50) * 1000
        L, H, sxx, syy, _ = hy.hy_blocks(ta, pa, tb, pb, iv, lags)
        s = hy.summarize(L, H, sxx, syy, n_boot=200)
        self.assertAlmostEqual(s["peak_lag_s"], 0.3, delta=0.05)
        self.assertGreater(s["llr_2s"], 1.5)

    def test_reverse_roles_gives_negative_lag(self):
        ta, pa, tb, pb, iv = lead_lag_pair(lag_ms=300, seed=1)
        lags = np.arange(-2000, 2001, 50) * 1000
        L, H, sxx, syy, _ = hy.hy_blocks(tb, pb, ta, pa, iv, lags)
        s = hy.summarize(L, H, sxx, syy, n_boot=200)
        self.assertAlmostEqual(s["peak_lag_s"], -0.3, delta=0.05)
        self.assertLess(s["llr_2s"], 1 / 1.5)

    def test_zero_lag_is_symmetric(self):
        ta, pa, tb, pb, iv = lead_lag_pair(lag_ms=0, seed=2)
        lags = np.arange(-2000, 2001, 50) * 1000
        L, H, sxx, syy, _ = hy.hy_blocks(ta, pa, tb, pb, iv, lags)
        s = hy.summarize(L, H, sxx, syy, n_boot=200)
        self.assertLessEqual(abs(s["peak_lag_s"]), 0.1)
        self.assertGreater(s["llr_2s"], 0.6)
        self.assertLess(s["llr_2s"], 1.6)

    def test_matches_brute_force(self):
        rng = np.random.default_rng(3)
        tx = np.sort(rng.choice(np.arange(T0, T0 + 200 * US, 1000), 60, replace=False))
        ty = np.sort(rng.choice(np.arange(T0, T0 + 200 * US, 1000), 45, replace=False))
        px, py = np.cumsum(rng.normal(size=60)), np.cumsum(rng.normal(size=45))
        iv = np.array([[T0, T0 + 200 * US]], "int64")
        for lag in (0, 2_500_000, -4_000_000):
            _, H, _, _, _ = hy.hy_blocks(tx, px, ty, py, iv, [lag])
            brute = 0.0
            for i in range(1, 60):
                for j in range(1, 45):
                    a, b = tx[i - 1] + lag, tx[i] + lag
                    if ty[j - 1] < b and ty[j] > a:
                        brute += (px[i] - px[i - 1]) * (py[j] - py[j - 1])
            self.assertAlmostEqual(H.sum(), brute, places=8)


class TestXcorr(unittest.TestCase):
    def test_recovers_injected_lead_on_100ms_grid(self):
        ta, pa, tb, pb, iv = lead_lag_pair(lag_ms=300, rate_a=20, rate_b=20)
        G = prep.grid_returns(ta, pa, tb, pb, iv, 100_000)
        lags, C, sxx, syy, _ = xcorr.block_xcov(G["ra"], G["rb"], G["hour"], 50)
        s = xcorr.summarize(lags, 0.1, C, sxx, syy, n_boot=200)
        self.assertAlmostEqual(s["peak_lag_s"], 0.3, delta=1e-9)
        self.assertGreater(s["llr_1s"], 2)

    def test_fft_matches_direct(self):
        rng = np.random.default_rng(4)
        x, y = rng.normal(size=500), rng.normal(size=500)
        lags, C, *_ = xcorr.block_xcov(x, y, np.zeros(500, int), 7)
        for k in (-7, -3, 0, 2, 7):
            direct = sum(x[t] * y[t + k] for t in range(500) if 0 <= t + k < 500)
            self.assertAlmostEqual(C[0, lags == k][0], direct, places=8)


class TestVECM(unittest.TestCase):
    def test_leader_gets_the_information_share(self):
        rng = np.random.default_rng(6)
        n = 20000
        lead = np.cumsum(rng.normal(0, 1, n))
        follow = np.empty(n)
        follow[0] = 0
        for t in range(1, n):                     # follower error-corrects toward the leader
            follow[t] = follow[t - 1] + 0.3 * (lead[t - 1] - follow[t - 1]) + rng.normal(0, 0.2)
        y = np.c_[follow, lead]                   # same layout as the study: [CFD, Binance]
        r = vecm.fit_segment(y + 5.0 * np.r_[1, 0], k_ar_diff=2)
        self.assertTrue(r["coint"])
        self.assertGreater(r["is_bn_lo"], 0.8)
        self.assertGreater(r["cs_bn"], 0.9)
        self.assertAlmostEqual(r["beta2"], -1.0, delta=0.05)

    def test_shares_sum_to_one(self):
        sh = vecm.information_shares([-0.2, 0.05], [np.zeros((2, 2))], [[1.0, 0.3], [0.3, 2.0]])
        self.assertAlmostEqual(sh["cs"].sum(), 1.0)
        self.assertTrue(np.all(sh["is_lo"] <= sh["is_hi"] + 1e-12))
        self.assertAlmostEqual(sh["is_lo"][0] + sh["is_hi"][1], 1.0)


class TestEventsAndStats(unittest.TestCase):
    def test_event_study_sees_the_lag(self):
        """Latent = small diffusion + rare 6 bp jumps; B sees the latent 2 s after A."""
        rng = np.random.default_rng(7)
        n = 3 * 3600 * 100                                   # 10 ms steps, 3 hours
        inc = rng.normal(0, 0.02e-4, n)
        jumps = rng.choice(n, 150, replace=False)
        inc[jumps] += rng.choice([-6e-4, 6e-4], 150)
        latent = np.cumsum(inc)
        tgrid = T0 + np.arange(n) * 10_000
        t = T0 + np.arange(60 * US, 3 * 3600 * US - 60 * US, 50_000)    # both observed every 50 ms
        pa = latent[np.searchsorted(tgrid, t, side="right") - 1]
        pb = latent[np.searchsorted(tgrid, t - 2 * US, side="right") - 1]
        iv = np.array([[t[0], t[-1]]], "int64")
        et, es = events.detect(t, pa, iv, 4.0, gap_s=10, pre_s=5, post_s=10)
        self.assertGreater(len(et), 50)
        off = np.arange(-5, 10.01, 0.1)
        resp = events.paths(et, es, t, pb, off)
        trig = events.paths(et, es, t, pa, off)
        s = events.summarize(off, resp, trig, n_boot=100)
        self.assertLess(s["resp_at_0_share"], 0.2)      # B has not moved when A's move is done
        self.assertGreater(s["resp_final_share"], 0.8)  # ...and has caught up 10 s later
        self.assertAlmostEqual(s["t50_s"], 2.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the study: no-look-ahead of the feature table, as-of availability, statistics."""
import unittest

import numpy as np
import pandas as pd

from research.archive.macro_factors.evaluate import bh_adjust, bonferroni_z, block_ic, summarize
from research.archive.macro_factors.features import FEATURES, TARGETS, build


def synthetic_inputs(n_hours=24 * 60, seed=0):
    rng = np.random.default_rng(seed)
    start = pd.Timestamp("2025-01-01 00:00")
    ts_h1 = pd.date_range(start, periods=n_hours, freq="1h")
    close = 2000 * np.exp(np.cumsum(rng.normal(0, 0.001, n_hours)))
    h1 = pd.DataFrame({"ts": ts_h1, "open": close, "high": close * 1.001, "low": close * 0.999,
                       "close": close, "volume": 1})
    ts_d1 = pd.date_range(start, periods=60, freq="1D")
    d1 = pd.DataFrame({"ts": ts_d1, "open": 1, "high": 1, "low": 1, "close": 2000 + np.arange(60.0), "volume": 1})
    m1_ts = pd.date_range(start, periods=n_hours * 60, freq="1min")
    m1 = pd.DataFrame({"ts": m1_ts, "open": 1, "high": 1, "low": 1,
                       "close": np.repeat(close, 60)[:len(m1_ts)], "volume": 1})
    obs = pd.date_range(start - pd.Timedelta(days=300), periods=400, freq="1D")
    dgs = pd.DataFrame({"obs_date": obs, "value": np.linspace(3, 5, 400)})
    vix = pd.DataFrame({"obs_date": obs, "value": 15 + 5 * np.sin(np.arange(400) / 10)})
    return {"H1": h1, "D1": d1, "M1": m1, "dgs10": dgs, "vix": vix}


class NoLookAheadTests(unittest.TestCase):
    def test_features_unchanged_when_future_bars_change(self):
        inp = synthetic_inputs()
        base = build(inp)
        cut = pd.Timestamp("2025-01-20")
        changed = {k: v.copy() for k, v in inp.items()}
        # perturb everything strictly after `cut`: H1 closes, D1 bars and M1 bars opening on/after cut
        h1 = changed["H1"]
        h1.loc[h1["ts"] >= cut, ["open", "high", "low", "close"]] *= 1.5
        d1 = changed["D1"]
        d1.loc[d1["ts"] >= cut, "close"] *= 1.5
        m1 = changed["M1"]
        m1.loc[m1["ts"] >= cut, "close"] *= 1.5
        pert = build(changed)
        before = base[base["t"] < cut]
        after = pert[pert["t"] < cut]
        for f in FEATURES:
            if f in ("macro_x_ret",):
                continue
            a = before.set_index("t")[f]
            b = after.set_index("t")[f]
            a, b = a.align(b, join="inner")
            pd.testing.assert_series_equal(a, b, check_names=False, obj=f)

    def test_fred_not_used_before_next_day(self):
        inp = synthetic_inputs()
        obs = inp["dgs10"]
        d = pd.Timestamp("2025-01-10")
        # a yield value dated d is visible from d + 1 day 00:00 only
        obs.loc[obs["obs_date"] == d, "value"] = 99.0
        dec = build(inp)
        same_day = dec[(dec["t"] >= d) & (dec["t"] < d + pd.Timedelta(days=1))]["y10_level"]
        next_day = dec[(dec["t"] >= d + pd.Timedelta(days=1)) & (dec["t"] < d + pd.Timedelta(days=2))]["y10_level"]
        self.assertTrue((same_day.dropna() != 99.0).all())
        self.assertTrue((next_day.dropna() == 99.0).any())

    def test_targets_are_forward(self):
        inp = synthetic_inputs()
        dec = build(inp)
        self.assertEqual(set(TARGETS) - set(dec.columns), set())
        # the decision at t = close of bar [t-1h, t); its target is log(close at t+1h) - log(close at t)
        h1 = inp["H1"].assign(t=lambda d: d["ts"] + pd.Timedelta(hours=1)).set_index("t")["close"]
        row = dec.dropna(subset=["fwd_ret_1h"]).iloc[5]
        t = row["t"]
        expected = np.log(h1[t + pd.Timedelta(hours=1)]) - np.log(h1[t])
        self.assertAlmostEqual(row["fwd_ret_1h"], expected, places=12)


class StatTests(unittest.TestCase):
    def test_bh_matches_hand_example(self):
        q = bh_adjust([0.01, 0.04, 0.03, 0.005])
        np.testing.assert_allclose(q, [0.02, 0.04, 0.04, 0.02], atol=1e-12)

    def test_bonferroni_z(self):
        self.assertAlmostEqual(bonferroni_z(0.05, 1), 1.959963984540054, places=9)
        self.assertGreater(bonferroni_z(0.05, 4), bonferroni_z(0.05, 1))

    def test_block_ic_recovers_known_relation(self):
        rng = np.random.default_rng(1)
        t = pd.date_range("2025-01-06", periods=24 * 28, freq="1h")
        x = rng.normal(size=len(t))
        df = pd.DataFrame({"t": t, "f": x, "y": x + rng.normal(scale=0.1, size=len(t))})
        s = summarize(block_ic(df, "f", "y"))
        self.assertGreater(s["ic"], 0.9)
        self.assertEqual(s["blocks"], 4)


if __name__ == "__main__":
    unittest.main()

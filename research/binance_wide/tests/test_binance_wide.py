"""Synthetic tests (no network, no database): units, no look-ahead per family, signal recovery,
closure detection, the quote merge, the tier guard and the statistics."""
import io
import json
import tempfile
import unittest
import zipfile
import pathlib

import numpy as np
import pandas as pd
from scipy import stats as sst

from binance_wide import archive as A
from binance_wide import ctick
from binance_wide import features as Fx
from binance_wide import panel as Pn
from binance_wide import registry as R
from binance_wide import stats as S
from binance_wide import tiers
from binance_wide.own import ProxyIndex

US = 1_000_000
MIN = 60 * US
M0 = 1_767_225_600 * US // MIN          # 2026-01-01 00:00 UTC as a bucket id


def kl_frame(n, rng, m0=M0, price=4000.0):
    c = price * np.exp(np.cumsum(rng.normal(0, 2e-4, n)))
    v = rng.exponential(10, n)
    return pd.DataFrame({"close": c, "volume": v, "taker_buy_volume": v * rng.uniform(0.2, 0.8, n),
                         "count": rng.integers(10, 100, n).astype(float)}, index=m0 + np.arange(n))


def inputs(n, rng):
    m = M0 + np.arange(n)
    k = kl_frame(n, rng)
    prem = pd.DataFrame({"close": rng.normal(1e-4, 5e-5, n)}, index=m)
    flow = pd.DataFrame({c: rng.integers(0, 50, n).astype(float) for c in
                         ["n_buy", "n_sell", "ev_buy_n", "ev_sell_n"]}, index=m)
    flow["ev_buy_size"] = rng.exponential(5, n)
    flow["ev_sell_size"] = rng.exponential(5, n)
    flow["big_signed"] = rng.normal(0, 3, n)
    flow["sweep_signed"] = rng.normal(0, 2, n)
    flow["qty"] = rng.exponential(20, n)
    ft = (np.arange(M0 * MIN, (M0 + n) * MIN, 4 * 3600 * US))
    fund = pd.DataFrame({"t_us": ft, "rate": rng.normal(1e-4, 5e-5, len(ft))})
    mt = np.arange(M0 * MIN, (M0 + n) * MIN, 5 * MIN)
    met = pd.DataFrame({"t_us": mt, "oi": 1000 * np.exp(np.cumsum(rng.normal(0, 1e-3, len(mt)))),
                        "top_ls_sum": rng.uniform(0.8, 1.2, len(mt)), "ls_count": rng.uniform(0.8, 1.2, len(mt)),
                        "taker_ls_vol": rng.uniform(0.8, 1.2, len(mt))})
    bt = np.arange(M0 * MIN, (M0 + n) * MIN, 30 * US)
    rows = []
    for p in (-2.0, -1.0, -0.2, 0.2, 1.0, 2.0):
        rows.append(pd.DataFrame({"t_us": bt, "pct": p, "depth": rng.uniform(100, 200, len(bt)), "notional": 0.0}))
    bd = pd.concat(rows, ignore_index=True)
    closes = {s: kl_frame(n, rng, price=30.0)["close"].to_numpy() for s in Pn.CROSS}
    return m, k, flow, prem, fund, met, bd, closes


class Units(unittest.TestCase):
    def _zip(self, text):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("x.csv", text)
        p = pathlib.Path(tempfile.mkdtemp()) / "x.zip"
        p.write_bytes(b.getvalue())
        return A._csv_bytes(p)

    def test_klines_header_and_headerless(self):
        row = "1767225600000,1,2,0.5,1.5,10,1767225659999,15,3,4,6,0\n"
        h = ",".join(A.b1.KLINE_COLS) + "\n"
        a = A.parse_klines(self._zip(h + row))
        b = A.parse_klines(self._zip(row))
        self.assertEqual(a["open_us"].iloc[0], 1767225600000 * 1000)
        pd.testing.assert_frame_equal(a, b)

    def test_klines_reject_microseconds(self):
        row = "1767225600000000,1,2,0.5,1.5,10,1767225659999000,15,3,4,6,0\n"
        with self.assertRaises(ValueError):
            A.parse_klines(self._zip(row))

    def test_aggtrades_ms_and_side(self):
        h = ",".join(A.AGG_COLS) + "\n"
        d = A.parse_aggtrades(self._zip(h + "1,4000,1,1,2,1767225600123,true\n2,4001,2,3,3,1767225600124,false\n"))
        self.assertEqual(list(d["t_us"]), [1767225600123000, 1767225600124000])
        self.assertEqual(list(d["side"]), [-1, 1])
        self.assertEqual(list(d["n_fills"]), [2, 1])
        with self.assertRaises(ValueError):
            A.parse_aggtrades(self._zip(h + "1,4000,1,1,2,1767225600,true\n"))   # seconds

    def test_bookdepth_text_to_us(self):
        d = A._parse_bookdepth(self._zip("timestamp,percentage,depth,notional\n2026-01-01 00:00:05,-1.00,10,1\n"))
        self.assertEqual(int(d["t_us"].iloc[0]), (1767225600 + 5) * US)

    def test_periods(self):
        p = A.periods("2025-12-11", "2026-02-03")
        self.assertEqual(p[0], "2025-12-11")
        self.assertIn("2026-01", p)
        self.assertEqual(p[-1], "2026-02-03")


class NoLookAhead(unittest.TestCase):
    """Perturb every input stamped after the decision cut-off of bucket i0 and check that no feature at
    i0 changes (bucket inputs: buckets > i0; stamped rows: available after A(i0))."""

    def test_every_family(self):
        rng = np.random.default_rng(1)
        n = 3000
        m, k, flow, prem, fund, met, bd, closes = inputs(n, rng)
        F0 = Fx.build(m, k, flow, prem, fund, met, bd, closes)
        i0 = 2500
        A0 = Fx.decision_A(m[i0:i0 + 1])[0]
        k2, flow2, prem2 = k.copy(), flow.copy(), prem.copy()
        k2.iloc[i0 + 1:] = k2.iloc[i0 + 1:] * 1.7
        flow2.iloc[i0 + 1:] = flow2.iloc[i0 + 1:] * 3 + 1
        prem2.iloc[i0 + 1:] = prem2.iloc[i0 + 1:] + 0.01
        fund2 = fund.copy()
        fund2.loc[fund2["t_us"] > A0, "rate"] += 0.01
        met2 = met.copy()
        late = met2["t_us"] + Fx.METRICS_WINDOW_US + Fx.METRICS_PAD_US > A0
        met2.loc[late, ["oi", "top_ls_sum", "ls_count", "taker_ls_vol"]] *= 2
        bd2 = bd.copy()
        bd2.loc[(bd2["t_us"] + US > A0) & (bd2["pct"] < 0), "depth"] *= 5
        closes2 = {s: np.r_[c[:i0 + 1], c[i0 + 1:] * 1.5] for s, c in closes.items()}
        F1 = Fx.build(m, k2, flow2, prem2, fund2, met2, bd2, closes2)
        a, b = F0.iloc[: i0 + 1], F1.iloc[: i0 + 1]
        for c in F0.columns:
            np.testing.assert_allclose(a[c].to_numpy(float), b[c].to_numpy(float), rtol=1e-6, atol=1e-6,
                                       equal_nan=True, err_msg=c)
        # and the perturbation is visible later (the test has teeth)
        self.assertFalse(np.allclose(F0["bn_ret_1m"].iloc[i0 + 1:i0 + 5], F1["bn_ret_1m"].iloc[i0 + 1:i0 + 5]))
        self.assertFalse(np.allclose(F0["depth_imb_1"].iloc[i0 + 5:i0 + 9].astype(float),
                                     F1["depth_imb_1"].iloc[i0 + 5:i0 + 9].astype(float)))

    def test_metrics_row_not_used_before_its_window_ends(self):
        rng = np.random.default_rng(9)
        n = 3000
        m, k, flow, prem, fund, met, bd, closes = inputs(n, rng)
        X = int(met["t_us"].iloc[500])
        met2 = met.copy()
        met2.loc[met2["t_us"] == X, "taker_ls_vol"] *= 50
        a = Fx.metrics_features(m, met, k["close"].to_numpy(), np.zeros(n, bool))["taker_ls_z"]
        b = Fx.metrics_features(m, met2, k["close"].to_numpy(), np.zeros(n, bool))["taker_ls_z"]
        A = Fx.decision_A(m)
        changed = ~np.isclose(a, b, equal_nan=True)
        self.assertTrue(changed.any())
        self.assertTrue(np.all(A[changed] >= X + 5 * MIN + 60 * US))

    def test_own_dependent_and_targets(self):
        rng = np.random.default_rng(2)
        n = 2000
        m, k, flow, prem, fund, met, bd, closes = inputs(n, rng)
        F = Fx.build(m, k, flow, prem, fund, met, bd, closes)
        idx = k["close"].to_numpy() * np.exp(rng.normal(0, 1e-4, n))
        own = ProxyIndex(m, idx)
        od, ctr = Pn.own_dependent(F, own, idx)
        i0 = 1500
        idx2 = np.r_[idx[:i0 + 1], idx[i0 + 1:] * 1.3]
        own2 = ProxyIndex(m, idx2)
        od2, ctr2 = Pn.own_dependent(F, own2, idx2)
        for c in list(od) + list(ctr):
            x, y = (od.get(c, ctr.get(c)))[: i0 + 1], (od2.get(c, ctr2.get(c)))[: i0 + 1]
            if c == "seas_vol":           # same-hour mean over PREVIOUS days only
                continue
            np.testing.assert_allclose(x, y, equal_nan=True, err_msg=c)
        # targets at i0 use only buckets >= i0 + 1 (skip) -> they change; at i0 - 70 (h <= 60) they do not
        t1, t2 = own.targets((1, 5, 15, 60)), own2.targets((1, 5, 15, 60))
        for c in t1:
            np.testing.assert_allclose(t1[c][: i0 - 70], t2[c][: i0 - 70], equal_nan=True, err_msg=c)
        self.assertFalse(np.isclose(t1["ret_1"][i0 - 1], t2["ret_1"][i0 - 1]))

    def test_seasonal_vol_uses_previous_days(self):
        from binance_wide.own import _seas
        m = M0 + np.arange(1440 * 10)
        a = np.ones(len(m))
        a[-1440:] = 100.0                       # last day: huge
        s = _seas(a, m)
        self.assertTrue(np.all(s[-1440:][np.isfinite(s[-1440:])] == 1.0))


class Live(unittest.TestCase):
    def test_live_features_no_look_ahead(self):
        from binance_wide import live
        rng = np.random.default_rng(10)
        m = M0 + np.arange(200)
        t = np.sort(rng.integers(m[0] * MIN, (m[-1] + 1) * MIN, 20000))
        l2 = pd.DataFrame({"t_us": t, "mlofi": rng.normal(size=len(t)), "depth_imb": rng.uniform(-1, 1, len(t)),
                           "micro_dev": rng.normal(size=len(t))})
        bt = pd.DataFrame({"t_us": t, "bid_px": 4000 + rng.normal(size=len(t)), "ask_px": 4000.5 + rng.normal(size=len(t)) * 0})
        bt["ask_px"] = bt["bid_px"] + rng.uniform(0.01, 0.5, len(t))
        a = live.bucket_features(m, l2, bt)
        i0 = 150
        A0 = Fx.decision_A(m[i0:i0 + 1])[0]
        l2b, btb = l2.copy(), bt.copy()
        late = l2b["t_us"] > A0
        l2b.loc[late, ["mlofi", "depth_imb", "micro_dev"]] *= -3
        btb.loc[late, "ask_px"] += 1
        b = live.bucket_features(m, l2b, btb)
        for c in a.columns:
            if c == "l2_mlofi_1m":      # bucket sums: buckets <= i0 only
                np.testing.assert_allclose(a[c].iloc[:i0 + 1], b[c].iloc[:i0 + 1], err_msg=c)
            else:
                np.testing.assert_allclose(a[c].iloc[:i0 + 1], b[c].iloc[:i0 + 1], equal_nan=True, err_msg=c)


class Closures(unittest.TestCase):
    def test_detect_weekend_and_breaks(self):
        rng = np.random.default_rng(3)
        n = 1440 * 9
        m = M0 + np.arange(n)
        idx = 4000 * np.exp(np.cumsum(rng.normal(0, 1e-4, n)))
        frozen = np.zeros(n, bool)
        for d in range(9):
            frozen[d * 1440 + 22 * 60: d * 1440 + 23 * 60] = True    # daily break 22:00-23:00
        frozen[3 * 1440 + 22 * 60: 5 * 1440 + 23 * 60] = True        # a weekend
        for i in np.flatnonzero(frozen):
            idx[i] = idx[i - 1]
        own = ProxyIndex(m, idx, schedule=False)
        dur = [(c["t_open"] - c["t_close"]) / 3.6e9 for c in own.cl]
        self.assertEqual(sum(d >= 24 for d in dur), 1)
        self.assertEqual(sum(d < 24 for d in dur), 6)
        self.assertTrue(all(abs(d - 1.0) < 0.05 for d in dur if d < 24))
        # no panel row inside a closure or within 10 min of one
        for c in own.cl:
            a = np.searchsorted(m, c["m_close"] - 10)
            b = np.searchsorted(m, c["m_open"] + 10, side="right")
            self.assertFalse(own.open_[a:b].any())

    def test_schedule(self):
        from binance_wide.own import schedule_closed
        # week of Mon 2026-01-12 .. Sun 2026-01-18 (EST = UTC-5): 4 daily breaks + 1 weekend
        m = (pd.Timestamp("2026-01-12").value // 1000) // MIN + np.arange(7 * 1440 + 600)
        idx = 4000 + np.cumsum(np.random.default_rng(0).normal(0, 0.1, len(m)))
        own = ProxyIndex(m, idx)
        dur = sorted((c["t_open"] - c["t_close"]) / 3.6e9 for c in own.cl)
        self.assertEqual(len(dur), 5)
        self.assertAlmostEqual(dur[0], 1.0)
        self.assertAlmostEqual(dur[-1], 49.0)
        first = pd.Timestamp(own.cl[0]["t_close"], unit="us")
        self.assertEqual((first.hour, first.minute), (22, 0))           # 17:00 New York in January
        self.assertTrue(schedule_closed(np.array([(pd.Timestamp("2026-07-15 21:30").value // 1000) // MIN]))[0])

    def test_closure_features_end_at_reopen(self):
        rng = np.random.default_rng(4)
        n = 1440 * 3
        m, k, flow, prem, fund, met, bd, closes = inputs(n, rng)
        idx = k["close"].to_numpy().copy()
        idx[1440 + 22 * 60: 1440 + 23 * 60] = idx[1440 + 22 * 60 - 1]
        own = ProxyIndex(m, idx, schedule=False)
        F = Fx.build(m, k, flow, prem, fund, met, bd, closes)
        X = {"vol": k["volume"].to_numpy(), "tbv": k["taker_buy_volume"].to_numpy(), "closes": closes}
        s, e = "2026-01-01", "2026-01-03"
        D = Pn.closures(m, F, X, own, s, e)
        self.assertEqual(len(D), 1)
        t1 = int(D["t_open"].iloc[0])
        k2 = k.copy()
        k2.loc[k2.index >= t1 // MIN, ["close", "volume", "taker_buy_volume"]] *= 1.2
        F2 = Fx.build(m, k2, flow, prem, fund, met, bd, closes)
        X2 = {"vol": k2["volume"].to_numpy(), "tbv": k2["taker_buy_volume"].to_numpy(), "closes": closes}
        D2 = Pn.closures(m, F2, X2, own, s, e)
        for c in ("cl_bn_ret", "cl_bn_rv", "cl_tfi"):
            self.assertAlmostEqual(D[c].iloc[0], D2[c].iloc[0], places=9, msg=c)


class Quotes(unittest.TestCase):
    def test_asof_merge(self):
        bid = pd.DataFrame({"t_us": [10, 30, 50], "price": [1.0, 1.1, 1.2]})
        ask = pd.DataFrame({"t_us": [20, 30, 60], "price": [1.5, 1.6, 1.15]})
        q = ctick.merge_quotes(bid, ask)
        # t=10 has no ask yet; t=60 is crossed (bid 1.2 > ask 1.15) and dropped
        self.assertEqual(list(q["t_us"]), [20, 30, 50])
        self.assertEqual(list(q["bid"]), [1.0, 1.1, 1.2])
        self.assertEqual(list(q["ask"]), [1.5, 1.6, 1.6])


class Guard(unittest.TestCase):
    def test_tier_b_blocked(self):
        tiers.guard("2026-11-20 23:59:59", "proxy")
        with self.assertRaises(tiers.TierViolation):
            tiers.guard("2026-11-21", "explore")
        with self.assertRaises(tiers.TierViolation):
            tiers.guard_day_inclusive("2026-11-21", "cfd")
        tiers.guard("2027-01-01", "confirm")

    def test_seal_hash(self):
        seal = tiers.load_seal("confirm_v1.json")
        self.assertEqual(seal["k_total"], R.K_CONFIRM)
        self.assertLessEqual(len(seal["hypotheses"]), R.K_CONFIRM)
        self.assertFalse(tiers.confirm_allowed(seal, today=pd.Timestamp("2026-12-01").date()))

    def test_registry(self):
        keys = [h.key for h in R.HYPOTHESES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreaterEqual(len(keys), 40)
        self.assertEqual({h.family for h in R.HYPOTHESES}, set(R.FAMILIES))


class Stats(unittest.TestCase):
    def test_block_ic_matches_scipy(self):
        rng = np.random.default_rng(5)
        n = 600
        x, y = rng.normal(size=n), rng.normal(size=n)
        hour = np.repeat(np.arange(10), 60)
        ic, _ = S.block_ic_frame(x, y, hour, hour // 5)
        ref = [sst.spearmanr(x[hour == h], y[hour == h])[0] for h in range(10)]
        np.testing.assert_allclose(ic, ref, atol=1e-10)

    def test_signal_recovery(self):
        rng = np.random.default_rng(6)
        n = 40 * 24 * 60
        f = rng.normal(size=n)
        c = rng.normal(size=n)
        y = 0.08 * f + 0.5 * c + rng.normal(size=n)
        P = pd.DataFrame({"f": f, "c": c, "y": y, "hour": np.arange(n) // 60, "day": np.arange(n) // 1440})
        r = S.panel_test(P, "f", "y", ("c",), 1)
        self.assertGreater(r["pic"], 0.05)
        self.assertLess(r["p"], 1e-6)
        r2 = S.panel_test(P.assign(f=-f), "f", "y", ("c",), 1)
        self.assertGreater(r2["p"], 0.99)
        r0 = S.panel_test(P.assign(f=-f), "f", "y", ("c",), 0)
        self.assertLess(r0["p"], 1e-6)
        # null: no signal
        rn = S.panel_test(P.assign(f=rng.normal(size=n)), "f", "y", ("c",), 1)
        self.assertGreater(rn["p"], 0.001)

    def test_event_test(self):
        rng = np.random.default_rng(7)
        x = rng.normal(size=200)
        D = pd.DataFrame({"x": x, "y": 0.5 * x + rng.normal(size=200)})
        r = S.event_test(D, "x", "y")
        self.assertGreater(r["t"], 4)
        self.assertLess(r["boot_lo"], r["beta"])
        self.assertGreater(r["boot_hi"], r["beta"])

    def test_simes_and_meff(self):
        self.assertAlmostEqual(S.simes([0.01, 0.5, 0.9]), 0.03)
        rng = np.random.default_rng(8)
        a = rng.normal(size=(2000, 1))
        M = np.c_[a, a, a, rng.normal(size=(2000, 3))]
        self.assertTrue(3.5 < S.li_ji_meff(M) < 4.5)


if __name__ == "__main__":
    unittest.main()

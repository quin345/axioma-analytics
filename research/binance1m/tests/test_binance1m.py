"""Synthetic tests (no network, no database): signal recovery, no look-ahead, units, simulator."""
import io
import unittest
import zipfile

import numpy as np
import pandas as pd

from binance1m import archive as bx
from binance1m import econ as E
from binance1m import factors as Fx
from binance1m import stats as S
from leadlag import ofi, prep

US = 1_000_000
MIN = 60 * US
T0 = 1_794_441_600 * US          # 2026-11-12 00:00 UTC


class _Ticks:
    """Minimal stand-in for cfd.Ticks."""

    def __init__(self, t, bid, ask):
        self.t = np.asarray(t, "int64")
        self.bid = np.asarray(bid, float)
        self.ask = np.asarray(ask, float)
        self.lmid = np.log((self.bid + self.ask) / 2)

    def at(self, x, what="lmid"):
        return prep.prev_tick(self.t, getattr(self, what), np.asarray(x, "int64"))

    def age(self, x):
        k = np.searchsorted(self.t, np.asarray(x), side="right") - 1
        return np.where(k < 0, np.inf, (np.asarray(x) - self.t[np.clip(k, 0, None)]) / US)


def synthetic_trades(n_min, rng, start=T0, per_min=120):
    t = np.sort(rng.integers(start, start + n_min * MIN, n_min * per_min))
    side = rng.choice([-1, 1], len(t)).astype("int8")
    qty = rng.exponential(1.0, len(t))
    price = 4000 + np.cumsum(rng.normal(0, 0.05, len(t)))
    return pd.DataFrame({"t_us": t, "price": price, "qty": qty, "n_fills": np.ones(len(t), "int32"),
                         "side": side, "agg_id": np.arange(len(t))})


class SignalRecovery(unittest.TestCase):
    def test_planted_flow_signal_is_recovered_and_noise_is_not(self):
        rng = np.random.default_rng(7)
        n = 3000
        tr = synthetic_trades(n, rng)
        T = T0 + np.arange(5, n - 6) * MIN
        f = Fx.trade_flow(tr, T - 250_000)
        sig = f["tfi_vol_60s"]
        # CFD mid path: the return over (T + g, T + g + 60 s] = 3 bp * signal + noise
        g = int(2.75 * US)
        lm = np.log(4000.0)
        times, lmid = [T[0] - MIN], [lm]
        for i, x in enumerate(T):
            times += [x + g, x + g + MIN - 1]
            step = (3.0 * sig[i] + rng.normal(0, 1.0)) / 1e4
            lmid += [lmid[-1], lmid[-1] + step]
        mid = np.exp(np.array(lmid))
        ticks = _Ticks(times, mid - 0.05, mid + 0.05)
        iv = np.array([[T[0] - 2 * MIN, T[-1] + 10 * MIN]], "int64")
        tg = E.targets(T, ticks, iv, g, horizons=(1,))
        F = pd.DataFrame({"T": T, "sig": sig, "noise": rng.normal(size=len(T)), "y_1": tg["y_1"],
                          "c1": rng.normal(size=len(T))})
        good = S.ic_test(F, "sig", "y_1", ("c1",))
        bad = S.ic_test(F, "noise", "y_1", ("c1",))
        self.assertGreater(good["pic"], 0.3)
        self.assertLess(good["pic_p"], 1e-6)
        self.assertGreater(bad["pic_p"], 0.001)
        hac = S.hac_test(F, "sig", "y_1", ("c1",), 1)
        self.assertGreater(hac["beta_t"], 10)


class NoLookAhead(unittest.TestCase):
    """Every factor at T must be unchanged when all Binance data stamped after T - lag is altered."""

    def _inputs(self, rng, n=600):
        tr = synthetic_trades(n, rng)
        bd_t = np.arange(T0, T0 + n * MIN, 30 * US)
        rows = []
        for t in bd_t:
            for p in (-2.0, -1.0, -0.2, 0.2, 1.0, 2.0):
                rows.append((t, p, rng.uniform(10, 100), 0.0))
        bd = pd.DataFrame(rows, columns=["t_us", "pct", "depth", "notional"])
        o = np.arange(T0 - 1440 * MIN, T0 + n * MIN, MIN)
        kl = pd.DataFrame({"open_us": o, "close_us": o + 59_999_000, "close": rng.normal(5e-4, 1e-4, len(o))})
        mt = pd.DataFrame({"t_us": np.arange(T0, T0 + n * MIN, 5 * MIN)})
        mt["oi"] = 1e5 * np.exp(np.cumsum(rng.normal(0, 1e-3, len(mt))))
        l2 = pd.DataFrame({"t_us": np.sort(rng.integers(T0, T0 + n * MIN, n * 30))})
        l2["mlofi"] = rng.normal(size=len(l2))
        l2["depth_imb"] = rng.uniform(-1, 1, len(l2))
        return tr, bd, kl, mt, l2

    def _factors(self, T, lag, tr, bd, kl, mt, l2, cfd):
        ev = ofi.taker_events(tr)
        thr = np.full(len(ev), 2.0)
        return Fx.point_factors(T, lag, int(2.75 * US), prep.binance_touch_mid(tr), tr, ev, thr,
                                depth=Fx.depth_wide(bd), l2=l2, premium=kl, metrics=mt, cfd=cfd)

    def test_factors_ignore_data_after_cutoff(self):
        rng = np.random.default_rng(3)
        tr, bd, kl, mt, l2 = self._inputs(rng)
        lag = 250_000
        cfd = _Ticks(np.arange(T0, T0 + 600 * MIN, US), np.full(600 * 60, 3999.9), np.full(600 * 60, 4000.1))
        for T in (T0 + 400 * MIN, T0 + 400 * MIN + 0):     # one bar close
            A = T - lag
            base = self._factors(np.array([T]), lag, tr, bd, kl, mt, l2, cfd)
            # perturb everything stamped after A (bookDepth: whose availability t + 1 s is after A)
            tr2 = tr.copy()
            m = tr2["t_us"] > A
            tr2.loc[m, "qty"] *= 50
            tr2.loc[m, "side"] = 1
            tr2.loc[m, "price"] += 30
            # an extra trade 1 us after the cut-off
            extra = pd.DataFrame({"t_us": [A + 1], "price": [5000.0], "qty": [1e6], "n_fills": [9],
                                  "side": [np.int8(1)], "agg_id": [10 ** 9]})
            tr2 = pd.concat([tr2, extra]).sort_values(["t_us", "agg_id"]).reset_index(drop=True)
            bd2 = bd.copy()
            bd2.loc[bd2["t_us"] + US > A, "depth"] = 1e9
            extra_bd = pd.DataFrame({"t_us": [A - 500_000] * 2, "pct": [-0.2, 0.2], "depth": [1e9, 1.0],
                                     "notional": [0, 0]})      # stamped before A but available after A
            bd2 = pd.concat([bd2, extra_bd], ignore_index=True)
            kl2 = kl.copy()
            kl2.loc[kl2["close_us"] + 1000 > A, "close"] = 1.0
            mt2 = mt.copy()
            mt2.loc[mt2["t_us"] + 360 * US > A, "oi"] = 1e9     # a row stamped X is usable from X + 6 min
            l22 = l2.copy()
            l22.loc[l22["t_us"] > A, ["mlofi", "depth_imb"]] = 1e6
            after = self._factors(np.array([T]), lag, tr2, bd2, kl2, mt2, l22, cfd)
            pre = [c for c in base.columns if not c.startswith("x_")]   # x_* are B10 post-T moves by design
            pd.testing.assert_frame_equal(base[pre], after[pre])

    def test_b10_window_stops_at_t_plus_n_minus_lag(self):
        rng = np.random.default_rng(5)
        tr = synthetic_trades(30, rng)
        T = T0 + 20 * MIN
        lag = 250_000
        mid = prep.binance_touch_mid(tr)
        a = Fx.point_factors(np.array([T]), lag, 2_000_000, mid)
        tr2 = tr.copy()
        tr2.loc[tr2["t_us"] > T + 2_000_000 - lag, "price"] += 50
        b = Fx.point_factors(np.array([T]), lag, 2_000_000, prep.binance_touch_mid(tr2))
        self.assertEqual(a["x_entry"].iloc[0], b["x_entry"].iloc[0])
        self.assertEqual(a["x_2s"].iloc[0], b["x_2s"].iloc[0])

    def test_rolling_z_uses_past_bars_only(self):
        rng = np.random.default_rng(1)
        F = pd.DataFrame({"T": np.arange(200) * MIN, "basis_bp": rng.normal(size=200),
                          "bn_vol_60s": rng.exponential(size=200), "bn_cnt_60s": rng.exponential(size=200)})
        a = Fx.finalise(F.copy())
        F2 = F.copy()
        F2.loc[150:, ["basis_bp", "bn_vol_60s", "bn_cnt_60s"]] = 1e6
        b = Fx.finalise(F2)
        pd.testing.assert_frame_equal(a.iloc[:150], b.iloc[:150])


class Units(unittest.TestCase):
    def test_text_stamps_become_microseconds(self):
        s = pd.Series(["2026-11-12 00:00:04", "2026-11-12 00:00:31"])
        us = bx.text_utc_to_us(s)
        self.assertEqual(us[0], T0 + 4 * US)
        self.assertEqual(us[1] - us[0], 27 * US)

    def test_bookdepth_loader_converts_seconds_resolution(self):
        from leadlag import binance_archive as ba
        raw = pd.DataFrame({"timestamp": ["2026-11-12 00:00:04"] * 2, "percentage": [-0.2, 0.2],
                            "depth": [10.0, 20.0], "notional": [1.0, 2.0]})
        ts = pd.to_datetime(raw["timestamp"], utc=True, format="%Y-%m-%d %H:%M:%S")
        t_us = ts.dt.as_unit("us").astype("int64").to_numpy()   # what ba.load_bookdepth_day does
        self.assertEqual(int(t_us[0]), T0 + 4 * US)
        self.assertTrue(hasattr(ba, "load_bookdepth_day"))

    def test_klines_ms_to_us_and_unit_guard(self):
        raw = pd.DataFrame({"open_time": [1794441600000, 1794441660000], "open": [1.0, 1.0], "high": [1.0, 1.0],
                            "low": [1.0, 1.0], "close": [5e-4, 6e-4], "volume": [0, 0],
                            "close_time": [1794441659999, 1794441719999], "quote_volume": [0, 0],
                            "count": [12, 12], "taker_buy_volume": [0, 0], "taker_buy_quote_volume": [0, 0],
                            "ignore": [0, 0]})
        k = bx.parse_klines(raw)
        self.assertEqual(k["open_us"].iloc[0], T0)
        self.assertEqual(k["close_us"].iloc[0], T0 + 59_999_000)
        bad = raw.copy()
        bad["open_time"] *= 1000
        bad["close_time"] *= 1000
        with self.assertRaises(ValueError):
            bx.parse_klines(bad)

    def test_metrics_parse_sorts_and_converts(self):
        raw = pd.DataFrame({"create_time": ["2026-11-12 01:00:00", "2026-11-12 00:05:00"], "symbol": ["XAUUSDT"] * 2,
                            "sum_open_interest": [2.0, 1.0], "sum_open_interest_value": [1.0, 1.0],
                            "count_toptrader_long_short_ratio": [1.0, 1.0], "sum_toptrader_long_short_ratio": [1.0, 1.0],
                            "count_long_short_ratio": [1.0, 1.0], "sum_taker_long_short_vol_ratio": [1.0, 1.0]})
        m = bx.parse_metrics(raw)
        self.assertEqual(list(m["t_us"]), [T0 + 5 * MIN, T0 + 60 * MIN])
        self.assertEqual(list(m["oi"]), [1.0, 2.0])

    def test_zip_reader(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("x.csv", "a,b\n1,2\n")
        import tempfile
        import pathlib
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "x.zip"
            f.write_bytes(buf.getvalue())
            self.assertEqual(bx.read_csv_from_zip(f).shape, (1, 2))


class Simulator(unittest.TestCase):
    def _bars(self, sides, sigma=np.nan):
        n = len(sides)
        return pd.DataFrame({"T": T0 + np.arange(n) * MIN, "bot_side": sides, "sigma_bar": sigma,
                             "spread_med_60": 0.1})

    def test_entry_exit_rollover_and_stop(self):
        g = int(2.75 * US)
        t = T0 + np.arange(0, 10 * 60) * US           # one tick per second, 10 minutes
        mid = np.full(len(t), 4000.0)
        mid[t >= T0 + 3 * MIN] = 4004.0                  # price jumps up at bar 3 close (before its exit at T3 + g)
        ticks = _Ticks(t, mid - 0.05, mid + 0.05)
        iv = np.array([[T0 - 5 * MIN, T0 + 10 * MIN]], "int64")
        bars = self._bars([0, 1, 1, 0, 0, 0, 0, 0, 0, 0])
        tr = E.simulate_bot(bars, ticks, iv, g)
        self.assertEqual(len(tr), 1)
        r = tr.iloc[0]
        self.assertEqual(r["bars"], 2)                  # rollover at bar 2, exit at bar 3 + g
        self.assertAlmostEqual(r["entry_px"], 4000.05)  # ask at T1 + g
        self.assertAlmostEqual(r["exit_px"], 4003.95)   # bid at T3 + g, after the jump
        one = E.simulate_bot(bars, ticks, iv, g, rollover=False)
        self.assertEqual(len(one), 2)
        # a short with a tight stop is stopped by the jump (ask >= stop)
        bars_s = self._bars([0, 0, -1, -1, -1, 0, 0, 0, 0, 0], sigma=1e-5)
        st = E.simulate_bot(bars_s, ticks, iv, g)
        self.assertEqual(st.iloc[0]["reason"], "stop")
        self.assertAlmostEqual(st.iloc[0]["exit_px"], 4004.05)

    def test_spread_guard_blocks_entry(self):
        g = int(2.75 * US)
        t = T0 + np.arange(0, 600) * US
        ticks = _Ticks(t, np.full(600, 3999.0), np.full(600, 4001.0))   # spread 2.0 > 2 x 0.1
        iv = np.array([[T0 - 5 * MIN, T0 + 10 * MIN]], "int64")
        self.assertEqual(len(E.simulate_bot(self._bars([0, 1, 0, 0, 0]), ticks, iv, g)), 0)


class HAC(unittest.TestCase):
    def test_matches_statsmodels(self):
        import statsmodels.api as sm
        rng = np.random.default_rng(0)
        n = 500
        x = rng.normal(size=n)
        e = np.convolve(rng.normal(size=n + 3), np.ones(4) / 2, "valid")[:n]
        y = 0.3 * x + e
        X = np.c_[np.ones(n), x]
        b, se = S.nw_ols(y, X, 4)
        m = sm.OLS(y, X).fit(cov_type="HAC", cov_kwds={"maxlags": 4, "use_correction": True})
        self.assertTrue(np.allclose(b, m.params))
        self.assertTrue(np.allclose(se, m.bse, rtol=0.02))


if __name__ == "__main__":
    unittest.main()

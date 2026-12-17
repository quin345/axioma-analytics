"""Arithmetic of the grid + martingale engine on hand-made paths (no data, no network).

    venv/bin/python -m pytest research/grid_martingale/tests -q
"""
import math
import unittest

import numpy as np

from research.archive.grid_martingale import grid as G


def bars(points):
    """Bars whose path is exactly the listed (open, high, low, close) tuples."""
    a = np.array(points, float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def flat(x):
    return (x, x, x, x)


class TestArithmetic(unittest.TestCase):
    def test_level_sizes_double(self):
        np.testing.assert_allclose(G.level_sizes(1.0, 2.0, 5), [1, 2, 4, 8, 16])
        np.testing.assert_allclose(G.level_sizes(0.5, 1.5, 3), [0.5, 0.75, 1.125])

    def test_level_prices_geometric(self):
        np.testing.assert_allclose(G.level_prices(100, 0.01, 3, "long"), [100, 99, 98.01])
        np.testing.assert_allclose(G.level_prices(100, 0.01, 3, "short"), [100, 101, 102.01])

    def test_average_price(self):
        self.assertAlmostEqual(G.average_price([100, 99, 98.01], [1, 2, 4]), 690.04 / 7)

    def test_ceiling_levels_match_preregistration(self):
        self.assertEqual(G.ceiling_levels(1.3), 19)
        self.assertEqual(G.ceiling_levels(1.6), 12)
        self.assertEqual(G.ceiling_levels(2.0), 8)
        # 2^8 - 1 = 255 <= 500 < 511
        self.assertLessEqual(sum(2.0 ** k for k in range(8)), 500)
        self.assertGreater(sum(2.0 ** k for k in range(9)), 500)

    def test_ladder_doubling_exceeds_equity(self):
        p = G.Params(spacing_bp=100, factor=2.0, base_frac=0.01, equity0=10_000, mmr=0.0)
        rows = G.ladder(p, p0=100.0, n=10)
        # level k notional = 100 x 2^k x 0.99^k; cumulative at the level price = 100 (2^(k+1) - 1) 0.99^k
        for r in rows:
            k = r["level"]
            self.assertAlmostEqual(r["level_notional"], 100 * 2 ** k * 0.99 ** k, places=6)
            self.assertAlmostEqual(r["cum_notional_at_level"], 100 * (2 ** (k + 1) - 1) * 0.99 ** k, places=6)
        # level 5: 63 x 100 x 0.99^5 = 5991 <= 10,000; level 6: 127 x 100 x 0.99^6 = 11,955 > 10,000
        self.assertEqual(G.first_level(rows, "cum_notional_x_equity", 1.0), 6)

    def test_ladder_ruin_price_zeroes_equity(self):
        p = G.Params(spacing_bp=100, factor=2.0, mmr=0.005, side_cost_bp=4.7)
        rows = G.ladder(p, p0=100.0, n=16)
        q0 = 1.0
        for r in rows:
            k = r["level"]
            qs, px = G.level_sizes(q0, 2.0, k + 1), G.level_prices(100, 0.01, k + 1)
            Q, cb = qs.sum(), float(np.dot(qs, px))
            costs = float(np.dot(qs, px)) * 4.7e-4
            x = r["ruin_price"]
            if not r["ruin_at_fill"] and x > 0:   # equity at the ruin price = maintenance margin there
                self.assertAlmostEqual(10_000 - costs + Q * x - cb, 0.005 * Q * x, places=6)
        # the account survives the first levels, not the deep ones: 12 levels survive to the level-12 fill
        # (88.64), and 13 levels are under maintenance at that fill
        self.assertFalse(rows[0]["ruin_before_next"])
        first = next(r for r in rows if r["ruin_before_next"])
        self.assertEqual(first["level"], 12)
        self.assertTrue(first["ruin_at_fill"])
        self.assertAlmostEqual(first["ruin_price"], 100 * 0.99 ** 12, places=9)
        self.assertFalse(rows[11]["ruin_before_next"])
        self.assertLess(rows[11]["ruin_price"], 100 * 0.99 ** 11)

    def test_max_drawdown(self):
        dd, s = G.max_drawdown([95, 100, 88, 115], [100, 110, 105, 120])
        np.testing.assert_allclose(s, [0.05, 10 / 110, 22 / 110, 5 / 120])
        self.assertAlmostEqual(dd, 22 / 110)

    def test_underwater(self):
        hi = [100, 110, 105, 108, 111, 109]
        lo = [100, 110, 100, 104, 111, 105]
        u = G.underwater(lo, hi, [0, 1440, 2880, 4320, 5760, 7200])
        self.assertAlmostEqual(u["longest_days"], 3.0)   # peak at day 1, next new peak at day 4
        self.assertAlmostEqual(u["open_days"], 1.0)
        self.assertFalse(u["recovered"])


class TestSimulation(unittest.TestCase):
    P = dict(spacing_bp=100, factor=2.0, base_frac=0.01, equity0=10_000, mmr=0.0)

    def test_long_basket_adds_averages_and_takes_profit(self):
        p = G.Params(**self.P, short=False)
        # 100 -> 98.9 (level 1 at 99) -> 97.9 (level 2 at 98.01) -> 100 (take-profit at avg x 1.01, restart there)
        o, h, l, c = bars([flat(100), (100, 100, 98.9, 98.9), (98.9, 98.9, 97.9, 97.9), (97.9, 100, 97.9, 100)])
        r = G.simulate(o, h, l, c, p)
        avg = (1 * 100 + 2 * 99 + 4 * 98.01) / 7          # units 1, 2, 4 (q0 = 100 USD / 100)
        tp = avg * 1.01
        self.assertEqual(r.max_levels_long, 3)
        self.assertEqual(r.cycles_long, 1)
        self.assertEqual(r.fills, 5)                        # open, add, add, close, reopen
        self.assertAlmostEqual(r.realised, 7 * tp - 7 * avg, places=9)
        self.assertAlmostEqual(r.realised, 0.01 * 690.04, places=9)
        q_new = 100 / tp
        self.assertAlmostEqual(r.final_equity, 10_000 + 7 * (tp - avg) + q_new * (100 - tp), places=9)
        # equity at the bar-2 low: 10,000 + 7 x 97.9 - 690.04
        self.assertAlmostEqual(r.eq_min[2], 10_000 + 7 * 97.9 - 690.04, places=9)

    def test_costs_charged_on_every_fill(self):
        p = G.Params(**self.P, short=False, side_cost_bp=10)
        o, h, l, c = bars([flat(100), (100, 100, 98.9, 98.9), (98.9, 98.9, 97.9, 97.9), (97.9, 100, 97.9, 100)])
        r = G.simulate(o, h, l, c, p)
        avg = 690.04 / 7
        tp = avg * 1.01
        notional = 100 + 2 * 99 + 4 * 98.01 + 7 * tp + 100   # open, adds, close, reopen (100 USD at tp)
        self.assertAlmostEqual(r.costs, 0.001 * notional, places=9)
        r0 = G.simulate(o, h, l, c, G.Params(**self.P, short=False))
        self.assertAlmostEqual(r.final_equity, r0.final_equity - r.costs, places=9)

    def test_short_basket_mirrors_long(self):
        p = G.Params(**self.P, long=False)
        o, h, l, c = bars([flat(100), (100, 101.1, 100, 101.1), (101.1, 102.1, 101.1, 102.1),
                           (102.1, 102.1, 100, 100)])
        r = G.simulate(o, h, l, c, p)
        avg = (100 + 2 * 101 + 4 * 102.01) / 7
        tp = avg * 0.99
        self.assertEqual(r.max_levels_short, 3)
        self.assertEqual(r.cycles_short, 1)
        self.assertAlmostEqual(r.realised, 7 * (avg - tp), places=9)
        self.assertAlmostEqual(r.final_equity, 10_000 + 7 * (avg - tp) + (100 / tp) * (tp - 100), places=9)

    def test_gap_through_several_levels_fills_each_level(self):
        p = G.Params(**self.P, short=False)
        o, h, l, c = bars([flat(100), (96.5, 96.5, 96.5, 96.5)])   # 100 -> 96.5 crosses 99, 98.01, 97.03
        r = G.simulate(o, h, l, c, p)
        self.assertEqual(r.max_levels_long, 4)
        cb = 100 + 2 * 99 + 4 * 98.01 + 8 * 97.0299
        self.assertAlmostEqual(r.final_equity, 10_000 + 15 * 96.5 - cb, places=6)

    def test_funding_paid_by_long_received_by_short(self):
        o, h, l, c = bars([flat(100), flat(100)])
        r = G.simulate(o, h, l, c, G.Params(**self.P, short=False), funding={1: 1e-4})
        self.assertAlmostEqual(r.funding, -1e-4 * 1 * 100)
        r = G.simulate(o, h, l, c, G.Params(**self.P, long=False), funding={1: 1e-4})
        self.assertAlmostEqual(r.funding, 1e-4 * 1 * 100)
        r = G.simulate(o, h, l, c, G.Params(**self.P), funding={1: 1e-4})    # hedged level 0: nets to 0
        self.assertAlmostEqual(r.funding, 0.0)

    def test_no_stop_ruins_at_the_ladder_price(self):
        p = G.Params(spacing_bp=100, factor=2.0, mmr=0.005, side_cost_bp=4.7, short=False)
        px = 100 * np.exp(-np.arange(0, 4000) * 1e-4)              # steady 1 bp per bar decline, no retracement
        o, c = np.r_[100, px[:-1]], px
        r = G.simulate(o, np.maximum(o, c), np.minimum(o, c), c, p)
        self.assertTrue(r.ruined)
        self.assertEqual(r.final_equity, 0.0)
        rows = G.ladder(p, p0=100.0, n=20)
        first = next(row for row in rows if row["ruin_before_next"])
        self.assertEqual(r.max_levels_long - 1, first["level"])
        self.assertAlmostEqual(r.ruin_price, first["ruin_price"], places=9)      # exact, not the bar's close
        self.assertAlmostEqual(G.max_drawdown(r.eq_min, r.eq_max)[0], 1.0)

    def test_gap_stops_filling_at_ruin(self):
        """One leg from 100 to 50 crosses ~69 levels; the account is liquidated at the exact crossing and no level
        fills after it, so the exposure is that of the ladder's ruin row, not of the leg's end."""
        p = G.Params(spacing_bp=100, factor=2.0, mmr=0.005, side_cost_bp=4.7, short=False)
        o, h, l, c = bars([flat(100), (100, 100, 50, 50)])
        r = G.simulate(o, h, l, c, p)
        first = next(row for row in G.ladder(p, p0=100.0, n=20) if row["ruin_before_next"])
        self.assertTrue(r.ruined)
        self.assertEqual(r.max_levels_long, first["level"] + 1)
        self.assertAlmostEqual(r.ruin_price, first["ruin_price"], places=9)
        self.assertAlmostEqual(r.max_gross, first["cum_notional_at_level"], places=6)

    def test_ruin_between_levels_solves_the_crossing(self):
        p = G.Params(spacing_bp=500, factor=1.0, mmr=0.0, base_frac=0.5, short=False)   # 2 x 5,000 USD
        o, h, l, c = bars([flat(100), (100, 100, 10, 10)])
        r = G.simulate(o, h, l, c, p)
        # levels at 100 (50 units), 95 (50), 90.25 (50) ... ; equity 10,000 + Q (x - avg) = 0
        x = 100.0
        qs, cb = [], 0.0
        while True:
            qs.append(50.0)
            cb += 50.0 * x
            Q = sum(qs)
            xr = (cb - 10_000) / Q
            if xr >= x * 0.95:
                break
            x *= 0.95
        self.assertTrue(r.ruined)
        self.assertAlmostEqual(r.ruin_price, xr, places=9)

    def test_ceiling_stops_adding_but_never_closes(self):
        p = G.Params(spacing_bp=100, factor=2.0, mmr=0.005, max_levels=3, short=False)
        o, h, l, c = bars([flat(100), (100, 100, 90, 90)])
        r = G.simulate(o, h, l, c, p)
        self.assertEqual(r.max_levels_long, 3)
        self.assertFalse(r.ruined)
        self.assertAlmostEqual(r.final_equity, 10_000 + 7 * 90 - 690.04, places=6)   # held at a loss, no stop

    def test_refined_path_gives_the_same_result(self):
        """Splitting every leg into many small bars visits the same prices in the same order: fills, equity,
        drawdown and ruin must not change (the leg-end check is exact)."""
        rng = np.random.default_rng(7)
        n = 3000
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
        o = np.r_[100.0, c[:-1]]
        h = np.maximum(o, c) * (1 + rng.uniform(0, 0.002, n))
        l = np.minimum(o, c) * (1 - rng.uniform(0, 0.002, n))
        fine = []
        prev = o[0]
        for i in range(n):
            for x in G.bar_path(o[i], h[i], l[i], c[i]):
                for y in np.linspace(prev, x, 6)[1:]:
                    fine.append(y)
                prev = x
        fine = np.array(fine)
        fo = np.r_[o[0], fine[:-1]]
        seen = set()
        for cell in (dict(spacing_bp=50, factor=1.6), dict(spacing_bp=25, factor=2.0),     # ruin on this path
                     dict(spacing_bp=100, factor=1.3), dict(spacing_bp=200, factor=1.6)):  # survive, with cycles
            p = G.Params(**cell, mmr=0.005, side_cost_bp=4.7)
            a = G.simulate(o, h, l, c, p)
            b = G.simulate(fo, np.maximum(fo, fine), np.minimum(fo, fine), fine, p)
            self.assertEqual(a.ruined, b.ruined)
            self.assertEqual(a.fills, b.fills)
            self.assertAlmostEqual(a.final_equity, b.final_equity, places=6)
            self.assertAlmostEqual(G.max_drawdown(a.eq_min, a.eq_max)[0], G.max_drawdown(b.eq_min, b.eq_max)[0],
                                   places=9)
            self.assertAlmostEqual(a.eq_min.min(), b.eq_min.min(), places=6)
            self.assertAlmostEqual(a.max_gross, b.max_gross, places=6)
            if a.ruined:
                self.assertAlmostEqual(a.ruin_price, b.ruin_price, places=9)
            else:
                self.assertGreater(a.cycles_long + a.cycles_short, 10)
            seen.add(a.ruined)
        self.assertEqual(seen, {True, False})


if __name__ == "__main__":
    unittest.main()

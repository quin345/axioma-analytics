"""The 500 USD account kill switch (PREREGISTRATION.md addendum A) on hand-made paths (no data, no network).

    venv/bin/python -m pytest research/grid_martingale/tests -q
"""
import dataclasses
import unittest

import numpy as np

from research.archive.grid_martingale import grid as G
from research.archive.grid_martingale import killswitch as KS


def bars(points):
    a = np.array(points, float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def flat(x):
    return (x, x, x, x)


def long_levels_until_kill(p0, s, m, q0, loss, floor):
    """Walk a long basket down from p0 (no costs): returns the price where equity0 - loss is reached, the units held
    and the levels filled."""
    x, Q, cb, n = p0, q0, q0 * p0, 1
    while True:
        avg = cb / Q
        xk = avg - loss / Q                     # equity0 + Q (x - avg) = equity0 - loss
        nxt = x * (1 - s)
        if xk >= nxt or nxt < floor:
            return xk, Q, n
        q = q0 * m ** n
        Q, cb, n, x = Q + q, cb + q * nxt, n + 1, nxt


def synthetic_path(seed=11, n=4000):
    """The seeded path whose gm-v1 (no switch) numbers are pinned below; small open gaps included."""
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.002, n)))
    o = np.r_[100.0, c[:-1]] * (1 + rng.normal(0, 0.0003, n))
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.002, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.002, n))
    return o, h, l, c, {i: 1e-4 for i in range(0, n, 480)}


# simulate() as it was before the kill switch existed (gm-v1 engine), on synthetic_path(): final equity, ruined,
# ruin bar, ruin price, fills, cycles long / short, costs, funding, min of eq_min, sum of eq_close
PINNED = [
    (dict(spacing_bp=50, factor=1.6), (13506.231319234512, False, None, None, 1441, 225, 199, 810.5723315713475,
                                        0.607842811971619, 5874.673917057808, 44910627.98412022)),
    (dict(spacing_bp=25, factor=2.0), (0.0, True, 2711, 108.50036442269676, 4444, 701, 645, 5098.727088284192,
                                        2.339275762538086, 0.0, 35429221.84399709)),
    (dict(spacing_bp=100, factor=1.3), (10493.210426305412, False, None, None, 301, 49, 35, 51.76277387268683,
                                         0.4041568154125471, 9336.271209255738, 40640373.72924523)),
    (dict(spacing_bp=200, factor=2.0, max_levels=8), (10765.064715028337, False, None, None, 81, 16, 8,
                                                       37.54713466831922, 6.029093230905033, 8640.46546689056,
                                                       40243437.51950832)),
]


class TestKillSwitch(unittest.TestCase):
    P = dict(spacing_bp=100, factor=2.0, base_frac=0.01, equity0=10_000, mmr=0.0)

    def test_fires_at_500_usd_loss_at_the_exact_price(self):
        p = G.Params(**self.P, short=False, kill_loss_usd=500)
        o, h, l, c = bars([flat(100), (100, 100, 80, 80)])           # one continuous leg 100 -> 80
        r = G.simulate(o, h, l, c, p)
        xk, Q, n = long_levels_until_kill(100.0, 0.01, 2.0, 1.0, 500.0, 80.0)
        self.assertTrue(r.killed)
        self.assertEqual(r.kill_cause, "continuous")
        self.assertEqual(r.kill_bar, 1)
        self.assertAlmostEqual(r.kill_price, xk, places=9)
        self.assertEqual(r.max_levels_long, n)
        self.assertAlmostEqual(r.kill_loss_at_fire, 500.0, places=6)
        self.assertAlmostEqual(r.kill_loss_realised, 500.0, places=6)     # no costs, no gap: no overshoot
        self.assertAlmostEqual(r.kill_overshoot, 0.0, places=6)
        self.assertAlmostEqual(r.final_equity, 9_500.0, places=6)
        self.assertAlmostEqual(r.kill_gross_at_fire, Q * xk, places=6)
        self.assertFalse(r.ruined)

    def test_short_basket_fires_on_the_way_up(self):
        p = G.Params(**self.P, long=False, kill_loss_usd=500)
        o, h, l, c = bars([flat(100), (100, 120, 100, 120)])
        r = G.simulate(o, h, l, c, p)
        self.assertTrue(r.killed)
        self.assertGreater(r.kill_price, 100)
        self.assertAlmostEqual(r.final_equity, 9_500.0, places=6)

    def test_threshold_is_from_starting_equity_not_the_peak(self):
        """An account that first earns, then loses more than 500 USD from its peak, fires only at 9,500 USD."""
        p = G.Params(**self.P, short=False, kill_loss_usd=500)
        up = []
        for _ in range(40):                                          # take-profit cycles, about 1 USD each
            up += [(100, 101.2, 98.9, 101.2), (101.2, 101.2, 100, 100)]
        o, h, l, c = bars([flat(100)] + up + [(100, 100, 80, 80)])
        r = G.simulate(o, h, l, c, p)
        self.assertGreater(r.cycles_long, 30)
        self.assertGreater(float(np.max(r.eq_max)), 10_030)
        self.assertTrue(r.killed)
        self.assertAlmostEqual(r.final_equity, 9_500.0, places=6)

    def test_flatten_pays_costs_and_cancels_every_order(self):
        p = G.Params(**self.P, side_cost_bp=10, kill_loss_usd=500)    # both baskets
        o, h, l, c = bars([flat(100), (100, 100, 80, 80)])
        r = G.simulate(o, h, l, c, p)
        self.assertTrue(r.killed)
        # here the last add's own fee takes equity past 9,500 USD at the fill, a small overshoot (cause fill_cost)
        self.assertEqual(r.kill_cause, "fill_cost")
        self.assertGreater(r.kill_loss_at_fire, 500.0)
        self.assertLess(r.kill_loss_at_fire, 500.0 + 0.001 * r.kill_gross_at_fire)
        self.assertAlmostEqual(r.kill_close_cost, 0.001 * r.kill_gross_at_fire, places=9)
        self.assertAlmostEqual(r.kill_loss_realised, r.kill_loss_at_fire + r.kill_close_cost, places=6)
        self.assertAlmostEqual(r.kill_overshoot, r.kill_loss_realised - 500.0, places=9)
        self.assertAlmostEqual(r.final_equity, 10_000 - r.kill_loss_realised, places=6)
        self.assertGreaterEqual(r.cycles_short, 1)       # the short basket took profit on the way down, then closed

    def test_flatten_zeroes_positions_and_cancels_triggers(self):
        B = G.Book(G.Params(**self.P, side_cost_bp=10, kill_loss_usd=500))
        B.open_long(100.0)
        B.open_short(100.0)
        B.add_long()                                                   # 2 units at 99
        cash0, x = B.cash, 98.5
        cost = B.flatten(x)
        self.assertEqual((B.Lq, B.Lcb, B.Sq, B.Scb), (0.0, 0.0, 0.0, 0.0))
        self.assertEqual((B.Ladd, B.Ltp, B.Sadd, B.Stp), (-G.INF, G.INF, G.INF, -G.INF))
        self.assertAlmostEqual(cost, 0.001 * (3 + 1) * x, places=12)
        pnl = 3 * x - (100 + 2 * 99) + (100 - x)
        self.assertAlmostEqual(B.cash, cash0 + pnl - cost, places=9)
        self.assertEqual(B.equity(50.0), B.equity(150.0))              # nothing left to mark

    def test_no_trade_after_the_stop(self):
        p = G.Params(**self.P, side_cost_bp=10, kill_loss_usd=500)
        head = [flat(100), (100, 100, 80, 80)]
        o, h, l, c = bars(head)
        r0 = G.simulate(o, h, l, c, p)
        tail = [(80, 110, 80, 110), (110, 110, 70, 70), (70, 125, 70, 125), flat(90)]   # crosses every old trigger
        o, h, l, c = bars(head + tail)
        r = G.simulate(o, h, l, c, p, funding={3: 1e-3, 5: -1e-3})
        self.assertTrue(r.killed)
        self.assertEqual(r.kill_bar, 1)
        self.assertEqual(r.fills, r0.fills)
        self.assertEqual((r.cycles_long, r.cycles_short), (r0.cycles_long, r0.cycles_short))
        self.assertAlmostEqual(r.final_equity, r0.final_equity, places=9)
        self.assertEqual(r.funding, 0.0)
        self.assertEqual(len(r.eq_close), 6)
        np.testing.assert_allclose(r.eq_close[1:], r.final_equity)
        np.testing.assert_allclose(r.eq_min[2:], r.final_equity)
        np.testing.assert_allclose(r.eq_max[2:], r.final_equity)
        self.assertFalse(r.ruined)

    def test_gap_overshoot_is_reported(self):
        """Previous close 99.5, next open 91: no trade in between, so the switch can only act at the open; the loss
        at that moment is far beyond 500 USD and the excess is reported as overshoot."""
        p = G.Params(**self.P, short=False, kill_loss_usd=500)
        o, h, l, c = bars([flat(100), flat(99.5), flat(91)])
        r = G.simulate(o, h, l, c, p)
        free = G.simulate(o, h, l, c, dataclasses.replace(p, kill_loss_usd=None))
        self.assertTrue(r.killed)
        self.assertEqual(r.kill_cause, "gap")
        self.assertEqual(r.kill_bar, 2)
        self.assertEqual(r.kill_price, 91.0)
        self.assertAlmostEqual(r.kill_loss_at_fire, 10_000 - free.final_equity, places=6)   # same fills as gm-v1
        self.assertGreater(r.kill_loss_at_fire, 1000)
        self.assertAlmostEqual(r.kill_overshoot, r.kill_loss_at_fire - 500, places=6)
        self.assertAlmostEqual(r.final_equity, free.final_equity, places=6)
        # the same move made continuously inside one bar fires at 9,500 USD exactly
        o, h, l, c = bars([flat(100), flat(99.5), (99.5, 99.5, 91, 91)])
        r = G.simulate(o, h, l, c, p)
        self.assertEqual(r.kill_cause, "continuous")
        self.assertAlmostEqual(r.kill_overshoot, 0.0, places=6)

    def test_funding_can_fire_the_switch(self):
        p = G.Params(**self.P, short=False, kill_loss_usd=500)
        xk, Q, n = long_levels_until_kill(100.0, 0.01, 2.0, 1.0, 500.0, 80.0)
        near = xk * 1.0005                                          # just above the threshold price
        o, h, l, c = bars([flat(100), (100, 100, near, near), flat(near)])
        r = G.simulate(o, h, l, c, p, funding={2: 0.01})
        self.assertTrue(r.killed)
        self.assertEqual(r.kill_cause, "funding")
        self.assertEqual(r.kill_bar, 2)
        self.assertGreater(r.kill_loss_at_fire, 500)

    def test_bar_close_mode_fills_at_the_close(self):
        p = G.Params(**self.P, short=False, kill_loss_usd=500, kill_mode="bar_close")
        o, h, l, c = bars([flat(100), (100, 100, 91, 91.2), flat(91.2)])
        r = G.simulate(o, h, l, c, p)
        self.assertTrue(r.killed)
        self.assertEqual(r.kill_cause, "bar_close")
        self.assertEqual((r.kill_bar, r.kill_price), (1, 91.2))
        self.assertGreater(r.kill_loss_at_fire, 1000)          # the whole intra-minute move is overshoot
        t = G.simulate(o, h, l, c, dataclasses.replace(p, kill_mode="tick"))
        self.assertAlmostEqual(t.kill_loss_realised, 500.0, places=6)
        self.assertGreater(t.kill_price, 91.2)
        with self.assertRaises(ValueError):
            G.simulate(o, h, l, c, dataclasses.replace(p, kill_mode="hourly"))

    def test_default_off_reproduces_the_previous_engine(self):
        o, h, l, c, f = synthetic_path()
        for cell, want in PINNED:
            p = G.Params(**cell, mmr=0.005, side_cost_bp=4.7)
            self.assertIsNone(p.kill_loss_usd)
            r = G.simulate(o, h, l, c, p, f)
            got = (r.final_equity, r.ruined, r.ruin_bar, r.ruin_price, r.fills, r.cycles_long, r.cycles_short,
                   r.costs, r.funding, float(r.eq_min.min()), float(r.eq_close.sum()))
            self.assertEqual(got, want, cell)                       # bit for bit
            self.assertFalse(r.killed)
            big = G.simulate(o, h, l, c, dataclasses.replace(p, kill_loss_usd=1e12), f)   # never fires
            self.assertFalse(big.killed)
            self.assertEqual(big.final_equity, r.final_equity)
            self.assertEqual(big.fills, r.fills)
            np.testing.assert_array_equal(big.eq_min, r.eq_min)

    def test_switch_fires_before_ruin(self):
        """The 25 bp / 2.0 cell is ruined on the pinned path; with the switch it stops first, with a bounded loss."""
        o, h, l, c, f = synthetic_path()
        p = G.Params(spacing_bp=25, factor=2.0, mmr=0.005, side_cost_bp=4.7, kill_loss_usd=500)
        r = G.simulate(o, h, l, c, p, f)
        self.assertTrue(r.killed)
        self.assertFalse(r.ruined)
        self.assertLess(r.kill_bar, 2711)
        self.assertGreater(r.final_equity, 0)
        self.assertAlmostEqual(r.final_equity, 10_000 - r.kill_loss_realised, places=6)


class TestChoice(unittest.TestCase):
    def test_choice_skips_stopped_cells(self):
        base = dict(ruined=False, killed=False, days_to_kill=None, days_to_ruin=None)
        cells = [dict(base, spacing_bp=50, factor=2.0, return_pct=-5.1, max_dd_pct=30.0, killed=True, days_to_kill=40.0),
                 dict(base, spacing_bp=100, factor=1.6, return_pct=4.0, max_dd_pct=4.0),
                 dict(base, spacing_bp=200, factor=1.3, return_pct=2.0, max_dd_pct=1.0)]
        pick = KS.choose_ks(cells)
        self.assertEqual((pick["spacing_bp"], pick["factor"]), (200, 1.3))
        self.assertFalse(pick["all_stopped"])
        stopped = [dict(c, killed=True, days_to_kill=d) for c, d in zip(cells, (40.0, 90.0, 12.0))]
        pick = KS.choose_ks(stopped)
        self.assertEqual((pick["spacing_bp"], pick["factor"]), (100, 1.6))
        self.assertTrue(pick["all_stopped"])

    def test_a6_guard(self):
        line = KS.a6_line("BTCUSD", dict(spacing_bp=100, factor=1.6))
        self.assertEqual(line, "* BTCUSD: spacing 100 bp, factor 1.6")
        self.assertFalse(KS.a6_recorded("addendum " + line, line))
        self.assertTrue(KS.a6_recorded("### A.6 Chosen\n\n" + line + "\n", line))


if __name__ == "__main__":
    unittest.main()

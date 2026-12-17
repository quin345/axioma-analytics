"""Tests on synthetic data (no live database, no network).

    venv/bin/python -m unittest discover -s research/strategy_factory/tests -t .
"""
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from research.strategy_factory import backtest as BT
from research.strategy_factory import catalog as C
from research.strategy_factory import deploy as D
from research.strategy_factory import features as FE
from research.strategy_factory import prereg
from research.strategy_factory import registry as R
from research.strategy_factory import run as RUN
from research.strategy_factory import screen as S
from research.strategy_factory import sources as SRC
from research.strategy_factory import strategy as ST
from research.strategy_factory.tests import synth


class TestRegistry(unittest.TestCase):
    def test_twenty_per_symbol(self):
        for s in R.SYMBOLS:
            hs = R.hypotheses(s)
            self.assertEqual(len(hs), 20)
            self.assertEqual(len(set(h.slug for h in hs)), 20)
            for h in hs:
                self.assertRegex(h.slug, r"^[a-z0-9]{1,6}$")
                self.assertIn(h.tier, R.TIERS)
                self.assertIn(h.family, R.FAMILY_ROLES)
                self.assertIn(h.target, ("ret", "vol"))
                self.assertTrue(h.live)

    def test_lock_holds(self):
        ok, detail = prereg.check()
        self.assertTrue(ok, detail)

    def test_features_cover_registry(self):
        F = FE.build(synth.make(days=6, late_days=0), "BTCUSDT")
        for s in R.SYMBOLS:
            for h in R.hypotheses(s) + [R.BASELINE]:
                self.assertIn(h.feature, F.columns)
                for c in h.controls:
                    self.assertIn(c, F.columns)
                for k in R.HORIZONS:
                    self.assertIn(S.tcol(h, k), F.columns)


class TestPointInTime(unittest.TestCase):
    def test_future_changes_do_not_move_features(self):
        src = synth.make(days=4, late_days=0, symbol="ETHUSDT")
        F1 = FE.build(src, "ETHUSDT")
        k = len(src["m"]) // 2
        src2 = dict(src)
        for key in ("kl", "idx", "prem", "depth", "metrics", "other"):
            f = src[key].copy()
            f.iloc[k + 1:] = f.iloc[k + 1:] * 1.37
            src2[key] = f
        F2 = FE.build(src2, "ETHUSDT")
        cols = [c for c in F1.columns if c.startswith(("f_", "ctl_"))]
        a, b = F1[cols].iloc[: k + 1].to_numpy(float), F2[cols].iloc[: k + 1].to_numpy(float)
        self.assertTrue(np.allclose(a, b, equal_nan=True))
        self.assertNotAlmostEqual(F1["fwd_ret_1"].iloc[k], F2["fwd_ret_1"].iloc[k])

    def test_metrics_usable_six_minutes_after_stamp(self):
        m = SRC.grid("2026-01-01", "2026-01-01")
        t = int(m[10]) * SRC.MIN_US                     # row stamped at the start of bucket 10
        d = SRC.metrics_from_rows(pd.DataFrame(dict(t_us=[t - 300_000_000, t], oi=[1.0, 3.0])), m)
        self.assertTrue(np.isnan(d["doi"].iloc[14]))     # bucket 15 closes at t + 6 min
        self.assertEqual(d["doi"].iloc[15], 2.0)

    def test_depth_snapshot_known_at_bucket_close(self):
        m = SRC.grid("2026-01-01", "2026-01-01")
        t = int(m[3]) * SRC.MIN_US + 59_000_000
        d = SRC.depth_from_snapshots(pd.DataFrame(dict(t_us=[t, t], pct=[-1.0, 1.0], depth=0.0, notional=[3.0, 1.0])), m)
        self.assertTrue(np.isnan(d["n_bid1"].iloc[2]))
        self.assertEqual(d["n_bid1"].iloc[3], 3.0)
        self.assertEqual(d["n_bid1"].iloc[5], 3.0)       # carried forward 2 buckets
        self.assertTrue(np.isnan(d["n_bid1"].iloc[6]))

    def test_quotes10_carry_limit(self):
        m = SRC.grid("2026-01-01", "2026-01-01")[:5]
        q = pd.DataFrame(dict(k=[int(m[0]) * 6], bid=[99.0], ask=[101.0], n=[3]))
        b = SRC.quotes10_to_bars(q, m)
        self.assertEqual(b["mid_close"].iloc[0], 100.0)
        self.assertEqual(b["mid_close"].iloc[1], 100.0)  # carried 60 s
        self.assertTrue(np.isnan(b["mid_close"].iloc[2]))


def _frame(z, price, hi=None, lo=None):
    n = len(z)
    m = SRC.grid("2026-01-01", "2026-01-01")[:n]
    return pd.DataFrame(dict(z_dir=z, z_confirm=np.nan, z_filter=np.nan, z_size=np.nan, close=price,
                             high=price if hi is None else hi, low=price if lo is None else lo,
                             park=np.full(n, 1e-4), day=pd.Timestamp("2026-01-01")), index=m)


def _spec(hold=1, roles=("direction",)):
    sp = ST.spec([dict(role=r, key="C06", name="x", slug="x", feature="f", horizon=hold, family="direction")
                  for r in roles], "BTCUSDT")
    sp["hold_bars"] = hold
    return sp


class TestBacktest(unittest.TestCase):
    def pa(self, F, fixed=0.0):
        pa = BT.path_arrays(F, "BTCUSDT", "binance", binance_spread_bp=0.0, fee_bp=0.0)
        pa["fixed_rt_bp"] = fixed
        return pa

    def test_rollover_flip_time_exit(self):
        z = np.array([2, 2, 0, 0, -2, 0, 0, 0], float)
        px = np.array([100, 101, 102, 103, 104, 103, 102, 102], float)
        F = _frame(z, px)
        tr = BT.simulate(F, _spec(hold=1), self.pa(F), 1.0)
        self.assertEqual(list(tr["reason"]), ["time", "time"])
        self.assertEqual(list(tr["entry_i"]), [0, 4])
        self.assertAlmostEqual(tr["gross_bp"].iloc[0], 200.0)
        self.assertAlmostEqual(tr["gross_bp"].iloc[1], (1 - 103 / 104) * 1e4)
        F2 = _frame(np.array([2, -2, 0, 0], float), np.array([100, 99.7, 99.6, 99.6], float))
        tr2 = BT.simulate(F2, _spec(hold=1), self.pa(F2), 1.0)
        self.assertEqual(list(tr2["reason"]), ["flip", "time"])

    def test_hold_bars_and_costs(self):
        F = _frame(np.array([2, 0, 0, 0, 0], float), np.array([100, 100, 100, 101, 101], float))
        tr = BT.simulate(F, _spec(hold=3), self.pa(F, fixed=5.0), 1.0)
        self.assertEqual(int(tr["exit_i"].iloc[0]), 3)
        self.assertAlmostEqual(tr["net_bp"].iloc[0], 100.0 - 5.0)

    def test_stop(self):
        px = np.array([100, 100, 100, 100], float)
        F = _frame(np.array([2, 2, 2, 2], float), px, lo=np.array([100, 99.0, 100, 100], float))
        tr = BT.simulate(F, _spec(hold=1), self.pa(F), 1.0)
        self.assertEqual(tr["reason"].iloc[0], "stop")       # < 6 vol bars: 60 bp fallback stop
        self.assertAlmostEqual(tr["gross_bp"].iloc[0], -60.0, places=6)
        n = 12
        F = _frame(np.full(n, 2.0), np.full(n, 100.0), lo=np.r_[np.full(n - 1, 100.0), 99.0])
        F["park"] = 1e-3                                       # sigma 10 bp: stop 4 x 10 = 40 bp below entry
        sp = _spec(hold=1)
        z = np.zeros(n)
        z[8] = 2.0
        F["z_dir"] = z
        F.iloc[9:, F.columns.get_loc("z_dir")] = 2.0
        tr = BT.simulate(F, sp, self.pa(F), 1.0)
        self.assertEqual(tr["reason"].iloc[0], "stop")
        self.assertAlmostEqual(tr["gross_bp"].iloc[0], -40.0, places=6)

    def test_take_profit(self):
        # fallback stop 60 bp (< 6 vol bars): 2R TP = 120 bp above a 100 entry = 101.2
        z = np.array([2, 0, 0, 0, 0], float)
        px = np.array([100, 100.5, 100.5, 100.5, 100.5], float)
        hi = np.array([100, 101.3, 100.5, 100.5, 100.5], float)
        F = _frame(z, px, hi=hi)
        base = BT.simulate(F, _spec(hold=3), self.pa(F), 1.0)
        self.assertEqual(list(base["reason"]), ["time"])               # default: no take-profit, as registered
        tr = BT.simulate(F, _spec(hold=3), self.pa(F), 1.0, tp_r=2.0)
        self.assertEqual(list(tr["reason"]), ["take_profit"])
        self.assertEqual(int(tr["exit_i"].iloc[0]), 1)
        self.assertAlmostEqual(tr["gross_bp"].iloc[0], 120.0, places=6)
        cl = BT.simulate(F, _spec(hold=3), self.pa(F), 1.0, tp_r=2.0, tp_mode="close")
        self.assertEqual(list(cl["reason"]), ["time"])                 # the close never reaches 101.2
        # one bar touching both the stop (99.4) and the TP: stop first by default, TP with tp_first
        F2 = _frame(z, px, hi=hi, lo=np.array([100, 99.0, 100.5, 100.5, 100.5], float))
        a = BT.simulate(F2, _spec(hold=3), self.pa(F2), 1.0, tp_r=2.0)
        b = BT.simulate(F2, _spec(hold=3), self.pa(F2), 1.0, tp_r=2.0, tp_first=True)
        self.assertEqual((a["reason"].iloc[0], b["reason"].iloc[0]), ("stop", "take_profit"))
        self.assertEqual(a.attrs["tp_stop_same_bar"], 1)
        # short side: TP below
        F3 = _frame(-z, 200 - px, lo=200 - hi)
        tr3 = BT.simulate(F3, _spec(hold=3), self.pa(F3), 1.0, tp_r=2.0)
        self.assertEqual(list(tr3["reason"]), ["take_profit"])
        self.assertAlmostEqual(tr3["gross_bp"].iloc[0], 120.0, places=6)

    def test_confirm_and_size(self):
        F = _frame(np.array([2, 0, 2, 0], float), np.array([100, 101, 100, 101], float))
        F["z_confirm"] = [1.0, 0, -1.0, 0]
        F["z_size"] = [3.0, 0, 3.0, 0]
        tr = BT.simulate(F, _spec(hold=1, roles=("direction", "confirm", "size")), self.pa(F), 1.0)
        self.assertEqual(len(tr), 1)                    # the second entry disagrees with the confirm sign
        self.assertEqual(tr["size"].iloc[0], 0.5)

    def test_cfd_gap_guard(self):
        n = 30
        m = SRC.grid("2026-01-01", "2026-01-01")[:n]
        mid = np.full(n, 100.0)
        mid[20:] = np.nan
        F = pd.DataFrame(dict(cfd_mid=mid, cfd_high=mid, cfd_low=mid,
                              cfd_spread_rel=np.where(np.isnan(mid), np.nan, 1e-5)), index=m)
        pa = BT.path_arrays(F, "XAUUSDT", "cfd")
        self.assertTrue(pa["tradable"][9])
        self.assertFalse(pa["tradable"][10])           # the gap at bar 20 is within the next 10 bars
        self.assertTrue(pa["force_exit"][19])

    def test_metrics_bootstrap(self):
        tr = pd.DataFrame(dict(entry_i=range(40), exit_i=range(1, 41), side=1, size=1.0, gross_bp=1.0, cost_bp=0.5,
                               net_bp=np.r_[np.full(20, 1.0), np.full(20, 0.0)], reason="time",
                               day=np.repeat(pd.date_range("2026-01-01", periods=4), 10)))
        m = BT.metrics(tr, 4, 365, draws=200)
        self.assertAlmostEqual(m["net_bp"], 0.5)
        self.assertLessEqual(m["boot"]["net_bp_lo"], m["net_bp"])
        self.assertEqual(m["max_drawdown_bp"], 0.0)


def _row(key, family, t, vt=2.0, passed=True, order=0):
    return dict(key=key, name=key.lower(), slug=key.lower(), family=family, feature="f_" + key, order=order,
                best=dict(h=1, pic=0.05, t=t), validation=dict(pic=0.03, t=vt, p=0.01), q=0.01,
                pass_validation=passed, confirmed=False, _frame="main")


class TestSelection(unittest.TestCase):
    def test_direction_first_then_roles(self):
        rows = [_row("A", "volatility", 9.0, order=0), _row("B", "direction", 3.0, order=1),
                _row("C", "direction", 2.0, order=2), _row("E", "volatility", 1.0, order=3)]
        picks, _ = S.select(rows)
        self.assertEqual([p["key"] for p in picks], ["B", "A", "C"])
        self.assertEqual([p["role"] for p in picks], ["direction", "size", "confirm"])

    def test_no_direction_is_no_edge(self):
        rows = [_row("A", "volatility", 9.0), _row("B", "spread", 3.0, order=1)]
        picks, _ = S.select(rows)
        self.assertEqual([p["role"] for p in picks], ["none", "none"])
        sp = ST.spec(picks, "BTCUSDT")
        self.assertFalse(sp["tradeable"])
        self.assertEqual(C.strat_name(picks), "noedge-a-b")
        self.assertEqual(RUN.verdict(sp, dict(), "BTCUSDT")["grade"], "NOT DEPLOYABLE")

    def test_redundancy_and_journal(self):
        rows = [_row("B", "direction", 5.0), _row("C", "direction", 4.0, order=1),
                _row("D", "volatility", 3.0, order=2), _row("E", "volatility", 2.0, order=3)]
        corr = pd.DataFrame(np.eye(4), index=list("BCDE"), columns=list("BCDE"))
        corr.loc["C", "B"] = 0.9
        corr.loc["B", "C"] = 0.9
        picks, notes = S.select(rows, corr)
        self.assertEqual([p["key"] for p in picks], ["B", "D", "E"])
        self.assertEqual([p["role"] for p in picks], ["direction", "size", "journal"])
        self.assertTrue(any("redundant" in n for n in notes))
        self.assertEqual(C.strat_name(picks), "b-d")

    def test_failed_validation_never_picked(self):
        rows = [_row("B", "direction", 5.0, passed=False), _row("C", "direction", 1.0, order=1)]
        picks, _ = S.select(rows)
        self.assertEqual([p["key"] for p in picks], ["C"])

    def test_bh_and_simes(self):
        self.assertAlmostEqual(S.simes([0.01, 0.04, 0.5]), 0.03)
        self.assertAlmostEqual(S.bh([0.01, 0.02, 0.5]).iloc[0], 0.03)


class TestCatalog(unittest.TestCase):
    def test_unique_name(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "BTCUSDT-flow1").mkdir()
            (root / "BTCUSDT-flow1" / "card.json").write_text(json.dumps(dict(run_id="old")))
            self.assertEqual(C.unique_name("BTCUSDT", "flow1", "new", root), "BTCUSDT-flow1-r2")
            self.assertEqual(C.unique_name("BTCUSDT", "flow1", "old", root), "BTCUSDT-flow1")
            self.assertEqual(C.unique_name("ETHUSDT", "flow1", "new", root), "ETHUSDT-flow1")

    def test_deploy_gaps(self):
        sp = _spec(hold=5, roles=("direction",))
        gaps, live = D.gaps(sp, "BTCUSDT")
        # C06 (taker flow) cannot drive a role in the bot; a 5-bar hold is a bot key now, not a gap
        self.assertTrue(any("C06" in g and "cannot drive a role" in g for g in gaps))
        self.assertFalse(any("hold" in g for g in gaps))
        self.assertTrue(any("hold 5 bars" in g for g in live))

    def test_journal_only_signals_are_informational_gaps(self):
        sp = _spec(hold=15, roles=("direction",))
        sp["roles"]["direction"].update(key="C04", name="range_reversal_60m")
        sp["journal"] = ["C11", "C05", "C02"]
        gaps, live = D.gaps(sp, "XAUUSDT")
        self.assertEqual(len(gaps), 2)
        self.assertTrue(all("journal only" in g for g in gaps))
        self.assertTrue(any("journal C02" in g for g in live))
        self.assertTrue(any("direction C04" in g for g in live))

    def _card(self, **kw):
        sp = _spec(hold=15, roles=("direction", "confirm"))
        sp["roles"]["direction"].update(key="C04", name="range_reversal_60m")
        sp["roles"]["confirm"].update(key="C01", name="reversal_1m")
        sp.update(entry_z=1.0, journal=["C11"], tradeable=True)
        sp.update(kw)
        gaps, live = D.gaps(sp, "XAUUSDT")
        return dict(name="XAUUSDT-rng60-rev1", symbol="XAUUSDT", run_id="r1", created_utc="2026-11-22T18:40:07Z",
                    prereg=dict(sha256="ab" * 32), data=dict(segments=dict(discovery=["a", "b"], validation=["c", "d"],
                                                                           test=["e", "f"]),
                                                             costs=dict(cfd=dict(symbol="XAUUSD"))),
                    strategy=sp, verdict=dict(grade="NOT DEPLOYABLE", reasons=["x <= 0", "y"]),
                    deployability=dict(bot_gaps=gaps, live_ok=live))

    def test_artifact_text_is_a_loadable_monolith(self):
        import tomllib
        a = tomllib.loads(D.artifact(self._card()))
        self.assertEqual(a["artifact"]["origin"], "research")
        self.assertEqual((a["artifact"]["research_grade"], a["artifact"]["signal_feed"],
                          a["artifact"]["suggested_symbol"]), ("no edge after costs", "binance:XAUUSDT", "XAUUSDT->XAUUSD"))
        self.assertEqual((a["artifact"]["deploy_status"], a["artifact"]["deploy_purpose"]),
                         ("DEPLOYABLE", "forward test / discretionary"))   # whatever the research verdict
        self.assertEqual(len(a["artifact"]["bot_gaps"]), 1)
        st = a["strategy"]
        self.assertEqual((st["direction"], st["confirm"], st["confirm_mode"], st["size"], st["hold_bars"],
                          st["zwindow_bars"], st["stop_sigma"], st["entry_z"], st["journal"], st["warmup_hours"]),
                         ("range_reversal_60m", "reversal_1m", "sign", "off", 15, 60, "parkinson", 1.0,
                          ["depth_imbalance_1pct"], 3))
        self.assertEqual(a["instance"], dict(timeframe="1m"))
        for sec in ("risk", "kill", "data"):
            self.assertIn(sec, a)
        self.assertNotIn("account", D.artifact(self._card()).split("[strategy]")[1])
        # no direction role: nothing to deploy
        self.assertIsNone(D.artifact(self._card(roles=dict(), tradeable=False)))

    def test_write_card_emits_the_artifact_and_regenerate_keeps_the_results(self):
        src = pathlib.Path(__file__).resolve().parents[2] / "archive" / "strategy_catalog" / "XAUUSDT-rng60-rev1" / "card.json"
        orig = json.loads(src.read_text())
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            C.write_card(orig, root)
            out = root / orig["name"]
            self.assertTrue((out / "strategy.toml").exists())
            self.assertFalse((out / "family_stub.toml").exists())
            (out / "strategy.toml").unlink()
            stale = dict(orig, deployability=dict(bot_gaps=["stale"], live_ok=[]))
            (out / "card.json").write_text(json.dumps(stale, indent=1) + "\n")
            self.assertEqual(C.regenerate(root), [orig["name"]])
            after = json.loads((out / "card.json").read_text())
            self.assertEqual(dict(after, deployability=None), dict(orig, deployability=None))   # results untouched
            self.assertEqual(after["deployability"], orig["deployability"])
            self.assertTrue((out / "strategy.toml").exists())


class TestEndToEnd(unittest.TestCase):
    def test_planted_flow_edge(self):
        split = synth.short_split()
        with tempfile.TemporaryDirectory() as d:
            env = dict(SF_CATALOG=os.path.join(d, "cat"), SF_OUTPUT=os.path.join(d, "out"))
            with mock.patch.object(R, "SPLIT", split), \
                    mock.patch.object(R, "MIN_DAYS", dict(discovery=5, validation=4, test=4)), \
                    mock.patch.object(R, "MIN_TRADES", 50), mock.patch.dict(os.environ, env):
                card = RUN.run("BTCUSDT", "2026-01-01", "2026-01-24", sources=synth.make(days=24), log=None)
            keys = [p["key"] for p in card["top3"]]
            self.assertEqual(card["top3"][0]["role"], "direction")
            self.assertIn(keys[0], ("C06", "C07", "C08"))
            by = dict((h["key"], h) for h in card["hypotheses"])
            self.assertEqual(by["L01"]["status"], "insufficient_sample")
            self.assertEqual(by["C06"]["status"], "scored")
            self.assertTrue(re.match(r"^BTCUSDT-[a-z0-9-]+$", card["name"]))
            self.assertTrue(os.path.exists(os.path.join(d, "cat", card["name"], "card.json")))
            self.assertTrue(os.path.exists(os.path.join(d, "cat", "INDEX.md")))
            t = card["backtest"]["binance"]["test"]
            self.assertGreater(t["trades"], 0)
            self.assertGreater(t["gross_bp"], 0)       # the planted edge is visible before costs

    def test_refuses_when_lock_changed(self):
        with mock.patch.object(prereg, "check", return_value=(False, "changed")):
            with self.assertRaises(SystemExit):
                RUN.run("BTCUSDT", sources=synth.make(days=2, late_days=0), log=None)


if __name__ == "__main__":
    unittest.main()

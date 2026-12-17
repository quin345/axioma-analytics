"""The catalog card on a synthetic run: research-only header, split, no deploy artifact (no data, no network)."""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

from research.archive.grid_martingale import card as C
from research.archive.grid_martingale import run as RN


def synthetic(days=24, seed=3):
    rng = np.random.default_rng(seed)
    n = days * 1440
    m0 = pd.Timestamp("2026-01-01").value // 1000 // 60_000_000
    c = 2000 * np.exp(np.cumsum(rng.normal(0, 0.0008, n)))
    o = np.r_[2000.0, c[:-1]]
    return pd.DataFrame(dict(minute=np.arange(m0, m0 + n), open=o, high=np.maximum(o, c) * 1.0003,
                             low=np.minimum(o, c) * 0.9997, close=c))


class TestCard(unittest.TestCase):
    def test_card_is_research_only_and_never_a_deploy_artifact(self):
        k = synthetic()
        fund = pd.DataFrame(dict(minute=k["minute"].to_numpy()[::480], rate=1e-4))
        # 12-day windows: no rolling start fits 30 / 90 days (n = 0 is rendered as "-")
        patch = dict(SPACINGS=(50, 200), FACTORS=(1.6, 2.0), BOOT_PATHS=4, BOOT_DAYS=9,
                     BOOT_BLOCK=3)
        with mock.patch.multiple(RN, **patch), tempfile.TemporaryDirectory() as tmp:
            IS = RN.Window(k, fund, "2026-01-01", "2026-01-12")
            HO = RN.Window(k, fund, "2026-01-13", "2026-01-24")
            res = RN.header("ETHUSD", IS, HO, fund)
            for var in ("no_stop", "ceiling"):
                res["variants"][var] = RN.run_variant("ETHUSD", var, IS, HO, pathlib.Path(tmp), lambda *a: None)
            RN.finish("ETHUSD", res)
            d = C.write(res, root=tmp)
            files = sorted(p.name for p in d.iterdir())
            text = (d / "card.md").read_text()
            back = json.loads((d / "results.json").read_text())
        self.assertEqual(files, ["card.md", "results.json"])          # no strategy.toml, no card.json
        self.assertEqual(text.splitlines()[2], "**RESEARCH ONLY - demo-only at most - NOT deployable to live**")
        self.assertIn("**Deploy status: NOT DEPLOYABLE**", text)
        for line in ("* in-sample: 2025-12-11 .. 2026-07-31", "* held-out: 2026-08-02 .. 2026-11-19",
                     "* forward: 2026-11-20 .. None"):
            self.assertIn(line, text)
        for section in ("## Results", "## Ruin picture", "## Doubling versus equity", "## In-sample grid",
                        "## Cost sensitivity", "## Costs", "## Limits"):
            self.assertIn(section, text)
        self.assertIn("m2.0", back["ladder"])
        for var in ("no_stop", "ceiling"):
            ch = back["variants"][var]["chosen"]
            self.assertIn((ch["spacing_bp"], ch["factor"]), [(s, m) for s in (50, 200) for m in (1.6, 2.0)])
        self.assertIsNone(back["variants"]["no_stop"]["chosen"]["max_levels"])
        self.assertEqual(back["variants"]["ceiling"]["chosen"]["max_levels"],
                         {1.6: 12, 2.0: 8}[back["variants"]["ceiling"]["chosen"]["factor"]])
        if not back["claim"]["edge_claimed"]:
            self.assertIn("no claimable edge", text)

    def test_choice_rule(self):
        cells = [dict(spacing_bp=50, factor=2.0, ruined=False, return_pct=10.0, max_dd_pct=5.0, days_to_ruin=None),
                 dict(spacing_bp=100, factor=1.6, ruined=False, return_pct=8.0, max_dd_pct=4.0, days_to_ruin=None),
                 dict(spacing_bp=25, factor=1.3, ruined=True, return_pct=-100.0, max_dd_pct=100.0, days_to_ruin=9.0)]
        pick = RN.choose(cells)          # 2.0 each: tie -> lower factor
        self.assertEqual((pick["spacing_bp"], pick["factor"]), (100, 1.6))
        self.assertFalse(pick["all_ruined"])
        ruined = [dict(c, ruined=True, days_to_ruin=d) for c, d in zip(cells, (5.0, 30.0, 9.0))]
        pick = RN.choose(ruined)
        self.assertEqual((pick["spacing_bp"], pick["factor"]), (100, 1.6))
        self.assertTrue(pick["all_ruined"])

    def test_skeleton_has_split_before_results(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(C, "catalog_dir", lambda: pathlib.Path(tmp)):
            C.skeleton("XAUUSD")
            text = (pathlib.Path(tmp) / "XAUUSD-grid-martingale" / "card.md").read_text()
        self.assertIn("RESEARCH ONLY - demo-only at most - NOT deployable to live", text)
        self.assertIn("* held-out: 2026-08-02 .. 2026-11-19", text)


if __name__ == "__main__":
    unittest.main()

"""The ks500 card on a synthetic two-phase run: header, A.6 guard, no deploy artifact (no data, no network)."""
import contextlib
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import pandas as pd

from research.archive.grid_martingale import card as C
from research.archive.grid_martingale import card_ks as CK
from research.archive.grid_martingale import data as D
from research.archive.grid_martingale import killswitch as KS
from research.archive.grid_martingale import run as RN
from research.archive.grid_martingale.tests.test_card import synthetic


class TestCardKS(unittest.TestCase):
    def test_two_phases_and_card(self):
        k = synthetic(days=24, seed=5)
        fund = pd.DataFrame(dict(minute=k["minute"].to_numpy()[::480], rate=1e-4))
        IS = RN.Window(k, fund, "2026-01-01", "2026-01-12")
        HO = RN.Window(k, fund, "2026-01-13", "2026-01-24")
        patch = dict(SPACINGS=(50, 200), FACTORS=(1.6, 2.0), BOOT_PATHS=4, BOOT_DAYS=9, BOOT_BLOCK=3)
        gm = json.loads((RN.PKG.parent / "strategy_catalog" / "ETHUSD-grid-martingale" / "results.json").read_text())
        fake_windows = lambda sym, upto: (IS, HO if upto == "held_out" else None, fund)
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as st:
            tmp = pathlib.Path(tmp)
            prereg = tmp / "PREREGISTRATION.md"
            prereg.write_text(RN.PREREG.read_text().split("### A.6", 1)[0])
            st.enter_context(mock.patch.multiple(RN, PREREG=prereg, **patch))
            st.enter_context(mock.patch.object(D, "OUT", tmp / "out"))
            st.enter_context(mock.patch.object(KS, "windows", fake_windows))
            st.enter_context(mock.patch.object(C, "catalog_dir", lambda: tmp / "catalog"))
            st.enter_context(mock.patch.object(KS, "gm_v1", lambda sym: gm))
            r1 = KS.phase_in_sample("ETHUSD", lambda *a: None)
            with self.assertRaises(SystemExit):                       # A.6 not written yet
                KS.phase_held_out("ETHUSD", lambda *a: None)
            prereg.write_text(prereg.read_text() + "\n### A.6 Chosen\n\n" + KS.a6_line("ETHUSD", r1["chosen"]) + "\n")
            KS.phase_held_out("ETHUSD", lambda *a: None)
            d = tmp / "catalog" / "ETHUSD-grid-killswitch500"
            files = sorted(p.name for p in d.iterdir())
            text = (d / "card.md").read_text()
            back = json.loads((d / "results.json").read_text())
        self.assertEqual(files, ["card.md", "results.json"])                 # no strategy.toml, no card.json
        self.assertEqual(text.splitlines()[2],
                         "**RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog.**")
        self.assertEqual(CK.HEADER, "RESEARCH ONLY - $500 kill switch - NOT deployed. Not in the deploy catalog.")
        for line in ("* in-sample: 2025-12-11 .. 2026-07-31", "* held-out: 2026-08-02 .. 2026-11-19"):
            self.assertIn(line, text)
        for section in ("## Results", "## The overshoot, in plain words", "## Comparison with the earlier no-stop "
                        "results (gm-v1, unchanged)", "## In-sample grid", "## Sensitivities", "## Limits"):
            self.assertIn(section, text)
        self.assertNotEqual(back["prereg_sha256"], back["prereg_sha256_in_sample"])   # A.6 appended in between
        self.assertEqual(back["chosen"]["kill_loss_usd"], 500.0)
        for w in ("in_sample", "held_out"):
            self.assertIn("kill_share_90", back[w]["bootstrap"])
            self.assertIn("kill_share", back[w]["rolling"]["h30"])
        self.assertIn("gm-v1 no stop, no cap", text)
        self.assertEqual(sorted(back["sensitivity"]), ["bar_close_monitoring", "cfd_costs", "fee_5bp"])
        self.assertEqual(len(back["reproduction"]), 2)
        if not back["claim"]["edge_claimed"]:
            self.assertIn("no claimable edge", text)


if __name__ == "__main__":
    unittest.main()

"""Synthetic tests (no network, no database) for the Binance 5-minute screen.

    venv/bin/python -m unittest discover -s research/archive/binance5m/tests -t research

BN5M_LIVE=1 also runs one read-only check against the local QuestDB (SQL aggregates vs the raw
rows of a 10-minute window).
"""
import importlib.util
import json
import math
import pathlib
import tempfile
import unittest

import numpy as np
import pandas as pd

import research.archive  # noqa: F401  (puts research/ on sys.path)
from binance5m import bars as B
from binance5m import constants as K
from pipeline.hypotheses import evaluate_signal

from research.archive.binance5m import coverage as C
from research.archive.binance5m import features as BF
from research.archive.binance5m import hypotheses as H
from research.archive.binance5m import run_screen as R

REPO = pathlib.Path(__file__).resolve().parents[4]
T0 = int(pd.Timestamp("2026-11-21T00:00:00Z").timestamp())


def webapp_analytics():
    """webapp/analytics.py (pure Python) loaded from its path, without touching sys.path."""
    spec = importlib.util.spec_from_file_location("_bn5m_webapp_analytics", REPO / "webapp" / "analytics.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def synthetic_frames(symbol, days=1.0, seed=0, t0=T0, source="questdb"):
    """Normalised frames (bars.COLUMNS layout) for `days` of a random-walk market."""
    rng = np.random.default_rng(seed)
    n10 = int(days * 86400 / B.BUCKET_S)
    k = t0 + np.arange(n10) * B.BUCKET_S
    mid = 100.0 * np.exp(np.cumsum(rng.normal(0, 2e-4, n10)))
    q10 = pd.DataFrame({"k": k, "bid": mid - 0.01, "ask": mid + 0.01, "n": rng.integers(1, 50, n10).astype(float)})
    slots = np.unique(k // B.SLOT_S * B.SLOT_S)
    nt = rng.integers(5, 40, len(slots)).astype(float)
    qty = rng.uniform(1, 20, len(slots))
    buy = qty * rng.uniform(0.2, 0.8, len(slots))
    px = pd.Series(mid).groupby(k // B.SLOT_S * B.SLOT_S).mean().to_numpy()
    trd = pd.DataFrame({"k": slots, "n": nt, "fills": nt * 2, "qty": qty, "buy_qty": buy, "notional": qty * px,
                        "large_buy": buy * 0.3, "large_sell": (qty - buy) * 0.1})
    lvl_rows = []
    q = H.PRICE_QUANTUM[symbol]
    for s, p, v in zip(slots, px, qty):
        for j in range(-2, 3):
            lvl_rows.append((s, math.floor(p / q) + j, v / 5 * (1 + (j == 0))))
    lvl = pd.DataFrame(lvl_rows, columns=["k", "lvl", "qty"])
    book = pd.DataFrame({"k": slots, "imb": rng.uniform(-0.5, 0.5, len(slots)), "n": 10.0})
    mark = pd.DataFrame({"k": slots, "mark": px * (1 - 1e-4), "idx": px * (1 - 3e-4), "funding": 1e-4, "n": 300.0})
    out = {}
    for kind, d in zip(B.KINDS, (q10, trd, lvl, book, mark)):
        d = d.astype({"k": "int64"})
        d["slot"] = d["k"] // B.SLOT_S * B.SLOT_S
        out[kind] = d.assign(source=source)
    return out


def synthetic_bars(symbols=("BTCUSDT", "ETHUSDT"), days=3.0, seed=0):
    return pd.concat([B.build_bars(synthetic_frames(s, days, seed + i), s) for i, s in enumerate(symbols)],
                     ignore_index=True)


class Registration(unittest.TestCase):
    def test_every_hypothesis_is_complete(self):
        keys = [h.key for h in H.HYPOTHESES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(H.HYPOTHESES), 21)
        for h in H.HYPOTHESES:
            self.assertIn(h.target, ("ret", "vol"), h.key)
            self.assertTrue(h.statement.strip() and h.mechanism.strip(), h.key)
            self.assertTrue(callable(h.signal), h.key)
            if h.target == "vol" and not h.baseline:
                self.assertEqual(h.control, "realised_vol_pct", h.key)
        self.assertEqual([h.key for h in H.HYPOTHESES if h.baseline], ["vol_clustering"])

    def test_the_fourteen_ideas_and_the_binance_ones_are_registered(self):
        for k in ("reversal_5m", "momentum_15m", "momentum_1h", "signed_flow", "range_reversal_1h",
                  "poc_reversion_1h", "poc_reversion_4h", "wide_spread_reversal", "micro_trend_continuation",
                  "cross_asset_lead", "vol_clustering", "spread_predicts_vol", "activity_predicts_vol",
                  "trade_activity_predicts_vol", "poc_reversion_4h_quote", "flow_persistence", "large_trade_flow",
                  "large_trade_share_predicts_vol", "book_imbalance_5", "mark_basis_reversion",
                  "funding_contrarian"):
            self.assertIn(k, H.BY_KEY)

    def test_constants_cover_every_symbol_and_the_protocol(self):
        for s in H.SYMBOLS:
            self.assertGreater(H.LARGE_NOTIONAL[s], 0)
            self.assertGreater(H.PRICE_QUANTUM[s], 0)
        tf = H.TF_BN5M
        self.assertGreaterEqual(tf.embargo_bars, max(tf.horizons))
        self.assertEqual((tf.slot_minutes, tf.poc_windows, tf.zwindow, tf.block_hours, tf.horizons),
                         (5, (60, 120, 240), 48, 4, (1, 3, 6, 12)))
        self.assertEqual(H.BINANCE_TAKER_FEE_BP, 4.5)
        self.assertEqual(H.MIN_FULL_DAYS, 10)

    def test_every_signal_evaluates_on_the_feature_frame(self):
        f = BF.build_features(synthetic_bars(days=1.5))
        for c in H.SIGNAL_INPUTS:
            self.assertIn(c, f.columns, c)
        for h in H.HYPOTHESES:
            s = evaluate_signal(h, f)
            self.assertEqual(len(s), len(f), h.key)
            self.assertGreater(int(s.notna().sum()), 0, h.key)

    def test_live_bar_constants_still_match_the_registration(self):
        for k in ("SYMBOLS", "VENUE", "TF_BN5M", "LARGE_NOTIONAL", "PRICE_QUANTUM"):
            self.assertEqual(getattr(K, k), getattr(H, k), k)


class PowerRule(unittest.TestCase):
    def test_refuses_to_rank_when_underpowered(self):
        bars = synthetic_bars(days=3.0)
        with tempfile.TemporaryDirectory() as d:
            r = R.run(start="2026-11-21", end="2026-11-24", symbols=("BTCUSDT", "ETHUSDT"), out=d,
                      bars=bars, log=lambda *a: None)
            self.assertEqual(r["status"], "underpowered")
            files = sorted(p.name for p in pathlib.Path(d).iterdir())
            self.assertEqual(files, ["UNDERPOWERED.md", "bars.parquet", "coverage.json", "coverage_daily.csv"])
            text = (pathlib.Path(d) / "UNDERPOWERED.md").read_text()
            self.assertIn("UNDERPOWERED: 3 full UTC days of 10 needed", text)
            cov = json.loads((pathlib.Path(d) / "coverage.json").read_text())
            self.assertFalse(cov["powered"])

    def test_smoke_runs_the_machinery_and_is_labelled(self):
        bars = synthetic_bars(days=3.0)
        with tempfile.TemporaryDirectory() as d:
            r = R.run(start="2026-11-21", end="2026-11-24", symbols=("BTCUSDT", "ETHUSDT"), out=d,
                      bars=bars, smoke=True, log=lambda *a: None)
            self.assertEqual(r["status"], "smoke")
            sm = pathlib.Path(d) / "smoke"
            self.assertTrue((sm / "SMOKE_report.md").read_text().count(R.SMOKE_BANNER) >= 2)
            self.assertEqual(json.loads((sm / "SMOKE_top_hypotheses.json").read_text())["mode"], "SMOKE")
            self.assertTrue((pd.read_csv(sm / "SMOKE_ranking.csv")["mode"] == "SMOKE").all())
            self.assertFalse((pathlib.Path(d) / "report.md").exists())

    def test_powered_run_screens(self):
        bars = synthetic_bars(days=11.0)
        with tempfile.TemporaryDirectory() as d:
            r = R.run(start="2026-11-21", end="2026-12-02", symbols=("BTCUSDT", "ETHUSDT"), out=d,
                      bars=bars, log=lambda *a: None)
            self.assertEqual(r["status"], "screened")
            for name in ("report.md", "ranking.csv", "discovery_scores.csv", "top_hypotheses.json", "net_costs.csv"):
                self.assertTrue((pathlib.Path(d) / name).exists(), name)
            self.assertNotIn("SMOKE", (pathlib.Path(d) / "report.md").read_text())
            self.assertEqual(len(r["ranked"]), 20)                   # every eligible hypothesis ranked

    def test_full_days_and_ready_date(self):
        idx = pd.date_range("2026-11-21T08:40Z", "2026-11-22T03:00Z", freq="5min", inclusive="left")
        bars = pd.DataFrame({"symbol_id": "BTCUSDT", "slot_start": idx, "has_data": True})
        end = pd.Timestamp("2026-11-22T03:00Z")
        t = C.daily(bars, end)
        self.assertEqual(t["full"].tolist(), [False, False])             # 11-21 started 08:40, 11-22 not over
        pw = C.power(t, ["BTCUSDT"], end)
        self.assertFalse(pw.ok)
        self.assertEqual(pw.ready_at, pd.Timestamp("2026-12-02T00:00Z"))
        self.assertIn("0 full UTC days of 10", pw.notice())



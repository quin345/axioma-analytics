"""Synthetic tests (no network, no database) for the Binance 5-minute screen.

    venv/bin/python -m unittest discover -s research/binance5m/tests -t research

BN5M_LIVE=1 also runs one read-only check against the local QuestDB (SQL aggregates vs the raw
rows of a 10-minute window).
"""
import importlib.util
import json
import math
import os
import pathlib
import tempfile
import unittest

import numpy as np
import pandas as pd

from binance5m import bars as B
from binance5m import coverage as C
from binance5m import features as BF
from binance5m import hypotheses as H
from pipeline.hypotheses import evaluate_signal

import run_screen_binance5m as R

REPO = pathlib.Path(__file__).resolve().parents[3]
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


def _questdb_answer(kind, rows):
    """What QuestDB's /exp returns for `kind`: an ISO `ts` column plus the aggregates."""
    d = pd.DataFrame(rows)
    d.insert(0, "ts", pd.to_datetime(d.pop("k"), unit="s", utc=True).dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    return d


class BarArithmetic(unittest.TestCase):
    """Raw trades / quotes -> the SQL aggregate (computed here by hand) -> bars."""

    trades = [  # price, qty, is_buyer_maker (True = the seller was the aggressor)
        (100.0, 1.0, False), (101.0, 2.0, False), (99.0, 1.0, True), (100.0, 4.0, True)]

    def frames(self):
        tr = pd.DataFrame(self.trades, columns=["price", "qty", "maker"])
        large = 300.0                                         # notional >= 300 is large
        buy = ~tr["maker"]
        big = tr["price"] * tr["qty"] >= large
        trd = _questdb_answer("trd", [{"k": T0, "n": 4, "fills": 4, "qty": tr["qty"].sum(),
                                       "buy_qty": tr.loc[buy, "qty"].sum(),
                                       "notional": (tr["price"] * tr["qty"]).sum(),
                                       "large_buy": tr.loc[buy & big, "qty"].sum(),
                                       "large_sell": tr.loc[~buy & big, "qty"].sum()}])
        lvl = _questdb_answer("lvl", [{"k": T0, "lvl": p / 1.0, "qty": q}
                                      for p, q in tr.groupby("price")["qty"].sum().items()])
        mids = [100.0, 100.5, 100.2, 99.8]
        q10 = _questdb_answer("q10", [{"k": T0 + 10 * i, "bid": m - 0.05, "ask": m + 0.05, "n": 3}
                                      for i, m in enumerate(mids)])
        book = _questdb_answer("book", [{"k": T0, "imb": 0.25, "n": 7}])
        mark = _questdb_answer("mark", [{"k": T0, "mark": 99.9, "idx": 99.8, "funding": 1e-4, "n": 300}])
        raw = dict(q10=q10, trd=trd, lvl=lvl, book=book, mark=mark)
        return {kind: B._normalise(kind, raw[kind], "questdb").assign(source="questdb") for kind in B.KINDS}, mids

    def test_signed_imbalance_vwap_and_large_trades(self):
        fr, _ = self.frames()
        b = B.build_bars(fr, "BTCUSDT").iloc[0]
        self.assertEqual(b["trades"], 4)
        self.assertAlmostEqual(b["qty"], 8.0)
        self.assertAlmostEqual(b["buy_qty"], 3.0)
        self.assertAlmostEqual(b["sell_qty"], 5.0)
        self.assertAlmostEqual(b["signed_qty"], -2.0)
        self.assertAlmostEqual(b["flow_imbalance"], (3 - 5) / 8)           # real aggressor side
        self.assertAlmostEqual(b["vwap"], (100 + 202 + 99 + 400) / 8)
        self.assertAlmostEqual(b["large_flow"], (0 - 4) / 8)               # only 4 @ 100 (sell) is >= 300
        self.assertAlmostEqual(b["large_share"], 4 / 8)
        self.assertAlmostEqual(b["book_imbalance"], 0.25)
        self.assertAlmostEqual(b["funding_rate"], 1e-4)

    def test_quote_bar_matches_the_ctrader_metrics_code(self):
        fr, mids = self.frames()
        b = B.build_bars(fr, "BTCUSDT").iloc[0]
        A = webapp_analytics()
        rows = [{"bucket": i, "best_bid": m - 0.05, "best_ask": m + 0.05, "events": 3} for i, m in enumerate(mids)]
        k = A.kpis(rows, 10)
        acf = {lag["lag"]: lag["acf"] for lag in A.autocorrelation(rows, 3)["lags"]}
        self.assertEqual((b["mid_open"], b["mid_close"]), (mids[0], mids[-1]))
        self.assertAlmostEqual(b["mid_high"], k["high"])
        self.assertAlmostEqual(b["mid_low"], k["low"])
        self.assertAlmostEqual(b["realised_vol_pct"], k["realised_vol_pct"])
        self.assertAlmostEqual(b["acf_lag1"], acf[1])
        self.assertAlmostEqual(b["spread_mean"], 0.1)
        self.assertEqual(b["events"], 12)
        self.assertAlmostEqual(b["coverage"], 4 / 30)
        self.assertAlmostEqual(b["mark_basis_bp"], (np.mean(mids) / 99.9 - 1) * 1e4)
        self.assertTrue(b["has_data"])

    def test_poc_of_real_volume(self):
        fr, _ = self.frames()
        # one slot of data: the 60-minute window ending at the bar needs the window inside the data
        b = B.build_bars(fr, "BTCUSDT", data_start=T0 - 3600).iloc[0]
        # levels 99, 100, 101 (+0.5 midpoints) with qty 1, 5, 2: the POC is the 100 level's bin
        self.assertAlmostEqual(b["vap_60m_volume"], 8.0)
        self.assertTrue(100.0 <= b["vap_60m_poc"] <= 101.0)
        self.assertLessEqual(b["vap_60m_va_low"], b["vap_60m_poc"])
        self.assertGreaterEqual(b["vap_60m_va_high"], b["vap_60m_poc"])
        nan = B.build_bars(fr, "BTCUSDT").iloc[0]             # window starts before the data: NaN
        self.assertTrue(np.isnan(nan["vap_60m_poc"]))

    def test_profile_equals_webapp_volume_at_price(self):
        A = webapp_analytics()
        rng = np.random.default_rng(3)
        for trial in range(40):
            n = int(rng.integers(1, 300))
            px = np.round(rng.normal(100, 0.5, n), int(rng.integers(0, 3)))
            w = rng.integers(0, 5, n).astype(float) if trial % 3 else rng.exponential(1.0, n)
            ref = A.volume_at_price([{"best_bid": p, "best_ask": p, "volume": v} for p, v in zip(px, w)], 1)
            poc, lo, hi, total = B.profile(px, w)
            self.assertAlmostEqual(poc, ref["poc"], places=9)
            self.assertAlmostEqual(total, ref["total_volume"], places=9)
            if ref["value_area"] is None:
                self.assertTrue(np.isnan(lo) and np.isnan(hi))
            else:
                self.assertAlmostEqual(lo, ref["value_area"][0], places=9)
                self.assertAlmostEqual(hi, ref["value_area"][1], places=9)

    def test_vap_is_point_in_time(self):
        fr = synthetic_frames("BTCUSDT", days=0.5, seed=4)
        a = B.build_bars(fr, "BTCUSDT")
        cut = T0 + 6 * 3600
        fr2 = {k: v.copy() for k, v in fr.items()}
        late = fr2["lvl"]["slot"] >= cut
        fr2["lvl"].loc[late, "qty"] *= 50.0                    # change only the future
        fr2["q10"].loc[fr2["q10"]["slot"] >= cut, "n"] *= 50.0
        b = B.build_bars(fr2, "BTCUSDT")
        early = a["slot_end"] <= pd.Timestamp(cut, unit="s", tz="UTC")
        cols = [c for c in a.columns if c.startswith("vap_")]
        pd.testing.assert_frame_equal(a.loc[early, cols], b.loc[early, cols])


def _strip(fr):
    return {k: v.drop(columns="source") for k, v in fr.items()}


class SourceMerge(unittest.TestCase):
    def test_overlap_keeps_one_source_per_slot_without_duplicates(self):
        fab = _strip(synthetic_frames("BTCUSDT", days=2 / 24, seed=1))         # 2 h, complete
        qdb = _strip(synthetic_frames("BTCUSDT", days=2 / 24, seed=1))
        # QuestDB lost the first 30 minutes (TTL) and holds a half slot at 00:30
        qdb = {k: v[v["k"] >= T0 + 1830].reset_index(drop=True) for k, v in qdb.items()}
        m = B.merge_sources([("questdb", qdb), ("fabric", fab)])
        for kind in B.KINDS:
            key = ["k", "lvl"] if kind == "lvl" else ["k"]
            self.assertFalse(m[kind].duplicated(key).any(), kind)
            self.assertEqual(len(m[kind]), len(fab[kind]), kind)          # gap filled, nothing doubled
        src = m["q10"].groupby("slot")["source"].agg(set)
        self.assertTrue(all(len(s) == 1 for s in src))                     # never two half slots
        self.assertEqual(src.loc[T0 + 1800], {"fabric"})                   # the complete copy wins
        self.assertEqual(src.loc[T0 + 3600], {"questdb"})                  # equal copies: QuestDB
        self.assertEqual(src.loc[T0], {"fabric"})

    def test_auto_reads_the_other_source_when_the_routed_one_is_short(self):
        now = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("h")
        start, end = now - pd.Timedelta(hours=3), now                       # recent: routed to QuestDB
        t0 = int(start.tz_localize("UTC").timestamp())
        full = _strip(synthetic_frames("ETHUSDT", days=3 / 24, seed=2, t0=t0))
        late = {k: v[v["k"] >= t0 + 3600] for k, v in full.items()}       # QuestDB misses the first hour
        calls = []

        def kind_of(sql):
            for word, kind in (("bn_book_ticker", "q10"), ("bn_book_l5", "book"), ("bn_mark_price", "mark")):
                if word in sql:
                    return kind
            return "lvl" if "lvl" in sql else "trd"

        def window(fr, kind, sql_a, sql_b):
            d = fr[kind]
            return d[(d["k"] >= sql_a) & (d["k"] < sql_b)]

        def as_questdb(d):
            d = d.drop(columns="slot").copy()
            d.insert(0, "ts", pd.to_datetime(d.pop("k"), unit="s", utc=True).dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
            return d

        def qdb(sql):
            calls.append("questdb")
            return as_questdb(late[kind_of(sql)])

        def fab(sql):
            calls.append("fabric")
            kind = kind_of(sql)
            d = full[kind].drop(columns="slot").copy()
            d["k"] = d["k"] // (B.BUCKET_S if kind == "q10" else B.SLOT_S)
            return d

        m = B.load_symbol("ETHUSDT", start, end, source="auto", qdb_reader=qdb, fabric_reader=fab)
        self.assertIn("fabric", calls)
        self.assertEqual(len(m["q10"]), len(full["q10"]))
        self.assertFalse(m["q10"]["k"].duplicated().any())
        b = B.build_bars(m, "ETHUSDT")
        self.assertEqual(int(b["has_data"].sum()), 36)

    def test_questdb_and_fabric_sql_name_the_same_aggregates(self):
        a, b = pd.Timestamp("2026-11-21"), pd.Timestamp("2026-11-22")
        for kind in B.KINDS:
            q, f = B.questdb_sql(kind, "BTCUSDT", a, b), B.fabric_sql(kind, "BTCUSDT", a, b)
            for col in B.COLUMNS[kind][1:]:
                self.assertIn(f" {col}", q)
                self.assertIn(f" {col}", f)
            self.assertTrue(q.upper().startswith("SELECT") and f.upper().startswith("SELECT"))
        self.assertIn("NOT is_buyer_maker", B.questdb_sql("trd", "BTCUSDT", a, b))   # buy = taker buy
        self.assertIn("is_buyer_maker = 0", B.fabric_sql("trd", "BTCUSDT", a, b))
        with self.assertRaises(ValueError):
            B.questdb_sql("trd", "BTC'; DROP", a, b)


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


@unittest.skipUnless(os.environ.get("BN5M_LIVE") == "1", "set BN5M_LIVE=1 to check against the local QuestDB")
class LiveQuestDB(unittest.TestCase):
    def test_sql_aggregates_match_the_raw_rows(self):
        from leadlag.questdb import sql_csv
        end = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("5min") - pd.Timedelta(minutes=10)
        start = end - pd.Timedelta(minutes=10)
        fr = {k: B.read_chunk(k, "BTCUSDT", start, end, "questdb") for k in B.KINDS}
        raw = sql_csv(f"select ts, price, qty, is_buyer_maker from bn_agg_trade where symbol = 'BTCUSDT' "
                      f"and ts >= '{B._qt(start)}' and ts < '{B._qt(end)}'")
        raw["slot"] = pd.to_datetime(raw["ts"], utc=True).dt.floor("5min")
        maker = raw["is_buyer_maker"].astype(str).str.lower().isin(["true", "t", "1"])
        b = B.build_bars(fr, "BTCUSDT").set_index("slot_start")
        for slot, g in raw.groupby("slot"):
            m = maker[g.index]
            imb = (g.loc[~m, "qty"].sum() - g.loc[m, "qty"].sum()) / g["qty"].sum()
            self.assertAlmostEqual(b.loc[slot, "flow_imbalance"], imb, places=9)
            self.assertAlmostEqual(b.loc[slot, "vwap"], (g["price"] * g["qty"]).sum() / g["qty"].sum(), places=6)
            self.assertEqual(b.loc[slot, "trades"], len(g))


if __name__ == "__main__":
    unittest.main()

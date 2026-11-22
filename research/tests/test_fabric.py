"""Offline tests for research/common/fabric.py and the source switch of the repointed loaders
(leadlag.questdb, leadlag.kusto, binance_wide.ctick). Nothing here opens a connection: the Fabric
query function and the QuestDB HTTP calls are replaced by fakes. The real-data equivalence gate is
research/common/equiv_check.py (needs QuestDB + Fabric)."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from binance_wide import ctick   # noqa: E402
from common import fabric as F   # noqa: E402
from leadlag import kusto, questdb as Q   # noqa: E402

NOW = pd.Timestamp("2026-11-21 12:00")


class Source(unittest.TestCase):
    def test_route_auto_uses_44h_boundary(self):
        self.assertEqual(F.route("auto", NOW - pd.Timedelta(hours=45), now=NOW), "fabric")
        self.assertEqual(F.route("auto", NOW - pd.Timedelta(hours=44, minutes=1), now=NOW), "fabric")
        self.assertEqual(F.route("auto", NOW - pd.Timedelta(hours=43), now=NOW), "questdb")
        self.assertEqual(F.route("fabric", NOW, now=NOW), "fabric")
        self.assertEqual(F.route("questdb", NOW - pd.Timedelta(days=30), now=NOW), "questdb")

    def test_default_source_env(self):
        with mock.patch.dict("os.environ", {"AXIOMA_RESEARCH_SOURCE": "fabric"}):
            self.assertEqual(F.default_source(), "fabric")
            self.assertEqual(F.check_source(None), "fabric")
        with mock.patch.dict("os.environ", {"AXIOMA_RESEARCH_SOURCE": "bogus"}):
            with self.assertRaises(ValueError):
                F.default_source()
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("AXIOMA_RESEARCH_SOURCE", None)
            self.assertEqual(F.default_source(), "auto")
        with self.assertRaises(ValueError):
            F.check_source("kql")


class Sql(unittest.TestCase):
    def test_literals(self):
        self.assertEqual(F.ts_literal("2026-11-20 15:00"), "CAST('2026-11-20 15:00:00.000000' AS datetime2(6))")
        self.assertIn("DATEDIFF_BIG(microsecond", F.us("ts"))
        self.assertEqual(F.symbol_literal("XAUUSDT"), "'XAUUSDT'")
        for bad in ("X'; drop table t;--", "a b", ""):
            with self.assertRaises(ValueError):
                F.symbol_literal(bad)
        with self.assertRaises(ValueError):
            F.ident("market.t; drop")
        self.assertEqual(F.ident("market.bn_book_ticker"), "market.bn_book_ticker")

    def test_select_fabric_matches_questdb_contract(self):
        a, b = pd.Timestamp("2026-11-20 15:00"), pd.Timestamp("2026-11-20 16:00")
        q = Q._select_fabric("bn_agg_trade", Q._COLUMNS["bn_agg_trade"], a, b, "XAUUSDT")
        self.assertIn("FROM market.bn_agg_trade", q)
        for alias in ("t_us", "e_us", "r_us"):
            self.assertIn(f" {alias}", q)
        self.assertIn("symbol = 'XAUUSDT'", q)
        self.assertTrue(q.endswith("ORDER BY ts, agg_id"))
        ev = Q._select_fabric("bn_collector_event", Q._COLUMNS["bn_collector_event"], a, b, "ignored")
        self.assertNotIn("symbol", ev)


class Cache(unittest.TestCase):
    def test_old_chunks_are_cached_and_fresh_ones_are_not(self):
        calls = []

        def fake(sql):
            calls.append(sql)
            return pd.DataFrame({"t_us": np.array([1, 2], dtype="int64"), "price": [1.5, 2.5]})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(F, "CACHE_DIR", pathlib.Path(d)), \
                mock.patch.object(F, "query", fake):
            old = F.read_chunk("select 1", t1=NOW - pd.Timedelta(days=3), now=NOW)
            again = F.read_chunk("select 1", t1=NOW - pd.Timedelta(days=3), now=NOW)
            self.assertEqual(len(calls), 1)
            pd.testing.assert_frame_equal(old, again)
            F.read_chunk("select 2", t1=NOW - pd.Timedelta(hours=3), now=NOW)
            F.read_chunk("select 2", t1=NOW - pd.Timedelta(hours=3), now=NOW)
            self.assertEqual(len(calls), 3)               # recent chunk: never cached
            self.assertEqual(len(list(pathlib.Path(d).glob("*.parquet"))), 1)
            F.read_chunk("select 1", t1=None, cache=True, now=NOW)
            self.assertEqual(len(calls), 4)

    def test_read_window_chunks_by_day(self):
        seen = []

        def fake(sql):
            seen.append(sql)
            return pd.DataFrame({"x": [len(seen)]})
        with mock.patch.object(F, "query", fake):
            d = F.read_window("select {t0} {t1}", "2026-11-10", "2026-11-13", chunk="1D", cache=False)
        self.assertEqual(len(seen), 3)
        self.assertIn("2026-11-11 00:00:00", seen[1])
        self.assertEqual(list(d["x"]), [1, 2, 3])

    def test_sorted_equal(self):
        a = pd.DataFrame({"t": [2, 1, 1], "v": [1.0, np.nan, 3.0]})
        b = pd.DataFrame({"t": [1, 1, 2], "v": [3.0, np.nan, 1.0]})
        self.assertTrue(F.sorted_equal(a, b)[0])
        b2 = b.copy()
        b2.loc[0, "v"] = 3.0000001
        self.assertFalse(F.sorted_equal(a, b2)[0])
        self.assertFalse(F.sorted_equal(a, a.iloc[:2])[0])
        self.assertFalse(F.sorted_equal(a, a.astype({"t": "float64"}))[0])


class Routing(unittest.TestCase):
    def setUp(self):
        self.a = pd.Timestamp("2026-11-01 10:00")          # far older than 44 h against the real clock
        self.b = self.a + pd.Timedelta(hours=1)
        self.df = pd.DataFrame({"t_us": [1]})

    def test_questdb_fetch_auto_prefers_fabric_for_old_chunks(self):
        with mock.patch.object(F, "route", lambda s, a, now=None: "fabric"), \
                mock.patch.object(Q, "_one", side_effect=lambda t, c, a, b, s, src, m: self.df if src == "fabric" else None) as one:
            d = Q._fetch("bn_agg_trade", ["ts"], self.a, self.b, "XAUUSDT", "auto")
        self.assertEqual(len(d), 1)
        self.assertEqual(one.call_count, 1)

    def test_auto_falls_back_when_first_source_is_empty(self):
        def one(t, c, a, b, s, src, m):
            return pd.DataFrame() if src == "fabric" else self.df
        with mock.patch.object(Q, "_one", one):
            d = Q._fetch("bn_agg_trade", ["ts"], self.a, self.b, "XAUUSDT", "auto")
        self.assertEqual(len(d), 1)

    def test_auto_survives_unreachable_questdb(self):
        def one(t, c, a, b, s, src, m):
            if src == "questdb":
                raise OSError("connection refused")
            return self.df
        with mock.patch.object(Q, "_one", one), mock.patch.object(F, "route", lambda s, a, now=None: "questdb"):
            self.assertEqual(len(Q._fetch("bn_agg_trade", ["ts"], self.a, self.b, "XAUUSDT", "auto")), 1)

    def test_explicit_source_does_not_fall_back(self):
        calls = []

        def one(t, c, a, b, s, src, m):
            calls.append(src)
            return pd.DataFrame()
        with mock.patch.object(Q, "_one", one):
            self.assertEqual(len(Q._fetch("bn_agg_trade", ["ts"], self.a, self.b, "X", "fabric")), 0)
            with self.assertRaises(OSError), mock.patch.object(Q, "_one", side_effect=OSError("x")):
                Q._fetch("bn_agg_trade", ["ts"], self.a, self.b, "X", "questdb")
        self.assertEqual(calls, ["fabric"])

    def test_l2_features_fall_back_to_l2_table(self):
        seen = []

        def fetch(table, cols, a, b, symbol, source=None, missing_ok=False):
            seen.append(table)
            return pd.DataFrame()
        with mock.patch.object(Q, "_fetch", fetch):
            out = Q.load_l2_features(self.a, self.b, source="fabric")
        self.assertEqual(seen, ["bn_book_l5", "bn_book_l2"])
        self.assertEqual(list(out.columns), ["t_us", "mlofi", "depth_imb", "micro_dev", "e_us", "r_us"])

    def test_ctick_day_fabric_sql(self):
        captured = {}

        def rc(sql, t1=None, cache=True, now=None):
            captured["sql"] = sql
            return pd.DataFrame({"t_us": np.array([1_800_000_000_000_000], dtype="int64"), "price": [4000.0]})
        with mock.patch.object(F, "read_chunk", rc):
            d = ctick.load_side("icmarketssc", "bid", "2026-11-18", "2026-11-19", source="fabric")
        self.assertIn("FROM market.ct_tick", captured["sql"])
        self.assertIn("broker = 'icmarketssc'", captured["sql"])
        self.assertEqual(len(d), 1)

    def test_kusto_fabric_day_layout(self):
        def rc(sql, t1=None, cache=True, now=None):
            self.assertIn("archive.kusto_agg_dom_acgmarkets_136", sql)
            return pd.DataFrame({"t_us": [5, 6], "it_us": [7, 8], "seq": [1, 2], "bid": [1.0, 2.0], "ask": [1.1, 2.1]})
        with mock.patch.object(F, "table_exists", lambda t: True), mock.patch.object(F, "read_chunk", rc):
            d = kusto.load_cfd_day("acgmarkets", "2026-11-10", source="fabric")
        self.assertEqual(list(d.columns), ["t_us", "it_us", "seq", "bid", "ask"])
        self.assertEqual(str(d["t_us"].dtype), "int64")

    def test_kusto_auto_uses_local_cache_before_fabric(self):
        cached = pd.DataFrame({"t_us": [1], "it_us": [1], "seq": [1], "bid": [1.0], "ask": [1.0]})
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d) / "kusto"
            p.mkdir()
            cached.to_parquet(p / "acgmarkets_136_2026-11-10.parquet")
            with mock.patch.object(kusto, "CACHE_DIR", pathlib.Path(d)), \
                    mock.patch.object(kusto, "_fabric_day", side_effect=AssertionError("must not be called")):
                self.assertEqual(len(kusto.load_cfd_day("acgmarkets", "2026-11-10", source="auto")), 1)


if __name__ == "__main__":
    unittest.main()

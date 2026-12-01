"""Dual Investment ranking: universe, pagination, filtering, sorting, failures, budget, and the admin routes.
No network: every HTTP call goes through a fake getter."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from admin_app import auth, dual_investment as di
from admin_app.app import create_app

HOST = "https://admin.axiomanalytics.info"
PASSWORD = "correct horse battery"

INFO = {"symbols": [
    {"symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT"},
    {"symbol": "ETHBTC", "status": "TRADING", "baseAsset": "ETH", "quoteAsset": "BTC"},
    {"symbol": "OLDUSDT", "status": "BREAK", "baseAsset": "OLD", "quoteAsset": "USDT"},
    {"symbol": "XYZEUR", "status": "TRADING", "baseAsset": "XYZ", "quoteAsset": "EUR"},
]}


def item(i, apr, can=True, settle=1_800_000_000_000):
    return dict(id=str(i), investCoin="USDT", exercisedCoin="BTC", strikePrice="100000", duration=7,
                settleDate=settle, purchaseEndTime=settle - 1000, canPurchase=can, apr=str(apr),
                minAmount="10", maxAmount="1000", optionType="PUT")


class Fake:
    """Getter: exchangeInfo, and product lists keyed by (optionType, exercisedCoin, investCoin)."""
    def __init__(self, data=None, fail=(), status=None):
        self.data, self.fail, self.status, self.calls = data or {}, set(fail), status, []

    def __call__(self, url, params=None):
        self.calls.append((url, params))
        if url.endswith(di.EXCHANGE_INFO):
            return 200, INFO
        key = (params["optionType"], params["exercisedCoin"], params["investCoin"])
        if key in self.fail:
            return 200, {"code": -1002, "msg": "nope"}
        if self.status:
            return self.status, None
        allitems = self.data.get(key, [])
        p, n = params["pageIndex"], params["pageSize"]
        return 200, {"total": len(allitems), "list": allitems[(p - 1) * n:p * n]}


class LogicTests(unittest.TestCase):
    def test_universe(self):
        self.assertEqual(di.build_universe(INFO), [("BTC", "USDT"), ("ETH", "BTC")])
        self.assertEqual(di.build_universe(INFO, ["USDT"]), [("BTC", "USDT")])
        self.assertEqual(di.build_universe(INFO, ["EUR"]), [("XYZ", "EUR")])

    def test_four_queries_per_pair(self):
        qs = di.queries_for(("BTC", "USDT"))
        self.assertEqual({(q["optionType"], q["exercisedCoin"], q["investCoin"]) for q in qs},
                         {("CALL", "BTC", "USDT"), ("CALL", "USDT", "BTC"),
                          ("PUT", "BTC", "USDT"), ("PUT", "USDT", "BTC")})

    def test_pagination_250_listings_over_3_pages(self):
        key = ("PUT", "BTC", "USDT")
        g = Fake({key: [item(i, 0.1) for i in range(250)]})
        got = di.fetch_listings(dict(optionType="PUT", exercisedCoin="BTC", investCoin="USDT"), g)
        self.assertEqual(len(got), 250)
        self.assertEqual([(c[1]["pageIndex"], c[1]["pageSize"]) for c in g.calls], [(1, 100), (2, 100), (3, 100)])

    def test_short_page_stops_after_one_request(self):
        g = Fake({("PUT", "BTC", "USDT"): [item(i, 0.1) for i in range(40)]})
        got = di.fetch_listings(dict(optionType="PUT", exercisedCoin="BTC", investCoin="USDT"), g)
        self.assertEqual((len(got), len(g.calls)), (40, 1))

    def test_exactly_100_stops_at_total(self):
        g = Fake({("PUT", "BTC", "USDT"): [item(i, 0.1) for i in range(100)]})
        got = di.fetch_listings(dict(optionType="PUT", exercisedCoin="BTC", investCoin="USDT"), g)
        self.assertEqual((len(got), len(g.calls)), (100, 1))

    def test_budget_stops_between_pages(self):
        import itertools
        key = ("PUT", "BTC", "USDT")
        g = Fake({key: [item(i, 0.1) for i in range(250)]})
        ticks = itertools.chain([0, 0, 0], itertools.repeat(100))  # t0, pair check, page 1 check; gone before page 2
        res = di.refresh(["USDT"], budget_s=60, get=g, clock=lambda: next(ticks), workers=1, types=["PUT"], invest=["USDT"])
        self.assertTrue(res["partial"])
        self.assertEqual(len(self.product_calls(g)), 1)
        self.assertEqual(res["pairs_done"], 0)

    def test_empty_list_is_normal(self):
        self.assertEqual(di.fetch_listings(dict(optionType="CALL", exercisedCoin="A", investCoin="B"), Fake()), [])

    def product_calls(self, g):
        return [c[1] for c in g.calls if c[1]]

    def test_refresh_unfiltered_queries_everything(self):
        g = Fake()
        res = di.refresh(["USDT", "BTC"], get=g)
        self.assertEqual(len(self.product_calls(g)), 8)  # 2 pairs x 2 types x 2 orientations, one page each
        self.assertTrue(all(c["pageIndex"] == 1 and c["pageSize"] == 100 for c in self.product_calls(g)))  # empty lists: one page each
        self.assertEqual(res["pairs_total"], 2)

    def roles(self, g):
        return sorted((c["optionType"], c["exercisedCoin"], c["investCoin"]) for c in self.product_calls(g))

    def test_refresh_invest_coins_only_in_invest_role(self):
        g = Fake()
        res = di.refresh(["USDT", "BTC"], get=g, invest=["ETH", "USDT"])
        # pairs BTC/USDT and ETH/BTC; invest must be ETH or USDT: (target BTC, invest USDT) and (target BTC, invest ETH)
        self.assertEqual(self.roles(g), [("CALL", "BTC", "ETH"), ("CALL", "BTC", "USDT"),
                                         ("PUT", "BTC", "ETH"), ("PUT", "BTC", "USDT")])
        self.assertEqual(res["pairs_total"], 2)
        self.assertEqual(res["universe_coins"], ["BTC", "ETH", "USDT"])

    def test_refresh_target_and_invest_combined(self):
        g = Fake()
        res = di.refresh(["USDT", "BTC"], get=g, invest=["BTC"], target=["ETH"])
        self.assertEqual(self.roles(g), [("CALL", "ETH", "BTC"), ("PUT", "ETH", "BTC")])
        self.assertEqual(res["pairs_total"], 1)  # the BTC/USDT pair has no matching request

    def test_refresh_type_selection(self):
        g = Fake()
        di.refresh(["USDT"], get=g, types=["CALL"])
        self.assertEqual({c["optionType"] for c in self.product_calls(g)}, {"CALL"})
        self.assertEqual(len(self.product_calls(g)), 2)
        g = Fake()
        di.refresh(["USDT"], get=g, types=["CALL", "PUT"], target=["USDT"])
        self.assertEqual(self.roles(g), [("CALL", "USDT", "BTC"), ("PUT", "USDT", "BTC")])

    def test_refresh_ranks_every_page(self):
        g = Fake({("PUT", "BTC", "USDT"): [item(i, 0.1) for i in range(150)],
                  ("CALL", "BTC", "USDT"): [item(1000 + i, 0.1) for i in range(5)]})
        res = di.refresh(["USDT"], get=g)
        self.assertEqual(len(res["rows"]), 155)
        self.assertNotIn("truncated_pairs", res)

    def test_rank_filter_sort_tiebreak_dedup(self):
        rows, excl = di.rank([item(1, 0.10, settle=3_000_000_000_000), item(2, 0.30), item(3, 0.10, settle=2_000_000_000_000),
                              item(4, 0.99, can=False), item(2, 0.30)])
        self.assertEqual([r["id"] for r in rows], ["2", "3", "1"])
        self.assertEqual(excl, 1)
        self.assertEqual(rows[0]["apr_pct"], 30.0)
        self.assertEqual([r["rank"] for r in rows], [1, 2, 3])
        self.assertRegex(rows[0]["settle_utc"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")

    def test_refresh_counts_failures_not_fatal(self):
        g = Fake({("PUT", "BTC", "USDT"): [item(1, 0.2)]}, fail=[("CALL", "BTC", "USDT")])
        res = di.refresh(["USDT", "BTC"], get=g)
        self.assertEqual((res["pairs_total"], res["pairs_done"], res["failures"], res["partial"]), (2, 2, 1, False))
        self.assertEqual([r["id"] for r in res["rows"]], ["1"])

    def test_refresh_non200_counted(self):
        res = di.refresh(["USDT"], get=Fake(status=500))
        self.assertEqual((res["failures"], res["pairs_done"], res["rows"]), (4, 1, []))

    def test_rate_limit_stops_partial(self):
        res = di.refresh(["USDT", "BTC"], get=Fake(status=429), workers=1)
        self.assertTrue(res["partial"])
        self.assertEqual(res["pairs_done"], 0)

    def test_budget_exhausted_is_partial(self):
        t = iter(range(0, 1000, 100))
        res = di.refresh(["USDT", "BTC"], budget_s=60, get=Fake(), clock=lambda: next(t), workers=1)
        self.assertTrue(res["partial"])
        self.assertLess(res["pairs_done"], res["pairs_total"])


class DedupeLogicTests(unittest.TestCase):
    def rows(self, *specs):
        """specs: (id, apr, strike, settle_ms, optionType)."""
        raw = []
        for i, apr, strike, settle, ot in specs:
            x = item(i, apr, settle=settle)
            x.update(strikePrice=strike, optionType=ot)
            raw.append(x)
        return di.rank(raw)[0]

    def test_keeps_highest_apr_per_key(self):
        rows = self.rows(("a", 0.10, "1700", 2_000_000_000_000, "PUT"), ("b", 0.30, "1700", 2_000_000_000_000, "PUT"),
                         ("c", 0.20, "1800", 2_000_000_000_000, "PUT"))
        out, removed = di.dedupe_strikes(rows)
        self.assertEqual([r["id"] for r in out], ["b", "c"])
        self.assertEqual([r["rank"] for r in out], [1, 2])
        self.assertEqual(removed, 1)

    def test_type_and_coins_are_part_of_the_key(self):
        rows = self.rows(("a", 0.10, "1700", 2_000_000_000_000, "PUT"), ("b", 0.30, "1700", 2_000_000_000_000, "CALL"))
        self.assertEqual(di.dedupe_strikes(rows)[1], 0)

    def test_strikes_compared_numerically(self):
        rows = self.rows(("a", 0.10, "1705", 2_000_000_000_000, "PUT"), ("b", 0.20, "1705.00", 2_000_000_000_000, "PUT"),
                         ("c", 0.15, "1705.0000", 2_000_000_000_000, "PUT"))
        out, removed = di.dedupe_strikes(rows)
        self.assertEqual(([r["id"] for r in out], removed), (["b"], 2))

    def test_tie_earlier_settle_then_lower_id(self):
        rows = self.rows(("z", 0.20, "1700", 3_000_000_000_000, "PUT"), ("y", 0.20, "1700", 2_000_000_000_000, "PUT"))
        self.assertEqual([r["id"] for r in di.dedupe_strikes(rows)[0]], ["y"])
        rows = self.rows(("z", 0.20, "1700", 2_000_000_000_000, "PUT"), ("m", 0.20, "1700", 2_000_000_000_000, "PUT"))
        self.assertEqual([r["id"] for r in di.dedupe_strikes(rows)[0]], ["m"])

    def test_same_strike_on_a_different_expiry_is_collapsed_by_design(self):
        rows = self.rows(("a", 0.10, "1700", 2_000_000_000_000, "PUT"), ("b", 0.12, "1700", 2_100_000_000_000, "PUT"))
        out, removed = di.dedupe_strikes(rows)
        self.assertEqual(([r["id"] for r in out], removed), (["b"], 1))

    def test_unparsable_strike_does_not_crash(self):
        rows = self.rows(("a", 0.10, "n/a", 2_000_000_000_000, "PUT"), ("b", 0.12, "n/a", 2_000_000_000_000, "PUT"),
                         ("c", 0.12, None, 2_000_000_000_000, "PUT"))
        self.assertEqual(di.dedupe_strikes(rows)[1], 1)


class SigningTests(unittest.TestCase):
    DOC_SECRET = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"  # Binance docs example
    DOC_QS = ("symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000"
              "&timestamp=1499827319559")
    DOC_SIG = "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"

    def test_known_signature(self):
        params = dict(p.split("=") for p in self.DOC_QS.split("&"))
        self.assertEqual(di.sign_query(params, self.DOC_SECRET), self.DOC_QS + "&signature=" + self.DOC_SIG)

    def test_signed_getter_attaches_header_timestamp_signature(self):
        seen = []
        g = di.signed_getter("FAKEKEY", "fakesecret", now_ms=lambda: 1234, send=lambda u, h: seen.append((u, h)) or (200, {}))
        g("https://x" + di.PRODUCT_LIST, dict(optionType="PUT", pageIndex=1))
        url, headers = seen[0]
        self.assertEqual(headers, {"X-MBX-APIKEY": "FAKEKEY"})
        qs, sig = url.split("?")[1].rsplit("&signature=", 1)
        self.assertEqual(qs, "optionType=PUT&pageIndex=1&timestamp=1234")
        self.assertEqual(url.split("?")[1], di.sign_query(dict(optionType="PUT", pageIndex=1, timestamp=1234), "fakesecret"))
        self.assertEqual(len(sig), 64)

    def test_credentials_env_first_then_file_else_error(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "env"
            f.write_text("OTHER=1\nBINANCE_API_KEY=filekey\nBINANCE_API_SECRET='filesecret'\n")
            self.assertEqual(di.load_credentials({}, str(f)), ("filekey", "filesecret"))
            self.assertEqual(di.load_credentials({"BINANCE_API_KEY": "ek", "BINANCE_API_SECRET": "es"}, str(f)), ("ek", "es"))
            f.write_text("BINANCE_API_KEY=onlykey\n")
            with self.assertRaises(di.CredentialsError) as cm:
                di.load_credentials({}, str(f))
            self.assertIn("BINANCE_API_SECRET", str(cm.exception))
            self.assertNotIn("onlykey", str(cm.exception))
            with self.assertRaises(di.CredentialsError):
                di.load_credentials({}, str(Path(d) / "missing"))

    def test_refresh_without_credentials_makes_no_call(self):
        from unittest import mock
        with mock.patch.object(di, "load_credentials", side_effect=di.CredentialsError("missing")), \
                mock.patch.object(di.requests, "get") as rg:
            with self.assertRaises(di.CredentialsError):
                di.refresh(["USDT"])
            rg.assert_not_called()

    def test_failure_messages_reported(self):
        res = di.refresh(["USDT"], get=Fake(fail=[("PUT", "BTC", "USDT")]))
        self.assertIn("code -1002: nope", res["failure_messages"])


FAKE_RESULT = dict(generated_utc="2026-12-01 10:00:00", partial=True, pairs_total=9, pairs_done=7, failures=3,
                   excluded_not_purchasable=5,
                   rows=di.rank([item("AAA111", 0.4321)])[0])


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        users = Path(self.tmp.name) / "users.json"
        users.write_text(json.dumps(dict(admin=auth.make_record(PASSWORD))))
        self.calls = 0

        def fake_refresh(**kw):
            self.calls += 1
            self.kw = kw
            return FAKE_RESULT
        self.app = create_app(dict(secret_key="test-key", token_dir=str(Path(self.tmp.name) / "tok"),
                                   users_path=str(users), creds_path="/nonexistent", status_secret="x",
                                   dual_refresh=fake_refresh))
        self.c = self.app.test_client()

    def login(self):
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def csrf(self):
        t = self.c.get("/admin/dual-investment", base_url=HOST).get_data(as_text=True)
        return t.split('name="csrf" value="')[1].split('"')[0]



class RouteTests(_Base):
    def test_login_required(self):
        r = self.c.get("/admin/dual-investment", base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        r = self.c.post("/admin/dual-investment/refresh", data={}, base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        self.assertEqual(self.calls, 0)

    def test_not_loaded_note_and_button(self):
        self.login()
        t = self.c.get("/admin/dual-investment", base_url=HOST).get_data(as_text=True)
        self.assertIn("Not loaded yet; press Refresh", t)
        self.assertIn("<button>Refresh</button>", t)

    def test_refresh_needs_csrf(self):
        self.login()
        self.csrf()
        r = self.c.post("/admin/dual-investment/refresh", data={}, base_url=HOST)
        self.assertEqual(r.status_code, 403)
        r = self.c.post("/admin/dual-investment/refresh", data=dict(csrf="wrong"), base_url=HOST)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, 0)

    def test_refresh_then_page_renders_ranking(self):
        self.login()
        tok = self.csrf()
        r = self.c.post("/admin/dual-investment/refresh", data=dict(csrf=tok), base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/dual-investment"))
        self.assertEqual(self.calls, 1)
        t = self.c.get("/admin/dual-investment", base_url=HOST).get_data(as_text=True)
        for s in ("AAA111", "43.21", "2026-12-01 10:00:00", "PARTIAL", "7/9", "failures 3", "excluded) 5"):
            self.assertIn(s, t)
        self.assertNotIn("Not loaded yet", t)

    def test_dashboard_links_page(self):
        self.login()
        t = self.c.get("/admin/", base_url=HOST).get_data(as_text=True)
        self.assertIn('href="/admin/dual-investment"', t)


class FilterTests(_Base):
    def setUp(self):
        super().setUp()
        raw = []
        for i in range(15):  # ids F00..F14, apr 0.50 down to 0.36, alternating type, days 1/3/7
            x = item(f"F{i:02d}", 0.50 - i * 0.01)
            x.update(optionType="CALL" if i % 2 == 0 else "PUT", duration=(1, 3, 7)[i % 3],
                     investCoin="USDT" if i < 12 else "ETH", exercisedCoin="BTC" if i < 12 else "SOL")
            raw.append(x)
        rows, ex = di.rank(raw)
        self.res = dict(FAKE_RESULT, rows=rows)
        self.login()

    def page(self, qs=""):
        return self.c.get("/admin/dual-investment" + qs, base_url=HOST).get_data(as_text=True)

    def fill(self):
        # the route's fake refresh returns FAKE_RESULT; swap its rows in place
        FAKE_RESULT["rows"], self._old = self.res["rows"], FAKE_RESULT["rows"]
        self.addCleanup(lambda: FAKE_RESULT.__setitem__("rows", self._old))
        self.c.post("/admin/dual-investment/refresh", data=dict(csrf=self.csrf()), base_url=HOST)

    def ids(self, t):
        import re
        return re.findall(r"<td>(F\d\d)</td></tr>", t)

    def many(self, n=130):
        FAKE_RESULT["rows"], old = di.rank([item(f"G{i:03d}", 1 + i / 1000) for i in range(n)])[0], FAKE_RESULT["rows"]
        self.addCleanup(lambda: FAKE_RESULT.__setitem__("rows", old))
        self.c.post("/admin/dual-investment/refresh", data=dict(csrf=self.csrf()), base_url=HOST)

    def test_default_top10_and_top100(self):
        self.many()
        t = self.page()
        self.assertEqual(len(re.findall(r"<td>(G\d{3})</td></tr>", t)), 10)
        self.assertIn("130 of 130 listings match; showing top 10 of 130 matching", t)
        self.assertIn("Show top 100", t)
        self.assertNotIn("Show all", t)
        t = self.page("?show=top100&invest=USDT&optionType=PUT")
        self.assertEqual(len(re.findall(r"<td>(G\d{3})</td></tr>", t)), 100)
        self.assertIn("showing top 100 of 130 matching", t)
        self.assertIn("<tr><td>100</td>", t)
        self.assertNotIn("<tr><td>101</td>", t)
        self.assertIn("Show top 10", t)
        self.assertIn('href="/admin/dual-investment?optionType=PUT&amp;invest=USDT&amp;show=top10"', t)
        t = self.page("?invest=USDT")
        self.assertIn('href="/admin/dual-investment?invest=USDT&amp;show=top100"', t)

    def test_show_other_values_mean_top10(self):
        self.many()
        for qs in ("?show=all", "?show=TOP100", "?show=", "?show=top1000"):
            self.assertEqual(len(re.findall(r"<td>(G\d{3})</td></tr>", self.page(qs))), 10, qs)

    def test_refresh_redirect_keeps_show(self):
        r = self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf(), show="top100"))
        self.assertIn("show=top100", r.headers["Location"])
        r = self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf()))
        self.assertNotIn("show", r.headers["Location"])

    def test_refresh_posts_filters_and_page_shows_fetched_for(self):
        self.fill()
        self.c.post("/admin/dual-investment/refresh", base_url=HOST,
                    data=dict(csrf=self.csrf(), optionType="PUT", invest="usdt", tenor="3", minapr="12.5"))
        self.assertEqual(self.kw, dict(types=["PUT"], invest=["USDT"], target=[]))
        t = self.page("?show=top100")
        self.assertIn("fetched for: type=PUT, invest=USDT, target=any", t)
        self.assertIn("tenor=3", t)
        r = self.c.post("/admin/dual-investment/refresh", base_url=HOST,
                        data=dict(csrf=self.csrf(), optionType=["PUT", "CALL", "XX"], invest=["usdt", "eth", ""], target="SOL"))
        self.assertEqual(self.kw, dict(types=["CALL", "PUT"], invest=["ETH", "USDT"], target=["SOL"]))
        self.assertIn("optionType=CALL&optionType=PUT&invest=ETH&invest=USDT&target=SOL", r.headers["Location"])
        self.assertIn("fetched for: type=CALL,PUT, invest=ETH,USDT, target=SOL", self.page())
        self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf()))
        self.assertEqual(self.kw, dict(types=[], invest=[], target=[]))
        self.assertIn("fetched for: type=any, invest=any, target=any", self.page())

    def test_filters(self):
        self.fill()
        t = self.page("?optionType=CALL")
        self.assertIn("8 of 15 listings match", t)
        self.assertIn("15 of 15 listings match", self.page("?optionType=CALL&optionType=PUT"))
        self.assertEqual(self.ids(self.page("?target=SOL")), ["F12", "F13", "F14"])
        self.assertEqual(self.ids(self.page("?invest=ETH")), ["F12", "F13", "F14"])
        self.assertIn("15 of 15 listings match", self.page("?invest=USDT&invest=eth"))
        self.assertIn("6 of 15 listings match", self.page("?invest=USDT&target=BTC&optionType=PUT"))
        self.assertIn("0 of 15 listings match", self.page("?invest=ETH&target=BTC"))
        self.assertIn("3 of 15 listings match", self.page("?invest=ETH&invest=USDT&target=SOL"))
        t = self.page("?minapr=45")
        self.assertIn("6 of 15 listings match", t)
        t = self.page("?tenor=3")
        self.assertEqual(len(self.ids(t)), 5)
        t = self.page("?optionType=PUT&minapr=40&tenor=7")
        self.assertIn("<option selected>PUT</option>", t)
        self.assertNotIn("<option selected>CALL</option>", t)
        self.assertIn('<option value="7" selected>7</option>', t)

    def test_multi_selects_render_and_keep_selection(self):
        self.fill()
        t = self.page("?optionType=CALL&optionType=PUT&invest=USDT&invest=ETH&target=SOL")
        self.assertEqual(len(re.findall(r'<select name="(?:optionType|invest|target)" multiple', t)), 3)
        self.assertIn('name="invest" multiple size="8"', t)
        self.assertIn("<option selected>CALL</option>", t)
        self.assertIn("<option selected>PUT</option>", t)
        sel = t.split('name="invest" multiple')[1].split("</select>")[0]
        self.assertIn("<option selected>USDT</option>", sel)
        self.assertIn("<option selected>ETH</option>", sel)
        tsel = t.split('name="target" multiple')[1].split("</select>")[0]
        self.assertIn("<option selected>SOL</option>", tsel)
        self.assertIn("<option>BTC</option>", tsel)
        self.assertIn('<input type="hidden" name="invest" value="ETH">', t)  # carried to the Refresh form

    def test_rank_is_full_ranking_rank(self):
        self.fill()
        t = self.page("?target=SOL")
        self.assertIn("<tr><td>13</td>", t)

    def test_bad_params_fall_back(self):
        self.fill()
        for qs in ("?optionType=XX&invest=NOPE&target=&minapr=abc&tenor=zz&show=bogus", "?minapr=-5",
                   "?minapr=nan", "?tenor=999", "?minapr=", "?invest=%00", "?invest=a%20b&target=%C3%A9", "?coin=SOL"):
            r = self.c.get("/admin/dual-investment" + qs, base_url=HOST)
            self.assertEqual(r.status_code, 200, qs)
            self.assertIn("15 of 15 listings match", r.get_data(as_text=True), qs)

    def dedupe_rows(self):
        raw = []
        for i, (apr, strike) in enumerate([(0.50, "100"), (0.40, "100.0"), (0.30, "200"), (0.20, "200.00"), (0.10, "300")]):
            x = item(f"D{i}", apr)
            x.update(strikePrice=strike, optionType="PUT")
            raw.append(x)
        FAKE_RESULT["rows"], old = di.rank(raw)[0], FAKE_RESULT["rows"]
        self.addCleanup(lambda: FAKE_RESULT.__setitem__("rows", old))
        self.c.post("/admin/dual-investment/refresh", data=dict(csrf=self.csrf()), base_url=HOST)

    def test_dedupe_off_by_default_and_on_with_1(self):
        self.dedupe_rows()
        t = self.page()
        self.assertEqual(re.findall(r"<td>(D\d)</td></tr>", t), ["D0", "D1", "D2", "D3", "D4"])
        self.assertNotIn("dedupe hid", t)
        self.assertIn("<input type=\"checkbox\" name=\"dedupe\" value=\"1\"> Only one listing per strike (keep highest APR)", t)
        t = self.page("?dedupe=1")
        self.assertEqual(re.findall(r"<td>(D\d)</td></tr>", t), ["D0", "D2", "D4"])
        self.assertIn("3 of 5 listings match; dedupe hid 2;", t)
        self.assertIn('name="dedupe" value="1" checked', t)
        self.assertIn("<tr><td>3</td>", t)  # ranks re-numbered over the deduped list
        self.assertNotIn("<tr><td>4</td>", t)

    def test_dedupe_bad_values_mean_off(self):
        self.dedupe_rows()
        for qs in ("?dedupe=0", "?dedupe=yes", "?dedupe=", "?dedupe=true", "?dedupe=11"):
            self.assertNotIn("dedupe hid", self.page(qs), qs)
        self.assertIn("dedupe hid 2", self.page("?dedupe=0&dedupe=1"))

    def test_dedupe_kept_in_links_form_and_redirect(self):
        self.dedupe_rows()
        t = self.page("?dedupe=1")
        self.assertIn('href="/admin/dual-investment?dedupe=1&amp;show=top100"', t)
        self.assertIn('<input type="hidden" name="dedupe" value="1">', t)  # Refresh form
        r = self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf(), dedupe="1"))
        self.assertIn("dedupe=1", r.headers["Location"])
        r = self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf(), dedupe="x"))
        self.assertNotIn("dedupe", r.headers["Location"])

    def test_dedupe_does_not_change_the_refresh_request(self):
        self.dedupe_rows()
        self.c.post("/admin/dual-investment/refresh", base_url=HOST, data=dict(csrf=self.csrf(), dedupe="1"))
        self.assertEqual(self.kw, dict(types=[], invest=[], target=[]))

    def test_requires_login_with_params(self):
        self.c.get("/admin/logout", base_url=HOST)
        c2 = self.app.test_client()
        r = c2.get("/admin/dual-investment?invest=BTC", base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))


if __name__ == "__main__":
    unittest.main()

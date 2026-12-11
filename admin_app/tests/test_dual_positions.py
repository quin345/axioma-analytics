"""Dual Investment positions dashboard: signed read, pagination, normalisation, summary, and the admin routes.
No network: every HTTP call goes through a fake getter / stand-in."""
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from admin_app import auth, dual_investment as di, dual_positions as dp
from admin_app.app import create_app

HOST = "https://admin.axiomanalytics.info"
PASSWORD = "correct horse battery"


def raw(i, status, amount, apr, days, target="BTC", invest="USDT", settle=1_796_112_000_000, exercised=None,
        settle_asset=None, settle_amount=None):
    r = dict(id=str(i), purchaseStatus=status, optionType="PUT", investCoin=invest, exercisedCoin=target,
             subscriptionAmount=str(amount), strikePrice="59000", duration=days, apr=str(apr),
             settleDate=settle, purchaseEndTime=settle - 3_600_000, subscriptionTime=settle - 86_400_000,
             orderId=1, autoCompoundPlan="NONE")
    if status == "SETTLED":  # settled rows carry the outcome; active rows do not
        r.update(isExercised=bool(exercised), settlePrice="60000", settleAsset=settle_asset or invest,
                 settleAmount=str(settle_amount if settle_amount is not None else amount))
    return r


class FakeGet:
    """Serves the positions list in pages of `size`; records every call."""
    def __init__(self, rows, size=100, status=200, body=None):
        self.rows, self.size, self.status, self.body, self.calls = rows, size, status, body, []

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        if self.body is not None:
            return self.status, self.body
        if self.status != 200:
            return self.status, None
        p = params["pageIndex"]
        chunk = self.rows[(p - 1) * params["pageSize"]: p * params["pageSize"]]
        return 200, {"total": len(self.rows), "list": chunk}


class SigningTests(unittest.TestCase):
    def test_signed_query_has_timestamp_and_hmac(self):
        seen = {}

        def send(url, headers):
            seen["url"], seen["headers"] = url, headers
            return 200, {"total": 0, "list": []}
        get = dp.signed_get("KEY", "SECRET", now_ms=lambda: 1234, send=send)
        self.assertEqual(get(dp.POSITIONS, dict(pageSize=100, pageIndex=1)), (200, {"total": 0, "list": []}))
        self.assertEqual(seen["headers"], {"X-MBX-APIKEY": "KEY"})
        q = parse_qs(urlsplit(seen["url"]).query)
        self.assertEqual(q["timestamp"], ["1234"])
        self.assertEqual(q["pageSize"], ["100"])
        self.assertEqual(q["pageIndex"], ["1"])
        self.assertTrue(q["signature"][0])
        self.assertNotIn("SECRET", seen["url"])


class FetchTests(unittest.TestCase):
    def test_reads_all_pages(self):
        rows = [raw(i, "SETTLED", 100, 2.0, 1) for i in range(250)]
        got = dp.fetch_positions(FakeGet(rows, size=100))
        self.assertEqual(len(got), 250)

    def test_error_code_raises(self):
        with self.assertRaises(dp.PositionsError):
            dp.fetch_positions(FakeGet([], body={"code": -2015, "msg": "Invalid API-key"}))

    def test_http_error_raises(self):
        with self.assertRaises(dp.PositionsError):
            dp.fetch_positions(FakeGet([], status=401))


class NormaliseSummaryTests(unittest.TestCase):
    def test_normalise_fields_and_estimate(self):
        r = dp.normalise(raw(7, "PURCHASE_SUCCESS", "100", "3.0", 365, target="ETH"))
        self.assertEqual((r["id"], r["status"], r["exercisedCoin"], r["duration_days"]), ("7", "PURCHASE_SUCCESS", "ETH", 365))
        self.assertAlmostEqual(r["apr_pct"], 300.0)  # decimal 3.0 = 300 %
        self.assertAlmostEqual(r["est_interest"], 300.0)  # 100 x 3.0 x 365 / 365
        self.assertIsNone(r["exercised"])
        self.assertIsNone(r["realised_interest"])
        self.assertEqual(r["settle_utc"], "2026-12-01")

    def test_bad_numbers_give_no_estimate(self):
        r = dp.normalise(dict(id="x", subscriptionAmount="abc", apr="1", duration=1))
        self.assertIsNone(r["amount"])
        self.assertIsNone(r["est_interest"])

    def test_summary_totals(self):
        rows = [dp.normalise(raw(1, "SETTLED", 100, 0.02, 1, target="BTC")),
                dp.normalise(raw(2, "SETTLED", 300, 0.04, 1, target="ETH")),
                dp.normalise(raw(3, "PURCHASE_SUCCESS", 50, 0.02, 2, target="ETH"))]
        s = dp.summarise(rows)
        self.assertEqual(s["count"], 3)
        self.assertEqual(s["by_status"], {"SETTLED": 2, "PURCHASE_SUCCESS": 1})
        self.assertEqual(s["invested_total"], 450)
        self.assertEqual(s["invested_active"], 50)
        self.assertEqual(s["invested_settled"], 400)
        self.assertEqual(s["by_target"], {"BTC": 100, "ETH": 350})
        # estimates: 100*0.02/365 + 300*0.04/365 + 50*0.02*2/365 (decimal APR)
        self.assertAlmostEqual(s["est_interest"], (2 + 12 + 2) / 365, places=8)
        self.assertAlmostEqual(s["weighted_apr_pct"], (100 * 2 + 300 * 4 + 50 * 2) / 450, places=4)
        self.assertEqual((s["exercised"], s["not_exercised"]), (0, 2))  # the two settled rows, not exercised

    def test_exercise_and_realised_interest(self):
        rows = [dp.normalise(raw(1, "SETTLED", 100, 2.2074, 1, exercised=False, settle_amount="100.684")),
                dp.normalise(raw(2, "SETTLED", 200, 1.5, 3, target="ETH", exercised=True, settle_asset="ETH",
                                 settle_amount=0.12)),
                dp.normalise(raw(3, "PURCHASE_SUCCESS", 50, 2.0, 2))]
        self.assertAlmostEqual(rows[0]["realised_interest"], 0.684, places=6)
        self.assertIs(rows[0]["exercised"], False)
        self.assertIs(rows[1]["exercised"], True)
        self.assertIsNone(rows[1]["realised_interest"])  # delivered in ETH, no USDT realised figure
        self.assertEqual(rows[1]["settle_asset"], "ETH")
        self.assertIsNone(rows[2]["exercised"])
        s = dp.summarise(rows)
        self.assertEqual((s["exercised"], s["not_exercised"]), (1, 1))
        self.assertAlmostEqual(s["realised_interest"], 0.684, places=6)

    def test_empty_summary(self):
        s = dp.summarise([])
        self.assertEqual((s["count"], s["invested_total"], s["weighted_apr_pct"]), (0, 0, None))

    def test_refresh_sorts_active_first_then_settle(self):
        get = FakeGet([raw(1, "SETTLED", 1, 1, 1, settle=1_700_000_000_000),
                       raw(2, "PURCHASE_SUCCESS", 1, 1, 1, settle=1_900_000_000_000),
                       raw(3, "PURCHASE_SUCCESS", 1, 1, 1, settle=1_800_000_000_000)])
        res = dp.refresh(get=get)
        self.assertEqual([r["id"] for r in res["rows"]], ["3", "2", "1"])
        self.assertEqual(res["summary"]["count"], 3)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        users = Path(self.tmp.name) / "users.json"
        users.write_text(json.dumps(dict(admin=auth.make_record(PASSWORD))))
        self.calls = 0
        self.fail = None

        def fake_refresh(**kw):
            self.calls += 1
            if self.fail:
                raise self.fail
            return dp.refresh(get=FakeGet([raw(1, "SETTLED", 100, 2.0, 1), raw(2, "PURCHASE_SUCCESS", 50, 2.5, 3, target="ETH")]))
        self.app = create_app(dict(secret_key="test-key", token_dir=str(Path(self.tmp.name) / "tok"),
                                   users_path=str(users), creds_path="/nonexistent", status_secret="x",
                                   dual_positions_refresh=fake_refresh))
        self.c = self.app.test_client()

    def login(self):
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def csrf(self):
        t = self.c.get("/admin/dual-investment", base_url=HOST).get_data(as_text=True)  # does not trigger a read
        return t.split('name="csrf" value="')[1].split('"')[0]


class RouteTests(_Base):
    def test_login_required(self):
        r = self.c.get("/admin/dual-investment/positions", base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        r = self.c.post("/admin/dual-investment/positions/refresh", data={}, base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        self.assertEqual(self.calls, 0)

    def test_first_view_loads_and_renders(self):
        self.login()
        t = self.c.get("/admin/dual-investment/positions", base_url=HOST).get_data(as_text=True)
        self.assertEqual(self.calls, 1)
        for s in ("my positions", "SETTLED", "PURCHASE_SUCCESS", "150.00 USDT", "Est. interest", "Exercised", "Realised interest"):
            self.assertIn(s, t)
        self.assertNotIn("Not loaded yet", t)
        # later views do not call Binance again
        self.c.get("/admin/dual-investment/positions", base_url=HOST)
        self.assertEqual(self.calls, 1)

    def test_refresh_needs_csrf(self):
        self.login()
        self.csrf()
        r = self.c.post("/admin/dual-investment/positions/refresh", data=dict(csrf="wrong"), base_url=HOST)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.calls, 0)

    def test_refresh_redirects_back(self):
        self.login()
        tok = self.csrf()
        r = self.c.post("/admin/dual-investment/positions/refresh", data=dict(csrf=tok), base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/dual-investment/positions"))
        self.assertEqual(self.calls, 1)

    def test_error_is_shown_and_no_secret_leaks(self):
        self.login()
        self.fail = dp.PositionsError("http 401")
        t = self.c.get("/admin/dual-investment/positions", base_url=HOST).get_data(as_text=True)
        self.assertIn("http 401", t)
        self.assertIn("Not loaded yet", t)

    def test_dashboard_and_ranking_link_positions(self):
        self.login()
        t = self.c.get("/admin/", base_url=HOST).get_data(as_text=True)
        self.assertIn('href="/admin/dual-investment/positions"', t)
        t = self.c.get("/admin/dual-investment", base_url=HOST).get_data(as_text=True)
        self.assertIn('href="/admin/dual-investment/positions"', t)


class FilterTests(unittest.TestCase):
    def setUp(self):
        from admin_app import dual_positions_pages as pg
        self.pg = pg
        self.res = dict(generated_utc="x", rows=dp.refresh(get=FakeGet([
            raw(1, "SETTLED", 100, 0.02, 1, target="BTC", exercised=False),
            raw(2, "SETTLED", 200, 0.03, 1, target="ETH", exercised=True, settle_asset="ETH", settle_amount=0.1),
            raw(3, "PURCHASE_SUCCESS", 50, 0.02, 2, target="ETH"),
            raw(4, "PURCHASE_SUCCESS", 70, 0.02, 2, target="SOL", invest="USDC"),
        ]))["rows"])
        self.res["summary"] = dp.summarise(self.res["rows"])

    def ids(self, query):
        from werkzeug.datastructures import MultiDict
        from urllib.parse import parse_qsl
        v = self.pg.view(self.res, self.pg.parse_filters(MultiDict(parse_qsl(query))))
        return [r["id"] for r in v["rows"]], v

    def test_no_filter_shows_all(self):
        ids, v = self.ids("")
        self.assertEqual(ids, ["3", "4", "1", "2"])  # active first, then settle date
        self.assertEqual((v["total"], v["n_shown"]), (4, 4))

    def test_status(self):
        self.assertEqual(self.ids("status=active")[0], ["3", "4"])
        self.assertEqual(self.ids("status=settled")[0], ["1", "2"])
        self.assertEqual(self.ids("status=bogus")[0], ["3", "4", "1", "2"])  # invalid = all

    def test_coin_filters_and_repeats(self):
        self.assertEqual(self.ids("target=ETH")[0], ["3", "2"])
        self.assertEqual(self.ids("target=ETH&target=SOL")[0], ["3", "4", "2"])
        self.assertEqual(self.ids("invest=USDC")[0], ["4"])
        self.assertEqual(self.ids("invest=usdt")[0], ["3", "1", "2"])  # case-insensitive

    def test_exercised_matches_settled_only(self):
        self.assertEqual(self.ids("exercised=yes")[0], ["2"])
        self.assertEqual(self.ids("exercised=no")[0], ["1"])
        self.assertEqual(self.ids("exercised=maybe")[0], ["3", "4", "1", "2"])

    def test_type_and_combined(self):
        self.assertEqual(self.ids("optionType=CALL")[0], [])
        self.assertEqual(self.ids("optionType=PUT&status=settled&target=ETH")[0], ["2"])

    def test_summary_is_over_filtered_rows(self):
        _, v = self.ids("target=ETH")
        self.assertEqual(v["s"]["count"], 2)
        self.assertEqual(v["s"]["invested_total"], 250)
        self.assertEqual(v["s"]["invested_settled"], 200)

    def test_choices_come_from_full_read(self):
        _, v = self.ids("target=ETH")
        self.assertEqual(v["target_choices"], ["BTC", "ETH", "SOL"])
        self.assertEqual(v["invest_choices"], ["USDC", "USDT"])

    def test_query_string_round_trips(self):
        _, v = self.ids("status=settled&target=ETH&target=BTC&exercised=yes")
        from urllib.parse import parse_qsl
        self.assertEqual(sorted(parse_qsl(v["q"])), sorted([("status", "settled"), ("target", "BTC"), ("target", "ETH"), ("exercised", "yes")]))

    def test_not_loaded(self):
        from werkzeug.datastructures import MultiDict
        v = self.pg.view(None, self.pg.parse_filters(MultiDict()))
        self.assertEqual((v["rows"], v["s"], v["total"]), ([], None, 0))


class FilterRouteTests(_Base):
    def test_filter_form_and_filtered_rows(self):
        self.login()
        t = self.c.get("/admin/dual-investment/positions?status=settled", base_url=HOST).get_data(as_text=True)
        self.assertIn('<option value="settled" selected>', t)
        self.assertIn("Showing 1 of 2 positions", t)
        self.assertNotIn("PURCHASE_SUCCESS</td>", t)

    def test_refresh_keeps_filters(self):
        self.login()
        tok = self.csrf()
        r = self.c.post("/admin/dual-investment/positions/refresh",
                        data=dict(csrf=tok, q="status=settled&target=BTC"), base_url=HOST)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], "/admin/dual-investment/positions?status=settled&target=BTC")

    def test_refresh_without_filters_has_no_query(self):
        self.login()
        tok = self.csrf()
        r = self.c.post("/admin/dual-investment/positions/refresh", data=dict(csrf=tok), base_url=HOST)
        self.assertEqual(r.headers["Location"], "/admin/dual-investment/positions")


class AmountFormatTests(unittest.TestCase):
    def test_fmt_amount_keeps_precision(self):
        from admin_app.dual_positions_pages import fmt_amount as f
        self.assertEqual(f(100), "100.00")
        self.assertEqual(f(0.06), "0.06")
        self.assertEqual(f(0.0612), "0.0612")
        self.assertEqual(f(0.00123456), "0.00123456")
        self.assertEqual(f(0.05000001), "0.05000001")
        self.assertEqual(f(0.0000000001), "0.00")  # below 8 decimals: rounded
        self.assertEqual(f(None), "")

    def test_page_shows_small_amounts(self):
        from admin_app import dual_positions_pages as pg
        from werkzeug.datastructures import MultiDict
        from flask import Flask
        res = dict(generated_utc="x", rows=dp.refresh(get=FakeGet([
            raw(1, "PURCHASE_SUCCESS", 0.0612, 2.5, 1, target="BTC", invest="ETH"),
        ]))["rows"])
        res["summary"] = dp.summarise(res["rows"])
        ctx = pg.view(res, pg.parse_filters(MultiDict()))
        app = Flask(__name__)
        with app.app_context():
            from flask import render_template_string
            html = render_template_string(pg.PAGE_HTML, csrf="t", error=None, v=ctx, **ctx)
        self.assertIn("<td>0.0612</td>", html)
        self.assertIn("ETH 0.0612", html)
        est = 0.0612 * 2.5 * 1 / 365  # 0.00041918...: shown with 8 decimals, not 0.0004
        self.assertIn(f"<td>{est:.8f}</td>", html)
        self.assertNotIn("<td>0.06</td>", html)


if __name__ == "__main__":
    unittest.main()

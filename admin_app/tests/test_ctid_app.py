"""cTrader ID pages of the admin app: fakes only (ctid client, collector helper), temp dirs, no network."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from admin_app import auth, ctid_store, token_store
from admin_app.app import create_app
from admin_app.tests.test_admin import ACCESS, HOST, PASSWORD, REFRESH, FakeCtidClient, FakeHttp

NOW = 1_700_000_000.0
PAIR = {"accessToken": "ACC-one", "refreshToken": "REF-one", "expiresIn": 2592000, "obtained_at_epoch": int(NOW)}
SECRETS = (ACCESS, REFRESH, "csecret456", "ACC-one", "REF-one", "ACC-old", "REF-old")


class FakeHelper:
    """subprocess.run stand-in for collector-ctl: answers `list` with `rows`, records everything else."""

    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.calls = rows or [], fail, []

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if self.fail:
            raise OSError("no helper")
        verb = argv[3]
        if verb == "list":
            return SimpleNamespace(returncode=0, stdout=json.dumps({"collectors": self.rows}) + "\n", stderr="")
        return SimpleNamespace(returncode=0, stdout=f"{verb} done\n", stderr="")


def collector_row(account=111, active=True, backfill=False, symbol="ETHUSD"):
    inst = f"icmarketssc-{account}-{symbol}"
    return {"instance": inst, "account": str(account), "host": "demo", "broker": "icmarketssc", "symbol": symbol,
            "sink": "bus", "active": active, "sub": "running", "enabled": True, "backfill": backfill}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.dir = str(root / "tokens")
        os.mkdir(self.dir, 0o700)
        self.ct = root / "ct"
        self.ct.mkdir()
        self.units = root / "units"
        self.units.mkdir()
        creds = root / "app.env"
        creds.write_text("CTRADER_APP_CLIENT_ID=cid123\nCTRADER_APP_CLIENT_SECRET=csecret456\n")
        users = root / "users.json"
        users.write_text(json.dumps({"admin": auth.make_record(PASSWORD)}))
        self.now = [NOW]
        self.client = FakeCtidClient()
        self.helper = FakeHelper()
        self.http = FakeHttp()
        self.app = create_app({"secret_key": "k", "token_dir": self.dir, "users_path": str(users),
                               "creds_path": str(creds), "http": self.http, "ctid_client": self.client,
                               "collector_run": self.helper, "clock": lambda: self.now[0],
                               "instances_ct_dir": self.ct, "instances_unit_dir": self.units,
                               "systemctl_run": lambda *a, **k: SimpleNamespace(returncode=3, stdout="", stderr="")})
        self.c = self.app.test_client()
        r = self.c.post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def get(self, url):
        return self.c.get(url, base_url=HOST)

    def csrf(self):
        self.get("/admin/")  # the dashboard sets the session token
        with self.c.session_transaction(base_url=HOST) as s:
            return s["csrf"]

    def post(self, url, data=None, csrf=True):
        d = dict(data or {})
        if csrf:
            d["csrf"] = self.csrf()
        return self.c.post(url, data=d, base_url=HOST)

    def put_account(self, i, uid=777, live=False, **extra):
        token_store.ensure_accounts_dir(self.dir)
        rec = dict(PAIR, account_id=i, is_live=live, broker=None, trader_login=9000 + i, **extra)
        if uid is not None:
            rec["ctid_user_id"] = uid
        token_store.atomic_write(token_store.account_path(i, self.dir), json.dumps(rec))

    def login_ctid(self):
        state = self.get_state()
        r = self.get(f"/auto-trade/callback?state={state}&code=C")
        self.assertEqual(r.status_code, 200)

    def get_state(self):
        from urllib.parse import parse_qs, urlparse
        r = self.get("/ctrader/login")
        return parse_qs(urlparse(r.headers["Location"]).query)["state"][0]

    def bot(self, name, account):
        (self.ct / f"config.{name}.toml").write_text(f'[instance]\nname = "{name}"\n[execution]\naccount = "{account}"\n')

    def no_secrets(self, text):
        for s in SECRETS:
            self.assertNotIn(s, text)


class DashboardTests(Base):
    def test_dashboard_with_ctid_and_unassigned_account(self):
        self.login_ctid()
        self.put_account(333, uid=None)
        self.helper.rows = [collector_row(111)]
        self.bot("bot1", 111)
        r = self.get("/admin/")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        for s in ("cTrader ID 777", "Unassigned accounts", "Identify", "Log in with cTrader ID", "Sign in with Google",
                  "/ctrader/login/google", "unified", "bot1", "icmarketssc-111-ETHUSD", "LIVE",
                  "/admin/catalog?account=111", "/admin/collectors/new?account=333", "pending",
                  "Refresh account details", "Refresh tokens now", "/admin/ctid/777/delete"):
            self.assertIn(s, body)
        self.assertNotIn("Legacy token stores", body)
        self.no_secrets(body)
        self.assertEqual(body.count("/admin/catalog?account=222"), 0)  # live account: disabled, no link

    def test_collector_list_unavailable_is_shown_as_unknown(self):
        self.login_ctid()
        self.helper.fail = True
        r = self.get("/admin/")
        self.assertEqual(r.status_code, 200)

    def test_split_pairs_say_log_in_again(self):
        self.login_ctid()
        s = token_store.read_store(token_store.account_path(222, self.dir))
        s["refreshToken"] = "REF-old"
        token_store.atomic_write(token_store.account_path(222, self.dir), json.dumps(s))
        body = self.get("/admin/").get_data(as_text=True)
        self.assertIn("2 token pairs: log in again", body)
        self.no_secrets(body)

    def test_forget_only_for_unlisted_unused_accounts(self):
        self.login_ctid()
        self.assertNotIn("/accounts/111/forget", self.get("/admin/").get_data(as_text=True))
        self.client.accounts = self.client.accounts[1:]  # 111 no longer listed
        self.login_ctid()
        self.assertIn("/admin/ctid/777/accounts/111/forget", self.get("/admin/").get_data(as_text=True))
        self.bot("bot1", 111)
        self.assertNotIn("/accounts/111/forget", self.get("/admin/").get_data(as_text=True))


class LoginTests(Base):
    def test_google_page_has_popup_script_and_link_fallback(self):
        r = self.get("/ctrader/login/google")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("window.open(", body)
        self.assertIn('"ctid", "width=520,height=720"', body)
        self.assertIn('href="https://id.ctrader.com/connect/google?keepAuth=1"', body)
        self.assertIn('href="/ctrader/login"', body)
        # no CSP / COOP header that would block the inline script or the popup
        for h in ("Content-Security-Policy", "Cross-Origin-Opener-Policy"):
            self.assertNotIn(h, r.headers)

    def test_login_state_is_bound_to_the_redirect_key(self):
        state = self.get_state()
        self.assertEqual(self.get(f"/data-collector/callback?state={state}&code=C").status_code, 400)
        self.assertEqual(self.http.calls, [])
        # the state was consumed by the rejected attempt
        self.assertEqual(self.get(f"/auto-trade/callback?state={state}&code=C").status_code, 400)

    def test_result_shows_moves_and_unlisted(self):
        self.put_account(111, uid=555)
        self.put_account(999, uid=777)
        state = self.get_state()
        r = self.get(f"/auto-trade/callback?state={state}&code=C")
        body = r.get_data(as_text=True)
        self.assertIn("moved from ID 555", body)
        self.assertIn("999", body)
        self.assertIn("No longer listed", body)
        self.no_secrets(body)

    def test_empty_snapshot_is_502_and_writes_nothing(self):
        self.client.accounts = []
        state = self.get_state()
        r = self.get(f"/auto-trade/callback?state={state}&code=C")
        self.assertEqual(r.status_code, 502)
        self.assertIn("Tick ALL accounts", r.get_data(as_text=True))
        self.assertEqual(token_store.list_account_paths(self.dir), [])


class PostRoutesCsrfTests(Base):
    def test_every_post_requires_csrf(self):
        self.login_ctid()
        for url in ("/admin/ctid/777/label", "/admin/ctid/777/details", "/admin/ctid/777/refresh",
                    "/admin/ctid/777/delete", "/admin/ctid/777/accounts/111/forget", "/admin/accounts/adopt",
                    "/admin/collectors/new", "/admin/collectors/icmarketssc-111-ETHUSD/stop",
                    "/admin/collectors/icmarketssc-111-ETHUSD/start", "/admin/collectors/icmarketssc-111-ETHUSD/remove"):
            with self.subTest(url=url):
                self.assertEqual(self.post(url, {"confirm": "1", "confirm_id": "777"}, csrf=False).status_code, 403)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 2)
        self.assertFalse([c for c in self.helper.calls if c[3] != "list"])

    def test_login_required(self):
        c = self.app.test_client()
        for url in ("/admin/ctid/777/delete", "/admin/collectors/new?account=111"):
            self.assertEqual(c.get(url, base_url=HOST).headers["Location"], "/admin/login")
        self.assertEqual(c.post("/admin/accounts/adopt", base_url=HOST).headers["Location"], "/admin/login")


class CtidActionTests(Base):
    def test_label(self):
        self.login_ctid()
        self.assertEqual(self.post("/admin/ctid/777/label", {"label": "main"}).status_code, 302)
        self.assertEqual(ctid_store.read_ctid(777, self.dir)["label"], "main")
        self.assertEqual(self.post("/admin/ctid/777/label", {"label": "x" * 41}).status_code, 400)
        self.assertEqual(self.post("/admin/ctid/888/label", {"label": "a"}).status_code, 400)
        self.assertEqual(self.post("/admin/ctid/abc/label", {"label": "a"}).status_code, 404)

    def test_details_uses_the_stored_token_in_process_and_stores_metadata_only(self):
        self.login_ctid()
        self.assertEqual(self.post("/admin/ctid/777/details").status_code, 302)
        tok, accts = self.client.detail_calls[0]
        self.assertEqual(tok, ACCESS)
        self.assertEqual(sorted(a["account_id"] for a in accts), [111, 222])
        s = token_store.read_store(token_store.account_path(111, self.dir))
        self.assertEqual((s["broker"], s["broker_name"], s["accessToken"]), ("icmarketssc", "IC Markets (SC)", ACCESS))
        self.assertIn("icmarketssc", self.get("/admin/").get_data(as_text=True))

    def test_details_failure_is_generic(self):
        self.login_ctid()
        self.client.exc = RuntimeError(f"{ACCESS} csecret456")
        r = self.post("/admin/ctid/777/details")
        self.assertEqual(r.status_code, 502)
        self.no_secrets(r.get_data(as_text=True))

    def test_refresh_needs_checkbox_and_limits_to_the_members(self):
        self.login_ctid()
        self.put_account(444, uid=888, refreshToken="REF-other")
        self.assertEqual(self.post("/admin/ctid/777/refresh", {}).status_code, 400)
        self.assertEqual(self.http.calls[1:], [])
        r = self.post("/admin/ctid/777/refresh", {"confirm": "1"})
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("111.json: refreshed", body)
        self.assertNotIn("444.json", body)
        self.no_secrets(body)

    def test_adopt_identifies_unassigned_groups(self):
        self.put_account(111, uid=None)
        self.put_account(222, uid=None, live=True)
        r = self.post("/admin/accounts/adopt")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("cTrader ID 777", body)
        self.assertEqual(token_store.read_store(token_store.account_path(111, self.dir))["ctid_user_id"], 777)
        self.assertEqual(self.client.calls, ["ACC-one"])
        self.no_secrets(body)

    def test_adopt_failure_is_reported_and_leaves_files(self):
        self.put_account(111, uid=None)
        self.client.exc = RuntimeError("ACC-one boom")
        r = self.post("/admin/accounts/adopt")
        self.assertIn("failed", r.get_data(as_text=True))
        self.no_secrets(r.get_data(as_text=True))
        self.assertNotIn("ctid_user_id", token_store.read_store(token_store.account_path(111, self.dir)))

    def test_forget(self):
        self.login_ctid()
        self.assertEqual(self.post("/admin/ctid/777/accounts/111/forget").status_code, 409)  # still listed
        self.client.accounts = self.client.accounts[1:]
        self.login_ctid()
        self.bot("bot1", 111)
        self.assertEqual(self.post("/admin/ctid/777/accounts/111/forget").status_code, 409)  # used by a bot
        (self.ct / "config.bot1.toml").unlink()
        self.assertEqual(self.post("/admin/ctid/777/accounts/111/forget").status_code, 302)
        self.assertFalse(os.path.exists(token_store.account_path(111, self.dir)))


class DeleteTests(Base):
    def test_blockers_409_on_get_and_post(self):
        self.login_ctid()
        self.bot("bot1", 111)
        self.helper.rows = [collector_row(222, active=False, backfill=True, symbol="XAUUSD")]
        r = self.get("/admin/ctid/777/delete")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 409)
        self.assertIn("bot bot1 trades account 111", body)
        self.assertIn("collector icmarketssc-222-XAUUSD (stopped) on account 222", body)
        self.assertIn("tick backfill reads", body)
        self.assertNotIn("confirm_id", body)
        self.assertEqual(self.post("/admin/ctid/777/delete", {"confirm_id": "777"}).status_code, 409)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 2)

    def test_fails_closed_when_the_collector_list_is_unavailable(self):
        self.login_ctid()
        self.helper.fail = True
        r = self.get("/admin/ctid/777/delete")
        self.assertEqual(r.status_code, 409)
        self.assertIn("cannot verify", r.get_data(as_text=True))
        self.assertEqual(self.post("/admin/ctid/777/delete", {"confirm_id": "777"}).status_code, 409)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 2)

    def test_fails_closed_when_bot_discovery_fails(self):
        self.login_ctid()
        from unittest import mock
        with mock.patch("admin_app.instances.list_instances", side_effect=RuntimeError("boom")):
            r = self.get("/admin/ctid/777/delete")
            self.assertEqual(r.status_code, 409)
            self.assertIn("bot list unavailable", r.get_data(as_text=True))
            self.assertEqual(self.post("/admin/ctid/777/delete", {"confirm_id": "777"}).status_code, 409)
            self.assertEqual(self.get("/admin/").status_code, 200)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 2)

    def test_wrong_typed_id_400_then_delete(self):
        self.login_ctid()
        r = self.get("/admin/ctid/777/delete")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("does not revoke the app grant", body)
        self.assertIn("confirm_id", body)
        self.assertEqual(self.post("/admin/ctid/777/delete", {"confirm_id": "778"}).status_code, 400)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 2)
        self.assertEqual(self.post("/admin/ctid/777/delete", {"confirm_id": "777"}).status_code, 200)
        self.assertEqual(token_store.list_account_paths(self.dir), [])
        self.assertIsNone(ctid_store.read_ctid(777, self.dir))
        self.assertEqual(self.get("/admin/ctid/777/delete").status_code, 404)


class CollectorTests(Base):
    def setUp(self):
        super().setUp()
        self.login_ctid()

    def form(self, **over):
        d = {"account": "111", "broker": "icmarketssc", "sym1": "ETHUSD", "sym2": "", "sym3": "", "sym4": ""}
        d.update(over)
        return d

    def test_form_prefills_host_and_broker(self):
        self.post("/admin/ctid/777/details")
        body = self.get("/admin/collectors/new?account=222").get_data(as_text=True)
        self.assertIn("(live)", body)
        self.assertIn('value="icmarketssc"', body)
        self.assertEqual(self.get("/admin/collectors/new?account=999").status_code, 404)
        self.assertEqual(self.get("/admin/collectors/new?account=1;x").status_code, 404)

    def test_create_resolves_symbols_and_calls_the_helper(self):
        r = self.post("/admin/collectors/new", self.form(sym1="ethusd", sym2="XAUUSD"))
        self.assertEqual(r.status_code, 200)
        create = [c for c in self.helper.calls if c[3] == "create"][0]
        self.assertEqual(create[4:], ["111", "demo", "icmarketssc", "ETHUSD:2", "XAUUSD:41"])
        self.assertEqual(self.client.symbol_calls, [("demo", 111)])
        self.assertIn("create done", r.get_data(as_text=True))

    def test_create_unknown_symbol_shows_near_names_and_runs_nothing(self):
        self.client.symbols += [{"symbol_id": 3, "name": "ETHEUR", "enabled": True}]
        r = self.post("/admin/collectors/new", self.form(sym1="ETHXYZ"))
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 400)
        self.assertIn("ETHUSD, ETHEUR", body.replace("ETHEUR, ETHUSD", "ETHUSD, ETHEUR"))
        self.assertFalse([c for c in self.helper.calls if c[3] == "create"])

    def test_create_validation(self):
        for bad in (self.form(broker="Bad Broker"), self.form(broker="x;y"), self.form(sym1=""),
                    self.form(sym1="A;B")):
            self.assertIn(self.post("/admin/collectors/new", bad).status_code, (400,))
        self.assertFalse([c for c in self.helper.calls if c[3] == "create"])
        self.assertEqual(self.post("/admin/collectors/new", self.form(account="0")).status_code, 404)

    def test_create_symbol_listing_failure_is_generic(self):
        self.client.exc = RuntimeError(f"{ACCESS}")
        r = self.post("/admin/collectors/new", self.form())
        self.assertEqual(r.status_code, 502)
        self.no_secrets(r.get_data(as_text=True))

    def test_actions(self):
        inst = "icmarketssc-111-ETHUSD"
        for action in ("stop", "start"):
            self.assertEqual(self.post(f"/admin/collectors/{inst}/{action}").status_code, 200)
            self.assertEqual(self.helper.calls[-1][3:], [action, inst])
        self.assertEqual(self.post(f"/admin/collectors/{inst}/remove", {"confirm_name": "nope"}).status_code, 400)
        self.assertNotEqual(self.helper.calls[-1][3], "remove")
        self.assertEqual(self.post(f"/admin/collectors/{inst}/remove", {"confirm_name": inst}).status_code, 200)
        self.assertEqual(self.helper.calls[-1][3:], ["remove", inst])
        self.assertEqual(self.post(f"/admin/collectors/{inst}/create").status_code, 404)
        self.assertEqual(self.post("/admin/collectors/..%2Fx/stop").status_code, 404)


class DeployAccountTests(Base):
    def test_catalog_links_carry_the_account_and_deploy_preselects_it(self):
        self.login_ctid()
        cat = self.get("/admin/catalog?account=111").get_data(as_text=True)
        self.assertIn("&account=111", cat)
        self.assertNotIn("&account=", self.get("/admin/catalog?account=1;x").get_data(as_text=True))
        import re
        url = re.search(r'href="(/admin/deploy\?strategy=[^"]+)"', cat).group(1).replace("&amp;", "&")
        page = self.get(url).get_data(as_text=True)
        self.assertRegex(page, r'value="111"[^>]*checked')
        self.assertNotRegex(page, r'value="222"[^>]*checked')


if __name__ == "__main__":
    unittest.main()

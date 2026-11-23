"""Admin app tests: fakes only, no network, temp dirs."""
import json
import logging
import os
import re
import stat
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import token_refresh
from admin_app import auth, ctrader_oauth, token_store
from admin_app.app import create_app

HOST = "https://admin.axiomanalytics.info"
ACCESS, REFRESH = "ACCESS-SECRET-aaa111", "REFRESH-SECRET-bbb222"
PASSWORD = "correct horse battery"


class FakeResp:
    def __init__(self, data):
        self.data = data

    def json(self):
        return self.data


class FakeHttp:
    def __init__(self, data=None, exc=None):
        self.data = data if data is not None else {"accessToken": ACCESS, "refreshToken": REFRESH, "expiresIn": 2592000}
        self.exc, self.calls = exc, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params)))
        if self.exc:
            raise self.exc
        return FakeResp(self.data)


class FakeLister:
    """Stands in for ctrader_accounts.OpenApiAccountLister: no network."""

    def __init__(self, accounts=None, exc=None):
        self.accounts = accounts if accounts is not None else [
            {"account_id": 111, "is_live": False, "broker": None, "trader_login": 9001},
            {"account_id": 222, "is_live": True, "broker": None, "trader_login": 9002}]
        self.exc, self.calls = exc, []

    def list_accounts(self, host, creds, access_token):
        self.calls.append((host, access_token))
        if self.exc:
            raise self.exc
        return [dict(a) for a in self.accounts]


class FakeCtidClient:
    """Stands in for ctrader_accounts.OpenApiCtidClient: no network."""

    def __init__(self, user_id=777, accounts=None, exc=None):
        self.user_id = user_id
        self.accounts = accounts if accounts is not None else [
            {"account_id": 111, "is_live": False, "trader_login": 9001, "broker": None, "broker_name": None,
             "details_error": None},
            {"account_id": 222, "is_live": True, "trader_login": 9002, "broker": None, "broker_name": None,
             "details_error": None}]
        self.exc, self.calls, self.detail_calls, self.symbol_calls = exc, [], [], []
        self.details = {}
        self.symbols = [{"symbol_id": 2, "name": "ETHUSD", "enabled": True},
                        {"symbol_id": 41, "name": "XAUUSD", "enabled": True}]

    def snapshot(self, creds, access_token):
        from admin_app.ctrader_accounts import CtidSnapshot
        self.calls.append(access_token)
        if self.exc:
            raise self.exc
        return CtidSnapshot(user_id=self.user_id, accounts=[dict(a) for a in self.accounts], host_errors={})

    def account_details(self, creds, access_token, accounts):
        self.detail_calls.append((access_token, [dict(a) for a in accounts]))
        if self.exc:
            raise self.exc
        return {int(a["account_id"]): self.details.get(int(a["account_id"]),
                {"broker": "icmarketssc", "broker_name": "IC Markets (SC)", "details_error": None})
                for a in accounts}

    def list_symbols(self, host, creds, access_token, account_id):
        self.symbol_calls.append((host, account_id))
        if self.exc:
            raise self.exc
        return [dict(x) for x in self.symbols]


def sample(obtained=None, expires_in=2592000, consumer="collector"):
    return {"accessToken": "old-access", "refreshToken": "old-refresh", "expiresIn": expires_in,
            "obtained_at_epoch": int(obtained if obtained is not None else time.time()),
            "consumer": consumer, "host": "h"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "tokens")
        os.mkdir(self.dir)
        self.creds = os.path.join(self.tmp.name, "app.env")
        with open(self.creds, "w") as f:
            f.write("CTRADER_APP_CLIENT_ID=cid123\nCTRADER_APP_CLIENT_SECRET=csecret456\n")
        self.users = os.path.join(self.tmp.name, "users.json")
        with open(self.users, "w") as f:
            json.dump({"admin": auth.make_record(PASSWORD)}, f)
        self.now = [1_700_000_000.0]
        self.http = FakeHttp()
        self.lister = FakeLister()
        self.ctid_client = FakeCtidClient()


class StoreTests(Base):
    def p(self):
        return token_store.store_path("collector", self.dir)

    def test_write_atomic_prev_and_mode(self):
        token_store.write_store(self.p(), sample())
        self.assertEqual(stat.S_IMODE(os.stat(self.p()).st_mode), 0o600)
        self.assertFalse(os.path.exists(self.p() + ".prev"))
        second = dict(sample(), accessToken="new-access")
        token_store.write_store(self.p(), second)
        self.assertEqual(token_store.read_store(self.p())["accessToken"], "new-access")
        self.assertEqual(token_store.read_store(self.p() + ".prev")["accessToken"], "old-access")
        self.assertEqual(stat.S_IMODE(os.stat(self.p() + ".prev").st_mode), 0o600)
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".tmp-")], [])

    def test_refuses_empty_tokens(self):
        for k in ("accessToken", "refreshToken"):
            with self.assertRaises(ValueError):
                token_store.write_store(self.p(), dict(sample(), **{k: ""}))
        self.assertFalse(os.path.exists(self.p()))

    def test_flock_taken_on_lock_file(self):
        with mock.patch("fcntl.flock") as fl:
            token_store.write_store(self.p(), sample())
        import fcntl
        self.assertIn(fcntl.LOCK_EX, [c.args[1] for c in fl.call_args_list])
        self.assertTrue(os.path.exists(self.p() + ".lock"))

    def test_summary_has_no_tokens(self):
        token_store.write_store(self.p(), sample())
        s = token_store.store_summary(self.p())
        self.assertEqual(set(s), {"consumer", "expires_at", "days_left", "obtained_at"})
        self.assertNotIn("old-access", json.dumps(s))
        self.assertIsNone(token_store.store_summary(token_store.store_path("autotrade", self.dir)))

    def test_stores_are_separate_files(self):
        self.assertNotEqual(self.p(), token_store.store_path("autotrade", self.dir))


class OAuthTests(Base):
    def test_validate(self):
        for bad in ({}, {"accessToken": "a", "refreshToken": "", "expiresIn": 5},
                    {"accessToken": "", "refreshToken": "r", "expiresIn": 5},
                    {"accessToken": "a", "refreshToken": "r", "expiresIn": 0}, "x", None):
            with self.assertRaises(ctrader_oauth.OAuthError):
                ctrader_oauth.validate(bad)
        ctrader_oauth.validate({"accessToken": "a", "refreshToken": "r", "expiresIn": 5})

    def test_exchange_uses_fixed_redirect_per_consumer(self):
        creds = ctrader_oauth.load_app_creds(self.creds)
        for c, uri in ctrader_oauth.REDIRECT_URIS.items():
            ctrader_oauth.exchange_code(self.http, creds, c, "CODE")
            self.assertEqual(self.http.calls[-1][1]["redirect_uri"], uri)
        self.assertEqual(ctrader_oauth.REDIRECT_URIS["collector"], HOST + "/data-collector/callback")
        self.assertEqual(ctrader_oauth.REDIRECT_URIS["autotrade"], HOST + "/auto-trade/callback")

    def test_error_text_has_no_secrets(self):
        creds = ctrader_oauth.load_app_creds(self.creds)
        http = FakeHttp(exc=RuntimeError("boom csecret456"))
        with self.assertRaises(ctrader_oauth.OAuthError) as cm:
            ctrader_oauth.refresh(http, creds, "RT")
        self.assertNotIn("csecret456", str(cm.exception))


class RefreshTests(Base):
    def run_refresh(self, store, force=False, http=None):
        path = token_store.store_path("collector", self.dir)
        if store:
            token_store.write_store(path, store)
        return token_refresh.run("collector", force, base_dir=self.dir, creds_path=self.creds,
                                 http=http or self.http, now=self.now[0]), path

    def test_threshold_boundary(self):
        now = self.now[0]
        # remaining = obtained + expiresIn - now
        under = {"obtained_at_epoch": now, "expiresIn": token_refresh.THRESHOLD_S - 1}
        over = {"obtained_at_epoch": now, "expiresIn": token_refresh.THRESHOLD_S + 1}
        self.assertTrue(token_refresh.needs_refresh(under, now))
        self.assertFalse(token_refresh.needs_refresh(over, now))

    def test_threshold_covers_two_daily_timer_runs(self):
        # The timers run OnCalendar=daily with RandomizedDelaySec=1h: consecutive runs are up to 25 h apart.
        # A pair must get at least two refresh attempts before it expires, so the threshold must exceed 2 x 25 h.
        import re
        from pathlib import Path
        timer_file = Path(token_refresh.__file__).resolve().parent / "deploy" / "token-refresh-accounts.timer"
        timer = timer_file.read_text()
        self.assertIn("OnCalendar=daily", timer)
        delay_h = int(re.search("RandomizedDelaySec=([0-9]+)h", timer).group(1))
        self.assertGreater(token_refresh.THRESHOLD_S, 2 * (24 + delay_h) * 3600)

    def test_refreshes_when_close(self):
        out, path = self.run_refresh(sample(obtained=self.now[0], expires_in=3600))
        self.assertEqual(out, "refreshed")
        s = token_store.read_store(path)
        self.assertEqual((s["accessToken"], s["consumer"], s["obtained_at_epoch"]), (ACCESS, "collector", int(self.now[0])))
        self.assertEqual(token_store.read_store(path + ".prev")["accessToken"], "old-access")
        self.assertEqual(self.http.calls[0][1]["grant_type"], "refresh_token")

    def test_skips_when_far_and_force(self):
        store = sample(obtained=self.now[0], expires_in=10 * 86400)
        out, path = self.run_refresh(store)
        self.assertEqual(out, "skipped")
        self.assertEqual(self.http.calls, [])
        out, _ = self.run_refresh(None, force=True)
        self.assertEqual(out, "refreshed")

    def test_failure_keeps_old_store_and_status_has_no_secrets(self):
        http = FakeHttp(exc=RuntimeError("leak old-refresh csecret456"))
        out, path = self.run_refresh(sample(obtained=self.now[0], expires_in=100), http=http)
        self.assertEqual(out, "failed")
        self.assertEqual(token_store.read_store(path)["accessToken"], "old-access")
        raw = open(path + ".status.json").read()
        st = json.loads(raw)
        self.assertEqual((st["ok"], st["error_class"]), (False, "OAuthError"))
        self.assertEqual(set(st), {"last_attempt", "ok", "error_class"})
        for secret in ("old-refresh", "old-access", "csecret456"):
            self.assertNotIn(secret, raw)

    def test_invalid_response_keeps_old_store(self):
        out, path = self.run_refresh(sample(obtained=self.now[0], expires_in=100),
                                     http=FakeHttp({"accessToken": "", "refreshToken": "x", "expiresIn": 5}))
        self.assertEqual(out, "failed")
        self.assertEqual(token_store.read_store(path)["refreshToken"], "old-refresh")


def _no_helper(*a, **k):
    raise OSError("no helper")


class AppTests(Base):
    def setUp(self):
        super().setUp()
        self.app = create_app({"secret_key": "test-key", "token_dir": self.dir, "users_path": self.users,
                               "creds_path": self.creds, "http": self.http, "ctid_client": self.ctid_client,
                               "clock": lambda: self.now[0], "collector_run": _no_helper})
        self.c = self.app.test_client()

    def get(self, url, **kw):
        return self.c.get(url, base_url=HOST, **kw)

    def login(self, c=None):
        r = (c or self.c).post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def start(self, consumer_path=None):
        r = self.get("/ctrader/login")
        self.assertEqual(r.status_code, 302)
        q = parse_qs(urlparse(r.headers["Location"]).query)
        return q["state"][0], q

    def test_login_required_everywhere(self):
        for u in ("/admin/", "/ctrader/login", "/ctrader/login/google", "/data-collector/start", "/auto-trade/start",
                  "/data-collector/callback?state=x&code=y", "/auto-trade/callback"):
            r = self.get(u)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"), u)
        self.assertEqual(self.get("/admin/login").status_code, 200)

    def test_login_wrong_and_right(self):
        r = self.c.post("/admin/login", data={"username": "admin", "password": "nope"}, base_url=HOST)
        self.assertEqual(r.status_code, 401)
        r = self.c.post("/admin/login", data={"username": "ghost", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self.get("/admin/").status_code, 302)
        self.login()
        self.assertEqual(self.get("/admin/").status_code, 200)

    def test_cookie_flags(self):
        r = self.c.post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        cookie = r.headers["Set-Cookie"]
        self.assertTrue(cookie.startswith("axioma_admin="))
        for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(flag, cookie)

    def test_hash_is_not_plaintext_and_params(self):
        rec = json.load(open(self.users))["admin"]
        self.assertNotIn(PASSWORD, json.dumps(rec))
        self.assertNotEqual(rec["hash"], PASSWORD)
        self.assertGreaterEqual(auth.SCRYPT_N, 2 ** 14)
        self.assertTrue(auth.verify(json.load(open(self.users)), "admin", PASSWORD))

    def test_rate_limit(self):
        for _ in range(auth.RATE_MAX_FAILS):
            r = self.c.post("/admin/login", data={"username": "admin", "password": "bad"}, base_url=HOST)
            self.assertEqual(r.status_code, 401)
        r = self.c.post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 429)
        self.now[0] += auth.RATE_WINDOW_S + 1
        self.login()

    def test_start_redirects_to_authorize_with_fixed_redirect(self):
        self.login()
        state, q = self.start()
        self.assertEqual(q["redirect_uri"], [ctrader_oauth.REDIRECT_URIS["autotrade"]])
        self.assertEqual(q["client_id"], ["cid123"])
        self.assertNotIn("csecret456", json.dumps(q))

    def test_old_start_routes_redirect_to_the_unified_login(self):
        self.login()
        for path in ("/auto-trade/start", "/data-collector/start", "/auto-trade/start?host=live"):
            r = self.get(path)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/ctrader/login"), path)

    def callback_ok(self, path, consumer=None):
        state, _ = self.start()
        r = self.get(f"{path}/callback?state={state}&code=CODE1")
        return r, state

    def test_callback_success_writes_account_files_only(self):
        self.login()
        r, _ = self.callback_ok("/auto-trade")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(os.path.exists(token_store.store_path("autotrade", self.dir)))
        self.assertFalse(os.path.exists(token_store.store_path("collector", self.dir)))
        self.assertEqual([os.path.basename(p) for p in token_store.list_account_paths(self.dir)],
                         ["111.json", "222.json"])
        self.assertEqual(self.http.calls[0][1]["redirect_uri"], ctrader_oauth.REDIRECT_URIS["autotrade"])
        self.assertEqual(self.ctid_client.calls, [ACCESS])
        self.assertEqual(token_store.read_store(token_store.account_path(111, self.dir))["ctid_user_id"], 777)
        body = r.get_data(as_text=True)
        self.assertIn("777", body)
        self.assertIn("9001", body)
        self.assertNotIn(ACCESS, body)
        self.assertNotIn(REFRESH, body)

    def test_state_of_the_other_redirect_is_not_interchangeable(self):
        self.login()
        state, _ = self.start()
        self.assertEqual(self.get(f"/data-collector/callback?state={state}&code=C").status_code, 400)
        self.assertEqual(self.http.calls, [])

    def test_callback_without_state_accepted_once_for_the_pending_flow(self):
        # cTrader's redirect may return only `code`: the pending flow of this admin session is the binding.
        self.login()
        self.start()
        self.assertEqual(self.get("/auto-trade/callback?code=CODE1").status_code, 200)
        self.assertEqual(self.get("/auto-trade/callback?code=CODE2").status_code, 400)

    def test_callback_without_state_and_without_pending_flow_rejected(self):
        self.login()
        self.assertEqual(self.get("/auto-trade/callback?code=CODE1").status_code, 400)

    def test_state_mismatch_rejected(self):
        self.login()
        self.start()
        r = self.get("/auto-trade/callback?state=wrong&code=C")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.http.calls, [])

    def test_state_reuse_rejected(self):
        self.login()
        r, state = self.callback_ok("/auto-trade")
        self.assertEqual(r.status_code, 200)
        r = self.get(f"/auto-trade/callback?state={state}&code=C")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.http.calls), 1)

    def test_state_expired_rejected(self):
        self.login()
        state, _ = self.start()
        self.now[0] += 601
        r = self.get(f"/auto-trade/callback?state={state}&code=C")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.http.calls, [])

    def test_state_just_inside_window_accepted(self):
        self.login()
        state, _ = self.start()
        self.now[0] += 599
        self.assertEqual(self.get(f"/auto-trade/callback?state={state}&code=C").status_code, 200)

    def test_error_param_rejected_and_state_consumed(self):
        self.login()
        state, _ = self.start()
        r = self.get(f"/auto-trade/callback?state={state}&error=access_denied")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.get(f"/auto-trade/callback?state={state}&code=C").status_code, 400)

    def test_exchange_failure_is_generic_and_writes_nothing(self):
        self.http.exc = RuntimeError(f"{ACCESS} {REFRESH} csecret456")
        self.login()
        r, _ = self.callback_ok("/auto-trade")
        self.assertEqual(r.status_code, 502)
        body = r.get_data(as_text=True)
        for s in (ACCESS, REFRESH, "csecret456"):
            self.assertNotIn(s, body)
        self.assertEqual(token_store.list_account_paths(self.dir), [])

    def test_no_token_values_in_responses_or_logs(self):
        self.login()
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("axioma_admin").info("sentinel")
            r, _ = self.callback_ok("/auto-trade")
            self.assertEqual(r.status_code, 200)
            dash = self.get("/admin/")
            self.http.data = {"accessToken": "", "refreshToken": "", "expiresIn": 0}
            bad, _ = self.callback_ok("/auto-trade")
        self.assertEqual(dash.status_code, 200)
        dash_body = dash.get_data(as_text=True)
        self.assertIn("111", dash_body)
        everything = dash_body + r.get_data(as_text=True) + bad.get_data(as_text=True) + "\n".join(logs.output)
        for s in (ACCESS, REFRESH, "csecret456", "code=CODE1"):
            self.assertNotIn(s, everything)


class FakeStatusHttp:
    def __init__(self, data=None, exc=None):
        self.data = data if data is not None else {"overall": "ok", "sections": {}, "checked_at": "t"}
        self.exc, self.calls = exc, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append((url, dict(headers or {}), timeout))
        if self.exc:
            raise self.exc
        return FakeResp(self.data)


FakeResp.raise_for_status = lambda self: None


class StatusTests(Base):
    def make(self, http, secret="proxy-secret-xyz", key_file=None):
        cfg = {"secret_key": "test-key", "token_dir": self.dir, "users_path": self.users,
               "creds_path": self.creds, "status_http": http}
        if key_file is not None:
            cfg["status_key_file"] = key_file
        else:
            cfg["status_secret"] = secret
        c = create_app(cfg).test_client()
        return c

    def login(self, c):
        r = c.post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def test_proxy_forwards_header_and_returns_payload(self):
        http = FakeStatusHttp()
        c = self.make(http)
        self.login(c)
        r = c.get("/admin/api/status", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["overall"], "ok")
        url, headers, timeout = http.calls[0]
        self.assertEqual(url, "http://127.0.0.1:8000/api/status")
        self.assertEqual(headers, {"X-Status-Proxy": "proxy-secret-xyz"})
        self.assertEqual(timeout, 10)
        self.assertNotIn("proxy-secret-xyz", r.get_data(as_text=True))

    def test_secret_read_from_file(self):
        path = os.path.join(self.tmp.name, "status_proxy.key")
        with open(path, "w") as f:
            f.write("file-secret\n")
        http = FakeStatusHttp()
        c = self.make(http, key_file=path)
        self.login(c)
        c.get("/admin/api/status", base_url=HOST)
        self.assertEqual(http.calls[0][1], {"X-Status-Proxy": "file-secret"})

    def test_missing_secret_file_returns_unknown(self):
        http = FakeStatusHttp()
        c = self.make(http, key_file=os.path.join(self.tmp.name, "absent.key"))
        self.login(c)
        r = c.get("/admin/api/status", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["overall"], "unknown")
        self.assertEqual(http.calls, [])

    def test_upstream_failure_names_only_the_class(self):
        c = self.make(FakeStatusHttp(exc=TimeoutError("secret detail proxy-secret-xyz")))
        self.login(c)
        r = c.get("/admin/api/status", base_url=HOST)
        body = r.get_data(as_text=True)
        self.assertEqual(r.get_json()["overall"], "unknown")
        self.assertIn("TimeoutError", body)
        self.assertNotIn("secret detail", body)
        self.assertNotIn("proxy-secret-xyz", body)
        self.assertNotIn("Traceback", body)

    def test_login_required(self):
        http = FakeStatusHttp()
        c = self.make(http)
        r = c.get("/admin/status", base_url=HOST)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/admin/login"))
        r = c.get("/admin/api/status", base_url=HOST)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(http.calls, [])

    def test_page_headers_and_dashboard_link(self):
        c = self.make(FakeStatusHttp())
        self.login(c)
        r = c.get("/admin/status", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        html = r.get_data(as_text=True)
        for needle in ("/admin/api/status", "15000", 'href="/admin/"', 'action="/admin/logout"', "Sign out"):
            self.assertIn(needle, html)
        self.assertIn("/admin/status", c.get("/admin/", base_url=HOST).get_data(as_text=True))

    def test_collectors_page_login_required(self):
        c = self.make(FakeStatusHttp())
        r = c.get("/admin/collectors", base_url=HOST)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/admin/login"))

    def test_collectors_page_and_dashboard_link(self):
        c = self.make(FakeStatusHttp())
        self.login(c)
        r = c.get("/admin/collectors", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        html = r.get_data(as_text=True)
        for needle in ("Collector status", "/admin/api/status", "15000", 'href="/admin/"',
                       'href="/admin/status"', 'action="/admin/logout"'):
            self.assertIn(needle, html)
        self.assertNotIn("innerHTML", html)
        self.assertIn('href="/admin/collectors"', c.get("/admin/", base_url=HOST).get_data(as_text=True))
        self.assertIn('href="/admin/collectors"', c.get("/admin/status", base_url=HOST).get_data(as_text=True))

    def test_page_is_self_contained_and_token_free(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "static", "status.html"), encoding="utf-8") as f:
            html = f.read()
        self.assertNotIn('src="http', html)
        self.assertNotIn('href="http', html)
        self.assertNotIn("--bg:", html)
        self.assertNotIn("accessToken", html)
        self.assertNotIn("refreshToken", html)
        self.assertIsNone(re.search(r"[A-Za-z0-9_\-]{32,}", html))
        for word in ("OK", "WARN", "DOWN", "UNKNOWN", "N/A"):
            self.assertIn(word, html)


if __name__ == "__main__":
    unittest.main()

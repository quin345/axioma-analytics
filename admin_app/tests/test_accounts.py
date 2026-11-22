"""Per-account token stores (Phase 1): fakes only, no network, temp dirs."""
import json
import logging
import os
import stat
import struct
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

import token_refresh
from admin_app import account_tokens, auth, ctrader_accounts, token_store
from admin_app.app import create_app
from admin_app.tests.test_admin import ACCESS, HOST, PASSWORD, REFRESH, FakeHttp, FakeLister

SECRETS = (ACCESS, REFRESH, "csecret456", "old-access-A", "old-refresh-A", "old-refresh-B")


def acct(i, live=False):
    return {"account_id": i, "is_live": live, "broker": None, "trader_login": 9000 + i}


def pair(tag, obtained, expires_in):
    return {"accessToken": f"old-access-{tag}", "refreshToken": f"old-refresh-{tag}",
            "expiresIn": expires_in, "obtained_at_epoch": int(obtained)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "tokens")
        os.mkdir(self.dir, 0o700)
        self.creds = os.path.join(self.tmp.name, "app.env")
        with open(self.creds, "w") as f:
            f.write("CTRADER_APP_CLIENT_ID=cid123\nCTRADER_APP_CLIENT_SECRET=csecret456\n")
        self.now = 1_700_000_000.0
        self.http = FakeHttp()

    def read(self, path):
        with open(path) as f:
            return f.read()

    def assert_no_secrets(self, text):
        for s in SECRETS:
            self.assertNotIn(s, text)


# ---- account listing over the wire (fake socket) ----------------------------------------------

class FakeSock:
    def __init__(self, frames):
        self.inbuf = b"".join(struct.pack(">I", len(f)) + f for f in frames)
        self.sent, self.closed, self.timeouts = [], False, []

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, n):
        chunk, self.inbuf = self.inbuf[:n], self.inbuf[n:]
        return chunk

    def settimeout(self, t):
        self.timeouts.append(t)

    def close(self):
        self.closed = True


class ListerTests(unittest.TestCase):
    def setUp(self):
        _, self.common, self.oa = ctrader_accounts._vendored()
        from ctrader_open_api.messages import OpenApiModelMessages_pb2 as model
        self.model = model

    def frame(self, msg):
        return self.common.ProtoMessage(payloadType=msg.payloadType, payload=msg.SerializeToString()).SerializeToString()

    def account_list_res(self):
        res = self.oa.ProtoOAGetAccountListByAccessTokenRes(accessToken="x")
        res.ctidTraderAccount.add(ctidTraderAccountId=111, isLive=False, traderLogin=9001)
        res.ctidTraderAccount.add(ctidTraderAccountId=222, isLive=True, traderLogin=9002)
        return res

    def run_lister(self, host, frames):
        sock, seen = FakeSock(frames), []

        def connect(addr, timeout):
            seen.append(addr)
            return sock
        out = ctrader_accounts.OpenApiAccountLister(connect=connect).list_accounts(
            host, {"client_id": "cid123", "client_secret": "csecret456"}, ACCESS)
        return out, sock, seen

    def sent_messages(self, sock):
        msgs = []
        for data in sock.sent:
            (n,) = struct.unpack(">I", data[:4])
            pm = self.common.ProtoMessage()
            pm.ParseFromString(data[4:4 + n])
            msgs.append(pm)
        return msgs

    def test_demo_and_live_hosts(self):
        self.assertEqual(ctrader_accounts.host_address("demo"), ("demo.ctraderapi.com", 5035))
        self.assertEqual(ctrader_accounts.host_address("live"), ("live.ctraderapi.com", 5035))
        with self.assertRaises(ValueError):
            ctrader_accounts.host_address("prod")
        frames = [self.frame(self.oa.ProtoOAApplicationAuthRes()), self.frame(self.account_list_res())]
        for host, name in (("demo", "demo.ctraderapi.com"), ("live", "live.ctraderapi.com")):
            _, _, seen = self.run_lister(host, frames)
            self.assertEqual(seen, [(name, 5035)])

    def test_sequence_and_parse(self):
        frames = [self.frame(self.common.ProtoHeartbeatEvent()),
                  self.frame(self.oa.ProtoOAApplicationAuthRes()),
                  self.frame(self.common.ProtoHeartbeatEvent()),
                  self.frame(self.account_list_res())]
        out, sock, _ = self.run_lister("demo", frames)
        self.assertEqual(out, [{"account_id": 111, "is_live": False, "broker": None, "trader_login": 9001},
                               {"account_id": 222, "is_live": True, "broker": None, "trader_login": 9002}])
        sent = self.sent_messages(sock)
        self.assertEqual([m.payloadType for m in sent],
                         [self.oa.ProtoOAApplicationAuthReq().payloadType,
                          self.oa.ProtoOAGetAccountListByAccessTokenReq().payloadType])
        req = self.oa.ProtoOAGetAccountListByAccessTokenReq()
        req.ParseFromString(sent[1].payload)
        self.assertEqual(req.accessToken, ACCESS)
        self.assertTrue(sock.closed)

    def test_error_response_is_generic(self):
        err = self.oa.ProtoOAErrorRes(errorCode="CH_ACCESS_TOKEN_INVALID", description=f"bad {ACCESS} csecret456")
        frames = [self.frame(self.oa.ProtoOAApplicationAuthRes()), self.frame(err)]
        with self.assertRaises(ctrader_accounts.AccountListError) as cm:
            self.run_lister("demo", frames)
        self.assertIn("CH_ACCESS_TOKEN_INVALID", str(cm.exception))
        for s in (ACCESS, "csecret456"):
            self.assertNotIn(s, str(cm.exception))

    def test_connection_closed_and_connect_failure(self):
        with self.assertRaises(ctrader_accounts.AccountListError):
            self.run_lister("demo", [self.frame(self.oa.ProtoOAApplicationAuthRes())])

        def boom(addr, timeout):
            raise OSError(f"refused {ACCESS}")
        with self.assertRaises(ctrader_accounts.AccountListError) as cm:
            ctrader_accounts.OpenApiAccountLister(connect=boom).list_accounts(
                "live", {"client_id": "c", "client_secret": "csecret456"}, ACCESS)
        self.assertNotIn(ACCESS, str(cm.exception))


# ---- store layout -----------------------------------------------------------------------------

class AccountStoreTests(Base):
    def test_two_accounts_two_files_same_pair(self):
        res = token_store.write_account_stores(self.dir, [acct(111), acct(222, live=True)],
                                               {"accessToken": ACCESS, "refreshToken": REFRESH, "expiresIn": 100},
                                               self.now)
        self.assertEqual(res, {"written": [111, 222], "kept": []})
        paths = token_store.list_account_paths(self.dir)
        self.assertEqual(paths, [os.path.join(self.dir, "accounts", "111.json"),
                                 os.path.join(self.dir, "accounts", "222.json")])
        a, b = (token_store.read_store(p) for p in paths)
        self.assertEqual((a["accessToken"], a["refreshToken"]), (b["accessToken"], b["refreshToken"]))
        self.assertEqual(set(a), {"accessToken", "refreshToken", "expiresIn", "obtained_at_epoch",
                                  "account_id", "is_live", "broker", "trader_login"})
        self.assertEqual((a["account_id"], a["is_live"], b["account_id"], b["is_live"]), (111, False, 222, True))
        for p in paths:
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.dir, "accounts")).st_mode), 0o700)

    def test_side_files_are_not_accounts_and_ids_validated(self):
        token_store.write_account_stores(self.dir, [acct(111)], pair("A", self.now, 100), self.now)
        token_store.write_account_stores(self.dir, [acct(111)], pair("A", self.now, 200), self.now)
        account_tokens.write_status(token_store.account_path(111, self.dir), self.now, True, None)
        names = sorted(os.listdir(os.path.join(self.dir, "accounts")))
        self.assertIn("111.json.prev", names)
        self.assertIn("111.status.json", names)
        self.assertEqual(len(token_store.list_account_paths(self.dir)), 1)
        for bad in ("../x", "1/2", "", "-3", 0, True, "12a"):
            with self.assertRaises(ValueError):
                token_store.account_path(bad, self.dir)

    def test_env_dir(self):
        with mock.patch.dict(os.environ, {"AXIOMA_TOKEN_DIR": self.dir}):
            self.assertEqual(token_store.account_path(5), os.path.join(self.dir, "accounts", "5.json"))

    def test_summary_has_no_tokens(self):
        token_store.write_account_stores(self.dir, [acct(111, live=True)], pair("A", self.now, 86400), self.now)
        s = token_store.account_summary(token_store.account_path(111, self.dir), self.now)
        self.assertEqual((s["account_id"], s["is_live"], s["days_left"]), (111, True, 1.0))
        self.assert_no_secrets(json.dumps(s))


# ---- refresh over all account files -----------------------------------------------------------

class AccountRefreshTests(Base):
    def setUp(self):
        super().setUp()
        # 111 and 222 share pair A (expiring); 333 has pair B (far from expiry).
        token_store.write_account_stores(self.dir, [acct(111), acct(222)], pair("A", self.now, 3600), self.now)
        token_store.write_account_stores(self.dir, [acct(333)], pair("B", self.now, 10 * 86400), self.now)

    def run_refresh(self, force=False, http=None):
        return account_tokens.refresh_accounts(self.dir, force, creds_path=self.creds,
                                               http=http or self.http, now=self.now)

    def p(self, i):
        return token_store.account_path(i, self.dir)

    def test_groups_by_refresh_token_and_refreshes_once_per_group(self):
        out = self.run_refresh()
        self.assertEqual(out, {"111.json": "refreshed", "222.json": "refreshed", "333.json": "skipped"})
        self.assertEqual(len(self.http.calls), 1)
        self.assertEqual(self.http.calls[0][1]["refresh_token"], "old-refresh-A")
        for i in (111, 222):
            s = token_store.read_store(self.p(i))
            self.assertEqual((s["accessToken"], s["refreshToken"], s["account_id"]), (ACCESS, REFRESH, i))
            self.assertEqual(token_store.read_store(self.p(i) + ".prev")["refreshToken"], "old-refresh-A")
            st = json.loads(self.read(token_store.account_status_path(self.p(i))))
            self.assertEqual(st, {"last_attempt": int(self.now), "ok": True, "error_class": None})
        self.assertEqual(token_store.read_store(self.p(333))["refreshToken"], "old-refresh-B")

    def test_force_refreshes_each_group_once(self):
        out = self.run_refresh(force=True)
        self.assertEqual(set(out.values()), {"refreshed"})
        self.assertEqual(sorted(c[1]["refresh_token"] for c in self.http.calls), ["old-refresh-A", "old-refresh-B"])

    def test_failure_keeps_old_files_and_status_has_no_secrets(self):
        http = FakeHttp(exc=RuntimeError("leak old-refresh-A old-access-A csecret456"))
        with self.assertLogs("account_tokens", level="DEBUG") as logs:
            out = self.run_refresh(http=http)
        self.assertEqual(out["111.json"], "failed")
        self.assertEqual(out["222.json"], "failed")
        for i in (111, 222):
            self.assertEqual(token_store.read_store(self.p(i))["refreshToken"], "old-refresh-A")
            raw = self.read(token_store.account_status_path(self.p(i)))
            st = json.loads(raw)
            self.assertEqual(set(st), {"last_attempt", "ok", "error_class"})
            self.assertEqual((st["ok"], st["error_class"]), (False, "OAuthError"))
            self.assert_no_secrets(raw)
        self.assert_no_secrets(json.dumps(out) + "\n".join(logs.output))

    def test_file_changed_under_lock_is_not_refreshed_with_stale_pair(self):
        real_locked = token_store.locked
        swapped = [False]

        def racing_locked(path):
            # A callback replaces 222's pair between grouping and locking.
            if not swapped[0]:
                swapped[0] = True
                token_store.write_account_stores(self.dir, [acct(222)], pair("C", self.now, 3600), self.now)
            return real_locked(path)
        with mock.patch.object(token_store, "locked", racing_locked):
            out = self.run_refresh()
        self.assertEqual(out["111.json"], "refreshed")
        self.assertEqual(out["222.json"], "skipped")
        self.assertEqual(token_store.read_store(self.p(222))["refreshToken"], "old-refresh-C")

    def test_legacy_consumer_refresh_still_works(self):
        path = token_store.store_path("collector", self.dir)
        token_store.write_store(path, dict(pair("L", self.now, 100), consumer="collector", host="h"))
        out = token_refresh.run("collector", base_dir=self.dir, creds_path=self.creds, http=self.http, now=self.now)
        self.assertEqual(out, "refreshed")


# ---- migration --------------------------------------------------------------------------------

class TokenLister(FakeLister):
    """Returns different accounts per access token."""

    def __init__(self, by_token, exc_for=()):
        super().__init__()
        self.by_token, self.exc_for = by_token, exc_for

    def list_accounts(self, host, creds, access_token):
        self.calls.append((host, access_token))
        if access_token in self.exc_for:
            raise ctrader_accounts.AccountListError("cTrader error CH_ACCESS_TOKEN_INVALID")
        return [dict(a) for a in self.by_token.get(access_token, [])]


class MigrationTests(Base):
    def setUp(self):
        super().setUp()
        self.legacy = {}
        for c, tag in (("collector", "A"), ("autotrade", "B")):
            path = token_store.store_path(c, self.dir)
            token_store.write_store(path, dict(pair(tag, self.now - 100, 30 * 86400), consumer=c, host="h"))
            self.legacy[c] = (path, self.read(path))

    def assert_legacy_untouched(self):
        for path, raw in self.legacy.values():
            self.assertEqual(self.read(path), raw)

    def test_copies_and_leaves_old_files(self):
        lister = TokenLister({"old-access-A": [acct(111)], "old-access-B": [acct(222), acct(333, live=True)]})
        rep = account_tokens.migrate_consumer_stores(self.dir, lister=lister, creds_path=self.creds,
                                                     host="demo", now=self.now)
        self.assertEqual(rep, {"collector": {"outcome": "migrated", "accounts": [111], "kept_newer": []},
                               "autotrade": {"outcome": "migrated", "accounts": [222, 333], "kept_newer": []}})
        self.assertEqual([h for h, _ in lister.calls], ["demo", "demo"])
        self.assert_legacy_untouched()
        a = token_store.read_store(token_store.account_path(111, self.dir))
        self.assertEqual((a["refreshToken"], a["obtained_at_epoch"]), ("old-refresh-A", int(self.now - 100)))
        for i in (222, 333):
            self.assertEqual(token_store.read_store(token_store.account_path(i, self.dir))["refreshToken"],
                             "old-refresh-B")
        self.assertTrue(token_store.read_store(token_store.account_path(333, self.dir))["is_live"])
        self.assert_no_secrets(json.dumps(rep))
        marker = self.read(account_tokens.migrated_marker_path("collector", self.dir))
        self.assert_no_secrets(marker)
        # The legacy refresh no longer touches a migrated store (the pair belongs to the account files now).
        out = token_refresh.run("collector", force=True, base_dir=self.dir, creds_path=self.creds,
                                http=self.http, now=self.now)
        self.assertEqual(out, "migrated")
        self.assertEqual(self.http.calls, [])
        self.assert_legacy_untouched()
        again = account_tokens.migrate_consumer_stores(self.dir, lister=lister, creds_path=self.creds, now=self.now)
        self.assertEqual(again["collector"], {"outcome": "already_migrated"})

    def test_listing_failure_leaves_old_files_and_reports(self):
        lister = TokenLister({"old-access-B": [acct(222)]}, exc_for=("old-access-A",))
        rep = account_tokens.migrate_consumer_stores(self.dir, lister=lister, creds_path=self.creds, now=self.now)
        self.assertEqual(rep["collector"], {"outcome": "list_failed", "error_class": "AccountListError"})
        self.assertEqual(rep["autotrade"]["outcome"], "migrated")
        self.assertFalse(account_tokens.is_migrated("collector", self.dir))
        self.assertEqual([os.path.basename(p) for p in token_store.list_account_paths(self.dir)], ["222.json"])
        self.assert_legacy_untouched()
        # The unmigrated legacy store keeps refreshing as before.
        out = token_refresh.run("collector", force=True, base_dir=self.dir, creds_path=self.creds,
                                http=self.http, now=self.now)
        self.assertEqual(out, "refreshed")

    def test_newer_account_file_is_kept(self):
        token_store.write_account_stores(self.dir, [acct(111)], pair("N", self.now, 30 * 86400), self.now)
        lister = TokenLister({"old-access-A": [acct(111)]})
        rep = account_tokens.migrate_consumer_stores(self.dir, lister=lister, creds_path=self.creds, now=self.now)
        self.assertEqual(rep["collector"], {"outcome": "migrated", "accounts": [], "kept_newer": [111]})
        self.assertEqual(rep["autotrade"], {"outcome": "no_accounts"})
        self.assertEqual(token_store.read_store(token_store.account_path(111, self.dir))["refreshToken"],
                         "old-refresh-N")

    def test_cli_refuses_root(self):
        with mock.patch("os.geteuid", return_value=0):
            self.assertEqual(token_refresh.main(["--accounts"]), 2)
            self.assertEqual(token_refresh.main(["--migrate"]), 2)


# ---- admin app --------------------------------------------------------------------------------

class AccountAppTests(Base):
    def setUp(self):
        super().setUp()
        self.users = os.path.join(self.tmp.name, "users.json")
        with open(self.users, "w") as f:
            json.dump({"admin": auth.make_record(PASSWORD)}, f)
        self.clock = [self.now]
        self.lister = FakeLister()
        self.app = create_app({"secret_key": "k", "token_dir": self.dir, "users_path": self.users,
                               "creds_path": self.creds, "http": self.http, "account_lister": self.lister,
                               "clock": lambda: self.clock[0]})
        self.c = self.app.test_client()
        r = self.c.post("/admin/login", data={"username": "admin", "password": PASSWORD}, base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def get(self, url):
        return self.c.get(url, base_url=HOST)

    def start(self, path, host=None):
        r = self.get(path + "/start" + (f"?host={host}" if host else ""))
        self.assertEqual(r.status_code, 302)
        return parse_qs(urlparse(r.headers["Location"]).query)["state"][0]

    def test_host_follows_the_flow(self):
        for host, want in ((None, "demo"), ("demo", "demo"), ("live", "live")):
            state = self.start("/auto-trade", host)
            self.assertEqual(self.get(f"/auto-trade/callback?state={state}&code=C").status_code, 200)
            self.assertEqual(self.lister.calls[-1][0], want)
        self.assertEqual(self.get("/auto-trade/start?host=prod").status_code, 400)

    def test_dashboard_lists_accounts_without_tokens(self):
        state = self.start("/data-collector", "live")
        self.assertEqual(self.get(f"/data-collector/callback?state={state}&code=C").status_code, 200)
        body = self.get("/admin/").get_data(as_text=True)
        for s in ("111", "222", "9001", "9002", "live", "demo", "Days left"):
            self.assertIn(s, body)
        self.assert_no_secrets(body)
        self.assertNotIn("accessToken", body)
        self.assertNotIn("refreshToken", body)

    def test_foreign_state_rejected_and_nothing_written(self):
        state = self.start("/data-collector")
        self.assertEqual(self.get(f"/auto-trade/callback?state={state}&code=C").status_code, 400)
        self.start("/auto-trade")
        self.assertEqual(self.get("/auto-trade/callback?state=forged&code=C").status_code, 400)
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.lister.calls, [])
        self.assertEqual(token_store.list_account_paths(self.dir), [])

    def test_listing_failure_or_no_accounts_writes_nothing(self):
        for lister_state in ({"exc": RuntimeError(f"{ACCESS} csecret456")}, {"accounts": []}):
            self.lister.exc = lister_state.get("exc")
            self.lister.accounts = lister_state.get("accounts", [acct(111)])
            state = self.start("/auto-trade")
            with self.assertLogs("axioma_admin", level="DEBUG") as logs:
                r = self.get(f"/auto-trade/callback?state={state}&code=C")
            self.assertEqual(r.status_code, 502)
            self.assert_no_secrets(r.get_data(as_text=True) + "\n".join(logs.output))
            self.assertEqual(token_store.list_account_paths(self.dir), [])
            self.assertFalse(os.path.exists(token_store.store_path("autotrade", self.dir)))

    def test_missing_state_still_accepted_once_for_pending_flow(self):
        self.start("/data-collector")
        self.assertEqual(self.get("/data-collector/callback?code=C1").status_code, 200)
        self.assertEqual(self.get("/data-collector/callback?code=C2").status_code, 400)


if __name__ == "__main__":
    unittest.main()

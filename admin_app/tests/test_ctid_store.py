"""cTrader ID store: temp dirs and fakes only, no network."""
import json
import os
import stat
import tempfile
import threading
import unittest

from admin_app import account_tokens, ctid_store, token_store
from admin_app.tests.test_admin import ACCESS, REFRESH, FakeHttp

NOW = 1_700_000_000
SECRETS = (ACCESS, REFRESH, "csecret456", "tok-A", "ref-A", "tok-B", "ref-B", "old-access", "old-refresh")


def acc(i, live=False, broker=None, name=None, login=None, err=None):
    return {"account_id": i, "is_live": live, "broker": broker, "broker_name": name,
            "trader_login": login, "details_error": err}


def toks(tag, expires_in=2592000):
    return {"accessToken": f"tok-{tag}", "refreshToken": f"ref-{tag}", "expiresIn": expires_in}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "tokens")
        os.mkdir(self.dir, 0o700)

    def f(self, i):
        return token_store.read_store(token_store.account_path(i, self.dir))

    def login(self, uid, accounts, tag, now=NOW):
        return ctid_store.apply_login(self.dir, uid, accounts, toks(tag), now)

    def legacy(self, ids, tag, obtained=NOW):
        token_store.write_account_stores(
            self.dir, [{"account_id": i, "is_live": False, "broker": None, "trader_login": 9000 + i} for i in ids],
            toks(tag), obtained)


class LoginTests(Base):
    def test_writes_one_pair_to_all_listed(self):
        res = self.login(7, [acc(1, login=11), acc(2, True, "icmarketssc", "IC Markets (SC)", 22)], "A")
        self.assertEqual(res, {"written": [1, 2], "moved": {}, "not_listed": []})
        for i in (1, 2):
            s = self.f(i)
            self.assertEqual((s["accessToken"], s["refreshToken"], s["ctid_user_id"]), ("tok-A", "ref-A", 7))
            self.assertEqual(stat.S_IMODE(os.stat(token_store.account_path(i, self.dir)).st_mode), 0o600)
        self.assertEqual(self.f(2)["broker"], "icmarketssc")
        self.assertEqual(self.f(2)["broker_name"], "IC Markets (SC)")
        self.assertTrue(self.f(2)["is_live"])
        d = ctid_store.ctids_dir(self.dir)
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(ctid_store.ctid_path(7, self.dir)).st_mode), 0o600)
        rec = ctid_store.read_ctid(7, self.dir)
        self.assertEqual((rec["last_listed"], rec["last_login_epoch"], rec["created_epoch"]), ([1, 2], NOW, NOW))
        self.assertEqual(ctid_store.list_ctid_ids(self.dir), [7])
        self.assertEqual(ctid_store.member_account_ids(self.dir, 7), [1, 2])

    def test_relogin_rotates_listed_keeps_prev_and_leaves_unlisted(self):
        self.login(7, [acc(1), acc(2), acc(3)], "A")
        res = self.login(7, [acc(1), acc(2)], "B", NOW + 10)
        self.assertEqual(res["not_listed"], [3])
        self.assertEqual(res["written"], [1, 2])
        for i in (1, 2):
            self.assertEqual(self.f(i)["refreshToken"], "ref-B")
            prev = token_store.read_store(token_store.account_path(i, self.dir) + ".prev")
            self.assertEqual(prev["refreshToken"], "ref-A")
        self.assertEqual(self.f(3)["refreshToken"], "ref-A")
        self.assertEqual(self.f(3)["ctid_user_id"], 7)
        self.assertEqual(ctid_store.read_ctid(7, self.dir)["last_listed"], [1, 2])

    def test_move_between_ids(self):
        self.login(7, [acc(1), acc(2)], "A")
        res = self.login(8, [acc(2), acc(5)], "B")
        self.assertEqual(res["moved"], {2: 7})
        self.assertEqual(ctid_store.member_account_ids(self.dir, 7), [1])
        self.assertEqual(ctid_store.member_account_ids(self.dir, 8), [2, 5])
        self.assertEqual(self.f(1)["refreshToken"], "ref-A")

    def test_metadata_kept_when_none(self):
        self.login(7, [acc(1, False, "icmarketssc", "IC Markets (SC)", 11)], "A")
        self.login(7, [acc(1)], "B", NOW + 5)
        s = self.f(1)
        self.assertEqual((s["broker"], s["broker_name"], s["trader_login"]), ("icmarketssc", "IC Markets (SC)", 11))
        self.assertEqual(s["refreshToken"], "ref-B")
        self.login(7, [acc(1, False, "other", "Other", 12)], "B", NOW + 6)
        s = self.f(1)
        self.assertEqual((s["broker"], s["broker_name"], s["trader_login"]), ("other", "Other", 12))

    def test_invalid_user_id(self):
        for bad in (0, -1, "x", True, "01", 10 ** 19):
            with self.assertRaises(ValueError):
                ctid_store.ctid_path(bad, self.dir)


class AdoptTests(Base):
    def test_adopt_never_changes_tokens_and_creates_no_files(self):
        self.legacy([1, 2], "A")
        self.legacy([3], "B")
        before = {i: json.dumps(self.f(i), sort_keys=True) for i in (1, 2, 3)}
        groups = ctid_store.unassigned_groups(self.dir)
        self.assertEqual([g["account_ids"] for g in groups], [[1, 2], [3]])
        self.assertEqual(groups[0]["access_token"], "tok-A")
        meta = [acc(1, False, "icmarketssc", "IC Markets (SC)", 11), acc(2, True, "icmarketssc", "IC", 22),
                acc(99, False, "x", "X", 1)]
        files_before = sorted(os.listdir(token_store.accounts_dir(self.dir)))
        got = ctid_store.adopt_group(self.dir, [1, 2], 7, meta, NOW)
        self.assertEqual(got, [1, 2])
        self.assertEqual(sorted(os.listdir(token_store.accounts_dir(self.dir))), files_before)
        for i in (1, 2):
            s = self.f(i)
            self.assertEqual(s["ctid_user_id"], 7)
            for k in ("accessToken", "refreshToken", "expiresIn", "obtained_at_epoch"):
                self.assertEqual(s[k], json.loads(before[i])[k])
        self.assertTrue(self.f(2)["is_live"])
        self.assertEqual(self.f(1)["broker"], "icmarketssc")
        self.assertEqual(json.dumps(self.f(3), sort_keys=True), before[3])
        self.assertEqual([g["account_ids"] for g in ctid_store.unassigned_groups(self.dir)], [[3]])
        rec = ctid_store.read_ctid(7, self.dir)
        self.assertIsNone(rec["last_login_epoch"])
        self.assertEqual(rec["last_listed"], [1, 2])
        self.assertFalse(os.path.exists(token_store.account_path(99, self.dir)))

    def test_adopt_skips_already_assigned(self):
        self.login(7, [acc(1)], "A")
        self.assertEqual(ctid_store.adopt_group(self.dir, [1], 8, [acc(1)], NOW), [])
        self.assertEqual(self.f(1)["ctid_user_id"], 7)

    def test_apply_details_is_metadata_only(self):
        self.login(7, [acc(1), acc(2)], "A")
        self.login(7, [acc(1), acc(2)], "B")
        prev = open(token_store.account_path(1, self.dir) + ".prev").read()
        got = ctid_store.apply_details(self.dir, 7, {1: {"broker": "abc", "broker_name": "ABC", "details_error": None},
                                                     2: {"broker": None, "broker_name": None, "details_error": "budget"},
                                                     9: {"broker": "zz"}}, NOW + 1)
        self.assertEqual(got, [1, 2])
        self.assertEqual((self.f(1)["broker"], self.f(1)["refreshToken"]), ("abc", "ref-B"))
        self.assertEqual(open(token_store.account_path(1, self.dir) + ".prev").read(), prev)
        self.assertEqual(ctid_store.read_ctid(7, self.dir)["details"]["2"], {"epoch": NOW + 1, "error": "budget"})


class ViewTests(Base):
    def test_unified_pair_count_and_no_secrets(self):
        self.login(7, [acc(1, broker="b1", login=11), acc(2, True)], "A")
        self.login(8, [acc(3)], "B")
        self.legacy([4], "A")
        v = ctid_store.view(self.dir, NOW + 86400, {"1": ["bot-x"]}, {"2": [{"instance": "c1", "active": True, "backfill": False}]})
        c7, c8 = v["ctids"]
        self.assertEqual((c7["user_id"], c7["unified"], c7["pair_count"]), (7, True, 1))
        self.assertEqual(c7["days_left"], 29.0)
        self.assertEqual([a["account_id"] for a in c7["accounts"]], [1, 2])
        self.assertEqual(c7["accounts"][0]["bots"], ["bot-x"])
        self.assertEqual(c7["accounts"][1]["collectors"][0]["instance"], "c1")
        self.assertEqual(c7["accounts"][1]["collectors"][0]["active"], True)
        self.assertEqual([a["account_id"] for a in v["unassigned"]], [4])
        self.assertIsNone(ctid_store.view(self.dir, NOW, {}, None)["ctids"][0]["accounts"][0]["collectors"])
        text = json.dumps(ctid_store.view(self.dir, NOW, {}, {}))
        for s in SECRETS:
            self.assertNotIn(s, text)
        # a second pair among listed members shows pair_count 2
        token_store.write_account_stores(self.dir, [{"account_id": 2, "is_live": True}], toks("C"), NOW)
        s = self.f(2)
        s["ctid_user_id"] = 7
        token_store.atomic_write(token_store.account_path(2, self.dir), json.dumps(s))
        c = ctid_store.view(self.dir, NOW, {}, {})["ctids"][0]
        self.assertEqual((c["unified"], c["pair_count"]), (False, 2))

    def test_status_in_rows(self):
        self.login(7, [acc(1)], "A")
        account_tokens.write_status(token_store.account_path(1, self.dir), NOW, False, "OAuthError")
        row = ctid_store.view(self.dir, NOW, {}, {})["ctids"][0]["accounts"][0]
        self.assertEqual((row["status"]["ok"], row["status"]["error_class"]), (False, "OAuthError"))

    def test_access_token_for_newest(self):
        self.login(7, [acc(1), acc(2)], "A")
        self.login(7, [acc(2)], "B", NOW + 50)
        self.assertEqual(ctid_store.access_token_for(self.dir, 7), "tok-B")
        self.assertIsNone(ctid_store.access_token_for(self.dir, 99))

    def test_set_label(self):
        self.login(7, [acc(1)], "A")
        ctid_store.set_label(self.dir, 7, "main")
        self.assertEqual(ctid_store.read_ctid(7, self.dir)["label"], "main")
        ctid_store.set_label(self.dir, 7, "")
        self.assertIsNone(ctid_store.read_ctid(7, self.dir)["label"])
        for bad in ("x" * 41, "a\nb", "\x00"):
            with self.assertRaises(ValueError):
                ctid_store.set_label(self.dir, 7, bad)
        with self.assertRaises(ValueError):
            ctid_store.set_label(self.dir, 8, "x")


class BlockerTests(unittest.TestCase):
    def test_blockers(self):
        bots = {"1": ["bot-a"], "2": []}
        cols = {"1": [{"instance": "icm-1-XAUUSD", "active": True, "backfill": True}],
                "2": [{"instance": "icm-2-ETHUSD", "active": False, "backfill": False}]}
        self.assertEqual(ctid_store.delete_blockers([1, 2], bots, cols), [
            "bot bot-a trades account 1",
            "collector icm-1-XAUUSD (active) on account 1",
            "tick backfill reads icm-1-XAUUSD.env",
            "collector icm-2-ETHUSD (stopped) on account 2"])
        self.assertEqual(ctid_store.delete_blockers([3], bots, {}), [])
        self.assertEqual(ctid_store.delete_blockers([1], bots, None),
                         ["bot bot-a trades account 1", "collector list unavailable: cannot verify"])


class DeleteForgetTests(Base):
    def test_delete_removes_everything_for_that_id_only(self):
        self.login(7, [acc(1), acc(2)], "A")
        self.login(7, [acc(1), acc(2)], "B")
        self.login(8, [acc(3)], "C")
        account_tokens.write_status(token_store.account_path(1, self.dir), NOW, True, None)
        with self.assertLogs("ctid_store", level="INFO") as logs:
            self.assertEqual(ctid_store.delete_ctid(self.dir, 7), [1, 2])
        self.assertNotIn("tok-", "\n".join(logs.output))
        self.assertEqual(sorted(os.listdir(token_store.accounts_dir(self.dir))),
                         ["3.json", "3.json.lock"])
        self.assertEqual(os.listdir(ctid_store.ctids_dir(self.dir)).count("7.json"), 0)
        self.assertEqual(sorted(os.listdir(ctid_store.ctids_dir(self.dir))), ["8.json", "8.json.lock"])
        self.assertEqual(self.f(3)["refreshToken"], "ref-C")

    def test_forget(self):
        self.login(7, [acc(1), acc(2)], "A")
        self.login(7, [acc(1)], "B")
        with self.assertRaises(ValueError):  # listed
            ctid_store.forget_account(self.dir, 7, 1)
        with self.assertRaises(ValueError):  # not a member
            ctid_store.forget_account(self.dir, 7, 5)
        with self.assertRaises(ValueError):
            ctid_store.forget_account(self.dir, 8, 2)
        ctid_store.forget_account(self.dir, 7, 2)
        self.assertIsNone(self.f(2))
        self.assertEqual(sorted(os.listdir(token_store.accounts_dir(self.dir))),
                         ["1.json", "1.json.lock", "1.json.prev"])
        self.assertEqual(ctid_store.member_account_ids(self.dir, 7), [1])


class RefreshOnlyIdsTests(Base):
    def setUp(self):
        super().setUp()
        self.creds = os.path.join(self.tmp.name, "app.env")
        with open(self.creds, "w") as f:
            f.write("CTRADER_APP_CLIENT_ID=cid123\nCTRADER_APP_CLIENT_SECRET=csecret456\n")
        self.http = FakeHttp()

    def test_only_ids(self):
        self.login(7, [acc(1), acc(2)], "A")
        self.login(8, [acc(3)], "B")
        out = account_tokens.refresh_accounts(self.dir, True, creds_path=self.creds, http=self.http,
                                              now=NOW, only_ids={3})
        self.assertEqual(out, {"3.json": "refreshed"})
        self.assertEqual(len(self.http.calls), 1)
        self.assertEqual(self.f(1)["refreshToken"], "ref-A")
        self.assertEqual(self.f(3)["refreshToken"], REFRESH)
        self.assertEqual(self.f(3)["ctid_user_id"], 8)

    def test_only_ids_refreshes_whole_group(self):
        self.login(7, [acc(1), acc(2)], "A")
        out = account_tokens.refresh_accounts(self.dir, True, creds_path=self.creds, http=self.http,
                                              now=NOW, only_ids={1})
        self.assertEqual(out, {"1.json": "refreshed", "2.json": "refreshed"})
        self.assertEqual(len(self.http.calls), 1)

    def test_concurrent_login_and_refresh_end_with_one_pair(self):
        for n in range(15):
            d = os.path.join(self.tmp.name, f"t{n}")
            os.mkdir(d, 0o700)
            ctid_store.apply_login(d, 7, [acc(1), acc(2), acc(3)], toks("A", 3600), NOW)
            errs = []

            def refresh():
                try:
                    account_tokens.refresh_accounts(d, True, creds_path=self.creds, http=FakeHttp(), now=NOW + 1)
                except Exception as e:  # pragma: no cover
                    errs.append(e)

            def relogin():
                try:
                    ctid_store.apply_login(d, 7, [acc(1), acc(2), acc(3)], toks("B"), NOW + 2)
                except Exception as e:  # pragma: no cover
                    errs.append(e)
            ts = [threading.Thread(target=refresh), threading.Thread(target=relogin)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(30)
            self.assertEqual(errs, [])
            pairs = {token_store.read_store(token_store.account_path(i, d))["refreshToken"] for i in (1, 2, 3)}
            self.assertEqual(len(pairs), 1)


if __name__ == "__main__":
    unittest.main()

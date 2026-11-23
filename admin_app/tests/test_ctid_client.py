"""OpenApiCtidClient over fake sockets: no network."""
import struct
import unittest

from admin_app import ctrader_accounts as ca
from admin_app.tests.test_accounts import FakeSock

TOKEN, SECRET = "tok-ACCESS-123", "csecret456"
CREDS = {"client_id": "cid123", "client_secret": SECRET}


class Base(unittest.TestCase):
    def setUp(self):
        _, self.common, self.oa = ca._vendored()

    def frame(self, msg):
        return self.common.ProtoMessage(payloadType=msg.payloadType,
                                        payload=msg.SerializeToString()).SerializeToString()

    def sent(self, sock):
        out = []
        for data in sock.sent:
            pm = self.common.ProtoMessage()
            pm.ParseFromString(data[4:4 + struct.unpack(">I", data[:4])[0]])
            out.append(pm)
        return out

    def sent_types(self, sock):
        names = {getattr(self.oa, n)().payloadType: n for n in dir(self.oa) if n.startswith("ProtoOA")
                 and n.endswith(("Req", "Res")) and isinstance(getattr(self.oa, n), type)}
        return [names[m.payloadType] for m in self.sent(sock)]

    def app_ok(self):
        return self.frame(self.oa.ProtoOAApplicationAuthRes())

    def profile(self, uid=123):
        res = self.oa.ProtoOAGetCtidProfileByTokenRes()
        res.profile.userId = uid
        return self.frame(res)

    def acct_list(self, rows=((111, False, 9001), (222, True, 9002))):
        res = self.oa.ProtoOAGetAccountListByAccessTokenRes(accessToken="x")
        for i, live, login in rows:
            res.ctidTraderAccount.add(ctidTraderAccountId=i, isLive=live, traderLogin=login)
        return self.frame(res)

    def auth_ok(self, i):
        return self.frame(self.oa.ProtoOAAccountAuthRes(ctidTraderAccountId=i))

    def trader(self, i, broker="IC Markets (SC)"):
        res = self.oa.ProtoOATraderRes(ctidTraderAccountId=i)
        res.trader.ctidTraderAccountId = i
        res.trader.balance = 0
        res.trader.depositAssetId = 1
        if broker is not None:
            res.trader.brokerName = broker
        return self.frame(res)

    def error(self, code="CANT_ROUTE_REQUEST"):
        return self.frame(self.oa.ProtoOAErrorRes(errorCode=code, description=f"x {TOKEN} {SECRET}"))

    def client(self, socks, **kw):
        seen = []

        def connect(addr, timeout):
            seen.append(addr[0])
            s = socks[addr[0].split(".")[0]]
            if isinstance(s, Exception):
                raise s
            return s
        c = ca.OpenApiCtidClient(connect=connect, **kw)
        c.seen = seen
        return c


class SnapshotTests(Base):
    def full(self, uid=123):
        demo = FakeSock([self.app_ok(), self.profile(uid), self.acct_list(), self.auth_ok(111), self.trader(111)])
        live = FakeSock([self.app_ok(), self.profile(uid), self.acct_list(), self.auth_ok(222),
                         self.trader(222, "Pepperstone Group")])
        return demo, live

    def test_sequence_union_and_broker_on_matching_host(self):
        demo, live = self.full()
        snap = self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)
        self.assertEqual(self.sent_types(demo), ["ProtoOAApplicationAuthReq", "ProtoOAGetCtidProfileByTokenReq",
                                                 "ProtoOAGetAccountListByAccessTokenReq",
                                                 "ProtoOAAccountAuthReq", "ProtoOATraderReq"])
        self.assertEqual(self.sent_types(live), self.sent_types(demo))
        # each host authorizes only accounts of its own kind
        for sock, want in ((demo, 111), (live, 222)):
            req = self.oa.ProtoOAAccountAuthReq()
            req.ParseFromString(self.sent(sock)[3].payload)
            self.assertEqual((req.ctidTraderAccountId, req.accessToken), (want, TOKEN))
        self.assertEqual(snap.user_id, 123)
        self.assertEqual(snap.host_errors, {})
        self.assertEqual(snap.accounts, [
            {"account_id": 111, "is_live": False, "trader_login": 9001, "broker": "icmarketssc",
             "broker_name": "IC Markets (SC)", "details_error": None},
            {"account_id": 222, "is_live": True, "trader_login": 9002, "broker": "pepperstonegroup",
             "broker_name": "Pepperstone Group", "details_error": None}])
        self.assertTrue(demo.closed and live.closed)

    def test_union_when_hosts_list_different_accounts(self):
        demo = FakeSock([self.app_ok(), self.profile(), self.acct_list(((111, False, 1),)),
                         self.auth_ok(111), self.trader(111)])
        live = FakeSock([self.app_ok(), self.profile(), self.acct_list(((222, True, 2),)),
                         self.auth_ok(222), self.trader(222)])
        snap = self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)
        self.assertEqual([a["account_id"] for a in snap.accounts], [111, 222])

    def test_per_account_error_continues(self):
        rows = ((111, False, 1), (112, False, 2))
        demo = FakeSock([self.app_ok(), self.profile(), self.acct_list(rows), self.error("CH_ACCESS_DENIED"),
                         self.auth_ok(112), self.trader(112)])
        live = FakeSock([self.app_ok(), self.profile(), self.acct_list(rows)])
        snap = self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)
        a, b = snap.accounts
        self.assertEqual((a["details_error"], a["broker"]), ("CH_ACCESS_DENIED", None))
        self.assertEqual((b["details_error"], b["broker"]), (None, "icmarketssc"))

    def test_budget_exhaustion_marks_rest(self):
        now = [0.0]

        class Ticking(FakeSock):
            def sendall(s, data):
                super().sendall(data)
                if len(s.sent) == 4:  # the first AccountAuthReq burns the budget
                    now[0] += 100

        rows = ((111, False, 1), (112, False, 2))
        demo = Ticking([self.app_ok(), self.profile(), self.acct_list(rows), self.auth_ok(111), self.trader(111)])
        live = FakeSock([self.app_ok(), self.profile(), self.acct_list(rows)])
        snap = self.client({"demo": demo, "live": live}, clock=lambda: now[0], budget_s=30).snapshot(CREDS, TOKEN)
        # the answer to 111 arrives after the deadline -> timeout -> both reported, none hang
        self.assertEqual({a["account_id"]: a["details_error"] for a in snap.accounts},
                         {111: "timeout", 112: "timeout"})

    def test_no_time_left_is_budget(self):
        now = [0.0]

        class Ticking(FakeSock):
            def sendall(s, data):
                super().sendall(data)
                if len(s.sent) == 3:  # account list requested; then only 1 s remains
                    now[0] += 29

        rows = ((111, False, 1),)
        demo = Ticking([self.app_ok(), self.profile(), self.acct_list(rows)])
        live = FakeSock([self.app_ok(), self.profile(), self.acct_list(rows)])
        snap = self.client({"demo": demo, "live": live}, clock=lambda: now[0], budget_s=30).snapshot(CREDS, TOKEN)
        self.assertEqual(snap.accounts[0]["details_error"], "budget")
        self.assertEqual(self.sent_types(demo)[-1], "ProtoOAGetAccountListByAccessTokenReq")

    def test_one_host_failing(self):
        demo, _ = self.full()
        snap = self.client({"demo": demo, "live": OSError(f"refused {TOKEN}")}).snapshot(CREDS, TOKEN)
        self.assertEqual(snap.host_errors, {"live": "connect failed: OSError"})
        self.assertEqual(snap.user_id, 123)
        self.assertEqual(len(snap.accounts), 2)

    def test_profile_mismatch_raises(self):
        demo = FakeSock([self.app_ok(), self.profile(1), self.acct_list()])
        live = FakeSock([self.app_ok(), self.profile(2), self.acct_list()])
        with self.assertRaisesRegex(ca.AccountListError, "profile mismatch"):
            self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)

    def test_both_failing_raises_without_secrets(self):
        err = self.error("CH_ACCESS_TOKEN_INVALID")
        demo = FakeSock([self.app_ok(), err])
        live = FakeSock([self.app_ok()])  # connection closed
        with self.assertRaises(ca.AccountListError) as cm:
            self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)
        text = repr(cm.exception) + str(cm.exception)
        self.assertIn("CH_ACCESS_TOKEN_INVALID", text)
        for s in (TOKEN, SECRET):
            self.assertNotIn(s, text)

    def test_empty_account_list_raises(self):
        demo = FakeSock([self.app_ok(), self.profile(), self.acct_list(())])
        live = FakeSock([self.app_ok(), self.profile(), self.acct_list(())])
        with self.assertRaises(ca.AccountListError):
            self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)

    def test_no_secrets_in_results_or_repr(self):
        demo, live = self.full()
        snap = self.client({"demo": demo, "live": live}).snapshot(CREDS, TOKEN)
        text = repr(snap) + repr(self.client({}))
        for s in (TOKEN, SECRET):
            self.assertNotIn(s, text)


class DetailsAndSymbolsTests(Base):
    def test_account_details_both_hosts(self):
        demo = FakeSock([self.app_ok(), self.auth_ok(111), self.trader(111)])
        live = FakeSock([self.app_ok(), self.error("CH_ACCESS_DENIED")])
        accounts = [{"account_id": 111, "is_live": False}, {"account_id": 222, "is_live": True}]
        out = self.client({"demo": demo, "live": live}).account_details(CREDS, TOKEN, accounts)
        self.assertEqual(out, {111: {"broker": "icmarketssc", "broker_name": "IC Markets (SC)",
                                     "details_error": None},
                               222: {"broker": None, "broker_name": None, "details_error": "CH_ACCESS_DENIED"}})
        self.assertEqual(self.sent_types(demo), ["ProtoOAApplicationAuthReq", "ProtoOAAccountAuthReq",
                                                 "ProtoOATraderReq"])

    def test_account_details_connects_only_needed_host(self):
        demo = FakeSock([self.app_ok(), self.auth_ok(111), self.trader(111, None)])
        c = self.client({"demo": demo, "live": OSError("never")})
        out = c.account_details(CREDS, TOKEN, [{"account_id": 111, "is_live": False}])
        self.assertEqual(c.seen, ["demo.ctraderapi.com"])
        self.assertEqual(out[111], {"broker": None, "broker_name": None, "details_error": None})

    def test_account_details_host_failure(self):
        out = self.client({"demo": OSError("x"), "live": OSError("x")}).account_details(
            CREDS, TOKEN, [{"account_id": 111, "is_live": False}])
        self.assertEqual(out[111]["details_error"], "connect failed: OSError")

    def test_list_symbols(self):
        res = self.oa.ProtoOASymbolsListRes(ctidTraderAccountId=111)
        res.symbol.add(symbolId=1, symbolName="EURUSD", enabled=True)
        res.symbol.add(symbolId=22, symbolName="ETHUSD", enabled=False)
        sock = FakeSock([self.app_ok(), self.auth_ok(111), self.frame(res)])
        out = self.client({"demo": sock, "live": None}).list_symbols("demo", CREDS, TOKEN, 111)
        self.assertEqual(out, [{"symbol_id": 1, "name": "EURUSD", "enabled": True},
                               {"symbol_id": 22, "name": "ETHUSD", "enabled": False}])
        self.assertEqual(self.sent_types(sock), ["ProtoOAApplicationAuthReq", "ProtoOAAccountAuthReq",
                                                 "ProtoOASymbolsListReq"])
        req = self.oa.ProtoOASymbolsListReq()
        req.ParseFromString(self.sent(sock)[2].payload)
        self.assertEqual((req.ctidTraderAccountId, req.includeArchivedSymbols), (111, False))
        self.assertTrue(sock.closed)

    def test_list_symbols_error_is_safe(self):
        sock = FakeSock([self.app_ok(), self.error("CH_ACCESS_DENIED")])
        with self.assertRaises(ca.AccountListError) as cm:
            self.client({"demo": sock}).list_symbols("demo", CREDS, TOKEN, 111)
        for s in (TOKEN, SECRET):
            self.assertNotIn(s, str(cm.exception))


class BrokerSlugTests(unittest.TestCase):
    def test_cases(self):
        for name, want in (("IC Markets (SC)", "icmarketssc"), ("Pepperstone", "pepperstone"),
                           ("  FxPro  UK ", "fxprouk"), ("A", None), ("()", None), ("", None), (None, None),
                           (5, None), ("x" * 33, None), ("x" * 32, "x" * 32), ("Ünï-Broker", "nbroker")):
            self.assertEqual(ca.broker_slug(name), want, name)


if __name__ == "__main__":
    unittest.main()

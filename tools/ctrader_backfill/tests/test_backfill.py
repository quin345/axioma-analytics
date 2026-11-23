import json
import os
import tempfile
import unittest

from tools.ctrader_backfill import _vendor  # noqa: F401
from tools.ctrader_backfill.checkpoint import Checkpoint
from tools.ctrader_backfill.config import Creds, load_creds
from tools.ctrader_backfill.decode import decode_ticks, price_of
from tools.ctrader_backfill.guard import ForbiddenMessage, GuardedClient, check_sendable
from tools.ctrader_backfill.ilp import log_line, tick_line
from tools.ctrader_backfill.pagination import PaginationError, fetch_all, next_window


class DecodeTest(unittest.TestCase):
    def test_ascending(self):
        self.assertEqual(decode_ticks([(1000, 400000000), (5, 10), (0, -3)]),
                         [(1000, 400000000), (1005, 400000010), (1005, 400000007)])

    def test_negative_deltas_newest_first(self):
        self.assertEqual(decode_ticks([(2000, 500), (-300, 7), (-700, -20)]),
                         [(2000, 500), (1700, 507), (1000, 487)])

    def test_empty_and_price(self):
        self.assertEqual(decode_ticks([]), [])
        self.assertEqual(price_of(414523456), 4145.23456)


def paged_server(ticks, page, descending=True):
    """Fake server over sorted ticks honouring inclusive [from, to] and a page size."""
    calls = []

    def fetch(frm, to):
        calls.append((frm, to))
        inw = [t for t in ticks if frm <= t[0] <= to]
        inw = sorted(inw, reverse=descending)
        return inw[:page], len(inw) > page
    return fetch, calls


class PaginationTest(unittest.TestCase):
    TICKS = [(ts, 100 + ts) for ts in range(1000, 1050)]

    def test_descending_walk(self):
        f, calls = paged_server(self.TICKS, 10)
        self.assertEqual(fetch_all(f, 1000, 1100), self.TICKS)
        self.assertGreaterEqual(len(calls), 5)

    def test_ascending_walk(self):
        f, _ = paged_server(self.TICKS, 7, descending=False)
        self.assertEqual(fetch_all(f, 990, 1100), self.TICKS)

    def test_many_ticks_same_ms(self):
        ticks = [(1000, p) for p in range(25)] + [(1001, 1)]
        f, _ = paged_server(ticks, 10)
        got = fetch_all(f, 1000, 1001)
        self.assertIn((1001, 1), got)  # progress is guaranteed (no infinite loop)

    def test_exhausted_and_errors(self):
        self.assertIsNone(next_window(0, 10, [(5, 1)], False))
        with self.assertRaises(PaginationError):
            next_window(0, 10, [], True)

    def test_results_clipped_to_window(self):
        f = lambda a, b: ([(5, 1), (50, 2)], False)
        self.assertEqual(fetch_all(f, 10, 100), [(50, 2)])


class GuardTest(unittest.TestCase):
    def test_allowed(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (
            ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq, ProtoOASymbolsListReq, ProtoOAGetTickDataReq)
        for m in (ProtoOAApplicationAuthReq, ProtoOAAccountAuthReq, ProtoOASymbolsListReq, ProtoOAGetTickDataReq):
            check_sendable(m())

    def test_forbidden_trading_and_subscribe(self):
        from ctrader_open_api.messages import OpenApiMessages_pb2 as pb
        for name in ("ProtoOANewOrderReq", "ProtoOAAmendOrderReq", "ProtoOACancelOrderReq",
                     "ProtoOAClosePositionReq", "ProtoOAAmendPositionSLTPReq", "ProtoOASubscribeSpotsReq",
                     "ProtoOASubscribeDepthQuotesReq", "ProtoOAReconcileReq", "ProtoOAAccountLogoutReq"):
            with self.assertRaises(ForbiddenMessage, msg=name):
                check_sendable(getattr(pb, name)())

    def test_non_protobuf_forbidden(self):
        with self.assertRaises(ForbiddenMessage):
            check_sendable("NewOrder")
        with self.assertRaises(ForbiddenMessage):
            check_sendable(2106)

    def test_guarded_client_blocks_before_delegating(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOANewOrderReq

        class Inner:
            sent = []

            def send(self, m, **kw):
                self.sent.append(m)
        inner = Inner()
        with self.assertRaises(ForbiddenMessage):
            GuardedClient(inner).send(ProtoOANewOrderReq())
        self.assertEqual(inner.sent, [])


class IlpTest(unittest.TestCase):
    def test_tick_line(self):
        self.assertEqual(tick_line("icmarketssc", 48664595, 41, "XAUUSD", "bid", 1700000000123, 414523456),
                         "ct_tick,broker=icmarketssc,account=48664595,symbol_id=41,symbol=XAUUSD,side=bid "
                         "price=4145.23456 1700000000123000\n")

    def test_tag_escaping(self):
        self.assertIn("broker=a\\ b\\,c", tick_line("a b,c", 1, 1, "X", "ask", 1, 100000))

    def test_log_line(self):
        self.assertEqual(log_line("b", 41, "bid", 1000, 5, "ok", 'p"x', now_us=9),
                         'ct_backfill_log,broker=b,symbol_id=41,side=bid,status=ok '
                         'day=1000000t,rows=5i,detail="p\\"x" 9\n')


class CheckpointTest(unittest.TestCase):
    def test_resume(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.jsonl")
            c = Checkpoint(p)
            self.assertFalse(c.is_done("b", "bid", "2026-01-01"))
            c.mark("b", "bid", "2026-01-01", 12)
            c2 = Checkpoint(p)
            self.assertTrue(c2.is_done("b", "bid", "2026-01-01"))
            self.assertFalse(c2.is_done("b", "ask", "2026-01-01"))
            self.assertEqual(c2.done[("b", "bid", "2026-01-01")], 12)


class ConfigTest(unittest.TestCase):
    ENV = ("ctrader_client_id=CID\nctrader_client_secret=SECRETVAL\n"
           "ctidTraderAccountId=7\nCTRADER_HOST=live\nbroker=bb\n")

    def _write(self, d, extra=""):
        p = os.path.join(d, "x.env")
        with open(p, "w") as f:
            f.write("# c\n" + self.ENV + extra)
        return p

    def _store(self, d, account=7, token="STORETOK"):
        os.makedirs(os.path.join(d, "tok", "accounts"))
        with open(os.path.join(d, "tok", "accounts", f"{account}.json"), "w") as f:
            json.dump({"accessToken": token, "refreshToken": "R", "account_id": str(account), "is_live": True}, f)
        return {"TOKEN_DIR": os.path.join(d, "tok")}

    def test_env_fallback_and_no_secret_in_repr(self):
        with tempfile.TemporaryDirectory() as d:
            c = load_creds(self._write(d, "access_token=TOKVAL\n"), environ={"TOKEN_DIR": d})
            self.assertEqual((c.account_id, c.host, c.broker, c.token_source), (7, "live", "bb", "env"))
            self.assertEqual(c.access_token, "TOKVAL")
            self.assertNotIn("SECRETVAL", repr(c))
            self.assertNotIn("TOKVAL", repr(c))

    def test_store_wins_over_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._store(d)
            c = load_creds(self._write(d, "access_token=OLDTOK\n"), environ=env)
            self.assertEqual((c.access_token, c.token_source), ("STORETOK", "store"))
            self.assertEqual(len(c.token_fp), 16)
            self.assertNotIn("STORETOK", repr(c))

    def test_store_without_env_token(self):
        with tempfile.TemporaryDirectory() as d:
            c = load_creds(self._write(d), environ=self._store(d))
            self.assertEqual(c.token_source, "store")

    def test_store_for_another_account_is_an_error_not_a_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            env = self._store(d)
            p = os.path.join(d, "tok", "accounts", "7.json")
            rec = json.load(open(p))
            rec["account_id"] = "8"
            json.dump(rec, open(p, "w"))
            with self.assertRaises(RuntimeError) as cm:
                load_creds(self._write(d, "access_token=OLDTOK\n"), environ=env)
            self.assertNotIn("STORETOK", str(cm.exception))
            self.assertNotIn("OLDTOK", str(cm.exception))

    def test_no_store_and_no_env_token(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError) as cm:
                load_creds(self._write(d), environ={"TOKEN_DIR": d})
            self.assertIn("access_token", str(cm.exception))

    def test_token_source_env_forces_env_file(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(self._store(d), TOKEN_SOURCE="env")
            c = load_creds(self._write(d, "access_token=OLDTOK\n"), environ=env)
            self.assertEqual((c.access_token, c.token_source), ("OLDTOK", "env"))

    def test_missing_keys_named_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.env")
            open(p, "w").write("broker=bb\n")
            with self.assertRaises(RuntimeError) as cm:
                load_creds(p)
            self.assertIn("ctidTraderAccountId", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

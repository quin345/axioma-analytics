"""Access token from the per-account store (token_source.py): read, validation, fallback, restart decisions.

No network and no real store: every test uses its own temp TOKEN_DIR. Token values are fake but distinctive so
the "never logged" checks can search for them.
"""
import fcntl
import io
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collector"))
sys.path.insert(0, os.path.dirname(__file__))

import token_source as ts  # noqa: E402
from config import load_config  # noqa: E402
from ctrader_session import CTraderSession  # noqa: E402
from test_collector import cfg, make_collector  # noqa: E402

ACCOUNT = 42
STORE_TOKEN = "STORE-ACCESS-SECRET-1111"
STORE_REFRESH = "STORE-REFRESH-SECRET-2222"
NEW_TOKEN = "STORE-ACCESS-SECRET-NEW-3333"
ENV_TOKEN = "ENV-ACCESS-SECRET-4444"
SECRETS = (STORE_TOKEN, STORE_REFRESH, NEW_TOKEN, ENV_TOKEN)
NOW = 1_800_000_000.0


class LogCapture:
    """Every log record of every logger, formatted with its arguments (what the journal would get)."""

    def __enter__(self):
        self.buf = io.StringIO()
        self.handler = logging.StreamHandler(self.buf)
        self.handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root = logging.getLogger()
        self.old_level = root.level
        root.addHandler(self.handler)
        root.setLevel(logging.DEBUG)
        return self

    def __exit__(self, *exc):
        root = logging.getLogger()
        root.removeHandler(self.handler)
        root.setLevel(self.old_level)

    @property
    def text(self):
        return self.buf.getvalue()


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        os.makedirs(os.path.join(self.dir, "accounts"))
        self.path = os.path.join(self.dir, "accounts", "%d.json" % ACCOUNT)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, access=STORE_TOKEN, account=ACCOUNT, obtained=NOW - 86400, expires_in=30 * 86400,
              lock=True, raw=None):
        rec = dict(accessToken=access, refreshToken=STORE_REFRESH, expiresIn=expires_in,
                   obtained_at_epoch=obtained, account_id=account, is_live=False, broker=None, trader_login=1)
        with open(self.path, "w") as f:
            f.write(raw if raw is not None else json.dumps(rec))
        if lock and not os.path.exists(self.path + ".lock"):
            open(self.path + ".lock", "w").close()

    def env(self, **kw):
        base = dict(TOKEN_DIR=self.dir, access_token=ENV_TOKEN)
        base.update(kw)
        return base

    def load(self, **kw):
        return ts.load_access_token(ACCOUNT, "demo", env=self.env(**kw), now=lambda: NOW, lock_wait_s=0.3)

    def assertNoSecrets(self, text):
        for s in SECRETS:
            self.assertNotIn(s, text)


class LoadTests(StoreCase):
    def test_store_token_used_when_file_exists(self):
        self.write()
        with LogCapture() as logs:
            tok = self.load()
        self.assertEqual(tok.value, STORE_TOKEN)
        self.assertEqual(tok.source, "store")
        self.assertEqual(tok.fingerprint, ts.fingerprint(STORE_TOKEN))
        self.assertEqual(tok.expires_at, NOW - 86400 + 30 * 86400)
        self.assertIn("access token from account store", logs.text)
        self.assertIn(tok.fingerprint, logs.text)
        self.assertNoSecrets(logs.text + repr(tok))

    def test_store_read_without_lock_file(self):
        self.write(lock=False)
        self.assertEqual(self.load().value, STORE_TOKEN)
        self.assertFalse(os.path.exists(self.path + ".lock"))   # never created by the reader

    def test_account_mismatch_is_an_error_not_a_fallback(self):
        self.write(account=43)
        with self.assertRaises(ts.TokenSourceError) as ctx:
            self.load()
        self.assertIn("43", str(ctx.exception))
        self.assertNoSecrets(str(ctx.exception))

    def test_malformed_store_is_an_error(self):
        self.write(raw="{not json")
        with self.assertRaises(ts.TokenSourceError):
            self.load()
        self.write(raw=json.dumps(dict(account_id=ACCOUNT, accessToken="")))
        with self.assertRaises(ts.TokenSourceError):
            self.load()

    def test_fallback_to_env_when_no_store_file(self):
        with LogCapture() as logs:
            tok = self.load(obtained_at_epoch="1000", access_token_expires_in="500")
        self.assertEqual((tok.value, tok.source, tok.expires_at), (ENV_TOKEN, "env", 1500.0))
        self.assertIn("fallback", logs.text)
        self.assertIn(ts.fingerprint(ENV_TOKEN), logs.text)
        self.assertNoSecrets(logs.text)

    def test_no_store_and_no_env_token_is_an_error(self):
        with self.assertRaises(ts.TokenSourceError):
            self.load(access_token="")

    def test_token_source_env_forces_env(self):
        self.write()
        tok = self.load(TOKEN_SOURCE="env")
        self.assertEqual((tok.value, tok.source), (ENV_TOKEN, "env"))
        with self.assertRaises(ts.TokenSourceError):
            self.load(TOKEN_SOURCE="bogus")

    def test_relative_token_dir_rejected(self):
        with self.assertRaises(ts.TokenSourceError):
            self.load(TOKEN_DIR="relative/dir")

    def test_writer_holding_the_lock_blocks_then_errors(self):
        self.write()
        fd = os.open(self.path + ".lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)      # what token_store.locked / the daily refresh holds
            with self.assertRaises(ts.TokenSourceError) as ctx:
                self.load()
            self.assertIn("locked", str(ctx.exception))
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.assertEqual(self.load().value, STORE_TOKEN)

    def test_expired_store_token_logged_clearly(self):
        self.write(obtained=NOW - 100, expires_in=50)
        with LogCapture() as logs:
            tok = self.load()
        self.assertEqual(tok.value, STORE_TOKEN)    # still tried; cTrader decides
        self.assertIn("expired", logs.text)
        self.assertIn("token_refresh --accounts", logs.text)
        self.assertNoSecrets(logs.text)


class LoadConfigTests(StoreCase):
    def config_env(self, **kw):
        env = dict(CTRADER_HOST="demo", symbols="XAUUSD", SINK="bus", ctrader_client_id="i",
                   ctrader_client_secret="CLIENT-SECRET-5555", ctidTraderAccountId=str(ACCOUNT), broker="b",
                   TOKEN_DIR=self.dir, access_token=ENV_TOKEN)
        env.update(kw)
        return env

    def test_config_takes_the_store_token(self):
        self.write()
        with mock.patch.dict(os.environ, self.config_env(), clear=True), LogCapture() as logs:
            c = load_config()
        self.assertEqual(c.access_token, STORE_TOKEN)
        self.assertEqual(c.token_source, "store")
        self.assertEqual(c.token_fp, ts.fingerprint(STORE_TOKEN))
        self.assertEqual(c.token_store_path, self.path)
        self.assertNoSecrets(logs.text + repr(c))
        self.assertNotIn("CLIENT-SECRET-5555", repr(c))

    def test_config_falls_back_and_still_watches_the_store_path(self):
        with mock.patch.dict(os.environ, self.config_env(), clear=True):
            c = load_config()
        self.assertEqual((c.access_token, c.token_source, c.token_store_path), (ENV_TOKEN, "env", self.path))

    def test_config_forced_env_has_no_watch(self):
        self.write()
        with mock.patch.dict(os.environ, self.config_env(TOKEN_SOURCE="env"), clear=True):
            c = load_config()
        self.assertEqual((c.access_token, c.token_store_path), (ENV_TOKEN, None))

    def test_config_mismatch_stops_start(self):
        self.write(account=7)
        with mock.patch.dict(os.environ, self.config_env(), clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                load_config()
        self.assertNoSecrets(str(ctx.exception))


class SessionTokenTests(unittest.TestCase):
    """Token rejection / invalidation -> on_token_error (main: flush and exit 1, systemd restarts in 10 s)."""

    def make_session(self):
        fatals, token_errors = [], []
        c = cfg(access_token=STORE_TOKEN, token_source="store", token_fp=ts.fingerprint(STORE_TOKEN))
        with mock.patch("ctrader_session.Client"):
            s = CTraderSession(c, lambda *a: None, lambda *a: None, fatals.append,
                               on_token_error=token_errors.append)
        return s, fatals, token_errors

    def test_token_error_codes(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAErrorRes
        for code in ("CH_ACCESS_TOKEN_INVALID", "OA_AUTH_TOKEN_EXPIRED"):
            s, fatals, token_errors = self.make_session()
            s._handle(ProtoOAErrorRes(errorCode=code, description="bad"))
            self.assertEqual(fatals, [])
            self.assertEqual(len(token_errors), 1)
            self.assertIn(code, token_errors[0])
            self.assertIn(ts.fingerprint(STORE_TOKEN), token_errors[0])
            self.assertNotIn(STORE_TOKEN, token_errors[0])

    def test_other_errors_stay_fatal(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAErrorRes
        from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import ProtoErrorRes
        s, fatals, token_errors = self.make_session()
        s._handle(ProtoOAErrorRes(errorCode="CH_CLIENT_AUTH_FAILURE", description="x"))
        s._handle(ProtoErrorRes(errorCode="UNKNOWN_ERROR", description="y"))
        self.assertEqual((len(fatals), token_errors), (2, []))

    def test_token_invalidated_event(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAAccountsTokenInvalidatedEvent as Ev
        s, fatals, token_errors = self.make_session()
        s._handle(Ev(ctidTraderAccountIds=[99], reason="refreshed"))      # another account: ignored
        self.assertEqual(token_errors, [])
        s._handle(Ev(ctidTraderAccountIds=[99, 42], reason="Access token was refreshed"))
        self.assertEqual(len(token_errors), 1)
        self.assertIn("invalidated", token_errors[0])
        s2, _, token_errors2 = self.make_session()
        s2._handle(Ev())                                                  # no ids: assume ours
        self.assertEqual(len(token_errors2), 1)

    def test_account_and_client_disconnect_events(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import (ProtoOAAccountDisconnectEvent,
                                                                    ProtoOAClientDisconnectEvent)
        s, fatals, token_errors = self.make_session()
        s._handle(ProtoOAAccountDisconnectEvent(ctidTraderAccountId=99))
        self.assertEqual(token_errors, [])
        s._handle(ProtoOAAccountDisconnectEvent(ctidTraderAccountId=42))
        self.assertEqual(len(token_errors), 1)
        s._handle(ProtoOAClientDisconnectEvent(reason="maintenance"))
        self.assertEqual(len(fatals), 1)

    def test_default_token_error_handler_is_fatal(self):
        from ctrader_open_api.messages.OpenApiMessages_pb2 import ProtoOAErrorRes
        fatals = []
        with mock.patch("ctrader_session.Client"):
            s = CTraderSession(cfg(), lambda *a: None, lambda *a: None, fatals.append)
        s._handle(ProtoOAErrorRes(errorCode="OA_AUTH_TOKEN_EXPIRED", description="x"))
        self.assertEqual(len(fatals), 1)

    def test_token_error_exits_nonzero_after_flush(self):
        c, producer, stops, _ = make_collector()
        c.fatal("access token abc rejected, cTrader error CH_ACCESS_TOKEN_INVALID: x")   # what main wires
        self.assertEqual(stops, [1])
        self.assertEqual(c.finish(), 1)
        self.assertTrue(producer.closed)


class WatchTests(StoreCase):
    """Proactive restart: only when the token in use is about to expire AND the store holds a newer one."""

    def in_use(self, expires_at, value=STORE_TOKEN, source="store"):
        return ts.AccessToken(value=value, source=source, fingerprint=ts.fingerprint(value),
                              expires_at=expires_at, path=self.path)

    def watch(self, tok, now=NOW):
        restarts = []
        w = ts.TokenWatch(tok, ACCOUNT, self.path, restarts.append, now=lambda: now)
        return w, restarts

    def test_near_expiry_and_store_refreshed_restarts_once(self):
        self.write(access=NEW_TOKEN, obtained=NOW - 60, expires_in=30 * 86400)
        w, restarts = self.watch(self.in_use(NOW + 1800))
        with LogCapture() as logs:
            w.check()
            w.check()
        self.assertEqual(len(restarts), 1)
        self.assertIn(ts.fingerprint(NEW_TOKEN), restarts[0])
        self.assertNoSecrets(logs.text + restarts[0])

    def test_restart_exits_zero_after_flush(self):
        c, producer, stops, _ = make_collector()
        c.restart("access token x expires in 30 min; restarting onto the refreshed store token y")
        c.fatal("Disconnected from cTrader: closed by shutdown")     # follows the reactor stop: ignored
        self.assertEqual(stops, [1])
        self.assertEqual(c.finish(), 0)
        self.assertTrue(producer.closed)

    def test_not_near_expiry_only_announces(self):
        self.write(access=NEW_TOKEN)
        w, restarts = self.watch(self.in_use(NOW + 5 * 86400))
        with LogCapture() as logs:
            w.check()
            w.check()
        self.assertEqual(restarts, [])
        self.assertEqual(logs.text.count("newer token"), 1)

    def test_near_expiry_but_store_not_refreshed_logs_error(self):
        self.write(access=STORE_TOKEN)
        w, restarts = self.watch(self.in_use(NOW + 1800))
        with LogCapture() as logs:
            w.check()
        self.assertEqual(restarts, [])
        self.assertIn("ERROR", logs.text)
        self.assertIn("holds no newer token", logs.text)

    def test_store_token_also_expiring_does_not_restart(self):
        self.write(access=NEW_TOKEN, obtained=NOW - 100, expires_in=600)
        w, restarts = self.watch(self.in_use(NOW + 1800))
        w.check()
        self.assertEqual(restarts, [])

    def test_env_fallback_restarts_onto_a_store_that_appeared(self):
        w, restarts = self.watch(self.in_use(NOW + 600, value=ENV_TOKEN, source="env"))
        w.check()                                   # no store file yet
        self.assertEqual(restarts, [])
        self.write(access=NEW_TOKEN)
        w.check()
        self.assertEqual(len(restarts), 1)

    def test_unknown_expiry_never_restarts(self):
        self.write(access=NEW_TOKEN)
        w, restarts = self.watch(self.in_use(None))
        w.check()
        self.assertEqual(restarts, [])

    def test_bad_or_busy_store_is_not_fatal(self):
        w, restarts = self.watch(self.in_use(NOW + 600))
        self.write(raw="garbage")
        w.check()
        self.write(account=43)
        w.check()
        self.write(access=NEW_TOKEN)
        fd = os.open(self.path + ".lock", os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            w.check()                               # busy: skipped, no wait
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        self.assertEqual(restarts, [])
        w.check()
        self.assertEqual(len(restarts), 1)

    def test_check_swallows_bugs(self):
        w, restarts = self.watch(self.in_use(NOW + 600))
        with mock.patch.object(w, "_check", side_effect=ZeroDivisionError):
            w.check()                               # logged, not raised (a timer errback would be fatal)
        self.assertEqual(restarts, [])


class TokenErrorWiringTests(StoreCase):
    """main.token_handlers: a rejected token logs what the restart will use, then exits 1."""

    def handlers(self, value=STORE_TOKEN):
        from main import token_handlers
        c, producer, stops, _ = make_collector(access_token=value, token_source="store",
                                               token_fp=ts.fingerprint(value), token_expires_at=NOW + 86400,
                                               token_store_path=self.path, ctid_trader_account_id=ACCOUNT)
        watch, on_token_error = token_handlers(c._cfg, c)
        return c, stops, watch, on_token_error

    def test_rejected_with_stale_store_logs_error_and_exits_1(self):
        self.write(access=STORE_TOKEN)
        c, stops, watch, on_token_error = self.handlers()
        self.assertIsNotNone(watch)
        with LogCapture() as logs:
            on_token_error("access token rejected")
            on_token_error("again")                 # second report during shutdown: no second explanation
        self.assertEqual(stops, [1])
        self.assertEqual(c.finish(), 1)
        self.assertEqual(logs.text.count("still holds the rejected token"), 1)
        self.assertNoSecrets(logs.text)

    def test_rejected_with_refreshed_store_says_restart_uses_it(self):
        self.write(access=NEW_TOKEN)
        c, stops, _, on_token_error = self.handlers()
        with LogCapture() as logs:
            on_token_error("invalidated")
        self.assertIn("the restart will use it", logs.text)
        self.assertEqual(c.finish(), 1)
        self.assertNoSecrets(logs.text)

    def test_no_watch_without_store_path(self):
        from main import token_handlers
        c, _, stops, _ = make_collector()
        watch, on_token_error = token_handlers(c._cfg, c)
        self.assertIsNone(watch)
        on_token_error("x")
        self.assertEqual(c.finish(), 1)


if __name__ == "__main__":
    unittest.main()

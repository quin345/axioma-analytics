"""Binance collector controls and the running-bot guard of the admin app: argv, listing, exchangeInfo check,
signal guard and the routes (CSRF, login, refusals naming the bot, argv passed to the runner). Fakes only."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from admin_app import binance_collectors as bc
from admin_app import collector_guard as guard
from admin_app import deploy
from admin_app import instances
from admin_app.app import create_app
from admin_app.tests.test_admin import HOST, PASSWORD
from admin_app.tests.test_ctid_app import Base as CtidBase, FakeHelper, collector_row


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


def bn_row(symbol="BTCUSDT", active=True):
    return dict(symbol=symbol, unit=f"binance-collector@{{symbol}}.service", env=True, dropin=False,
                active=active, state="active" if active else "inactive", sub="running" if active else "dead",
                enabled=active, unit_file="enabled" if active else "disabled", restarts=0)


class FakeBinanceHelper:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.calls = rows or [], fail, []

    def __call__(self, argv, **kw):
        assert kw.get("shell") is False and kw.get("timeout")
        self.calls.append(list(argv))
        if self.fail:
            raise OSError("no helper")
        if argv[3] == "list":
            return Result(0, json.dumps(dict(collectors=self.rows)) + "\n")
        return Result(0, f"{' '.join(argv[3:])} done\n")


class FakeExchange:
    """requests stand-in for GET exchangeInfo."""

    def __init__(self, symbols=None, exc=None):
        self.symbols = symbols if symbols is not None else [
            dict(symbol="BTCUSDT", contractType="PERPETUAL", status="TRADING"),
            dict(symbol="SOLUSDT", contractType="PERPETUAL", status="TRADING"),
            dict(symbol="SOLUSDC", contractType="PERPETUAL", status="TRADING"),
            dict(symbol="SOLUSDT_260327", contractType="CURRENT_QUARTER", status="TRADING"),
            dict(symbol="LUNAUSDT", contractType="PERPETUAL", status="SETTLING"),
            dict(symbol="XAUUSDT", contractType="PERPETUAL", status="TRADING")]
        self.exc, self.calls = exc, []

    def get(self, url, timeout=None):
        self.calls.append((url, timeout))
        if self.exc:
            raise self.exc
        data = dict(symbols=self.symbols)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)


class ArgvAndListTests(unittest.TestCase):
    def test_argv(self):
        self.assertEqual(bc.list_argv(), ["/usr/bin/sudo", "-n", "/usr/local/sbin/binance-collector-ctl", "list"])
        self.assertEqual(bc.create_argv("SOLUSDT"),
                         ["/usr/bin/sudo", "-n", "/usr/local/sbin/binance-collector-ctl", "create", "SOLUSDT"])
        self.assertEqual(bc.action_argv("stop", "BTCUSDT")[3:], ["stop", "BTCUSDT"])
        for bad in ("solusdt", "SOL", "../x", "SOLUSDT\n", "SOLUSDT;x", None, 5, "A" * 17 + "USDT"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                bc.create_argv(bad)
        for action in ("create", "list", "kill", ""):
            with self.subTest(action=action), self.assertRaises(ValueError):
                bc.action_argv(action, "BTCUSDT")

    def test_patterns_equal_the_helpers(self):
        import importlib.util
        from pathlib import Path
        src = Path(__file__).resolve().parents[2] / "binance_collector" / "ops" / "binance_collector_ctl.py"
        spec = importlib.util.spec_from_file_location("bn_ctl_for_patterns", src)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(bc.SYMBOL_RE.pattern, mod.SYMBOL_RE.pattern)
        self.assertEqual(bc.HELPER, "/usr/local/sbin/binance-collector-ctl")

    def test_list(self):
        h = FakeBinanceHelper([bn_row(), bn_row("XAGUSDT", active=False)])
        rows = bc.list_collectors(h)
        self.assertEqual([r["symbol"] for r in rows], ["BTCUSDT", "XAGUSDT"])
        self.assertEqual(h.calls[0], bc.list_argv())
        for run in (FakeBinanceHelper(fail=True), lambda argv, **kw: Result(1, ""),
                    lambda argv, **kw: Result(0, "nope"), lambda argv, **kw: Result(0, '"x"'),
                    lambda argv, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("x", 1)),
                    FakeBinanceHelper([dict(bn_row(), symbol="../evil")])):
            self.assertIsNone(bc.list_collectors(run))

    def test_exchange_info_and_suggestions(self):
        ex = FakeExchange()
        tradable = bc.tradable_perpetuals(ex)
        self.assertEqual(sorted(tradable), ["BTCUSDT", "SOLUSDC", "SOLUSDT", "XAUUSDT"])
        self.assertEqual(ex.calls, [(bc.EXCHANGE_INFO_URL, bc.EXCHANGE_INFO_TIMEOUT_S)])
        self.assertIn("SOLUSDT", bc.suggestions("SOLUSD", tradable))
        self.assertIn("SOLUSDC", bc.suggestions("SOLXUSDT", tradable))
        self.assertLessEqual(len(bc.suggestions("S", set(f"S{i}USDT" for i in range(50)))), bc.MAX_SUGGESTIONS)
        with self.assertRaises(bc.ExchangeInfoError):
            bc.tradable_perpetuals(FakeExchange(exc=ConnectionError("x")))
        bad = FakeExchange()
        bad.symbols = "x"
        with self.assertRaises(bc.ExchangeInfoError):
            bc.tradable_perpetuals(bad)


class GuardTests(unittest.TestCase):
    def test_signal_uses(self):
        conf = dict(symbols=["BTCUSD", "XAUUSD"], signal=dict(
            BTCUSD=dict(venue="binance", symbol="BTCUSDT"),
            XAUUSD=dict(venue="ctrader", account="48449283", symbol_id=41)))
        self.assertEqual(guard.signal_uses(conf), [("binance", "BTCUSD", "BTCUSDT"),
                                                   ("ctrader", "XAUUSD", "48449283", 41)])
        self.assertEqual(guard.signal_uses(dict(strategy=dict(symbols=["BTCUSD"]),
                                                data=dict(binance_symbol="BTCUSDT"))),
                         [("binance", "BTCUSD", "BTCUSDT")])
        self.assertEqual(guard.signal_uses(dict(symbols=["A", "B"], data=dict(binance_symbols=dict(A="AUSDT", B="BUSDT")))),
                         [("binance", "A", "AUSDT"), ("binance", "B", "BUSDT")])
        self.assertEqual(guard.signal_uses(dict(symbols=["XAUUSD"])), [("own", "XAUUSD")])

    def test_blockers(self):
        bots = [("ax5m", [("binance", "BTCUSD", "BTCUSDT"), ("ctrader", "XAUUSD", "48449283", 41)])]
        streams = dict()
        streams[("icmarketssc", "48449283", 41)] = "XAUUSD"
        self.assertEqual(guard.binance_blockers("BTCUSDT", bots),
                         ["running bot ax5m takes its BTCUSD signal from Binance BTCUSDT"])
        self.assertEqual(guard.binance_blockers("ETHUSDT", bots), [])
        self.assertEqual(guard.ctrader_blockers("icmarketssc-48449283-XAUUSD", bots, streams),
                         ["running bot ax5m takes its XAUUSD signal from icmarketssc-48449283-XAUUSD"])
        self.assertEqual(guard.ctrader_blockers("icmarketssc-48449283-EURUSD", bots, streams), [])
        self.assertEqual(guard.ctrader_blockers("icmarketssc-111-XAUUSD", bots, streams), [])
        # unknown stream name: every collector of that account counts (fail closed)
        self.assertIn("stream name unknown", guard.ctrader_blockers("icmarketssc-48449283-EURUSD", bots, dict())[0])
        self.assertIn("stream name unknown", guard.ctrader_blockers("icmarketssc-48449283-EURUSD", bots, None)[0])
        own = [("old", [("own", "XAUUSD")])]
        self.assertIn("own account", guard.ctrader_blockers("icmarketssc-111-XAUUSD", own, streams)[0])
        self.assertEqual(guard.ctrader_blockers("icmarketssc-111-EURUSD", own, streams), [])
        unk = [("x", [("unknown",)])]
        self.assertTrue(guard.binance_blockers("BTCUSDT", unk))
        self.assertTrue(guard.ctrader_blockers("icmarketssc-111-EURUSD", unk, streams))

    def test_blockers_are_keyed_by_broker_account_and_symbol_id(self):
        # symbol id 41 is XAUUSD on icmarketssc 48449283 but NAS100.pro on acgmarkets 49208255 (hypothetical)
        streams = dict()
        streams[("icmarketssc", "48449283", 41)] = "XAUUSD"
        streams[("acgmarkets", "49208255", 41)] = "NAS100.pro"
        bots = [("b1", [("ctrader", "NAS100", "49208255", 41)])]
        self.assertEqual(guard.ctrader_blockers("acgmarkets-49208255-NAS100.pro", bots, streams),
                         ["running bot b1 takes its NAS100 signal from acgmarkets-49208255-NAS100.pro"])
        self.assertEqual(guard.ctrader_blockers("acgmarkets-49208255-XAUUSD", bots, streams), [])
        self.assertEqual(guard.ctrader_blockers("icmarketssc-48449283-XAUUSD", bots, streams), [])
        bots = [("b2", [("ctrader", "XAUUSD", "48449283", 41)])]
        self.assertEqual(guard.ctrader_blockers("icmarketssc-48449283-XAUUSD", bots, streams),
                         ["running bot b2 takes its XAUUSD signal from icmarketssc-48449283-XAUUSD"])
        self.assertEqual(guard.ctrader_blockers("acgmarkets-49208255-NAS100.pro", bots, streams), [])

    def test_a_stream_with_no_entry_for_its_broker_is_not_named_and_fails_closed(self):
        streams = dict()
        streams[("icmarketssc", "48449283", 41)] = "XAUUSD"
        bots = [("b", [("ctrader", "XAUUSD", "48449283", 41)])]
        # the same account and symbol id under another broker: the icmarketssc name is never borrowed
        got = guard.ctrader_blockers("otherbroker-48449283-EURUSD", bots, streams)
        self.assertEqual(len(got), 1)
        self.assertIn("stream name unknown for broker otherbroker", got[0])

    def test_a_legacy_overlay_names_nothing_so_the_guard_fails_closed(self):
        dc = deploy.dc()
        with tempfile.TemporaryDirectory() as d:
            repo, local = Path(d) / "repo.toml", Path(d) / "local.toml"
            repo.write_text("")
            local.write_text('[[stream]]\naccount = "48449283"\nsymbol_id = 41\nname = "XAUUSD"\n')
            streams = dc.load_streams(repo, local=local)
        self.assertEqual(streams, dict())
        bots = [("b", [("ctrader", "XAUUSD", "48449283", 41)])]
        for inst in ("icmarketssc-48449283-XAUUSD", "icmarketssc-48449283-EURUSD"):
            self.assertIn("stream name unknown", guard.ctrader_blockers(inst, bots, streams)[0])


class RouteBase(CtidBase):
    """The cTrader ID test app plus a Binance helper, an exchangeInfo fake, a streams map and bots."""

    def setUp(self):
        super().setUp()
        root = self.ct.parent
        self.bn = FakeBinanceHelper([bn_row(), bn_row("XAGUSDT", active=False)])
        self.ex = FakeExchange()
        self.active_units = set()
        streams = dict()
        streams[("icmarketssc", "111", 2)] = "ETHUSD"
        self.app = create_app(dict(
            secret_key="k", token_dir=self.dir, users_path=str(root / "users.json"),
            creds_path=str(root / "app.env"), http=self.http, ctid_client=self.client, collector_run=self.helper,
            clock=lambda: self.now[0], instances_ct_dir=self.ct, instances_unit_dir=self.units,
            systemctl_run=self.systemctl, binance_run=self.bn, binance_http=self.ex, streams=streams))
        self.c = self.app.test_client()
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def systemctl(self, argv, **kw):
        state = "active" if argv[2] in self.active_units else "inactive"
        return SimpleNamespace(returncode=0, stdout=f"ActiveState={state}\nSubState=x\nUnitFileState=enabled\n",
                               stderr="")

    def running_bot(self, name, signal_toml, running=True):
        cfg = self.ct / f"config.{name}.toml"
        cfg.write_text(f'[instance]\nname = "{name}"\nsymbols = ["BTCUSD", "XAUUSD"]\n' + signal_toml)
        unit = f"ctrader-autotrade-{name}.service"
        (self.units / unit).write_text(f"[Service]\nExecStart=/x/python -m autotrade --config {cfg}\n")
        if running:
            self.active_units.add(unit)

    def mutations(self, helper):
        return [c for c in helper.calls if c[3] != "list"]


BN_SIGNAL = '[signal]\nBTCUSD = { venue = "binance", symbol = "BTCUSDT" }\nXAUUSD = { venue = "binance", symbol = "XAUUSDT" }\n'
CT_SIGNAL = ('[signal]\nBTCUSD = { venue = "binance", symbol = "XAUUSDT" }\n'
             'XAUUSD = { venue = "ctrader", account = "111", symbol_id = 2 }\n')


class BinanceRouteTests(RouteBase):
    def test_every_post_requires_csrf_and_login(self):
        for url in ("/admin/binance-collectors/new", "/admin/binance-collectors/BTCUSDT/stop",
                    "/admin/binance-collectors/BTCUSDT/start", "/admin/binance-collectors/BTCUSDT/remove"):
            with self.subTest(url=url):
                self.assertEqual(self.post(url, dict(symbol="SOLUSDT", confirm_name="BTCUSDT"), csrf=False).status_code,
                                 403)
                anon = self.app.test_client()
                r = anon.post(url, data=dict(symbol="SOLUSDT"), base_url=HOST)
                self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        self.assertEqual(self.mutations(self.bn), [])
        self.assertEqual(self.ex.calls, [])
        anon = self.app.test_client()
        self.assertEqual(anon.get("/admin/api/collectors", base_url=HOST).status_code, 401)
        self.assertEqual(anon.get("/admin/collectors", base_url=HOST).headers["Location"], "/admin/login")

    def test_create_checks_binance_then_calls_the_helper(self):
        r = self.post("/admin/binance-collectors/new", dict(symbol=" solusdt "))
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.mutations(self.bn), [bc.create_argv("SOLUSDT")])
        self.assertEqual(len(self.ex.calls), 1)
        self.assertIn("create SOLUSDT done", body)
        self.assertIn('href="/admin/collectors"', body)

    def test_create_unknown_symbol_suggests_and_runs_nothing(self):
        for sym in ("SOLXUSDT", "LUNAUSDT"):
            r = self.post("/admin/binance-collectors/new", dict(symbol=sym))
            body = r.get_data(as_text=True)
            self.assertEqual(r.status_code, 400)
            self.assertIn("not a TRADING USD-M perpetual", body)
        self.assertIn("SOLUSDT", body.split("Near names:")[1].replace("LUNAUSDT", ""))
        self.assertEqual(self.mutations(self.bn), [])

    def test_create_invalid_symbol_does_not_ask_binance(self):
        for sym in ("", "SOL;x", "SOLUSD", "../USDT", "A" * 30 + "USDT"):
            with self.subTest(sym=sym):
                self.assertEqual(self.post("/admin/binance-collectors/new", dict(symbol=sym)).status_code, 400)
        self.assertEqual(self.ex.calls, [])
        self.assertEqual(self.mutations(self.bn), [])

    def test_create_when_binance_does_not_answer(self):
        self.ex.exc = ConnectionError("down")
        r = self.post("/admin/binance-collectors/new", dict(symbol="SOLUSDT"))
        self.assertEqual(r.status_code, 502)
        self.assertIn("ConnectionError", r.get_data(as_text=True))
        self.assertEqual(self.mutations(self.bn), [])

    def test_actions_pass_the_fixed_argv(self):
        for action in ("stop", "start"):
            self.assertEqual(self.post(f"/admin/binance-collectors/XAGUSDT/{action}").status_code, 200)
            self.assertEqual(self.bn.calls[-1], bc.action_argv(action, "XAGUSDT"))
        self.assertEqual(self.post("/admin/binance-collectors/XAGUSDT/remove", dict(confirm_name="xagusdt")).status_code,
                         400)
        self.assertNotEqual(self.bn.calls[-1][3], "remove")
        self.assertEqual(self.post("/admin/binance-collectors/XAGUSDT/remove", dict(confirm_name="XAGUSDT")).status_code,
                         200)
        self.assertEqual(self.bn.calls[-1], bc.action_argv("remove", "XAGUSDT"))
        before = len(self.bn.calls)
        for url in ("/admin/binance-collectors/XAGUSDT/create", "/admin/binance-collectors/XAGUSDT/list",
                    "/admin/binance-collectors/xagusdt/stop", "/admin/binance-collectors/..%2Fx/stop",
                    "/admin/binance-collectors/XAG%0AUSDT/stop"):
            with self.subTest(url=url):
                self.assertEqual(self.post(url).status_code, 404)
        self.assertEqual(len(self.bn.calls), before)
        self.assertEqual(self.mutations(self.helper), [])

    def test_stop_and_remove_refused_while_a_running_bot_uses_it(self):
        self.running_bot("ax5m", BN_SIGNAL)
        for action, data in (("stop", dict()), ("remove", dict(confirm_name="BTCUSDT"))):
            r = self.post(f"/admin/binance-collectors/BTCUSDT/{action}", data)
            body = r.get_data(as_text=True)
            self.assertEqual(r.status_code, 409)
            self.assertIn("running bot ax5m takes its BTCUSD signal from Binance BTCUSDT", body)
        self.assertEqual(self.mutations(self.bn), [])
        self.assertEqual(self.post("/admin/binance-collectors/BTCUSDT/start").status_code, 200)
        self.assertEqual(self.post("/admin/binance-collectors/ETHUSDT/stop").status_code, 200)
        self.active_units.clear()   # the bot stopped: allowed again
        self.assertEqual(self.post("/admin/binance-collectors/BTCUSDT/stop").status_code, 200)
        self.assertEqual(self.bn.calls[-1], bc.action_argv("stop", "BTCUSDT"))

    def test_refused_when_the_bots_cannot_be_read(self):
        from unittest import mock
        with mock.patch("admin_app.collector_guard.running_bot_uses", side_effect=RuntimeError("boom")):
            r = self.post("/admin/binance-collectors/BTCUSDT/stop")
            self.assertEqual(r.status_code, 409)
            self.assertIn("cannot verify", r.get_data(as_text=True))
            r = self.post("/admin/collectors/icmarketssc-111-ETHUSD/stop")
            self.assertEqual(r.status_code, 409)
        self.assertEqual(self.mutations(self.bn), [])
        self.assertEqual(self.mutations(self.helper), [])


class CtraderGuardRouteTests(RouteBase):
    def test_ctrader_stop_and_remove_name_the_bot(self):
        self.running_bot("axct", CT_SIGNAL)
        inst = "icmarketssc-111-ETHUSD"
        for action, data in (("stop", dict()), ("remove", dict(confirm_name=inst))):
            r = self.post(f"/admin/collectors/{inst}/{action}", data)
            self.assertEqual(r.status_code, 409)
            self.assertIn(f"running bot axct takes its XAUUSD signal from {inst}", r.get_data(as_text=True))
        self.assertEqual(self.mutations(self.helper), [])
        self.assertEqual(self.post("/admin/collectors/icmarketssc-111-BTCUSD/stop").status_code, 200)
        self.assertEqual(self.post(f"/admin/collectors/{inst}/start").status_code, 200)

    def test_a_stopped_bot_does_not_block(self):
        self.running_bot("axct", CT_SIGNAL, running=False)
        self.assertEqual(self.post("/admin/collectors/icmarketssc-111-ETHUSD/stop").status_code, 200)


class ControlsApiTests(RouteBase):
    def test_api_returns_token_rows_bots_and_accounts(self):
        self.login_ctid()
        self.helper.rows = [collector_row(111), collector_row(111, active=False, symbol="BTCUSD")]
        self.running_bot("ax5m", BN_SIGNAL)
        r = self.get("/admin/api/collectors")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        with self.c.session_transaction(base_url=HOST) as s:
            self.assertEqual(data["csrf"], s["csrf"])
        self.assertTrue(data["bots_ok"])
        by = dict((x["symbol"], x) for x in data["binance"])
        self.assertEqual(by["BTCUSDT"]["used_by"], ["running bot ax5m takes its BTCUSD signal from Binance BTCUSDT"])
        self.assertEqual(by["XAGUSDT"]["used_by"], [])
        self.assertEqual([x["instance"] for x in data["ctrader"]], ["icmarketssc-111-ETHUSD", "icmarketssc-111-BTCUSD"])
        self.assertEqual(sorted(a["account_id"] for a in data["accounts"]), ["111", "222"])
        self.assertEqual(sorted(data["accounts"][0]), ["account_id", "broker", "is_live"])
        self.no_secrets(r.get_data(as_text=True))
        # the token works for a POST
        self.assertEqual(self.c.post("/admin/binance-collectors/XAGUSDT/start", data=dict(csrf=data["csrf"]),
                                     base_url=HOST).status_code, 200)

    def test_api_with_helpers_unavailable(self):
        self.bn.fail = True
        self.helper.fail = True
        data = self.get("/admin/api/collectors").get_json()
        self.assertIsNone(data["binance"])
        self.assertIsNone(data["ctrader"])
        self.assertTrue(data["csrf"])

    def test_page_has_the_controls(self):
        body = self.get("/admin/collectors").get_data(as_text=True)
        for s in ("/admin/api/collectors", "/admin/binance-collectors/new", 'name="csrf"', "confirm_name",
                  "window.confirm", "/admin/collectors/new?account="):
            self.assertIn(s, body)
        self.assertNotIn("innerHTML =", body)
        self.assertNotIn("insertAdjacentHTML", body)


if __name__ == "__main__":
    unittest.main()

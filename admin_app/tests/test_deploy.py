"""Strategy artifacts and deploy: the artifact catalog (legacy and research), parameter overrides, rendering
(accepted by the bot's own loader), the admin pages and the root helper's "deploy" action. Fakes only: no sudo, no
systemctl, no network, temp dirs."""
import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from admin_app import auth, deploy, instances
from admin_app.app import create_app
from admin_app.tests.test_instances import CONFIG_BN, CONFIG_DEFAULT, FakeRun, Result, ctl

HOST = "https://admin.axiomanalytics.info"
PASSWORD = "correct horse battery"
REPO = Path(__file__).resolve().parents[2]
SHIPPED = REPO / "research" / "strategy_catalog"
ARCHIVED = REPO / "research" / "archive" / "strategy_catalog"
GOLDEN = Path(__file__).resolve().parent / "golden"
LEGACY = ["poc_reversion_1h-1m", "poc_reversion_4h-5m", "poc_reversion_4h-15m", "poc_reversion_4h-30m",
          "poc_reversion_4h-1h"]
RESEARCH = ["XAUUSDT-rng60-rev1", "BTCUSDT-rev1-rng60", "ETHUSDT-rev1-rng60"]
dc = deploy.dc()
# The factory strategies are archived (no edge after costs) and no longer offered for deploy. They stay the test data of
# the research-artifact path: the tests run on a temp catalog with the shipped artifacts plus these three.
_CATALOG_TMP = tempfile.TemporaryDirectory()
CATALOG = Path(_CATALOG_TMP.name) / "strategy_catalog"
_SHIPPED_DIR = dc.CATALOG_DIR


def setUpModule():
    shutil.copytree(SHIPPED, CATALOG)
    for name in RESEARCH:
        shutil.copytree(ARCHIVED / name, CATALOG / name)
    dc.CATALOG_DIR = CATALOG


def tearDownModule():
    dc.CATALOG_DIR = _SHIPPED_DIR
    _CATALOG_TMP.cleanup()


DEMO, LIVE = "48664595", "48449283"
ICM = "icmarketssc"
STREAMS = dict([((ICM, DEMO, 41), "XAUUSD"), ((ICM, DEMO, 10026), "BTCUSD"), ((ICM, LIVE, 41), "XAUUSD"),
                ((ICM, LIVE, 114), "BTCUSD")])


def fake_qdb(bn=("BTCUSDT", "ETHUSDT", "XAUUSDT"), ct=((DEMO, "10026"), (LIVE, "114"), (DEMO, "41"))):
    """ct rows: (broker, account, symbol_id) as CT_SQL selects them; an (account, symbol_id) pair is an icmarketssc
    row (the shape of the production accounts 48449283 and 48664595)."""
    calls = []

    def q(sql):
        calls.append(sql)
        assert sql.lstrip().upper().startswith("SELECT")
        if "bn_book_ticker" in sql:
            return [[b] for b in bn]
        assert sql == deploy.CT_SQL and "broker" in sql
        return [list(x) if len(x) == 3 else [ICM] + list(x) for x in ct]
    q.calls = calls
    return q


def write_account(token_dir, account, is_live):
    d = Path(token_dir) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    rec = dict(accessToken="acc-SECRET-1", refreshToken="ref-SECRET-2", expiresIn=2628000,
               obtained_at_epoch=1_795_000_000, account_id=int(account), is_live=is_live, broker="IC Markets",
               trader_login=1)
    (d / f"{account}.json").write_text(json.dumps(rec))


def load_with_bot(toml_text, tmp):
    """The bot's own loader on the rendered text (account file from a temp token dir)."""
    sys.path.insert(0, str(REPO / "ctrader_autotrade"))
    try:
        from autotrade import config
    finally:
        sys.path.pop(0)
    tmp = Path(tmp)
    (tmp / ".env").write_text('clientID="cid"\nclientSecret="csec"\n')
    (tmp / "cfg.toml").write_text(toml_text)
    return config.load(tmp / ".env", tmp / "cfg.toml", overrides=dict(execution=dict(token_dir=str(tmp / "tok"))))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_account(Path(self.tmp.name) / "tok", DEMO, False)

    def test_archived_strategies_are_not_offered(self):
        self.assertEqual([t.id for t in dc.list_templates(SHIPPED)], LEGACY)
        self.assertEqual(_SHIPPED_DIR, SHIPPED)

    def test_shipped_artifacts(self):
        ts = dc.list_templates()
        self.assertEqual([t.id for t in ts if t.origin == "legacy"], LEGACY)
        self.assertEqual(sorted(t.id for t in ts if t.origin == "research"), sorted(RESEARCH))
        by = dict((t.id, t) for t in ts)
        # scaled as the existing configs with two symbols: 1000, 200, 200, 100, 50 trades a day
        self.assertEqual([by[i].risk_scaled(2)["max_trades_day"] for i in LEGACY], [1000, 200, 200, 100, 50])
        self.assertEqual(by["poc_reversion_4h-1h"].risk_scaled(3), dict(max_positions=3, max_trades_day=75))
        self.assertEqual(by["poc_reversion_1h-1m"].sections["strategy"]["limit_ttl_s"], 45)
        for t in ts:
            self.assertTrue(t.grade and t.reason, t.id)
            self.assertEqual((t.deploy_status, t.deploy_purpose), ("DEPLOYABLE", "forward test / discretionary"), t.id)
            self.assertNotIn("NOT DEPLOYABLE", t.grade)
            text = (CATALOG / t.id / "strategy.toml").read_text()
            self.assertIn('deploy_status = "DEPLOYABLE"', text, t.id)          # written in every artifact file
        self.assertEqual(by["poc_reversion_4h-5m"].grade, "no factory verdict")
        self.assertEqual(by["poc_reversion_4h-5m"].reason, "no factory verdict; expected P&L negative per DESIGN.md")
        self.assertEqual(by["XAUUSDT-rng60-rev1"].grade, "no edge after costs")
        self.assertEqual(by["XAUUSDT-rng60-rev1"].info["suggested_symbol"], "XAUUSDT->XAUUSD")
        self.assertEqual(by["XAUUSDT-rng60-rev1"].info["signal_feed"], "binance:XAUUSDT")
        for f in CATALOG.glob("*/strategy.toml"):
            text = f.read_text().lower()
            for word in ("account", "token", "secret", "symbols ="):
                self.assertNotIn(word, text.split("[strategy]")[1], f.name)

    def test_artifact_with_forbidden_keys_is_rejected(self):
        src = (CATALOG / "poc_reversion_4h-5m" / "strategy.toml").read_text()
        d = Path(self.tmp.name) / "cat"
        (d / "poc_reversion_4h-5m").mkdir(parents=True)
        for bad in (src.replace("[risk]\n", "[risk]\nmax_positions = 9\n"),
                    src.replace("[data]", "[data]\nsource = \"kql\"\n#"),
                    src + "\n[execution]\naccount = \"1\"\n",
                    src.replace('name = "poc_reversion_4h-5m"', 'name = "other"'),
                    src.replace('origin = "legacy"', 'origin = "mine"'),
                    src.replace("[strategy]\n", "[strategy]\nnot_a_key = 1\n"),
                    src.replace('timeframe = "5m"', 'timeframe = "5m"\nname = "x"')):
            (d / "poc_reversion_4h-5m" / "strategy.toml").write_text(bad)
            with self.assertRaises(dc.CatalogError):
                dc.get_template("poc_reversion_4h-5m", d)
        self.assertEqual(dc.list_templates(d), [])
        for bad in ("../../etc/passwd", "..", "a/b", ""):
            with self.assertRaises(dc.CatalogError):
                dc.get_template(bad)

    def test_legacy_artifacts_render_byte_identical_to_the_template_renderer(self):
        # golden/<id>.toml: the output of the 5-template renderer (before artifacts) for the same deploy choices
        sigs = dict(BTCUSD=dc.binance_signal("BTCUSDT"), XAUUSD=dc.ctrader_signal(DEMO, 41))
        for tid in LEGACY:
            with self.subTest(t=tid):
                t = dc.get_template(tid)
                self.assertEqual(dc.render(t, "golden-bot", DEMO, ["BTCUSD", "XAUUSD"], sigs),
                                 (GOLDEN / f"{tid}.toml").read_text())
                self.assertEqual(dc.render(t, "golden-bin", DEMO, ["BTCUSD"], dict(BTCUSD=sigs["BTCUSD"])),
                                 (GOLDEN / f"{tid}.bin.toml").read_text())

    def test_research_artifacts_match_the_bot_config_fixtures(self):
        fx = REPO / "ctrader_autotrade" / "tests" / "fixtures"
        for name, fixture in zip(RESEARCH, ("strategy_XAUUSDT-rng60-rev1.toml", "strategy_BTCUSDT-rev1-rng60.toml",
                                            "strategy_ETHUSDT-rev1-rng60.toml")):
            with self.subTest(name=name):
                t = dc.get_template(name)
                want = tomllib.loads((fx / fixture).read_text())
                self.assertEqual(t.sections["strategy"], want["strategy"])
                self.assertEqual(t.sections["kill"], want["kill"])
                risk = dict(want["risk"])
                self.assertEqual(risk.pop("max_trades_day"), t.trades_per_symbol)
                self.assertEqual(t.sections["risk"], risk)
                self.assertEqual(want["instance"]["timeframe"], t.timeframe)
                for k, v in t.sections["data"].items():
                    self.assertEqual(want["data"][k], v, k)

    def test_every_artifact_renders_a_config_the_bot_loader_and_the_helper_accept(self):
        sigs = dict(BTCUSD=dc.binance_signal("BTCUSDT"), XAUUSD=dc.ctrader_signal(DEMO, 41))
        for t in dc.list_templates():
            for case in ("mixed", "binance", "ctrader"):
                with self.subTest(t=t.id, case=case):
                    if case == "binance":
                        syms, s = ["BTCUSD"], dict(BTCUSD=sigs["BTCUSD"])
                    elif case == "ctrader":
                        syms, s = ["XAUUSD"], dict(XAUUSD=sigs["XAUUSD"])
                    else:
                        syms, s = ["BTCUSD", "XAUUSD"], sigs
                    text = dc.render(t, "cat-test", DEMO, syms, s)
                    st = load_with_bot(text, self.tmp.name)
                    self.assertEqual((st.instance_name, st.instance_timeframe, st.symbols), ("cat-test", t.timeframe, syms))
                    self.assertEqual((st.execution_account, st.secrets.account_id), (DEMO, int(DEMO)))
                    self.assertEqual(st.max_positions, len(syms))
                    self.assertEqual(st.max_trades_day, t.trades_per_symbol * len(syms))
                    self.assertEqual(st.data_source, "questdb_binance" if case == "binance" else "questdb")
                    self.assertEqual(st.signal, s)
                    ctl.check_staged(text, "cat-test")
                    self.assertIsNone(deploy.bot_validate(text))

    def test_gap_tables_mirror_the_bots_signal_table(self):
        sys.path.insert(0, str(REPO / "ctrader_autotrade"))
        try:
            from autotrade import roles
        finally:
            sys.path.pop(0)
        from research.strategy_factory import deploy as RD
        from research.strategy_factory import registry as R
        by = dict((h.key, h.name) for h in R.hypotheses("BTCUSDT"))
        bars = dict((d.code, d.lookback) for d in roles.SIGNALS.values() if d.kind == "bars")
        self.assertEqual(RD.BOT_BARS, bars)
        self.assertEqual(sorted(RD.BOT_UNAVAILABLE), sorted(d.code for d in roles.SIGNALS.values()
                                                            if d.kind == "unavailable"))
        for code, name in by.items():
            if code in RD.BOT_BARS or code in RD.BOT_UNAVAILABLE:
                self.assertIn(name, roles.SIGNALS, code)
        self.assertEqual(ctl.STRATEGY_KEYS, frozenset(dc.SECTION_KEYS["strategy"]))

    def test_render_is_deterministic_and_maps_signals_to_the_signal_table(self):
        t = dc.get_template("poc_reversion_4h-5m")
        s = dict(BTCUSD=dc.binance_signal("BTCUSDT"), XAUUSD=dc.ctrader_signal(LIVE, 41))
        a = dc.render(t, "cat-test", DEMO, ["BTCUSD", "XAUUSD"], s)
        self.assertEqual(a, dc.render(t, "cat-test", DEMO, ["BTCUSD", "XAUUSD"], s))
        data = tomllib.loads(a)
        self.assertEqual(data["signal"], dict(BTCUSD=dict(venue="binance", symbol="BTCUSDT"),
                                              XAUUSD=dict(venue="ctrader", account=LIVE, symbol_id=41)))
        self.assertEqual(data["execution"], dict(account=DEMO))
        self.assertEqual((data["state_dir"], data["log_dir"], data["host"]),
                         ("state/cat-test", "logs/cat-test", "demo.ctraderapi.com"))

    def test_streams_local_overlay(self):
        d = Path(self.tmp.name)
        repo = d / "repo.toml"
        repo.write_text('[[stream]]\nbroker = "bb"\naccount = "111"\nsymbol_id = 41\nname = "XAUUSD"\n')
        local = d / "local.toml"
        # a missing overlay is fine
        self.assertEqual(dc.load_streams(repo, local=local), dict([(("bb", "111", 41), "XAUUSD")]))
        self.assertEqual(dc.retired_streams(repo, local=local), set())
        local.write_text('[[stream]]\nbroker = "bb"\naccount = "111"\nsymbol_id = 41\nname = "XAUUSD"\n'
                         'retired = "2026-11-23"\n'
                         '[[stream]]\nbroker = "bb"\naccount = "222"\nsymbol_id = 7\nname = "ETHUSD"\n'
                         '[[stream]]\nbroker = "bb"\naccount = "bad"\nsymbol_id = 8\nname = "NOPE"\n'
                         '[[stream]]\nbroker = "B B"\naccount = "333"\nsymbol_id = 8\nname = "NOPE"\n')
        self.assertEqual(dc.load_streams(repo, local=local),
                         dict([(("bb", "111", 41), "XAUUSD"), (("bb", "222", 7), "ETHUSD")]))
        self.assertEqual(dc.retired_streams(repo, local=local), set([("bb", "111", 41)]))
        # a local entry replaces the repo entry for the same (broker, account, symbol_id)
        local.write_text('[[stream]]\nbroker = "bb"\naccount = "111"\nsymbol_id = 41\nname = "GOLD"\n')
        self.assertEqual(dc.load_streams(repo, local=local), dict([(("bb", "111", 41), "GOLD")]))
        self.assertEqual(dc.retired_streams(repo, local=local), set())
        # ... but not the entry of another broker
        local.write_text('[[stream]]\nbroker = "cc"\naccount = "111"\nsymbol_id = 41\nname = "GOLD"\n')
        self.assertEqual(dc.load_streams(repo, local=local),
                         dict([(("bb", "111", 41), "XAUUSD"), (("cc", "111", 41), "GOLD")]))
        local.write_text("not = [toml")
        self.assertEqual(dc.load_streams(repo, local=local), dict([(("bb", "111", 41), "XAUUSD")]))

    def test_legacy_entries_without_broker_name_nothing_but_keep_their_retired_mark(self):
        d = Path(self.tmp.name)
        repo, local = d / "repo.toml", d / "local.toml"
        repo.write_text("")
        local.write_text('[[stream]]\naccount = "111"\nsymbol_id = 41\nname = "XAUUSD"\n'
                         '[[stream]]\naccount = "111"\nsymbol_id = 114\nname = "BTCUSD"\nretired = "2026-11-23"\n')
        self.assertEqual(dc.load_streams(repo, local=local), dict())
        retired = dc.retired_streams(repo, local=local)
        self.assertEqual(retired, set([(None, "111", 114)]))
        self.assertTrue(dc.is_retired(retired, "anybroker", "111", 114))
        self.assertFalse(dc.is_retired(retired, "anybroker", "111", 41))
        ch = deploy.signal_choices(fake_qdb(ct=(("bb", "111", "41"), ("bb", "111", "114"))),
                                   dc.load_streams(repo, local=local), retired)
        self.assertEqual(ch["ctrader"], [("bb", "111", 41, None)])      # offered unnamed; the retired one not at all

    def test_the_same_symbol_id_names_a_different_symbol_per_broker_and_account(self):
        streams = dict([(("icmarketssc", "48449283", 41), "XAUUSD"), (("acgmarkets", "49208255", 41), "NAS100.pro"),
                        (("pepper", "48449283", 41), "GER40")])
        ch = deploy.signal_choices(fake_qdb(ct=(("icmarketssc", "48449283", "41"), ("acgmarkets", "49208255", "41"),
                                                ("other", "49208255", "77"))), streams, set())
        self.assertEqual(ch["ctrader"], [("icmarketssc", "48449283", 41, "XAUUSD"),
                                         ("acgmarkets", "49208255", 41, "NAS100.pro"),
                                         ("other", "49208255", 77, None)])     # no entry for its broker: no name
        r = deploy.resolve_choice
        self.assertEqual(r("ct:acgmarkets:49208255:41", "US500", "48664595", ch),
                         dict(venue="ctrader", account="49208255", symbol_id=41))
        self.assertEqual(r("same", "XAUUSD", "48449283", ch), dict(venue="ctrader", account="48449283", symbol_id=41))
        with self.assertRaises(dc.CatalogError):
            r("same", "XAUUSD", "49208255", ch)          # 41 on 49208255 is NAS100.pro, never XAUUSD
        # summary names the stream by its own broker's entry
        t = dc.get_template("poc_reversion_4h-5m")
        sm = dc.summary(t, "x-test", dict(account_id="48664595"), ["US500"],
                        dict(US500=dc.ctrader_signal("49208255", 41)), streams, None, dict(US500="acgmarkets"))
        self.assertEqual(sm["signals"], [("US500", "cTrader acgmarkets account 49208255 symbol id 41 (NAS100.pro) "
                                                   "(QuestDB ct_depth)")])

    def test_a_pair_collected_under_two_brokers_is_refused_as_ambiguous(self):
        # the bot's [signal] reads ct_depth by account and symbol id only
        ch = deploy.signal_choices(fake_qdb(ct=(("aa", "111", "5"), ("bb", "111", "5"))),
                                   dict([(("aa", "111", 5), "EURUSD")]), set())
        with self.assertRaises(dc.CatalogError) as cm:
            deploy.resolve_choice("ct:aa:111:5", "EURUSD", "222", ch)
        self.assertIn("several brokers", str(cm.exception))
        with self.assertRaises(dc.CatalogError):
            deploy.resolve_choice("same", "EURUSD", "111", ch)

    def test_an_account_is_offered_only_when_it_has_ct_depth_rows(self):
        # a connected account with a token file (48249112) but no collector and no rows is not a signal source;
        # once its collector writes rows it is offered (unnamed until its entry exists)
        tok = Path(self.tmp.name) / "tok"
        write_account(tok, "48249112", False)
        self.assertIn("48249112", [a["account_id"] for a in deploy.account_rows(str(tok))])
        ch = deploy.signal_choices(fake_qdb(), STREAMS, set())
        self.assertNotIn("48249112", [x[1] for x in ch["ctrader"]])
        ch = deploy.signal_choices(fake_qdb(ct=(("spotware", "48249112", "1"),)), STREAMS, set())
        self.assertEqual(ch["ctrader"], [("spotware", "48249112", 1, None)])
        self.assertEqual(deploy.resolve_choice("ct:spotware:48249112:1", "EURUSD", DEMO, ch),
                         dict(venue="ctrader", account="48249112", symbol_id=1))


class EveryArtifactDeployableTests(unittest.TestCase):
    """All 8 artifacts, end to end and offline: the deploy form's build (render + the bot's loader), the root helper's
    staged-structure check and the bot's own loader ("autotrade check" runs config.load). Execution account: the demo
    48664595; QuestDB choices and accounts are fakes shaped like production (collected cTrader account 48449283 only,
    the demo streams retired in deploy/ctrader_streams.toml)."""
    CASES = dict(
        [(t, dict(syms=[("XAUUSD", "bn:XAUUSDT")])) for t in ("XAUUSDT-rng60-rev1",)]
        + [("BTCUSDT-rev1-rng60", dict(syms=[("BTCUSD", "bn:BTCUSDT")])),
           ("ETHUSDT-rev1-rng60", dict(syms=[("ETHUSD", "bn:ETHUSDT")]))]
        + [(t, dict(syms=[("XAUUSD", f"ct:{ICM}:{LIVE}:41"), ("BTCUSD", f"ct:{ICM}:{LIVE}:114")])) for t in LEGACY])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tok = Path(self.tmp.name) / "tok"
        write_account(tok, DEMO, False)
        write_account(tok, LIVE, True)
        self.accounts = deploy.account_rows(str(tok))
        # the repo's own streams file alone (labels and the retired demo streams); the host overlay
        # /etc/axioma/ctrader_streams.local.toml is live state and is not read here
        self.choices = deploy.signal_choices(fake_qdb(bn=("BTCUSDT", "ETHUSDT", "XAUUSDT", "XAUTUSDT"),
                                                      ct=((DEMO, "41"), (DEMO, "10026"), (LIVE, "41"), (LIVE, "114"))),
                                             dc.load_streams(local=None), dc.retired_streams(local=None))

    def test_the_collected_data_account_is_offered_and_the_retired_demo_streams_are_not(self):
        self.assertEqual(self.choices["ctrader"], [(ICM, LIVE, 41, "XAUUSD"), (ICM, LIVE, 114, "BTCUSD")])
        self.assertEqual(self.choices["binance"], ["BTCUSDT", "ETHUSDT", "XAUTUSDT", "XAUUSDT"])

    def test_all_eight_artifacts_preview_and_pass_the_helper_and_the_bot_loader(self):
        self.assertEqual(sorted(self.CASES), sorted(LEGACY + RESEARCH))
        for i, (tid, case) in enumerate(sorted(self.CASES.items())):
            with self.subTest(t=tid):
                form = dict(strategy=tid, name=f"e2e-{i}", account=DEMO)
                for n, (sym, sig) in enumerate(case["syms"], start=1):
                    form[f"sym{n}"], form[f"sig{n}"] = sym, sig
                res, errors = deploy.build(form, self.accounts, self.choices, set())
                self.assertEqual(errors, [])
                self.assertEqual(res["summary"]["deploy_status"], "DEPLOYABLE")
                self.assertEqual(res["summary"]["account"], DEMO)
                self.assertEqual(res["symbols"], [s for s, _ in case["syms"]])
                data = ctl.check_staged(res["toml"], f"e2e-{i}")             # the root helper's structure check
                self.assertEqual(data["execution"], dict(account=DEMO))
                self.assertEqual(data["data"]["source"], "questdb_binance" if tid in RESEARCH else "questdb")
                st = load_with_bot(res["toml"], self.tmp.name)                # the bot's "autotrade check" loader
                self.assertEqual((st.execution_account, st.symbols), (DEMO, res["symbols"]))
                if tid in RESEARCH:
                    self.assertEqual(st.signal, dict((s, dc.binance_signal(sg[3:])) for s, sg in case["syms"]))
                else:
                    self.assertEqual(st.signal, dict(XAUUSD=dc.ctrader_signal(LIVE, 41),
                                                     BTCUSD=dc.ctrader_signal(LIVE, 114)))

    def test_same_as_execution_account_is_refused_clearly_for_the_retired_demo_streams(self):
        form = dict(strategy="poc_reversion_4h-5m", name="e2e-same", account=DEMO, sym1="XAUUSD", sig1="same")
        res, errors = deploy.build(form, self.accounts, self.choices, set())
        self.assertIsNone(res)
        self.assertIn("choose a collected account's stream", errors[0])


class Tree(unittest.TestCase):
    """ctrader_autotrade dir with ax5m and ax5m-bn, a unit dir, a staging dir, a token dir with a demo and a live
    account, and the repo's unit template."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ct, self.units, self.tok = root / "ct", root / "units", root / "tok"
        self.ct.mkdir()
        self.units.mkdir()
        (self.ct / "staging").mkdir()
        (self.ct / "config.toml").write_text(CONFIG_DEFAULT)
        (self.ct / "config.5m-bn.toml").write_text(CONFIG_BN.replace('timeframe = "5m"',
                                                                     'timeframe = "5m"\nlegacy_labels = ["old-bn"]'))
        (self.units / "ctrader-autotrade-5m-bn.service").write_text(
            "[Service]\nExecStart=/x/autotrade --config {} run\n".format(self.ct / "config.5m-bn.toml"))
        (self.units / "ctrader-autotrade-1m.service").write_text("[Service]\nExecStart=/x/autotrade run\n")
        write_account(self.tok, DEMO, False)
        write_account(self.tok, LIVE, True)
        self.template = REPO / "deploy" / "ctrader-autotrade-template.service"


class NameAndSignalTests(Tree):
    def test_taken_names(self):
        taken = deploy.taken_names(self.ct, self.units)
        for n in ("ax5m", "ax5m-bn", "old-bn", "5m-bn", "1m", "axq-poc4h-v1"):
            self.assertIn(n, taken)

    def test_name_validation_and_uniqueness(self):
        taken = deploy.taken_names(self.ct, self.units)
        self.assertEqual(dc.validate_name("bt-5m-demo", taken), "bt-5m-demo")
        for bad in ("ab", "Ax5m", "-abc", "a_b_c", "a.bc", "../etc", "abc def", "x" * 17, "ax5m-bn", "old-bn",
                    "ax5m", "1m", ""):
            with self.subTest(bad=bad), self.assertRaises(dc.CatalogError):
                dc.validate_name(bad, taken)
        self.assertTrue(ctl.deploy_name_ok("bt-5m-demo"))
        for bad in ("ab", "Ax5m", "a.bc", "x" * 17, "a_b"):
            self.assertFalse(ctl.deploy_name_ok(bad), bad)

    def test_signal_choices_and_mapping(self):
        ch = deploy.signal_choices(fake_qdb(), STREAMS)
        self.assertEqual(ch["binance"], ["BTCUSDT", "ETHUSDT", "XAUUSDT"])
        self.assertEqual(ch["ctrader"], [(ICM, LIVE, 114, "BTCUSD"), (ICM, DEMO, 41, "XAUUSD"),
                                         (ICM, DEMO, 10026, "BTCUSD")])
        r = deploy.resolve_choice
        self.assertEqual(r("bn:ETHUSDT", "ETHUSD", DEMO, ch), dict(venue="binance", symbol="ETHUSDT"))
        self.assertEqual(r("ct:" + ICM + ":" + LIVE + ":114", "BTCUSD", DEMO, ch), dict(venue="ctrader", account=LIVE, symbol_id=114))
        self.assertEqual(r("same", "BTCUSD", DEMO, ch), dict(venue="ctrader", account=DEMO, symbol_id=10026))
        for bad in (("bn:PAXGUSDT", "XAUUSD"), ("ct:" + ICM + ":" + DEMO + ":999", "XAUUSD"), ("same", "ETHUSD"), ("", "BTCUSD"),
                    ("ct:x", "BTCUSD"), ("bn:../x", "BTCUSD"),
                    ("ct:" + LIVE + ":114", "BTCUSD"),                  # the old form value without the broker
                    ("ct:acgmarkets:" + LIVE + ":114", "BTCUSD"),       # collected only under icmarketssc
                    ("ct:IC:" + LIVE + ":114", "BTCUSD")):
            with self.subTest(bad=bad), self.assertRaises(dc.CatalogError):
                r(bad[0], bad[1], DEMO, ch)
        # the execution account LIVE: "same" for XAUUSD is not collected (only 114 BTCUSD is)
        with self.assertRaises(dc.CatalogError):
            r("same", "XAUUSD", LIVE, ch)

    def test_retired_streams_are_never_offered(self):
        # 2026-11-23: the 48664595 collectors stop; their rows stay in QuestDB up to 47 h but are no signal source
        ch = deploy.signal_choices(fake_qdb(), STREAMS, set([(ICM, DEMO, 41), (ICM, DEMO, 10026)]))
        self.assertEqual(ch["ctrader"], [(ICM, LIVE, 114, "BTCUSD")])
        with self.assertRaises(dc.CatalogError):
            deploy.resolve_choice("same", "BTCUSD", DEMO, ch)
        with self.assertRaises(dc.CatalogError):
            deploy.resolve_choice("ct:" + ICM + ":" + DEMO + ":41", "XAUUSD", DEMO, ch)

    def test_the_repo_streams_file_retires_the_demo_streams(self):
        self.assertEqual(dc.retired_streams(local=None), set([(ICM, DEMO, 41), (ICM, DEMO, 10026)]))
        self.assertEqual(dc.load_streams(local=None)[(ICM, LIVE, 41)], "XAUUSD")
        self.assertEqual(dc.load_streams(local=None)[(ICM, DEMO, 41)], "XAUUSD")     # label kept for history
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.toml"
            f.write_text('[[stream]]\nbroker = "bb"\naccount = "1"\nsymbol_id = 2\nname = "XX"\n'
                         'retired = "2026-01-01"\n[[stream]]\nbroker = "bb"\naccount = "3"\nsymbol_id = 4\n'
                         'name = "YY"\n')
            self.assertEqual(dc.retired_streams(f, local=None), set([("bb", "1", 2)]))
            self.assertEqual(dc.retired_streams(Path(d) / "missing.toml", local=None), set())

    def test_every_collected_stream_is_named_from_the_repo_file_and_an_unknown_pair_is_not(self):
        acg = "49208255"
        streams = dc.load_streams(local=None)      # the repo file alone (the live overlay is not read)
        A = "acgmarkets"
        ch = deploy.signal_choices(fake_qdb(ct=((LIVE, "1"), ("21643149", "2"), (A, acg, "141"), (A, acg, "145"),
                                                (A, acg, "146"), (A, acg, "999"))), streams, set())
        self.assertEqual(ch["ctrader"], [(ICM, "21643149", 2, "GBPUSD"), (ICM, LIVE, 1, "EURUSD"),
                                         (A, acg, 141, "NAS100.pro"), (A, acg, 145, "US500.pro"),
                                         (A, acg, 146, "USOIL.pro"), (A, acg, 999, None)])

    def test_questdb_down_gives_no_choices(self):
        def down(sql):
            raise OSError("refused")
        ch = deploy.signal_choices(down, STREAMS)
        self.assertEqual((ch["binance"], ch["ctrader"], ch["error"]), ([], [], "OSError"))

    def test_accounts_show_live_as_not_tradable(self):
        rows = dict((a["account_id"], a) for a in deploy.account_rows(str(self.tok)))
        self.assertTrue(rows[DEMO]["tradable"] and not rows[DEMO]["is_live"])
        self.assertFalse(rows[LIVE]["tradable"])
        self.assertIn("not supported for trading yet", rows[LIVE]["note"])
        self.assertNotIn("SECRET", json.dumps(rows))



class OverrideTests(unittest.TestCase):
    def setUp(self):
        self.t = dc.get_template("XAUUSDT-rng60-rev1")

    def test_parse_keeps_only_real_changes_and_types_them(self):
        raw = {"strategy.entry_z": "1", "strategy.hold_bars": "15", "strategy.stop_k": "5", "strategy.journal": "none",
               "strategy.filter": "momentum_15m", "risk.reject_breaker": "4, 12", "kill.enabled": "FALSE",
               "risk.daily_loss_pct": "1.5", "strategy.size": "  "}
        ov, errors = dc.parse_overrides(self.t, raw)
        self.assertEqual(errors, [])
        # entry_z 1 == the artifact's 1.0 and hold_bars 15 are unchanged; a blank field keeps the artifact value
        self.assertEqual(ov, {("strategy", "stop_k"): 5.0, ("strategy", "journal"): [],
                              ("strategy", "filter"): "momentum_15m", ("risk", "reject_breaker"): [4, 12],
                              ("kill", "enabled"): False, ("risk", "daily_loss_pct"): 1.5})
        self.assertIsInstance(ov[("strategy", "stop_k")], float)

    def test_parse_type_errors(self):
        raw = {"strategy.hold_bars": "1.5", "strategy.entry_z": "abc", "strategy.rollover_same_side": "yes",
               "risk.reject_breaker": "3;10", "strategy.stop_k": "nan", "risk.max_orders_min": "9" * 30,
               "strategy.direction": 'x"y', "strategy.nope": "1", "data.grace_s": "1"}
        ov, errors = dc.parse_overrides(self.t, raw)
        self.assertEqual(ov, dict())
        self.assertEqual(len(errors), len(raw))
        self.assertTrue(any("strategy.hold_bars: must be a whole number" in e for e in errors), errors)
        self.assertTrue(any("not an overridable key" in e and "data.grace_s" in e for e in errors), errors)

    def test_render_overrides_replace_in_place_append_new_keys_and_record_a_header(self):
        ov = {("strategy", "entry_z"): 2.0, ("strategy", "filter"): "momentum_15m", ("risk", "stale_s"): 45}
        sigs = dict(XAUUSD=dc.binance_signal("XAUUSDT"))
        base = dc.render(self.t, "xau-test", DEMO, ["XAUUSD"], sigs)
        text = dc.render(self.t, "xau-test", DEMO, ["XAUUSD"], sigs, overrides=ov)
        data = tomllib.loads(text)
        self.assertEqual((data["strategy"]["entry_z"], data["strategy"]["filter"], data["risk"]["stale_s"]),
                         (2.0, "momentum_15m", 45))
        self.assertEqual(list(data["strategy"])[-1], "filter")           # appended
        head = text.split("symbols =")[0]
        self.assertIn("catalog template XAUUSDT-rng60-rev1", head)
        self.assertIn("research verdict no edge after costs", head)
        self.assertIn("#   strategy.entry_z: 1.0 -> 2.0", head)
        self.assertIn("#   strategy.filter: (not set) -> \"momentum_15m\"", head)
        self.assertIn("#   risk.stale_s: 30 -> 45", head)
        self.assertNotIn("overrides", base)
        # nothing but the three keys and the header differs
        self.assertEqual(tomllib.loads(base)["strategy"]["direction"], data["strategy"]["direction"])

    def test_param_rows_mark_the_changes(self):
        rows = dict((r[0], r[1:]) for r in dc.param_rows(self.t, {("strategy", "stop_k"): 5.0,
                                                                  ("strategy", "filter"): "momentum_15m"}))
        self.assertEqual(rows["strategy.stop_k"], ("4.0", "5.0", True))
        self.assertEqual(rows["strategy.filter"], ("(not set: bot default)", "momentum_15m", True))
        self.assertEqual(rows["strategy.entry_z"], ("1.0", "1.0", False))
        self.assertEqual(rows["strategy.journal"][0], "depth_imbalance_1pct")


def rendered(name="bt-5m-demo", account=DEMO):
    t = dc.get_template("poc_reversion_4h-5m")
    return dc.render(t, name, account, ["BTCUSD"], dict(BTCUSD=dc.binance_signal("BTCUSDT")))


class HelperDeployTests(Tree):
    def ctl_do(self, argv, run):
        c = ctl.Ctl(self.ct, self.units, Path(self.tmp.name) / "archive", run=run, now=lambda: 1_795_000_000.0,
                    template=self.template)
        return c.do(ctl.parse_args(argv))

    def stage(self, name="bt-5m-demo", text=None):
        (self.ct / "staging" / f"{name}.toml").write_text(text if text is not None else rendered(name))

    def ok_run(self, probe=0, check=0):
        return FakeRun(bot=dict(check=Result(check), probe=Result(probe)))

    def test_deploy_installs_config_and_unit_then_probes_and_starts(self):
        self.stage()
        run = self.ok_run()
        code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
        self.assertEqual(code, 0, out)
        self.assertIn("deployed bt-5m-demo", out)
        cfg = self.ct / "config.bt-5m-demo.toml"
        self.assertEqual(cfg.read_text(), rendered())
        unit = (self.units / "ctrader-autotrade-bt-5m-demo.service").read_text()
        self.assertNotIn("@NAME@", unit)
        self.assertNotIn("@CT_DIR@", unit)
        self.assertIn(f"ExecStart={self.ct}/.venv/bin/autotrade --config {cfg} run --mode demo --exec taker", unit)
        self.assertIn(f"ReadWritePaths=-{self.ct}/state/bt-5m-demo -{self.ct}/logs/bt-5m-demo", unit)
        bot = run.bot_calls()
        self.assertEqual([c[3:] for c in bot], [["check"], ["probe", "--require-symbols"]])
        self.assertTrue(bot[0][2].endswith(".deploy-bt-5m-demo.toml"))     # the root-owned copy, not the staged file
        self.assertEqual(bot[1][2], str(cfg))
        self.assertEqual([c[1:] for c in run.calls if c[0] == ctl.SYSTEMCTL],
                         [["daemon-reload"], ["enable", "--now", "ctrader-autotrade-bt-5m-demo.service"]])
        self.assertFalse((self.ct / "staging" / "bt-5m-demo.toml").exists())
        self.assertFalse(list(self.ct.glob(".deploy-*")))
        # the new instance is discovered with its unit (it then appears on /admin/instances)
        inst = ctl.discover(self.ct, self.units)["bt-5m-demo"]
        self.assertEqual((inst.unit, inst.meta["account"]), ("ctrader-autotrade-bt-5m-demo.service", DEMO))

    def test_probe_failure_rolls_back(self):
        self.stage()
        for probe in (1, 2, 3):
            with self.subTest(probe=probe):
                run = self.ok_run(probe=probe)
                code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
                self.assertEqual(code, 1)
                self.assertIn("failed: probe", out)
                self.assertIn("rolled back", out)
                self.assertFalse((self.ct / "config.bt-5m-demo.toml").exists())
                self.assertFalse((self.units / "ctrader-autotrade-bt-5m-demo.service").exists())
                self.assertEqual([c[1] for c in run.calls if c[0] == ctl.SYSTEMCTL], ["daemon-reload", "daemon-reload"])
                self.assertTrue((self.ct / "staging" / "bt-5m-demo.toml").exists())

    def test_invalid_staged_config_installs_nothing(self):
        self.stage()
        run = FakeRun(bot=dict(check=Result(1)))
        code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
        self.assertEqual(code, 1)
        self.assertIn("does not validate", out)
        self.assertFalse((self.ct / "config.bt-5m-demo.toml").exists())
        self.assertFalse(list(self.units.glob("*bt-5m-demo*")))
        self.assertFalse([c for c in run.calls if c[0] == ctl.SYSTEMCTL])
        self.assertEqual([c[3] for c in run.bot_calls()], ["check"])


    def test_existing_name_config_unit_or_data_is_refused(self):
        cases = [("ax5m-bn", None), ("bt-5m-demo", "config"), ("bt-5m-demo", "unit"), ("bt-5m-demo", "state")]
        for name, pre in cases:
            with self.subTest(name=name, pre=pre):
                self.stage(name)
                made = None
                if pre == "config":
                    made = self.ct / f"config.{name}.toml"
                    made.write_text("# other\n")
                elif pre == "unit":
                    made = self.units / f"ctrader-autotrade-{name}.service"
                    made.write_text("[Service]\n")
                elif pre == "state":
                    made = self.ct / "state" / name
                    made.mkdir(parents=True)
                run = self.ok_run()
                code, out = self.ctl_do(["deploy", name], run)
                self.assertEqual(code, 1)
                self.assertIn("already exists", out)
                self.assertEqual(run.calls, [])
                if pre == "state":
                    made.rmdir()
                elif made is not None:
                    made.unlink()

    def test_nothing_staged_or_symlink_or_bad_structure_is_refused(self):
        run = self.ok_run()
        code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
        self.assertEqual((code, run.calls), (1, []))
        self.assertIn("nothing staged", out)
        target = Path(self.tmp.name) / "elsewhere.toml"
        target.write_text(rendered())
        os.symlink(target, self.ct / "staging" / "bt-5m-demo.toml")
        code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
        self.assertEqual((code, run.calls), (1, []))
        (self.ct / "staging" / "bt-5m-demo.toml").unlink()
        good = rendered()
        bad_texts = [
            good.replace('state_dir = "state/bt-5m-demo"', 'state_dir = "/etc"'),
            good.replace('host = "demo.ctraderapi.com"', 'host = "live.ctraderapi.com"'),
            good.replace("[data]\n", '[data]\nenv_file = "/root/other.env"\n'),
            good.replace('qdb_url = "http://127.0.0.1:9000"', 'qdb_url = "http://10.0.0.1:9000"'),
            good.replace('name = "bt-5m-demo"', 'name = "ax5m"'),
            good.replace('[execution]\naccount = "48664595"', '[execution]\naccount = "48664595"\ntoken_dir = "/tmp"'),
            good + '\n[aliases]\nBTCUSD = ["X"]\n',
            good.replace("[instance]\n", "[instance]\nclaim_unlabelled = true\n"),
            "not toml [",
        ]
        for text in bad_texts:
            with self.subTest(text=text[:40]):
                self.stage(text=text)
                code, out = self.ctl_do(["deploy", "bt-5m-demo"], run)
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith("refused"), out)
                self.assertEqual(run.calls, [])

    def test_deploy_never_accepts_a_path(self):
        import contextlib
        import io
        for bad in ("../x", "/etc/passwd", "staging/x", "x.toml"):
            with self.subTest(bad=bad):
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        args = ctl.parse_args(["deploy", bad])
                except SystemExit:
                    continue
                run = self.ok_run()
                code, out = ctl.Ctl(self.ct, self.units, run=run, template=self.template).do(args)
                self.assertEqual((code, run.calls), (1, []))
        for argv in (["deploy", "bt-5m-demo", "--config", "/tmp/x"], ["deploy", "bt-5m-demo", "/tmp/x.toml"]):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                ctl.parse_args(argv)



class RouteTests(Tree):
    def setUp(self):
        super().setUp()
        users = Path(self.tmp.name) / "users.json"
        users.write_text(json.dumps(dict(admin=auth.make_record(PASSWORD))))
        self.helper = FakeRun()
        self.qdb = fake_qdb()
        self.app = create_app(dict(secret_key="test-key", token_dir=str(self.tok), users_path=str(users),
                                   creds_path="/nonexistent", status_secret="x", instances_ct_dir=self.ct,
                                   instances_unit_dir=self.units, systemctl_run=FakeRun(), helper_run=self.helper,
                                   qdb_query=self.qdb, streams=STREAMS))
        self.c = self.app.test_client()

    def login(self):
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def csrf(self):
        r = self.c.get("/admin/deploy?strategy=poc_reversion_4h-5m", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        return re.search(r'name="csrf" value="([^"]+)"', r.get_data(as_text=True)).group(1)

    def form(self, **kw):
        f = dict(strategy="poc_reversion_4h-5m", name="bt-5m-demo", account=DEMO, sym1="BTCUSD", sig1="bn:BTCUSDT",
                 sym2="XAUUSD", sig2="same")
        f.update(kw)
        return f

    def preview(self, csrf, **kw):
        return self.c.post("/admin/deploy/preview", data=dict(self.form(**kw), csrf=csrf), base_url=HOST)

    def token_of(self, r):
        return re.search(r'name="token" value="([^"]+)"', r.get_data(as_text=True)).group(1)

    def test_login_required_everywhere(self):
        for url in ("/admin/catalog", "/admin/deploy?strategy=poc_reversion_4h-5m"):
            r = self.c.get(url, base_url=HOST)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        for url in ("/admin/deploy/preview", "/admin/deploy/confirm"):
            r = self.c.post(url, data=dict(self.form(), csrf="x", token="y"), base_url=HOST)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        self.assertEqual(self.helper.calls, [])

    def test_catalog_and_form(self):
        self.login()
        page = self.c.get("/admin/catalog", base_url=HOST).get_data(as_text=True)
        for tid in ("poc_reversion_4h-5m", "poc_reversion_4h-15m", "poc_reversion_4h-30m", "poc_reversion_4h-1h",
                    "poc_reversion_1h-1m"):
            self.assertIn(f"/admin/deploy?strategy={tid}", page)
        page = self.c.get("/admin/deploy?strategy=poc_reversion_4h-5m", base_url=HOST).get_data(as_text=True)
        self.assertIn('value="bn:BTCUSDT"', page)
        self.assertIn('value="ct:' + ICM + ':' + DEMO + ':10026"', page)
        self.assertRegex(page, r'value="' + LIVE + r'" disabled')
        self.assertIn("not supported for trading yet", page)
        self.assertNotIn("SECRET", page)
        self.assertEqual(self.c.get("/admin/deploy?strategy=nope", base_url=HOST).status_code, 404)
        # GET never acts
        self.assertEqual(self.c.get("/admin/deploy/confirm", base_url=HOST).status_code, 405)
        self.assertEqual(self.c.get("/admin/deploy/preview", base_url=HOST).status_code, 405)

    def test_legacy_form_points_at_the_collected_data_account_and_hides_same(self):
        # production shape: only the data account 48449283 has collected cTrader streams (the demo's are retired)
        users = Path(self.tmp.name) / "users2.json"
        users.write_text((Path(self.tmp.name) / "users.json").read_text())
        app = create_app(dict(secret_key="test-key", token_dir=str(self.tok), users_path=str(users),
                              creds_path="/nonexistent", status_secret="x", instances_ct_dir=self.ct,
                              instances_unit_dir=self.units, systemctl_run=FakeRun(), helper_run=self.helper,
                              qdb_query=fake_qdb(ct=((LIVE, "41"), (LIVE, "114"))), streams=STREAMS))
        c = app.test_client()
        c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        page = c.get("/admin/deploy?strategy=poc_reversion_4h-5m", base_url=HOST).get_data(as_text=True)
        self.assertIn('value="ct:' + ICM + ':' + LIVE + ':41"', page)
        self.assertIn('value="ct:' + ICM + ':' + LIVE + ':114"', page)
        self.assertNotIn(DEMO + " symbol id", page)
        self.assertNotIn('value="same"', page)                        # no collected stream on the demo account
        self.assertIn("The collected cTrader account is\n" + LIVE + " (icmarketssc)", page)
        self.assertIn("Deploy status:", page)

    def test_preview_needs_csrf_and_renders_the_exact_toml(self):
        self.login()
        self.assertEqual(self.preview("wrong").status_code, 403)
        r = self.preview(self.csrf())
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("demo.ctraderapi.com:5035", page)
        self.assertIn("Binance BTCUSDT", page)
        self.assertIn("cTrader icmarketssc account " + DEMO + " symbol id 41 (XAUUSD), the execution account", page)
        self.assertIn("XAUUSD = { venue = &#34;ctrader&#34;, account = &#34;" + DEMO + "&#34;, symbol_id = 41 }", page)
        self.assertEqual(self.helper.calls, [])
        self.assertFalse(list((self.ct / "staging").iterdir()))       # preview stages nothing

    def test_preview_errors_are_listed(self):
        self.login()
        csrf = self.csrf()
        r = self.preview(csrf, name="ax5m-bn", sig2="bn:PAXGUSDT", sym3="eth/usd", sig3="bn:ETHUSDT")
        self.assertEqual(r.status_code, 400)
        page = r.get_data(as_text=True)
        self.assertIn("already used", page)
        self.assertIn("PAXGUSDT has no collected data", page)
        self.assertIn("cTrader symbol names", page)
        r = self.preview(csrf, account=LIVE, sig2="ct:" + ICM + ":" + DEMO + ":41")
        self.assertEqual(r.status_code, 400)
        self.assertIn("LIVE account: not supported for trading yet", r.get_data(as_text=True))


    def test_confirm_without_a_preview_token_is_refused(self):
        self.login()
        csrf = self.csrf()
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token="made-up"), base_url=HOST)
        self.assertEqual(r.status_code, 400)
        self.assertIn("preview the config first", r.get_data(as_text=True))
        tok = self.token_of(self.preview(csrf))
        self.assertEqual(self.c.post("/admin/deploy/confirm", data=dict(csrf="bad", token=tok),
                                     base_url=HOST).status_code, 403)
        self.assertEqual(self.helper.calls, [])
        self.assertFalse(list((self.ct / "staging").iterdir()))

    def test_confirm_stages_the_previewed_toml_and_calls_the_helper_once(self):
        self.login()
        csrf = self.csrf()
        r = self.preview(csrf)
        tok = self.token_of(r)
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok), base_url=HOST)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        staged = self.ct / "staging" / "bt-5m-demo.toml"
        t = dc.get_template("poc_reversion_4h-5m")
        want = dc.render(t, "bt-5m-demo", DEMO, ["BTCUSD", "XAUUSD"],
                         dict(BTCUSD=dc.binance_signal("BTCUSDT"), XAUUSD=dc.ctrader_signal(DEMO, 41)))
        self.assertEqual(staged.read_text(), want)
        self.assertEqual(oct(staged.stat().st_mode & 0o777), "0o640")
        self.assertEqual(self.helper.calls, [[instances.SUDO, "-n", instances.HELPER, "deploy", "bt-5m-demo"]])
        self.assertEqual(self.helper.kwargs[0]["timeout"], deploy.DEPLOY_TIMEOUT_S)
        self.assertFalse(self.helper.kwargs[0].get("shell"))
        ctl.check_staged(staged.read_text(), "bt-5m-demo")
        # single use
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok), base_url=HOST)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(self.helper.calls), 1)

    def test_confirm_refuses_when_the_choices_changed_since_the_preview(self):
        self.login()
        csrf = self.csrf()
        tok = self.token_of(self.preview(csrf))
        (self.ct / "config.bt.toml").write_text(CONFIG_BN.replace('name = "ax5m-bn"', 'name = "bt-5m-demo"'))
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok), base_url=HOST)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.helper.calls, [])

    def test_live_needs_the_typed_account_and_word_when_live_is_supported(self):
        # live is NOT supported by the bot today: the gate is tested with the flag switched on
        old = dc.LIVE_TRADING_SUPPORTED
        dc.LIVE_TRADING_SUPPORTED = True
        self.addCleanup(setattr, dc, "LIVE_TRADING_SUPPORTED", old)
        self.login()
        csrf = self.csrf()
        form = dict(account=LIVE, sym1="BTCUSD", sig1="same", sym2="", sig2="")
        r = self.preview(csrf, **form)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        self.assertIn('name="typed_account"', r.get_data(as_text=True))
        for typed in (dict(), dict(typed_account=LIVE), dict(typed_account=LIVE, typed_word="live"),
                      dict(typed_account=DEMO, typed_word="LIVE")):
            with self.subTest(typed=typed):
                tok = self.token_of(self.preview(csrf, **form))
                r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok, **typed), base_url=HOST)
                self.assertEqual(r.status_code, 400)
                self.assertIn("type the account number and the word LIVE", r.get_data(as_text=True))
        self.assertEqual(self.helper.calls, [])
        tok = self.token_of(self.preview(csrf, **form))
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok, typed_account=LIVE, typed_word="LIVE"),
                        base_url=HOST)
        self.assertEqual(len(self.helper.calls), 1)

    def test_live_is_refused_entirely_while_unsupported(self):
        self.assertFalse(dc.LIVE_TRADING_SUPPORTED)
        self.login()
        csrf = self.csrf()
        r = self.preview(csrf, account=LIVE, sym1="BTCUSD", sig1="same", sym2="", sig2="")
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('name="token"', r.get_data(as_text=True))
        self.assertEqual(self.helper.calls, [])


    # ---- artifacts: list, grade, overrides ----
    def test_catalog_lists_legacy_and_research_artifacts_with_grade_and_gaps(self):
        self.login()
        page = self.c.get("/admin/catalog", base_url=HOST).get_data(as_text=True)
        for tid in LEGACY + RESEARCH:
            self.assertIn(f"/admin/deploy?strategy={tid}", page)
        self.assertEqual(page.count("<button>Deploy...</button>"), 8)       # nothing is blocked
        self.assertEqual(page.count("DEPLOYABLE</b>"), 8)                      # deploy status, green, every artifact
        self.assertEqual(page.count("background:#1a7f37"), 8)
        self.assertNotIn("NOT DEPLOYABLE", page)
        self.assertNotIn("background:#b00", page)
        self.assertIn("no edge after costs", page)                              # the research verdict, neutral
        self.assertIn("no factory verdict; expected P&amp;L negative per DESIGN.md", page)
        self.assertIn('href="/admin/research/XAUUSDT-rng60-rev1"', page)
        self.assertIn("journal C11 depth_imbalance_1pct: journal only", page)  # a gap, informational
        self.assertIn("legacy", page)
        self.assertIn("research", page)

    def test_form_prefills_every_override_with_the_artifacts_value(self):
        self.login()
        page = self.c.get("/admin/deploy?strategy=XAUUSDT-rng60-rev1", base_url=HOST).get_data(as_text=True)
        self.assertIn('name="ov_strategy_entry_z" value="1.0"', page)
        self.assertIn('name="ov_strategy_hold_bars" value="15"', page)
        self.assertIn('name="ov_strategy_direction" value="range_reversal_60m"', page)
        self.assertIn('name="ov_strategy_journal" value="depth_imbalance_1pct"', page)
        self.assertIn('name="ov_strategy_filter" value=""', page)            # not set in the artifact
        self.assertIn('name="ov_risk_reject_breaker" value="3, 10"', page)
        self.assertIn('name="ov_kill_enabled" value="true"', page)
        self.assertIn("Deploy status:", page)
        self.assertIn("Research verdict:", page)
        self.assertNotIn("NOT DEPLOYABLE", page)
        self.assertIn("does not block the deploy", page)
        self.assertIn("Suggested for this artifact: XAUUSDT-&gt;XAUUSD", page)
        legacy = self.c.get("/admin/deploy?strategy=poc_reversion_4h-5m", base_url=HOST).get_data(as_text=True)
        self.assertIn('name="ov_strategy_entry_z" value="1.0"', legacy)
        self.assertIn('name="ov_strategy_hold_bars" value=""', legacy)

    def xau(self, **kw):
        f = dict(strategy="XAUUSDT-rng60-rev1", name="xau-rng", account=DEMO, sym1="XAUUSD", sig1="bn:XAUUSDT",
                 sym2="", sig2="")
        f.update(kw)
        return f

    def test_a_no_edge_research_artifact_deploys_with_its_own_parameters(self):
        self.login()
        csrf = self.csrf()
        r = self.preview(csrf, **self.xau())
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        page = r.get_data(as_text=True)
        self.assertIn("0 changed from the artifact", page)
        self.assertIn("<th>Deploy status</th>", page)
        self.assertIn("<th>Research verdict</th>", page)
        self.assertNotIn("NOT DEPLOYABLE", page)
        tok = self.token_of(r)
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok), base_url=HOST)
        self.assertEqual(r.status_code, 200)
        staged = (self.ct / "staging" / "xau-rng.toml").read_text()
        want = dc.render(dc.get_template("XAUUSDT-rng60-rev1"), "xau-rng", DEMO, ["XAUUSD"],
                         dict(XAUUSD=dc.binance_signal("XAUUSDT")))
        self.assertEqual(staged, want)
        st = load_with_bot(staged, self.tmp.name)
        self.assertEqual((st.direction, st.confirm, st.confirm_mode, st.hold_bars, st.zwindow_bars, st.stop_sigma,
                          st.size_signal, st.journal_signals, st.entry_z),
                         ("range_reversal_60m", "reversal_1m", "sign", 15, 60, "parkinson", "off",
                          ["depth_imbalance_1pct"], 1.0))
        self.assertEqual(len(self.helper.calls), 1)

    def test_overrides_show_in_the_preview_diff_and_reach_the_staged_config(self):
        self.login()
        csrf = self.csrf()
        ov = dict(ov_strategy_entry_z="1.5", ov_strategy_hold_bars="10", ov_strategy_filter="momentum_15m",
                  ov_strategy_stop_k="4.0", ov_risk_reject_breaker="4, 12", ov_strategy_journal="reversal_1m")
        r = self.preview(csrf, **self.xau(**ov))
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        page = r.get_data(as_text=True)
        self.assertIn("5 changed from the artifact", page)
        self.assertRegex(page, r'<tr style="background:#fff3b0"><td>strategy.entry_z</td><td>1.0</td><td><b>1.5</b></td></tr>')
        self.assertRegex(page, r'background:#fff3b0"><td>strategy.hold_bars</td><td>15</td><td><b>10</b>')
        self.assertRegex(page, r'background:#fff3b0"><td>strategy.filter</td><td>\(not set: bot default\)</td><td><b>momentum_15m</b>')
        self.assertRegex(page, r'<tr><td>strategy.stop_k</td><td>4.0</td><td>4.0</td></tr>')   # unchanged: not marked
        self.assertIn("Parameter overrides (artifact value -&gt; deployed value)", page)
        tok = self.token_of(r)
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok), base_url=HOST)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        staged = (self.ct / "staging" / "xau-rng.toml").read_text()
        data = tomllib.loads(staged)
        self.assertEqual((data["strategy"]["entry_z"], data["strategy"]["hold_bars"], data["strategy"]["filter"],
                          data["strategy"]["journal"], data["risk"]["reject_breaker"]),
                         (1.5, 10, "momentum_15m", ["reversal_1m"], [4, 12]))
        self.assertIn("#   strategy.entry_z: 1.0 -> 1.5", staged)
        st = load_with_bot(staged, self.tmp.name)
        self.assertEqual((st.entry_z, st.hold_bars, st.filter_signal, st.reject_breaker_count), (1.5, 10, "momentum_15m", 4))
        ctl.check_staged(staged, "xau-rng")

    def test_override_errors_are_listed_and_nothing_is_staged(self):
        self.login()
        csrf = self.csrf()
        cases = [dict(ov_strategy_entry_z="abc"), dict(ov_strategy_hold_bars="1.5"),
                 dict(ov_strategy_hold_bars="5000"),                       # the bot's loader: 1..1440
                 dict(ov_strategy_zwindow_bars="3"),
                 dict(ov_strategy_direction="no_such_signal"),
                 dict(ov_strategy_direction="poc_reversion_60m"),         # journal-only: cannot drive a role
                 dict(ov_strategy_confirm_mode="maybe"),
                 dict(ov_strategy_stop_sigma="garch"),
                 dict(ov_risk_reject_breaker="3;10")]
        wants = ["must be a number", "must be a whole number", "hold_bars must be an integer 1..1440",
                 "zwindow_bars must be an integer 8..1440", "is not a signal key", "cannot drive a role",
                 "confirm_mode must be", "stop_sigma must be", "must be whole numbers"]
        for ov, want in zip(cases, wants):
            with self.subTest(ov=ov):
                r = self.preview(csrf, **self.xau(**ov))
                self.assertEqual(r.status_code, 400)
                page = r.get_data(as_text=True)
                self.assertIn(want, page)
                self.assertNotIn('name="token"', page)
                k = next(iter(ov))
                self.assertIn(f'name="{k}" value="{ov[k].replace(chr(34), "&#34;")}"', page)   # the input is kept
        self.assertEqual(self.helper.calls, [])
        self.assertFalse(list((self.ct / "staging").iterdir()))

    def test_an_artifact_role_the_bot_cannot_run_is_refused_by_the_loader_not_by_the_grade(self):
        # an artifact whose direction is a journal-only signal: the preview shows the bot's error
        cat = Path(self.tmp.name) / "cat"
        shutil.copytree(CATALOG / "XAUUSDT-rng60-rev1", cat / "XAUUSDT-rng60-rev1")
        f = cat / "XAUUSDT-rng60-rev1" / "strategy.toml"
        f.write_text(f.read_text().replace('direction = "range_reversal_60m"', 'direction = "taker_flow_1m"'))
        res, errors = deploy.build(self.xau(), deploy.account_rows(str(self.tok)),
                                   deploy.signal_choices(self.qdb, STREAMS), deploy.taken_names(self.ct, self.units),
                                   str(cat), STREAMS)
        self.assertIsNone(res)
        self.assertEqual(len(errors), 1)
        self.assertIn("cannot drive a role", errors[0])

    def test_confirm_rebuilds_the_overrides_from_the_preview_not_from_the_confirm_post(self):
        self.login()
        csrf = self.csrf()
        tok = self.token_of(self.preview(csrf, **self.xau(ov_strategy_entry_z="2.0")))
        r = self.c.post("/admin/deploy/confirm", data=dict(csrf=csrf, token=tok, ov_strategy_entry_z="9.0",
                                                           name="other-name"), base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(tomllib.loads((self.ct / "staging" / "xau-rng.toml").read_text())["strategy"]["entry_z"], 2.0)
        self.assertFalse((self.ct / "staging" / "other-name.toml").exists())

    def test_helper_refuses_unknown_strategy_keys(self):
        good = dc.render(dc.get_template("XAUUSDT-rng60-rev1"), "bt-5m-demo", DEMO, ["XAUUSD"],
                         dict(XAUUSD=dc.binance_signal("XAUUSDT")))
        ctl.check_staged(good, "bt-5m-demo")
        with self.assertRaises(ctl.Refused):
            ctl.check_staged(good.replace("[strategy]\n", "[strategy]\nshadow = \"x\"\n"), "bt-5m-demo")

    def test_questdb_is_only_read(self):
        self.login()
        self.preview(self.csrf())
        self.assertTrue(self.qdb.calls)
        self.assertTrue(all(q.startswith("SELECT DISTINCT") for q in self.qdb.calls))


if __name__ == "__main__":
    unittest.main()

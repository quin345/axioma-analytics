"""The collector root helper (ctrader_collector/ops/collector_ctl.py). Temp dirs and a fake systemctl only:
nothing here touches /etc, systemd or sudoers."""
import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "ops" / "collector_ctl.py"
spec = importlib.util.spec_from_file_location("collector_ctl", SRC)
ctl = importlib.util.module_from_spec(spec)
sys.modules["collector_ctl"] = ctl
spec.loader.exec_module(ctl)

CLIENT_ID, CLIENT_SECRET = "cid_AAA-111", "sec_ZZZ-999"
ACCOUNT = "48449283"


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class FakeSystemctl:
    """subprocess.run stand-in. `states`: unit -> dict of show properties; enable --now makes a unit active
    unless `after_enable` says otherwise."""

    def __init__(self):
        self.states, self.calls = dict(), []
        self.after_enable = dict()       # unit -> dict of properties applied by enable --now
        self.fail = set()                # verbs that exit 1

    def __call__(self, argv, **kw):
        assert argv[0] == ctl.SYSTEMCTL and kw.get("shell") is None
        self.calls.append(list(argv[1:]))
        verb = argv[1]
        if verb in self.fail:
            return Result(1)
        if verb == "show":
            st = dict(ActiveState="inactive", SubState="dead", UnitFileState="disabled", NRestarts="0")
            st.update(self.states.get(argv[2], dict()))
            return Result(0, "".join(f"{k}={v}\n" for k, v in st.items()))
        unit = argv[-1]
        if verb == "enable":
            self.states[unit] = dict(ActiveState="active", SubState="running", UnitFileState="enabled",
                                     NRestarts="0")
            self.states[unit].update(self.after_enable.get(unit, dict()))
        elif verb == "disable":
            self.states[unit] = dict(ActiveState="inactive", SubState="dead", UnitFileState="disabled",
                                     NRestarts="0")
        return Result(0)

    def verbs(self, verb):
        return [c for c in self.calls if c[0] == verb]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.env_dir, self.tokens, self.archive = t / "env", t / "tokens", t / "archive"
        self.env_dir.mkdir()
        self.tokens.mkdir()
        self.app_env, self.local, self.repo_streams = t / "app.env", t / "local.toml", t / "repo.toml"
        self.refs = (t / "run_all.sh", t / "cron")
        self.app_env.write_text(f"ctrader_client_id={CLIENT_ID}\nctrader_client_secret={CLIENT_SECRET}\n")
        self.repo_streams.write_text('[[stream]]\naccount = "48449283"\nsymbol_id = 41\nname = "XAUUSD"\n')
        self.refs[0].write_text("for b in icmarketssc-48449283; do echo $b-XAUUSD.env; done\n")
        self.token_file(ACCOUNT, False)
        self.run = FakeSystemctl()
        self.clock_t = [0.0]
        self.log = t / "ctl.log"

    def token_file(self, account, is_live, **extra):
        rec = dict(accessToken="TOKEN-SECRET-1", refreshToken="REFRESH-SECRET-1", account_id=int(account),
                   is_live=is_live)
        rec.update(extra)
        (self.tokens / f"{account}.json").write_text(json.dumps(rec))

    def make(self, **kw):
        def sleep(s):
            self.clock_t[0] += s
        args = dict(env_dir=self.env_dir, app_env=self.app_env, token_accounts=self.tokens,
                    streams_local=self.local, streams_repo=self.repo_streams, archive_root=self.archive,
                    backfill_refs=self.refs, run=self.run, now=lambda: 1795000000.0,
                    clock=lambda: self.clock_t[0], sleep=sleep, group=None)
        args.update(kw)
        return ctl.Ctl(**args)

    def do(self, *argv, **kw):
        return self.make(**kw).do(ctl.parse_args(list(argv)))

    def write_env(self, instance, account=ACCOUNT, host="demo", broker="icmarketssc", symbol="BTCUSD"):
        p = self.env_dir / f"{instance}.env"
        p.write_text(f"# x\nctrader_client_id=a\nctrader_client_secret=b\nctidTraderAccountId={account}\n"
                     f"CTRADER_HOST={host}\nbroker={broker}\nsymbols={symbol}\nSINK=bus\n")
        os.chmod(p, 0o600)
        return p

    def local_entries(self):
        return tomllib.loads(self.local.read_text()).get("stream", []) if self.local.exists() else []


class ArgvTests(Base):
    def parse_fails(self, *argv):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            ctl.parse_args(list(argv))
        self.assertEqual(cm.exception.code, 2)

    def test_valid(self):
        a = ctl.parse_args(["create", "48449283", "demo", "icmarketssc", "ETHUSD:2", "XAUUSD.pro:41"])
        self.assertEqual((a.account, a.host, a.broker, a.symbols), ("48449283", "demo", "icmarketssc",
                                                                    [("ETHUSD", 2), ("XAUUSD.pro", 41)]))
        self.assertEqual(ctl.parse_args(["stop", "icmarketssc-48449283-ETHUSD"]).instance,
                         "icmarketssc-48449283-ETHUSD")

    def test_injection_and_shape(self):
        for argv in (["create", "1\n", "demo", "xx", "A:1"],
                     ["create", "1", "demo", "xx", "A:1\n"],
                     ["create", "1", "demo", "xx", "A\n:1"],
                     ["create", "1", "demo", "xx", "A;ls:1"],
                     ["create", "1", "demo", "xx", "../A:1"],
                     ["create", "1", "demo", "x/../y", "A:1"],
                     ["create", "1", "demo", "x", "A:1"],               # broker too short
                     ["create", "0", "demo", "xx", "A:1"],
                     ["create", "1", "paper", "xx", "A:1"],
                     ["create", "1", "demo", "xx", "A:0"],
                     ["create", "1", "demo", "xx", "A:-3"],
                     ["create", "1", "demo", "xx", "A"],
                     ["create", "1", "demo", "xx", "A:1", "A:2"],        # twice
                     ["create", "1", "demo", "xx", "A:1", "B:2", "C:3", "D:4", "E:5"],   # fifth symbol
                     ["create", "1", "demo", "xx"],
                     ["stop", "icmarketssc-48449283-ETHUSD\n"],
                     ["stop", "../icmarketssc-48449283-ETHUSD"],
                     ["stop", "icmarketssc-48449283-ETH USD"],
                     ["remove", "x;y"], ["bogus"], []):
            with self.subTest(argv=argv):
                self.parse_fails(*argv)

    def test_four_symbols_ok(self):
        a = ctl.parse_args(["create", "1", "live", "xx", "A:1", "B:2", "C:3", "D:4"])
        self.assertEqual(len(a.symbols), 4)


class CreateTests(Base):
    def test_create_writes_env_stream_and_enables(self):
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual((code, out), (0, "created icmarketssc-48449283-ETHUSD (active); "
                                          "created icmarketssc-48449283-BTCUSD (active)"))
        p = self.env_dir / "icmarketssc-48449283-ETHUSD.env"
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        text = p.read_text()
        self.assertTrue(text.startswith("# written by collector-ctl 2026-"))
        self.assertTrue(text.splitlines()[0].endswith("; ctrader-collector@icmarketssc-48449283-ETHUSD"))
        self.assertEqual(dict(ln.split("=", 1) for ln in text.splitlines()[1:]),
                         dict(ctrader_client_id=CLIENT_ID, ctrader_client_secret=CLIENT_SECRET,
                              ctidTraderAccountId=ACCOUNT, CTRADER_HOST="demo", broker="icmarketssc",
                              symbols="ETHUSD", SINK="bus"))
        self.assertEqual(self.local_entries(),
                         [dict(account=ACCOUNT, symbol_id=2, name="ETHUSD"),
                          dict(account=ACCOUNT, symbol_id=114, name="BTCUSD")])
        self.assertEqual(stat.S_IMODE(self.local.stat().st_mode), 0o640)
        self.assertEqual(sorted(c[-1] for c in self.run.verbs("enable")),
                         ["ctrader-collector@icmarketssc-48449283-BTCUSD.service",
                          "ctrader-collector@icmarketssc-48449283-ETHUSD.service"])
        self.assertFalse([f for f in os.listdir(self.env_dir) if f.startswith(".")])

    def test_no_secret_in_outcome_or_log(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = 0
            c, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
            ctl.log_outcome("create", [ACCOUNT, "demo", "icmarketssc", "ETHUSD:2"], out, self.log,
                            lambda: 1795000000.0)
            print(out)
        everything = buf.getvalue() + self.log.read_text() + " ".join(" ".join(c) for c in self.run.calls)
        for secret in (CLIENT_ID, CLIENT_SECRET, "TOKEN-SECRET-1", "REFRESH-SECRET-1"):
            self.assertNotIn(secret, everything)
        self.assertIn("action=create args=48449283 demo icmarketssc ETHUSD:2 outcome=created", self.log.read_text())

    def test_refusals(self):
        def refused(msg, *argv):
            code, out = self.do(*argv)
            self.assertEqual(code, 1, out)
            self.assertTrue(out.startswith("refused"), out)
            self.assertIn(msg, out)
            self.assertEqual(os.listdir(self.env_dir), [])
            self.assertFalse(self.local.exists())
            self.assertEqual(self.run.verbs("enable"), [])
        refused("no readable token file", "create", "999", "demo", "icmarketssc", "A:1")
        refused("is not a live account", "create", ACCOUNT, "live", "icmarketssc", "A:1")
        self.token_file(ACCOUNT, True)
        refused("is not a demo account", "create", ACCOUNT, "demo", "icmarketssc", "A:1")
        self.token_file(ACCOUNT, "yes")
        refused("is not a demo account", "create", ACCOUNT, "demo", "icmarketssc", "A:1")
        self.token_file(ACCOUNT, False, account_id=777)
        refused("does not belong", "create", ACCOUNT, "demo", "icmarketssc", "A:1")
        self.token_file(ACCOUNT, False)
        (self.tokens / "5.json").symlink_to(self.tokens / f"{ACCOUNT}.json")
        refused("no readable token file", "create", "5", "demo", "icmarketssc", "A:1")
        for bad in ("a b", "x;y", "", "a'b"):
            self.app_env.write_text(f"ctrader_client_id={CLIENT_ID}\nctrader_client_secret={bad}\n")
            refused("app credentials", "create", ACCOUNT, "demo", "icmarketssc", "A:1")
        self.app_env.write_text(f"ctrader_client_id={CLIENT_ID}\n")
        refused("app credentials", "create", ACCOUNT, "demo", "icmarketssc", "A:1")

    def test_refuse_existing_instance_before_writing_anything(self):
        self.write_env("icmarketssc-48449283-BTCUSD")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual(code, 1)
        self.assertIn("use start", out)
        self.assertEqual(os.listdir(self.env_dir), ["icmarketssc-48449283-BTCUSD.env"])
        self.assertFalse(self.local.exists())

    def test_rollback_on_failed_unit(self):
        self.local.write_text('[[stream]]\naccount = "48449283"\nsymbol_id = 2\nname = "OLD"\n')
        bad = "ctrader-collector@icmarketssc-48449283-ETHUSD.service"
        self.run.after_enable[bad] = dict(ActiveState="failed", SubState="failed")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual(code, 1)
        self.assertIn("rolled back icmarketssc-48449283-ETHUSD (failed)", out)
        self.assertIn("created icmarketssc-48449283-BTCUSD (active)", out)
        self.assertEqual(os.listdir(self.env_dir), ["icmarketssc-48449283-BTCUSD.env"])
        # the previous overlay entry for the rolled-back key is restored, the other one stays
        self.assertEqual(sorted((e["symbol_id"], e["name"]) for e in self.local_entries()),
                         [(2, "OLD"), (114, "BTCUSD")])
        self.assertIn(["disable", "--now", bad], self.run.calls)

    def test_rollback_on_restart(self):
        unit = "ctrader-collector@icmarketssc-48449283-ETHUSD.service"
        self.run.after_enable[unit] = dict(NRestarts="1")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 1)
        self.assertIn("rolled back", out)
        self.assertEqual(os.listdir(self.env_dir), [])
        self.assertEqual(self.local_entries(), [])

    def test_still_activating_after_poll_is_kept(self):
        unit = "ctrader-collector@icmarketssc-48449283-ETHUSD.service"
        self.run.after_enable[unit] = dict(ActiveState="activating")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual((code, out), (0, "created icmarketssc-48449283-ETHUSD (activating)"))
        self.assertGreaterEqual(self.clock_t[0], ctl.POLL_S)

    def test_enable_failure_rolls_back(self):
        self.run.fail.add("enable")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("failed"))
        self.assertEqual(os.listdir(self.env_dir), [])
        self.assertEqual(self.local_entries(), [])


class LifecycleTests(Base):
    INST = "icmarketssc-48449283-XAUUSD"
    UNIT = "ctrader-collector@icmarketssc-48449283-XAUUSD.service"

    def test_stop_marks_retired_copying_the_repo_entry(self):
        self.write_env(self.INST, symbol="XAUUSD")
        code, out = self.do("stop", self.INST)
        self.assertEqual(code, 0, out)
        self.assertIn(["disable", "--now", self.UNIT], self.run.calls)
        self.assertEqual(self.local_entries(), [dict(account=ACCOUNT, symbol_id=41, name="XAUUSD",
                                                     retired="2026-11-18")])
        self.assertTrue((self.env_dir / f"{self.INST}.env").exists())

    def test_start_unmarks(self):
        self.write_env(self.INST, symbol="XAUUSD")
        self.do("stop", self.INST)
        code, out = self.do("start", self.INST)
        self.assertEqual(code, 0, out)
        self.assertIn("(active; streams entry active)", out)
        self.assertEqual(self.local_entries(), [dict(account=ACCOUNT, symbol_id=41, name="XAUUSD")])
        self.assertIn(["enable", "--now", self.UNIT], self.run.calls)

    def test_start_does_not_roll_back(self):
        self.write_env(self.INST, symbol="XAUUSD")
        self.run.after_enable[self.UNIT] = dict(ActiveState="failed")
        code, out = self.do("start", self.INST)
        self.assertEqual(code, 0)
        self.assertIn("failed", out)
        self.assertTrue((self.env_dir / f"{self.INST}.env").exists())

    def test_missing_env_refused(self):
        for action in ("stop", "start", "remove"):
            code, out = self.do(action, self.INST)
            self.assertEqual(code, 1)
            self.assertIn("no env file", out)
        self.assertEqual(self.run.calls, [])

    def test_remove_refuses_active(self):
        self.write_env("icmarketssc-48449283-BTCUSD")
        self.run.states["ctrader-collector@icmarketssc-48449283-BTCUSD.service"] = dict(ActiveState="active")
        code, out = self.do("remove", "icmarketssc-48449283-BTCUSD")
        self.assertEqual(code, 1)
        self.assertIn("is active: stop it first", out)
        self.assertTrue((self.env_dir / "icmarketssc-48449283-BTCUSD.env").exists())

    def test_remove_refuses_backfill(self):
        self.write_env(self.INST, symbol="XAUUSD")
        code, out = self.do("remove", self.INST)
        self.assertEqual(code, 1)
        self.assertIn("tick backfill reads", out)
        self.assertTrue((self.env_dir / f"{self.INST}.env").exists())

    def test_remove_archives(self):
        inst = "icmarketssc-48449283-BTCUSD"
        self.write_env(inst)
        code, out = self.do("remove", inst)
        self.assertEqual(code, 0, out)
        self.assertFalse((self.env_dir / f"{inst}.env").exists())
        dirs = list(self.archive.iterdir())
        self.assertEqual(len(dirs), 1)
        self.assertTrue(dirs[0].name.startswith(f"collector-{inst}-"))
        self.assertEqual(stat.S_IMODE(dirs[0].stat().st_mode), 0o700)
        moved = dirs[0] / f"{inst}.env"
        self.assertEqual(stat.S_IMODE(moved.stat().st_mode), 0o600)
        self.assertIn(["disable", f"ctrader-collector@{inst}.service"], self.run.calls)
        self.assertNotIn(CLIENT_SECRET, out)

    def test_non_xauusd_same_broker_is_not_backfill(self):
        self.refs[0].write_text("icmarketssc-48449283-BTCUSD mentioned\n")
        env = dict(symbols="BTCUSD", broker="icmarketssc", ctidTraderAccountId=ACCOUNT)
        self.assertFalse(self.make()._is_backfill(env))
        env["symbols"] = "XAUUSD"
        self.assertTrue(self.make()._is_backfill(env))


class ListTests(Base):
    def test_list_json_and_no_secrets(self):
        self.write_env("icmarketssc-48449283-XAUUSD", symbol="XAUUSD")
        self.write_env("icmarketssc-48449283-BTCUSD")
        (self.env_dir / "disabled").mkdir()
        (self.env_dir / "disabled" / "icmarketssc-1-OLD.env").write_text("symbols=OLD\n")
        (self.env_dir / "notes.env").write_text("x=1\n")
        self.run.states["ctrader-collector@icmarketssc-48449283-XAUUSD.service"] = dict(
            ActiveState="active", SubState="running", UnitFileState="enabled")
        code, out = self.do("list")
        self.assertEqual(code, 0)
        self.assertEqual(len(out.splitlines()), 1)
        rows = json.loads(out)["collectors"]
        self.assertEqual([r["instance"] for r in rows],
                         ["icmarketssc-48449283-BTCUSD", "icmarketssc-48449283-XAUUSD"])
        x = rows[1]
        self.assertEqual(x, dict(instance="icmarketssc-48449283-XAUUSD", account=ACCOUNT, host="demo",
                                 broker="icmarketssc", symbol="XAUUSD", sink="bus", active=True,
                                 sub="running", enabled=True, backfill=True))
        self.assertFalse(rows[0]["active"] or rows[0]["backfill"])
        for bad in ("secret", "client", "token", "ctrader_client"):
            self.assertNotIn(bad, out.lower())


class MainTests(Base):
    def test_not_root_refused(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(ctl.main(["list"]), 1)
        self.assertTrue(buf.getvalue().startswith("refused: run via sudo"))


class ParseEnvTests(unittest.TestCase):
    def test_never_executes_and_filters_keys(self):
        text = '# c\nA=1\nB="two"\n$(touch /tmp/x)=3\nnot a line\nC=`id`\nexport D=4\n'
        self.assertEqual(ctl.parse_env(text), {"A": "1", "B": "two", "$(touch /tmp/x)": "3", "C": "`id`",
                                               "export D": "4"})
        self.assertEqual(ctl.parse_env(text, ("A",)), {"A": "1"})


if __name__ == "__main__":
    unittest.main()

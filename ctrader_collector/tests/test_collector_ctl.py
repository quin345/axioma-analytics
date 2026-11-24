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
        self.app_env.write_text(f'CTRADER_APP_CLIENT_ID="{CLIENT_ID}"\nCTRADER_APP_CLIENT_SECRET="{CLIENT_SECRET}"\n')
        self.repo_streams.write_text('[[stream]]\nbroker = "icmarketssc"\naccount = "48449283"\nsymbol_id = 41\n'
                                     'name = "XAUUSD"\n')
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
                    clock=lambda: self.clock_t[0], sleep=sleep, group=None,
                    lock_path=str(Path(self.tmp.name) / "ctl.lock"))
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
        self.assertEqual((code, out), (0, "created icmarketssc-48449283-ETHUSD (active/running); "
                                          "created icmarketssc-48449283-BTCUSD (active/running)"))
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
                         [dict(broker="icmarketssc", account=ACCOUNT, symbol_id=2, name="ETHUSD"),
                          dict(broker="icmarketssc", account=ACCOUNT, symbol_id=114, name="BTCUSD")])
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
            self.app_env.write_text(f"CTRADER_APP_CLIENT_ID={CLIENT_ID}\nCTRADER_APP_CLIENT_SECRET={bad}\n")
            refused("app credentials", "create", ACCOUNT, "demo", "icmarketssc", "A:1")
        self.app_env.write_text(f"CTRADER_APP_CLIENT_ID={CLIENT_ID}\n")
        refused("app credentials", "create", ACCOUNT, "demo", "icmarketssc", "A:1")

    def test_refuse_existing_instance_before_writing_anything(self):
        self.write_env("icmarketssc-48449283-BTCUSD")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual(code, 1)
        self.assertIn("use start", out)
        self.assertEqual(os.listdir(self.env_dir), ["icmarketssc-48449283-BTCUSD.env"])
        self.assertFalse(self.local.exists())

    def test_rollback_on_failed_unit(self):
        self.local.write_text('[[stream]]\nbroker = "icmarketssc"\naccount = "48449283"\nsymbol_id = 2\n'
                              'name = "OLD"\n')
        bad = "ctrader-collector@icmarketssc-48449283-ETHUSD.service"
        self.run.after_enable[bad] = dict(ActiveState="failed", SubState="failed")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual(code, 1)
        self.assertIn("rolled back icmarketssc-48449283-ETHUSD (failed/failed)", out)
        self.assertIn("created icmarketssc-48449283-BTCUSD (active/running)", out)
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
        self.assertEqual((code, out), (0, "created icmarketssc-48449283-ETHUSD (activating/running)"))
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
        self.assertEqual(self.local_entries(), [dict(broker="icmarketssc", account=ACCOUNT, symbol_id=41,
                                                     name="XAUUSD", retired="2026-11-18")])
        self.assertTrue((self.env_dir / f"{self.INST}.env").exists())

    def test_start_unmarks(self):
        self.write_env(self.INST, symbol="XAUUSD")
        self.do("stop", self.INST)
        code, out = self.do("start", self.INST)
        self.assertEqual(code, 0, out)
        self.assertIn("(active/running; streams entry active)", out)
        self.assertEqual(self.local_entries(), [dict(broker="icmarketssc", account=ACCOUNT, symbol_id=41,
                                                     name="XAUUSD")])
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
        self.assertFalse(self.make()._is_backfill("icmarketssc-48449283-BTCUSD"))
        self.assertTrue(self.make()._is_backfill("icmarketssc-48449283-XAUUSD"))

    def test_backfill_match_is_token_bounded(self):
        self.refs[0].write_text("for b in icmarketssc-484492830 xicmarketssc-48449283 icmarketssc-4844928; do\n")
        self.assertFalse(self.make()._is_backfill("icmarketssc-48449283-XAUUSD"))
        self.assertTrue(self.make()._is_backfill("icmarketssc-4844928-XAUUSD"))
        self.refs[0].write_text("echo icmarketssc-48449283-XAUUSD.env\n")
        self.assertTrue(self.make()._is_backfill("icmarketssc-48449283-XAUUSD"))

    def test_backfill_ignores_env_content(self):
        # an env file claiming another identity changes nothing: the name decides
        self.write_env("icmarketssc-48449283-BTCUSD", symbol="XAUUSD")
        self.assertFalse(self.make()._is_backfill("icmarketssc-48449283-BTCUSD"))

    def test_remove_fails_closed_when_state_unknown(self):
        inst = "icmarketssc-48449283-BTCUSD"
        self.write_env(inst)
        orig = self.run.__call__

        def broken(argv, **kw):
            if argv[1] == "show":
                raise subprocess.TimeoutExpired(argv, 20)
            return orig(argv, **kw)
        code, out = self.do("remove", inst, run=broken)
        self.assertEqual(code, 1)
        self.assertIn("unknown", out)
        self.assertTrue((self.env_dir / f"{inst}.env").exists())

    def test_remove_allows_failed_unit(self):
        inst = "icmarketssc-48449283-BTCUSD"
        self.write_env(inst)
        self.run.states[f"ctrader-collector@{inst}.service"] = dict(ActiveState="failed")
        self.assertEqual(self.do("remove", inst)[0], 0)

    def test_stop_start_refuse_broken_overlay_before_systemctl(self):
        self.write_env(self.INST, symbol="XAUUSD")
        self.local.write_text('[[stream]]\nbroker = "icmarketssc"\naccount = "48449283"\nsymbol_id = 2\n'
                              'name = "OK"\n[[stream]]\nbroker = "icmarketssc"\naccount = "x"\nsymbol_id = 3\n'
                              'name = "BAD"\n')
        before = self.local.read_text()
        for verb in ("stop", "start", "remove"):
            self.run.calls.clear()
            code, out = self.do(verb, self.INST)
            self.assertEqual(code, 1, verb)
            self.assertTrue(out.startswith("refused"), out)
            self.assertEqual([c for c in self.run.calls if c[0] in ("disable", "enable")], [], verb)
        self.assertEqual(self.local.read_text(), before)


class HardeningTests(Base):
    def test_empty_overlay_is_a_valid_empty_list(self):
        # The overlay is created empty by the install step; create must accept it.
        self.local.write_text("")
        self.assertEqual(ctl.load_entries(self.local, strict=True), [])
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "XAUUSD:41")
        self.assertEqual(code, 0, out)
        self.assertIn('name = "XAUUSD"', self.local.read_text())

    def test_stream_key_that_is_not_a_list_is_refused(self):
        self.local.write_text('[stream]\naccount = "1"\n')
        with self.assertRaises(ctl.Refused):
            ctl.load_entries(self.local, strict=True)

    def test_broken_overlay_refused_before_anything_is_written(self):
        self.local.write_text("[[stream\n")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "XAUUSD:41")
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("refused"), out)
        self.assertEqual(os.listdir(self.env_dir), [])
        self.assertEqual(self.run.calls, [])

    def test_invalid_overlay_entry_not_dropped(self):
        self.local.write_text('[[stream]]\nbroker = "icmarketssc"\naccount = "bad"\nsymbol_id = 3\nname = "BAD"\n')
        before = self.local.read_text()
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "XAUUSD:41")
        self.assertEqual(code, 1)
        self.assertEqual(self.local.read_text(), before)
        self.assertEqual(os.listdir(self.env_dir), [])

    def test_overlay_going_bad_midway_rolls_back_all(self):
        c = self.make()
        orig = c._upsert_stream
        n = [0]

        def upsert(*a):
            n[0] += 1
            if n[0] == 2:
                raise ctl.Refused("refused: overlay changed")
            return orig(*a)
        c._upsert_stream = upsert
        code, out = c.do(ctl.parse_args(["create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114"]))
        self.assertEqual(code, 1)
        self.assertEqual(os.listdir(self.env_dir), [])
        self.assertEqual(self.local_entries(), [])
        self.assertIn(["disable", "--now", "ctrader-collector@icmarketssc-48449283-ETHUSD.service"],
                      self.run.calls)

    def test_enable_timeout_rolls_back_everything(self):
        orig, n = self.run.__call__, [0]

        def run(argv, **kw):
            if argv[1] == "enable":
                n[0] += 1
                if n[0] == 2:
                    raise subprocess.TimeoutExpired(argv, 20)
            return orig(argv, **kw)
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114", run=run)
        self.assertEqual(code, 1)
        self.assertTrue(out.startswith("failed"), out)
        self.assertEqual(os.listdir(self.env_dir), [])
        self.assertEqual(self.local_entries(), [])
        self.assertEqual(len(self.run.verbs("disable")), 2)

    def test_auto_restart_is_bad(self):
        unit = "ctrader-collector@icmarketssc-48449283-ETHUSD.service"
        self.run.after_enable[unit] = dict(SubState="auto-restart", ActiveState="activating")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 1)
        self.assertIn("rolled back icmarketssc-48449283-ETHUSD (activating/auto-restart)", out)
        self.assertEqual(os.listdir(self.env_dir), [])

    def test_lock_is_taken_and_not_followed(self):
        import fcntl
        lock = Path(self.tmp.name) / "ctl.lock"
        self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)
        fd = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        seen = []
        real = fcntl.flock

        def spy(f, op):
            seen.append(op)
            return real(f, op | fcntl.LOCK_NB)      # would block forever otherwise
        orig, ctl.fcntl.flock = ctl.fcntl.flock, spy
        try:
            self.assertEqual(self.do("stop", "icmarketssc-48449283-ETHUSD"), (1, "failed: BlockingIOError"))
        finally:
            ctl.fcntl.flock = orig
        self.assertEqual(seen, [fcntl.LOCK_EX])
        lock.unlink()
        lock.symlink_to(Path(self.tmp.name) / "elsewhere")
        code, out = self.do("stop", "icmarketssc-48449283-ETHUSD")
        self.assertEqual(code, 1)
        self.assertFalse((Path(self.tmp.name) / "elsewhere").exists())

    def test_token_file_must_be_small_regular_file(self):
        tok = self.tokens / f"{ACCOUNT}.json"
        tok.unlink()
        os.mkfifo(tok)
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual((code, out), (1, f"refused: no readable token file for account {ACCOUNT}"))
        tok.unlink()
        tok.write_text(json.dumps(dict(account_id=int(ACCOUNT), is_live=False, pad="x" * 70000)))
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 1)
        self.assertIn("no readable token file", out)

    def test_token_dir_symlink_not_followed(self):
        real = Path(self.tmp.name) / "realtok"
        self.tokens.rename(real)
        self.tokens.symlink_to(real)
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 1)
        self.assertIn("no readable token file", out)

    def test_cap(self):
        for i in range(15):
            self.write_env(f"icmarketssc-{1000 + i}-BTCUSD")
        (self.env_dir / "disabled").mkdir()
        (self.env_dir / "disabled" / "old.env").write_text("x")
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2", "BTCUSD:114")
        self.assertEqual(code, 1)
        self.assertIn("at most 16", out)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")[0], 0)

    def test_unexpected_exception_prints_only_type(self):
        c = self.make()
        c.stop = lambda a: (_ for _ in ()).throw(KeyError("TOKEN-SECRET-1"))
        code, out = c.do(ctl.parse_args(["stop", "icmarketssc-48449283-ETHUSD"]))
        self.assertEqual((code, out), (1, "failed: KeyError"))


class BrokerKeyTests(Base):
    """A stream is (broker, account, symbol_id): the same symbol id is a different symbol on another account or
    broker, so the overlay keeps one entry per triple and never reuses a name across them."""

    def test_same_symbol_id_on_two_accounts_keeps_both_names(self):
        self.local.write_text('[[stream]]\nbroker = "acgmarkets"\naccount = "49208255"\nsymbol_id = 2\n'
                              'name = "GBPUSD"\n')
        code, out = self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")
        self.assertEqual(code, 0, out)
        self.assertEqual(sorted((e["broker"], e["account"], e["symbol_id"], e["name"]) for e in self.local_entries()),
                         [("acgmarkets", "49208255", 2, "GBPUSD"), ("icmarketssc", ACCOUNT, 2, "ETHUSD")])

    def test_same_account_and_symbol_id_under_another_broker_is_another_stream(self):
        self.local.write_text('[[stream]]\nbroker = "otherbroker"\naccount = "48449283"\nsymbol_id = 2\n'
                              'name = "NOTETH"\n')
        self.assertEqual(self.do("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2")[0], 0)
        self.assertEqual(sorted((e["broker"], e["name"]) for e in self.local_entries()),
                         [("icmarketssc", "ETHUSD"), ("otherbroker", "NOTETH")])
        # stop retires only its own broker's entry
        self.assertEqual(self.do("stop", "icmarketssc-48449283-ETHUSD")[0], 0)
        got = dict((e["broker"], e.get("retired")) for e in self.local_entries())
        self.assertEqual(got, dict(icmarketssc="2026-11-18", otherbroker=None))

    def test_stop_uses_the_env_broker_and_never_copies_another_brokers_repo_entry(self):
        self.repo_streams.write_text('[[stream]]\nbroker = "acgmarkets"\naccount = "48449283"\nsymbol_id = 41\n'
                                     'name = "XAUUSD"\n')
        self.write_env("icmarketssc-48449283-XAUUSD", symbol="XAUUSD")
        code, out = self.do("stop", "icmarketssc-48449283-XAUUSD")
        self.assertEqual(code, 0, out)
        self.assertIn("no streams entry", out)
        self.assertEqual(self.local_entries(), [])

    def test_an_account_with_a_token_file_and_no_collector_is_accepted(self):
        self.token_file("48249112", False, broker="spotware")
        code, out = self.do("create", "48249112", "demo", "spotware", "EURUSD:1")
        self.assertEqual((code, out), (0, "created spotware-48249112-EURUSD (active/running)"))
        self.assertEqual(self.local_entries(), [dict(broker="spotware", account="48249112", symbol_id=1,
                                                     name="EURUSD")])
        # the ownership proof still holds for it
        self.assertIn("is not a live account", self.do("create", "48249112", "live", "spotware", "GBPUSD:2")[1])

    def test_legacy_overlay_without_broker_refuses_every_write_and_is_left_alone(self):
        legacy = '[[stream]]\naccount = "48449283"\nsymbol_id = 1\nname = "EURUSD"\n'
        self.local.write_text(legacy)
        self.write_env("icmarketssc-48449283-XAUUSD", symbol="XAUUSD")
        for argv in (("create", ACCOUNT, "demo", "icmarketssc", "ETHUSD:2"), ("stop", "icmarketssc-48449283-XAUUSD"),
                     ("start", "icmarketssc-48449283-XAUUSD")):
            with self.subTest(argv=argv):
                self.run.calls.clear()
                code, out = self.do(*argv)
                self.assertEqual(code, 1)
                self.assertIn("without broker", out)
                self.assertEqual([c for c in self.run.calls if c[0] in ("disable", "enable")], [])
        self.assertEqual(self.local.read_text(), legacy)
        self.assertEqual(sorted(os.listdir(self.env_dir)), ["icmarketssc-48449283-XAUUSD.env"])

    def test_legacy_repo_entry_is_skipped_not_guessed(self):
        self.repo_streams.write_text('[[stream]]\naccount = "48449283"\nsymbol_id = 41\nname = "XAUUSD"\n')
        self.assertEqual(ctl.load_entries(self.repo_streams), [])
        self.write_env("icmarketssc-48449283-XAUUSD", symbol="XAUUSD")
        code, out = self.do("stop", "icmarketssc-48449283-XAUUSD")
        self.assertEqual(code, 0, out)
        self.assertIn("no streams entry", out)
        self.assertEqual(self.local_entries(), [])

    def test_render_round_trips_the_broker(self):
        e = [dict(broker="icmarketssc", account="1", symbol_id=2, name="X.pro", retired="2026-01-01")]
        self.local.write_text(ctl.render_entries(e))
        self.assertEqual(ctl.load_entries(self.local, strict=True), e)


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

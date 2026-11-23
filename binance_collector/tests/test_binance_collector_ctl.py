"""The Binance collector root helper (binance_collector/ops/binance_collector_ctl.py). Temp dirs and a fake
systemctl only: nothing here touches /etc, systemd or sudoers."""
import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "ops" / "binance_collector_ctl.py"
spec = importlib.util.spec_from_file_location("binance_collector_ctl", SRC)
ctl = importlib.util.module_from_spec(spec)
sys.modules["binance_collector_ctl"] = ctl
spec.loader.exec_module(ctl)


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class FakeSystemctl:
    """subprocess.run stand-in. `states`: unit -> show properties; enable --now makes a unit active unless
    `after_enable` says otherwise; `loaded` lists extra units for list-units."""

    def __init__(self):
        self.states, self.calls, self.after_enable, self.fail, self.loaded = dict(), [], dict(), set(), []
        self.timeout_on = set()

    def __call__(self, argv, **kw):
        assert argv[0] == ctl.SYSTEMCTL and kw.get("shell") is None and kw.get("timeout")
        self.calls.append(list(argv[1:]))
        verb = argv[1]
        if verb in self.timeout_on:
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        if verb in self.fail:
            return Result(1)
        if verb == "show":
            st = dict(ActiveState="inactive", SubState="dead", UnitFileState="disabled", NRestarts="0")
            st.update(self.states.get(argv[2], dict()))
            return Result(0, "".join(f"{k}={v}\n" for k, v in st.items()))
        if verb == "list-units":
            lines = [f"{u} loaded active running Binance futures collector" for u in self.loaded]
            return Result(0, "\n".join(lines) + "\n")
        unit = argv[-1]
        if verb == "enable":
            self.states[unit] = dict(ActiveState="active", SubState="running", UnitFileState="enabled",
                                     NRestarts="0")
            self.states[unit].update(self.after_enable.get(unit, dict()))
        elif verb == "disable":
            self.states[unit] = dict(self.states.get(unit, dict()), UnitFileState="disabled")
            if "--now" in argv:
                self.states[unit].update(ActiveState="inactive", SubState="dead")
        return Result(0)

    def verbs(self, verb):
        return [c for c in self.calls if c[0] == verb]


def unit(sym):
    return f"binance-collector@{sym}.service"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Path(self.tmp.name)
        self.env_dir, self.unit_dir, self.archive = t / "env", t / "units", t / "archive"
        self.wants = self.unit_dir / "multi-user.target.wants"
        self.env_dir.mkdir(mode=0o755)
        self.wants.mkdir(parents=True)
        (self.unit_dir / "binance-collector@.service").write_text("[Service]\n")
        self.run = FakeSystemctl()
        self.clock_t = [0.0]

    def make(self, **kw):
        def sleep(s):
            self.clock_t[0] += s
        args = dict(env_dir=self.env_dir, unit_dir=self.unit_dir, wants_dir=self.wants, archive_root=self.archive,
                    run=self.run, now=lambda: 1795000000.0, clock=lambda: self.clock_t[0], sleep=sleep,
                    owner_uid=os.geteuid(), lock_path=str(Path(self.tmp.name) / "ctl.lock"))
        args.update(kw)
        return ctl.Ctl(**args)

    def do(self, *argv, **kw):
        return self.make(**kw).do(ctl.parse_args(list(argv)))

    def env(self, sym, text="QUESTDB_HTTP=http://127.0.0.1:9000\nSINK=bus\n"):
        p = self.env_dir / f"{sym}.env"
        p.write_text(text)
        return p

    def running(self, sym, **extra):
        self.run.states[unit(sym)] = dict(dict(ActiveState="active", SubState="running", UnitFileState="enabled",
                                          NRestarts="0"), **extra)


class ArgvTests(Base):
    def parse_fails(self, *argv):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            ctl.parse_args(list(argv))
        self.assertEqual(cm.exception.code, 2)

    def test_valid(self):
        for sym in ("SOLUSDT", "BTCUSDC", "1000PEPEUSDT", "XAUTUSDT", "A" * 16 + "USDT"):
            with self.subTest(sym=sym):
                self.assertEqual(ctl.parse_args(["create", sym]).symbol, sym)
        self.assertEqual(ctl.parse_args(["list"]).action, "list")

    def test_invalid(self):
        for sym in ("solusdt", "SOLUSD", "USDT", "SOL-USDT", "../USDT", "SOL/USDT", "SOLUSDT\n", " SOLUSDT",
                    "SOLUSDT.env", "A" * 17 + "USDT", "", "BTCUSDT;id", "SOLUSDTX", "-SOLUSDT"):
            with self.subTest(sym=sym):
                self.parse_fails("create", sym)
        self.parse_fails("create")
        self.parse_fails("create", "SOLUSDT", "ETHUSDT")
        self.parse_fails("kill", "SOLUSDT")
        self.parse_fails("list", "SOLUSDT")
        self.parse_fails("--env-dir=/tmp", "list")

    def test_not_root_is_refused_after_parsing(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ctl.main(["list"]), 1)
        self.assertIn("refused", out.getvalue())


class CreateTests(Base):
    def test_create_writes_fixed_env_and_enables(self):
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 0, out)
        self.assertEqual(out, "created SOLUSDT (active/running)")
        p = self.env_dir / "SOLUSDT.env"
        text = p.read_text()
        self.assertTrue(text.startswith("# written by binance-collector-ctl 20"))
        self.assertTrue(text.endswith("QUESTDB_HTTP=http://127.0.0.1:9000\nSINK=bus\n"))
        self.assertEqual(len(text.splitlines()), 3)
        self.assertNotIn("SOLUSDT", text)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o644)
        self.assertIn(["enable", "--now", unit("SOLUSDT")], self.run.calls)

    def test_refused_when_env_exists_or_running(self):
        self.env("SOLUSDT", "SINK=questdb\n")
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual((code, out), (1, "refused: SOLUSDT already exists (use start)"))
        self.assertEqual((self.env_dir / "SOLUSDT.env").read_text(), "SINK=questdb\n")
        self.running("ETHUSDT")
        code, out = self.do("create", "ETHUSDT")
        self.assertEqual(code, 1)
        self.assertIn("already active", out)
        self.assertFalse((self.env_dir / "ETHUSDT.env").exists())
        self.assertFalse(self.run.verbs("enable"))

    def test_symlinked_env_is_refused_and_not_followed(self):
        target = Path(self.tmp.name) / "target"
        target.write_text("keep\n")
        (self.env_dir / "SOLUSDT.env").symlink_to(target)
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("not a regular file", out)
        self.assertEqual(target.read_text(), "keep\n")
        (self.env_dir / "SOLUSDT.env").unlink()
        (self.env_dir / "SOLUSDT.env").symlink_to(Path(self.tmp.name) / "dangling")
        self.assertEqual(self.do("create", "SOLUSDT")[0], 1)
        self.assertFalse((Path(self.tmp.name) / "dangling").exists())

    def test_env_dir_must_be_a_real_root_owned_dir(self):
        link = Path(self.tmp.name) / "envlink"
        link.symlink_to(self.env_dir)
        code, out = self.do("create", "SOLUSDT", env_dir=link)
        self.assertEqual(code, 1)
        self.assertIn("missing or not a directory", out)
        code, out = self.do("create", "SOLUSDT", owner_uid=os.geteuid() + 1)
        self.assertEqual(code, 1)
        self.assertIn("owned by root", out)
        os.chmod(self.env_dir, 0o777)
        self.assertEqual(self.do("create", "SOLUSDT")[0], 1)
        self.assertFalse(self.run.verbs("enable"))

    def test_refused_without_the_template(self):
        (self.unit_dir / "binance-collector@.service").unlink()
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("template", out)
        self.assertFalse((self.env_dir / "SOLUSDT.env").exists())

    def test_cap_counts_env_files_and_loaded_units(self):
        for i in range(ctl.MAX_COLLECTORS - 1):
            self.env(f"S{i}USDT")
        self.run.loaded = [unit("LOADEDUSDT")]
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn(f"at most {ctl.MAX_COLLECTORS}", out)
        self.run.loaded = []
        self.assertEqual(self.do("create", "SOLUSDT")[0], 0)

    def test_failed_unit_is_rolled_back(self):
        for bad in (dict(ActiveState="failed", SubState="failed"), dict(SubState="auto-restart"),
                    dict(NRestarts="2")):
            with self.subTest(bad=bad):
                self.run.after_enable[unit("SOLUSDT")] = bad
                code, out = self.do("create", "SOLUSDT")
                self.assertEqual(code, 1)
                self.assertTrue(out.startswith("failed: rolled back SOLUSDT"), out)
                self.assertFalse((self.env_dir / "SOLUSDT.env").exists())
                self.assertEqual(self.run.calls[-1], ["disable", "--now", unit("SOLUSDT")])

    def test_enable_error_or_timeout_is_rolled_back(self):
        self.run.fail = set(["enable"])
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("rolled back", out)
        self.assertFalse((self.env_dir / "SOLUSDT.env").exists())
        self.run.fail = set()
        self.run.timeout_on = set(["enable"])
        code, out = self.do("create", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("TimeoutExpired", out)
        self.assertFalse((self.env_dir / "SOLUSDT.env").exists())

    def test_poll_waits_the_full_window(self):
        self.assertEqual(self.do("create", "SOLUSDT")[0], 0)
        self.assertGreaterEqual(self.clock_t[0], ctl.POLL_S)


class StopStartTests(Base):
    def test_stop_disables_now_and_keeps_env(self):
        self.env("XAUUSDT")
        self.running("XAUUSDT")
        code, out = self.do("stop", "XAUUSDT")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.run.calls[-1], ["disable", "--now", unit("XAUUSDT")])
        self.assertTrue((self.env_dir / "XAUUSDT.env").exists())

    def test_stop_unknown_is_refused(self):
        code, out = self.do("stop", "SOLUSDT")
        self.assertEqual((code, out), (1, "refused: no Binance collector SOLUSDT"))
        self.assertFalse(self.run.verbs("disable"))

    def test_stop_running_unit_without_env_is_allowed(self):
        self.running("SOLUSDT")
        self.assertEqual(self.do("stop", "SOLUSDT")[0], 0)

    def test_stop_failure_is_reported(self):
        self.env("XAUUSDT")
        self.run.fail = set(["disable"])
        code, out = self.do("stop", "XAUUSDT")
        self.assertEqual(code, 1)
        self.assertIn("failed: systemctl disable --now", out)

    def test_start(self):
        self.env("XAGUSDT")
        code, out = self.do("start", "XAGUSDT")
        self.assertEqual((code, out), (0, "started XAGUSDT (active/running)"))
        self.assertIn(["enable", "--now", unit("XAGUSDT")], self.run.calls)

    def test_start_refusals(self):
        code, out = self.do("start", "XAGUSDT")
        self.assertEqual((code, out), (1, "refused: XAGUSDT has no env file (use create)"))
        self.env("XAGUSDT")
        self.running("XAGUSDT", NRestarts="3")
        code, out = self.do("start", "XAGUSDT")
        self.assertEqual(code, 1)
        self.assertIn("already active", out)
        self.assertFalse(self.run.verbs("enable"))
        self.assertFalse(self.run.verbs("disable"))

    def test_start_that_comes_up_bad_is_stopped_again(self):
        self.env("XAGUSDT")
        self.run.after_enable[unit("XAGUSDT")] = dict(SubState="auto-restart")
        code, out = self.do("start", "XAGUSDT")
        self.assertEqual(code, 1)
        self.assertIn("did not come up", out)
        self.assertEqual(self.run.calls[-1], ["disable", "--now", unit("XAGUSDT")])
        self.assertTrue((self.env_dir / "XAGUSDT.env").exists())


class RemoveTests(Base):
    def dropin(self, sym):
        d = self.unit_dir / f"{unit(sym)}.d"
        d.mkdir()
        (d / "cpu.conf").write_text("[Service]\nCPUQuota=150%\n")
        return d

    def test_remove_archives_env_and_dropin(self):
        self.env("PAXGUSDT")
        d = self.dropin("PAXGUSDT")
        code, out = self.do("remove", "PAXGUSDT")
        self.assertEqual(code, 0, out)
        dest = self.archive / "binance-collector-PAXGUSDT-20261118T110640Z"
        self.assertIn(str(dest), out)
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o700)
        self.assertTrue((dest / "PAXGUSDT.env").is_file())
        self.assertEqual((dest / d.name / "cpu.conf").read_text(), "[Service]\nCPUQuota=150%\n")
        self.assertFalse((self.env_dir / "PAXGUSDT.env").exists())
        self.assertFalse(d.exists())
        self.assertIn(["disable", unit("PAXGUSDT")], self.run.calls)
        self.assertIn(["daemon-reload"], self.run.calls)
        self.assertIn(["reset-failed", unit("PAXGUSDT")], self.run.calls)

    def test_remove_without_dropin_does_not_reload(self):
        self.env("PAXGUSDT")
        self.assertEqual(self.do("remove", "PAXGUSDT")[0], 0)
        self.assertFalse(self.run.verbs("daemon-reload"))

    def test_remove_refused_while_running(self):
        self.env("BTCUSDT")
        for state in ("active", "activating", "deactivating", "unknown"):
            with self.subTest(state=state):
                self.run.states[unit("BTCUSDT")] = dict(ActiveState=state)
                code, out = self.do("remove", "BTCUSDT")
                self.assertEqual(code, 1)
                self.assertIn("stop it first", out)
        self.assertTrue((self.env_dir / "BTCUSDT.env").exists())
        self.assertFalse(self.archive.exists())

    def test_remove_failed_unit_is_allowed(self):
        self.env("BTCUSDT")
        self.run.states[unit("BTCUSDT")] = dict(ActiveState="failed", SubState="failed")
        self.assertEqual(self.do("remove", "BTCUSDT")[0], 0)

    def test_remove_refuses_symlinks_and_nothing(self):
        code, out = self.do("remove", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("nothing", out.replace("no env file or drop-in", "nothing"))
        target = Path(self.tmp.name) / "elsewhere"
        target.mkdir()
        (self.unit_dir / f"{unit('SOLUSDT')}.d").symlink_to(target)
        code, out = self.do("remove", "SOLUSDT")
        self.assertEqual(code, 1)
        self.assertIn("fix it by hand", out)
        self.assertTrue(target.is_dir())
        self.archive.parent.joinpath("real").mkdir()
        self.env("ETHUSDT")
        self.archive.symlink_to(self.archive.parent / "real")
        code, out = self.do("remove", "ETHUSDT")
        self.assertEqual(code, 1)
        self.assertIn("archive root is a symlink", out)
        self.assertTrue((self.env_dir / "ETHUSDT.env").exists())


class ListAndLockTests(Base):
    def test_list_merges_env_files_and_units(self):
        self.env("XAGUSDT")
        self.env("BTCUSDT")
        (self.env_dir / "notes.txt").write_text("x")
        (self.env_dir / "bad.env").write_text("x")
        (self.env_dir / "LINKUSDT.env").symlink_to(self.env_dir / "BTCUSDT.env")
        self.running("BTCUSDT")
        self.run.loaded = [unit("ETHUSDT"), "binance-collector@evil;x.service", "other.service"]
        (self.wants / unit("XAUUSDT")).write_text("")
        (self.unit_dir / f"{unit('BTCUSDT')}.d").mkdir()
        code, out = self.do("list")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(out.splitlines()), 1)
        rows = json.loads(out)["collectors"]
        by = dict((r["symbol"], r) for r in rows)
        self.assertEqual(sorted(by), ["BTCUSDT", "ETHUSDT", "XAGUSDT", "XAUUSDT"])
        self.assertEqual((by["BTCUSDT"]["active"], by["BTCUSDT"]["env"], by["BTCUSDT"]["dropin"]), (True, True, True))
        self.assertEqual((by["XAGUSDT"]["active"], by["XAGUSDT"]["env"]), (False, True))
        self.assertEqual(by["ETHUSDT"]["env"], False)
        self.assertFalse(self.run.verbs("enable") or self.run.verbs("disable"))

    def test_list_takes_no_lock_and_actions_do(self):
        self.env("XAGUSDT")
        lock = Path(self.tmp.name) / "ctl.lock"
        self.do("list")
        self.assertFalse(lock.exists())
        self.do("start", "XAGUSDT")
        self.assertTrue(lock.exists())

    def test_unexpected_errors_leave_only_the_class_name(self):
        c = self.make()

        def boom(args):
            raise RuntimeError("secret detail")
        c.list = boom
        code, out = c.do(ctl.parse_args(["list"]))
        self.assertEqual((code, out), (1, "failed: RuntimeError"))

    def test_log_line(self):
        log = Path(self.tmp.name) / "logs" / "ctl.log"
        ctl.log_outcome("create", ["SOLUSDT"], "created SOLUSDT\n(active)", path=log, now=lambda: 1795000000.0)
        self.assertEqual(log.read_text(),
                         "2026-11-18T11:06:40Z action=create args=SOLUSDT outcome=created SOLUSDT (active)\n")


if __name__ == "__main__":
    unittest.main()

"""Autotrade instance controls: the admin listing/routes (admin_app/instances.py) and the root helper
(ctrader_autotrade/ops/autotrade_ctl.py). Fakes only: no sudo, no systemctl, no network, temp dirs."""
import contextlib
import fcntl
import io
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from admin_app import auth, instances
from admin_app.app import create_app

HOST = "https://admin.axiomanalytics.info"
PASSWORD = "correct horse battery"
REPO = Path(__file__).resolve().parents[2]
ctl = instances.ctl()


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class FakeRun:
    """subprocess.run stand-in: systemctl show from a table, everything else recorded."""

    def __init__(self, states=None, bot=None, on_call=None):
        self.states = states or dict()          # unit -> ActiveState
        self.bot = bot or dict()                # autotrade subcommand -> Result
        self.calls = []
        self.kwargs = []
        self.on_call = on_call

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        self.kwargs.append(kw)
        if self.on_call:
            self.on_call(list(argv))
        if argv[0] == ctl.SYSTEMCTL and argv[1] == "show":
            a = self.states.get(argv[2], "inactive")
            pid = 4242 if a == "active" else 0
            return Result(0, f"ActiveState={a}\nSubState=x\nUnitFileState=enabled\nMainPID={pid}\n")
        if argv[0] == ctl.SYSTEMCTL:
            if argv[1] == "stop":
                self.states[argv[2]] = "inactive"
            elif argv[1] == "start":
                self.states[argv[2]] = "active"
            return Result(0)
        if argv[0].endswith("autotrade"):
            return self.bot.get(argv[3], Result(1))
        return Result(0, "ok")

    def systemctl(self, verb):
        return [c for c in self.calls if c[0] == ctl.SYSTEMCTL and c[1] == verb]

    def bot_calls(self):
        return [c for c in self.calls if c[0].endswith("autotrade")]


CONFIG_DEFAULT = """symbols = ["XAUUSD", "BTCUSD"]
host = "demo.ctraderapi.com"
state_dir = "state"
log_dir = "logs"
[instance]
name = "ax5m"
timeframe = "5m"
[risk]
close_on_shutdown = true
[data]
source = "auto"
"""
CONFIG_BN = """symbols = ["BTCUSD", "ETHUSD"]
host = "demo.ctraderapi.com"
state_dir = "state/ax5m-bn"
log_dir = "logs/ax5m-bn"
[instance]
name = "ax5m-bn"
timeframe = "5m"
[risk]
close_on_shutdown = true
[data]
source = "questdb_binance"
binance_symbols = { BTCUSD = "BTCUSDT", ETHUSD = "ETHUSDT" }
"""

CONFIG_SIG = """symbols = ["BTCUSD", "XAUUSD"]
host = "demo.ctraderapi.com"
state_dir = "state/sig"
log_dir = "logs/sig"
[instance]
name = "sig"
timeframe = "5m"
[signal]
BTCUSD = { venue = "ctrader", account = "48449283", symbol_id = 114 }
XAUUSD = { venue = "ctrader", account = "11111111", symbol_id = 41 }
ETHUSD = { venue = "binance", symbol = "ETHUSDT" }
"""
BROKERS = {("48449283", 114): "icmarketssc"}


def make_journal(state_dir, last_states=(), mode="DEMO"):
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "autotrade.db").unlink(missing_ok=True)
    c = sqlite3.connect(state_dir / "autotrade.db")
    c.executescript("CREATE TABLE runs (run_id INTEGER PRIMARY KEY, mode TEXT, account_id INTEGER, is_live INTEGER,"
                    " started_ms INTEGER);"
                    "CREATE TABLE transitions (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, ts_ms INTEGER,"
                    " symbol_id INTEGER, from_state TEXT, to_state TEXT, client_order_id TEXT, detail TEXT);")
    c.execute("INSERT INTO runs VALUES (1, ?, 48664595, 0, 1000)", (mode,))
    for sid, s in last_states:
        c.execute("INSERT INTO transitions (run_id, symbol_id, from_state, to_state) VALUES (1, ?, 'IDLE', 'PENDING_NEW')",
                  (sid,))
        c.execute("INSERT INTO transitions (run_id, symbol_id, from_state, to_state) VALUES (1, ?, 'PENDING_NEW', ?)",
                  (sid, s))
    c.commit()
    c.close()


class Tree(unittest.TestCase):
    """A ctrader_autotrade dir with the default instance and ax5m-bn, a unit dir, an archive root."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ct, self.units, self.archive = root / "ct", root / "units", root / "archive"
        self.ct.mkdir()
        self.units.mkdir()
        (self.ct / "config.toml").write_text(CONFIG_DEFAULT)
        (self.ct / "config.5m-bn.toml").write_text(CONFIG_BN)
        (self.units / "ctrader-autotrade-5m-bn.service").write_text(
            "[Service]\nExecStart=/x/.venv/bin/autotrade --config {} run --mode demo\n".format(
                self.ct / "config.5m-bn.toml"))
        (self.units / "ctrader-autotrade.service").write_text("[Service]\nExecStart=/x/.venv/bin/autotrade run --mode demo\n")
        (self.units / "unrelated.service").write_text("[Service]\nExecStart=/bin/true --config config.5m-bn.toml\n")
        self.bn_state = self.ct / "state" / "ax5m-bn"
        make_journal(self.ct / "state")
        make_journal(self.bn_state)
        (self.ct / "logs" / "ax5m-bn").mkdir(parents=True)
        (self.ct / "logs" / "ax5m-bn" / "autotrade.jsonl").write_text("{}\n")

    def ctl_obj(self, run):
        return ctl.Ctl(self.ct, self.units, self.archive, run=run, now=lambda: 1_795_000_000.0)

    def do(self, argv, run):
        return self.ctl_obj(run).do(ctl.parse_args(argv))


class DiscoveryTests(Tree):
    def test_configs_units_and_display_fields(self):
        found = ctl.discover(self.ct, self.units)
        self.assertEqual(sorted(found), ["ax5m", "ax5m-bn"])
        bn = found["ax5m-bn"]
        self.assertEqual((bn.unit, bn.state_dir, bn.log_dir, bn.config.name),
                         ("ctrader-autotrade-5m-bn.service", self.bn_state.resolve(),
                          (self.ct / "logs" / "ax5m-bn").resolve(), "config.5m-bn.toml"))
        self.assertEqual(found["ax5m"].unit, "ctrader-autotrade.service")       # no --config: config.toml
        self.assertTrue(found["ax5m"].is_default and not bn.is_default)
        self.assertEqual(bn.meta["symbols"], ["BTCUSD", "ETHUSD"])
        self.assertIn("BTCUSD<-BTCUSDT", bn.meta["source"])

    def test_signal_source_label_is_broker_and_symbol(self):
        (self.ct / "config.sig.toml").write_text(CONFIG_SIG)
        src = ctl.discover(self.ct, self.units, BROKERS)["sig"].meta["source"]
        self.assertEqual(src, "icmarketssc-BTCUSD, binance-ETHUSDT, ?-XAUUSD (account 11111111 id 41)")
        self.assertIn("BTCUSD<-BTCUSDT", ctl.discover(self.ct, self.units, BROKERS)["ax5m-bn"].meta["source"])

    def test_stream_brokers_read_the_repo_table_and_the_overlay(self):
        (self.ct.parent / "deploy").mkdir()
        (self.ct.parent / "deploy" / "ctrader_streams.toml").write_text(
            '[[stream]]\nbroker = "icmarketssc"\naccount = "48449283"\nsymbol_id = 114\nname = "BTCUSD"\n'
            '[[stream]]\naccount = "5"\nsymbol_id = 6\nname = "XAUUSD"\n')
        local = self.ct.parent / "local.toml"
        local.write_text('[[stream]]\nbroker = "acgmarkets"\naccount = "7"\nsymbol_id = 8\nname = "US500"\n')
        self.assertEqual(ctl.stream_brokers(self.ct, local),
                         {("48449283", 114): "icmarketssc", ("7", 8): "acgmarkets"})

    def test_duplicate_names_are_dropped(self):
        (self.ct / "config.copy.toml").write_text(CONFIG_BN)
        self.assertNotIn("ax5m-bn", ctl.discover(self.ct, self.units))

    def test_journal_counts_from_last_transition_per_symbol(self):
        make_journal(self.bn_state, [(10026, "OPEN"), (10029, "WORKING")])
        j = ctl.journal_counts(self.bn_state)
        self.assertEqual((j["ok"], j["open_positions"], j["pending_orders"], j["account_id"]), (True, 1, 1, 48664595))
        make_journal(self.ct / "state" / "dry", [(1, "OPEN")], mode="DRY_RUN")      # simulated: not counted
        self.assertEqual(ctl.journal_counts(self.ct / "state" / "dry")["open_positions"], 0)
        self.assertFalse(ctl.journal_counts(self.ct / "nowhere")["ok"])

    def test_listing_has_no_secret_fields(self):
        run = FakeRun()
        rows = instances.list_instances(self.ct, self.units, run)
        self.assertEqual([r["name"] for r in rows], ["ax5m", "ax5m-bn"])
        text = json.dumps(rows).lower()
        for word in ("token", "secret", "password", "client"):
            self.assertNotIn(word, text)
        self.assertTrue(all(c[1] == "show" for c in run.calls))          # read-only: systemctl show only


class ArgvTests(unittest.TestCase):
    def test_names_outside_the_pattern_are_rejected(self):
        for bad in ("../ax5m", "/etc/passwd", "state/ax5m-bn", "a b", "x" * 17, "", "..", "ax5m;id", "-v"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                ctl.parse_args(["pause", bad])

    def test_no_option_takes_a_path_or_value(self):
        p = ctl.build_parser()
        opts = sorted(o for a in p._actions for o in a.option_strings)
        self.assertEqual(opts, ["--cancel-pending", "--close-positions", "--help", "--leave-orders", "-h"])
        for a in p._actions:
            if a.option_strings and a.dest != "help":
                self.assertEqual(a.nargs, 0)                    # store_const: never consumes an argument
        for argv in (["pause", "ax5m", "--config=/tmp/x.toml"], ["pause", "ax5m", "--config", "/tmp/x.toml"],
                     ["pause", "ax5m", "/tmp/x"], ["rm", "ax5m"], ["stop", "ax5m", "--close"],
                     ["pause", "ax5m", "--close-positions"], ["stop", "ax5m", "--leave-orders", "--cancel-pending"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                ctl.parse_args(argv)

    def test_stop_defaults_to_leave(self):
        self.assertEqual(ctl.parse_args(["stop", "ax5m-bn"]).orders, "leave")
        self.assertEqual(ctl.parse_args(["stop", "ax5m-bn", "--cancel-pending"]).orders, "cancel")

    def test_stop_prompt_options_map_to_helper_argv(self):
        base = [instances.SUDO, "-n", instances.HELPER, "stop", "ax5m-bn"]
        self.assertEqual(instances.helper_argv("stop", "ax5m-bn", "leave"), base + ["--leave-orders"])
        self.assertEqual(instances.helper_argv("stop", "ax5m-bn", "cancel"), base + ["--cancel-pending"])
        self.assertEqual(instances.helper_argv("stop", "ax5m-bn", "close"), base + ["--close-positions"])
        self.assertEqual(instances.helper_argv("stop", "ax5m-bn"), base + ["--leave-orders"])
        self.assertEqual(instances.helper_argv("flatten", "ax5m-bn"),
                         [instances.SUDO, "-n", instances.HELPER, "flatten", "ax5m-bn"])
        for bad in (("stop", "ax5m-bn", "everything"), ("pause", "ax5m-bn", "close"), ("rm", "ax5m-bn", None),
                    ("pause", "../x", None), ("delete-check", "ax5m-bn", None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                instances.helper_argv(*bad)
        # every argv the app can build is accepted by the helper's parser as is
        for opt in instances.STOP_OPTIONS:
            ctl.parse_args(instances.helper_argv("stop", "ax5m-bn", opt)[3:])

    def test_sudoers_is_exactly_one_line_without_wildcards(self):
        text = (REPO / "deploy" / "admin-app" / "sudoers.d" / "axioma-autotrade-ctl").read_text()
        lines = text.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(text.endswith("\n"))
        self.assertEqual(lines[0], f"axioma ALL=(root) NOPASSWD: {instances.HELPER}")
        self.assertNotRegex(lines[0], r"[*?\[\]]")

    def test_helper_is_executable_and_runs_python_isolated(self):
        src = REPO / "ctrader_autotrade" / "ops" / "autotrade_ctl.py"
        self.assertTrue(os.stat(src).st_mode & stat.S_IXUSR)
        self.assertEqual(src.read_text().splitlines()[0], "#!/usr/bin/python3 -I")


BN_UNIT = "ctrader-autotrade-5m-bn.service"


class ActionTests(Tree):
    def test_unknown_instance_is_refused(self):
        run = FakeRun()
        code, out = self.do(["pause", "ghost"], run)
        self.assertEqual(code, 1)
        self.assertIn("unknown instance", out)
        self.assertEqual(run.calls, [])

    def test_pause_and_resume(self):
        run = FakeRun()
        self.assertEqual(self.do(["pause", "ax5m-bn"], run)[0], 0)
        self.assertTrue((self.bn_state / "PAUSE").is_file())
        self.assertIn("already paused", self.do(["pause", "ax5m-bn"], run)[1])
        self.assertEqual(self.do(["resume", "ax5m-bn"], run)[0], 0)
        self.assertFalse((self.bn_state / "PAUSE").exists())
        self.assertIn("not paused", self.do(["resume", "ax5m-bn"], run)[1])

    # -- start --
    def _start(self, states=None):
        run = FakeRun(dict(states or {}))
        code, out = self.do(["start", "ax5m-bn"], run)
        return code, out, run

    def test_start_of_a_stopped_unit_calls_systemctl_start(self):
        code, out, run = self._start()
        self.assertEqual(code, 0, out)
        self.assertEqual(run.systemctl("start"), [[ctl.SYSTEMCTL, "start", BN_UNIT]])
        self.assertIn("started " + BN_UNIT, out)
        self.assertEqual(run.bot_calls(), [])

    def test_start_of_a_running_unit_does_nothing(self):
        code, out, run = self._start({BN_UNIT: "active"})
        self.assertEqual((code, out), (0, "already running; nothing done"))
        self.assertEqual(run.systemctl("start"), [])

    def test_start_is_refused_with_a_kill_file_and_never_removes_it(self):
        (self.bn_state / "KILL").write_text("x")
        code, out, run = self._start()
        self.assertEqual(code, 1)
        self.assertIn("KILL", out)
        self.assertTrue((self.bn_state / "KILL").exists())
        self.assertEqual(run.systemctl("start"), [])

    def test_start_is_refused_without_a_unit(self):
        (self.ct / "config.nounit.toml").write_text(CONFIG_BN.replace("ax5m-bn", "nounit"))
        run = FakeRun()
        code, out = self.do(["start", "nounit"], run)
        self.assertEqual((code, out), (1, "refused: nounit has no installed unit"))
        self.assertEqual(run.systemctl("start"), [])

    def test_start_is_refused_when_the_lock_is_held(self):
        with open(self.bn_state / "instance.lock", "w") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            code, out, run = self._start()
        self.assertEqual(code, 1)
        self.assertIn("instance lock held", out)
        self.assertEqual(run.systemctl("start"), [])

    def test_start_failure_reports_the_exit_code(self):
        run = FakeRun()
        base = run.__call__

        def failing(argv, **kw):
            if argv[:2] == [ctl.SYSTEMCTL, "start"]:
                return Result(5)
            return base(argv, **kw)
        code, out = self.do(["start", "ax5m-bn"], failing)
        self.assertEqual(code, 1)
        self.assertIn("exited 5", out)

    def _stop(self, argv, caps_pid):
        if caps_pid is not None:
            (self.bn_state / "CONTROL.json").write_text(json.dumps(dict(pid=caps_pid, stop_modes=["leave", "cancel", "close"])))
        seen = []

        def at_stop(argv_):
            if argv_[:2] == [ctl.SYSTEMCTL, "stop"]:
                p = self.bn_state / "STOP_MODE"
                seen.append(p.read_text().strip() if p.exists() else None)
        run = FakeRun(dict([(BN_UNIT, "active")]), on_call=at_stop)
        code, out = self.do(argv, run)
        return code, out, seen, run

    def test_stop_writes_the_mode_the_running_bot_reads(self):
        for flag, mode in (("--leave-orders", "leave"), ("--cancel-pending", "cancel"), ("--close-positions", "close")):
            with self.subTest(mode=mode):
                code, out, seen, run = self._stop(["stop", "ax5m-bn", flag], caps_pid=4242)
                self.assertEqual((code, seen), (0, [mode]), out)
                self.assertFalse((self.bn_state / "STOP_MODE").exists())        # never left behind
                self.assertEqual(run.bot_calls(), [])                           # the helper itself sends nothing

    def test_stop_of_a_process_without_stop_modes_refuses_leave(self):
        code, out, seen, run = self._stop(["stop", "ax5m-bn"], caps_pid=999)         # stale CONTROL.json
        self.assertEqual(code, 1)
        self.assertIn("predates stop modes", out)
        self.assertEqual(run.systemctl("stop"), [])
        code, out, seen, run = self._stop(["stop", "ax5m-bn", "--close-positions"], caps_pid=None)
        self.assertEqual((code, seen), (0, [None]), out)                           # plain stop = its default close

    def test_flatten_running_restarts_through_a_close_stop(self):
        code, out, seen, run = self._stop(["flatten", "ax5m-bn"], caps_pid=4242)
        self.assertEqual((code, seen), (0, ["close"]), out)
        self.assertEqual(len(run.systemctl("start")), 1)

    def test_flatten_stopped_runs_the_bots_flatten_with_its_config(self):
        run = FakeRun(bot=dict(flatten=Result(0, "flat: all own positions closed")))
        code, out = self.do(["flatten", "ax5m-bn"], run)
        self.assertEqual(code, 0, out)
        [argv] = run.bot_calls()
        self.assertEqual(argv[1:], ["--config", str((self.ct / "config.5m-bn.toml").resolve()), "flatten"])
        self.assertNotIn("all own positions", out)                      # the bot's output is not relayed
        run = FakeRun(bot=dict(flatten=Result(1, "NOT FLAT")))
        self.assertEqual(self.do(["flatten", "ax5m-bn"], run)[0], 1)

    def test_delete_refused_with_open_positions_or_pending_orders_at_the_broker(self):
        for counts in (dict(positions=1, orders=0), dict(positions=0, orders=2)):
            with self.subTest(counts=counts):
                run = FakeRun(bot=dict([("open-count", Result(0, json.dumps(counts) + "\n"))]))
                code, out = self.do(["delete", "ax5m-bn"], run)
                self.assertEqual(code, 1)
                self.assertIn("at the broker", out)
                self.assertTrue((self.ct / "config.5m-bn.toml").exists() and self.bn_state.exists())
                self.assertFalse(self.archive.exists())
                self.assertEqual(run.systemctl("disable"), [])

    def test_delete_refused_when_the_broker_count_is_unavailable(self):
        make_journal(self.bn_state, [(10026, "OPEN")])
        for res in (Result(1, "open-count failed"), Result(0, "no json here"), Result(3, "SAFE mode")):
            run = FakeRun(bot=dict([("open-count", res)]))
            code, out = self.do(["delete", "ax5m-bn"], run)
            self.assertEqual(code, 1)
            self.assertIn("cannot confirm", out)
            self.assertFalse(self.archive.exists())

    def test_delete_refused_while_running(self):
        run = FakeRun(dict([(BN_UNIT, "active")]), bot=dict([("open-count", Result(0, '{"positions": 0, "orders": 0}'))]))
        code, out = self.do(["delete", "ax5m-bn"], run)
        self.assertEqual(code, 1)
        self.assertIn("running", out)
        self.assertEqual(run.bot_calls(), [])

    def test_delete_check_and_delete_archive_everything(self):
        zero = Result(0, 'connecting\n{"orders": 0, "positions": 0}\n')
        run = FakeRun(bot=dict([("open-count", zero)]))
        code, out = self.do(["delete-check", "ax5m-bn"], run)
        self.assertEqual(code, 0, out)
        self.assertFalse(self.archive.exists())                          # check only
        code, out = self.do(["delete", "ax5m-bn"], run)
        self.assertEqual(code, 0, out)
        [dest] = list(self.archive.iterdir())
        self.assertTrue(re.match(r"^ax5m-bn-\d{8}T\d{6}Z$", dest.name), dest.name)
        self.assertEqual(stat.S_IMODE(os.stat(self.archive).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(dest).st_mode), 0o700)
        self.assertTrue((dest / "config" / "config.5m-bn.toml").is_file())
        self.assertTrue((dest / "state" / "autotrade.db").is_file())
        self.assertTrue((dest / "logs" / "autotrade.jsonl").is_file())
        self.assertTrue((dest / "unit" / BN_UNIT).is_file())
        self.assertFalse((self.ct / "config.5m-bn.toml").exists() or self.bn_state.exists())
        self.assertFalse((self.units / BN_UNIT).exists())
        self.assertTrue((self.ct / "state" / "autotrade.db").is_file())   # the default instance is untouched
        self.assertEqual([c[1] for c in run.calls if c[0] == ctl.SYSTEMCTL and c[1] != "show"],
                         ["disable", "daemon-reload", "reset-failed"])
        self.assertNotIn("ax5m-bn", ctl.discover(self.ct, self.units))

    # -- the default instance (ax5m, config.toml, ctrader-autotrade.service): top-level files only --
    ZERO = Result(0, '{"orders": 0, "positions": 0}\n')

    def default_files(self):
        st, lg = self.ct / "state", self.ct / "logs"
        for n in ("autotrade.db-wal", "autotrade.db-shm", "CONTROL.json", "INSTANCE.json", "instance.lock",
                  "kill_2026-11-20.json", "other.txt"):
            (st / n).write_text("x")
        (lg / "autotrade.jsonl").write_text("{}\n")
        (st / "link").symlink_to(st / "other.txt")
        (st / "ax1m").mkdir()                                            # a sub-directory that is not an instance's
        (st / "ax1m" / "autotrade.db").write_text("keep")

    def test_default_delete_check_is_read_only(self):
        run = FakeRun(bot=dict([("open-count", self.ZERO)]))
        code, out = self.do(["delete-check", "ax5m"], run)
        self.assertEqual(code, 0, out)
        self.assertFalse(self.archive.exists())
        self.assertTrue((self.ct / "config.toml").exists())

    def test_default_delete_archives_only_its_own_top_level_files(self):
        self.default_files()
        run = FakeRun(bot=dict([("open-count", self.ZERO)]))
        code, out = self.do(["delete", "ax5m"], run)
        self.assertEqual(code, 0, out)
        [dest] = list(self.archive.iterdir())
        self.assertTrue(re.match(r"^ax5m-\d{8}T\d{6}Z$", dest.name), dest.name)
        self.assertTrue((dest / "config" / "config.toml").is_file())
        self.assertTrue((dest / "unit" / "ctrader-autotrade.service").is_file())
        self.assertEqual(sorted(p.name for p in (dest / "state").iterdir()),
                         ["CONTROL.json", "INSTANCE.json", "autotrade.db", "autotrade.db-shm", "autotrade.db-wal",
                          "instance.lock", "kill_2026-11-20.json", "other.txt"])
        self.assertEqual([p.name for p in (dest / "logs").iterdir()], ["autotrade.jsonl"])
        self.assertEqual(stat.S_IMODE(os.stat(dest / "state").st_mode), 0o700)
        # nothing else moved: the other instances' dirs, the sub-directories and the symlink stay
        self.assertFalse((self.ct / "config.toml").exists() or (self.units / "ctrader-autotrade.service").exists())
        self.assertEqual(sorted(p.name for p in (self.ct / "state").iterdir()), ["ax1m", "ax5m-bn", "link"])
        self.assertTrue((self.ct / "state" / "ax1m" / "autotrade.db").is_file())
        self.assertTrue((self.bn_state / "autotrade.db").is_file())
        self.assertTrue((self.ct / "logs" / "ax5m-bn" / "autotrade.jsonl").is_file())
        self.assertTrue((self.ct / "config.5m-bn.toml").is_file())
        self.assertEqual([c[1] for c in run.calls if c[0] == ctl.SYSTEMCTL and c[1] != "show"],
                         ["disable", "daemon-reload", "reset-failed"])
        found = ctl.discover(self.ct, self.units)
        self.assertEqual(sorted(found), ["ax5m-bn"])
        # the other instance still deletes normally afterwards
        self.assertEqual(self.do(["delete-check", "ax5m-bn"], run)[0], 0)

    def test_default_delete_keeps_the_same_preconditions(self):
        default_unit = "ctrader-autotrade.service"
        run = FakeRun(dict([(default_unit, "active")]), bot=dict([("open-count", self.ZERO)]))
        code, out = self.do(["delete", "ax5m"], run)
        self.assertEqual((code, "running" in out), (1, True))
        import fcntl
        fh = open(self.ct / "state" / "instance.lock", "w")
        self.addCleanup(fh.close)
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        code, out = self.do(["delete", "ax5m"], FakeRun(bot=dict([("open-count", self.ZERO)])))
        self.assertEqual((code, "lock held" in out), (1, True))
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        for counts in (dict(positions=1, orders=0), dict(positions=0, orders=1)):
            code, out = self.do(["delete", "ax5m"], FakeRun(bot=dict([("open-count", Result(0, json.dumps(counts)))])))
            self.assertEqual((code, "at the broker" in out), (1, True))
        code, out = self.do(["delete", "ax5m"], FakeRun(bot=dict([("open-count", Result(1, ""))])))
        self.assertEqual((code, "cannot confirm" in out), (1, True))
        self.assertFalse(self.archive.exists())
        self.assertTrue((self.ct / "config.toml").exists() and (self.units / default_unit).exists())

    def test_default_delete_refused_when_another_instance_shares_its_dir(self):
        (self.ct / "config.dup.toml").write_text(CONFIG_BN.replace("ax5m-bn", "dup").replace("state/dup", "state"))
        code, out = self.do(["delete", "ax5m"], FakeRun(bot=dict([("open-count", self.ZERO)])))
        self.assertEqual(code, 1)
        self.assertIn("shares a state or log dir", out)
        self.assertFalse(self.archive.exists())

    def test_deleted_default_stays_reserved(self):
        run = FakeRun(bot=dict([("open-count", self.ZERO)]))
        self.assertEqual(self.do(["delete", "ax5m"], run)[0], 0)
        self.assertNotIn("ax5m", ctl.discover(self.ct, self.units))
        self.assertTrue({"ax5m", "axq-poc4h-v1"} <= set(ctl.RESERVED_NAMES))
        from admin_app import deploy
        self.assertTrue({"ax5m", "axq-poc4h-v1"} <= deploy.taken_names(self.ct, self.units))
        self.assertEqual(set(ctl.RESERVED_NAMES), set(deploy.dc().RESERVED_NAMES))
        for name in ("ax5m", "axq-poc4h-v1"):
            self.assertIn("reserved", self.do_deploy(name)[1])

    def do_deploy(self, name):
        stg = self.ct / "staging"
        stg.mkdir(exist_ok=True)
        (stg / f"{name}.toml").write_text("x")
        # reserved names are refused before the staged file is read
        return self.ctl_obj(FakeRun()).do(ctl.parse_args(["deploy", name]))

    def test_log_line_has_action_instance_outcome_only(self):
        log = Path(self.tmp.name) / "log" / "autotrade-ctl.log"
        ctl.log_outcome("pause", "ax5m-bn", "paused:\n PAUSE written", log, now=lambda: 0)
        self.assertEqual(log.read_text(), "1970-01-01T00:00:00Z action=pause instance=ax5m-bn outcome=paused: PAUSE written\n")


class RouteTests(Tree):
    def setUp(self):
        super().setUp()
        users = Path(self.tmp.name) / "users.json"
        users.write_text(json.dumps(dict(admin=auth.make_record(PASSWORD))))
        self.show = FakeRun()
        self.helper = FakeRun()
        self.app = create_app(dict(secret_key="test-key", token_dir=self.tmp.name, users_path=str(users),
                                   creds_path="/nonexistent", status_secret="x", instances_ct_dir=self.ct,
                                   instances_unit_dir=self.units, systemctl_run=self.show, helper_run=self.helper))
        self.c = self.app.test_client()

    def login(self):
        r = self.c.post("/admin/login", data=dict(username="admin", password=PASSWORD), base_url=HOST)
        self.assertEqual(r.status_code, 302)

    def csrf(self):
        r = self.c.get("/admin/instances", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        return re.search(r'name="csrf" value="([^"]+)"', r.get_data(as_text=True)).group(1)

    def post(self, url, **data):
        return self.c.post(url, data=data, base_url=HOST)

    def test_page_shows_start_for_a_stopped_bot_and_stop_for_a_running_one(self):
        self.login()
        for state, want, absent in (("inactive", "/ax5m-bn/start", "/ax5m-bn/stop"),
                                    ("active", "/ax5m-bn/stop", "/ax5m-bn/start")):
            with self.subTest(state=state):
                self.show.states[BN_UNIT] = state
                html = self.c.get("/admin/instances", base_url=HOST).get_data(as_text=True)
                self.assertIn(want, html)
                self.assertNotIn(absent, html)

    def test_start_post_runs_the_helper(self):
        self.login()
        r = self.post("/admin/instances/ax5m-bn/start", csrf=self.csrf())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.helper.calls, [[instances.SUDO, "-n", instances.HELPER, "start", "ax5m-bn"]])

    def test_page_renders_the_signal_source_label(self):
        (self.ct / "config.sig.toml").write_text(CONFIG_SIG)
        (self.ct.parent / "deploy").mkdir()
        (self.ct.parent / "deploy" / "ctrader_streams.toml").write_text(
            '[[stream]]\nbroker = "icmarketssc"\naccount = "48449283"\nsymbol_id = 114\nname = "BTCUSD"\n')
        self.login()
        with mock.patch.object(ctl, "STREAMS_LOCAL", self.ct.parent / "none.toml"):
            html = self.c.get("/admin/instances", base_url=HOST).get_data(as_text=True)
        self.assertIn("icmarketssc-BTCUSD, binance-ETHUSDT, ?-XAUUSD (account 11111111 id 41)", html)

    def test_login_required(self):
        r = self.c.get("/admin/instances", base_url=HOST)
        self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"))
        for url in ("/admin/instances/ax5m-bn/pause", "/admin/instances/ax5m-bn/stop", "/admin/instances/ax5m-bn/delete"):
            r = self.post(url, csrf="anything", orders="close", confirm_name="ax5m-bn")
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/admin/login"), url)
        self.assertEqual(self.helper.calls, [])

    def test_post_needs_the_session_csrf_token(self):
        self.login()
        for data in (dict(), dict(csrf="wrong")):
            r = self.post("/admin/instances/ax5m-bn/pause", **data)
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.helper.calls, [])
        r = self.post("/admin/instances/ax5m-bn/pause", csrf=self.csrf())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.helper.calls, [[instances.SUDO, "-n", instances.HELPER, "pause", "ax5m-bn"]])
        kw = self.helper.kwargs[0]
        self.assertEqual((kw["shell"], kw["timeout"]), (False, 60))
        self.assertIn("ok", r.get_data(as_text=True))                       # the helper's one-line outcome

    def test_actions_are_post_only(self):
        self.login()
        r = self.c.get("/admin/instances/ax5m-bn/pause", base_url=HOST)
        self.assertEqual(r.status_code, 405)
        self.assertEqual(self.helper.calls, [])

    def test_stop_form_choice_becomes_the_helper_flag(self):
        self.login()
        tok = self.csrf()
        for choice, flag in (("leave", "--leave-orders"), ("cancel", "--cancel-pending"), ("close", "--close-positions")):
            self.post("/admin/instances/ax5m-bn/stop", csrf=tok, orders=choice)
            self.assertEqual(self.helper.calls[-1][-2:], ["ax5m-bn", flag])
        self.post("/admin/instances/ax5m-bn/stop", csrf=tok)
        self.assertEqual(self.helper.calls[-1][-1], "--leave-orders")              # default: leave
        n = len(self.helper.calls)
        self.assertEqual(self.post("/admin/instances/ax5m-bn/stop", csrf=tok, orders="rm").status_code, 400)
        self.assertEqual(len(self.helper.calls), n)

    def test_unknown_instance_or_action_is_404_without_helper(self):
        self.login()
        tok = self.csrf()
        self.assertEqual(self.post("/admin/instances/ghost/pause", csrf=tok).status_code, 404)
        self.assertEqual(self.post("/admin/instances/ax5m-bn/delete-check", csrf=tok).status_code, 404)
        self.assertEqual(self.post("/admin/instances/ax5m-bn/shell", csrf=tok).status_code, 404)
        self.assertEqual(self.helper.calls, [])

    def test_delete_needs_the_typed_name(self):
        self.login()
        tok = self.csrf()
        r = self.c.get("/admin/instances/ax5m-bn/delete", base_url=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertIn("confirm_name", r.get_data(as_text=True))
        self.assertEqual(self.post("/admin/instances/ax5m-bn/delete", csrf=tok, confirm_name="ax5m").status_code, 400)
        self.assertEqual(self.helper.calls, [])
        self.post("/admin/instances/ax5m-bn/delete", csrf=tok, confirm_name="ax5m-bn")
        self.assertEqual(self.helper.calls, [[instances.SUDO, "-n", instances.HELPER, "delete", "ax5m-bn"]])

    def test_delete_is_disabled_with_the_reason_when_the_journal_shows_trades_or_orders(self):
        make_journal(self.bn_state, [(10026, "OPEN"), (10029, "PENDING_NEW")])
        self.login()
        page = self.c.get("/admin/instances", base_url=HOST).get_data(as_text=True)
        self.assertIn("1 open position(s), 1 pending order(s)", page)
        self.assertIn("closes 1 positions and cancels 1 pending orders", page)
        r = self.c.get("/admin/instances/ax5m-bn/delete", base_url=HOST)
        self.assertEqual(r.status_code, 409)
        self.assertNotIn("confirm_name", r.get_data(as_text=True))
        self.assertNotIn("default instance", page)                           # ax5m is deletable like the others

    def test_helper_timeout_and_failure_are_one_line(self):
        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 60)
        ok, line = instances.run_helper(["x"], slow)
        self.assertFalse(ok)
        self.assertIn("60 s", line)
        ok, line = instances.run_helper(["x"], lambda a, **k: Result(1, ""))
        self.assertFalse(ok)
        ok, line = instances.run_helper(["x"], lambda a, **k: Result(1, "noise\nrefused: busy\n"))
        self.assertEqual((ok, line), (False, "refused: busy"))


if __name__ == "__main__":
    unittest.main()

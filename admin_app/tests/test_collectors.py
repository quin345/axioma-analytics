"""Collector controls for the admin app (admin_app/collectors.py): fixed argv and the listing. Fakes only."""
import json
import subprocess
import unittest

from admin_app import collectors, instances


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


class ArgvTests(unittest.TestCase):
    def test_list(self):
        self.assertEqual(collectors.list_argv(), ["/usr/bin/sudo", "-n", "/usr/local/sbin/collector-ctl", "list"])

    def test_create(self):
        self.assertEqual(collectors.create_argv("48449283", "demo", "icmarketssc", [("ETHUSD", 2), ("XAUUSD.pro", 41)]),
                         ["/usr/bin/sudo", "-n", "/usr/local/sbin/collector-ctl", "create", "48449283", "demo",
                          "icmarketssc", "ETHUSD:2", "XAUUSD.pro:41"])

    def test_create_rejects(self):
        ok = ("48449283", "demo", "icmarketssc", [("ETHUSD", 2)])
        for i, bad in ((0, "1\n"), (0, "0"), (0, "../1"), (0, 5), (1, "paper"), (1, "Demo"),
                       (2, "a"), (2, "Ab"), (2, "x;y"), (2, "x\n"),
                       (3, []), (3, [("A", 1)] * 2), (3, [(f"S{i}", i + 1) for i in range(5)]),
                       (3, [("A;b", 1)]), (3, [("A\n", 1)]), (3, [("A", 0)]), (3, [("A", True)]),
                       (3, [("A", "1")]), (3, [("", 1)]), (3, [("A" * 25, 1)]), (3, ["AB"]), (3, "A:1")):
            args = list(ok)
            args[i] = bad
            with self.subTest(i=i, bad=bad), self.assertRaises(ValueError):
                collectors.create_argv(*args)

    def test_action(self):
        self.assertEqual(collectors.action_argv("stop", "icmarketssc-48449283-ETHUSD"),
                         ["/usr/bin/sudo", "-n", "/usr/local/sbin/collector-ctl", "stop", "icmarketssc-48449283-ETHUSD"])
        for action, inst in (("list", "icmarketssc-1-A"), ("create", "icmarketssc-1-A"), ("stop", "icmarketssc-1-A\n"),
                             ("start", "../x"), ("remove", "x-1"), ("stop", None)):
            with self.subTest(action=action, inst=inst), self.assertRaises(ValueError):
                collectors.action_argv(action, inst)

    def test_helper_patterns_equal_the_helpers(self):
        import importlib.util
        from pathlib import Path
        src = Path(__file__).resolve().parents[2] / "ctrader_collector" / "ops" / "collector_ctl.py"
        spec = importlib.util.spec_from_file_location("collector_ctl_for_patterns", src)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for name in ("ACCOUNT_RE", "BROKER_RE", "SYMBOL_RE", "INSTANCE_RE"):
            self.assertEqual(getattr(collectors, name).pattern, getattr(mod, name).pattern, name)
        self.assertEqual(collectors.HELPER, "/usr/local/sbin/collector-ctl")

    def test_run_helper_accepts_the_argv(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            return Result(0, "created x (active)\n")
        argv = collectors.create_argv("1", "demo", "xx", [("A", 1)])
        self.assertEqual(instances.run_helper(argv, run, timeout=collectors.CREATE_TIMEOUT_S),
                         (True, "created x (active)"))
        self.assertEqual(calls[0][1]["timeout"], 60)
        self.assertFalse(calls[0][1]["shell"])


class ListTests(unittest.TestCase):
    ROW = dict(instance="icmarketssc-48449283-XAUUSD", account="48449283", host="demo", broker="icmarketssc",
               symbol="XAUUSD", sink="bus", active=True, sub="running", enabled=True, backfill=True)

    def listing(self, rows):
        return Result(0, json.dumps(dict(collectors=rows)) + "\n")

    def test_rows_and_by_account(self):
        seen = []

        def run(argv, **kw):
            seen.append((argv, kw))
            return self.listing([self.ROW, dict(self.ROW, instance="icmarketssc-48449283-BTCUSD", symbol="BTCUSD",
                                                backfill=False),
                                 dict(self.ROW, instance="icmarketssc-2-BTCUSD", account="2")])
        rows = collectors.list_collectors(run)
        self.assertEqual(seen[0][0], collectors.list_argv())
        self.assertEqual(seen[0][1]["timeout"], collectors.LIST_TIMEOUT_S)
        by = collectors.by_account(rows)
        self.assertEqual(sorted(by), ["2", "48449283"])
        self.assertEqual([r["instance"] for r in by["48449283"]],
                         ["icmarketssc-48449283-XAUUSD", "icmarketssc-48449283-BTCUSD"])

    def test_unavailable_is_none(self):
        def raises(exc):
            def run(argv, **kw):
                raise exc
            return run
        for run in (raises(FileNotFoundError()), raises(PermissionError()),
                    raises(subprocess.TimeoutExpired("x", 1)),
                    lambda argv, **kw: Result(1, ""), lambda argv, **kw: Result(0, "not json"),
                    lambda argv, **kw: Result(0, ""), lambda argv, **kw: Result(0, "[]"),
                    lambda argv, **kw: Result(0, '{"collectors": 5}'),
                    lambda argv, **kw: Result(0, '{"collectors": ["x"]}'),
                    lambda argv, **kw: self.listing([dict(self.ROW, instance="../evil")])):
            self.assertIsNone(collectors.list_collectors(run))
        self.assertIsNone(collectors.by_account(None))
        self.assertEqual(collectors.by_account([]), {})


if __name__ == "__main__":
    unittest.main()

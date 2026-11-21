"""BACKFILL_QDB auto default (P9): unset = write QuestDB ct_tick only while the table still exists."""
from unittest import mock

from tools.ctrader_backfill import sinks
from tools.ctrader_backfill.sinks import qdb_enabled


def boom(_url):
    raise ConnectionError("down")


def test_explicit_values_win_over_the_probe():
    never = mock.Mock(side_effect=AssertionError("probe must not run"))
    for v, want in (("0", False), ("off", False), ("", False), ("1", True), ("yes", True)):
        assert qdb_enabled("http://x", env=dict(BACKFILL_QDB=v), probe=never) is want


def test_unset_follows_the_table():
    assert qdb_enabled("http://x", env=dict(), probe=lambda u: True) is True
    assert qdb_enabled("http://x", env=dict(), probe=lambda u: False) is False


def test_unset_and_questdb_down_is_off():
    assert qdb_enabled("http://x", env=dict(), probe=boom) is False


def test_build_sinks_fabric_only_when_ct_tick_is_gone():
    with mock.patch.dict("os.environ", dict(BACKFILL_FABRIC="1"), clear=False), \
            mock.patch.dict("os.environ", clear=False) as env, \
            mock.patch.object(sinks, "_qdb_has_tick", return_value=False), \
            mock.patch("tools.fabric_sink.config.load_config", return_value=object()), \
            mock.patch("tools.fabric_sink.db.Fabric", return_value=object()):
        env.pop("BACKFILL_QDB", None)
        s = sinks.build_sinks("http://x")
    assert [x.name for x in s.sinks] == ["fabric"]


def test_probe_queries_tables_for_ct_tick():
    resp = mock.Mock()
    resp.json.return_value = dict(dataset=[["ct_tick"]])
    with mock.patch("requests.get", return_value=resp) as get:
        assert sinks._qdb_has_tick("http://q:9000/") is True
    url = get.call_args.args[0]
    assert url == "http://q:9000/exec" and "ct_tick" in get.call_args.kwargs["params"]["query"]
    resp.json.return_value = dict(dataset=[])
    with mock.patch("requests.get", return_value=resp):
        assert sinks._qdb_has_tick("http://q:9000") is False

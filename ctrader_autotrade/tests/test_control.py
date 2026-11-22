"""Operator stop modes (autotrade/control.py) and the read-only open-count."""
import json

from autotrade import control
from autotrade.__main__ import build_parser
from autotrade.config import Settings
from autotrade.execution import BrokerOrder, BrokerPosition
from autotrade.runner import Bot
from autotrade.types import Side


class _FakeBot:
    def __init__(self, state_dir):
        self.settings = Settings(state_dir=str(state_dir))
        self.calls = []

    def shutdown(self, reason, **kw):
        self.calls.append((reason, kw))
        return "deferred"


def _signal(tmp_path, mode_text=None):
    if mode_text is not None:
        (tmp_path / control.STOP_MODE_FILE).write_text(mode_text + "\n")
    bot = _FakeBot(tmp_path)
    assert Bot.shutdown_on_signal(bot) == "deferred"
    assert not (tmp_path / control.STOP_MODE_FILE).exists()      # consumed: never applies twice
    return bot.calls


def test_no_stop_mode_keeps_the_default_shutdown(tmp_path):
    assert _signal(tmp_path) == [("signal", dict())]


def test_leave_sends_nothing_to_the_broker(tmp_path):
    assert _signal(tmp_path, "leave") == [("signal_leave", dict(flatten=False, orders=False))]


def test_cancel_cancels_resting_orders_only(tmp_path):
    assert _signal(tmp_path, "cancel") == [("signal_cancel", dict(flatten=False, orders=True))]


def test_close_flattens(tmp_path):
    assert _signal(tmp_path, "close") == [("signal_close", dict(flatten=True, orders=True))]


def test_unknown_stop_mode_is_ignored_and_removed(tmp_path):
    assert _signal(tmp_path, "rm -rf") == [("signal", dict())]


def test_caps_and_clear(tmp_path):
    control.write_caps(tmp_path, 4242)
    caps = json.loads((tmp_path / control.CAPS_FILE).read_text())
    assert caps["pid"] == 4242 and caps["stop_modes"] == ["leave", "cancel", "close"]
    (tmp_path / control.STOP_MODE_FILE).write_text("leave")
    control.clear_stop_mode(tmp_path)
    control.clear_stop_mode(tmp_path)                            # missing file: no error
    assert not (tmp_path / control.STOP_MODE_FILE).exists()


def test_own_open_counts_skips_foreign_and_protective_stops():
    s = Settings(instance_name="ax1m", instance_timeframe="1m", state_dir="state/ax1m", log_dir="logs/ax1m")
    pos = [BrokerPosition(1, 41, Side.BUY, 200, 2000.0, "ax1m", 1),
           BrokerPosition(2, 41, Side.BUY, 200, 2000.0, "ax5m", 1),
           BrokerPosition(3, 41, Side.BUY, 200, 2000.0, None, 1)]
    orders = [BrokerOrder(10, 41, Side.SELL, 200, None, "ax1m", "STOP_LOSS_TAKE_PROFIT", None, None, 1),
              BrokerOrder(11, 41, Side.BUY, 200, "ax1m-XAUUSD-1-E", "ax1m", "LIMIT", None, 1.0, None),
              BrokerOrder(12, 41, Side.BUY, 200, "ax5m-XAUUSD-1-E", "ax5m", "LIMIT", None, 1.0, None)]
    assert control.own_open_counts(pos, orders, s.owns_label) == dict(positions=1, orders=1)


def test_open_count_command_exists():
    args = build_parser().parse_args(["--config", "config.1m.toml", "open-count"])
    assert args.cmd == "open-count"

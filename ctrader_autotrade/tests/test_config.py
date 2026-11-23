import logging
import pickle
from pathlib import Path

import pytest

from autotrade import config
from shipped import SHIPPED_DIR
from autotrade.config import ConfigError, Settings, load
from tests.conftest import SECRET_VALUES

REAL_TOML = SHIPPED_DIR / "config.toml"


def test_account_alias_trader_spelling(make_env):
    env = make_env(ctidTradeAccountId=None, ctidTraderAccountId="777")
    assert load(env, REAL_TOML).secrets.account_id == 777


def test_account_both_same_ok(make_env):
    env = make_env(ctidTraderAccountId="12345")
    assert load(env, REAL_TOML).secrets.account_id == 12345


def test_account_conflict(make_env):
    env = make_env(ctidTraderAccountId="999")
    with pytest.raises(ConfigError, match="differ"):
        load(env, REAL_TOML)


@pytest.mark.parametrize("name", ["clientID", "clientSecret", "access_token"])
def test_missing_required(make_env, name):
    with pytest.raises(ConfigError, match=name):
        load(make_env(**{name: None}), REAL_TOML)


def test_missing_account(make_env):
    with pytest.raises(ConfigError, match="ctidTradeAccountId"):
        load(make_env(ctidTradeAccountId=None), REAL_TOML)


def test_refresh_optional(make_env):
    assert load(make_env(refresh_token=None), REAL_TOML).secrets.refresh_token is None


def test_quotes_stripped(make_env):
    s = load(make_env(), REAL_TOML).secrets
    assert s.client_id == SECRET_VALUES["clientID"]


def test_secrets_never_in_repr_str_log(make_env, caplog):
    s = load(make_env(), REAL_TOML)
    caplog.set_level(logging.DEBUG)
    logging.getLogger("x").info("%s %r %s", s.secrets, s.secrets, s)
    text = repr(s) + str(s) + repr(s.secrets) + str(s.secrets) + caplog.text + f"{s.secrets}"
    for v in SECRET_VALUES.values():
        assert v not in text
    assert "12345" not in text
    with pytest.raises(TypeError):
        pickle.dumps(s.secrets)


def test_toml_defaults(make_env):
    s = load(make_env(), REAL_TOML)
    assert s.symbols == ["XAUUSD", "BTCUSD"]
    assert "GOLD" in s.aliases["XAUUSD"] and "BITCOIN" in s.aliases["BTCUSD"]
    assert (s.host, s.port) == ("demo.ctraderapi.com", 5035)
    assert (s.entry_z, s.vol_shrink_z, s.confirm_range, s.exec) == (1.0, 2.0, "off", "taker")
    assert (s.reject_breaker_count, s.reject_breaker_window_min) == (3, 10)
    assert s.order_label == "ax5m" and s.own_labels == {"ax5m", "axq-poc4h-v1"} and s.instance_timeframe == "5m"
    assert s.warmup_hours == 9 and not s.instance_claim_unlabelled
    assert (s.daily_loss_pct, s.daily_loss_bps, s.kill_daily_max_loss) == (0, 0, 0)   # daily limits off (2026-11-20)
    d = Settings()
    for f in ("entry_z", "stop_k", "max_positions", "stale_s", "close_on_shutdown", "grace_s"):
        assert getattr(s, f) == getattr(d, f)


def test_missing_toml_is_an_error(make_env, tmp_path):
    # a stale --config (e.g. a cron line of an instance deleted from the admin page) must not run on defaults
    with pytest.raises(ConfigError, match="config file not found: missing.toml"):
        load(make_env(), tmp_path / "missing.toml")


def test_live_host_refused(make_env, make_toml):
    toml = make_toml('host = "live.ctraderapi.com"\n')
    with pytest.raises(ConfigError, match="refused"):
        load(make_env(), toml)
    with pytest.raises(ConfigError, match="refused"):
        load(make_env(), REAL_TOML, overrides={"host": "live.ctraderapi.com"})
    assert load(make_env(), toml, allow_live_host=True).host == "live.ctraderapi.com"


def test_overrides(make_env, make_toml):
    toml = make_toml("[strategy]\nentry_z = 1.5\n")
    assert load(make_env(), toml).entry_z == 1.5
    s = load(make_env(), toml, overrides={"entry_z": 0.8, "exec": "maker"})
    assert (s.entry_z, s.exec) == (0.8, "maker")


def test_unknown_setting(make_env, make_toml):
    with pytest.raises(ConfigError, match="unknown"):
        load(make_env(), make_toml("bogus = 1\n"))


def test_data_source_defaults_and_toml(make_env):
    s = load(make_env(), REAL_TOML)
    # shipped config.toml: QuestDB (auto) 2026-11-22, QuestDB only with the 48449283 signal streams 2026-11-23; the
    # code default stays kql
    assert s.data_source == "questdb" and Settings().data_source == "kql"
    assert s.signal == {"XAUUSD": {"venue": "ctrader", "account": "48449283", "symbol_id": 41}, "BTCUSD": {"venue": "ctrader", "account": "48449283", "symbol_id": 114}}
    assert (s.data_grace_s, s.data_retries, s.data_deadline_s, s.data_freshness_s, s.data_gap_max_s) == (3, 3, 10, 15, 60)
    assert s.data_env_path() == Path(config.ROOT).parent / ".env"
    with pytest.raises(ConfigError, match="needs data.source"):       # a [signal] table needs a pull source
        load(make_env(), REAL_TOML, overrides={"data": {"source": "ctrader", "shadow": ""}})


@pytest.mark.parametrize("text,match", [
    ('[data]\nsource = "kusto"\n', "data.source"),
    ("[data]\nfreshness_s = 0\n", "data.freshness_s"),
    ("[data]\nretries = -1\n", "data.retries"),
    ("[data]\ngrace_s = 5\ndeadline_s = 4\n", "grace_s must be below"),
    ("[data]\ndeadline_s = 12\n", "backstop"),            # strategy grace_s 2 + EXIT_BACKSTOP_S 10
    ("[data]\nbogus = 1\n", "unknown"),
])
def test_data_source_validation(make_env, make_toml, text, match):
    with pytest.raises(ConfigError, match=match):
        load(make_env(), make_toml(text))


def test_default_config_missing_is_a_clear_error(make_env, tmp_path, monkeypatch, capsys):
    """The default instance can be deleted (admin page): without --config the CLI must not run on empty defaults."""
    from autotrade.__main__ import main
    monkeypatch.setattr(config, "ROOT", tmp_path)          # a ctrader_autotrade dir without config.toml
    with pytest.raises(ConfigError, match=r"config\.toml not found; pass --config"):
        load(make_env())
    with pytest.raises(SystemExit) as ex:
        main(["--env", str(make_env()), "check"])
    assert ex.value.code == 1
    err = capsys.readouterr().err
    assert "config error: config.toml not found; pass --config" in err and "Traceback" not in err
    # an explicit --config is unaffected
    (tmp_path / "config.x.toml").write_text('symbols = ["XAUUSD"]\n')
    assert load(make_env(), tmp_path / "config.x.toml").symbols


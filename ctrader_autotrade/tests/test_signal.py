"""[signal] table: the signal of each traded symbol comes from Binance or from a collected cTrader account that
need not be the execution (.env) account. Config validation, back-compat of configs without [signal], the
SignalSource routing (collection account from the entry, symbol ids rewritten to the traded ids) and the day
report's data_symbols / signal_accounts."""
from types import SimpleNamespace

import pytest
from twisted.internet import defer

from autotrade import config
from shipped import SHIPPED_DIR
from autotrade import qdb_binance_source as qb
from autotrade.config import ConfigError, Settings
from autotrade.signal_source import SignalSource

EXEC_ACCOUNT = 12345
COLLECT = "48664595"
XAU, BTC = 1, 2                           # traded symbolIds on the execution account
SYNC = lambda fn, *a: defer.maybeDeferred(fn, *a)       # noqa: E731

HEAD = 'symbols = ["BTCUSD", "XAUUSD"]\n[data]\nsource = "{src}"\n'
BN = 'BTCUSD = { venue = "binance", symbol = "BTCUSDT" }\n'
CT = f'XAUUSD = {{ venue = "ctrader", account = "{COLLECT}", symbol_id = 41 }}\n'


def load(make_env, make_toml, src, signal):
    return config.load(make_env(), make_toml(HEAD.format(src=src) + "[signal]\n" + signal))


def test_signal_mixed_venues(make_env, make_toml):
    s = load(make_env, make_toml, "kql", BN + CT)
    assert s.signal["BTCUSD"] == {"venue": "binance", "symbol": "BTCUSDT"}
    assert s.signal["XAUUSD"] == {"venue": "ctrader", "account": COLLECT, "symbol_id": 41}
    assert s.binance_map() == {"BTCUSD": "BTCUSDT"} and list(s.signal_ctrader()) == ["XAUUSD"]
    assert s.has_binance_signal()


def test_signal_all_binance(make_env, make_toml):
    s = load(make_env, make_toml, "questdb_binance", BN + 'XAUUSD = { venue = "binance", symbol = "XAUUSDT" }\n')
    assert s.binance_map() == {"BTCUSD": "BTCUSDT", "XAUUSD": "XAUUSDT"} and s.signal_ctrader() == {}


def test_signal_account_may_be_an_integer(make_env, make_toml):
    s = load(make_env, make_toml, "auto", BN + 'XAUUSD = { venue = "ctrader", account = 48664595, symbol_id = 41 }\n')
    assert s.signal["XAUUSD"]["account"] == "48664595"


def test_no_signal_table_keeps_the_old_behaviour(make_env, make_toml):
    s = config.load(make_env(), make_toml('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\n'
                                          'binance_symbol = "BTCUSDT"\n'))
    assert s.signal is None and s.binance_map() == {"BTCUSD": "BTCUSDT"} and s.has_binance_signal()
    k = config.load(make_env(), make_toml('[data]\nsource = "kql"\n'))
    assert k.signal is None and k.binance_map() == {} and not k.has_binance_signal()
    assert config.load(make_env(), make_toml('[data]\nsource = "questdb"\n')).signal is None
    # the shipped config.toml has a [signal] table since 2026-11-23 (collection account 48449283)
    assert config.load(make_env(), SHIPPED_DIR / "config.toml").signal_ctrader()["XAUUSD"]["account"] == "48449283"


@pytest.mark.parametrize("src,signal,match", [
    ("kql", BN, "no entry for symbols entry 'XAUUSD'"),
    ("kql", BN + CT + 'ETHUSD = { venue = "binance", symbol = "ETHUSDT" }\n', "not in symbols"),
    ("kql", BN + 'XAUUSD = { venue = "kafka", symbol = "X" }\n', "venue must be"),
    ("kql", BN + 'XAUUSD = { venue = "ctrader", account = "abc", symbol_id = 41 }\n', "account must be"),
    ("kql", BN + f'XAUUSD = {{ venue = "ctrader", account = "{COLLECT}", symbol_id = 0 }}\n', "symbol_id"),
    ("kql", BN + f'XAUUSD = {{ venue = "ctrader", account = "{COLLECT}", symbol_id = "41" }}\n', "symbol_id"),
    ("kql", BN + f'XAUUSD = {{ venue = "ctrader", account = "{COLLECT}" }}\n', "symbol_id"),
    ("kql", 'BTCUSD = { venue = "binance", symbol = "btc usdt" }\n' + CT, "Binance symbol"),
    ("kql", BN + f'XAUUSD = {{ venue = "ctrader", account = "{COLLECT}", symbol_id = 41, symbol = "X" }}\n',
     "unknown keys"),
    ("ctrader", BN + CT, "needs data.source"),
    ("questdb_binance", BN + CT, "needs data.source"),
    ("kql", BN + 'XAUUSD = { venue = "binance", symbol = "XAUUSDT" }\n', "only venue = 'binance'"),
])
def test_signal_errors(make_env, make_toml, src, signal, match):
    with pytest.raises(ConfigError, match=match):
        load(make_env, make_toml, src, signal)


def test_signal_excludes_binance_symbol_keys(make_env, make_toml):
    txt = ('symbols = ["BTCUSD"]\n[data]\nsource = "questdb_binance"\nbinance_symbol = "BTCUSDT"\n'
           '[signal]\n' + BN)
    with pytest.raises(ConfigError, match="replaces data.binance_symbol"):
        config.load(make_env(), make_toml(txt))


# ---- SignalSource --------------------------------------------------------------------------------

class FakeKql:
    """KqlSource reader: remembers the requests; rows for every requested symbolId (collected ids)."""

    def __init__(self):
        self.reqs = []

    def rows(self, req):
        self.reqs.append(req)
        out = []
        for sid in req.symbol_ids:
            out.append({"row_kind": "b", "symbolId": sid, "ms": req.from_ms, "best_bid": 2000 + sid,
                        "best_ask": 2001 + sid, "events": 5})
            out.append({"row_kind": "w", "symbolId": sid, "ms": req.to_ms})
        return out


class OneBook:
    def __init__(self):
        self.seen = []

    def run(self, sql, timeout_s=None):
        self.seen.append(sql)
        if "max(ts) wm" in sql:
            return [{"wm": qb._iso(1_800_000_050_000)}]
        if sql.endswith("LIMIT 1"):
            return [{"ts": qb._iso(1_799_990_000_000)}]
        return []


def _settings():
    return Settings(symbols=["BTCUSD", "XAUUSD"], data_source="kql", secrets=SimpleNamespace(account_id=EXEC_ACCOUNT),
                    signal={"BTCUSD": {"venue": "binance", "symbol": "BTCUSDT"},
                            "XAUUSD": {"venue": "ctrader", "account": COLLECT, "symbol_id": 41}})


def test_ctrader_signal_reads_the_collection_account_not_the_env_account():
    s = _settings()
    src = SignalSource.from_settings(s, {XAU: "XAUUSD", BTC: "BTCUSD"})
    kql, book = FakeKql(), OneBook()
    for sub, _ in src.parts:
        sub._defer = SYNC
        sub._reader = book if isinstance(sub, qb.QdbBinanceSource) else kql
    got = []
    t0 = 1_800_000_000_000
    src.fetch([BTC, XAU], t0, t0 + 20_000).addCallback(got.append)
    res = got[0]
    assert [(r.account, r.symbol_ids) for r in kql.reqs] == [(COLLECT, (41,))]       # not 12345, not id 1
    assert str(EXEC_ACCOUNT) not in {r.account for r in kql.reqs}
    assert sorted(res.buckets) == [XAU, BTC]
    assert [b.symbol_id for b in res.buckets[XAU]] == [XAU]                           # rewritten to the traded id
    assert res.buckets[XAU][0].best_bid is not None and res.buckets[XAU][0].events == 5
    assert res.watermark[XAU] == t0 + 20_000 and res.watermark[BTC] == 1_800_000_050_000
    assert res.accounts[XAU] == f"ctrader:{COLLECT}" and res.accounts[BTC] == "binance:BTCUSDT"
    assert any("symbol = 'BTCUSDT'" in q for q in book.seen)


def test_signal_source_unknown_symbol_id_fails():
    src = SignalSource.from_settings(_settings(), {XAU: "XAUUSD", BTC: "BTCUSD"})
    errs = []
    src.fetch([99], 0, 10_000).addErrback(lambda f: errs.append(f.value))
    assert isinstance(errs[0], qb.QdbError)


def test_from_settings_default_account_is_still_the_env_account():
    from autotrade.kql_source import KqlSource
    from autotrade.qdb_source import QdbSource
    s = _settings()
    assert KqlSource.from_settings(s).account == str(EXEC_ACCOUNT)
    assert QdbSource.from_settings(s).account == str(EXEC_ACCOUNT)
    assert KqlSource.from_settings(s, account="777").account == "777"
    assert QdbSource.from_settings(s, account="777").account == "777"

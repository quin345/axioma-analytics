"""Strategy roles, feature parity (autotrade/roles.py, features.FeatureEngine.role_fields).

Synthetic 1-minute bars (fat-tailed returns, has_data = 0 bars, skipped slots): the live engine, appending one bar at a
time with its bounded history, gives the same role values / z as research/strategy_factory (features.build on the
whole series, strategy.signals z = rz(feature, 60, 15), backtest.sigma_bar) at every bar. Real data (fixtures
role_parity_*.csv.gz, ops/role_parity.py): the same on the bot's own Binance 1m bars, and the measured difference
between the bot's bars (10 s mid buckets) and the archive klines the research used (trade OHLC).
"""
import importlib.util
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from autotrade import _research, config, roles
from autotrade.config import Settings
from autotrade.features import FeatureEngine
from autotrade.timeframe import TF_1M
from autotrade.types import Bar

T0 = 1_795_000_020 // 60 * 60 * 1000      # a minute boundary (ms)
BARS_KEYS = ("reversal_1m", "momentum_15m", "momentum_60m", "range_reversal_60m", "vol_regime_shift")


def mkbar(sid, end_ms, c, h, lo, has=True):
    nan = float("nan")
    if not has:
        c = h = lo = nan
    return Bar(sid, datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc), bool(has), 12 if has else 0, c, h, lo, c,
               0.2, 0.2, 1e-4, 6.0, c, lo, h, 100.0, 0.0)


def synth(n, seed):
    rng = np.random.default_rng(seed)
    lp = np.log(2000.0) + np.cumsum(rng.standard_t(4, n) * 3e-4)
    c = np.exp(lp)
    h = c * np.exp(np.abs(rng.normal(0, 2e-4, n)))
    lo = c * np.exp(-np.abs(rng.normal(0, 2e-4, n)))
    has = np.ones(n, bool)
    has[rng.choice(n, n // 25, replace=False)] = False
    has[300:318] = False                      # a break longer than min_periods allows for
    skip = set(rng.choice(np.arange(20, n), n // 40, replace=False).tolist())    # slots with no bar at all
    return c, h, lo, has, skip


def research_reference(c, h, lo, has, skip, zw=60):
    """strategy_factory on the whole series: build() + rz z (strategy.signals) + backtest.sigma_bar."""
    feats, bt = _research.factory()
    n = len(c)
    m = np.arange(n, dtype="int64") + (T0 // 60_000 - 1)
    ok = has & np.array([i not in skip for i in range(n)])
    kl = pd.DataFrame(dict(close=np.where(ok, c, np.nan), high=np.where(ok, h, np.nan), low=np.where(ok, lo, np.nan),
                           volume=np.nan, tbv=np.nan, count=np.nan), index=m)
    F = feats.build(dict(m=m, kl=kl), "SYN", horizons=(), with_poc=False)
    out = pd.DataFrame(index=m)
    for k in BARS_KEYS:
        col = roles.SIGNALS[k].column
        out[k + ":v"] = F[col].to_numpy()
        out[k + ":z"] = feats.rz(F[col], zw, zw // 4).to_numpy()
    out["sigma_park"] = bt.sigma_bar(F["park"].to_numpy(float), 12, 6)
    return out


def role_settings(**kw):
    d = dict(instance_timeframe="1m", direction="reversal_1m", confirm="range_reversal_60m", confirm_mode="sign",
             journal_signals=["momentum_15m", "momentum_60m", "vol_regime_shift", "poc_reversion_60m",
                              "depth_imbalance_1pct"], stop_sigma="parkinson", size_signal="momentum_15m")
    d.update(kw)
    return Settings(**d)


def close(a, b, tol=1e-9):
    if a is None or (isinstance(a, float) and math.isnan(a)):
        return b is None or (isinstance(b, float) and math.isnan(b))
    return b is not None and not math.isnan(b) and abs(a - b) <= tol * max(1.0, abs(b))


def live_values(c, h, lo, has, skip, r, sid=7):
    eng = FeatureEngine(tf=TF_1M, roles=r)
    rows = dict()
    for i in range(len(c)):
        if i in skip:
            continue
        row = eng.append(mkbar(sid, T0 + i * 60_000, c[i], h[i], lo[i], has[i]), live=True)
        rows[i] = row
    return eng, rows


# ---- real data: tests/fixtures/role_parity_<SYMBOL>.csv.gz (ops/role_parity.py, 2026-11-21 14:00-24:00 UTC) ------

FIXTURES = config.ROOT / "tests" / "fixtures"


def _role_parity():
    spec = importlib.util.spec_from_file_location("role_parity", config.ROOT / "ops" / "role_parity.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def real(symbol):
    return pd.read_csv(FIXTURES / f"role_parity_{symbol}.csv.gz")


# measured on the fixtures (docs/STRATEGY_ARTIFACTS.md "Input differences"); the bounds leave a little room
REAL = dict(
    XAUUSDT=dict(rev_corr_z=0.9998, rng_corr_z=0.84, agreement=0.66),
    BTCUSDT=dict(rev_corr_z=0.99999, rng_corr_z=0.98, agreement=1.0),
    ETHUSDT=dict(rev_corr_z=0.99996, rng_corr_z=0.988, agreement=1.0),
)


@pytest.mark.parametrize("symbol", sorted(REAL))
def test_bot_bars_vs_archive_klines(symbol):
    c = _role_parity().compare(real(symbol), symbol)
    want = REAL[symbol]
    assert c["bars_both"] == 600
    assert abs(c["close_diff_bp"]["median"]) < 0.05 and c["close_diff_bp"]["max_abs"] < 0.5   # mid vs last trade
    assert c["bar_range_ratio_median"] < 0.8          # 6 bucket mids span less than the trades' high-low
    assert c["f_rev_1"]["corr_z"] > want["rev_corr_z"] - 1e-4
    assert c["f_range_rev_60"]["corr_z"] > want["rng_corr_z"] - 0.01
    s = c["signals"]
    assert s["opposite"] == 0 and s["agreement"] >= want["agreement"] - 0.01


@pytest.mark.parametrize("symbol", ["BTCUSDT", "XAUUSDT"])
def test_live_engine_on_real_bot_bars_equals_the_factory(symbol, make_env):
    df = real(symbol).iloc[:185]
    s = config.load(make_env(), FIXTURES / f"strategy_{dict(BTCUSDT='BTCUSDT-rev1-rng60', XAUUSDT='XAUUSDT-rng60-rev1')[symbol]}.toml")
    r = roles.resolve(s)
    eng = FeatureEngine(tf=TF_1M, roles=r)
    feats, bt = _research.factory()
    has = df["bot_has"].to_numpy(bool)
    m = df["m"].to_numpy("int64")
    kl = pd.DataFrame(dict(close=np.where(has, df.bot_close, np.nan), high=np.where(has, df.bot_high, np.nan),
                           low=np.where(has, df.bot_low, np.nan), volume=np.nan, tbv=np.nan, count=np.nan), index=m)
    F = feats.build(dict(m=m, kl=kl), symbol, horizons=(), with_poc=False)
    zd = feats.rz(F[roles.SIGNALS[r.direction].column], 60, 15).to_numpy()
    zc = feats.rz(F[roles.SIGNALS[r.confirm].column], 60, 15).to_numpy()
    sp = bt.sigma_bar(F["park"].to_numpy(float), 12, 6)
    n = 0
    for i, row in enumerate(df.itertuples()):
        f = eng.append(mkbar(9, (row.m + 1) * 60_000, row.bot_close, row.bot_high, row.bot_low, row.bot_has), live=True)
        if i >= 119:
            assert close(f.z_dir, zd[i]) and close(f.z_confirm, zc[i]) and close(f.sigma_park, sp[i]), i
            n += 1
    assert n == 66


@pytest.mark.parametrize("seed,n,journal,history", [
    (1, 370, ["momentum_15m", "momentum_60m", "vol_regime_shift", "poc_reversion_60m", "depth_imbalance_1pct"],
     241 + 60),                                # vol_regime_shift: a 241-bar feature + the 60-bar z
    (2, 250, ["momentum_60m", "poc_reversion_60m", "depth_imbalance_1pct"], 121),   # momentum_60m: 61 + 60
])
def test_live_role_values_equal_the_factory_on_synthetic_bars(seed, n, journal, history):
    c, h, lo, has, skip = synth(n, seed)
    r = roles.resolve(role_settings(journal_signals=journal))
    assert r.history_bars(TF_1M) == history
    ref = research_reference(c, h, lo, has, skip)
    eng, rows = live_values(c, h, lo, has, skip, r)
    assert eng.history == history
    checked = 0
    worst = 0.0
    for i, row in rows.items():
        if i < history - 1:                    # the engine holds `history` bars: equal from the first full window on
            continue
        rr = ref.iloc[i]
        assert close(row.z_dir, rr["reversal_1m:z"]), (i, row.z_dir, rr["reversal_1m:z"])
        assert close(row.z_confirm, rr["range_reversal_60m:z"]), i
        assert close(row.z_size, rr["momentum_15m:z"]), i
        assert close(row.sigma_park, rr["sigma_park"]), i
        for k in BARS_KEYS:
            got = row.roles["journal"][k] if k in row.roles.get("journal", dict()) else None
            if got is None:
                role = [x for x, kk in r.role_keys().items() if kk == k]
                got = row.roles[role[0]] if role else None
            if got is None:
                continue
            assert close(got["v"], rr[k + ":v"]) and close(got["z"], rr[k + ":z"]), (i, k, got, rr[k + ":v"])
            if got["z"] is not None and not math.isnan(got["z"]):
                worst = max(worst, abs(got["z"] - rr[k + ":z"]))
        for k in ("poc_reversion_60m", "depth_imbalance_1pct"):
            j = row.roles["journal"][k]
            assert j["v"] is None and j["z"] is None and j["unavailable"]
        checked += 1
    assert checked >= 60 and worst < 1e-9

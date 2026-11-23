"""The 15m / 30m / 1h instances (ax15m, ax30m, ax1h): the same bot, only the timeframe differs.
Parity with research, feature computation on synthetic bars, exit timing, per-slot vol scaling,
warm-up sizing, config validation and the shipped config files."""
import math
import random
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from autotrade import config, strategy, timeframe
from shipped import SHIPPED_DIR
from autotrade._research import clean, features, screen
from autotrade.config import Settings
from autotrade.features import FeatureEngine
from autotrade.runner import Bot
from autotrade.timeframe import TF_1H, TF_5M, TF_15M, TF_30M
from autotrade.types import Bar

NEW = [TF_15M, TF_30M, TF_1H]
ROOT = Path(__file__).resolve().parent.parent
# key -> (slot min, z-window bars, history_bars, warm-up hours, POC key, range key)
EXPECT = {"15m": (15, 16, 48, 16, "poc_reversion_4h", "range_reversal_3h"),
          "30m": (30, 12, 36, 22, "poc_reversion_4h", "range_reversal_6h"),
          "1h": (60, 12, 30, 34, "poc_reversion_4h", "range_reversal_12h")}


@pytest.mark.parametrize("tf", NEW, ids=lambda t: t.key)
def test_values(tf):
    slot, zw, hist, warm, poc, rng = EXPECT[tf.key]
    assert (tf.slot_minutes, tf.zwindow, tf.history_bars, tf.poc_key, tf.range_key) == (slot, zw, hist, poc, rng)
    assert tf.vap_minutes == 240 and tf.poc_col == "poc_dist_240" and tf.min_periods == zw // 4
    assert tf.slot_ms == slot * 60_000 and tf.bars_10s_per_slot == slot * 6
    assert timeframe.get(tf.key) is tf
    assert tf.history_bars >= 2 * tf.zwindow and tf.history_bars >= 12       # 12-bar range / vol windows
    assert tf.history_minutes(tf.history_bars) / 60 == warm


def _bar(i, slot_min, rnd):
    mid = 100.0 + math.sin(i / 9.0) + rnd.random() * 0.3
    return Bar(symbol_id=1, slot_end=datetime(2026, 11, 18, tzinfo=timezone.utc) + pd.Timedelta(minutes=slot_min * i),
               has_data=True, events=80 + rnd.randint(0, 60), mid_open=mid - .05, mid_high=mid + .2,
               mid_low=mid - .2, mid_close=mid, spread_mean=.02, spread_median=.02, rel_spread_mean=2e-4,
               realised_vol_pct=5.0 + rnd.random(), vap_240m_poc=100.0 + rnd.random() * .2, vap_240m_va_low=99.4,
               vap_240m_va_high=100.8, vap_240m_volume_events=1000.0, approx_share=0.0)


@pytest.mark.parametrize("tf", NEW, ids=lambda t: t.key)
def test_engine_matches_research_batch(tf):
    """FeatureEngine(tf) == research build_features + signals + rolling z with the preset's z-window."""
    rnd = random.Random(5)
    n = tf.history_bars + 60
    bars = [_bar(i, tf.slot_minutes, rnd) for i in range(n) if not 100 <= i < 103]      # a 3-bar hole
    rtf = tf.research
    df = FeatureEngine.frame([(b, True) for b in bars], tf)
    f = features.build_features(clean.clean_metrics(df, tf=rtf), tf=rtf)
    f = screen.add_hypothesis_signals(f, tf=rtf)
    g = f.groupby(["ctid_trader_account", "symbol_id"])
    f["z_poc"] = g[f"hyp_{tf.poc_key}"].transform(lambda s: features._rolling_z(s, tf.zwindow))
    f["z_range"] = g[f"hyp_{tf.range_key}"].transform(lambda s: features._rolling_z(s, tf.zwindow))
    batch = f.set_index("slot_end")
    eng = FeatureEngine(tf=tf)
    assert eng.history == tf.history_bars
    eng.load(bars[:tf.history_bars])
    vals = 0
    for b in bars[tf.history_bars:]:
        row = eng.append(b)
        if not b.has_data:
            continue
        ref = batch.loc[pd.Timestamp(b.slot_end)]
        for got, want in ((row.poc_dist_240, ref[tf.poc_col]), (row.z_poc, ref["z_poc"]),
                          (row.z_range, ref["z_range"]), (row.range_pos_12, ref["range_pos_12"]),
                          (row.events_z, ref["events_z"])):
            assert math.isnan(got) == bool(pd.isna(want))
            if not math.isnan(got):
                assert abs(got - want) < 1e-9
                vals += 1
    assert vals > 100
    assert math.isfinite(row.z_poc)                       # the z is live once the warm-up bars are loaded


def test_exit_timing_is_one_slot_plus_grace():
    t = 1_800_000_000_000
    for tf in NEW:
        assert strategy.next_exit_at_ms(t, 2, tf) == t + tf.slot_ms + 2000
    assert strategy.next_exit_at_ms(t, 2, TF_1H) == t + 3_602_000
    assert strategy.next_exit_at_ms(t, 2, TF_15M) == t + 902_000


def test_sigma_bar_scales_with_the_slot():
    vols = [20.0] * 12
    s5 = strategy.sigma_bar(vols, TF_5M)
    for tf in NEW:
        assert strategy.sigma_bar(vols, tf) == pytest.approx(s5 * math.sqrt(tf.slot_minutes / 5), rel=1e-12)
    # absolute check: 20 % annualised, de-annualised per 10 s, x sqrt(bars per slot): 1 h = 360 buckets
    assert strategy.sigma_bar(vols, TF_1H) == pytest.approx(0.2 / math.sqrt(31_536_000 / 10) * math.sqrt(360), rel=1e-12)
    # the 200 bp cap holds on every slot: a huge vol cannot give a stop beyond 2 % of mid
    q = SimpleNamespace(bid=1_000_000, ask=1_000_010)
    spec = SimpleNamespace(sl_distance=0, distance_set_in="POINTS", digits=2)
    for tf in NEW:
        s = Settings(instance_timeframe=tf.key, stop_k=4.0)
        d = strategy.stop_distance(q, spec, s, [500.0] * 12)
        assert d == round(0.02 * 1_000_005)


def test_warmup_sizing():
    def hours(tf, setting):
        return Bot.warmup_hours(SimpleNamespace(settings=SimpleNamespace(warmup_hours=setting),
                                                history_slots=tf.history_bars, tf=tf))
    for tf in NEW:
        assert hours(tf, 0) == EXPECT[tf.key][3]
        assert hours(tf, EXPECT[tf.key][3]) == EXPECT[tf.key][3]       # the configured value is the computed minimum
        # every bar of a z-window has its full 240 min VAP window behind it in the fetch
        assert hours(tf, 0) * 60 >= tf.history_bars * tf.slot_minutes + 240
    # buckets of the history fetch stay far below Kusto's 500k-row / 64 MB result limits (2 symbols x 360/h)
    assert max(hours(tf, 0) for tf in NEW) * 360 * 2 < 30_000


@pytest.mark.parametrize("tf", NEW, ids=lambda t: t.key)
def test_config_accepts_the_timeframe(tf):
    config.validate(Settings(instance_name=f"ax{tf.key}", instance_timeframe=tf.key,
                             state_dir=f"state/ax{tf.key}", log_dir=f"logs/ax{tf.key}", limit_ttl_s=120,
                             data_freshness_s=15))
    with pytest.raises(config.ConfigError, match="timeframe"):
        config.validate(Settings(instance_name="axbad", instance_timeframe="2h", state_dir="s", log_dir="l"))


@pytest.mark.parametrize("tf", NEW, ids=lambda t: t.key)
def test_shipped_config_and_unit(tf, make_env):
    k = tf.key
    s = config.load(make_env(), SHIPPED_DIR / f"config.{k}.toml")
    assert (s.instance_name, s.instance_timeframe, s.warmup_hours) == (f"ax{k}", k, EXPECT[k][3])
    assert s.state_path() == ROOT / "state" / f"ax{k}" and s.log_path() == ROOT / "logs" / f"ax{k}"
    assert s.own_labels == {f"ax{k}"}
    # the experiment differs from ax5m / ax1m only by timeframe (and the limits scaled to the slot count)
    base = config.load(make_env(), SHIPPED_DIR / "config.toml")
    for f in ("entry_z", "exec", "exit_mode", "stop_k", "grace_s", "vol_shrink_z", "confirm_range", "symbols",
              "kill_max_loss", "kill_profit_target", "kill_daily_max_loss", "kill_profit_action",
              "data_freshness_s", "data_gap_max_s", "data_grace_s", "data_deadline_s", "data_source"):
        assert getattr(s, f) == getattr(base, f), f
    assert s.warmup_hours * 60 == tf.history_minutes(tf.history_bars)
    assert s.max_trades_day >= tf.bars_per_hour() * 24 * 2            # never below the most entries possible
    assert s.daily_loss_bps == base.daily_loss_bps == 0          # daily limits off (owner decision 2026-11-20)
    unit = (ROOT.parent / "deploy" / f"ctrader-autotrade-{k}.service").read_text()
    assert f"--config /root/axioma-analytics/ctrader_autotrade/config.{k}.toml run --mode demo --exec taker" in unit
    assert f"state/ax{k}" in unit and f"logs/ax{k}" in unit and "1m" not in unit.replace(k, "")
    assert "RestartPreventExitStatus=2 3" in unit and "MemoryMax=512M" in unit
    cron = (ROOT.parent / "deploy" / "axioma-trades-report.cron").read_text()
    assert f"--config config.{k}.toml trades-report --last-day >> /var/log/axioma/trades-report-ax{k}.log" in cron
    assert tomllib.loads((SHIPPED_DIR / f"config.{k}.toml").read_text())["instance"]["name"] == f"ax{k}"


def test_report_has_no_5m_reference_for_new_timeframes():
    from autotrade import report
    for k in ("15m", "30m", "1h"):
        assert report.REFS[k]["taker_net_bps"] is None and report.REFS[k]["ic"] is None

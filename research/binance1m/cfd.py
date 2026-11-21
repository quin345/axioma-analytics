"""CFD side: 1-minute bars from metrics_1m, the 1-minute bot's signal, and CFD ticks from Kusto.

The signal is rebuilt with the research code path the bot itself runs
(ctrader_autotrade/autotrade/features.py:FeatureEngine.research_features):
pipeline.clean.clean_metrics -> pipeline.features.build_features(tf=TF_1M) ->
pipeline.screen.add_hypothesis_signals (poc_reversion_1h = -poc_dist_60, range_reversal_12m) ->
_rolling_z over 60 bars (min_periods 15) per instrument. Like the bot, a 60-minute VAP window that
is not fully covered (vap_60m_coverage < 1) gives NaN POC (FeatureEngine.frame).

metrics_1m is opened read-only (it is the live record store).
"""
import math

import numpy as np
import pandas as pd

from leadlag import kusto, prep
from pipeline import data as pdata
from pipeline.clean import clean_metrics
from pipeline.features import _rolling_z, build_features
from pipeline.hypotheses import hypotheses_for
from pipeline.screen import add_hypothesis_signals
from pipeline.timeframe import TF_1M

US = prep.US
MIN_US = 60 * US
# (broker, ctid account, symbol id) of the XAUUSD streams
STREAMS = {"acgmarkets": ("49208255", 136), "icmarketssc": ("48664595", 41)}
BOT_ENTRY_Z = 1.0          # config.1m.toml [strategy] entry_z
SECONDS_PER_YEAR = 31_536_000


# bot signal columns per timeframe: (POC window minutes, POC hypothesis, range hypothesis)
BOT_SIGNALS = {"1m": (60, "poc_reversion_1h", "range_reversal_12m"),
               "5m": (240, "poc_reversion_4h", "range_reversal_1h")}


def load_bars(db_path, broker, start, end, warm_minutes=180, tf=TF_1M):
    """metrics bars (metrics_1m by default; tf=TF_5M for the 5-minute bot) of the broker's XAUUSD with
    the bot's features (z_poc etc.), on a full grid.

    `warm_minutes` of history before `start` feed the rolling windows and are kept (flag `in_range`).
    """
    acct, sym = STREAMS[broker]
    win, poc_key, range_key = BOT_SIGNALS[tf.key]
    warm_minutes = max(warm_minutes, 3 * win if tf.key != "1m" else warm_minutes)
    t0 = (pd.Timestamp(start) - pd.Timedelta(minutes=warm_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    t1 = (pd.Timestamp(end) + pd.Timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    df = pdata.load_metrics(db_path, tf, start=t0, end=t1)
    df = df[(df["ctid_trader_account"].astype(str) == acct) & (df["symbol_id"].astype(int) == sym)].copy()
    if df.empty:
        raise ValueError(f"no {tf.table} rows for {broker} {acct}/{sym} in {t0}..{t1}")
    cov = df[f"vap_{win}m_coverage"].astype(float)
    for k in ("poc", "va_low", "va_high"):
        df.loc[~(cov >= 1.0), f"vap_{win}m_{k}"] = np.nan          # bot: NaN when not fully covered
    f = build_features(clean_metrics(df, tf=tf), tf=tf)
    hs = [h for h in hypotheses_for(tf) if h.key in (poc_key, range_key)]
    f = add_hypothesis_signals(f, hs, tf=tf)
    f = f.sort_values("slot_end").reset_index(drop=True)
    f["z_poc"] = _rolling_z(f[f"hyp_{poc_key}"], tf.zwindow)
    f["z_range"] = _rolling_z(f[f"hyp_{range_key}"], tf.zwindow)
    f["T"] = f["slot_end"].astype("datetime64[us, UTC]").astype("int64")
    f["cfd_ret_1"] = f["ret_1"] * 1e4
    f["cfd_ret_3"] = f["ret_3"] * 1e4
    f["in_range"] = (f["slot_end"] >= pd.Timestamp(start, tz="UTC")) & \
                    (f["slot_end"] < pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1))
    f["bot_side"] = np.where(f["z_poc"] > BOT_ENTRY_Z, 1, np.where(f["z_poc"] < -BOT_ENTRY_Z, 0 - 1, 0))
    f["sigma_bar"] = sigma_bar_series(f["realised_vol_pct"], bars_10s_per_slot=6 * tf.slot_minutes)
    f["spread_med_60"] = f["spread_median"].rolling(tf.zwindow, min_periods=1).median()
    return f


def sigma_bar_series(rv, bars=12, min_bars=6, bars_10s_per_slot=6):
    """autotrade.strategy.sigma_bar on every bar: per-slot sigma (fraction) from the median of the
    last 12 finite positive realised_vol_pct values; NaN if fewer than 6."""
    v = rv.where(rv > 0)
    med = v.rolling(bars, min_periods=min_bars).median()
    return med / 100.0 / math.sqrt(SECONDS_PER_YEAR / 10) * math.sqrt(bars_10s_per_slot)


def load_ticks(broker, start, end, dup_policy="last"):
    """Cleaned CFD ticks (t_us, bid, ask, mid, lmid, spread) for the UTC days start..end.

    Days already in LEADLAG_CACHE are read from it; other past days are pulled from Kusto and cached
    there by leadlag.kusto (today's partial day is never cached)."""
    acct, sym = STREAMS[broker]
    raw = kusto.load_cfd(broker, start, end, symbol=str(sym))
    return prep.clean_cfd(raw, dup_policy)


class Ticks:
    """Previous-tick lookups on a cleaned CFD tick frame."""

    def __init__(self, cfd):
        self.t = cfd["t_us"].to_numpy()
        self.bid = cfd["bid"].to_numpy()
        self.ask = cfd["ask"].to_numpy()
        self.lmid = cfd["lmid"].to_numpy()

    def at(self, x, what="lmid"):
        return prep.prev_tick(self.t, getattr(self, what), np.asarray(x, dtype="int64"))

    def age(self, x):
        """Seconds since the previous tick (inf before the first)."""
        k = np.searchsorted(self.t, np.asarray(x, dtype="int64"), side="right") - 1
        out = (np.asarray(x) - self.t[np.clip(k, 0, None)]) / US
        return np.where(k < 0, np.inf, out)

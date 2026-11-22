"""The screen's point-in-time feature frame for Binance bars.

pipeline.clean.clean_metrics puts the bars on a gap-free 5-minute grid per symbol (missing slots
become NaN rows, so shift(1) is always 5 minutes back), pipeline.features.build_features adds the
cTrader screen's features and targets with the same code (ret_*, range_pos_12, poc_dist_*,
*_z, flow_imbalance_3, cross_ret_1, fwd_ret_*, fwd_vol_*), and this module adds the Binance-only
inputs. Every feature at slot_end t uses only bars with slot_end <= t.
"""
import numpy as np
import pandas as pd

from pipeline import INSTRUMENT, clean
from pipeline import features as PF
from pipeline.features import _rolling_z

from .hypotheses import TF_BN5M


def _binance_extras(g, tf):
    zw = tf.zwindow
    g["trades_z"] = _rolling_z(g["trades"], zw)
    g["mark_basis_z"] = _rolling_z(g["mark_basis_bp"], zw)
    width = (g["vap_q240m_va_high"] - g["vap_q240m_va_low"]).replace(0, np.nan)
    g["poc_dist_quote_240"] = (g["mid_close"] - g["vap_q240m_poc"]) / width
    return g


def build_features(bars, tf=TF_BN5M):
    """bars from bars.load_bars (any order, gaps allowed) -> feature frame for pipeline.screen."""
    if bars.empty:
        return bars.copy()
    grid = clean.clean_metrics(bars, tf)
    f = PF.build_features(grid, tf=tf)
    f = f.sort_values(INSTRUMENT + ["slot_end"]).reset_index(drop=True)
    parts = [_binance_extras(g.copy(), tf) for _, g in f.groupby(INSTRUMENT, sort=True)]
    return pd.concat(parts, ignore_index=True)

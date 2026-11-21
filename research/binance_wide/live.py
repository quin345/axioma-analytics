"""Live-only F3 features (H18, H19) from the local QuestDB collector tables, per 1-minute bucket,
for any collected symbol (XAUUSDT since 2026-11-20 14:38 UTC; XAGUSDT, PAXGUSDT, XAUTUSDT since
21:50 UTC). Same timing rule as features.py: value at bucket m uses rows stamped <= A(m) = T + 1.75 s
(Binance transaction time `ts`), sums over buckets ending <= T.

    l2_depth_imb_10  depth imbalance of the last bn_book_l5 row (age <= 10 s); 5 levels since 2026-11-21
                     (name kept; bn_book_l2 history, 10 levels, is read as 5)
    l2_mlofi_1m      multi-level OFI summed over the bucket (leadlag.ofi.l2_feature_frame)
    l2_micro_dev     microprice - mid (bp) of the last L2 row
    bn_spread_z      z (60 buckets) of the last bn_book_ticker spread in bp

Source: `source="questdb" | "fabric" | "auto"` as in leadlag.questdb (auto = Fabric for chunks
older than 20 h; research/common/fabric.py). Tier guard applies (outside --tier confirm nothing on/after 2026-11-21 is read).
"""
import numpy as np
import pandas as pd

from . import features as Fx
from .tiers import guard

US = 1_000_000
MIN_US = 60 * US


def bucket_features(m, l2, bt):
    """l2: (t_us, mlofi, depth_imb, micro_dev); bt: compact book ticker (t_us, bid_px, ask_px)."""
    A = Fx.decision_A(m)
    out = {}
    if l2 is not None and len(l2):
        t = l2["t_us"].to_numpy("int64")
        out["l2_depth_imb_10"] = Fx.asof(t, l2["depth_imb"].to_numpy(float), A, 10 * US)
        out["l2_micro_dev"] = Fx.asof(t, l2["micro_dev"].to_numpy(float), A, 10 * US)
        b = t // MIN_US
        s = pd.Series(np.nan_to_num(l2["mlofi"].to_numpy(float))).groupby(b).sum()
        out["l2_mlofi_1m"] = s.reindex(m).fillna(0.0).to_numpy()
        have = pd.Series(1.0, index=np.unique(b)).reindex(m).notna().to_numpy()
        out["l2_mlofi_1m"] = np.where(have, out["l2_mlofi_1m"], np.nan)
    else:
        for k in ("l2_depth_imb_10", "l2_micro_dev", "l2_mlofi_1m"):
            out[k] = np.full(len(m), np.nan)
    if bt is not None and len(bt):
        t = bt["t_us"].to_numpy("int64")
        mid = (bt["bid_px"] + bt["ask_px"]).to_numpy(float) / 2
        spr = (bt["ask_px"] - bt["bid_px"]).to_numpy(float) / mid * 1e4
        out["bn_spread_z"] = Fx.rz(Fx.asof(t, spr, A, 10 * US), 60, 15)
    else:
        out["bn_spread_z"] = np.full(len(m), np.nan)
    return pd.DataFrame(out, index=pd.Index(m, name="m"))


def load(m, tier, symbol="XAUUSDT", source=None):
    from leadlag import questdb as Q
    a = pd.Timestamp(int(m[0]) * MIN_US, unit="us")
    b = pd.Timestamp(int(m[-1] + 1) * MIN_US + 2 * US, unit="us")
    guard(b, tier)
    l2 = Q.load_l2_features(a, b, symbol=symbol, source=source)
    bt = Q.load_book_ticker_compact(a, b, symbol=symbol, source=source)
    return bucket_features(m, l2, bt)

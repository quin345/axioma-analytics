"""Decision table for the macro-factor study (see PREREGISTRATION.md).

One row per H1 bar close t. Every feature at t uses only information known at t:
- H1 bars: a bar is known at its close (open + 1 h); features use the grid of hourly closes, gaps stay NaN.
- D1 bars: a D1 bar is known at its close (open + 1 day); merged with as-of (close <= t).
- M1 bars: known at close (open + 1 min); the M1 return is as-of(t) minus as-of(t - 60 min).
- FRED: observation dated d is known from d + 1 day 00:00 UTC; merged with as-of (avail <= t).
Targets (forward) are the only columns that look ahead; they are never used as features.
"""
import numpy as np
import pandas as pd

HORIZONS = {"1h": 1, "4h": 4, "24h": 24}
FEATURES = ["y10_level", "y10_chg5", "vix_level", "vix_chg1", "vix_chg5", "vix_z252",
            "ret_1h", "ret_4h", "ret_24h", "ret_120h", "rv_24h", "rv_120h", "range_24h",
            "d1_mom5", "d1_mom20", "m1_ret_60", "macro_x_ret"]
TARGETS = ["fwd_ret_1h", "fwd_ret_4h", "fwd_ret_24h", "fwd_absret_24h"]


def _asof(left_times, right, value_cols, time_col):
    """For each time in left_times, the last row of `right` with time_col <= time (or < for shift)."""
    left = pd.DataFrame({"t": pd.to_datetime(left_times)}).sort_values("t")
    r = right.sort_values(time_col)[[time_col] + value_cols]
    out = pd.merge_asof(left, r, left_on="t", right_on=time_col, direction="backward")
    return out.set_index("t")[value_cols]


def h1_grid(h1):
    """Hourly grid of close times (t = open + 1 h) with the bar's OHLC; missing hours are NaN."""
    s = h1.copy()
    s["t"] = s["ts"] + pd.Timedelta(hours=1)
    s = s.set_index("t")[["open", "high", "low", "close"]]
    grid = pd.date_range(s.index.min(), s.index.max(), freq="1h")
    return s.reindex(grid)


def build(inputs):
    g = h1_grid(inputs["H1"])
    logc = np.log(g["close"])
    ret1 = logc.diff(1)
    feat = pd.DataFrame(index=g.index)
    feat["ret_1h"] = ret1
    feat["ret_4h"] = logc.diff(4)
    feat["ret_24h"] = logc.diff(24)
    feat["ret_120h"] = logc.diff(120)
    feat["rv_24h"] = ret1.rolling(24, min_periods=20).std()
    feat["rv_120h"] = ret1.rolling(120, min_periods=100).std()
    feat["range_24h"] = (g["high"].rolling(24, min_periods=20).max()
                         - g["low"].rolling(24, min_periods=20).min()) / g["close"]
    for h_name, h in HORIZONS.items():
        feat[f"fwd_ret_{h_name}"] = logc.shift(-h) - logc
    feat["fwd_absret_24h"] = feat["fwd_ret_24h"].abs()
    dec = feat[g["close"].notna()].copy()
    dec.index.name = "t"
    dec = dec.reset_index()

    # D1: known at close (open + 1 day)
    d1 = inputs["D1"].copy()
    d1["avail"] = d1["ts"] + pd.Timedelta(days=1)
    d1 = d1.set_index("avail").sort_index()
    d1["d1_mom5"] = np.log(d1["close"]).diff(5)
    d1["d1_mom20"] = np.log(d1["close"]).diff(20)
    d1 = d1.reset_index()
    dd = _asof(dec["t"], d1, ["d1_mom5", "d1_mom20"], "avail")
    dec["d1_mom5"] = dd["d1_mom5"].values
    dec["d1_mom20"] = dd["d1_mom20"].values

    # M1: as-of close at t and at t - 60 min
    m1 = inputs["M1"].copy()
    m1["avail"] = m1["ts"] + pd.Timedelta(minutes=1)
    now_c = _asof(dec["t"], m1, ["close"], "avail")["close"].values
    then_c = _asof(dec["t"] - pd.Timedelta(minutes=60), m1, ["close"], "avail")["close"].values
    dec["m1_ret_60"] = np.log(now_c) - np.log(then_c)

    # FRED: observation d known from d + 1 day
    y10 = inputs["dgs10"].dropna().sort_values("obs_date").copy()
    y10["level"] = y10["value"]
    y10["chg5"] = y10["value"].diff(5)
    y10["avail"] = y10["obs_date"] + pd.Timedelta(days=1)
    vix = inputs["vix"].dropna().sort_values("obs_date").copy()
    vix["level"] = vix["value"]
    vix["chg1"] = vix["value"].diff(1)
    vix["chg5"] = vix["value"].diff(5)
    mu = vix["value"].rolling(252, min_periods=200).mean()
    sd = vix["value"].rolling(252, min_periods=200).std()
    vix["z252"] = (vix["value"] - mu) / sd
    vix["avail"] = vix["obs_date"] + pd.Timedelta(days=1)
    ya = _asof(dec["t"], y10, ["level", "chg5"], "avail")
    va = _asof(dec["t"], vix, ["level", "chg1", "chg5", "z252"], "avail")
    dec["y10_level"] = ya["level"].values
    dec["y10_chg5"] = ya["chg5"].values
    dec["vix_level"] = va["level"].values
    dec["vix_chg1"] = va["chg1"].values
    dec["vix_chg5"] = va["chg5"].values
    dec["vix_z252"] = va["z252"].values
    dec["macro_x_ret"] = dec["ret_24h"] * np.sign(dec["vix_chg1"])
    return dec

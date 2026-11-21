"""The target ("own") price: the proxy index (Tier A-proxy) or CFD quotes (explore / cfd / confirm).

Both expose the same per-bucket arrays on the Binance bucket grid m (bar close T = (m + 1) * 60 s):
    p_T       own log price at T (proxy: index close of bucket m; CFD: previous-tick log mid at T)
    open_     own price is live at T (not inside a closure, not within `edge_min` of one)
    sess      session id (increments at every closure)
and `targets(h)`, `controls()`, `closures()`. Proxy targets start one bucket later (skip = 1);
CFD targets start at the fill E = T + 2.75 s.
"""
import numpy as np
import pandas as pd

from leadlag.prep import prev_tick

US = 1_000_000
MIN_US = 60 * US
ENTRY_US = 2_750_000


def _seas(absr, m, days=20):
    """Mean |1-minute own return| at the same UTC hour over the previous `days` days (no look-ahead)."""
    day = np.asarray(m) // 1440
    hour = (np.asarray(m) // 60) % 24
    d = pd.DataFrame({"day": day, "hour": hour, "a": absr})
    tab = d.groupby(["day", "hour"])["a"].mean().unstack("hour")
    tab = tab.reindex(np.arange(tab.index.min(), tab.index.max() + 1))
    prior = tab.rolling(days, min_periods=3).mean().shift(1)
    s = prior.stack(future_stack=True)
    key = pd.MultiIndex.from_arrays([day, hour])
    return s.reindex(key).to_numpy()


class _Base:
    edge_min = 10

    def _finish(self, changed_min_gap):
        """Sessions and open flags from the closure list."""
        n = len(self.m)
        self.sess = np.zeros(n, "int64")
        self.open_ = np.isfinite(self.p_T).copy()
        for i, c in enumerate(self.cl):
            a = np.searchsorted(self.m, c["m_close"] - self.edge_min)
            b = np.searchsorted(self.m, c["m_open"] + self.edge_min, side="right")
            self.open_[a:b] = False
            self.sess[np.searchsorted(self.m, c["m_open"]):] += 1

    def same_session(self, i, j):
        ok = (j >= 0) & (j < len(self.m))
        jj = np.clip(j, 0, len(self.m) - 1)
        return ok & (self.sess[jj] == self.sess[i]) & self.open_[jj]

    def controls(self):
        p = self.p_T
        idx = np.arange(len(p))
        out = {}
        for w in (1, 5, 15):
            j = idx - w
            ok = self.same_session(idx, j)
            out[f"own_ret_{w}"] = np.where(ok, (p - p[np.clip(j, 0, None)]) * 1e4, np.nan)
        r1 = out["own_ret_1"]
        out["own_absret_1"] = np.abs(r1)
        # mean of the AVAILABLE squared returns scaled to w minutes: minutes inside a closure are
        # missing, not zero (zero-filling understated vol in the first hour after every reopen)
        sq = pd.Series(r1 ** 2)
        for w in (15, 60):
            out[f"own_rv_{w}"] = np.sqrt(sq.rolling(w, min_periods=w // 2).mean() * w).to_numpy()
        out["seas_vol"] = _seas(np.abs(r1), self.m)
        return out


def schedule_closed(m):
    """Spot gold / CFD schedule (New York time) for buckets STARTING at m * 60 s: closed on Mon-Thu
    17:00-18:00, from Friday 17:00 to Sunday 18:00."""
    from zoneinfo import ZoneInfo
    t = pd.to_datetime(np.asarray(m, "int64") * MIN_US, unit="us", utc=True).tz_convert(ZoneInfo("America/New_York"))
    wd = t.day_of_week.to_numpy()
    hm = (t.hour * 60 + t.minute).to_numpy()
    return (((wd <= 3) & (hm >= 1020) & (hm < 1080)) | ((wd == 4) & (hm >= 1020)) | (wd == 5)
            | ((wd == 6) & (hm < 1080)))


class ProxyIndex(_Base):
    """Binance XAUUSDT index closes. Closed = the spot schedule (schedule_closed) OR the index
    unchanged for >= min_closed buckets (holidays). The schedule is needed because from mid-May
    2026 the index no longer freezes during closures (it creeps by ~0.07 bp/min, corr ~0.15 with the
    perp), so freezes alone miss most closures after that."""
    skip = 1

    def __init__(self, m, idx_close, min_closed=30, schedule=True):
        self.m = np.asarray(m, "int64")
        c = np.asarray(idx_close, float)
        self.p_T = np.log(c)
        same = np.r_[False, np.diff(c) == 0] | ~np.isfinite(c)
        frozen = np.zeros(len(c), bool)
        i, n = 0, len(c)
        while i < n:
            if same[i]:
                j = i
                while j < n and same[j]:
                    j += 1
                if j - i >= min_closed:
                    frozen[i:j] = True
                i = j
            else:
                i += 1
        closed = frozen | (schedule_closed(self.m) if schedule else False)
        self.closed = closed
        self.cl = []
        i = 0
        while i < n:
            if closed[i]:
                j = i
                while j < n and closed[j]:
                    j += 1
                if j - i >= min_closed and i > 0 and j < n:
                    # last live bucket = i - 1 (its close is the closing price); first live = j
                    self.cl.append({"m_close": int(self.m[i - 1]), "m_open": int(self.m[j]),
                                    "t_close": int((self.m[i - 1] + 1) * MIN_US), "t_open": int(self.m[j] * MIN_US)})
                i = j
            else:
                i += 1
        self._finish(min_closed)
        self.open_ &= ~closed

    def targets(self, horizons, kinds=("ret", "absret", "rv")):
        p = self.p_T
        idx = np.arange(len(p))
        r1 = np.r_[np.nan, np.diff(p)] * 1e4
        c2 = np.r_[0.0, np.cumsum(np.nan_to_num(r1) ** 2)]
        out = {}
        s0 = idx + self.skip
        for h in horizons:
            e = s0 + h
            ok = self.same_session(idx, s0) & self.same_session(idx, e) & self.open_
            y = np.where(ok, (p[np.clip(e, 0, len(p) - 1)] - p[np.clip(s0, 0, len(p) - 1)]) * 1e4, np.nan)
            out[f"ret_{h}"] = y
            out[f"absret_{h}"] = np.abs(y)
            if h >= 5:
                rv = np.sqrt(c2[np.clip(e, 0, len(p) - 1) + 1] - c2[np.clip(s0, 0, len(p) - 1) + 1])
                out[f"rv_{h}"] = np.where(ok, rv, np.nan)
            e0 = idx + h
            ok0 = self.same_session(idx, e0) & self.open_
            out[f"ret0_{h}"] = np.where(ok0, (p[np.clip(e0, 0, len(p) - 1)] - p) * 1e4, np.nan)
        return out

    def price_at_bucket(self, mm):
        k = np.searchsorted(self.m, mm)
        ok = (k < len(self.m)) & (self.m[np.clip(k, 0, len(self.m) - 1)] == mm)
        return np.where(ok, self.p_T[np.clip(k, 0, len(self.m) - 1)], np.nan)

    def price_after(self, t_us, delay_us=0):
        """Own log price at t + delay: close of the last bucket ending at or before it."""
        mm = (np.asarray(t_us, "int64") + delay_us) // MIN_US - 1
        return self.price_at_bucket(mm)

    # event targets start one bucket after the decision bucket (skip = 1)
    event_entry_us = 2 * MIN_US

    def event_rv(self, t0_us, minutes):
        """Realised vol of 1-minute index returns over the `minutes` buckets after the one ending at t0."""
        mm0 = np.asarray(t0_us, "int64") // MIN_US - 1
        r1 = np.r_[np.nan, np.diff(self.p_T)] * 1e4
        out = []
        for a in mm0:
            k = np.searchsorted(self.m, a)
            seg = r1[k + 1:k + 1 + minutes]
            out.append(np.sqrt(np.sum(seg ** 2)) if len(seg) == minutes and np.isfinite(seg).all() else np.nan)
        return np.array(out)

    def event_spread(self, t0_us, minutes):
        return np.full(len(t0_us), np.nan)


class CfdQuotes(_Base):
    """CFD quotes (clean_cfd layout). Closure = no quote for >= min_gap_min minutes."""
    skip = 0

    def __init__(self, m, q, min_gap_min=20):
        self.m = np.asarray(m, "int64")
        self.t = q["t_us"].to_numpy("int64")
        self.lmid = q["lmid"].to_numpy(float)
        self.spr_bp = (q["spread"] / q["mid"]).to_numpy(float) * 1e4
        self.bid, self.ask = q["bid"].to_numpy(float), q["ask"].to_numpy(float)
        T = (self.m + 1) * MIN_US
        self.T = T
        self.p_T = prev_tick(self.t, self.lmid, T)
        k = np.searchsorted(self.t, T, side="right") - 1
        age = np.where(k >= 0, T - self.t[np.clip(k, 0, None)], np.inf)
        self.p_T = np.where(age <= 5 * MIN_US, self.p_T, np.nan)
        gaps = np.flatnonzero(np.diff(self.t) >= min_gap_min * MIN_US)
        self.cl = [{"m_close": int(self.t[g] // MIN_US), "m_open": int(self.t[g + 1] // MIN_US),
                    "t_close": int(self.t[g]), "t_open": int(self.t[g + 1])} for g in gaps]
        self._finish(min_gap_min)
        self.open_ &= np.isfinite(self.p_T)

    def at(self, x, what="lmid"):
        return prev_tick(self.t, getattr(self, what), np.asarray(x, "int64"))

    def targets(self, horizons, kinds=("ret", "absret", "rv", "spr", "tick")):
        E = self.T + ENTRY_US
        l0 = self.at(E)
        idx = np.arange(len(self.m))
        out = {}
        for h in horizons:
            X = E + h * MIN_US
            j = idx + h + 1
            ok = self.same_session(idx, j) & self.open_
            y = np.where(ok, (self.at(X) - l0) * 1e4, np.nan)
            out[f"ret_{h}"] = y
            out[f"absret_{h}"] = np.abs(y)
            out[f"ret0_{h}"] = np.where(ok, (self.at(self.T + h * MIN_US) - self.p_T) * 1e4, np.nan)
            steps = np.arange(0, h * 6 + 1) * 10 * US
            rv = np.full(len(E), np.nan)
            spr = np.full(len(E), np.nan)
            for a in range(0, len(E), 20000):     # chunked: h = 60 is 361 samples per row
                P = self.at((E[a:a + 20000, None] + steps[None, :]).ravel()).reshape(-1, len(steps))
                rv[a:a + 20000] = np.sqrt(np.nansum(np.diff(P, axis=1) ** 2, axis=1)) * 1e4
                S = self.at((E[a:a + 20000, None] + steps[None, 1:]).ravel(), "spr_bp").reshape(-1, len(steps) - 1)
                spr[a:a + 20000] = np.nanmean(S, axis=1)
            out[f"rv_{h}"] = np.where(ok, rv, np.nan)
            s0 = self.at(self.T, "spr_bp")
            out[f"spr_{h}"] = np.where(ok, spr - s0, np.nan)
            n = np.searchsorted(self.t, X, side="right") - np.searchsorted(self.t, E, side="right")
            out[f"tick_{h}"] = np.where(ok, np.log1p(n), np.nan)
        return out

    def controls(self):
        out = super().controls()
        s0 = self.at(self.T, "spr_bp")
        out["own_spr_0"] = s0
        out["own_spr_med60"] = pd.Series(s0).rolling(60, min_periods=15).median().to_numpy()
        n = np.searchsorted(self.t, self.T, side="right") - np.searchsorted(self.t, self.T - 15 * MIN_US, side="right")
        out["own_tick_15"] = np.log1p(n)
        return out

    def price_after(self, t_us, delay_us=0):
        return self.at(np.asarray(t_us, "int64") + delay_us)

    event_entry_us = MIN_US + ENTRY_US

    def event_rv(self, t0_us, minutes):
        steps = np.arange(0, minutes * 6 + 1) * 10 * US
        P = self.at((np.asarray(t0_us)[:, None] + steps[None, :]).ravel()).reshape(len(t0_us), -1)
        return np.sqrt(np.nansum(np.diff(P, axis=1) ** 2, axis=1)) * 1e4

    def event_spread(self, t0_us, minutes):
        steps = np.arange(1, minutes * 6 + 1) * 10 * US
        S = self.at((np.asarray(t0_us)[:, None] + steps[None, :]).ravel(), "spr_bp").reshape(len(t0_us), -1)
        return np.nanmean(S, axis=1)

"""Grid + martingale engine, no stop loss (PREREGISTRATION.md sections 3-5). Pure arithmetic, no I/O.

Two baskets, always on: long (adds every s below the last fill) and short (adds every s above). Level k has
q0 m^k units; a basket closes whole at avg (1 + tp) (long) / avg (1 - tp) (short) and restarts at once at that
price. Nothing closes a basket except its take-profit or account ruin (equity <= mmr x gross notional).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

INF = math.inf


@dataclass(frozen=True)
class Params:
    spacing_bp: float                 # s: distance between levels (bp of the last fill)
    factor: float                     # m: martingale size factor per level
    tp_bp: float | None = None        # take-profit distance from the average price; None = spacing
    base_frac: float = 0.01           # level-0 notional as a share of the starting equity
    equity0: float = 10_000.0         # starting equity (USD)
    max_levels: int | None = None     # None = no ceiling (the headline); N = at most N levels per basket
    mmr: float = 0.005                # maintenance margin rate: ruin when equity <= mmr x gross notional
    side_cost_bp: float = 0.0         # cost per fill, bp of the fill notional (fee + half spread + half delay)
    long: bool = True
    short: bool = True

    @property
    def s(self) -> float:
        return self.spacing_bp / 1e4

    @property
    def tp(self) -> float:
        return (self.spacing_bp if self.tp_bp is None else self.tp_bp) / 1e4


# --- the arithmetic, one basket --------------------------------------------------------------------------

def level_sizes(q0: float, m: float, n: int) -> np.ndarray:
    """Units of levels 0 .. n-1: q0 m^k."""
    return q0 * np.power(float(m), np.arange(n))


def level_prices(p0: float, s: float, n: int, side: str = "long") -> np.ndarray:
    """Prices of levels 0 .. n-1: p0 (1 - s)^k (long) or p0 (1 + s)^k (short)."""
    g = (1.0 - s) if side == "long" else (1.0 + s)
    return p0 * np.power(g, np.arange(n))


def average_price(prices, sizes) -> float:
    """Size-weighted average entry price."""
    q = np.asarray(sizes, float)
    return float(np.dot(np.asarray(prices, float), q) / q.sum())


def ceiling_levels(m: float, cap_multiple: float = 5.0, base_frac: float = 0.01) -> int:
    """Largest N with sum_{k<N} m^k <= cap_multiple / base_frac (cumulative notional at P0 <= cap x equity)."""
    lim = cap_multiple / base_frac
    n, tot = 0, 0.0
    while tot + m ** n <= lim + 1e-9:
        tot += m ** n
        n += 1
    return n


def ladder(p: Params, p0: float = 1.0, n: int = 16, side: str = "long") -> list:
    """One basket, no retracement. Per level k: size, the adverse move to reach it, cumulative units and notional,
    average price, take-profit price, and the price at which the account is ruined while levels 0..k are held
    (equity0 less entry costs plus unrealised P&L = mmr x notional), capped at the level price: ruin_at_fill = the
    account is under maintenance the moment level k fills. ruin_before_next: ruin comes before level k + 1 fills. The other basket's level 0 is ignored (it offsets q0 units only)."""
    q0 = p.base_frac * p.equity0 / p0
    qs, px = level_sizes(q0, p.factor, n + 1), level_prices(p0, p.s, n + 1, side)
    sgn = 1.0 if side == "long" else -1.0
    rows, costs = [], 0.0
    for k in range(n):
        Q = float(qs[:k + 1].sum())
        cb = float(np.dot(qs[:k + 1], px[:k + 1]))
        costs += p.side_cost_bp / 1e4 * qs[k] * px[k]
        avg = cb / Q
        eq_cash = p.equity0 - costs
        if side == "long":      # eq_cash + Q (x - avg) = mmr Q x
            x_ruin = (Q * avg - eq_cash) / (Q * (1 - p.mmr))
            at_fill = x_ruin >= px[k]            # already under maintenance the moment level k fills
            x_ruin = min(x_ruin, px[k])
            before = x_ruin >= px[k + 1]
        else:                   # eq_cash + Q (avg - x) = mmr Q x
            x_ruin = (eq_cash + Q * avg) / (Q * (1 + p.mmr))
            at_fill = x_ruin <= px[k]
            x_ruin = max(x_ruin, px[k])
            before = x_ruin <= px[k + 1]
        x_ruin = max(x_ruin, 0.0)
        rows.append(dict(
            level=k, size_mult=float(p.factor ** k), level_notional=float(qs[k] * px[k]),
            move_to_level_pct=float(100 * sgn * (p0 - px[k]) / p0),
            cum_notional_at_level=float(Q * px[k]), cum_notional_x_equity=float(Q * px[k] / p.equity0),
            avg_price=float(avg), tp_price=float(avg * ((1 + p.tp) if side == "long" else (1 - p.tp))),
            loss_at_level=float(sgn * Q * (avg - px[k]) + costs),
            ruin_price=float(x_ruin), ruin_move_pct=float(100 * sgn * (p0 - x_ruin) / p0),
            ruin_at_fill=bool(at_fill), ruin_before_next=bool(before)))
    return rows


def first_level(rows: list, key: str, threshold: float = 1.0):
    """First level whose `key` exceeds threshold (e.g. cum_notional_x_equity > 1); None if none."""
    for r in rows:
        if r[key] > threshold:
            return r["level"]
    return None


def max_drawdown(eq_min, eq_max):
    """Drawdown per bar = (peak - eq_min) / peak, peak = running max of eq_max (this bar included). Returns
    (max drawdown, the series)."""
    lo, hi = np.asarray(eq_min, float), np.asarray(eq_max, float)
    if lo.size == 0:
        return 0.0, lo
    peak = np.maximum.accumulate(hi)
    dd = np.where(peak > 0, (peak - lo) / peak, 0.0)
    return float(dd.max()), dd


def underwater(eq_min, eq_max, minute) -> dict:
    """Longest spell from one new equity peak to the next (days), the spell still open at the end, and whether the
    final equity is back at the last peak."""
    lo, hi, t = np.asarray(eq_min, float), np.asarray(eq_max, float), np.asarray(minute, "int64")
    if hi.size == 0:
        return dict(longest_days=0.0, open_days=0.0, recovered=True)
    peak = np.maximum.accumulate(hi)
    new_peak = np.r_[True, hi[1:] > peak[:-1]]
    idx = np.flatnonzero(new_peak)
    spells = np.diff(np.r_[t[idx], t[-1]])
    return dict(longest_days=float(spells.max()) / 1440.0, open_days=float(t[-1] - t[idx[-1]]) / 1440.0,
                recovered=bool(lo[-1] >= peak[-1] - 1e-9 or idx[-1] == hi.size - 1))


# --- the simulation ---------------------------------------------------------------------------------------

class Book:
    """State of both baskets and the cash. Long: add when price <= Ladd, take-profit when price >= Ltp.
    Short: add when price >= Sadd, take-profit when price <= Stp. A disabled trigger is +-inf."""

    def __init__(self, p: Params):
        self.p = p
        self.s, self.tp, self.m = p.s, p.tp, float(p.factor)
        self.cs = p.side_cost_bp / 1e4
        self.base = p.base_frac * p.equity0
        self.maxlv = p.max_levels if p.max_levels is not None else 10 ** 9
        self.cash = p.equity0
        self.costs = self.funding = self.realised = 0.0
        self.fills = self.cycles_long = self.cycles_short = 0
        self.Lq = self.Lcb = self.Lq0 = 0.0
        self.Ln = 0
        self.Ladd, self.Ltp = -INF, INF
        self.Sq = self.Scb = self.Sq0 = 0.0
        self.Sn = 0
        self.Sadd, self.Stp = INF, -INF
        self.mark = 0.0                 # price where the current linear piece of equity starts
        self.ruin_px = None             # set when equity reaches the maintenance margin
        self.max_gross = self.max_lev = self.max_bk = 0.0

    def margin_gap(self, x):
        """Equity minus maintenance margin at price x with the current positions (linear in x)."""
        return self.cash - self.Lcb + self.Scb + (self.Lq - self.Sq) * x - self.p.mmr * (self.Lq + self.Sq) * x

    def crossing(self, a, b):
        """Price in [a, b] (either order) where margin_gap first reaches 0 moving from a to b; positions fixed."""
        A = self.cash - self.Lcb + self.Scb
        Bc = (self.Lq - self.Sq) - self.p.mmr * (self.Lq + self.Sq)
        if Bc == 0 or self.margin_gap(a) <= 0:
            return a
        x = -A / Bc
        lo, hi = (a, b) if a <= b else (b, a)
        return min(max(x, lo), hi)

    def observe(self, x):
        """Exposure maxima at price x."""
        g = (self.Lq + self.Sq) * x
        if g > self.max_gross:
            self.max_gross = g
        e = self.equity(x)
        if e > 0 and g > self.max_lev * e:
            self.max_lev = g / e
        bk = (self.Lq if self.Lq > self.Sq else self.Sq) * x
        if bk > self.max_bk:
            self.max_bk = bk

    def _event_ok(self, z):
        """Before a fill at z: ruined on the way from mark to z? Then stop at the crossing price."""
        if self.margin_gap(z) <= 0:
            self.ruin_px = self.crossing(self.mark, z)
            return False
        self.observe(z)                 # exposure peaks just before a take-profit closes a basket
        return True

    def _after_fill(self, z):
        self.mark = z
        self.observe(z)
        if self.margin_gap(z) <= 0:
            self.ruin_px = z            # the fill itself pushes the account under maintenance

    def _fee(self, q, x):
        f = self.cs * q * x
        self.cash -= f
        self.costs += f
        self.fills += 1

    def open_long(self, x):
        self.Lq0 = self.base / x
        self.Lq, self.Lcb, self.Ln = self.Lq0, self.Lq0 * x, 1
        self.Ladd = x * (1 - self.s) if self.Ln < self.maxlv else -INF
        self.Ltp = x * (1 + self.tp)
        self._fee(self.Lq0, x)

    def open_short(self, x):
        self.Sq0 = self.base / x
        self.Sq, self.Scb, self.Sn = self.Sq0, self.Sq0 * x, 1
        self.Sadd = x * (1 + self.s) if self.Sn < self.maxlv else INF
        self.Stp = x * (1 - self.tp)
        self._fee(self.Sq0, x)

    def add_long(self):
        x = self.Ladd
        q = self.Lq0 * self.m ** self.Ln
        self.Lq += q
        self.Lcb += q * x
        self.Ln += 1
        self.Ladd = x * (1 - self.s) if self.Ln < self.maxlv else -INF
        self.Ltp = self.Lcb / self.Lq * (1 + self.tp)
        self._fee(q, x)

    def add_short(self):
        x = self.Sadd
        q = self.Sq0 * self.m ** self.Sn
        self.Sq += q
        self.Scb += q * x
        self.Sn += 1
        self.Sadd = x * (1 + self.s) if self.Sn < self.maxlv else INF
        self.Stp = self.Scb / self.Sq * (1 - self.tp)
        self._fee(q, x)

    def close_long(self):
        x = self.Ltp
        pnl = self.Lq * x - self.Lcb
        self.cash += pnl
        self.realised += pnl
        self._fee(self.Lq, x)
        self.cycles_long += 1
        self.open_long(x)

    def close_short(self):
        x = self.Stp
        pnl = self.Scb - self.Sq * x
        self.cash += pnl
        self.realised += pnl
        self._fee(self.Sq, x)
        self.cycles_short += 1
        self.open_short(x)

    def leg(self, y, x):
        """Move the price from y to x and fill every trigger in between, in price order."""
        lo, sh = self.p.long, self.p.short
        if x < y:
            while self.ruin_px is None:
                a = self.Ladd if (lo and self.Ladd >= x) else -INF
                b = self.Stp if (sh and self.Stp >= x) else -INF
                if a == -INF and b == -INF:
                    return
                z = a if a >= b else b
                if not self._event_ok(z):
                    return
                if a >= b:
                    self.add_long()
                else:
                    self.close_short()
                self._after_fill(z)
        elif x > y:
            while self.ruin_px is None:
                a = self.Ltp if (lo and self.Ltp <= x) else INF
                b = self.Sadd if (sh and self.Sadd <= x) else INF
                if a == INF and b == INF:
                    return
                z = a if a <= b else b
                if not self._event_ok(z):
                    return
                if a <= b:
                    self.close_long()
                else:
                    self.add_short()
                self._after_fill(z)

    def equity(self, x):
        return self.cash + self.Lq * x - self.Lcb + self.Scb - self.Sq * x

    def gross(self, x):
        return (self.Lq + self.Sq) * x


@dataclass
class Result:
    params: Params
    ruined: bool = False
    ruin_bar: int | None = None
    ruin_price: float | None = None
    final_equity: float = 0.0
    cycles_long: int = 0
    cycles_short: int = 0
    fills: int = 0
    costs: float = 0.0
    funding: float = 0.0               # funding received (negative = paid)
    realised: float = 0.0              # realised basket P&L before costs and funding
    max_gross: float = 0.0             # max gross notional (USD)
    max_gross_x_equity0: float = 0.0
    max_leverage: float = 0.0          # max gross notional / equity at that moment (before ruin)
    max_levels_long: int = 0
    max_levels_short: int = 0
    max_basket_notional: float = 0.0
    eq_min: np.ndarray = field(default_factory=lambda: np.zeros(0))
    eq_max: np.ndarray = field(default_factory=lambda: np.zeros(0))
    eq_close: np.ndarray = field(default_factory=lambda: np.zeros(0))

    @property
    def ret(self) -> float:
        return self.final_equity / self.params.equity0 - 1.0


def bar_path(o, h, l, c):
    """The four path points of a bar after its open: open, then low, high (close >= open) or high, low, then close."""
    return (o, l, h, c) if c >= o else (o, h, l, c)


def simulate(o, h, l, c, p: Params, funding=None, record: bool = True) -> Result:
    """Run both baskets over 1m bars. funding: dict bar index -> rate, paid at that bar's open on (long - short) units.

    Path per bar: previous close -> open -> low/high -> high/low -> close (bar_path). Ruin (equity <= maintenance
    margin) is checked before and after every fill and at every path point; between those points the margin gap is
    linear in the price, so the ruin price is solved exactly (Book.crossing) and no fill happens after it."""
    o, h, l, c = (np.asarray(x, float).tolist() for x in (o, h, l, c))
    n = len(o)
    funding = funding or {}
    B = Book(p)
    R = Result(params=p)
    lo_arr, hi_arr, cl_arr = [], [], []
    if n == 0:
        R.final_equity = B.cash
        return R
    if p.long:
        B.open_long(o[0])
    if p.short:
        B.open_short(o[0])
    B.observe(o[0])
    mxL = mxS = 0
    prev = o[0]
    ruined = False
    for i in range(n):
        pts = bar_path(o[i], h[i], l[i], c[i])
        lo_e, hi_e = INF, -INF
        y = prev
        for j in range(4):
            x = pts[j]
            B.mark = y
            if x < y:
                if B.Ladd >= x or B.Stp >= x:
                    B.leg(y, x)
            elif x > y:
                if B.Ltp <= x or B.Sadd <= x:
                    B.leg(y, x)
            if B.ruin_px is None and B.margin_gap(x) <= 0:
                B.ruin_px = B.crossing(B.mark, x)
            if B.ruin_px is None and j == 0 and i in funding:
                fr = funding[i] * (B.Lq - B.Sq) * x
                B.cash -= fr
                B.funding -= fr
                if B.margin_gap(x) <= 0:
                    B.ruin_px = x
            if B.ruin_px is not None:
                ruined = True
                R.ruin_bar, R.ruin_price = i, B.ruin_px
                B.observe(B.ruin_px)
                hi_e = max(hi_e, B.equity(B.ruin_px))
                break
            B.observe(x)
            e = B.equity(x)
            if e < lo_e:
                lo_e = e
            if e > hi_e:
                hi_e = e
            y = x
        if B.Ln > mxL:
            mxL = B.Ln
        if B.Sn > mxS:
            mxS = B.Sn
        if ruined:
            if record:
                lo_arr.append(0.0)
                hi_arr.append(hi_e if hi_e > -INF else 0.0)
                cl_arr.append(0.0)
            break
        if record:
            lo_arr.append(lo_e)
            hi_arr.append(hi_e)
            cl_arr.append(B.equity(c[i]))
        prev = c[i]

    R.ruined = ruined
    R.final_equity = 0.0 if ruined else B.equity(prev)
    R.fills, R.costs, R.funding, R.realised = B.fills, B.costs, B.funding, B.realised
    R.cycles_long, R.cycles_short = B.cycles_long, B.cycles_short
    R.max_gross, R.max_gross_x_equity0 = B.max_gross, B.max_gross / p.equity0
    R.max_leverage, R.max_basket_notional = B.max_lev, B.max_bk
    R.max_levels_long, R.max_levels_short = mxL, mxS
    if record:
        R.eq_min, R.eq_max, R.eq_close = np.array(lo_arr), np.array(hi_arr), np.array(cl_arr)
    return R

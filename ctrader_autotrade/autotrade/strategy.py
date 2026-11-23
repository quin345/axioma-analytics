"""Pure strategy decision (DESIGN.md section 2). No I/O and no clock reads: time is passed in.

Price integers are Open API units (1/100000 of a price unit). Bar-level volatility is the
research `realised_vol_pct` (annualised percent of 10 s mid returns). Slot length and the per-slot
volatility scaling come from the instance timeframe (autotrade/timeframe.py; settings.instance_timeframe).

Strategy roles (autotrade/roles.py): without role keys the direction is z_poc, the confirm z_range (gate when
confirm_range = "sign"), the size events_z and every position is time-exited one bar later unless a same-side
signal rolls it over. With roles the same rules read FeatureRow.z_dir / z_confirm / z_size / z_filter, and with
hold_bars > 1 they follow research/strategy_factory backtest.simulate: a same-side signal while holding = rollover
(exit at now + hold_bars bars), an opposite signal = flip (at any bar), otherwise the position is held until its
exit time (PositionView.exit_at_ms) and then time-exited; a gated / missing signal never rolls over or flips.
stop_sigma = "parkinson" sizes the stop from FeatureRow.sigma_park (the factory's per-bar sigma) instead of
realised_vol_pct.
"""
from __future__ import annotations

import math
import statistics
from typing import Optional, Sequence

from . import roles as _roles
from . import timeframe as _tf
from .timeframe import TF_5M, BotTimeframe
from .types import (ExecMode, FeatureRow, Intent, IntentKind, PositionView, Quote, Side,
                    SymbolSpec)

PRICE_SCALE = 100_000
SLOT_MS = TF_5M.slot_ms         # 5-minute defaults; the functions take the instance timeframe
SECONDS_PER_YEAR = 31_536_000
BARS_10S_PER_SLOT = TF_5M.bars_10s_per_slot
VOL_BARS = 12                   # bars (fixed in bars on every timeframe, like research's 12-bar windows)
MIN_VOL_BARS = 6                # fewer valid vol samples than this -> fallback stop
FALLBACK_STOP_BP = 60.0         # used when vol history or its inputs are missing
MAX_STOP_BP = 200.0             # cap so a vol spike cannot push the stop absurdly far
SPREAD_STOP_MULT = 3.0


def signal_id(symbol_id: int, slot_end_ms: int) -> str:
    return f"{symbol_id}-{slot_end_ms // 1000}"


def next_exit_at_ms(slot_end_ms: int, grace_s: int, tf: BotTimeframe = TF_5M) -> int:
    """Scheduled time exit for a position held through the bar that closes at slot_end_ms."""
    return slot_end_ms + tf.slot_ms + grace_s * 1000


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def _finite(x: Optional[float]) -> bool:
    return x is not None and not math.isnan(x) and not math.isinf(x)


def signal_side(feature: Optional[FeatureRow], settings) -> tuple[Optional[Side], str]:
    """(side, reason). side None means no signal; reason says why."""
    if feature is None:
        return None, "no_feature"
    r = _roles.of(settings)
    z = direction_z(feature, r)
    if not _finite(z):
        return None, "nan_z"
    if not abs(z) > settings.entry_z:
        return None, "no_signal"
    s = _sign(z)
    if r.confirm_mode == "sign":
        zr = feature.z_range if r.legacy_features else feature.z_confirm
        if not _finite(zr) or _sign(zr) != s:
            return None, "range_confirm" if r.legacy_features else "confirm"
    if r.filter is not None and _finite(feature.z_filter) and feature.z_filter > r.filter_z:
        return None, "filter"
    return (Side.BUY if s > 0 else Side.SELL), "signal"


def direction_z(feature: Optional[FeatureRow], r) -> Optional[float]:
    """The z of the direction role (z_poc without role keys)."""
    if feature is None:
        return None
    return feature.z_poc if r.legacy_features else feature.z_dir


def size_mult(feature: Optional[FeatureRow], settings) -> float:
    r = _roles.of(settings)
    if feature is None or r.size == "off":
        return 1.0
    z = feature.events_z if r.size == "events_z" else feature.z_size
    if not _finite(z):
        return 1.0
    return 0.5 if z > settings.vol_shrink_z else 1.0


def sigma_bar(recent_vol: Optional[Sequence[float]], tf: BotTimeframe = TF_5M) -> Optional[float]:
    """Per-slot return sigma from the median of the last 12 realised_vol_pct values.

    De-annualise the 10 s vol (divide by sqrt(periods per year)) and scale to one slot
    (x sqrt(30) at 5 min, x sqrt(6) at 1 min). None if fewer than MIN_VOL_BARS finite positive samples.
    """
    vals = [v for v in (recent_vol or [])[-VOL_BARS:] if _finite(v) and v > 0]
    if len(vals) < MIN_VOL_BARS:
        return None
    med = statistics.median(vals) / 100.0
    return med / math.sqrt(SECONDS_PER_YEAR / 10) * math.sqrt(tf.bars_10s_per_slot)


def _broker_min_distance(spec: SymbolSpec, mid: float) -> float:
    """Broker min SL distance in price-int units.

    POINTS: one point = 10**-digits price units. PERCENTAGE: assumed to be in 1/100000 of a
    percent of price (unconfirmed; the value is tiny, so a wrong guess only loosens the floor).
    """
    d = spec.sl_distance or 0
    if str(spec.distance_set_in).upper().endswith("PERCENTAGE"):
        return mid * d / 1e5 / 100.0
    return d * 10 ** (5 - spec.digits)


def stop_distance(quote: Quote, spec: SymbolSpec, settings,
                  recent_vol: Optional[Sequence[float]] = None, sigma_park: Optional[float] = None) -> int:
    """Protective stop distance in price ints: max(stop_k*sigma_bar*mid, 3*spread, broker min).

    Fallback when there is no usable vol history: 60 bp of mid in place of the vol term.
    The vol term is capped at 200 bp of mid. The result is never below 1.
    stop_sigma = "parkinson": sigma_bar is sigma_park (relative, per bar; strategy_factory backtest.sigma_bar),
    fallback when it is missing or not > 0.
    """
    mid = (quote.bid + quote.ask) / 2.0
    if _roles.of(settings).stop_sigma == "parkinson":
        sb = sigma_park if _finite(sigma_park) and sigma_park > 0 else None
    else:
        sb = sigma_bar(recent_vol, _tf.of(settings))
    if sb is None:
        vol_term = FALLBACK_STOP_BP / 1e4 * mid
    else:
        vol_term = min(settings.stop_k * sb * mid, MAX_STOP_BP / 1e4 * mid)
    spread = max(quote.ask - quote.bid, 0)
    dist = max(vol_term, SPREAD_STOP_MULT * spread, _broker_min_distance(spec, mid))
    return max(int(round(dist)), 1)


def taker_shadow(quote_at_t: Quote, quote_at_t1: Quote, side: Side) -> float:
    """Taker pnl in bp: enter at the touch at t, exit at the touch at t+1 (nan if unusable)."""
    if quote_at_t is None or quote_at_t1 is None:
        return float("nan")
    if side is Side.BUY:
        entry, exit_ = quote_at_t.ask, quote_at_t1.bid
        sgn = 1
    else:
        entry, exit_ = quote_at_t.bid, quote_at_t1.ask
        sgn = -1
    if entry <= 0 or exit_ <= 0:
        return float("nan")
    return sgn * (exit_ - entry) / entry * 1e4


def decide(feature: Optional[FeatureRow], quote: Optional[Quote], position: Optional[PositionView],
           spec: SymbolSpec, settings, now_ms: int, slot_end_ms: int, approx_ok: bool = True,
           recent_vol: Optional[Sequence[float]] = None, gate_reason: str = "approx") -> Intent:
    """One decision per symbol per bar (called at slot_end + grace).

    approx_ok False (approximate bar without the parity gate, or untrusted KQL data) drops a
    signal: no entry, an open position is time-exited (no rollover), reason `gate_reason`.
    """
    sid = spec.symbol_id
    sig = signal_id(sid, slot_end_ms)
    r = _roles.of(settings)
    side, why = signal_side(feature, settings)
    mult = size_mult(feature, settings)

    zd = direction_z(feature, r)
    z = zd if _finite(zd) else None

    def mk(kind, s=None, reason="", **kw):
        return Intent(kind, sid, s, kw.get("size_mult", 1.0), kw.get("limit_price"),
                      kw.get("expiry_ms"), kw.get("stop_rel"), reason, sig, z)

    def entry(kind: IntentKind) -> Intent:
        if quote is None:
            return mk(IntentKind.EXIT if kind is IntentKind.FLIP else IntentKind.NONE,
                      reason="no_quote")
        limit = expiry = None
        if ExecMode(settings.exec) is ExecMode.MAKER:
            limit = quote.bid if side is Side.BUY else quote.ask
            expiry = now_ms + settings.limit_ttl_s * 1000
        return mk(kind, side, "flip" if kind is IntentKind.FLIP else "enter",
                  size_mult=mult, limit_price=limit, expiry_ms=expiry,
                  stop_rel=stop_distance(quote, spec, settings, recent_vol,
                                         feature.sigma_park if feature is not None else None))

    if side is not None and not approx_ok:
        side, why = None, gate_reason

    if position is None:
        return entry(IntentKind.ENTER) if side is not None else mk(IntentKind.NONE, reason=why)

    if r.hold_bars > 1:
        # research/strategy_factory backtest.simulate: rollover on a same-side signal, flip on an opposite one,
        # otherwise hold until the scheduled exit (exit_at_ms = entry / last rollover slot_end + hold_bars bars)
        due = now_ms >= position.exit_at_ms
        if side is None:
            return mk(IntentKind.EXIT, reason=why) if due else mk(IntentKind.NONE, reason="not_due")
        if side is position.side:
            if settings.rollover_same_side:
                return mk(IntentKind.HOLD, side, "rollover")
            return mk(IntentKind.EXIT, reason="no_rollover") if due else mk(IntentKind.NONE, reason="not_due")
        return entry(IntentKind.FLIP)

    if side is None:  # no (trusted) signal: time exit
        return mk(IntentKind.EXIT, reason=why)
    if side is position.side:
        if settings.rollover_same_side:
            # HOLD carries no time: OrderManager owns exit_at and extends it itself
            return mk(IntentKind.HOLD, side, "rollover")
        return mk(IntentKind.EXIT, reason="no_rollover")
    return entry(IntentKind.FLIP)

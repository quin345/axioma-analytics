"""Strategy roles of an instance: which signal drives each role, the z-window, the hold and the stop sigma.

Config contract ([strategy] keys; README.md "Strategy roles", docs/STRATEGY_ARTIFACTS.md "Bot keys"). Every key is
optional; with none of them set the bot is exactly the pre-roles bot (direction = z of poc_reversion_<POC window of
the timeframe>, confirm = range_reversal_<12 bars> under confirm_range, size = events_z > vol_shrink_z, exit after
one bar with same-side rollover, stop sigma from realised_vol_pct).

    direction     str   signal key whose z drives entries          default: timeframe poc key (poc_reversion_1h at 1m)
    zwindow_bars  int   rolling-z window of every role, 8..1440    default: timeframe z-window (60 at 1m)
                        (min_periods = zwindow_bars // 4, ddof 1: research _rolling_z = strategy_factory rz)
    confirm       str   signal key of the confirm role             default: timeframe range key (range_reversal_12m at 1m)
    confirm_mode  str   "off" (journal only) | "sign"              default: from the legacy key confirm_range
    hold_bars     int   1..1440: time exit after this many bars    default: 1
    journal       list  signal keys journalled per bar (roles_json) default: []
    size          str   "events_z" | "off" | signal key            default: "events_z"; half size when z > vol_shrink_z
    filter        str   signal key; no entry when its z > filter_z default: none
    filter_z      float                                            default: 2.0
    stop_sigma    str   "realised" | "parkinson"                   default: "realised"

Signal keys: the timeframe's own research-pipeline keys (poc / range, pipeline_keys), the 1-minute strategy-factory
hypothesis names computed live from the bars (kind "bars", 1m instances only), "events_z" (size only) and the factory
hypotheses the bot cannot compute (kind "unavailable": allowed in journal only, journalled as null with the reason).
Pure module: no I/O. resolve() raises ValueError (config.validate turns it into ConfigError).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from . import timeframe as _tf

CONFIRM_MODES = ("off", "sign")
STOP_SIGMAS = ("realised", "parkinson")
SIZE_SPECIAL = ("events_z", "off")
MAX_HOLD_BARS = 1440
MIN_ZWINDOW, MAX_ZWINDOW = 8, 1440
PARK_BARS, PARK_MIN_BARS = 12, 6   # Parkinson sigma: median of the last 12 bars, >= 6 valid (factory sigma_bar)
BARS_TIMEFRAME = "1m"              # the factory hypotheses are defined on 1-minute bars only


@dataclass(frozen=True)
class SignalDef:
    key: str
    kind: str                      # "pipeline" | "events_z" | "bars" | "unavailable"
    code: str = ""                 # strategy-factory hypothesis code (C01 ...)
    column: str = ""               # strategy_factory.features.build column (kind "bars")
    lookback: int = 0              # bars the feature value at t reads (t - lookback + 1 .. t)
    reason: str = ""               # kind "unavailable": why the bot cannot compute it


# 1-minute strategy-factory hypotheses (research/strategy_factory/registry.py) the bot computes on its own 1m bars
# with strategy_factory.features.build (close = mid_close, high = mid_high, low = mid_low).
_BARS = (
    SignalDef("reversal_1m", "bars", "C01", "f_rev_1", 2),
    SignalDef("momentum_15m", "bars", "C02", "f_mom_15", 16),
    SignalDef("momentum_60m", "bars", "C03", "f_mom_60", 61),
    SignalDef("range_reversal_60m", "bars", "C04", "f_range_rev_60", 60),
    SignalDef("vol_regime_shift", "bars", "C13", "f_vol_ratio", 241),
)
_NEEDS_TRADES = "needs Binance trade data (taker-buy volume, bn_agg_trade); the bot reads top of book only"
_NO_DEPTH = "needs the +-1 % bookDepth notional (Binance bookDepth archive); the bot reads top of book only"
_TWO_FEEDS = "needs a second feed joined per bar; the bot reads one signal feed per traded symbol"
_UNAVAILABLE = (
    SignalDef("poc_reversion_60m", "unavailable", "C05", reason=(
        "needs traded volume per 1m bar (volume-weighted typical-price profile); the bot's bars carry quote-update "
        "counts of 10 s mids (the bot's own poc_reversion_1h is that variant, a different feature)")),
    SignalDef("taker_flow_1m", "unavailable", "C06", reason=_NEEDS_TRADES),
    SignalDef("taker_flow_15m", "unavailable", "C07", reason=_NEEDS_TRADES),
    SignalDef("unabsorbed_flow_15m", "unavailable", "C08", reason=_NEEDS_TRADES),
    SignalDef("premium_reversion", "unavailable", "C09",
              reason="needs the Binance premium index (bn_mark_price); not read by the bot"),
    SignalDef("index_lead_1m", "unavailable", "C10",
              reason="needs the Binance index price (bn_mark_price); not read by the bot"),
    SignalDef("depth_imbalance_1pct", "unavailable", "C11", reason=_NO_DEPTH),
    SignalDef("activity_predicts_vol", "unavailable", "C12", reason=(
        "needs the trade count per bar; the bot counts quote updates (size = \"events_z\" is that proxy)")),
    SignalDef("oi_shock_vol", "unavailable", "C14",
              reason="needs open interest (Binance metrics); not collected live"),
    SignalDef("thin_book_vol", "unavailable", "C15", reason=_NO_DEPTH),
    SignalDef("l5_imbalance", "unavailable", "L01",
              reason="needs bn_book_l5 quantities; the bot reads bn_book_ticker prices"),
    SignalDef("microprice_deviation", "unavailable", "L02",
              reason="needs bid/ask quantities; the bot's 10 s buckets keep prices only"),
    SignalDef("spread_predicts_vol", "unavailable", "L03",
              reason="not implemented: the bars' rel_spread_mean is a candidate input, parity with the collector "
                     "spread_rel is unverified"),
    SignalDef("cfd_basis_reversion", "unavailable", "X01", reason=_TWO_FEEDS + " (cTrader CFD and Binance)"),
    SignalDef("cfd_lead_1m", "unavailable", "X02", reason=_TWO_FEEDS + " (cTrader CFD and Binance)"),
    SignalDef("btc_lead_1m", "unavailable", "E01", reason=_TWO_FEEDS + " (BTCUSDT next to ETHUSDT)"),
    SignalDef("eth_btc_ratio_reversion", "unavailable", "E02", reason=_TWO_FEEDS + " (BTCUSDT next to ETHUSDT)"),
)
SIGNALS = dict((d.key, d) for d in _BARS + _UNAVAILABLE)


def pipeline_keys(tf) -> dict:
    """key -> FeatureRow attribute stem of the timeframe's own research-pipeline signals (z_poc / z_range)."""
    return dict(((tf.poc_key, "poc"), (tf.range_key, "range")))


def signal_def(key: str, tf) -> Optional[SignalDef]:
    """The definition of key on timeframe tf (None = not a signal key on this timeframe)."""
    if key in pipeline_keys(tf):
        return SignalDef(key, "pipeline")
    if key == "events_z":
        return SignalDef(key, "events_z")
    d = SIGNALS.get(key)
    if d is not None and d.kind == "bars" and tf.key != BARS_TIMEFRAME:
        return None
    return d


def role_keys_on(tf) -> list:
    """Keys that can drive direction / confirm / filter on tf (size also takes "events_z" and "off")."""
    return list(pipeline_keys(tf)) + [k for k, d in SIGNALS.items()
                                      if d.kind == "bars" and tf.key == BARS_TIMEFRAME]


def journal_keys_on(tf) -> list:
    """Keys valid in journal on tf: the role keys plus every "unavailable" factory key."""
    return role_keys_on(tf) + [k for k, d in SIGNALS.items() if d.kind == "unavailable"]


@dataclass(frozen=True)
class Roles:
    timeframe: str
    direction: str
    confirm: str
    confirm_mode: str
    size: str
    filter: Optional[str]
    filter_z: float
    journal: tuple
    zwindow: int
    hold_bars: int
    stop_sigma: str
    default_zwindow: int
    default_direction: str
    default_confirm: str

    @property
    def legacy_features(self) -> bool:
        """The pre-roles feature path is all that is needed (the timeframe's own poc / range z and events_z)."""
        return (self.direction == self.default_direction and self.confirm == self.default_confirm
                and self.zwindow == self.default_zwindow and self.size in SIZE_SPECIAL and self.filter is None
                and not self.journal and self.stop_sigma == "realised")

    @property
    def legacy(self) -> bool:
        """Byte-identical to the pre-roles bot: legacy features, events_z sizing and a one-bar hold."""
        return self.legacy_features and self.size == "events_z" and self.hold_bars == 1

    @property
    def min_periods(self) -> int:
        return self.zwindow // 4

    def role_keys(self) -> dict:
        """role -> signal key of the roles that read a signal z (confirm always: it is journalled when off)."""
        out = dict(direction=self.direction, confirm=self.confirm)
        if self.size not in SIZE_SPECIAL:
            out["size"] = self.size
        if self.filter is not None:
            out["filter"] = self.filter
        return out

    def computed_keys(self) -> list:
        """Signal keys computed each bar (role keys first, then journal-only keys), without duplicates."""
        out: list = []
        for k in list(self.role_keys().values()) + list(self.journal):
            if k not in out:
                out.append(k)
        return out

    def history_bars(self, tf) -> int:
        """Bars the FeatureEngine must hold (and the warm-up must rebuild) so every computed z has its full window:
        max(timeframe history, feature lookback + z-window of every bar-computed key, the pipeline history with
        the configured z-window, the Parkinson stop window)."""
        need = tf.history_bars
        for k in self.computed_keys():
            d = signal_def(k, tf)
            if d is not None and d.kind == "bars":
                need = max(need, d.lookback + self.zwindow)
            elif d is not None and d.kind == "pipeline":
                need = max(need, tf.history_bars - tf.zwindow + self.zwindow)
        if self.stop_sigma == "parkinson":
            need = max(need, PARK_BARS + 1)
        return need

    def describe(self) -> str:
        parts = [f"direction {self.direction}", f"confirm {self.confirm} ({self.confirm_mode})",
                 f"size {self.size}", f"z-window {self.zwindow}", f"hold {self.hold_bars} bar(s)",
                 f"stop sigma {self.stop_sigma}"]
        if self.filter:
            parts.append(f"filter {self.filter} > {self.filter_z:g}")
        if self.journal:
            parts.append("journal " + ", ".join(self.journal))
        return "; ".join(parts)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _num(v) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool) and v == v
            and v not in (float("inf"), float("-inf")))


def _role_key(name: str, key, tf, special=()) -> str:
    if not isinstance(key, str) or not key:
        raise ValueError(f"strategy.{name} must be a signal key string, got {key!r}")
    if key in special:
        return key
    d = signal_def(key, tf)
    if d is not None and d.kind == "unavailable":
        raise ValueError(f"strategy.{name} = {key!r} cannot drive a role: {d.reason} (allowed in strategy.journal "
                         "only, journalled as null)")
    if d is None or d.kind == "events_z":
        if key in SIGNALS:
            raise ValueError(f"strategy.{name} = {key!r} is defined on {BARS_TIMEFRAME} bars only "
                             f"(instance timeframe {tf.key})")
        allowed = ", ".join(list(special) + role_keys_on(tf))
        raise ValueError(f"strategy.{name} = {key!r} is not a signal key on {tf.key}; valid: {allowed}")
    return key


def resolve(settings) -> Roles:
    """The Roles of a Settings object (or any object with the same attributes; absent ones take the defaults).
    Raises ValueError naming the config key."""
    def g(n, d=None):
        v = getattr(settings, n, d)
        return d if v is None else v
    tf = _tf.of(settings)
    zw = g("zwindow_bars", tf.zwindow)
    if not _is_int(zw) or not MIN_ZWINDOW <= zw <= MAX_ZWINDOW:
        raise ValueError(f"strategy.zwindow_bars must be an integer {MIN_ZWINDOW}..{MAX_ZWINDOW}, got {zw!r}")
    direction = getattr(settings, "direction", None)
    direction = tf.poc_key if direction is None else _role_key("direction", direction, tf)
    confirm = getattr(settings, "confirm", None)
    confirm = tf.range_key if confirm is None else _role_key("confirm", confirm, tf)
    mode = getattr(settings, "confirm_mode", None)
    legacy_mode = g("confirm_range", "off")
    if mode is None:
        mode = "sign" if legacy_mode == "sign" else "off"       # the pre-roles rule: only "sign" gates
    else:
        if mode not in CONFIRM_MODES:
            raise ValueError(f"strategy.confirm_mode must be 'off' or 'sign', got {mode!r}")
        if legacy_mode not in ("off", mode):
            raise ValueError(f"strategy.confirm_range = {legacy_mode!r} and strategy.confirm_mode = {mode!r} "
                             "disagree: set confirm_mode only")
    size = getattr(settings, "size_signal", None)
    size = "events_z" if size is None else _role_key("size", size, tf, SIZE_SPECIAL)
    flt = getattr(settings, "filter_signal", None)
    if flt is not None:
        flt = _role_key("filter", flt, tf)
    fz = g("filter_z", 2.0)
    if not _num(fz):
        raise ValueError(f"strategy.filter_z must be a number, got {fz!r}")
    jr = getattr(settings, "journal_signals", None)
    if jr is None:
        jr = ()
    elif not isinstance(jr, (list, tuple)) or not all(isinstance(k, str) for k in jr):
        raise ValueError(f"strategy.journal must be a list of signal keys, got {jr!r}")
    else:
        valid = journal_keys_on(tf)
        for k in jr:
            if k not in valid:
                raise ValueError(f"strategy.journal: {k!r} is not a signal key on {tf.key}; valid: "
                                 + ", ".join(valid))
        if len(set(jr)) != len(jr):
            raise ValueError(f"strategy.journal lists a key twice: {list(jr)!r}")
        jr = tuple(jr)
    hold = g("hold_bars", 1)
    if not _is_int(hold) or not 1 <= hold <= MAX_HOLD_BARS:
        raise ValueError(f"strategy.hold_bars must be an integer 1..{MAX_HOLD_BARS}, got {hold!r}")
    ss = g("stop_sigma", "realised")
    if ss not in STOP_SIGMAS:
        raise ValueError(f"strategy.stop_sigma must be 'realised' or 'parkinson', got {ss!r}")
    if ss == "parkinson" and tf.key != BARS_TIMEFRAME:
        raise ValueError(f"strategy.stop_sigma = 'parkinson' is defined on {BARS_TIMEFRAME} bars only")
    return Roles(tf.key, direction, confirm, mode, size, flt, float(fz), jr, zw, hold, ss, tf.zwindow,
                 tf.poc_key, tf.range_key)


def of(settings) -> Roles:
    """resolve() for the trading path (validated at load; a test namespace without the keys gets the defaults)."""
    return resolve(settings)

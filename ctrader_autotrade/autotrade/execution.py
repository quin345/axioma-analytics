"""Order execution: report normalisation, DemoBroker and the per-symbol order/position state machine.

State machine (DESIGN.md section 3), one per symbol, at most one position per symbol:

    IDLE -> PENDING_NEW -> WORKING -> (PARTIAL) -> OPEN -> EXIT_PENDING -> CLOSED -> IDLE
    plus RECONCILING (no reply within 5 s) and CANCEL_PENDING (cancel sent; a cancel reject
    means "wait for the fill", then OPEN).

The same OrderManager runs in dry-run: SimBroker (simbroker.py) emits synthetic ExecReports into
`OrderManager.on_report`, so the transitions are identical.

Instances (DESIGN.md section 3): every order carries label = the instance name ("ax5m", "ax1m"),
clientOrderId "<instance>-<symbol>-<slot start s>-<leg>" and, on entries, the comment
"<instance> <strategy> z=<z_poc> sig=<signal id>". Reconcile, adoption, flatten and execution-event
matching consider only positions/orders whose label the instance owns (Settings.owns_label): its own
name, plus for the default instance its pre-instance label "axq-poc4h-v1" (and unlabelled ones only with
instance.claim_unlabelled). Another instance's positions are never touched.

Late fills and untracked positions (DESIGN.md section 3, "Late fills"): an execution report is attributed to
a symbol only by clientOrderId, orderId or positionId (never by label alone), and lifecycle events of a
position's protective STOP_LOSS_TAKE_PROFIT order never drive the state machine. A fill of an own order that
the state machine no longer expects is never ignored: it resumes the entry it belongs to when the symbol is
idle, otherwise the position is closed at once as an "orphan" (trade reason late_fill / untracked). A
periodic sweep (`sweep()`, every Settings.sweep_interval_s) closes own positions and cancels own opening
orders the bot does not track.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Optional, Protocol

from twisted.internet import defer

from . import roles as _roles
from . import timeframe as _tf
from .clock import Clock
from .config import Settings
from .types import (ExecMode, ExecReport, Intent, IntentKind, PositionView, Quote, RunMode, Side,
                    SymbolSpec)

log = logging.getLogger(__name__)

PRICE_SCALE = 100_000          # Open API relative values / integer prices are in 1/100000
SLOT_S = 300                   # 5-minute default; OrderManager uses its instance timeframe (tf.slot_s)
REPLY_TIMEOUT_S = 5.0          # no reply to an order -> RECONCILING
EXIT_BACKSTOP_S = 10.0         # safety exit this long after exit_at if the strategy did not act; with a
                               # 1-minute slot: decision <= slot_end + data.deadline_s (< grace_s + 10 s),
                               # backstop at slot_end + grace_s + 10 s, next slot at slot_end + 60 s
HOLD_EXTEND_MS = 5 * 60_000    # rollover (5-minute default; tf.slot_ms)
TRADE_REASONS = ("time", "flip", "stop", "kill", "session", "disconnect", "risk", "shutdown", "manual",
                 "late_fill", "untracked")
PROTECTIVE = "STOP_LOSS_TAKE_PROFIT"   # orderType of a position's server-side stop (relativeStopLoss) and
                                       # optional take-profit (relativeTakeProfit, [strategy] take_profit_k)
# Trade reason of a position the broker closed by itself (no close order of the bot in flight). Without a take-profit
# that is the protective stop ("stop", unchanged). With take_profit_k > 0 it may be the stop OR the take-profit: the
# execution event carries no close reason the bot can read reliably (both are STOP_LOSS_TAKE_PROFIT order fills), so
# such closes are journalled as "broker_close" rather than guessed.
SERVER_CLOSE_REASON, SERVER_CLOSE_REASON_TP = "stop", "broker_close"
FILL_TYPES = ("ORDER_FILLED", "ORDER_PARTIAL_FILL")
ORPHAN_RETRY_S = 5.0           # resend the close of an orphan position this long after a failure / no fill
ORPHAN_MAX_ATTEMPTS = 5        # then leave it to the periodic sweep (which resends)
SWEEP_MIN_AGE_S = 15.0         # the sweep leaves positions younger than this alone (their events may be in flight)


class RefusedError(Exception):
    """An order was refused locally (not a verified demo account, bad parameters)."""


# --- normalisation -------------------------------------------------------------------------------

def normalise_volume(spec: SymbolSpec, size_mult: float, base_size_x_min: int) -> int:
    """Volume = base_size_x_min * min_volume * size_mult, rounded DOWN to step_volume, clamped to
    [min_volume, max_volume]. If rounding lands below min_volume the order is lifted to min_volume
    when size_mult >= 0.5 (a "half size" must still trade); for smaller multipliers 0 is returned
    and the caller must not send an order."""
    raw = base_size_x_min * spec.min_volume * size_mult
    step = max(spec.step_volume, 1)
    vol = int(math.floor(raw / step + 1e-9)) * step
    if vol < spec.min_volume:
        vol = spec.min_volume if size_mult >= 0.5 else 0
    return min(vol, spec.max_volume) if vol else 0


def round_price(spec: SymbolSpec, price_int: int) -> int:
    """Round an integer price (1/100000) to the symbol's digits."""
    tick = 10 ** max(5 - spec.digits, 0)
    return int(round(price_int / tick)) * tick


def price_to_float(spec: SymbolSpec, price_int: int) -> float:
    """Integer price to the display float sent in limitPrice (rounded to digits)."""
    return round(round_price(spec, price_int) / PRICE_SCALE, spec.digits)


def min_stop_rel(spec: SymbolSpec, ref_price_int: int) -> int:
    """Smallest relativeStopLoss the broker accepts, in 1/100000 price units.

    POINTS: one point is 10**-digits, i.e. 10**(5-digits) integer units. PERCENTAGE: sl_distance is
    read as hundredths of a percent of the reference price (open question, see report)."""
    if spec.distance_set_in.upper().startswith("PERCENT"):
        return int(math.ceil(ref_price_int * spec.sl_distance / 10_000))
    return spec.sl_distance * 10 ** max(5 - spec.digits, 0)


def clamp_stop_rel(spec: SymbolSpec, stop_rel: Optional[int], ref_price_int: int) -> Optional[int]:
    """The strategy computes stop_rel; here it is only validated: at least the broker minimum, at
    most the price itself, and rounded to whole price ticks. None stays None."""
    if stop_rel is None:
        return None
    tick = 10 ** max(5 - spec.digits, 0)
    rel = max(int(stop_rel), min_stop_rel(spec, ref_price_int))
    rel = int(math.ceil(rel / tick)) * tick
    return min(rel, max(ref_price_int - tick, tick))


def min_tp_rel(spec: SymbolSpec, ref_price_int: int) -> int:
    """Smallest relativeTakeProfit the broker accepts (ProtoOASymbol.tpDistance), same units and reading of
    distanceSetIn as min_stop_rel. 0 when the broker sends no tpDistance."""
    d = getattr(spec, "tp_distance", 0) or 0
    if spec.distance_set_in.upper().startswith("PERCENT"):
        return int(math.ceil(ref_price_int * d / 10_000))
    return d * 10 ** max(5 - spec.digits, 0)


def take_profit_rel(spec: SymbolSpec, stop_rel: Optional[int], k: float, ref_price_int: int) -> Optional[int]:
    """relativeTakeProfit for an entry whose relativeStopLoss is stop_rel: max(round(k * stop_rel), broker minimum),
    rounded up to whole price ticks (like the stop) and kept below the price itself. None when the take-profit is
    off (k <= 0) or the order carries no stop."""
    if not k or k <= 0 or not stop_rel:
        return None
    tick = 10 ** max(5 - spec.digits, 0)
    rel = max(int(round(k * int(stop_rel))), min_tp_rel(spec, ref_price_int) if ref_price_int else 0, 1)
    rel = int(math.ceil(rel / tick)) * tick
    return min(rel, max(ref_price_int - tick, tick)) if ref_price_int else rel


def to_exec_report(raw: Any, money_digits: Optional[int] = None) -> ExecReport:
    """Normalise a ProtoOAExecutionEvent."""
    from ctrader_open_api.messages import OpenApiModelMessages_pb2 as mm
    order = raw.order if raw.HasField("order") else None
    pos = raw.position if raw.HasField("position") else None
    deal = raw.deal if raw.HasField("deal") else None
    cpd = deal.closePositionDetail if deal is not None and deal.HasField("closePositionDetail") else None

    def td(msg):
        return msg.tradeData if msg is not None and msg.HasField("tradeData") else None

    otd, ptd = td(order), td(pos)
    label = (otd.label if otd is not None and otd.HasField("label") else None) or \
            (ptd.label if ptd is not None and ptd.HasField("label") else None) or None
    symbol_id = (otd.symbolId if otd is not None else None) or (ptd.symbolId if ptd is not None else None) \
        or (deal.symbolId if deal is not None else None) or None
    side_pb = deal.tradeSide if deal is not None else (otd.tradeSide if otd is not None else None)
    side = None if side_pb is None else (Side.BUY if side_pb == mm.BUY else Side.SELL)
    if deal is not None:
        filled = deal.filledVolume or deal.volume
        price = deal.executionPrice or None
    else:
        filled = order.executedVolume if order is not None else 0
        price = (order.executionPrice or None) if order is not None else None
    ts = 0
    if deal is not None:
        ts = deal.executionTimestamp or deal.utcLastUpdateTimestamp
    if not ts and order is not None:
        ts = order.utcLastUpdateTimestamp
    if not ts and pos is not None:
        ts = pos.utcLastUpdateTimestamp
    otype = None
    if order is not None and order.HasField("orderType"):
        otype = mm.ProtoOAOrderType.Name(order.orderType)
    md = (cpd.moneyDigits if cpd is not None and cpd.HasField("moneyDigits") else None)
    if md is None and deal is not None and deal.HasField("moneyDigits"):
        md = deal.moneyDigits
    return ExecReport(
        execution_type=mm.ProtoOAExecutionType.Name(raw.executionType),
        order_id=((order.orderId if order is not None else 0) or (deal.orderId if deal is not None else 0)
                  or None),
        position_id=((pos.positionId if pos is not None else 0) or (deal.positionId if deal is not None else 0)
                     or (order.positionId if order is not None else 0) or None),
        client_order_id=((order.clientOrderId if order is not None else "") or None),
        label=label,
        symbol_id=symbol_id,
        side=side,
        filled_volume=int(filled or 0),
        price=price,
        status=(mm.ProtoOAOrderStatus.Name(order.orderStatus) if order is not None else None),
        error_code=(raw.errorCode or None),
        gross_profit=(cpd.grossProfit if cpd is not None else None),
        commission=(cpd.commission if cpd is not None else (deal.commission if deal is not None else None)),
        swap=(cpd.swap if cpd is not None else None),
        money_digits=md if md is not None else money_digits,
        ts_ms=int(ts or 0),
        order_create_ms=((otd.openTimestamp or None) if otd is not None else None),
        order_update_ms=((order.utcLastUpdateTimestamp or None) if order is not None else None),
        deal_id=((deal.dealId or None) if deal is not None else None),
        deal_create_ms=((deal.createTimestamp or None) if deal is not None else None),
        deal_volume=((deal.volume or None) if deal is not None else None),
        order_type=otype,
        close_entry_price=((cpd.entryPrice or None) if cpd is not None else None))


def to_error_report(raw: Any, now_ms: int) -> ExecReport:
    """Normalise a ProtoOAOrderErrorEvent (it carries no clientOrderId or label)."""
    return ExecReport(execution_type="ORDER_ERROR", order_id=raw.orderId or None,
                      position_id=raw.positionId or None, client_order_id=None, label=None, symbol_id=None,
                      side=None, filled_volume=0, price=None, status=None, error_code=raw.errorCode or None,
                      gross_profit=None, commission=None, swap=None, money_digits=None, ts_ms=now_ms,
                      error_desc=(raw.description or None))


_COID_TAIL = re.compile(r"^[A-Za-z0-9_.]+-\d+-[A-Za-z]+\d*$")   # <symbol>-<slot start s>-<leg>[n]


def own_coid(prefix: str, coid: Optional[str]) -> bool:
    """coid is "<prefix><symbol>-<slot s>-<leg>" of THIS instance: the tail after the prefix must be exactly a
    symbol, a slot second and a leg (E, X, X1, O, ...). Instance names may contain '-' (ax5m-bn), so the tail
    of another instance's coid ("bn-BTCUSD-<s>-E" under prefix "ax5m-") has one field too many and fails."""
    if not (prefix and coid and coid.startswith(prefix)):
        return False
    return bool(_COID_TAIL.match(coid[len(prefix):]))


# --- broker interface -----------------------------------------------------------------------------

@dataclass(frozen=True)
class BrokerPosition:
    position_id: Optional[int]
    symbol_id: int
    side: Side
    volume: int
    price: float                 # display units
    label: Optional[str]
    open_ms: int = 0


@dataclass(frozen=True)
class BrokerOrder:
    order_id: int
    symbol_id: int
    side: Side
    volume: int
    client_order_id: Optional[str]
    label: Optional[str]
    order_type: str = ""
    expiry_ms: Optional[int] = None
    limit_price: Optional[float] = None
    position_id: Optional[int] = None


class Broker(Protocol):
    """What OrderManager needs. `name` is "demo" (real orders) or "sim" (dry-run)."""
    name: str
    account_type: str            # "HEDGED" | "NETTED"
    money_digits: int

    def place_entry(self, spec: SymbolSpec, side: Side, volume: int, mode: ExecMode,
                    limit_price: Optional[int], expiry_ms: Optional[int], stop_rel: Optional[int],
                    client_order_id: str, label: str, comment: str,
                    take_profit_rel: Optional[int] = None) -> defer.Deferred: ...
    # take_profit_rel is passed (as a keyword) only when [strategy] take_profit_k > 0

    def cancel(self, order_id: int) -> defer.Deferred: ...

    def close(self, position_id: int, volume: int) -> defer.Deferred: ...

    def reconcile(self) -> defer.Deferred: ...   # -> (list[BrokerPosition], list[BrokerOrder])


class SessionLike(Protocol):
    """The part of session.Session that DemoBroker uses."""
    verified_demo: bool
    account_id: int
    trader_info: dict            # Session.trader_info: account_type ("HEDGED"/"NETTED"), money_digits

    def send(self, msg: Any) -> defer.Deferred: ...


def _account_type(v: Any) -> str:
    if isinstance(v, str):
        return "NETTED" if v.upper().startswith("NET") else "HEDGED"
    return "NETTED" if v == 1 else "HEDGED"


def _extract(resp: Any) -> Any:
    """Unwrap a raw ProtoMessage envelope if the session did not already."""
    if hasattr(resp, "position") or not hasattr(resp, "payload"):
        return resp
    from ctrader_open_api import Protobuf
    return Protobuf.extract(resp)


class DemoBroker:
    """Real orders on the demo account over the session. verified_demo is asserted before EVERY send."""
    name = "demo"

    def __init__(self, session: SessionLike):
        self._s = session

    @property
    def account_type(self) -> str:
        return _account_type(self._s.trader_info.get("account_type"))

    @property
    def money_digits(self) -> int:
        return int(self._s.trader_info.get("money_digits") or 2)

    def _send(self, msg: Any) -> defer.Deferred:
        if not getattr(self._s, "verified_demo", False):
            raise RefusedError("refusing to send: session is not a verified demo account")
        return self._s.send(msg)

    def place_entry(self, spec, side, volume, mode, limit_price, expiry_ms, stop_rel,
                    client_order_id, label, comment, take_profit_rel=None) -> defer.Deferred:
        from ctrader_open_api.messages import OpenApiMessages_pb2 as m
        from ctrader_open_api.messages import OpenApiModelMessages_pb2 as mm
        if not getattr(self._s, "verified_demo", False):
            raise RefusedError("refusing to send: session is not a verified demo account")
        if volume <= 0:
            raise RefusedError("volume must be positive")
        req = m.ProtoOANewOrderReq()
        req.ctidTraderAccountId = self._s.account_id
        req.symbolId = spec.symbol_id
        req.tradeSide = mm.BUY if side is Side.BUY else mm.SELL
        req.volume = int(volume)
        req.label = label
        req.comment = comment[:512]
        req.clientOrderId = client_order_id
        if mode is ExecMode.MAKER:
            if limit_price is None or expiry_ms is None:
                raise RefusedError("maker order needs limit_price and expiry_ms")
            req.orderType = mm.LIMIT
            req.limitPrice = price_to_float(spec, limit_price)
            req.timeInForce = mm.GOOD_TILL_DATE
            req.expirationTimestamp = int(expiry_ms)
        else:
            req.orderType = mm.MARKET
        if stop_rel:
            req.relativeStopLoss = int(stop_rel)
        if take_profit_rel:
            req.relativeTakeProfit = int(take_profit_rel)
        return self._send(req)

    def cancel(self, order_id: int) -> defer.Deferred:
        from ctrader_open_api.messages import OpenApiMessages_pb2 as m
        req = m.ProtoOACancelOrderReq()
        req.ctidTraderAccountId = self._s.account_id
        req.orderId = int(order_id)
        return self._send(req)

    def close(self, position_id: int, volume: int) -> defer.Deferred:
        from ctrader_open_api.messages import OpenApiMessages_pb2 as m
        req = m.ProtoOAClosePositionReq()
        req.ctidTraderAccountId = self._s.account_id
        req.positionId = int(position_id)
        req.volume = int(volume)
        return self._send(req)

    def reconcile(self) -> defer.Deferred:
        from ctrader_open_api.messages import OpenApiMessages_pb2 as m
        req = m.ProtoOAReconcileReq()
        req.ctidTraderAccountId = self._s.account_id
        d = self._send(req)
        d.addCallback(self._convert_reconcile)
        return d

    @staticmethod
    def _convert_reconcile(resp: Any):
        from ctrader_open_api.messages import OpenApiModelMessages_pb2 as mm
        res = _extract(resp)

        def side(v):
            return Side.BUY if v == mm.BUY else Side.SELL
        positions = [BrokerPosition(p.positionId, p.tradeData.symbolId, side(p.tradeData.tradeSide),
                                    p.tradeData.volume, p.price, p.tradeData.label or None,
                                    p.tradeData.openTimestamp) for p in res.position]
        orders = [BrokerOrder(o.orderId, o.tradeData.symbolId, side(o.tradeData.tradeSide), o.tradeData.volume,
                              o.clientOrderId or None, o.tradeData.label or None,
                              mm.ProtoOAOrderType.Name(o.orderType),
                              o.expirationTimestamp or None, o.limitPrice or None, o.positionId or None)
                  for o in res.order]
        return positions, orders


# --- order manager --------------------------------------------------------------------------------

class State(Enum):
    IDLE = "IDLE"
    PENDING_NEW = "PENDING_NEW"
    WORKING = "WORKING"
    PARTIAL = "PARTIAL"
    OPEN = "OPEN"
    EXIT_PENDING = "EXIT_PENDING"
    CLOSED = "CLOSED"
    RECONCILING = "RECONCILING"
    CANCEL_PENDING = "CANCEL_PENDING"


_ENTRY_STATES = (State.PENDING_NEW, State.WORKING, State.PARTIAL, State.CANCEL_PENDING)


@dataclass
class _Sym:
    symbol_id: int
    spec: Optional[SymbolSpec] = None
    state: State = State.IDLE
    prev_state: Optional[State] = None      # state to resolve when RECONCILING
    # entry
    side: Optional[Side] = None
    requested: int = 0
    filled: int = 0
    entry_value: float = 0.0                # sum(price * volume)
    entry_comm: int = 0
    coid: Optional[str] = None
    order_id: Optional[int] = None
    position_id: Optional[int] = None
    signal_id: str = ""
    signal_mid: Optional[float] = None
    fill_mid: Optional[float] = None
    entry_ms: int = 0
    exit_at_ms: int = 0
    exec_mode: ExecMode = ExecMode.TAKER
    expiry_ms: Optional[int] = None
    want_exit: Optional[str] = None         # exit as soon as the entry settles
    cancel_rejected: bool = False
    adverse_bps: Optional[float] = None
    last_dec: Optional[tuple] = None        # (now_ms, Quote) of the latest handle() call: the decision quote
    entry_send: Optional[dict] = None       # quote snapshot + local ms when the entry / exit was sent
    exit_send: Optional[dict] = None
    entry_recv_ms: Optional[int] = None     # local / broker clock of the last entry / exit fill
    entry_broker_ms: Optional[int] = None
    exit_recv_ms: Optional[int] = None
    exit_broker_ms: Optional[int] = None
    ostats: dict = field(default_factory=dict)   # per clientOrderId: fills, volume, value, acked, created
    # exit
    exit_reason: Optional[str] = None
    exit_coid: Optional[str] = None
    exit_order_id: Optional[int] = None
    closed: int = 0
    exit_value: float = 0.0
    exit_gross: Optional[int] = None
    exit_comm: int = 0
    exit_swap: int = 0
    exit_md: Optional[int] = None
    exit_ms: int = 0
    exit_attempts: int = 0
    pending_flip: Optional[Intent] = None
    flip_now_ms: int = 0
    timers: dict = field(default_factory=dict)
    gen: int = 0                            # +1 on every transition (the sweep skips symbols that moved)
    late_added: bool = False                # late entry volume added while the exit was in flight


@dataclass
class _Orphan:
    """An own position the state machine does not track (late fill, reconcile extra, sweep find): it is
    closed at once and written as a trade with reason `reason` ("late_fill" | "untracked")."""
    symbol_id: int
    position_id: Optional[int]
    side: Optional[Side]
    volume: int
    reason: str
    entry_price: Optional[float] = None
    entry_ms: int = 0
    entry_coid: Optional[str] = None
    entry_comm: int = 0
    signal_id: str = ""
    exit_coid: Optional[str] = None
    exit_order_id: Optional[int] = None
    sent_ms: int = 0
    attempts: int = 0
    closed: int = 0
    exit_value: float = 0.0
    gross: Optional[int] = None
    comm: int = 0
    swap: int = 0
    md: Optional[int] = None
    timer: Any = None
    volume_known: bool = False              # volume read from the broker (reconcile): later entry fills do not add


def _mid(q: Optional[Quote]) -> Optional[float]:
    return None if q is None else (q.bid + q.ask) / 2 / PRICE_SCALE


class OrderManager:
    """Per-symbol order/position state machine driven by intents and execution reports."""

    def __init__(self, broker: Broker, journal, clock: Clock, settings: Settings,
                 mode: RunMode, exec_mode: ExecMode):
        if mode is RunMode.DRY_RUN and broker.name != "sim":
            raise ValueError("DRY_RUN requires the sim broker (refusing to run dry with a real broker)")
        if mode is RunMode.DEMO and broker.name != "demo":
            raise ValueError("DEMO mode requires the demo broker")
        self.broker, self.journal, self.clock, self.settings = broker, journal, clock, settings
        self.mode, self.exec_mode = mode, exec_mode
        self.tf = _tf.of(settings)
        roles = _roles.of(settings)
        # hold_bars (strategy roles): the time exit is hold_bars slots after the entry slot (1 = the next slot, the
        # pre-roles rule); with hold_bars > 1 the scheduled exit is journalled (position_exits) for a restart
        self.hold_bars = roles.hold_bars
        self.signal_key = roles.direction           # names the strategy in the entry comment
        if self.hold_bars > 1:
            journal.enable_roles()
        # [strategy] take_profit_k (config._validate_take_profit): 0 = off, the pre-take-profit bot exactly
        self.take_profit_k = float(getattr(settings, "take_profit_k", 0) or 0)
        self.server_close_reason = SERVER_CLOSE_REASON_TP if self.take_profit_k > 0 else SERVER_CLOSE_REASON
        self._syms: dict[int, _Sym] = {}
        self._quotes: dict[int, Quote] = {}
        self._pending_flat: Optional[str] = None
        self.foreign: tuple = ([], [])   # last startup reconcile: positions/orders this instance does not own
        self._orphans: list[_Orphan] = []          # own positions being closed outside the state machine
        self._flat_ms: int = 0                     # last flatten_all (a late fill after it is exited at once)
        self._flat_reason: Optional[str] = None
        self._sweeping = False

    def _owns(self, label: Optional[str]) -> bool:
        owns = getattr(self.settings, "owns_label", None)
        return owns(label) if owns else label == getattr(self.settings, "label", None)

    @property
    def _label(self) -> str:
        return getattr(self.settings, "order_label", None) or self.settings.label

    def _coid(self, name, slot_s: int, leg: str) -> str:
        return f"{getattr(self.settings, 'coid_prefix', '')}{name}-{slot_s}-{leg}"

    def entry_comment(self, intent: Intent) -> str:
        """`ax1m poc_reversion_1h z=+1.23 sig=41-1795167000` (ProtoOANewOrderReq.comment, <= 512)."""
        z = "" if intent.z is None else f" z={intent.z:+.2f}"
        return f"{self._label} {self.signal_key}{z} sig={intent.signal_id}"[:512]

    # ----- public ---------------------------------------------------------------------------------
    def on_quote(self, quote: Quote) -> None:
        self._quotes[quote.symbol_id] = quote

    def position_view(self, symbol_id: int) -> Optional[PositionView]:
        st = self._syms.get(symbol_id)
        if st is None or st.filled <= 0 or st.state not in (State.OPEN, State.EXIT_PENDING, State.PARTIAL,
                                                            State.CANCEL_PENDING, State.RECONCILING):
            return None
        if st.state is State.RECONCILING and st.prev_state not in (State.EXIT_PENDING, State.CANCEL_PENDING):
            return None
        return PositionView(symbol_id, st.side, st.filled - st.closed, st.entry_value / st.filled,
                            st.entry_ms, st.exit_at_ms, st.position_id if self.mode is RunMode.DEMO else None)

    def state_of(self, symbol_id: int) -> State:
        st = self._syms.get(symbol_id)
        return st.state if st else State.IDLE

    def open_count(self) -> int:
        """Symbols that are not IDLE (working orders count: they will become positions). Orphan positions
        being closed are not counted (see orphans())."""
        return sum(1 for s in self._syms.values() if s.state is not State.IDLE)

    def orphans(self) -> list:
        """(symbol_id, position_id, volume, reason) of own positions being closed outside the state machine."""
        return [(o.symbol_id, o.position_id, o.volume, o.reason) for o in self._orphans]

    def _snap(self, symbol_id: int, now_ms: int, q: Optional[Quote] = None) -> dict:
        """Quote snapshot (bid/ask/spread in price units, the quote's own ts and its age on the local clock)."""
        q = q if q is not None else self._quotes.get(symbol_id)
        if q is None:
            return {}
        return {"bid": q.bid / PRICE_SCALE, "ask": q.ask / PRICE_SCALE, "quote_ms": q.ts_ms,
                "quote_age_ms": now_ms - q.ts_ms, "spread": (q.ask - q.bid) / PRICE_SCALE}

    def _order_timing(self, st: _Sym, coid: str, r: ExecReport, fill: bool) -> dict:
        """Order-row columns derived from one report: ack, broker create/update, first/last fill, vwap."""
        recv = self.clock.now_ms()
        o = st.ostats.setdefault(coid, {"n": 0, "vol": 0, "val": 0.0, "ack": False})
        upd: dict = {}
        if r.order_create_ms and "create" not in o:
            o["create"] = True
            upd["order_create_ms"] = r.order_create_ms
        if r.order_update_ms:
            upd["order_update_ms"] = r.order_update_ms
        if r.execution_type == "ORDER_ACCEPTED" and not o["ack"]:
            o["ack"] = True
            upd.update(ack_recv_ms=recv, ack_broker_ms=r.ts_ms or None)
        if fill:
            o["n"] += 1
            o["vol"] += r.filled_volume
            o["val"] += (r.price or 0.0) * r.filled_volume
            if o["n"] == 1:
                upd.update(first_fill_recv_ms=recv, first_fill_broker_ms=r.ts_ms or None)
            upd.update(last_fill_recv_ms=recv, last_fill_broker_ms=r.ts_ms or None, fill_count=o["n"],
                       filled_volume=o["vol"], vwap=o["val"] / o["vol"] if o["vol"] else None)
        return upd

    def _fill_extra(self, st: _Sym, r: ExecReport, recv: int) -> dict:
        return dict(recv_ms=recv, broker_ts_ms=r.ts_ms or None, broker_create_ms=r.deal_create_ms,
                    deal_id=r.deal_id, deal_volume=r.deal_volume, **self._snap(st.symbol_id, recv))

    def _order_error(self, coid: Optional[str], r: ExecReport) -> dict:
        return {"error_code": r.error_code, "error_desc": r.error_desc} if coid and r.error_code else {}

    def handle(self, intent: Intent, spec: SymbolSpec, quote: Optional[Quote], now_ms: int) -> None:
        st = self._sym(intent.symbol_id, spec)
        if quote is not None:
            self._quotes[intent.symbol_id] = quote
        st.last_dec = (now_ms, quote if quote is not None else self._quotes.get(intent.symbol_id))
        k = intent.kind
        if k is IntentKind.NONE:
            return
        if k is IntentKind.HOLD:
            if st.state is State.OPEN:
                if self.hold_bars == 1:
                    st.exit_at_ms += self.tf.slot_ms
                    # unchanged pre-roles line: the delay is passed in ms where _arm_exit_timer takes seconds, so
                    # after a one-bar rollover the backstop fires ~1000x late (docs/CHANGELOG.md 2026-11-22 finding)
                    self._arm_exit_timer(st, st.exit_at_ms + EXIT_BACKSTOP_S * 1000 - now_ms)
                else:       # rollover: exit hold_bars slots after this decision's slot (factory exit_at = i + hold)
                    slot_len = self.tf.slot_s
                    st.exit_at_ms = (now_ms // 1000 // slot_len * slot_len + self.hold_bars * slot_len
                                     + self.settings.grace_s) * 1000
                    self._save_exit(st, now_ms)
                    self._arm_exit_timer(st, (st.exit_at_ms + EXIT_BACKSTOP_S * 1000 - now_ms) / 1000)
                self.journal.record_transition(st.symbol_id, "OPEN", "OPEN", st.coid,
                                               f"hold: exit_at={st.exit_at_ms}", now_ms)
            return
        if k is IntentKind.EXIT:
            self._request_exit(st, intent.reason if intent.reason in TRADE_REASONS else "time", now_ms)
        elif k is IntentKind.FLIP:
            if st.state is State.IDLE:
                self._enter(st, intent, now_ms)
            elif st.state is State.OPEN and st.side is not intent.side:
                st.pending_flip, st.flip_now_ms = intent, now_ms
                self._request_exit(st, "flip", now_ms)
            else:
                self.journal.record_transition(st.symbol_id, st.state.value, st.state.value, st.coid,
                                               "flip_ignored", now_ms)
        elif k is IntentKind.ENTER:
            self._enter(st, intent, now_ms)

    def cancel_working(self, reason: str, now_ms: Optional[int] = None) -> None:
        """Cancel own resting entry orders only (a filled part stays open)."""
        now = now_ms or self.clock.now_ms()
        for st in list(self._syms.values()):
            if st.state in (State.WORKING, State.PARTIAL):
                self._cancel_working(st, reason, None, now)

    def flatten_all(self, reason: str, now_ms: Optional[int] = None) -> None:
        """Cancel working orders and close positions (kill, session end, disconnect, shutdown)."""
        now = now_ms or self.clock.now_ms()
        self._flat_ms, self._flat_reason = self.clock.now_ms(), reason
        for st in list(self._syms.values()):
            st.pending_flip = None
            self._request_exit(st, reason, now)

    def startup_reconcile(self, specs: Optional[dict] = None, guard: Optional[Callable] = None) -> defer.Deferred:
        """Adopt own positions (close at once when past exit_at), cancel own resting orders. Positions and
        orders with a label this instance does not own are left alone (kept in `self.foreign`).
        `guard(positions, orders)` runs first and may raise (e.g. RefusedError) to stop before anything is sent."""
        specs = specs or {}
        d = defer.maybeDeferred(self.broker.reconcile)
        if guard is not None:
            d.addCallback(lambda res: (guard(*res), res)[1])
        d.addCallback(self._startup_apply, specs)
        return d

    # ----- broker events --------------------------------------------------------------------------
    def on_execution_event(self, raw: Any) -> None:
        self.on_report(to_exec_report(raw, getattr(self.broker, "money_digits", None)))

    def on_order_error(self, raw: Any) -> None:
        self.on_report(to_error_report(raw, self.clock.now_ms()))

    def on_report(self, r: ExecReport) -> None:
        now = r.ts_ms or self.clock.now_ms()
        if r.execution_type == "ORDER_ERROR":
            return self._on_error(r, now)
        et = r.execution_type
        if et in ("SWAP", "DEPOSIT_WITHDRAW", "BONUS_DEPOSIT_WITHDRAW", "ORDER_REPLACED"):
            return
        fill = et in FILL_TYPES and r.filled_volume > 0
        if r.order_type == PROTECTIVE and not fill:
            # a position's stop order was placed / amended / cancelled (cTrader cancels it when the position
            # closes): never an entry or exit event. On 2026-11-20 such a cancel, arriving right after a flip's
            # close, was taken for the new entry's cancel and its real fill was then ignored.
            log.debug("protective order event %s order=%s position=%s", et, r.order_id, r.position_id)
            return
        o = self._orphan_of(r)
        if o is not None:
            return self._on_orphan_report(o, r, now)
        st = self._find(r)
        if st is None:
            if fill and self._own_report(r):
                self._late_fill(None, r, now)          # own fill nobody tracks: never ignored
            return                                   # foreign label / unknown: not ours
        if self._is_exit_report(st, r):
            self._on_exit_report(st, r, now)
        elif st.state in _ENTRY_STATES or (st.state is State.RECONCILING and st.prev_state in _ENTRY_STATES):
            self._on_entry_report(st, r, now)
        elif st.state is State.OPEN and r.gross_profit is not None:
            self._on_exit_report(st, r, now)         # server-side stop (or external close)
        elif fill:
            self._late_fill(st, r, now)
        else:
            self.journal.record_transition(st.symbol_id, st.state.value, st.state.value, r.client_order_id,
                                           f"ignored {et}", now)

    def _own_report(self, r: ExecReport) -> bool:
        """An explicit own label, or (only when the report carries no label) an own clientOrderId.

        A labelled report is decided by its label alone, and a clientOrderId must be exactly
        "<own instance>-<symbol>-<slot s>-<leg>": a bare prefix test would make instance "ax5m" claim
        "ax5m-bn-BTCUSD-...-E" (instance "ax5m-bn") and close the other bot's fresh position as a late fill."""
        if r.label:
            return r.label in getattr(self.settings, "own_labels", (self._label,))
        return own_coid(getattr(self.settings, "coid_prefix", ""), r.client_order_id)

    # ----- internals: lookup ----------------------------------------------------------------------
    def _sym(self, symbol_id: int, spec: Optional[SymbolSpec] = None) -> _Sym:
        st = self._syms.setdefault(symbol_id, _Sym(symbol_id))
        if spec is not None:
            st.spec = spec
        return st

    def _find(self, r: ExecReport) -> Optional[_Sym]:
        for st in self._syms.values():
            if r.client_order_id and r.client_order_id in (st.coid, st.exit_coid):
                return st
        for st in self._syms.values():
            if r.order_id is not None and r.order_id in (st.order_id, st.exit_order_id):
                return st
        for st in self._syms.values():
            if r.position_id is not None and st.position_id == r.position_id:
                return st
        # no label-only fallback: a report that names neither the symbol's clientOrderId, orderId nor
        # positionId is about some other order/position (e.g. the previous position's stop order) and must
        # not be taken for the current entry or position (DESIGN.md section 3, "Late fills")
        return None

    def _set(self, st: _Sym, new: State, detail: str = "", now_ms: Optional[int] = None) -> None:
        old = st.state
        st.state = new
        st.gen += 1
        self.journal.record_transition(st.symbol_id, old.value, new.value, st.exit_coid if new in (
            State.EXIT_PENDING,) else st.coid, detail, now_ms or self.clock.now_ms())

    def _cancel_timer(self, st: _Sym, key: str) -> None:
        t = st.timers.pop(key, None)
        if t is not None and t.active():
            t.cancel()

    def _arm(self, st: _Sym, key: str, delay_s: float, fn: Callable, *args) -> None:
        self._cancel_timer(st, key)
        st.timers[key] = self.clock.call_later(max(delay_s, 0.0), fn, st, *args)

    def _arm_exit_timer(self, st: _Sym, delay_s: float) -> None:
        self._arm(st, "exit", delay_s, self._exit_timer)

    # ----- internals: entry -----------------------------------------------------------------------
    def _enter(self, st: _Sym, intent: Intent, now_ms: int) -> None:
        spec, s = st.spec, self.settings
        if st.state is not State.IDLE:
            return self._note(st, now_ms, "enter_ignored: not idle")
        if self.open_count() >= s.max_positions:
            return self._note(st, now_ms, "enter_ignored: max_positions")
        if intent.side is None or spec is None:
            return self._note(st, now_ms, "enter_ignored: no side/spec")
        vol = normalise_volume(spec, intent.size_mult, s.base_size_x_min)
        if vol <= 0:
            return self._note(st, now_ms, "enter_ignored: size below minimum")
        slot_len = self.tf.slot_s
        slot_s = now_ms // 1000 // slot_len * slot_len
        coid = self._coid(spec.name, slot_s, "E")
        if self.journal.has_client_order_id(coid):
            return self._note(st, now_ms, f"enter_ignored: duplicate clientOrderId {coid}")
        q = self._quotes.get(st.symbol_id)
        ref = (q.ask if intent.side is Side.BUY else q.bid) if q else (intent.limit_price or 0)
        mode = self.exec_mode
        limit = expiry = None
        if mode is ExecMode.MAKER:
            if intent.limit_price is None or intent.expiry_ms is None:
                return self._note(st, now_ms, "enter_ignored: maker without limit/expiry")
            limit, expiry = round_price(spec, intent.limit_price), intent.expiry_ms
        stop = clamp_stop_rel(spec, intent.stop_rel, ref) if ref else intent.stop_rel
        tp = take_profit_rel(spec, stop, self.take_profit_k, ref) if self.take_profit_k > 0 else None
        st.side, st.requested, st.filled, st.entry_value, st.entry_comm = intent.side, vol, 0, 0.0, 0
        st.coid, st.order_id, st.position_id = coid, None, None
        st.signal_id, st.signal_mid, st.fill_mid = intent.signal_id, _mid(q), None
        st.exec_mode, st.expiry_ms = mode, expiry
        st.exit_at_ms = (slot_s + self.hold_bars * slot_len + s.grace_s) * 1000
        st.want_exit = st.exit_reason = st.exit_coid = st.exit_order_id = None
        st.closed, st.exit_value, st.exit_gross, st.exit_comm, st.exit_swap = 0, 0.0, None, 0, 0
        st.exit_attempts, st.cancel_rejected, st.entry_ms, st.late_added = 0, False, now_ms, False
        st.ostats, st.exit_send, st.entry_recv_ms, st.entry_broker_ms = {}, None, None, None
        st.exit_recv_ms = st.exit_broker_ms = None
        send_ms = self.clock.now_ms()
        st.entry_send = dict(self._snap(st.symbol_id, send_ms), send_ms=send_ms)
        dec = st.last_dec[1] if st.last_dec and st.last_dec[0] == now_ms else None
        self.journal.record_order(coid, ts_ms=now_ms, symbol_id=st.symbol_id, side=intent.side, volume=vol,
                                  kind="ENTRY", order_type="LIMIT" if limit else "MARKET", limit_price=limit,
                                  expiry_ms=expiry, stop_rel=stop, signal_id=intent.signal_id,
                                  label=self._label, status="SENT", slot_end_ms=slot_s * 1000, decision_ms=now_ms,
                                  send_ms=send_ms, **self._pfx("dec", self._snap(st.symbol_id, now_ms, dec)),
                                  **self._pfx("send", st.entry_send))
        log.info("order %s %s %s %s vol=%s limit=%s (%s)", st.spec.name if st.spec else st.symbol_id,
                 intent.side.name, "LIMIT" if limit else "MARKET", mode.value, vol, limit, coid)
        self._set(st, State.PENDING_NEW, f"send {mode.value} {intent.side.name} {vol}"
                  + (f" stop_rel={stop} tp_rel={tp}" if tp else ""), now_ms)
        self._arm(st, "reply", REPLY_TIMEOUT_S, self._reply_timeout, State.PENDING_NEW)
        comment = self.entry_comment(intent)
        tp_kw = {"take_profit_rel": tp} if tp else {}     # off: the call is exactly the pre-take-profit one
        self._send(st, State.PENDING_NEW, lambda: self.broker.place_entry(
            spec, intent.side, vol, mode, limit, expiry, stop, coid, self._label, comment, **tp_kw))

    @staticmethod
    def _pfx(prefix: str, snap: dict) -> dict:
        return {f"{prefix}_{k}": v for k, v in snap.items() if k != "send_ms"}

    def _note(self, st: _Sym, now_ms: int, text: str) -> None:
        self.journal.record_transition(st.symbol_id, st.state.value, st.state.value, st.coid, text, now_ms)

    def _send(self, st: _Sym, expected: State, call: Callable[[], defer.Deferred]) -> None:
        """Run a broker call; failures revert (refused) or wait for the reply timer."""
        marker = (st.coid, st.exit_coid)
        try:
            d = call()
        except RefusedError as e:
            return self._send_failed(st, expected, marker, e, refused=True)
        except Exception as e:                      # noqa: BLE001
            return self._send_failed(st, expected, marker, e, refused=False)
        if isinstance(d, defer.Deferred):
            d.addErrback(lambda f: self._send_failed(st, expected, marker, f.value,
                                                      refused=f.check(RefusedError) is not None))

    def _send_failed(self, st: _Sym, expected: State, marker, err, refused: bool) -> None:
        now = self.clock.now_ms()
        if st.state is not expected or marker != (st.coid, st.exit_coid):
            return
        self.journal.record_risk_event("send_failed" if not refused else "send_refused",
                                       f"{type(err).__name__}: {err}", st.symbol_id, now,
                                       error_code="LOCAL_REFUSED" if refused else "SEND_FAILED",
                                       error_desc=f"{type(err).__name__}: {err}"[:500],
                                       client_order_id=marker[1] if expected is State.EXIT_PENDING else marker[0])
        coid = marker[1] if expected is State.EXIT_PENDING else marker[0]
        if coid:
            self.journal.update_order(coid, error_code="LOCAL_REFUSED" if refused else "SEND_FAILED",
                                      error_desc=f"{type(err).__name__}: {err}"[:500])
        if not refused:
            return                                   # the reply timer reconciles
        self._cancel_timer(st, "reply")
        if expected is State.PENDING_NEW:
            self._entry_dead(st, "refused", now)
        elif expected is State.EXIT_PENDING:
            self._exit_failed(st, "refused", now)

    def _reply_timeout(self, st: _Sym, expected: State) -> None:
        if st.state is not expected:
            return
        st.prev_state = expected
        self._set(st, State.RECONCILING, "no reply in 5s")
        self._reconcile(st)

    def _entry_dead(self, st: _Sym, why: str, now_ms: int) -> None:
        """Entry finished with nothing filled: IDLE (or flip bookkeeping cleared)."""
        for k in list(st.timers):
            self._cancel_timer(st, k)
        self._set(st, State.IDLE, why, now_ms)
        st.pending_flip = None

    def _on_entry_report(self, st: _Sym, r: ExecReport, now: int) -> None:
        et = r.execution_type
        if st.coid:
            self.journal.update_order(st.coid, status=et, **({"order_id": r.order_id} if r.order_id else {}),
                                      **self._order_timing(st, st.coid, r, et in ("ORDER_PARTIAL_FILL", "ORDER_FILLED")),
                                      **(self._order_error(st.coid, r) if et == "ORDER_REJECTED" else {}))
        if r.order_id and st.order_id is None:
            st.order_id = r.order_id
        if r.position_id and st.position_id is None:
            st.position_id = r.position_id
        if et == "ORDER_ACCEPTED":
            self._cancel_timer(st, "reply")
            if st.state in (State.PENDING_NEW, State.RECONCILING):
                if st.state is State.RECONCILING:
                    st.prev_state = None
                self._set(st, State.WORKING, "accepted", now)
                if st.exec_mode is ExecMode.MAKER and st.expiry_ms:
                    self._arm(st, "expiry", (st.expiry_ms - now) / 1000 + REPLY_TIMEOUT_S, self._expiry_timer)
            if st.want_exit:
                self._request_exit(st, st.want_exit, now)
        elif et in ("ORDER_PARTIAL_FILL", "ORDER_FILLED"):
            self._cancel_timer(st, "reply")
            self._record_entry_fill(st, r, now)
            if et == "ORDER_FILLED" or st.filled >= st.requested:
                self._go_open(st, now)
            else:
                st.prev_state = None
                if st.state is not State.CANCEL_PENDING:
                    self._set(st, State.PARTIAL, f"partial {st.filled}/{st.requested}", now)
        elif et in ("ORDER_CANCELLED", "ORDER_EXPIRED"):
            self._cancel_timer(st, "reply")
            self._cancel_timer(st, "expiry")
            if st.filled > 0:
                self._go_open(st, now)
            else:
                self._entry_dead(st, et.lower(), now)
        elif et == "ORDER_REJECTED":
            self._cancel_timer(st, "reply")
            self.journal.record_risk_event("order_reject", r.error_code or "", st.symbol_id, now,
                                           error_code=r.error_code, error_desc=r.error_desc,
                                           client_order_id=st.coid, order_id=r.order_id)
            if st.filled > 0:
                self._go_open(st, now)
            else:
                self._entry_dead(st, f"rejected {r.error_code or ''}", now)
        elif et == "ORDER_CANCEL_REJECTED":
            self._cancel_rejected(st, now)

    def _cancel_rejected(self, st: _Sym, now: int) -> None:
        """Cancel rejected: the order is probably filling. Wait for the fill (then OPEN)."""
        st.cancel_rejected = True
        self.journal.record_risk_event("cancel_rejected", st.coid or "", st.symbol_id, now)
        self._set(st, State.CANCEL_PENDING, "cancel rejected: waiting for fill", now)
        self._arm(st, "reply", REPLY_TIMEOUT_S, self._reply_timeout, State.CANCEL_PENDING)

    def _record_entry_fill(self, st: _Sym, r: ExecReport, now: int) -> None:
        vol = r.filled_volume
        st.filled += vol
        st.entry_value += (r.price or 0.0) * vol
        st.entry_comm += r.commission or 0
        st.fill_mid = _mid(self._quotes.get(st.symbol_id)) or st.fill_mid
        recv = self.clock.now_ms()
        st.entry_recv_ms, st.entry_broker_ms = recv, r.ts_ms or None
        log.info("fill entry sym=%s %s px=%s vol=%s (%s)", st.symbol_id, r.execution_type, r.price, vol, st.coid)
        self.journal.record_fill(ts_ms=now, symbol_id=st.symbol_id, client_order_id=st.coid,
                                 order_id=r.order_id, position_id=r.position_id, deal=r.execution_type,
                                 side=r.side or st.side, price=r.price, volume=vol, commission=r.commission,
                                 gross=r.gross_profit, swap=r.swap, money_digits=r.money_digits,
                                 **self._fill_extra(st, r, recv))

    def _go_open(self, st: _Sym, now: int) -> None:
        self._cancel_timer(st, "reply")
        self._cancel_timer(st, "expiry")
        st.prev_state = None
        if st.filled <= 0:
            return self._entry_dead(st, "no fill", now)
        st.entry_ms = now
        adverse = None
        if st.signal_mid and st.fill_mid:
            adverse = st.side.value * (st.fill_mid - st.signal_mid) / st.signal_mid * 1e4
        st.adverse_bps = adverse
        self._set(st, State.OPEN, f"filled {st.filled} @ {st.entry_value / st.filled:.5f}", now)
        self._save_exit(st, now)
        self._arm_exit_timer(st, (st.exit_at_ms + EXIT_BACKSTOP_S * 1000 - now) / 1000)
        if st.want_exit:
            self._request_exit(st, st.want_exit, now)

    def _save_exit(self, st: _Sym, now_ms: int) -> None:
        """hold_bars > 1: journal the scheduled exit of the open position (restart recovery, _startup_apply)."""
        if self.hold_bars > 1 and st.position_id is not None:
            self.journal.record_position_exit(st.position_id, symbol_id=st.symbol_id, client_order_id=st.coid,
                                              signal_id=st.signal_id, exit_at_ms=st.exit_at_ms,
                                              hold_bars=self.hold_bars, updated_ms=now_ms)

    def _expiry_timer(self, st: _Sym) -> None:
        if st.state in (State.WORKING, State.PARTIAL):
            self._cancel_working(st, "expiry", None, self.clock.now_ms())

    def _cancel_working(self, st: _Sym, why: str, want_exit: Optional[str], now_ms: int) -> None:
        """Cancel the resting order; a filled part stays and is exited on schedule (unless want_exit)."""
        if want_exit:
            st.want_exit = want_exit
        if st.order_id is None:
            return
        self._set(st, State.CANCEL_PENDING, f"cancel for {why}", now_ms)
        self._arm(st, "reply", REPLY_TIMEOUT_S, self._reply_timeout, State.CANCEL_PENDING)
        self._send(st, State.CANCEL_PENDING, lambda: self.broker.cancel(st.order_id))

    # ----- internals: exit ------------------------------------------------------------------------
    def _exit_timer(self, st: _Sym) -> None:
        now = self.clock.now_ms()
        if st.state is not State.OPEN:
            return
        if now < st.exit_at_ms:
            return self._arm_exit_timer(st, (st.exit_at_ms - now) / 1000)
        self._request_exit(st, st.exit_reason or "time", now)

    def _next_exit_coid(self, st: _Sym, now_ms: int, leg: str = "X") -> str:
        slot_len = self.tf.slot_s
        slot_s = now_ms // 1000 // slot_len * slot_len
        name = st.spec.name if st.spec else st.symbol_id
        for n in range(1000):                       # bounded: never spin on a misbehaving journal
            c = self._coid(name, slot_s, f"{leg}{'' if n == 0 else n}")
            if not self.journal.has_client_order_id(c):
                return c
        raise RefusedError("no free exit clientOrderId")

    def _request_exit(self, st: _Sym, reason: str, now_ms: int) -> None:
        if st.state in (State.PENDING_NEW, State.WORKING, State.PARTIAL):
            st.want_exit = reason
            if st.state in (State.WORKING, State.PARTIAL):
                self._cancel_working(st, reason, reason, now_ms)
            return
        if st.state is State.CANCEL_PENDING:
            st.want_exit = reason
            return
        if st.state is not State.OPEN:
            return
        spec = st.spec
        vol = st.filled - st.closed
        st.exit_reason, st.want_exit = reason, None
        st.exit_coid = self._next_exit_coid(st, now_ms)
        st.exit_order_id, st.exit_attempts = None, st.exit_attempts + 1
        self._cancel_timer(st, "exit")
        netted = self.broker.account_type == "NETTED"
        send_ms = self.clock.now_ms()
        st.exit_send = dict(self._snap(st.symbol_id, send_ms), send_ms=send_ms)
        dec = st.last_dec[1] if st.last_dec and st.last_dec[0] == now_ms else None
        self.journal.record_order(st.exit_coid, ts_ms=now_ms, symbol_id=st.symbol_id,
                                  side=Side.SELL if st.side is Side.BUY else Side.BUY, volume=vol, kind="EXIT",
                                  order_type="MARKET" if netted else "CLOSE", signal_id=st.signal_id,
                                  label=self._label, position_id=st.position_id, status="SENT",
                                  slot_end_ms=now_ms // 1000 // self.tf.slot_s * self.tf.slot_s * 1000,
                                  decision_ms=now_ms, send_ms=send_ms,
                                  **self._pfx("dec", self._snap(st.symbol_id, now_ms, dec)),
                                  **self._pfx("send", st.exit_send))
        log.info("exit order sym=%s vol=%s reason=%s (%s)", st.symbol_id, vol, reason, st.exit_coid)
        self._set(st, State.EXIT_PENDING, f"close {vol} ({reason}, {'netted' if netted else 'hedged'})", now_ms)
        self._arm(st, "reply", REPLY_TIMEOUT_S, self._reply_timeout, State.EXIT_PENDING)
        if netted:
            opp = Side.SELL if st.side is Side.BUY else Side.BUY
            self._send(st, State.EXIT_PENDING, lambda: self.broker.place_entry(
                spec, opp, vol, ExecMode.TAKER, None, None, None, st.exit_coid, self._label,
                f"{self._label} exit sig={st.signal_id}"))
        else:
            self._send(st, State.EXIT_PENDING, lambda: self.broker.close(st.position_id, vol))

    def _is_exit_report(self, st: _Sym, r: ExecReport) -> bool:
        if st.state is State.EXIT_PENDING or (st.state is State.RECONCILING and
                                              st.prev_state is State.EXIT_PENDING):
            # a (late) report of the ENTRY order while the exit is in flight is not about the exit
            if r.client_order_id and r.client_order_id == st.coid and r.client_order_id != st.exit_coid:
                return False
            if (not r.client_order_id and r.order_id is not None and r.order_id == st.order_id
                    and r.order_id != st.exit_order_id):
                return False
            return True
        return False

    def _on_exit_report(self, st: _Sym, r: ExecReport, now: int) -> None:
        et = r.execution_type
        if st.state is State.OPEN:                   # server-side stop (or take-profit) / external close
            st.exit_reason = self.server_close_reason
            st.exit_attempts = 0
            self._cancel_timer(st, "exit")
            detail = f"closed by server ({st.exit_reason})"
            if self.take_profit_k > 0:               # evidence for telling a take-profit from a stop later
                entry = st.entry_value / st.filled if st.filled else None
                detail += f" order_type={r.order_type} px={r.price} entry={entry} gross={r.gross_profit}"
            self._set(st, State.EXIT_PENDING, detail, now)
        if st.exit_coid:
            self.journal.update_order(
                st.exit_coid, status=et, **self._order_timing(st, st.exit_coid, r, et in ("ORDER_PARTIAL_FILL", "ORDER_FILLED")),
                **(self._order_error(st.exit_coid, r) if et in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED") else {}))
        if r.order_id and st.exit_order_id is None:
            st.exit_order_id = r.order_id
        if et == "ORDER_ACCEPTED":
            self._cancel_timer(st, "reply")
            if st.state is State.RECONCILING:
                st.prev_state = None
                self._set(st, State.EXIT_PENDING, "accepted", now)
        elif et in ("ORDER_PARTIAL_FILL", "ORDER_FILLED"):
            self._cancel_timer(st, "reply")
            if st.state is State.RECONCILING:
                st.prev_state = None
                self._set(st, State.EXIT_PENDING, "fill while reconciling", now)
            vol = r.filled_volume
            st.closed += vol
            st.exit_value += (r.price or 0.0) * vol
            st.exit_ms = now
            recv = self.clock.now_ms()
            st.exit_recv_ms, st.exit_broker_ms = recv, r.ts_ms or None
            if r.gross_profit is not None:
                st.exit_gross = (st.exit_gross or 0) + r.gross_profit
            st.exit_comm += r.commission or 0
            st.exit_swap += r.swap or 0
            st.exit_md = r.money_digits or st.exit_md
            log.info("fill exit sym=%s %s px=%s vol=%s (%s)", st.symbol_id, et, r.price, vol, st.exit_coid)
            self.journal.record_fill(ts_ms=now, symbol_id=st.symbol_id, client_order_id=st.exit_coid,
                                     order_id=r.order_id, position_id=r.position_id, deal=et,
                                     side=r.side, price=r.price, volume=vol, commission=r.commission,
                                     gross=r.gross_profit, swap=r.swap, money_digits=r.money_digits,
                                     **self._fill_extra(st, r, recv))
            if st.late_added and 0 < st.closed < st.filled and et == "ORDER_FILLED":
                return self._exit_remainder(st, now)
            if et == "ORDER_FILLED" or st.closed >= st.filled:
                self._finalize(st, now)
        elif et in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"):
            self._cancel_timer(st, "reply")
            self.journal.record_risk_event("order_reject", f"exit {et} {r.error_code or ''}", st.symbol_id, now,
                                           error_code=r.error_code, error_desc=r.error_desc,
                                           client_order_id=st.exit_coid, order_id=r.order_id)
            if st.closed >= st.filled > 0:
                self._finalize(st, now)
            else:
                self._exit_failed(st, et.lower(), now)

    def _exit_remainder(self, st: _Sym, now: int) -> None:
        """The close filled but late entry volume was added meanwhile: close the rest at once."""
        st.late_added = False
        self._cancel_timer(st, "reply")
        st.prev_state = None
        self.journal.record_risk_event("late_fill", f"close the remaining {st.filled - st.closed} after the exit",
                                       st.symbol_id, now, client_order_id=st.coid)
        self._set(st, State.OPEN, f"exit remainder {st.filled - st.closed} (late fill)", now)
        st.exit_at_ms = min(st.exit_at_ms, now)
        self._request_exit(st, st.exit_reason or "time", now)

    def _exit_failed(self, st: _Sym, why: str, now: int) -> None:
        """Close did not go through: stay OPEN and retry (5 s, then 30 s after 5 attempts)."""
        self._cancel_timer(st, "reply")
        st.prev_state = None
        self._set(st, State.OPEN, f"exit failed ({why}), attempt {st.exit_attempts}", now)
        if st.exit_attempts >= 5:
            self.journal.record_risk_event("exit_failing", f"{st.exit_attempts} attempts", st.symbol_id, now)
        st.exit_at_ms = min(st.exit_at_ms, now)
        self._arm_exit_timer(st, 5 if st.exit_attempts < 5 else 30)

    def _finalize(self, st: _Sym, now: int) -> None:
        """Position is flat: write the trade, go CLOSED then IDLE, run a pending flip entry."""
        for k in list(st.timers):
            self._cancel_timer(st, k)
        sign = st.side.value
        entry = st.entry_value / st.filled if st.filled else None
        exit_p = st.exit_value / st.closed if st.closed else None
        q = self._quotes.get(st.symbol_id)
        exit_mid = _mid(q)
        pnl_price = sign * (exit_p - entry) / entry * 1e4 if entry and exit_p else None
        pnl_mid = sign * (exit_mid - st.signal_mid) / st.signal_mid * 1e4 if exit_mid and st.signal_mid else None
        markout = sign * (exit_mid - st.fill_mid) / st.fill_mid * 1e4 if exit_mid and st.fill_mid else None
        md = st.exit_md if st.exit_md is not None else getattr(self.broker, "money_digits", 2)
        scale = 10 ** md
        net = ((st.exit_gross or 0) + st.entry_comm + st.exit_comm + st.exit_swap) / scale \
            if st.exit_gross is not None else None
        sign_ = st.side.value
        es, xs = st.entry_send or {}, st.exit_send or {}
        e_px = (es.get("ask") if st.side is Side.BUY else es.get("bid"))
        x_px = (xs.get("bid") if st.side is Side.BUY else xs.get("ask"))
        e_slip = sign_ * (entry - e_px) / e_px * 1e4 if entry and e_px else None     # > 0: paid worse than the quote
        x_slip = sign_ * (x_px - exit_p) / x_px * 1e4 if exit_p and x_px else None
        e_spr = es["spread"] / ((es["ask"] + es["bid"]) / 2) * 1e4 if es.get("spread") is not None else None
        x_spr = xs["spread"] / ((xs["ask"] + xs["bid"]) / 2) * 1e4 if xs.get("spread") is not None else None
        self.journal.record_trade(
            exit_client_order_id=st.exit_coid, entry_send_ms=es.get("send_ms"), exit_send_ms=xs.get("send_ms"),
            entry_recv_ms=st.entry_recv_ms, exit_recv_ms=st.exit_recv_ms, entry_broker_ms=st.entry_broker_ms,
            exit_broker_ms=st.exit_broker_ms, entry_slip_bps=e_slip, exit_slip_bps=x_slip,
            entry_spread_bps=e_spr, exit_spread_bps=x_spr,
            symbol_id=st.symbol_id, side=st.side, volume=st.filled, signal_id=st.signal_id,
            client_order_id=st.coid, position_id=st.position_id, entry_ms=st.entry_ms, exit_ms=now,
            entry_price=entry, exit_price=exit_p, reason=st.exit_reason or "time", pnl_bps_mid=pnl_mid,
            pnl_bps_price=pnl_price, pnl_net=net,
            gross=None if st.exit_gross is None else st.exit_gross / scale,
            commission=(st.entry_comm + st.exit_comm) / scale, swap=st.exit_swap / scale, money_digits=md,
            adverse_bps=st.adverse_bps, markout_bps=markout)
        log.info("trade closed sym=%s %s reason=%s pnl_bps_price=%s pnl_net=%s", st.symbol_id, st.side.name,
                 st.exit_reason or "time", None if pnl_price is None else round(pnl_price, 2), net)
        self._set(st, State.CLOSED, f"closed {st.exit_reason}", now)
        flip = st.pending_flip
        st.pending_flip = None
        st.filled = st.closed = 0
        st.entry_value = 0.0
        st.position_id = st.order_id = st.coid = st.exit_coid = None
        self._set(st, State.IDLE, "", now)
        if flip is not None:
            self._enter(st, flip, st.flip_now_ms or now)

    # ----- late fills and orphans (DESIGN.md section 3, "Late fills") ---------------------------------
    def _late_fill(self, st: Optional[_Sym], r: ExecReport, now: int) -> None:
        """A fill of an own order that the state machine does not expect. Never ignored:
        - a closing deal of a position nobody tracks (e.g. an orphan's server stop): written as a trade;
        - more volume of the symbol's own entry while OPEN / closing: added to the tracked position;
        - the symbol's dead entry (cancelled, lost on reconcile, refused; symbol IDLE): the entry is resumed
          (OPEN, time exit of its slot, broker stop, trade row; exited at once after a flatten_all);
        - anything else (another order, the symbol busy, max_positions reached): the position is closed at
          once as an orphan, trade reason "late_fill"."""
        if r.gross_profit is not None:
            return self._untracked_close(r, now)
        et = r.execution_type
        own_entry = st is not None and st.coid is not None and (
            (r.client_order_id is not None and r.client_order_id == st.coid) or
            (r.order_id is not None and r.order_id == st.order_id))
        coid = r.client_order_id or (st.coid if own_entry else None)
        detail = (f"{et} {coid or r.order_id} vol={r.filled_volume} px={r.price} position={r.position_id}"
                  f"{'' if st is None else f' (symbol {st.state.value})'}")
        sid = r.symbol_id if r.symbol_id is not None else (st.symbol_id if st is not None else None)
        if own_entry and (st.state in (State.OPEN, State.EXIT_PENDING) or
                          (st.state is State.RECONCILING and st.prev_state is State.EXIT_PENDING)) \
                and r.position_id in (None, st.position_id) and st.filled > 0:
            self.journal.record_risk_event("late_fill", f"added to the open position: {detail}", st.symbol_id, now,
                                           client_order_id=coid, order_id=r.order_id)
            self._update_entry_order(st, r)
            self._record_entry_fill(st, r, now)
            st.requested = max(st.requested, st.filled)
            if st.state is not State.OPEN:
                st.late_added = True               # the close in flight covers the old volume only
            self._note(st, now, f"late fill added: position {st.filled - st.closed}")
            return
        max_pos = getattr(self.settings, "max_positions", 1)
        if own_entry and st.state is State.IDLE and st.filled == 0 and st.side is not None \
                and self.open_count() < max_pos:
            self.journal.record_risk_event("late_fill", f"entry resumed: {detail}", st.symbol_id, now,
                                           client_order_id=coid, order_id=r.order_id)
            if r.order_id:
                st.order_id = r.order_id
            if r.position_id:
                st.position_id = r.position_id
            st.prev_state, st.closed = None, 0
            self._update_entry_order(st, r)
            self._record_entry_fill(st, r, now)
            sent = (st.entry_send or {}).get("send_ms") or st.entry_ms
            if self._flat_ms and self._flat_ms >= sent:      # flattened after this entry was sent
                st.want_exit = self._flat_reason if self._flat_reason in TRADE_REASONS else "risk"
            self._go_open(st, now)
            return
        why = ("not this symbol's entry" if not own_entry else
               "max_positions" if st.state is State.IDLE and st.filled == 0 else f"symbol {st.state.value}")
        self.journal.record_risk_event("late_fill", f"closing at once ({why}): {detail}", sid, now,
                                       client_order_id=coid, order_id=r.order_id)
        log.warning("late fill %s: closing at once (%s)", detail, why)
        recv = self.clock.now_ms()
        self.journal.record_fill(ts_ms=now, symbol_id=sid, client_order_id=coid, order_id=r.order_id,
                                 position_id=r.position_id, deal=et, side=r.side, price=r.price,
                                 volume=r.filled_volume, commission=r.commission, gross=None, swap=r.swap,
                                 money_digits=r.money_digits, recv_ms=recv, broker_ts_ms=r.ts_ms or None,
                                 broker_create_ms=r.deal_create_ms, deal_id=r.deal_id, deal_volume=r.deal_volume)
        if coid and self.journal.has_client_order_id(coid):
            self.journal.update_order(coid, status=et, **({"order_id": r.order_id} if r.order_id else {}),
                                      **({"position_id": r.position_id} if r.position_id else {}))
        if sid is None:
            return
        side = r.side or (st.side if own_entry else None)
        self._start_orphan(_Orphan(sid, r.position_id, side, r.filled_volume, "late_fill", entry_price=r.price,
                                   entry_ms=now, entry_coid=coid, entry_comm=r.commission or 0,
                                   signal_id=st.signal_id if own_entry else ""), now)

    def _update_entry_order(self, st: _Sym, r: ExecReport) -> None:
        if st.coid and self.journal.has_client_order_id(st.coid):
            self.journal.update_order(st.coid, status=r.execution_type,
                                      **({"order_id": r.order_id} if r.order_id else {}),
                                      **({"position_id": r.position_id} if r.position_id else {}),
                                      **self._order_timing(st, st.coid, r, True))

    def _untracked_close(self, r: ExecReport, now: int) -> None:
        """A closing deal of an own position the bot does not track (e.g. an orphan's broker stop that
        fired before the close): written as a trade so the daily-loss gate and kill switch see the P&L."""
        sid = r.symbol_id
        recv = self.clock.now_ms()
        self.journal.record_risk_event("untracked_close", f"{r.execution_type} position={r.position_id} "
                                       f"vol={r.filled_volume} px={r.price} gross={r.gross_profit}", sid, now,
                                       client_order_id=r.client_order_id, order_id=r.order_id)
        log.warning("closing deal of an untracked own position %s on %s", r.position_id, sid)
        self.journal.record_fill(ts_ms=now, symbol_id=sid, client_order_id=r.client_order_id, order_id=r.order_id,
                                 position_id=r.position_id, deal=r.execution_type, side=r.side, price=r.price,
                                 volume=r.filled_volume, commission=r.commission, gross=r.gross_profit, swap=r.swap,
                                 money_digits=r.money_digits, recv_ms=recv, broker_ts_ms=r.ts_ms or None,
                                 deal_id=r.deal_id, deal_volume=r.deal_volume)
        side = None if r.side is None else (Side.SELL if r.side is Side.BUY else Side.BUY)   # the position's side
        o = _Orphan(sid, r.position_id, side, r.filled_volume, "untracked", entry_price=r.close_entry_price,
                    entry_coid=f"untracked-{r.position_id}")
        o.closed, o.exit_value = r.filled_volume, (r.price or 0.0) * r.filled_volume
        o.gross, o.comm, o.swap, o.md = r.gross_profit, r.commission or 0, r.swap or 0, r.money_digits
        o.exit_coid = r.client_order_id
        self._orphan_trade(o, now)

    def _orphan_of(self, r: ExecReport) -> Optional[_Orphan]:
        hedged = self.broker.account_type != "NETTED"   # NETTED: one position id per symbol, shared
        for o in self._orphans:
            if r.client_order_id and r.client_order_id == o.exit_coid:
                return o
            if r.order_id is not None and r.order_id == o.exit_order_id:
                return o
            if hedged and r.position_id is not None and r.position_id == o.position_id:
                return o
        return None

    def _tracked_pid(self, pid: Optional[int]) -> bool:
        return pid is not None and (
            any(s.position_id == pid and s.state is not State.IDLE for s in self._syms.values())
            or any(o.position_id == pid for o in self._orphans))

    def _orphan_from_position(self, p: BrokerPosition, now: int, kind: str, why: str) -> None:
        """Close an own broker position the state machine does not track (risk event `kind`)."""
        self.journal.record_risk_event(kind, f"{why}: position {p.position_id} {p.side.name} {p.volume} "
                                       f"@ {p.price} label={p.label}", p.symbol_id, now)
        log.warning("%s: %s position %s on %s: closing", kind, why, p.position_id, p.symbol_id)
        self._start_orphan(_Orphan(p.symbol_id, p.position_id, p.side, p.volume, "untracked", entry_price=p.price,
                                   entry_ms=p.open_ms or now, entry_coid=f"untracked-{p.position_id}",
                                   volume_known=True), now)

    def _start_orphan(self, o: _Orphan, now: int) -> None:
        self._orphans.append(o)
        self._close_orphan(o, now)

    def _close_orphan(self, o: _Orphan, now: int) -> None:
        if o not in self._orphans:
            return
        vol = o.volume - o.closed
        if vol <= 0:
            return self._orphan_done(o, now)
        st = self._syms.get(o.symbol_id)
        spec = st.spec if st is not None else None
        netted = self.broker.account_type == "NETTED"
        opp = None if o.side is None else (Side.SELL if o.side is Side.BUY else Side.BUY)
        if (netted and (spec is None or opp is None)) or (not netted and o.position_id is None):
            self.journal.record_risk_event("orphan_unclosable", f"position {o.position_id}: "
                                           f"{'no spec/side for a netted close' if netted else 'no positionId'}",
                                           o.symbol_id, now)
            o.attempts = ORPHAN_MAX_ATTEMPTS          # the sweep retries
            return
        try:
            o.exit_coid = self._next_exit_coid(st or _Sym(o.symbol_id), now, leg="O")
        except RefusedError as e:
            self.journal.record_risk_event("orphan_unclosable", str(e), o.symbol_id, now)
            return
        o.exit_order_id, o.attempts, o.sent_ms = None, o.attempts + 1, self.clock.now_ms()
        self.journal.record_order(o.exit_coid, ts_ms=now, symbol_id=o.symbol_id, side=opp, volume=vol, kind="EXIT",
                                  order_type="MARKET" if netted else "CLOSE", signal_id=o.signal_id or None,
                                  label=self._label, position_id=o.position_id, status="SENT", send_ms=o.sent_ms)
        log.warning("closing orphan position %s sym=%s vol=%s reason=%s attempt %d (%s)", o.position_id,
                    o.symbol_id, vol, o.reason, o.attempts, o.exit_coid)
        if not netted:      # a position close is idempotent: resend if no fill; never for a netted opposite order
            self._orphan_retry(o, 2 * ORPHAN_RETRY_S)
        if netted:
            coid = o.exit_coid
            self._send_raw(lambda: self.broker.place_entry(spec, opp, vol, ExecMode.TAKER, None, None, None, coid,
                                                           self._label, f"{self._label} close {o.reason}"),
                           o.symbol_id)
        else:
            self._send_raw(lambda: self.broker.close(o.position_id, vol), o.symbol_id)

    def _orphan_retry(self, o: _Orphan, delay_s: float) -> None:
        if o.timer is not None and o.timer.active():
            o.timer.cancel()
        o.timer = self.clock.call_later(delay_s, self._orphan_timer, o)

    def _orphan_timer(self, o: _Orphan) -> None:
        o.timer = None
        if o not in self._orphans:
            return
        now = self.clock.now_ms()
        if o.attempts >= ORPHAN_MAX_ATTEMPTS:
            self.journal.record_risk_event("orphan_close_failing", f"position {o.position_id}: {o.attempts} "
                                           f"attempts, the sweep retries", o.symbol_id, now)
            return
        self._close_orphan(o, now)

    def _on_orphan_report(self, o: _Orphan, r: ExecReport, now: int) -> None:
        et = r.execution_type
        about_exit = r.client_order_id == o.exit_coid if r.client_order_id else True
        if et in FILL_TYPES and r.filled_volume > 0:
            vol = r.filled_volume
            recv = self.clock.now_ms()
            if r.gross_profit is None:               # more opening volume of the orphan (an entry's next fill)
                self.journal.record_fill(ts_ms=now, symbol_id=o.symbol_id, client_order_id=r.client_order_id,
                                         order_id=r.order_id, position_id=r.position_id, deal=et, side=r.side,
                                         price=r.price, volume=vol, commission=r.commission, money_digits=r.money_digits,
                                         recv_ms=recv, broker_ts_ms=r.ts_ms or None, deal_id=r.deal_id)
                if o.entry_price is None:
                    o.entry_price = r.price
                o.entry_comm += r.commission or 0
                if not o.volume_known:
                    o.volume += vol
                    self.journal.record_risk_event("late_fill", f"{et} {r.client_order_id} vol={vol} added to "
                                                   f"orphan position {o.position_id}", o.symbol_id, now)
                return
            o.closed += vol
            o.exit_value += (r.price or 0.0) * vol
            o.gross = (o.gross or 0) + r.gross_profit
            o.comm += r.commission or 0
            o.swap += r.swap or 0
            o.md = r.money_digits or o.md
            if r.close_entry_price and o.entry_price is None:
                o.entry_price = r.close_entry_price
            self.journal.record_fill(ts_ms=now, symbol_id=o.symbol_id, client_order_id=o.exit_coid,
                                     order_id=r.order_id, position_id=r.position_id, deal=et, side=r.side,
                                     price=r.price, volume=vol, commission=r.commission, gross=r.gross_profit,
                                     swap=r.swap, money_digits=r.money_digits, recv_ms=recv,
                                     broker_ts_ms=r.ts_ms or None, deal_id=r.deal_id, deal_volume=r.deal_volume)
            if o.exit_coid and about_exit:
                self.journal.update_order(o.exit_coid, status=et, **({"order_id": r.order_id} if r.order_id else {}))
            if o.closed >= o.volume:
                self._orphan_done(o, now)
            elif et == "ORDER_FILLED":
                self._close_orphan(o, now)           # volume grew meanwhile: close the rest
            return
        if not about_exit:
            return                                   # e.g. the orphan entry's own (late) ORDER_ACCEPTED
        if et == "ORDER_ACCEPTED":
            if r.order_id and o.exit_order_id is None:
                o.exit_order_id = r.order_id
            if o.exit_coid:
                self.journal.update_order(o.exit_coid, status=et, **({"order_id": r.order_id} if r.order_id else {}))
        elif et in ("ORDER_REJECTED", "ORDER_CANCELLED", "ORDER_EXPIRED"):
            self._orphan_failed(o, f"{et} {r.error_code or ''}", r, now)

    def _orphan_failed(self, o: _Orphan, why: str, r: ExecReport, now: int) -> None:
        self.journal.record_risk_event("orphan_close_failed", f"position {o.position_id}: {why}", o.symbol_id, now,
                                       error_code=r.error_code, error_desc=r.error_desc,
                                       client_order_id=o.exit_coid, order_id=r.order_id)
        if o.exit_coid:
            self.journal.update_order(o.exit_coid, status=r.execution_type,
                                      **self._order_error(o.exit_coid, r))
        self._orphan_retry(o, ORPHAN_RETRY_S)

    def _orphan_done(self, o: _Orphan, now: int) -> None:
        if o.timer is not None and o.timer.active():
            o.timer.cancel()
        if o in self._orphans:
            self._orphans.remove(o)
        self._orphan_trade(o, now)

    def _orphan_trade(self, o: _Orphan, now: int) -> None:
        entry = o.entry_price
        exit_p = o.exit_value / o.closed if o.closed and o.exit_value else None
        sign = o.side.value if o.side is not None else None
        pnl_price = sign * (exit_p - entry) / entry * 1e4 if sign and entry and exit_p else None
        md = o.md if o.md is not None else getattr(self.broker, "money_digits", 2)
        scale = 10 ** md
        net = (o.gross + o.entry_comm + o.comm + o.swap) / scale if o.gross is not None else None
        self.journal.record_trade(
            symbol_id=o.symbol_id, side=o.side, volume=o.closed or o.volume, signal_id=o.signal_id or None,
            client_order_id=o.entry_coid or f"untracked-{o.position_id}", position_id=o.position_id,
            entry_ms=o.entry_ms or None, exit_ms=now, entry_price=entry, exit_price=exit_p, reason=o.reason,
            pnl_bps_price=pnl_price, pnl_net=net, gross=None if o.gross is None else o.gross / scale,
            commission=(o.entry_comm + o.comm) / scale, swap=o.swap / scale, money_digits=md,
            exit_client_order_id=o.exit_coid)
        log.warning("orphan position %s sym=%s closed: reason=%s pnl_net=%s", o.position_id, o.symbol_id,
                    o.reason, net)

    # ----- periodic safety net ---------------------------------------------------------------------
    def sweep(self) -> defer.Deferred:
        """One broker reconcile: close own positions and cancel own opening orders the bot does not track;
        resend stuck orphan closes; settle tracked positions the broker no longer has. Symbols in a
        transitional state, or whose state moved while the request was out, are skipped. Cheap: one
        ProtoOAReconcileReq."""
        if self._sweeping:
            return defer.succeed(None)
        self._sweeping = True
        snap = {sid: (st.state, st.gen) for sid, st in self._syms.items()}
        d = defer.maybeDeferred(self.broker.reconcile)
        d.addCallback(lambda res: self._swept(snap, *res))
        d.addErrback(lambda f: self.journal.record_risk_event("sweep_failed", str(f.value)))

        def done(res):
            self._sweeping = False
            return res
        d.addBoth(done)
        return d

    def _settled(self, snap: dict, sid: int) -> bool:
        st = self._syms.get(sid)
        if st is None:
            return sid not in snap
        return snap.get(sid) == (st.state, st.gen) and st.state in (State.IDLE, State.OPEN)

    def _swept(self, snap: dict, positions: list, orders: list) -> None:
        now = self.clock.now_ms()
        hedged = self.broker.account_type != "NETTED"
        live = {p.position_id for p in positions}
        for p in positions:
            if not self._owns(p.label):
                continue
            o = next((o for o in self._orphans if hedged and o.position_id == p.position_id), None)
            if o is not None:
                if now - o.sent_ms > 6 * ORPHAN_RETRY_S * 1000:
                    o.attempts = 0
                    self.journal.record_risk_event("orphan_close_retry", f"position {p.position_id} still open",
                                                   p.symbol_id, now)
                    self._close_orphan(o, now)
                continue
            if self._tracked_pid(p.position_id) or not self._settled(snap, p.symbol_id):
                continue
            if p.open_ms and now - p.open_ms < SWEEP_MIN_AGE_S * 1000:
                continue                            # its fill event may still be on the way
            if not hedged and any(s.state is not State.IDLE for s in self._syms.values()
                                  if s.symbol_id == p.symbol_id):
                continue                            # NETTED: the tracked position is this position
            self._orphan_from_position(p, now, "untracked_position", "sweep")
        if hedged:
            for st in list(self._syms.values()):
                if st.state is State.OPEN and st.position_id is not None and st.position_id not in live \
                        and self._settled(snap, st.symbol_id):
                    self.journal.record_risk_event("position_vanished", f"position {st.position_id} not at the "
                                                   f"broker (closed, report lost)", st.symbol_id, now,
                                                   client_order_id=st.coid)
                    st.exit_reason = st.exit_reason or self.server_close_reason
                    st.closed, st.exit_value, st.exit_ms = st.filled, 0.0, now    # exit price unknown
                    self._finalize(st, now)
            for o in list(self._orphans):
                if o.position_id is not None and o.position_id not in live and now - o.sent_ms > 6 * ORPHAN_RETRY_S * 1000:
                    self.journal.record_risk_event("position_vanished", f"orphan position {o.position_id} not at "
                                                   f"the broker (closed, report lost)", o.symbol_id, now)
                    self._orphan_done(o, now)
        for o in orders:
            if not self._owns(o.label) or o.order_type == PROTECTIVE or o.position_id:
                continue                            # protective / closing orders belong to their position
            if any(o.client_order_id in (s.coid, s.exit_coid) or o.order_id in (s.order_id, s.exit_order_id)
                   for s in self._syms.values() if s.state is not State.IDLE):
                continue
            if any(o.client_order_id == x.exit_coid or o.order_id == x.exit_order_id for x in self._orphans):
                continue
            if not self._settled(snap, o.symbol_id):
                continue
            self.journal.record_risk_event("untracked_order", f"sweep: order {o.order_id} {o.client_order_id} "
                                           f"{o.order_type} {o.side.name} {o.volume}: cancel", o.symbol_id, now,
                                           client_order_id=o.client_order_id, order_id=o.order_id)
            self._send_raw(lambda o=o: self.broker.cancel(o.order_id), o.symbol_id)

    # ----- reconcile ------------------------------------------------------------------------------
    def _reconcile(self, st: _Sym) -> None:
        d = defer.maybeDeferred(self.broker.reconcile)
        d.addCallbacks(lambda res: self._reconciled(st, *res), lambda f: self._reconcile_failed(st, f))

    def _reconcile_failed(self, st: _Sym, failure) -> None:
        self.journal.record_risk_event("reconcile_failed", str(failure.value), st.symbol_id)
        if st.state is State.RECONCILING:
            self._arm(st, "reply", REPLY_TIMEOUT_S, lambda s: self._reconcile(s))

    def _reconciled(self, st: _Sym, positions: list, orders: list) -> None:
        if st.state is not State.RECONCILING:
            return
        now = self.clock.now_ms()
        prev, st.prev_state = st.prev_state, None
        mine = [p for p in positions if self._owns(p.label) and p.symbol_id == st.symbol_id
                and not any(o.position_id == p.position_id for o in self._orphans)]
        if prev is State.EXIT_PENDING:
            p = next((p for p in mine if st.position_id in (None, p.position_id)), None)
            self._close_extras(st, mine, p, now)
            if p is not None:
                st.filled = st.closed + p.volume
                self._exit_failed(st, "not closed per reconcile", now)
            else:
                self.journal.record_risk_event("exit_unconfirmed", "position gone, fill report lost",
                                               st.symbol_id, now)
                if st.closed == 0:
                    st.closed, st.exit_value = st.filled, 0.0   # exit price unknown
                st.exit_ms = now
                self._finalize(st, now)
            return
        o = next((o for o in orders if o.client_order_id == st.coid), None)
        if o is not None:
            st.order_id = o.order_id
            if prev is State.CANCEL_PENDING:
                self._set(st, State.CANCEL_PENDING, "reconciled: order still resting, re-cancel", now)
                self._arm(st, "reply", REPLY_TIMEOUT_S, self._reply_timeout, State.CANCEL_PENDING)
                self._send(st, State.CANCEL_PENDING, lambda: self.broker.cancel(o.order_id))
            else:
                self._set(st, State.WORKING, "reconciled: found by clientOrderId", now)
                if st.exec_mode is ExecMode.MAKER and st.expiry_ms:
                    self._arm(st, "expiry", (st.expiry_ms - now) / 1000 + REPLY_TIMEOUT_S, self._expiry_timer)
                if st.want_exit:
                    self._request_exit(st, st.want_exit, now)
            return
        p = self._pick_position(st, mine)
        self._close_extras(st, mine, p, now)
        if p is not None:
            st.position_id = p.position_id
            st.entry_value, st.filled = p.price * p.volume, p.volume
            st.fill_mid = _mid(self._quotes.get(st.symbol_id))
            self._go_open(st, now)
        elif st.filled > 0:
            self._go_open(st, now)
        else:
            self.journal.record_risk_event("order_lost", st.coid or "", st.symbol_id, now)
            self._entry_dead(st, "reconciled: order not found, not resending", now)

    @staticmethod
    def _pick_position(st: _Sym, mine: list) -> Optional[BrokerPosition]:
        """The position the entry produced: its positionId when known, else the newest on the entry's side."""
        if st.position_id is not None:
            return next((p for p in mine if p.position_id == st.position_id), None)
        same = [p for p in mine if st.side is None or p.side is st.side] or mine
        return max(same, key=lambda p: p.open_ms or 0) if same else None

    def _close_extras(self, st: _Sym, mine: list, keep: Optional[BrokerPosition], now: int) -> None:
        """Every other own position on the symbol is untracked (e.g. an earlier late fill): close it."""
        if self.broker.account_type == "NETTED":
            return                                   # one position per symbol
        for p in mine:
            if keep is not None and p.position_id == keep.position_id:
                continue
            if self._tracked_pid(p.position_id):
                continue
            self._orphan_from_position(p, now, "untracked_position", f"reconcile of {st.coid}: extra own position")

    def _on_error(self, r: ExecReport, now: int) -> None:
        """OrderErrorEvent has orderId/positionId only; attribute it, else reconcile the candidates."""
        st = None
        for s in self._syms.values():
            if (r.order_id is not None and r.order_id in (s.order_id, s.exit_order_id)) or \
                    (r.position_id is not None and r.position_id == s.position_id):
                st = s
                break
        if st is None:
            o = next((o for o in self._orphans if (r.order_id is not None and r.order_id == o.exit_order_id) or
                      (r.position_id is not None and r.position_id == o.position_id)), None)
            if o is not None:
                return self._orphan_failed(o, f"order_error {r.error_code}", r, now)
        cands = [st] if st else [s for s in self._syms.values() if
                                 (s.state is State.PENDING_NEW and s.order_id is None) or
                                 (s.state is State.EXIT_PENDING and s.exit_order_id is None) or
                                 s.state is State.CANCEL_PENDING]
        ecoid = None
        if len(cands) == 1:
            ecoid = cands[0].exit_coid if cands[0].state is State.EXIT_PENDING else cands[0].coid
        self.journal.record_risk_event("order_reject", f"order_error {r.error_code}", cands[0].symbol_id
                                       if len(cands) == 1 else None, now, error_code=r.error_code,
                                       error_desc=r.error_desc, client_order_id=ecoid, order_id=r.order_id)
        if ecoid and r.error_code:
            self.journal.update_order(ecoid, error_code=r.error_code, error_desc=r.error_desc)
        if not cands:
            return
        if len(cands) > 1:
            for s in cands:
                s.prev_state = s.state
                self._set(s, State.RECONCILING, "ambiguous order error", now)
                self._reconcile(s)
            return
        s = cands[0]
        self._cancel_timer(s, "reply")
        if s.state is State.PENDING_NEW:
            self._entry_dead(s, f"order error {r.error_code}", now)
        elif s.state is State.EXIT_PENDING:
            self._exit_failed(s, f"order error {r.error_code}", now)
        elif s.state is State.CANCEL_PENDING:
            self._cancel_rejected(s, now)
        elif s.state in (State.WORKING, State.PARTIAL):
            self._note(s, now, f"order error {r.error_code}")

    # ----- startup --------------------------------------------------------------------------------
    def _startup_apply(self, res, specs: dict) -> None:
        positions, orders = res
        now = self.clock.now_ms()
        self.foreign = ([p for p in positions if not self._owns(p.label)],
                        [o for o in orders if not self._owns(o.label)])
        for o in orders:
            if o.order_type == PROTECTIVE:
                continue                             # an adopted position's broker stop: keep it
            if self._owns(o.label):
                self.journal.record_risk_event("startup_cancel_order", f"{o.client_order_id} {o.order_id}",
                                               o.symbol_id, now)
                self._send_raw(lambda o=o: self.broker.cancel(o.order_id), o.symbol_id)
        for p in positions:
            if not self._owns(p.label) or any(o.position_id == p.position_id for o in self._orphans):
                continue                             # not ours / an orphan whose close is already in flight
            st = self._sym(p.symbol_id, specs.get(p.symbol_id))
            if st.state is not State.IDLE:
                if self._tracked_pid(p.position_id):
                    continue
                # a second own position on the symbol: closed as an orphan (trade row, reason "untracked")
                self._orphan_from_position(p, now, "startup_extra_position", "startup: more than one own position")
                continue
            opened = p.open_ms or now
            st.side, st.filled, st.requested, st.closed = p.side, p.volume, p.volume, 0
            st.entry_value, st.entry_comm = p.price * p.volume, 0
            st.position_id, st.entry_ms = p.position_id, opened
            st.coid = f"adopted-{p.position_id}"
            st.signal_id, st.signal_mid, st.fill_mid = "adopted", None, None
            slot_len = self.tf.slot_s
            detail = ""
            if self.hold_bars == 1:
                st.exit_at_ms = (opened // 1000 // slot_len * slot_len + slot_len + self.settings.grace_s) * 1000
            else:
                # the journalled scheduled exit (entry + rollovers); unknown: hold_bars slots after the open slot
                rec = self.journal.position_exit(p.position_id)
                if rec is not None:
                    st.exit_at_ms, st.signal_id = rec["exit_at_ms"], rec["signal_id"] or "adopted"
                    detail = f", exit_at {st.exit_at_ms} from the journal"
                else:
                    st.exit_at_ms = (opened // 1000 // slot_len * slot_len + self.hold_bars * slot_len
                                     + self.settings.grace_s) * 1000
                    detail = f", exit_at {st.exit_at_ms} (open + {self.hold_bars} bars: not in the journal)"
                    self._save_exit(st, now)
            st.exit_attempts = 0
            self._set(st, State.OPEN, f"adopted position {p.position_id}{detail}", now)
            if now >= st.exit_at_ms:
                if st.spec is None and self.broker.account_type == "NETTED":
                    self.journal.record_risk_event("startup_no_spec", "cannot close netted without spec",
                                                   p.symbol_id, now)
                    self._arm_exit_timer(st, 5)
                else:
                    self._request_exit(st, "time", now)
            else:
                self._arm_exit_timer(st, (st.exit_at_ms + EXIT_BACKSTOP_S * 1000 - now) / 1000)

    def _send_raw(self, call: Callable[[], defer.Deferred], symbol_id: int) -> None:
        try:
            d = call()
        except Exception as e:                        # noqa: BLE001
            self.journal.record_risk_event("send_failed", f"{type(e).__name__}: {e}", symbol_id)
            return
        if isinstance(d, defer.Deferred):
            d.addErrback(lambda f: self.journal.record_risk_event("send_failed", str(f.value), symbol_id))

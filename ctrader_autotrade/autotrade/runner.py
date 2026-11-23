"""The runnable bot: wires session, warm-up, bars/features, strategy, risk and execution.

Lifecycle (DESIGN.md sections 3-5):

1. `Bot.start()` starts the session. Every (re)connect handshake ends in `_on_ready`.
2. First `_on_ready`: journal run record, broker (SimBroker in DRY_RUN, DemoBroker in DEMO and only
   when the session is a verified demo), startup reconcile (DEMO), warm-up, bars and features
   rebuilt for the last HISTORY_SLOTS slots, then subscribe. Warm-up with [data] source = "kql"
   (default): one KQL query for the whole history, exact buckets; with "ctrader": stored buckets
   plus tick gap fill (approximate). Later `_on_ready` calls (reconnects) gap-fill ticks (ctrader
   only) and, when the order manager is idle, reconcile again.
3. Live: spots feed the order manager, the sim broker and the stamper; with "ctrader" depth events
   feed the bucketiser too (with "kql" depth is not subscribed).
4. Slot timer at every slot boundary (5 or 1 minute: the instance timeframe, autotrade/timeframe.py) + grace (grace_s; data.grace_s with "kql", after which the
   slot's buckets are fetched from KQL with retries and the data gate is evaluated, see
   `_kql_slot`): close the bar, append features, decide, check risk, hand the intent to the order
   manager and journal one signal row (with the taker and maker-sim shadows, in both modes). A 5 s
   risk tick handles KILL, session close and long disconnects between slots.
5. Shutdown (SIGTERM/SIGINT, KILL file, SAFE, refusal, --hours): stop entries, cancel own resting
   orders, flatten, flush, record the end of the run, fire `Bot.done` with the exit code
   (0 ok, 2 refused, 3 SAFE, 4 transient broker errors beyond the give-up cap).

Pull sources (the "kql" path above): "kql" (agg_dom), "questdb" (local QuestDB ct_depth, the same buckets),
"auto" (ct_depth, with KQL for the warm-up before QuestDB's horizon and per-stream fallback; qdb_source.py) and
"questdb_binance". [data] shadow = "questdb" (with "kql") also reads ct_depth after each slot's decisions and
journals the bucket parity (journal table data_parity); it never changes a decision.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from twisted.internet import defer
from twisted.internet.defer import inlineCallbacks

from ctrader_open_api.messages import OpenApiMessages_pb2 as oa

from . import roles as _roles
from . import timeframe as _tf
from .bars import BarBuilder, Bucketiser, replay_bars, retain_ms
from .book import Stamper
from .execution import DemoBroker, OrderManager, RefusedError, normalise_volume
from .features import FeatureEngine
from .journal import Journal
from . import killswitch
from .config import CT_QDB_SOURCES, PULL_SOURCES
from .kql_source import KqlFetch, KqlSource, stream_state, window_gaps
from .qdb_binance_source import QdbBinanceSource
from .signal_source import SignalSource
from . import qdb_source
from .qdb_source import AutoSource, QdbSource
from .resetday import day_start_ms, next_reset_ms
from .risk import RiskManager, SessionCalendar
from .session import Session
from .simbroker import SimBroker
from .strategy import decide, signal_id, signal_side, taker_shadow
from .types import (Bucket, DepthRow, ExecMode, Intent, IntentKind, Quote, RiskContext, RunMode,
                    Side)
from .venue_spread import VenueSpread
from .warmup import warmup

log = logging.getLogger(__name__)
NAN = float("nan")

PRICE_SCALE = 100_000
# Slot-derived values come from the instance timeframe (self.tf): slot_ms, history_bars (150 at 5m,
# 120 at 1m: FeatureEngine window), repair_slots (one z-window: 48 / 60), persist = 3 slots.
SLOT_MS = _tf.TF_5M.slot_ms             # 5-minute defaults, kept for importers
HISTORY_SLOTS = _tf.TF_5M.history_bars
RISK_TICK_S = 5
SHUTDOWN_WAIT_S = 25           # systemd TimeoutStopSec is 45
KEEP_BUCKETS_MS = 2 * 86_400_000
EXIT_OK, EXIT_REFUSED, EXIT_SAFE, EXIT_TRANSIENT = 0, 2, 3, 4   # 4: broker unreachable too long, restart me
PARITY_MARKER = "PARITY_OK"    # state/PARITY_OK: the approximate-bar gate (DESIGN 4) was reviewed
_PERSIST = object()


@dataclass
class _Shadow:
    """Signal shadows for one symbol, resolved one bar later."""
    signal_id: str
    side: Side
    q0: Quote
    limit: int
    deadline_ms: int
    maker: Optional[str] = None      # None while open, then "fill" | "no_fill"
    fill_price: Optional[float] = None


def _utc(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def _finite(x) -> bool:
    return x is not None and not math.isnan(x) and not math.isinf(x)


def _jnum(x):
    """A float for the journal: NaN / inf / None -> None."""
    return float(x) if _finite(x) else None


def _jclean(o):
    """roles payload for JSON: non-finite floats -> null."""
    if isinstance(o, dict):
        return dict((k, _jclean(v)) for k, v in o.items())
    if isinstance(o, float):
        return _jnum(o)
    return o


def _f(x) -> float:
    return x if _finite(x) else NAN


def _fmt(x) -> str:
    return "nan" if not _finite(x) else f"{x:.4g}"


class AccountGuardError(RefusedError):
    """This instance must not trade on this account (NETTED account shared with another bot)."""


class Bot:
    def __init__(self, settings, mode: RunMode, exec_mode: ExecMode, clock, transport,
                 journal: Optional[Journal] = None, hours: Optional[float] = None,
                 history_slots: Optional[int] = None, engine: Optional[FeatureEngine] = None,
                 kql=None, shadow=None):
        self.settings = dataclasses.replace(settings, exec=exec_mode.value)
        self.tf = tf = _tf.of(self.settings)
        # strategy roles (roles.py): without role keys exactly the pre-roles bot; the history covers the longest
        # window the configured signals read (roles.history_bars, = tf.history_bars without roles)
        self.roles = _roles.of(self.settings)
        self.slot_ms = tf.slot_ms
        self.repair_slots = tf.repair_slots
        if history_slots is None:
            history_slots = self.roles.history_bars(tf)
        self.mode, self.exec_mode = mode, exec_mode
        self.clock = clock
        self.hours = hours
        self.history_slots = history_slots
        self.journal = journal or Journal.from_settings(self.settings)
        self.journal.use_daily_reset(self.settings)
        if not self.roles.legacy:
            self.journal.enable_roles()
        self.session = Session(self.settings, transport, clock)
        self.risk = RiskManager(self.settings)
        self.engine = engine or FeatureEngine(tf=tf, roles=self.roles)
        if self.engine.tf is not tf:
            raise ValueError(f"FeatureEngine timeframe {self.engine.tf.key} != instance {tf.key}")
        self.stamper = Stamper()
        # pull mode: finished 10 s buckets are fetched at each slot close ("kql": Fabric KQL agg_dom;
        # "questdb_binance": a Binance symbol from local QuestDB, qdb_binance_source.py). The attribute keeps its
        # historical name; data_tag prefixes the gates and error events ("kql_stale" / "qdb_stale", ...).
        # "questdb" / "auto": the cTrader buckets from local QuestDB ct_depth (qdb_source.py; auto falls back to KQL).
        self.kql_mode = self.settings.data_source in PULL_SOURCES
        self.bn_mode = self.settings.has_binance_signal()     # any symbol with a Binance signal (not exec venue)
        self.bn_sids: set = set()                 # their symbolIds (set when the symbols are resolved)
        self.ct_qdb_mode = self.settings.data_source in CT_QDB_SOURCES
        self.data_tag = "qdb" if self.bn_mode or self.ct_qdb_mode else "kql"
        self.kql = kql
        # [data] shadow = "questdb": each slot also reads the QuestDB buckets and journals the parity (data_parity)
        self.shadow = shadow
        self._used: dict[int, str] = {}           # auto: store that served each stream last ("qdb" / "kql")
        self._why: dict[int, str] = {}            # auto: last fallback reason per stream (logged on change)
        # bn_mode: the signal venue (Binance) is not the execution venue (cTrader); the spread guard uses the
        # cTrader quotes' own spread history (venue_spread.py), never the bars' spread
        self.venue_spread = VenueSpread(tf.slot_ms, tf.zwindow) if self.bn_mode else None
        # kql: keep enough buckets to rebuild repair_slots bars once stale data has caught up
        self.bucketiser = Bucketiser(retain_ms(tf) + self.repair_slots * self.slot_ms if self.kql_mode
                                     else retain_ms(tf))
        self.builder = BarBuilder(self.bucketiser, tf=tf)
        self._kql_warmed = False       # the history fetch succeeded
        self._kql_to: Optional[int] = None    # end of the last successful fetch
        self._warm_wm: dict[int, Optional[int]] = {}
        self._good_until: dict[int, int] = {}  # last slot_end whose bar was built from complete data
        self._gate: dict[int, str] = {}         # last data gate per symbol ("ok" or a reason)
        self._slot_lock = defer.DeferredLock()
        self._first_slot_ms: Optional[int] = None   # first slot closed by this run
        self.om: Optional[OrderManager] = None
        self.broker = None
        self.specs: dict = {}
        self.calendars: dict[int, SessionCalendar] = {}
        self.last_quote: dict[int, Quote] = {}
        self.last_data_ms: dict[int, int] = {}
        self._bid: dict[int, int] = {}
        self._ask: dict[int, int] = {}
        self._vol: dict[int, list] = {}
        self._warm_buckets: dict[int, list] = {}   # first warm-up only: all buckets, for the replay
        self._warm_start_ms = 0
        self._shadows: dict[int, _Shadow] = {}
        self.exit_code = EXIT_OK
        self.done: defer.Deferred = defer.Deferred()
        self.initialised = False     # first on_ready finished
        self.trading_ready = False   # connected, reconciled, subscribed
        self._run_started = False
        self._stopping = False
        self._finished = False
        self._waiters: list = []
        self._calls: dict = {}
        self._last_slot_ms = 0
        self._down_since: Optional[int] = None
        self._pending_outage_s: Optional[float] = None
        self._ready_ms: Optional[int] = None
        self._balance: Optional[float] = None
        self._balance_pnl_ref = 0.0
        self._kill_busy = False          # a kill-switch check (maybe a server request) is in flight
        self._kill_profit_done = False   # profit_target already acted on (pause) while it stays reached
        self._kill_daily_day: Optional[int] = None   # day start for which daily_max_loss already fired
        self._unreal_warned = False      # quote asset != deposit asset warning, once
        self._unreal_err = False         # server unrealised request failed, warning once per streak

        s = self.session
        s.subscribe_depth = not self.kql_mode
        s.on_ready = self._on_ready
        s.on_spot = self._on_spot
        s.on_depth = self._on_depth
        s.on_execution = self._on_execution
        s.on_order_error = self._on_order_error
        s.on_disconnected = self._on_disconnected
        s.on_refused = self._on_refused
        s.on_safe = self._on_safe
        s.on_transient = self._on_transient
        s.on_giveup = self._on_giveup

    # ---- lifecycle ----

    def start(self) -> defer.Deferred:
        """Start connecting; the returned Deferred fires with the exit code when the bot has stopped."""
        if self.hours:
            self._calls["hours"] = self.clock.call_later(self.hours * 3600, self.shutdown, "hours")
        self.session.start()
        return self.done

    def shutdown(self, reason: str, code: Optional[int] = None, flatten: Optional[bool] = None,
                 orders: bool = True) -> defer.Deferred:
        """Stop new entries, cancel resting orders, flatten, flush. Idempotent; the Deferred fires
        with the exit code when the bot is finished."""
        d: defer.Deferred = defer.Deferred()
        if self._finished:
            d.callback(self.exit_code)
            return d
        self._waiters.append(d)
        if self._stopping:
            return d
        self._stopping = True
        self.trading_ready = False
        if code is not None:
            self.exit_code = code
        log.info("shutdown: %s", reason)
        self._ensure_run(None)
        self.journal.log("shutdown", reason=reason, exit_code=self.exit_code)
        for k in ("slot", "risk", "hours", "kill", "sweep"):
            c = self._calls.pop(k, None)
            if c is not None and c.active():
                c.cancel()
        do_flatten = False
        if self.om is not None and orders:
            do_flatten = (self.settings.close_on_shutdown or self.mode is RunMode.DRY_RUN
                          if flatten is None else flatten)
            try:
                if do_flatten:
                    self.om.flatten_all(reason if reason in ("kill",) else "shutdown")
                else:
                    self.om.cancel_working("shutdown")
            except Exception:
                log.exception("flatten at shutdown failed")
        self._wait_settled(self.clock.now_ms() + SHUTDOWN_WAIT_S * 1000, do_flatten)
        return d

    def shutdown_on_signal(self) -> defer.Deferred:
        """SIGTERM/SIGINT: the default shutdown, or the operator's stop mode from state/STOP_MODE (control.py:
        leave = send nothing, cancel = cancel own resting orders only, close = flatten)."""
        from . import control
        mode = control.take_stop_mode(self.settings.state_path())
        reason, kw = control.shutdown_args(mode)
        if mode is not None:
            log.info("stop mode %s requested by the operator", mode)
        return self.shutdown(reason, **kw)

    def _settled(self, flatten: bool) -> bool:
        if self.om is None:
            return True
        if flatten:
            return self.om.open_count() == 0 and not self.om.orphans()
        from .execution import State
        return not any(self.om.state_of(sid) in (State.PENDING_NEW, State.WORKING, State.CANCEL_PENDING)
                       for sid in self.specs)

    def _wait_settled(self, deadline_ms: int, flatten: bool) -> None:
        if self._settled(flatten) or self.clock.now_ms() >= deadline_ms:
            if not self._settled(flatten):
                self.journal.record_risk_event("shutdown_unsettled", "positions/orders not confirmed closed")
            return self._finish()
        self._calls["settle"] = self.clock.call_later(0.5, self._wait_settled, deadline_ms, flatten)

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            self._persist_buckets(back_ms=None)
            self.journal.end_run()
            self.journal.close()
        except Exception:
            log.exception("journal flush failed")
        self.session.stop()
        for d in self._waiters:
            if not d.called:
                d.callback(self.exit_code)
        self._waiters.clear()
        if not self.done.called:
            self.done.callback(self.exit_code)

    # ---- session callbacks ----

    def _ensure_run(self, is_live: Optional[bool]) -> None:
        if self._run_started:
            return
        self._run_started = True
        info = self.session.trader_info
        broker = f"{self.broker.name if self.broker else 'none'}/{info.get('broker_name') or '?'}"
        self.journal.start_run(self.mode, self.settings, account_id=self.session.account_id,
                               is_live=is_live, broker=broker)

    def _on_refused(self, reason: str) -> None:
        self._ensure_run(True if "LIVE" in reason else None)
        self.journal.record_risk_event("refused", reason)
        log.error("refused: %s", reason)
        self.shutdown("refused", code=EXIT_REFUSED, flatten=False, orders=False)

    def _on_safe(self, reason: str) -> None:
        self._ensure_run(None)
        self.journal.record_risk_event("safe", reason)
        # trading messages are refused in SAFE mode: nothing can be cancelled or closed from here
        self.shutdown("safe", code=EXIT_SAFE, flatten=False, orders=False)

    def _on_transient(self, code: str, detail: str, delay_s: float) -> None:
        """Retryable broker error during connect/auth: journal it, the session reconnects by itself."""
        self.trading_ready = False
        self._ensure_run(None)
        if self._down_since is None:
            self._down_since = self.clock.now_ms()
        self.journal.record_risk_event("broker_transient", f"{code}: {detail}; retry in {delay_s:.0f}s")

    def _on_giveup(self, reason: str) -> None:
        # nothing is flattened (no connection): positions keep their broker-side stops; a non-2 exit
        # makes systemd restart the bot, which reconciles and adopts them
        self._ensure_run(None)
        self.journal.record_risk_event("broker_transient_giveup", reason)
        self.shutdown("transient_giveup", code=EXIT_TRANSIENT, flatten=False, orders=False)

    def _on_disconnected(self, reason: str) -> None:
        self.trading_ready = False
        if self._down_since is None:
            self._down_since = self.clock.now_ms()
        for sid in self.specs:          # the resubscribe brings a fresh snapshot: drop stale quote ids
            book = self.stamper.book(sid)
            if book is not None:
                book.clear()
        self._bid.clear()
        self._ask.clear()
        if self._run_started and not self._stopping:
            self.journal.record_risk_event("disconnected", reason)

    @inlineCallbacks
    def _on_ready(self, specs, trader_info):
        if self._stopping:
            return
        now = self.clock.now_ms()
        self.specs = dict(specs)
        sig = self.settings.signal or {}
        self.bn_sids = {sid for sid, sp in self.specs.items()
                        if (sig[sp.name]["venue"] == "binance" if sp.name in sig else self.bn_mode)}
        self._ready_ms = now
        if self._down_since is not None:
            self._pending_outage_s = (now - self._down_since) / 1000
            self.journal.record_risk_event("reconnected", f"outage {self._pending_outage_s:.1f}s")
            self._down_since = None
        first = not self.initialised
        if self.mode is RunMode.DEMO and not self.session.verified_demo:
            self._ensure_run(None)
            self.journal.record_risk_event("refused", "DEMO mode needs a verified demo account")
            self.shutdown("refused", code=EXIT_REFUSED, flatten=False, orders=False)
            return
        if first:
            self._build_broker(trader_info)
            self._ensure_run(False)
        for sid, spec in self.specs.items():
            self.calendars[sid] = SessionCalendar(spec)
        self._set_balance(trader_info)
        if self.mode is RunMode.DEMO and self.om.open_count() == 0:
            try:
                yield self.om.startup_reconcile(self.specs, guard=self._account_guard)
            except AccountGuardError as exc:
                log.error("refused: %s", exc)
                self.journal.record_risk_event("refused", str(exc))
                self.shutdown("refused", code=EXIT_REFUSED, flatten=False, orders=False)
                return
            except Exception as exc:
                log.error("startup reconcile failed: %s", exc)
                self.journal.record_risk_event("reconcile_failed", str(exc))
        if self._check_kill():           # KILL present at start (or on a reconnect): flatten, exit 0
            return
        try:
            yield self._warmup(now, first)
        except Exception as exc:
            log.error("warm-up failed: %s", exc)
            self.journal.record_risk_event("warmup_failed", f"{type(exc).__name__}: {exc}")
        if first:
            self._rebuild_bars(now)
            self.initialised = True
            self._arm_slot()
            self._arm_risk()
            if self.settings.kill_enabled:
                self._calls["kill"] = self.clock.call_later(0, self._kill_tick)
            self._arm_sweep()
            self.clock.call_later(0, self._first_subscribe)
        self.trading_ready = True

    def _account_guard(self, positions, orders) -> None:
        """Runs on every startup/reconnect reconcile before anything is adopted or sent (DESIGN.md section 3).

        HEDGED: every order opens its own position, so instances on the same symbol stay independent; only
        an exposure sanity check is logged. NETTED: positions of one symbol net together, so another bot's
        orders would change this one's exposure: refuse when a position/order this instance does not own
        sits on one of its symbols, and refuse any non-default instance unless instance.netted_sole asserts
        it is alone on the account (e.g. its own demo account via --env)."""
        st = self.settings
        if self.broker.account_type != "NETTED":
            self._exposure_check(positions)
            return
        ours = set(self.specs)
        foreign = sorted({(p.label or "<no label>") for p in positions if p.symbol_id in ours and not st.owns_label(p.label)}
                         | {(o.label or "<no label>") for o in orders if o.symbol_id in ours and not st.owns_label(o.label)})
        if foreign:
            raise AccountGuardError(f"NETTED account: positions/orders labelled {foreign} sit on this instance's "
                                    f"symbols and would net with its orders; run instance {st.instance_name!r} on "
                                    f"its own demo account (--env)")
        if not st.is_default_instance and not st.instance_netted_sole:
            raise AccountGuardError(f"NETTED account: instance {st.instance_name!r} would net against the default "
                                    f"instance's positions on the same symbols; give it its own demo account "
                                    f"(--env <file>) and set [instance] netted_sole = true")

    def _exposure_check(self, positions) -> None:
        """Cheap sanity check: all open volume per symbol (every label) plus one more order of this instance
        and one of a second instance stays within the symbol's maxVolume/maxExposure. Logs, never blocks."""
        st = self.settings
        for sid, spec in sorted(self.specs.items()):
            mine = normalise_volume(spec, 1.0, st.base_size_x_min)
            held = [p for p in positions if p.symbol_id == sid]
            total = sum(p.volume for p in held)
            by_label: dict = {}
            for p in held:
                by_label[p.label or "<no label>"] = by_label.get(p.label or "<no label>", 0) + p.volume
            limit = spec.max_exposure or 0
            worst = total + 2 * mine
            text = (f"{spec.name}: open volume {total} {by_label or ''}, order size {mine}, maxVolume "
                    f"{spec.max_volume}, maxExposure {limit or 'n/a'}")
            if mine > spec.max_volume or (limit and worst > limit):
                log.warning("exposure check: %s: two instances could exceed the symbol limit", text)
                self.journal.record_risk_event("exposure_warning", text, sid)
            else:
                log.info("exposure check ok: %s", text)

    def _first_subscribe(self) -> None:
        d = self.session.subscribe()
        d.addErrback(lambda f: (log.error("subscribe failed: %s", f.getErrorMessage()),
                                self.journal.record_risk_event("subscribe_failed", f.getErrorMessage())))

    def _build_broker(self, trader_info: dict) -> None:
        if self.mode is RunMode.DEMO:
            self.broker = DemoBroker(self.session)
        else:
            self.broker = SimBroker(self.clock, account_type=trader_info.get("account_type") or "HEDGED",
                                    money_digits=trader_info.get("money_digits") or 2)
        self.om = OrderManager(self.broker, self.journal, self.clock, self.settings, self.mode,
                               self.exec_mode)
        if self.mode is RunMode.DRY_RUN:
            self.broker.listener = self.om.on_report

    def _set_balance(self, trader_info: dict) -> None:
        bal, md = trader_info.get("balance"), trader_info.get("money_digits") or 2
        self._balance = None if bal is None else bal / 10 ** md
        self._balance_pnl_ref = self.journal.pnl_net_total()

    def _on_execution(self, raw) -> None:
        if self.mode is RunMode.DEMO and self.om is not None:
            self.om.on_execution_event(raw)

    def _on_order_error(self, raw) -> None:
        if self.mode is RunMode.DEMO and self.om is not None:
            self.om.on_order_error(raw)

    # ---- warm-up ----

    @inlineCallbacks
    def _warmup(self, now: int, first: bool):
        self._persist_buckets(back_ms=None)
        if self.kql_mode:
            if first:      # KQL does not depend on the bot's connection: nothing to do on a reconnect
                yield self._warmup_kql(now)
            return
        hours = self.warmup_hours()
        self._warm_start_ms = now - int(hours * 3600_000)
        out = yield warmup(self.session, sorted(self.specs), self.journal.load_buckets, now, hours)
        for sid, items in out.items():
            tmp = Bucketiser(retain_ms=10 ** 15)
            tmp.load([it for it in items if isinstance(it, Bucket)])   # one sort, not one per bucket
            for it in items:
                if not isinstance(it, Bucket):
                    tmp.on_row(it)
            have = {b.start_ms for b in self.bucketiser.buckets_since(sid, 0)}
            new = [b for b in tmp.buckets_since(sid, 0)
                   if first or (b.source == "tick" and b.start_ms not in have)]
            if first:
                self._warm_buckets[sid] = new   # bars are replayed from the full set, see _rebuild_bars
            self.bucketiser.load(new)           # keeps only the retention window for live operation
            log.info("warm-up %s: %d buckets loaded", self.specs[sid].name, len(new))

    def _kql_source(self):
        if self.kql is None:
            names = {sid: sp.name for sid, sp in self.specs.items()}
            if self.settings.signal is not None:      # per-symbol signal venues / collection accounts
                self.kql = SignalSource.from_settings(self.settings, names, reactor=self.clock.reactor)
                return self.kql
            src = {"questdb_binance": QdbBinanceSource, "questdb": QdbSource,
                   "auto": AutoSource}.get(self.settings.data_source, KqlSource)
            kw = {"names": names} if src is QdbBinanceSource else {}
            self.kql = src.from_settings(self.settings, reactor=self.clock.reactor, **kw)
        return self.kql

    def _source_table(self) -> str:
        return {"questdb_binance": "QuestDB bn_book_ticker", "questdb": "QuestDB ct_depth",
                "auto": "QuestDB ct_depth / KQL agg_dom"}.get(self.settings.data_source, "agg_dom")

    def _history_start(self, res) -> int:
        """Start of the data the warm-up bars may rely on: the fetch start, or later when the source reports
        that its data begins later (questdb_binance: collector start / QuestDB TTL horizon). Bars whose VAP
        window reaches before it get vap_coverage < 1 (NaN POC) instead of a POC from a truncated window."""
        start = res.request.from_ms
        ds = getattr(res, "data_start_ms", None)
        if ds is not None and ds > start:
            start = ds - ds % 10_000          # the first (partial) bucket counts as covered, like a fetch start
        return start

    @inlineCallbacks
    def _warmup_kql(self, now: int):
        """One query for the whole history window (history_slots bars + their VAP windows)."""
        start = now - int(self.warmup_hours() * 3600_000)
        self._log_signal_map()
        res = yield self._kql_source().fetch(sorted(self.specs), start, now)
        self._install_kql(res, history=True)
        self._warm_start_ms = self._history_start(res)

    def _is_bn(self, sid: int) -> bool:
        """The symbol's signal bars are Binance's (not its execution venue's)."""
        return self.bn_mode if self.settings.signal is None else sid in self.bn_sids

    def _log_signal_map(self) -> None:
        """One line per traded symbol: the execution account and symbol next to the signal's."""
        sig = self.settings.signal
        if sig is None:
            return
        acct = self.settings.secrets.account_id if self.settings.secrets else "?"
        for sid, sp in sorted(self.specs.items()):
            e = sig.get(sp.name)
            if e is None:
                continue
            where = f"binance {e['symbol']}" if e["venue"] == "binance" else f"ctrader {e['account']} id {e['symbol_id']}"
            log.info("trade %s %s, signal %s", acct, sp.name, where)

    def _install_kql(self, res: KqlFetch, history: bool) -> None:
        for sid, bks in res.buckets.items():
            if sid not in self.specs:
                continue
            if history:
                self._warm_buckets[sid] = bks
                self._warm_wm[sid] = res.watermark.get(sid)
                log.info("warm-up %s: %d KQL buckets", self.specs[sid].name, len(bks))
                if not bks:
                    log.error("warm-up %s: %s has no rows for %s symbolId %s since %s: is its collector unit "
                              "running?", self.specs[sid].name, self._source_table(),
                              getattr(res, "accounts", {}).get(sid, res.request.account), sid,
                              _utc(res.request.from_ms).isoformat())
            self.bucketiser.load(bks)
        self._note_used(res)
        self._kql_to = res.request.to_ms
        ds = getattr(res, "data_start_ms", None)
        if ds is not None:
            # live bars too: a VAP window reaching before the source's first row is flagged (coverage < 1)
            self.builder.data_start = _utc(ds - ds % 10_000)
        if history:
            self._kql_warmed = True

    def _note_used(self, res) -> None:
        """auto: which store served each stream. A change between "qdb" and "kql" is a data_source risk event;
        the warm-up's KQL part for the history before QuestDB's horizon ("kql+qdb") counts as "qdb"."""
        used = getattr(res, "used", None) or dict()
        why = getattr(res, "why", None) or dict()
        for sid, u in used.items():
            if sid not in self.specs:
                continue
            store = "kql" if u == "kql" else "qdb"
            prev = self._used.get(sid, "qdb")
            if why.get(sid) and why[sid] != self._why.get(sid):     # once per new reason, not every slot
                log.warning("data %s: %s (%s)", self.specs[sid].name, u, why[sid])
            self._why[sid] = why.get(sid, "")
            if store != prev:
                text = f"{prev} -> {store}" + (f" ({why[sid]})" if why.get(sid) else "")
                if store == "qdb":
                    log.info("data source %s: %s", self.specs[sid].name, text)
                else:
                    log.warning("data source %s: %s", self.specs[sid].name, text)
                self.journal.record_risk_event("data_source", text[:500], sid, self.clock.now_ms())
            self._used[sid] = store

    # ---- shadow data source ([data] shadow = "questdb") ----

    def _shadow_source(self):
        if self.shadow is None:
            self.shadow = QdbSource.from_settings(self.settings, reactor=self.clock.reactor)
        return self.shadow

    def _shadow_check(self, res: KqlFetch, slot_end_ms: int) -> Optional[defer.Deferred]:
        """Fetch the same window from QuestDB ct_depth and journal the bucket parity per symbol (data_parity).
        Runs after the slot's decisions, outside the slot lock; nothing here reaches the trading path and no
        failure propagates."""
        req = res.request
        try:
            d = self._shadow_source().fetch(sorted(self.specs), req.from_ms, req.to_ms)
        except Exception as exc:
            self._shadow_error(exc, res, slot_end_ms)
            return None
        d.addCallbacks(self._shadow_done, self._shadow_failed, callbackArgs=(res, slot_end_ms),
                       errbackArgs=(res, slot_end_ms))
        d.addErrback(self._shadow_journal_failed)
        return d

    def _shadow_failed(self, failure, res: KqlFetch, slot_end_ms: int) -> None:
        self._shadow_error(failure.value, res, slot_end_ms)

    def _shadow_journal_failed(self, failure) -> None:
        log.error("shadow parity journalling failed: %s", failure.getErrorMessage())

    def _shadow_done(self, q, res: KqlFetch, slot_end_ms: int) -> None:
        if self._finished:
            return
        for sid in sorted(self.specs):
            wk, wq = res.watermark.get(sid), q.watermark.get(sid)
            lo, hi = qdb_source.parity_window(res.request.from_ms, res.request.to_ms, q.horizon_ms, wk, wq)
            c = qdb_source.compare(res.buckets.get(sid, []), q.buckets.get(sid, []), lo, hi)
            self.journal.record_parity(
                slot_end_ms=slot_end_ms, symbol_id=sid, primary_source="kql", shadow_source="qdb", from_ms=lo,
                to_ms=hi, status=c["status"], n_primary=c["n_primary"], n_shadow=c["n_shadow"],
                n_equal=c["n_equal"], n_differ=c["n_differ"], n_price_differ=c["n_price_differ"],
                n_only_primary=c["n_only_primary"], n_only_shadow=c["n_only_shadow"], wm_primary=wk, wm_shadow=wq,
                detail=json.dumps(c["examples"]) if c["examples"] else "")
            if c["status"] == "differ":
                log.warning("shadow parity %s slot %s: %d differ (%d price), %d only KQL, %d only QuestDB of %d",
                            self.specs[sid].name, _utc(slot_end_ms).strftime("%H:%M"), c["n_differ"],
                            c["n_price_differ"], c["n_only_primary"], c["n_only_shadow"], c["n_primary"])

    def _shadow_error(self, exc, res: KqlFetch, slot_end_ms: int) -> None:
        if self._finished:
            return
        text = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("shadow QuestDB fetch for slot %s failed: %s", _utc(slot_end_ms).strftime("%H:%M"), text)
        for sid in sorted(self.specs):
            self.journal.record_parity(slot_end_ms=slot_end_ms, symbol_id=sid, primary_source="kql",
                                       shadow_source="qdb", from_ms=res.request.from_ms, to_ms=res.request.to_ms,
                                       status="error", wm_primary=res.watermark.get(sid), detail=text)

    def warmup_hours(self) -> float:
        """Fetch depth: enough that each of the history_slots bars (so each z-window bar) has a full
        VAP window (240 min at 5m, 60 min at 1m) behind it."""
        return max(self.settings.warmup_hours, self.tf.history_minutes(self.history_slots) / 60)

    def _rebuild_bars(self, now: int) -> None:
        """Bars (and their features) for the last history_slots closed slots; warm-up bars are not live.

        Built by replaying the warm-up buckets in time order (bars.replay_bars), so every bar's
        240 min VAP window is complete. Bars whose window reaches back before the fetched history
        carry vap_coverage < 1 and enter the features with a NaN VAP.
        """
        slot = self.slot_ms
        last_end = now // slot * slot
        for sid, spec in self.specs.items():
            buckets = self._warm_buckets.pop(sid, [])
            if not buckets:
                continue
            buckets = sorted(buckets, key=lambda b: b.start_ms)
            start_end = max(last_end - (self.history_slots - 1) * slot,
                            buckets[0].start_ms // slot * slot + slot)
            have = self.journal.bar_slots(sid, start_end)
            bars = replay_bars(sid, buckets, start_end, last_end, self._warm_start_ms, tf=self.tf)
            if self.kql_mode:
                # exact buckets: the bars count as live (events_z uses them). A history fetch made after
                # failed slots replaces the placeholder bars those slots appended.
                self.engine.drop_from(sid, _utc(start_end))
                self._vol[sid] = []
                if stream_state(self._warm_wm.get(sid), last_end, self.settings.data_freshness_s * 1000) != "stale":
                    self._good_until[sid] = last_end
            self.engine.load(bars, live=self.kql_mode)
            for b in bars:
                ms = int(b.slot_end.timestamp() * 1000)
                # kql: a history fetch after failed slots replaces the placeholder bars this run journalled
                # (never the bars of earlier runs: their signals were computed from them)
                if ms not in have or (self.kql_mode and self._first_slot_ms is not None and ms >= self._first_slot_ms):
                    self.journal.record_bar(b)
                if b.has_data and _finite(b.realised_vol_pct):
                    self._vol.setdefault(sid, []).append(b.realised_vol_pct)
            self._vol[sid] = self._vol.get(sid, [])[-12:]
            full = sum(1 for b in bars if b.vap_coverage >= 1.0)
            log.info("warm-up done %s: %d bars (%d with full VAP window), %.1f h covered, approx share "
                     "at last bar %.2f", spec.name, len(bars), full,
                     (last_end - start_end) / 3600_000 + slot / 3600_000 if bars else 0.0,
                     bars[-1].approx_share if bars else 0.0)

    def _persist_buckets(self, back_ms=_PERSIST) -> None:
        if back_ms is _PERSIST:
            back_ms = 3 * self.slot_ms          # buckets re-saved at each slot close
        for sid in self.specs:
            last = self.bucketiser.last_start_ms(sid)
            if last is None:
                continue
            since = 0 if back_ms is None else last - back_ms
            self.journal.save_buckets(self.bucketiser.buckets_since(sid, since))

    # ---- live data ----

    def _on_spot(self, symbol_id, bid, ask, ts_ms, raw) -> None:
        now = self.clock.now_ms()
        if ts_ms is not None:
            self.stamper.on_spot(symbol_id, ts_ms)
        if bid is not None:
            self._bid[symbol_id] = bid
        if ask is not None:
            self._ask[symbol_id] = ask
        b, a = self._bid.get(symbol_id), self._ask.get(symbol_id)
        self.last_data_ms[symbol_id] = now
        if b is None or a is None or b <= 0 or a <= 0:
            return
        q = Quote(symbol_id, b, a, ts_ms if ts_ms is not None else now)
        self.last_quote[symbol_id] = q
        if self.venue_spread is not None:
            self.venue_spread.add(symbol_id, q.ts_ms, q.ask - q.bid)
        if self.om is not None:
            self.om.on_quote(q)
        if self.mode is RunMode.DRY_RUN and self.broker is not None:
            self.broker.on_quote(q)
        self._shadow_quote(q)

    def _on_depth(self, symbol_id, new_quotes, deleted_ids, raw) -> None:
        self.last_data_ms[symbol_id] = self.clock.now_ms()
        if self.kql_mode:   # not subscribed with kql; never mix own rows into the KQL buckets
            return
        row = self.stamper.on_depth(symbol_id, new_quotes, deleted_ids)
        if row is not None:
            self.bucketiser.on_row(row)

    # ---- slot timer ----

    def _arm_slot(self) -> None:
        now = self.clock.now_ms()
        grace = int((self.settings.data_grace_s if self.kql_mode else self.settings.grace_s) * 1000)
        slot = self.slot_ms
        b = max((now - grace) // slot * slot + slot, self._last_slot_ms + slot)
        self._calls["slot"] = self.clock.call_later(max(b + grace - now, 0) / 1000, self._on_slot, b)

    def _on_slot(self, slot_end_ms: int) -> None:
        self._last_slot_ms = slot_end_ms
        self._calls.pop("slot", None)
        if self._stopping:
            return
        self._arm_slot()
        if self.kql_mode:
            d = self._slot_lock.run(self._kql_slot, slot_end_ms)
            d.addErrback(self._slot_failed, slot_end_ms)
            return
        try:
            self._process_slot(slot_end_ms)
        except Exception:
            log.exception("slot %d failed", slot_end_ms)
            self.journal.record_risk_event("slot_error", str(slot_end_ms))

    def _slot_failed(self, failure, slot_end_ms: int) -> None:
        log.error("slot %d failed: %s", slot_end_ms, failure.getTraceback())
        try:
            self.journal.record_risk_event("slot_error", str(slot_end_ms))
        except Exception:
            pass

    # ---- KQL data path ([data] source = "kql") ----

    def _sleep(self, seconds: float) -> defer.Deferred:
        d: defer.Deferred = defer.Deferred()
        self.clock.call_later(seconds, lambda: d.called or d.callback(None))
        return d

    def _spot_ref_ms(self, sid: int) -> Optional[int]:
        """The bot's latest spot timestamp, only while its own feed is up (stream_state's quiet-market rule).
        Never with questdb_binance: the cTrader spot clock says nothing about the Binance stream."""
        if self._is_bn(sid) or not self.trading_ready or self._down_since is not None:
            return None
        return self.stamper.last_spot_ms(sid)

    @inlineCallbacks
    def _kql_slot(self, slot_end_ms: int):
        """Fetch the slot's buckets from KQL, then close the bars.

        First attempt at slot_end + data.grace_s; while a stream is not complete (stream_state) retry
        every data.retry_s, at most data.retries more times and not past slot_end + data.deadline_s.
        Then every symbol gets a data gate (_kql_gate) and the slot is processed. A failed fetch never
        raises: the gate is "kql_error". Until the history fetch has succeeded once, each slot retries it.
        """
        if self._stopping or not self.specs:
            return
        st = self.settings
        sids = sorted(self.specs)
        t = slot_end_ms
        deadline = t + int(st.data_deadline_s * 1000)
        history = not self._kql_warmed
        if history:
            from_ms = t - int(self.warmup_hours() * 3600_000)
        else:
            # incremental: [last fetch end - one slot, t), i.e. ~2 slots of buckets; never more than the
            # VAP window + the repair horizon
            from_ms = max((self._kql_to or t) - self.slot_ms,                 # re-read the previous tail
                          t - self.tf.vap_ms - (self.repair_slots + 1) * self.slot_ms)
        res: Optional[KqlFetch] = None
        err = ""
        attempts = 0
        while True:
            attempts += 1
            left = (deadline - self.clock.now_ms()) / 1000
            try:
                res = yield self._kql_source().fetch(sids, from_ms, t, timeout_s=max(1.0, min(st.data_timeout_s, left)))
                err = ""
            except Exception as exc:
                err = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("%s fetch for slot %s failed (attempt %d): %s", self.data_tag.upper(),
                            _utc(t).strftime("%H:%M"), attempts, err)
            if self._stopping:
                return
            if res is not None and all(
                    stream_state(res.watermark.get(s), t, st.data_freshness_s * 1000, self._spot_ref_ms(s))
                    == "complete" for s in sids):
                break
            if attempts > st.data_retries or self.clock.now_ms() + st.data_retry_s * 1000 >= deadline:
                break
            yield self._sleep(st.data_retry_s)
            if self._stopping:
                return
        if res is None:
            self.journal.record_risk_event(f"{self.data_tag}_error", f"slot {t}: {attempts} attempts: {err}")
        else:
            self._install_kql(res, history)
            if history:
                self._warm_start_ms = self._history_start(res)
                self._rebuild_bars(t - 1)        # bars up to the previous slot; this slot is closed below
        gates = {sid: self._kql_gate(sid, t, res) for sid in sids}
        self._process_slot(t, gates)
        if self.settings.data_shadow and res is not None and not self._stopping:
            self._shadow_check(res, t)      # after the decisions; not waited for (the slot lock is released)

    def _kql_gate(self, sid: int, t: int, res: Optional[KqlFetch]) -> Optional[str]:
        """None = tradable. "kql_error": no data; "kql_stale": KQL lags more than data.freshness_s;
        "kql_gap": the VAP window (240 min at 5m, 60 min at 1m) has an open-session stretch without buckets
        > data.gap_max_s. With questdb_binance the prefix is "qdb_" (qdb_error / qdb_stale / qdb_gap)."""
        st = self.settings
        tag = self.data_tag
        if res is None:
            gate = f"{tag}_error"
        elif stream_state(res.watermark.get(sid), t, st.data_freshness_s * 1000, self._spot_ref_ms(sid)) == "stale":
            gate = f"{tag}_stale"
        else:
            vstart = t - self.tf.vap_ms
            cal = self.calendars.get(sid)
            gaps = window_gaps((b.start_ms for b in self.bucketiser.buckets_between(sid, vstart, t)), vstart, t,
                               st.data_gap_max_s * 1000, cal.open_predicate(t) if cal else None)
            gate = f"{tag}_gap" if gaps else None
            if gaps:
                g = max(gaps, key=lambda x: x[2])
                detail = (f"{len(gaps)} gap(s), longest {(g[1] - g[0]) / 1000:.0f}s from "
                          f"{_utc(g[0]).strftime('%H:%M:%S')} to {_utc(g[1]).strftime('%H:%M:%S')}")
        prev = self._gate.get(sid, "ok")
        cur = gate or "ok"
        if cur != prev:
            wm = None if res is None else res.watermark.get(sid)
            text = f"{prev} -> {cur}" + (f" ({detail})" if gate == f"{tag}_gap" else "") + \
                (f" watermark {_utc(wm).isoformat()}" if wm is not None else "")
            (log.info if cur == "ok" else log.warning)("data gate %s: %s", self.specs[sid].name, text)
            self.journal.record_risk_event("data_gate", text, sid, self.clock.now_ms())
            self._gate[sid] = cur
        return gate

    def _kql_bar(self, sid: int, slot_end_ms: int, gate: Optional[str]):
        """(bar, live). With complete data, bars closed earlier on stale/failed data (up to repair_slots
        back) are rebuilt first, so the feature history matches what research will see."""
        t = slot_end_ms
        slot, back = self.slot_ms, self.repair_slots * self.slot_ms
        live = gate in (None, f"{self.data_tag}_gap")      # a gap is real (exact) data; stale/error is not
        if live:
            lo = self._good_until.get(sid)
            first = t - back if lo is None else max(lo + slot, t - back)
            if first < t:
                bars = [self.builder.close_slot(sid, _utc(e)) for e in range(first, t, slot)]
                self.engine.drop_from(sid, _utc(first))
                self.engine.load(bars, live=True)
                for b in bars:
                    self.journal.record_bar(b)
                vols = [b.realised_vol_pct for b in self.engine.bars(sid) if b.has_data and _finite(b.realised_vol_pct)]
                self._vol[sid] = vols[-12:]
                log.info("%s: rebuilt %d bar(s) from %s with complete %s data", self.specs[sid].name, len(bars),
                         _utc(first).strftime("%H:%M"), self.data_tag.upper())
            self._good_until[sid] = t
        return self.builder.close_slot(sid, _utc(t)), live

    def _process_slot(self, slot_end_ms: int, gates: Optional[dict] = None) -> None:
        now = self.clock.now_ms()
        if self._first_slot_ms is None:
            self._first_slot_ms = slot_end_ms
        self._persist_buckets()
        self.journal.prune_buckets(slot_end_ms - KEEP_BUCKETS_MS)
        if self._check_kill():
            return
        for sid in sorted(self.specs):
            try:
                self._process_symbol(self.specs[sid], slot_end_ms, now,
                                     None if gates is None else gates.get(sid, f"{self.data_tag}_error"))
            except Exception:
                log.exception("symbol %s slot %d failed", self.specs[sid].name, slot_end_ms)
                self.journal.record_risk_event("symbol_error", str(slot_end_ms), sid)
        self._pending_outage_s = None

    def _approx_ok(self, row) -> bool:
        if row.approx_share > 0 and not (self.settings.state_path() / PARITY_MARKER).exists():
            return self.mode is RunMode.DRY_RUN   # dry-run still journals; DEMO waits for the gate
        return True

    def _process_symbol(self, spec, slot_end_ms: int, now: int, gate: Optional[str] = None) -> None:
        """gate (kql only): None = tradable, else the data-gate reason; entries are dropped (reason = gate),
        an open position is time-exited as usual (no rollover); must_flatten and the server stop are untouched."""
        sid = spec.symbol_id
        slot_dt = _utc(slot_end_ms)
        if self.kql_mode:
            bar, live = self._kql_bar(sid, slot_end_ms, gate)
        else:
            bar = self.builder.close_slot(sid, slot_dt)
            live = all(b.source == "live" for b in self.bucketiser.buckets_between(
                sid, slot_end_ms - self.slot_ms, slot_end_ms))
        self.journal.record_bar(bar)
        row = self.engine.append(bar, live=live)
        if bar.has_data and _finite(bar.realised_vol_pct):
            self._vol.setdefault(sid, []).append(bar.realised_vol_pct)
            self._vol[sid] = self._vol[sid][-12:]
        q = self.last_quote.get(sid)
        self._resolve_shadow(sid, now)
        sig = signal_id(sid, slot_end_ms)

        position = self.om.position_view(sid) if self.om else None
        decision, reason = "none", ""
        if not self.trading_ready:
            decision, reason = "none", "offline"
        elif self.om is None:
            reason = "no_broker"
        else:
            ctx = self._risk_ctx(spec, now, q)
            flat, why = self.risk.must_flatten(ctx, position)
            busy = position is None and self.om.state_of(sid).value != "IDLE"
            if flat and position is not None:
                intent = self._exit_intent(sid, sig, why)
                decision, reason = self._handle(intent, spec, q, now)
            elif busy:
                reason = f"busy:{self.om.state_of(sid).value}"
            elif position is not None and position.exit_at_ms > now and self.roles.hold_bars == 1:
                decision, reason = "hold", "not_due"
            else:
                intent = decide(row, q, position, spec, self.settings, now, slot_end_ms,
                                self._approx_ok(row) and gate is None, self._vol.get(sid),
                                gate_reason=gate or "approx")
                ok, rreason, mult = self.risk.check(intent, ctx)
                if intent.kind in (IntentKind.ENTER, IntentKind.FLIP):
                    if not ok:
                        self.journal.record_risk_event("entry_blocked", rreason, sid, now)
                        log.info("risk block %s: entry blocked (%s)", spec.name, rreason)
                        if intent.kind is IntentKind.FLIP:
                            intent = dataclasses.replace(intent, kind=IntentKind.EXIT, side=None,
                                                         reason=f"flip_blocked:{rreason}")
                        else:
                            intent = dataclasses.replace(intent, kind=IntentKind.NONE, reason=rreason)
                    else:
                        intent = dataclasses.replace(intent, size_mult=mult)
                decision, reason = self._handle(intent, spec, q, now)
                if self.roles.hold_bars > 1 and position is not None and intent.kind is IntentKind.NONE:
                    decision = "hold"        # hold_bars > 1: held until the scheduled exit (reason not_due)

        shadow_side, _ = signal_side(row, self.settings)
        taker_entry = None
        if shadow_side is not None and q is not None:
            taker_entry = (q.ask if shadow_side is Side.BUY else q.bid) / PRICE_SCALE
            lim = q.bid if shadow_side is Side.BUY else q.ask
            self._shadows[sid] = _Shadow(sig, shadow_side, q, lim,
                                         now + self.settings.limit_ttl_s * 1000)
        extra = {}
        if row.roles is not None:       # strategy roles: the role z values and the journalled signals
            extra = dict(z_dir=_jnum(row.z_dir), z_confirm=_jnum(row.z_confirm),
                         roles_json=json.dumps(_jclean(row.roles), sort_keys=True))
        self.journal.record_signal(
            sig, ts_ms=now, symbol_id=sid, slot_end_ms=slot_end_ms, z_poc=row.z_poc, z_range=row.z_range,
            events_z=row.events_z, spread=None if q is None else (q.ask - q.bid) / PRICE_SCALE,
            approx_share=row.approx_share, decision=decision, reason=reason, taker_entry=taker_entry,
            **({} if q is None else {"bid": q.bid / PRICE_SCALE, "ask": q.ask / PRICE_SCALE, "quote_ms": q.ts_ms,
                                     "quote_age_ms": now - q.ts_ms}), **extra)
        spread_bp = NAN if q is None else (q.ask - q.bid) / ((q.ask + q.bid) / 2) * 1e4
        log.info("slot %s %s mid=%.5g z_poc=%.2f z_range=%.2f events_z=%.2f spread_bp=%.2f approx=%.2f "
                 "data=%s -> %s (%s)", slot_dt.strftime("%H:%M"), spec.name, bar.mid_close, row.z_poc, row.z_range,
                 row.events_z, spread_bp, row.approx_share,
                 (gate or self.data_tag) if self.kql_mode else "ctrader", decision, reason or "-")
        if row.roles is not None:
            log.info("slot %s %s roles: %s=%s z_dir=%.2f %s=%s z_confirm=%.2f", slot_dt.strftime("%H:%M"), spec.name,
                     self.roles.direction, _fmt(row.roles["direction"]["v"]), _f(row.z_dir), self.roles.confirm,
                     _fmt(row.roles["confirm"]["v"]), _f(row.z_confirm))

    def _handle(self, intent: Intent, spec, q, now: int) -> tuple[str, str]:
        self.om.handle(intent, spec, q, now)
        return intent.kind.value, intent.reason

    @staticmethod
    def _exit_intent(sid: int, sig: str, why: str) -> Intent:
        reason = {"kill": "kill", "session_close": "session", "session_closed": "session",
                  "disconnect": "disconnect"}.get(why, "risk")
        return Intent(IntentKind.EXIT, sid, None, 1.0, None, None, None, reason, sig)

    # ---- shadows ----

    def _shadow_quote(self, q: Quote) -> None:
        """Maker-sim: a resting buy at L fills when a later ask <= L (sell: bid >= L) within the ttl."""
        sh = self._shadows.get(q.symbol_id)
        if sh is None or sh.maker is not None:
            return
        if q.ts_ms > sh.deadline_ms:
            sh.maker = "no_fill"
        elif (sh.side is Side.BUY and q.ask <= sh.limit) or (sh.side is Side.SELL and q.bid >= sh.limit):
            sh.maker, sh.fill_price = "fill", sh.limit / PRICE_SCALE

    def _resolve_shadow(self, sid: int, now: int) -> None:
        sh = self._shadows.pop(sid, None)
        q1 = self.last_quote.get(sid)
        if sh is None or q1 is None:
            return
        mid0, mid1 = (sh.q0.bid + sh.q0.ask) / 2, (q1.bid + q1.ask) / 2
        cf = sh.side.value * (mid1 - mid0) / mid0 * 1e4
        exit_px = (q1.bid if sh.side is Side.BUY else q1.ask) / PRICE_SCALE
        self.journal.update_signal(
            sh.signal_id, taker_exit=exit_px, taker_pnl_bps=taker_shadow(sh.q0, q1, sh.side),
            maker_outcome=sh.maker or "no_fill", maker_fill_price=sh.fill_price, cf_return_bps=cf)

    # ---- risk ----

    def _disconnect_s(self, now: int) -> float:
        if self._down_since is not None:
            return (now - self._down_since) / 1000
        return self._pending_outage_s or 0.0

    def _risk_ctx(self, spec, now: int, q: Optional[Quote]) -> RiskContext:
        sid, j, st = spec.symbol_id, self.journal, self.settings
        cal = self.calendars[sid]
        pnl_net = j.pnl_net_today(now)
        pct = 0.0
        if self._balance:
            sod = self._balance + (j.pnl_net_total() - self._balance_pnl_ref) - pnl_net
            pct = pnl_net / sod * 100 if sod > 0 else 0.0
        mtc = cal.minutes_to_close(now)
        sd = self.settings.state_path()
        # the guard compares the cTrader quote with a cTrader spread median; with questdb_binance the bars are
        # Binance's, so the median comes from the cTrader quotes themselves (venue_spread.py)
        med = (self.venue_spread.median_48(sid) if self.venue_spread is not None and self._is_bn(sid)
               else self.engine.spread_median_48(sid))
        return RiskContext(
            now_ms=now, quote=q, spread_median_48=None if not _finite(med) else med,
            last_data_ms=self.last_data_ms.get(sid), session_open=cal.is_open(now),
            minutes_to_close=mtc, bars_since_open=cal.bars_since_open(now, self.slot_ms),
            open_positions=self.om.open_count() if self.om else 0, trades_today=j.trades_today(now),
            orders_last_min=j.orders_last_min(now), pnl_today_bps=j.pnl_today_bps(now),
            pnl_today_pct=pct, consec_losses=j.consec_losses(),
            rejects_window=j.rejects_since(now - st.reject_breaker_window_min * 60_000),
            kill_file=(sd / "KILL").exists(), pause_file=(sd / "PAUSE").exists(),
            seconds_since_reconnect=None if self._ready_ms is None else (now - self._ready_ms) / 1000,
            disconnect_s=self._disconnect_s(now))

    def _check_kill(self) -> bool:
        if (self.settings.state_path() / "KILL").exists():
            if not self._stopping:
                log.error("KILL file present: flattening and stopping")
                self.journal.record_risk_event("kill", "KILL file")
                self.shutdown("kill", code=EXIT_OK, flatten=True)
            return True
        return False

    def _arm_risk(self) -> None:
        self._calls["risk"] = self.clock.call_later(RISK_TICK_S, self._risk_tick)

    def _risk_tick(self) -> None:
        self._calls.pop("risk", None)
        if self._stopping:
            return
        self._arm_risk()
        try:
            if self._check_kill():
                return
            if not (self.trading_ready and self.om):
                return
            now = self.clock.now_ms()
            for sid, spec in sorted(self.specs.items()):
                position = self.om.position_view(sid)
                if position is None:
                    continue
                ctx = self._risk_ctx(spec, now, self.last_quote.get(sid))
                flat, why = self.risk.must_flatten(ctx, position)
                if flat and self.om.state_of(sid).value == "OPEN":
                    self.journal.record_risk_event("flatten", why, sid, now)
                    log.info("risk %s: flatten (%s)", spec.name, why)
                    self.om.handle(self._exit_intent(sid, signal_id(sid, now // 1000), why), spec,
                                   self.last_quote.get(sid), now)
            self._pending_outage_s = None
        except Exception:
            log.exception("risk tick failed")

    # ---- safety net: untracked own positions/orders (DESIGN.md section 3, "Late fills") ----

    def _arm_sweep(self) -> None:
        iv = getattr(self.settings, "sweep_interval_s", 0) or 0
        if self.mode is RunMode.DEMO and iv > 0 and not self._stopping:
            self._calls["sweep"] = self.clock.call_later(iv, self._sweep_tick)

    def _sweep_tick(self) -> None:
        self._calls.pop("sweep", None)
        if self._stopping:
            return
        self._arm_sweep()
        if not (self.trading_ready and self.om is not None):
            return
        try:
            d = self.om.sweep()
            d.addErrback(lambda f: log.error("sweep failed: %s", f.getErrorMessage()))
        except Exception:
            log.exception("sweep failed")

    # ---- P&L kill switch (DESIGN.md section 5) ----

    def _kill_tick(self) -> None:
        self._calls.pop("kill", None)
        if self._stopping:
            return
        self._calls["kill"] = self.clock.call_later(self.settings.kill_check_interval_s, self._kill_tick)
        if self._kill_busy:              # the previous check still waits for the server: do not pile up
            return
        self._kill_busy = True
        d = self._kill_check()
        d.addErrback(lambda f: log.error("kill-switch check failed: %s", f.getErrorMessage()))
        d.addBoth(lambda _: setattr(self, "_kill_busy", False))

    def _own_views(self) -> list:
        return [v for v in (self.om.position_view(sid) for sid in sorted(self.specs)) if v is not None]

    def _fallback_ok(self, views) -> bool:
        """The fallback assumes quote currency == deposit currency; warn once and refuse when known otherwise."""
        dep = self.session.trader_info.get("deposit_asset_id")
        bad = sorted({self.specs[v.symbol_id].name for v in views
                      if self.specs[v.symbol_id].quote_asset_id not in (None, dep)})
        if bad and not self._unreal_warned:
            self._unreal_warned = True
            log.warning("kill switch: quote asset of %s differs from the deposit asset: no client-side "
                        "unrealised P&L (realised-only unless the server value is available)", bad)
        return not bad

    @inlineCallbacks
    def _unrealised(self, views):
        """(unrealised net pnl of the bot's own open positions in account currency or None if unknown, source).
        DEMO: the server's netUnrealizedPnL per position (read-only request), per-position fallback to the
        touch mark; DRY_RUN: the touch mark."""
        if not views:
            return 0.0, "none"
        server: dict = {}
        if self.mode is RunMode.DEMO and self.session.ready:
            ids = {v.position_id for v in views if v.position_id is not None}
            try:
                res = yield self.session.request(oa.ProtoOAGetPositionUnrealizedPnLReq(), timeout=5)
                server = killswitch.unrealised_from_server(res, ids)
                self._unreal_err = False
            except Exception as exc:
                if not self._unreal_err:
                    self._unreal_err = True
                    log.warning("kill switch: server unrealised P&L unavailable (%s): using the touch mark",
                                exc)
        total, used = 0.0, set()
        for v in views:
            if v.position_id is not None and v.position_id in server:
                total += server[v.position_id]
                used.add("server")
                continue
            if not self._fallback_ok([v]):
                return None, "unknown"
            part = killswitch.unrealised_fallback(v, self.last_quote.get(v.symbol_id))
            if part is None:
                return None, "unknown"
            total += part
            used.add("touch")
        return total, "+".join(sorted(used))

    @inlineCallbacks
    def _kill_check(self):
        st = self.settings
        if not (st.kill_enabled and self.om is not None and self.initialised):
            return
        now = self.clock.now_ms()
        acct = self.session.account_id
        base = killswitch.current_baseline(st.state_path(), acct, now, st.kill_since)
        views = self._own_views()
        unreal, src = yield self._unrealised(views)
        if self._stopping:
            return
        j = self.journal
        d0, d1 = j.day_bounds(now)
        realised = j.pnl_net_window(base["since_ms"], None, acct, self.mode)
        realised_day = j.pnl_net_window(d0, d1, acct, self.mode)
        u = unreal or 0.0
        cum, daily = realised + u, realised_day + u
        status = {"ts_ms": now, "account_id": acct, "mode": self.mode.value, "since_ms": base["since_ms"],
                  "realised": realised, "unrealised": unreal, "unrealised_source": src,
                  "cumulative": cum, "realised_today": realised_day, "daily": daily,
                  "day_start_ms": d0, "next_reset_ms": d1}
        try:
            killswitch.write_status(st.state_path(), status)
        except OSError as exc:
            log.warning("kill_status.json not written: %s", exc)
        kinds = killswitch.evaluate(st, cum, daily)
        if "kill_profit_target" not in kinds:
            self._kill_profit_done = False
        detail = json.dumps({"cumulative": round(cum, 2), "realised": round(realised, 2),
                             "unrealised": None if unreal is None else round(unreal, 2),
                             "unrealised_source": src, "daily": round(daily, 2),
                             "max_loss": st.kill_max_loss, "profit_target": st.kill_profit_target,
                             "daily_max_loss": st.kill_daily_max_loss, "since_ms": base["since_ms"]},
                            sort_keys=True)
        for kind in kinds:
            if kind == "kill_max_loss" or (kind == "kill_profit_target" and st.kill_profit_action == "kill"):
                self._kill_fire(kind, detail)
                return
            if kind == "kill_profit_target":          # profit_action = pause: no new entries, exits continue
                if not self._kill_profit_done:
                    self._kill_profit_done = True
                    log.warning("KILL SWITCH %s: pausing new entries: %s", kind, detail)
                    self.journal.record_risk_event(kind, detail)
                    self._touch_control("PAUSE", f"{kind} {detail}")
            elif self._kill_daily_day != d0:          # daily_max_loss
                self._kill_daily_day = d0
                log.warning("KILL SWITCH %s: flat, no entries until %s: %s", kind,
                            killswitch.iso(next_reset_ms(now, st)), detail)
                self.journal.record_risk_event(kind, detail)
                self.risk.latch_daily("daily_max_loss", now)
                self.om.flatten_all("risk", now)

    def _touch_control(self, name: str, text: str) -> None:
        try:
            p = self.settings.state_path() / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text + "\n")
        except OSError as exc:
            log.error("could not write state/%s: %s", name, exc)

    def _kill_fire(self, kind: str, detail: str) -> None:
        log.warning("KILL SWITCH %s: flattening and stopping: %s", kind, detail)
        self.journal.record_risk_event(kind, detail)
        self._touch_control("KILL", f"{kind} {detail}")
        self.shutdown("kill", code=EXIT_OK, flatten=True)

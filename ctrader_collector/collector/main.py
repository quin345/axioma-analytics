import logging
import sys
import time

from twisted.internet import reactor
from twisted.internet.task import LoopingCall

from aggregate import build_aggregate
from bus_sink import iso_us
from config import load_config
import token_source
from ctrader_session import CTraderSession
from order_book import OrderBook

log = logging.getLogger("main")

FLUSH_SECONDS = 0.25   # upper bound on how long a record waits in the sink


def _wall_us():
    return time.time_ns() // 1000


class Collector:
    """
    Turns cTrader events into Event Hub records and/or bus events and owns the exit code:
    0 only after a clean shutdown (SIGTERM) or a planned restart (restart(): onto a refreshed access token),
    1 for any fatal condition (a rejected or invalidated access token included).

    sink: the EventHubSink (None with SINK=bus). bus: a bus_sink.BusSink (None with SINK=eventhub).
    With a bus, every record gains ts_recv (decision D5: local receipt time, ISO-8601 UTC in us,
    appended after the existing fields, so the Event Hub body is unchanged up to that addition).
    With SINK=both (`bus_strict` False) a bus failure is logged and never touches the Event Hub path.
    """

    def __init__(self, cfg, sink, stop, clock=time.monotonic, bus=None, wall_us=_wall_us,
                 bus_strict=None):
        self._cfg = cfg
        self._sink = sink
        self._bus = bus
        self._bus_strict = (sink is None) if bus_strict is None else bus_strict
        self._wall_us = wall_us
        self._stop = stop     # stops the event loop
        self._clock = clock
        self._books = {}          # symbol name -> OrderBook
        self._last_spot_ts = {}   # symbol name -> latest exchange timestamp (ms) from spot events
        self._last_spot = None    # clock time of the last spot event
        self._last_depth = None   # clock time of the last depth event (or first spot event)
        self._shutting_down = False
        self.bus_errors = 0
        self.exit_code = 0

    def on_spot(self, event, symbol_name):
        recv_us = self._wall_us()
        self._last_spot_ts[symbol_name] = event.timestamp
        self._last_spot = self._clock()
        if self._last_depth is None:
            self._last_depth = self._last_spot
        if self._bus is not None:
            self._to_bus(self._bus.send_spot, self._cfg.broker, self._cfg.ctid_trader_account_id,
                         event, recv_us)

    def on_depth(self, event, symbol_name):
        recv_us = self._wall_us()     # D5: receipt time, taken first
        self._last_depth = self._clock()
        if symbol_name not in self._books:
            self._books[symbol_name] = OrderBook(symbol_name)
        book = self._books[symbol_name]
        seq = book.apply(event)

        exchange_ts = self._last_spot_ts.get(symbol_name)
        if exchange_ts is None:
            log.warning("%s: no spot timestamp yet, skipping depth event", symbol_name)
            return

        bids, asks = book.snapshot()
        row = build_aggregate(
            bids,
            asks,
            seq=seq,
            timestamp_ms=exchange_ts,
            broker=self._cfg.broker,
            account_id=self._cfg.ctid_trader_account_id,
            symbol_id=event.symbolId,
            valid=book.valid,
        )
        row["bids"] = bids
        row["asks"] = asks
        if self._bus is not None:
            row["ts_recv"] = iso_us(recv_us)
        if self._sink is not None:
            # One partition per stream keeps its events in order.
            self._sink.send(row, f"{self._cfg.ctid_trader_account_id}-{event.symbolId}")
        if self._bus is not None:
            self._to_bus(self._bus.send, row, timestamp_ms=exchange_ts, recv_us=recv_us)

    def _to_bus(self, fn, *args, **kwargs):
        """SINK=bus: errors propagate (fatal). SINK=both: logged and counted, Event Hub unaffected."""
        if self._bus_strict:
            return fn(*args, **kwargs)
        try:
            return fn(*args, **kwargs)
        except Exception as exc:     # noqa: BLE001
            self.bus_errors += 1
            if self.bus_errors == 1 or self.bus_errors % 1000 == 0:
                log.error("bus publish failed (%d so far, Event Hub unaffected): %r", self.bus_errors, exc)

    def flush(self):
        if self._sink is not None:
            self._sink.flush()
        if self._bus is not None:
            self._bus.flush()     # health check; raises only with SINK=bus

    def check_stall(self):
        """Fatal if the spot stream is alive but no depth event arrived for stall_seconds."""
        limit = self._cfg.stall_seconds
        if not limit or self._last_spot is None:
            return
        now = self._clock()
        if now - self._last_spot < limit and now - self._last_depth > limit:
            self.fatal(f"No depth event for {now - self._last_depth:.0f}s while spots are flowing")

    def fatal(self, reason):
        """Log, remember a non-zero exit code and stop the event loop."""
        if self._shutting_down:
            log.info("Ignoring during shutdown: %s", reason)
            return
        log.critical("FATAL, exiting with code 1: %s", reason)
        self.exit_code = 1
        self.begin_shutdown()
        self._stop()

    def restart(self, reason):
        """Planned restart (e.g. onto a refreshed access token): flush, exit 0, systemd (Restart=always) restarts
        the process 10 s later."""
        if self._shutting_down:
            log.info("Ignoring during shutdown: %s", reason)
            return
        log.warning("RESTART, exiting with code 0: %s", reason)
        self.begin_shutdown()
        self._stop()

    @property
    def shutting_down(self):
        return self._shutting_down

    def begin_shutdown(self):
        """The event loop is stopping (SIGTERM or after a fatal error)."""
        self._shutting_down = True

    def finish(self):
        """Flush pending records and close the sinks. Returns the process exit code."""
        if self._sink is not None:
            try:
                self._sink.close()
            except Exception:
                log.exception("Could not flush pending events to Event Hub")
                self.exit_code = 1
        if self._bus is not None:
            try:
                self._bus.close()
            except Exception:
                log.exception("Could not flush pending events to the bus")
                if self._bus_strict:
                    self.exit_code = 1
        return self.exit_code


def make_sinks(cfg):
    """(EventHubSink or None, BusSink or None) for cfg.sink. SINK=eventhub imports nothing new."""
    sink = bus = None
    if cfg.uses_eventhub:
        from sink import EventHubSink
        sink = EventHubSink(cfg.eventhub_namespace, cfg.eventhub_name)
    if cfg.uses_bus:
        from bus_sink import BusSink
        bus = BusSink(f"ctrader-collector@{cfg.instance}", url=cfg.nats_url,
                      max_buffer_msgs=cfg.bus_buffer_msgs, max_buffer_mb=cfg.bus_buffer_mb,
                      fatal=cfg.sink == "bus", fatal_after_s=cfg.bus_fatal_seconds)
    return sink, bus


def token_handlers(cfg, collector):
    """(TokenWatch or None, on_token_error) for this process (token_source.py).

    The watch re-reads the account store every CHECK_SECONDS and calls collector.restart (exit 0) to move onto a
    refreshed token before the one in use expires. on_token_error (a rejected or invalidated token) logs what the
    restart will use, then collector.fatal: flush and exit 1, systemd restarts 10 s later with the store token.
    """
    watch = None
    if cfg.token_store_path:
        in_use = token_source.AccessToken(value=cfg.access_token, source=cfg.token_source,
                                          fingerprint=cfg.token_fp, expires_at=cfg.token_expires_at,
                                          path=cfg.token_store_path)
        watch = token_source.TokenWatch(in_use, cfg.ctid_trader_account_id, cfg.token_store_path,
                                        collector.restart)

    def on_token_error(reason):
        if watch is not None and not collector.shutting_down:
            watch.explain_rejection()
        collector.fatal(reason)

    return watch, on_token_error


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("nats").setLevel(logging.ERROR)

    cfg = load_config()
    sink, bus = make_sinks(cfg)
    log.info("starting %s sink=%s token=%s:%s", cfg.instance, cfg.sink, cfg.token_source, cfg.token_fp)

    def stop():
        if reactor.running:
            reactor.stop()

    collector = Collector(cfg, sink, stop, bus=bus, bus_strict=cfg.sink == "bus")

    def run_timer(func, seconds):
        # An exception in a timer (e.g. a failed send) is fatal, not swallowed.
        call = LoopingCall(func)
        call.start(seconds, now=False).addErrback(
            lambda failure: collector.fatal(f"{func.__name__} failed: {failure.getErrorMessage()}")
        )

    watch, on_token_error = token_handlers(cfg, collector)
    session = CTraderSession(cfg, collector.on_depth, collector.on_spot, collector.fatal,
                             on_token_error=on_token_error)
    # Twisted turns SIGTERM into a reactor stop; mark it as a clean shutdown.
    reactor.addSystemEventTrigger("before", "shutdown", collector.begin_shutdown)
    run_timer(collector.flush, FLUSH_SECONDS)
    if cfg.stall_seconds:
        run_timer(collector.check_stall, min(10, cfg.stall_seconds))
    if watch is not None:
        run_timer(watch.check, token_source.CHECK_SECONDS)
    try:
        session.start()
    finally:
        code = collector.finish()
    return code


if __name__ == "__main__":
    sys.exit(main())

import logging
import time

log = logging.getLogger(__name__)


class OrderBook:
    def __init__(self, symbol_name, start_seq=None):
        self.symbol_name = symbol_name
        self._quotes = {}        # quote id -> (side, price, size)
        # Event counter. Starts at wall-clock microseconds so it keeps rising across
        # restarts (eventId stays unique, eventSeq monotonic per stream).
        self._count = time.time_ns() // 1000 if start_seq is None else start_seq
        self.valid = True

    def apply(self, event):
        """Apply one ProtoOADepthEvent. Returns this event's sequence number."""
        self._count += 1

        for quote_id in event.deletedQuotes:
            self._quotes.pop(quote_id, None)

        for quote in event.newQuotes:
            if quote.HasField("bid"):
                self._quotes[quote.id] = ("bid", quote.bid, quote.size)
            elif quote.HasField("ask"):
                self._quotes[quote.id] = ("ask", quote.ask, quote.size)

        return self._count

    def snapshot(self):
        """Return (bids, asks) as lists of (price, size), best price first."""
        bids = sorted(
            ((price, size) for side, price, size in self._quotes.values() if side == "bid"),
            reverse=True,
        )
        asks = sorted(
            (price, size) for side, price, size in self._quotes.values() if side == "ask"
        )
        return bids, asks
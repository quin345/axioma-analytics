"""Local L2 book + Binance's futures diff-stream synchronisation procedure.

  1. buffer diff events, 2. fetch a REST snapshot (lastUpdateId = L),
  3. drop events with u < L, 4. the first applied event must satisfy U <= L <= u,
  5. every later event must have pu == previous u, otherwise resync.

BookSync is pure (no I/O, no clock) so it is unit-testable offline.
"""
import heapq

from .parse import Row

MAX_BUFFER = 50_000


class LocalBook:
    def __init__(self):
        self.bids = {}
        self.asks = {}

    @classmethod
    def from_snapshot(cls, bids, asks):
        b = cls()
        b.apply(bids, asks)
        return b

    def apply(self, bids, asks):
        for side, levels in ((self.bids, bids), (self.asks, asks)):
            for px, qty in levels:
                if qty == 0:
                    side.pop(px, None)
                else:
                    side[px] = qty

    def top(self, side, n):
        """Best n (price, qty) of 'bid' (descending) or 'ask' (ascending)."""
        if side == "bid":
            return [(p, self.bids[p]) for p in heapq.nlargest(n, self.bids)]
        return [(p, self.asks[p]) for p in heapq.nsmallest(n, self.asks)]


def compare_top(a, b, n=20):
    """Mismatch descriptions between two LocalBooks over the top n levels."""
    out = []
    for side in ("bid", "ask"):
        ta, tb = a.top(side, n), b.top(side, n)
        if ta != tb:
            diff = [i + 1 for i in range(max(len(ta), len(tb)))
                    if (ta[i] if i < len(ta) else None) != (tb[i] if i < len(tb) else None)]
            out.append(f"{side} levels differ at {diff}")
    return out


class BookSync:
    def __init__(self, symbol, levels=5):
        self.symbol = symbol
        self.levels = levels
        self.book = LocalBook()
        self.synced = False
        self.epoch = 0          # bumped on every reset; lets async code detect a resync
        self.last_u = None
        self.snapshot_id = None
        self._awaiting_first = False
        self.buffer = []
        self.gap_reason = None
        self._last_l5 = None    # top-N of the last emitted bn_book_l5 row; None -> next row is emitted
        self.tap = None         # when a list, applied events are appended (drift check)

    def reset(self):
        self.synced = False
        self.epoch += 1
        self.last_u = None
        self._awaiting_first = False
        self._last_l5 = None
        self.tap = None

    def on_event(self, ev):
        """Returns (status, applied) with status in buffered|applied|dropped|gap."""
        if not self.synced:
            self.buffer.append(ev)
            if len(self.buffer) > MAX_BUFFER:
                del self.buffer[:len(self.buffer) // 2]
            return "buffered", None
        if self._awaiting_first:
            if ev.u < self.snapshot_id:
                return "dropped", None
            if ev.U > self.snapshot_id:
                return self._gap(ev, f"first event U={ev.U} > lastUpdateId={self.snapshot_id}")
            self._awaiting_first = False
        elif ev.pu != self.last_u:
            return self._gap(ev, f"pu={ev.pu} != previous u={self.last_u}")
        self.book.apply(ev.bids, ev.asks)
        self.last_u = ev.u
        if self.tap is not None:
            self.tap.append(ev)
        return "applied", self.l5_row(ev)

    def _gap(self, ev, why):
        self.reset()
        self.buffer = [ev]
        self.gap_reason = why
        return "gap", None

    def load_snapshot(self, last_update_id, bids, asks):
        """Install a REST snapshot and replay buffered events.

        Returns (ok, l5_rows). ok False -> snapshot too old or chain broke: fetch again.
        """
        self.book = LocalBook.from_snapshot(bids, asks)
        self.snapshot_id = last_update_id
        self.last_u = last_update_id
        self.synced = True
        self._awaiting_first = True
        self._last_l5 = None
        pending, self.buffer = self.buffer, []
        rows = []
        for i, ev in enumerate(pending):
            status, row = self.on_event(ev)
            if status == "gap":
                self.buffer = pending[i:]   # later snapshots can still use these
                return False, rows
            if row is not None:
                rows.append(row)
        return True, rows

    def start_tap(self):
        self.tap = []

    def stop_tap(self):
        t, self.tap = self.tap, None
        return t or []

    def l5_row(self, ev):
        """bn_book_l5 row after applying ev, or None if the top-N prices/qtys equal the last emitted row
        (the first row after a (re)sync is always emitted)."""
        n = self.levels
        bids, asks = self.book.top("bid", n), self.book.top("ask", n)
        key = (tuple(bids), tuple(asks))
        if key == self._last_l5:
            return None
        self._last_l5 = key
        cols = {"event_ts": ev.E * 1000, "recv_ts": ev.recv_us, "final_update_id": ev.u}
        for side, lv in (("bid", bids), ("ask", asks)):
            for i, (px, qty) in enumerate(lv, 1):
                cols[f"{side}_px_{i}"] = px
                cols[f"{side}_qty_{i}"] = qty
        cols["bid_qty_sum_5"] = sum(q for _, q in bids)
        cols["ask_qty_sum_5"] = sum(q for _, q in asks)
        if bids and asks:
            (bp, bq), (ap, aq) = bids[0], asks[0]
            cols["mid"] = (bp + ap) / 2
            if bq + aq > 0:
                cols["microprice"] = (ap * bq + bp * aq) / (bq + aq)
        return Row("bn_book_l5", {"symbol": self.symbol}, cols, ev.T * 1000)


def shadow_from_snapshot(last_update_id, bids, asks, tapped):
    """Replay events applied since a snapshot was requested on top of that snapshot.

    Returns (LocalBook, final_u) or None if the snapshot cannot be aligned.
    """
    book = LocalBook.from_snapshot(bids, asks)
    last = last_update_id
    first = True
    for ev in tapped:
        if ev.u <= last_update_id:
            continue
        if first:
            if ev.pu > last_update_id:
                return None
            first = False
        book.apply(ev.bids, ev.asks)
        last = ev.u
    return book, last

"""Websocket connections, book synchronisation and drift checks."""
import asyncio
import random
import time

import requests
from websockets.asyncio.client import connect

from . import log
from .book import BookSync, compare_top, shadow_from_snapshot
from .parse import parse_message, _levels
from .schema import TABLES


class Fatal(Exception):
    """Unrecoverable (or failing too long): the process exits 1 and systemd restarts it."""


class Stall(Exception):
    pass


def ensure_schema(cfg, retry_for=300.0):
    """CREATE TABLE IF NOT EXISTS for every bn_* table; waits for QuestDB to come up."""
    end = time.monotonic() + retry_for
    delay = 1.0
    for name, ddl in TABLES.items():
        while True:
            try:
                r = requests.get(cfg.questdb_http + "/exec", params={"query": ddl}, timeout=15)
                body = r.json()
                if r.status_code == 200 and "error" not in body:
                    break
                raise RuntimeError(body.get("error", r.text[:200]))
            except Exception as e:
                if time.monotonic() > end:
                    raise Fatal(f"cannot create {name}: {e!r}")
                log.warn("schema setup failed, retrying", table=name, err=repr(e))
                time.sleep(delay)
                delay = min(delay * 2, 15)
    log.info("schema ready", tables=list(TABLES))


def fetch_snapshot(cfg, symbol):
    r = requests.get(cfg.rest_url + "/fapi/v1/depth", params={"symbol": symbol, "limit": 1000}, timeout=10)
    recv_us = time.time_ns() // 1000
    r.raise_for_status()
    return r.json(), recv_us


class Collector:
    def __init__(self, cfg, sink):
        self.cfg = cfg
        self.sink = sink       # outputs.Outputs (QuestDB sink and/or bus)
        self.syncs = {s: BookSync(s, cfg.book_levels) for s in cfg.symbols}
        self.last_depth = {}
        self._last_err_log = 0.0
        self.drift_results = []

    # -- websocket plumbing -------------------------------------------------
    def streams(self, kind):
        out = []
        for s in self.cfg.symbols:
            s = s.lower()
            out += ([f"{s}@depth@100ms", f"{s}@bookTicker"] if kind == "public"
                    else [f"{s}@aggTrade", f"{s}@markPrice@1s"])
        return out

    async def run_ws(self, name, url, handler, watch_depth):
        cfg = self.cfg
        last_ok = time.monotonic()
        attempt = 0
        syms = ",".join(cfg.symbols)
        while True:
            started = None
            reason = "closed"
            try:
                full = f"{url}?streams={'/'.join(self.streams(name))}"
                async with connect(full, max_size=2 ** 22, open_timeout=15,
                                   ping_interval=20, ping_timeout=30) as ws:
                    started = last_msg = time.monotonic()
                    for s in cfg.symbols:
                        self.last_depth[s] = started
                    self.sink.event(syms, "connect", name)
                    while True:
                        now = time.monotonic()
                        if now - started > cfg.max_conn_age_s:
                            reason = "max connection age"
                            break
                        if now - last_msg > cfg.stall_s:
                            raise Stall(f"{name}: no message for {cfg.stall_s:.0f}s")
                        if watch_depth:
                            for s, t in self.last_depth.items():
                                if now - t > cfg.stall_s:
                                    raise Stall(f"{name}: no depth for {s} for {cfg.stall_s:.0f}s")
                        try:
                            raw = await asyncio.wait_for(ws.recv(), 5)
                        except asyncio.TimeoutError:
                            continue
                        recv_ns = time.time_ns()
                        last_msg = last_ok = time.monotonic()
                        self._handle(handler, raw, recv_ns)
            except Fatal:
                raise
            except Stall as e:
                reason = str(e)
                self.sink.event(syms, "stall", reason)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                reason = repr(e)
                self.sink.event(syms, "error", f"{name} connection: {reason}")
            self.sink.event(syms, "disconnect", f"{name}: {reason}")
            if name == "public":
                for sy in self.syncs.values():
                    sy.reset()
                    sy.buffer = []
            now = time.monotonic()
            if started is not None and now - started > 10:
                attempt = 0   # that connection was healthy; start the backoff over
            if now - last_ok > cfg.fatal_after_s:
                raise Fatal(f"{name}: no data for {now - last_ok:.0f}s, reconnects failing")
            attempt += 1
            delay = min(60.0, 2.0 ** min(attempt, 6) / 2) * random.uniform(0.5, 1.5)
            if reason == "max connection age":
                delay = 0.0
            await asyncio.sleep(delay)

    def _handle(self, handler, raw, recv_ns):
        try:
            handler(raw, recv_ns)
        except Exception as e:  # one bad message must not kill the connection
            now = time.monotonic()
            if now - self._last_err_log > 10:
                self._last_err_log = now
                self.sink.event(",".join(self.cfg.symbols), "error", f"bad message {e!r}: {str(raw)[:200]}")

    def on_public(self, raw, recv_ns):
        p = parse_message(raw, recv_ns)
        if p.kind is None or p.symbol not in self.syncs:
            return
        if p.kind != "depth":
            self.sink.market(raw, recv_ns, p.rows)
            return
        # depth diffs are not stored (no bn_depth_update): they only keep the local book in sync
        self.last_depth[p.symbol] = time.monotonic()
        status, row = self.syncs[p.symbol].on_event(p.depth)
        if status == "applied":
            if row is not None:        # None: top 5 unchanged since the last emitted row
                self.sink.l5(row)
        elif status == "gap":
            self.sink.event(p.symbol, "resync", self.syncs[p.symbol].gap_reason)

    def on_market(self, raw, recv_ns):
        p = parse_message(raw, recv_ns)
        if p.kind is not None and p.symbol in self.syncs:
            self.sink.market(raw, recv_ns, p.rows)

    # -- book maintenance ----------------------------------------------------
    async def run_book(self, sym):
        cfg = self.cfg
        sync = self.syncs[sym]
        last_synced = next_drift = time.monotonic()
        next_drift += cfg.snapshot_interval_s
        fails = 0
        while True:
            now = time.monotonic()
            if sync.synced:
                last_synced = now
                fails = 0
                if now >= next_drift:
                    next_drift = now + cfg.snapshot_interval_s
                    await self.drift_check(sym)
                await asyncio.sleep(0.2)
                continue
            if now - last_synced > cfg.fatal_after_s:
                raise Fatal(f"{sym}: book not in sync for {now - last_synced:.0f}s")
            if not sync.buffer:      # official procedure: buffer diffs before the snapshot
                await asyncio.sleep(0.1)
                continue
            try:
                await self.sync_once(sym)
                fails = 0
            except Exception as e:
                fails += 1
                self.sink.event(sym, "error", f"snapshot failed: {e!r}")
                await asyncio.sleep(min(30.0, 2.0 ** fails) * random.uniform(0.5, 1.5))

    async def sync_once(self, sym):
        sync = self.syncs[sym]
        snap, recv_us = await asyncio.to_thread(fetch_snapshot, self.cfg, sym)
        L = int(snap["lastUpdateId"])
        ok, rows = sync.load_snapshot(L, _levels(snap["bids"]), _levels(snap["asks"]))
        if not ok:
            log.warn("snapshot did not align with buffered diffs, refetching", symbol=sym, last_update_id=L,
                     reason=sync.gap_reason)
            await asyncio.sleep(0.3)
            return
        self.sink.snapshot(sym, snap, recv_us)
        self.sink.l5_many(rows)
        self.sink.event(sym, "snapshot", f"synced lastUpdateId={L} replayed={len(rows)}")

    async def drift_check(self, sym):
        """Compare the top 20 levels of a fresh REST snapshot with the local book."""
        sync = self.syncs[sym]
        epoch = sync.epoch
        sync.start_tap()
        try:
            snap, recv_us = await asyncio.to_thread(fetch_snapshot, self.cfg, sym)
        except Exception as e:
            sync.stop_tap()
            self.sink.event(sym, "error", f"drift snapshot failed: {e!r}")
            return
        if sync.epoch != epoch or not sync.synced:
            return  # a resync happened meanwhile; nothing to compare
        L = int(snap["lastUpdateId"])
        self.sink.snapshot(sym, snap, recv_us)
        bids, asks = _levels(snap["bids"]), _levels(snap["asks"])
        # The snapshot can be ahead of our book by a few in-flight diffs: keep tapping
        # and retry for up to 3 s until the local book has caught up to the snapshot.
        shadow = None
        for _ in range(30):
            shadow = shadow_from_snapshot(L, bids, asks, sync.tap or [])
            if shadow is None or shadow[1] <= sync.last_u or sync.epoch != epoch:
                break
            await asyncio.sleep(0.1)
        sync.stop_tap()
        if sync.epoch != epoch:
            return
        if shadow is None or shadow[1] != sync.last_u:
            detail = f"inconclusive: snapshot {L} not alignable with local u={sync.last_u}"
        else:
            mism = compare_top(sync.book, shadow[0], 20)
            detail = f"mismatch at u={sync.last_u}: " + "; ".join(mism) if mism else \
                f"ok top20 match at u={sync.last_u} (snapshot {L})"
        self.drift_results.append(detail)
        self.sink.event(sym, "drift", detail)

//! The synchronous heart of the collector (Collector.on_public / on_market / the sync part of
//! sync_once in binance_collector/collector.py and the BusSink of outputs.py). No I/O and an
//! injectable clock, so the live binary and the replay/equivalence tool run the same code.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::{Arc, Mutex};

use crate::book::{BookSync, L5Row, Status};
use crate::bus::{Outbox, Publish};
use crate::event::{self, Event};
use crate::log::{self, V};
use crate::parse::{parse_message, Parsed, Snapshot};

pub struct SymState {
    pub sync: BookSync,
    /// monotonic seconds of the last depth diff
    pub last_depth: f64,
}

pub type Wall = Arc<dyn Fn() -> i64 + Send + Sync>;
pub type Mono = Arc<dyn Fn() -> f64 + Send + Sync>;

pub struct Core {
    pub symbols: Vec<String>,
    pub syms_joined: String,
    pub books: HashMap<String, Mutex<SymState>>,
    pub md: Arc<Outbox>,
    pub ops: Arc<Outbox>,
    pub bus_errors: AtomicU64,
    /// wall clock, microseconds (collector event timestamps)
    pub wall_us: Wall,
    /// monotonic seconds (rate limits, stall detection)
    pub mono: Mono,
    pub log_events: bool,
    last_bad_msg: Mutex<Option<f64>>,
    last_bus_err_log: Mutex<Option<f64>>,
}

impl Core {
    pub fn new(symbols: &[String], levels: usize, md: Arc<Outbox>, ops: Arc<Outbox>, wall_us: Wall, mono: Mono, log_events: bool) -> Self {
        let now = mono();
        let books = symbols
            .iter()
            .map(|s| (s.clone(), Mutex::new(SymState { sync: BookSync::new(s, levels), last_depth: now })))
            .collect();
        Core {
            symbols: symbols.to_vec(),
            syms_joined: symbols.join(","),
            books,
            md,
            ops,
            bus_errors: AtomicU64::new(0),
            wall_us,
            mono,
            log_events,
            last_bad_msg: Mutex::new(None),
            last_bus_err_log: Mutex::new(None),
        }
    }

    /// BOOK_LEVELS_STORED for every book (> 5 adds binance.book_l20; 5 = off, the default).
    pub fn set_levels_stored(&self, n: usize) {
        for st in self.books.values() {
            st.lock().unwrap().sync.levels_stored = n;
        }
    }

    fn fail(&self, what: &str, res: Publish) {
        if let Publish::Invalid(_) = res {
            let n = self.bus_errors.fetch_add(1, Relaxed) + 1;
            let now = (self.mono)();
            let mut g = self.last_bus_err_log.lock().unwrap();
            if g.is_none_or(|t| now - t > 10.0) {
                *g = Some(now);
                log::error("bus publish failed", &[("what", V::S(what)), ("err", V::S("ValueError(Out of range float values are not JSON compliant)")), ("errors", V::I(n as i64))]);
            }
        }
    }

    pub fn market(&self, ev: &Event, recv_us: i64) {
        let r = self.md.publish(ev, recv_us);
        self.fail("market", r);
    }

    pub fn l5(&self, row: &L5Row) {
        let r = self.md.publish(&event::book_l5(row), row.recv_us);
        self.fail("book_l5", r);
    }

    pub fn l20(&self, row: &L5Row) {
        let r = self.md.publish(&event::book_l20(row), row.recv_us);
        self.fail("book_l20", r);
    }

    fn drain_l20(&self, sync: &mut crate::book::BookSync) {
        if sync.has_l20() {
            for r in sync.take_l20() {
                self.l20(&r);
            }
        }
    }

    pub fn snapshot(&self, sym: &str, snap: &Snapshot, recv_us: i64) {
        let r = self.md.publish(&event::depth_snapshot(sym, snap, recv_us), recv_us);
        self.fail("snapshot", r);
    }

    /// Outputs.event: one timestamp, logged (no QuestDB sink) and published to OPS.
    pub fn event(&self, symbol: &str, kind: &str, detail: &str) {
        let at_us = (self.wall_us)();
        if self.log_events {
            log::info("event", &[("symbol", V::S(symbol)), ("kind", V::S(kind)), ("detail", V::S(detail))]);
        }
        let r = self.ops.publish(&event::collector_event(symbol, kind, detail, at_us), at_us);
        self.fail("event", r);
    }

    /// Collector._handle: a bad message must not kill the connection; reported at most every 10 s.
    pub fn handle(&self, public: bool, raw: &str, recv_ns: i64) {
        let r = if public { self.on_public(raw, recv_ns) } else { self.on_market(raw, recv_ns) };
        if let Err(e) = r {
            let now = (self.mono)();
            let report = {
                let mut g = self.last_bad_msg.lock().unwrap();
                if g.is_none_or(|t| now - t > 10.0) {
                    *g = Some(now);
                    true
                } else {
                    false
                }
            };
            if report {
                let head: String = raw.chars().take(200).collect();
                self.event(&self.syms_joined, "error", &format!("bad message {}: {}", e, head));
            }
        }
    }

    pub fn on_public(&self, raw: &str, recv_ns: i64) -> Result<(), String> {
        let recv_us = recv_ns.div_euclid(1000);
        match parse_message(raw, recv_us)? {
            Parsed::Ignored => {}
            Parsed::Market(ev) => {
                if self.books.contains_key(&ev.symbol) {
                    self.market(&ev, recv_us);
                }
            }
            Parsed::Global(ev) => self.market(&ev, recv_us),
            Parsed::Depth(sym, ev) => {
                // depth diffs are not published: they only keep the local book in sync
                let Some(st) = self.books.get(&sym) else { return Ok(()) };
                let mut g = st.lock().unwrap();
                g.last_depth = (self.mono)();
                match g.sync.on_event(ev) {
                    Status::Applied(Some(row)) => self.l5(&row),
                    Status::Gap => {
                        let why = g.sync.gap_reason.clone().unwrap_or_default();
                        self.event(&sym, "resync", &why);
                    }
                    _ => {}
                }
                self.drain_l20(&mut g.sync);
            }
        }
        Ok(())
    }

    pub fn on_market(&self, raw: &str, recv_ns: i64) -> Result<(), String> {
        let recv_us = recv_ns.div_euclid(1000);
        match parse_message(raw, recv_us)? {
            Parsed::Market(ev) => {
                if self.books.contains_key(&ev.symbol) {
                    self.market(&ev, recv_us);
                }
            }
            // tradingSession (subscribed only with BN_TRADING_SESSION=1)
            Parsed::Global(ev) => self.market(&ev, recv_us),
            _ => {}
        }
        Ok(())
    }

    /// The synchronous part of sync_once: install the snapshot, publish it, the replayed rows and the
    /// "snapshot" event. Returns false (nothing published) when it did not align with the buffer.
    pub fn apply_snapshot(&self, sym: &str, snap: &Snapshot, recv_us: i64) -> bool {
        let Some(st) = self.books.get(sym) else { return false };
        let mut g = st.lock().unwrap();
        let l = snap.last_update_id;
        let (ok, rows) = g.sync.load_snapshot(l, &snap.bids, &snap.asks);
        if !ok {
            let reason = g.sync.gap_reason.clone();
            drop(g);
            log::warn(
                "snapshot did not align with buffered diffs, refetching",
                &[("symbol", V::S(sym)), ("last_update_id", V::I(l)), ("reason", reason.map(V::Str).unwrap_or(V::Null))],
            );
            return false;
        }
        self.snapshot(sym, snap, recv_us);
        for r in &rows {
            self.l5(r);
        }
        self.drain_l20(&mut g.sync);
        self.event(sym, "snapshot", &format!("synced lastUpdateId={} replayed={}", l, rows.len()));
        true
    }

    /// After a public-connection disconnect: every book must resync from scratch.
    pub fn reset_books(&self) {
        for st in self.books.values() {
            let mut g = st.lock().unwrap();
            g.sync.reset();
            g.sync.buffer.clear();
        }
    }

    pub fn touch_depth(&self, now: f64) {
        for st in self.books.values() {
            st.lock().unwrap().last_depth = now;
        }
    }

    /// stats(): md_*, ops_*, bus_errors (the keys of the Python "sink stats" line in bus mode).
    pub fn stats(&self) -> Vec<(String, V<'static>)> {
        let mut v = self.md.metrics.snapshot("md_");
        v.extend(self.ops.metrics.snapshot("ops_"));
        v.push(("bus_errors".into(), V::I(self.bus_errors.load(Relaxed) as i64)));
        v
    }
}

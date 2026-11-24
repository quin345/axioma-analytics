//! The synchronous heart of the collector: main.py Collector.on_depth / on_spot / check_stall and
//! bus_sink.py BusSink.send / send_spot. No I/O and injectable clocks, so the live binary and the
//! replay/equivalence tool (ct-replay) run the same code.

use std::collections::HashMap;
use std::sync::Arc;

use crate::aggregate::build_aggregate;
use crate::book::OrderBook;
use crate::bus::{Outbox, Publish};
use crate::event::{self, DepthRecord, Num};
use crate::log::{self, V};
use crate::proto::{ProtoOaDepthEvent, ProtoOaSpotEvent};
use crate::pynum::{iso_us, utc_from_ms};

pub type Wall = Box<dyn Fn() -> i64 + Send>;
pub type Mono = Box<dyn Fn() -> f64 + Send>;

pub struct Core {
    pub broker: String,
    pub account: i64,
    account_s: String,
    /// symbol name -> book
    books: HashMap<String, OrderBook>,
    /// symbol name -> latest exchange timestamp (ms) from spot events
    last_spot_ts: HashMap<String, i64>,
    /// monotonic s of the last spot event
    pub last_spot: Option<f64>,
    /// monotonic s of the last depth event (or the first spot event)
    pub last_depth: Option<f64>,
    /// symbolId -> last spot seq (starts at wall-clock us, like eventSeq)
    spot_seq: HashMap<i64, i64>,
    pub depth: Arc<Outbox>,
    pub spot: Arc<Outbox>,
    /// wall clock, microseconds (time.time_ns() // 1000)
    pub wall_us: Wall,
    /// monotonic seconds (stall detection)
    pub mono: Mono,
    /// messages that could not be encoded (NaN/Infinity; Python logs "bus: cannot publish")
    pub bus_errors: u64,
    pub log_warnings: bool,
}

impl Core {
    pub fn new(broker: &str, account: i64, depth: Arc<Outbox>, spot: Arc<Outbox>, wall_us: Wall, mono: Mono) -> Self {
        Core {
            broker: broker.to_string(),
            account,
            account_s: account.to_string(),
            books: HashMap::new(),
            last_spot_ts: HashMap::new(),
            last_spot: None,
            last_depth: None,
            spot_seq: HashMap::new(),
            depth,
            spot,
            wall_us,
            mono,
            bus_errors: 0,
            log_warnings: true,
        }
    }

    fn publish(&mut self, ob: &Outbox, ev: &event::Event, recv_us: i64, what: &str) {
        if let Publish::Invalid(_) = ob.publish(ev, recv_us) {
            self.bus_errors += 1;
            log::error(
                &format!("bus: cannot publish {} {}: ValueError('Out of range float values are not JSON compliant')", what, ev.key),
                &[],
            );
        }
    }

    /// Collector.on_spot + BusSink.send_spot.
    pub fn on_spot(&mut self, ev: &ProtoOaSpotEvent, symbol_name: &str) {
        let recv_us = (self.wall_us)();
        // proto2 default: an absent timestamp reads as 0 in Python
        self.last_spot_ts.insert(symbol_name.to_string(), ev.timestamp.unwrap_or(0));
        let now = (self.mono)();
        self.last_spot = Some(now);
        if self.last_depth.is_none() {
            self.last_depth = Some(now);
        }
        // skipped without a timestamp: ts_exch is required
        let ts = match ev.timestamp {
            Some(t) if t != 0 => t,
            _ => return,
        };
        let sid = ev.symbol_id;
        let seq = match self.spot_seq.get(&sid) {
            Some(s) => *s,
            None => (self.wall_us)(),
        } + 1;
        self.spot_seq.insert(sid, seq);
        let e = event::spot(&self.broker, &self.account_s, &sid.to_string(), seq, ts, ev.bid.map(Num::I), ev.ask.map(Num::I));
        let ob = self.spot.clone();
        self.publish(&ob, &e, recv_us, "spot");
    }

    /// Collector.on_depth + BusSink.send. Err(reason) is what Python would raise (fatal).
    pub fn on_depth(&mut self, ev: &ProtoOaDepthEvent, symbol_name: &str) -> Result<(), String> {
        let recv_us = (self.wall_us)(); // D5: receipt time, taken first
        self.last_depth = Some((self.mono)());
        if !self.books.contains_key(symbol_name) {
            let start = (self.wall_us)();
            self.books.insert(symbol_name.to_string(), OrderBook::new(start));
        }
        let book = self.books.get_mut(symbol_name).expect("book");
        let seq = book.apply(ev);
        let Some(&exchange_ts) = self.last_spot_ts.get(symbol_name) else {
            if self.log_warnings {
                log::warn(&format!("{}: no spot timestamp yet, skipping depth event", symbol_name), &[]);
            }
            return Ok(());
        };
        let (bids, asks) = book.snapshot();
        let valid = book.valid;
        let agg = build_aggregate(&bids, &asks);
        let utc = utc_from_ms(exchange_ts).map_err(|e| format!("ValueError: {}", e))?;
        let (ts, date) = (utc.isoformat(), utc.date());
        let conv = |l: &[(u64, u64)]| l.iter().map(|&(p, s)| (Num::I(p), Num::I(s))).collect::<Vec<_>>();
        let (b, a) = (conv(&bids), conv(&asks));
        let recv = iso_us(recv_us);
        let sid = ev.symbol_id.to_string();
        let rec = DepthRecord {
            account: &self.account_s,
            symbol_id: &sid,
            seq,
            timestamp: &ts,
            date: &date,
            agg: &agg,
            broker: &self.broker,
            valid,
            bids: &b,
            asks: &a,
            ts_recv: Some(&recv),
        };
        let e = event::depth(&rec, exchange_ts);
        let ob = self.depth.clone();
        self.publish(&ob, &e, recv_us, "depth");
        Ok(())
    }

    /// Collector.check_stall: Some(reason) if the spot stream is alive but no depth event arrived for
    /// stall_seconds (0 = off).
    pub fn check_stall(&self, stall_seconds: i64) -> Option<String> {
        if stall_seconds == 0 {
            return None;
        }
        let limit = stall_seconds as f64;
        let (last_spot, last_depth) = (self.last_spot?, self.last_depth?);
        let now = (self.mono)();
        if now - last_spot < limit && now - last_depth > limit {
            return Some(format!("No depth event for {:.0}s while spots are flowing", now - last_depth));
        }
        None
    }

    /// The "bus stats" line: connected, depth_*, spot_*, bus_errors.
    pub fn stats(&self, connected: bool) -> Vec<(String, V<'static>)> {
        let mut v: Vec<(String, V<'static>)> = vec![("connected".into(), V::B(connected))];
        v.extend(self.depth.metrics.snapshot("depth_"));
        v.extend(self.spot.metrics.snapshot("spot_"));
        v.push(("bus_errors".into(), V::I(self.bus_errors as i64)));
        v
    }
}

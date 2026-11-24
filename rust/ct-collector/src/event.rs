//! Event types, subjects and the envelope v1 wire format for ctrader.depth / ctrader.spot
//! (dataplane/adapters.py ctrader_depth / ctrader_spot, dataplane/types.py, dataplane/envelope.py).
//! Payloads are encoded once, in Python's key order and number formatting, so the bytes on the bus
//! equal what the Python collector publishes.

use crate::aggregate::Agg;
use crate::pyjson::{write_f64, write_i64, write_str};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Kind {
    Depth,
    Spot,
}

impl Kind {
    pub fn type_name(self) -> &'static str {
        match self {
            Kind::Depth => "ctrader.depth",
            Kind::Spot => "ctrader.spot",
        }
    }
}

/// One message to publish (= dataplane.adapters.Event plus its subject).
#[derive(Clone, Debug, PartialEq)]
pub struct Event {
    pub kind: Kind,
    pub key: String,
    pub subject: String,
    /// The payload object, already JSON-encoded (Python compact form).
    pub payload: Vec<u8>,
    pub ts_exch: Option<i64>,
    pub ts_event: Option<i64>,
    pub ts_exch_src: Option<&'static str>,
    /// The payload held a NaN/Infinity: json.dumps(allow_nan=False) raises in Python, so the message
    /// is not published (logged as a bus error), but it still consumes a pseq.
    pub nonfinite: bool,
}

impl Event {
    /// JetStream Nats-Msg-Id: "<type>:<key>".
    pub fn msg_id(&self) -> String {
        format!("{}:{}", self.kind.type_name(), self.key)
    }
}

/// dataplane.types.token: everything outside [A-Za-z0-9_-] becomes "_" (one per character);
/// an empty token is "_".
pub fn token(s: &str) -> String {
    let mut out: String = s.chars().map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' }).collect();
    if out.is_empty() {
        out.push('_');
    }
    out
}

/// md.ctrader.<kind>.<broker>.<account>.<symbolId>
pub fn subject(kind: Kind, broker: &str, account: &str, symbol_id: &str) -> String {
    let kind_s = match kind {
        Kind::Depth => "depth",
        Kind::Spot => "spot",
    };
    format!("md.ctrader.{}.{}.{}.{}", kind_s, token(broker), token(account), token(symbol_id))
}

/// A number as the Python collector holds it: cTrader's raw integers, or floats (the golden sample).
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Num {
    I(u64),
    F(f64),
}

/// Builds a JSON object in insertion order, Python compact separators.
pub struct Obj {
    buf: Vec<u8>,
    first: bool,
    pub nonfinite: bool,
}

impl Default for Obj {
    fn default() -> Self {
        Self::new()
    }
}

impl Obj {
    pub fn new() -> Self {
        let mut buf = Vec::with_capacity(512);
        buf.push(b'{');
        Obj { buf, first: true, nonfinite: false }
    }

    fn key(&mut self, k: &str) {
        if !self.first {
            self.buf.push(b',');
        }
        self.first = false;
        write_str(&mut self.buf, k);
        self.buf.push(b':');
    }

    pub fn str(&mut self, k: &str, v: &str) -> &mut Self {
        self.key(k);
        write_str(&mut self.buf, v);
        self
    }

    pub fn int(&mut self, k: &str, v: i64) -> &mut Self {
        self.key(k);
        write_i64(&mut self.buf, v);
        self
    }

    fn raw_float(&mut self, v: f64) {
        if write_f64(&mut self.buf, v).is_err() {
            self.nonfinite = true;
            self.buf.extend_from_slice(b"null");
        }
    }

    pub fn float(&mut self, k: &str, v: f64) -> &mut Self {
        self.key(k);
        self.raw_float(v);
        self
    }

    pub fn opt_float(&mut self, k: &str, v: Option<f64>) -> &mut Self {
        self.key(k);
        match v {
            Some(x) => self.raw_float(x),
            None => self.buf.extend_from_slice(b"null"),
        }
        self
    }

    pub fn boolean(&mut self, k: &str, v: bool) -> &mut Self {
        self.key(k);
        self.buf.extend_from_slice(if v { b"true" } else { b"false" });
        self
    }

    fn num(&mut self, n: Num) {
        match n {
            Num::I(i) => self.buf.extend_from_slice(i.to_string().as_bytes()),
            Num::F(f) => self.raw_float(f),
        }
    }

    /// [[price, size], ...] (json.dumps of the collector's tuples: ints stay ints)
    pub fn levels(&mut self, k: &str, lv: &[(Num, Num)]) -> &mut Self {
        self.key(k);
        self.buf.push(b'[');
        for (i, (p, q)) in lv.iter().enumerate() {
            if i > 0 {
                self.buf.push(b',');
            }
            self.buf.push(b'[');
            self.num(*p);
            self.buf.push(b',');
            self.num(*q);
            self.buf.push(b']');
        }
        self.buf.push(b']');
        self
    }

    pub fn finish(mut self) -> (Vec<u8>, bool) {
        self.buf.push(b'}');
        (self.buf, self.nonfinite)
    }
}

/// The record main.on_depth builds (aggregate fields + bids + asks [+ ts_recv]).
pub struct DepthRecord<'a> {
    pub account: &'a str,
    pub symbol_id: &'a str,
    pub seq: i64,
    /// aggregate._iso_utc(timestamp_ms) / _date_utc(timestamp_ms)
    pub timestamp: &'a str,
    pub date: &'a str,
    pub agg: &'a Agg,
    pub broker: &'a str,
    pub valid: bool,
    pub bids: &'a [(Num, Num)],
    pub asks: &'a [(Num, Num)],
    /// bus_sink.iso_us(recv_us): added by the collector whenever a bus is configured
    pub ts_recv: Option<&'a str>,
}

/// ctrader.depth: the record verbatim (same keys, order and value types); key = eventId,
/// ts_exch = the last spot timestamp in us, ts_exch_src "last_spot".
pub fn depth(r: &DepthRecord, timestamp_ms: i64) -> Event {
    let event_id = format!("{}-{}-{}", r.account, r.symbol_id, r.seq);
    let a = r.agg;
    let mut o = Obj::new();
    o.str("eventId", &event_id)
        .str("timestamp", r.timestamp)
        .int("eventSeq", r.seq)
        .str("eventDate", r.date)
        .float("total_bid", a.total_bid)
        .float("total_ask", a.total_ask)
        .opt_float("best_bid", a.best_bid)
        .opt_float("best_ask", a.best_ask)
        .float("imbalance", a.imbalance)
        .opt_float("imbalance_ratio", a.imbalance_ratio)
        .opt_float("vwap_bid", a.vwap_bid)
        .opt_float("vwap_ask", a.vwap_ask)
        .opt_float("vwap_spread", a.vwap_spread)
        .opt_float("rel_spread", a.rel_spread)
        .opt_float("rel_vwap_spread", a.rel_vwap_spread)
        .str("broker", r.broker)
        .str("ctidTraderAccountId", r.account)
        .str("symbolId", r.symbol_id)
        .boolean("valid", r.valid)
        .levels("bids", r.bids)
        .levels("asks", r.asks);
    if let Some(t) = r.ts_recv {
        o.str("ts_recv", t);
    }
    let (payload, nonfinite) = o.finish();
    Event {
        kind: Kind::Depth,
        subject: subject(Kind::Depth, r.broker, r.account, r.symbol_id),
        key: event_id,
        payload,
        ts_exch: Some(timestamp_ms * 1000),
        ts_event: None,
        ts_exch_src: Some("last_spot"),
        nonfinite,
    }
}

/// ctrader.spot (adapters.ctrader_spot): bid/ask as floats (None when the side is absent).
pub fn spot(broker: &str, account: &str, symbol_id: &str, seq: i64, timestamp_ms: i64, bid: Option<Num>, ask: Option<Num>) -> Event {
    let mut o = Obj::new();
    o.str("broker", broker).str("account", account).str("symbol_id", symbol_id).int("seq", seq);
    let f = |n: Option<Num>| n.map(|x| match x {
        Num::I(i) => i as f64,
        Num::F(f) => f,
    });
    o.opt_float("bid", f(bid)).opt_float("ask", f(ask));
    let (payload, nonfinite) = o.finish();
    Event {
        kind: Kind::Spot,
        subject: subject(Kind::Spot, broker, account, symbol_id),
        key: format!("{}-{}-{}-{}", account, symbol_id, timestamp_ms, seq),
        payload,
        ts_exch: Some(timestamp_ms * 1000),
        ts_event: None,
        ts_exch_src: None,
        nonfinite,
    }
}

/// Encode one envelope v1 (dataplane.envelope.Envelope.to_bytes) into `out`.
/// `src_run` is the precomputed src/run/pseq-key fragment of the publisher (see src_run_fragment).
pub fn encode_envelope(out: &mut Vec<u8>, ev: &Event, src_run: &[u8], pseq: u64, ts_recv: i64, ts_pub: i64) {
    out.reserve(ev.payload.len() + ev.key.len() + src_run.len() + 180);
    out.extend_from_slice(b"{\"v\":1,\"type\":\"");
    out.extend_from_slice(ev.kind.type_name().as_bytes());
    out.extend_from_slice(b"\",\"sv\":1,\"key\":");
    write_str(out, &ev.key);
    out.extend_from_slice(src_run);
    write_i64(out, pseq as i64);
    out.extend_from_slice(b",\"ts_exch\":");
    opt_int(out, ev.ts_exch);
    if let Some(s) = ev.ts_exch_src {
        out.extend_from_slice(b",\"ts_exch_src\":");
        write_str(out, s);
    }
    out.extend_from_slice(b",\"ts_event\":");
    opt_int(out, ev.ts_event);
    out.extend_from_slice(b",\"ts_recv\":");
    write_i64(out, ts_recv);
    out.extend_from_slice(b",\"ts_pub\":");
    write_i64(out, ts_pub);
    out.extend_from_slice(b",\"payload\":");
    out.extend_from_slice(&ev.payload);
    out.push(b'}');
}

/// The constant middle part of every envelope of one publisher: ,"src":SRC,"run":RUN,"pseq":
pub fn src_run_fragment(src: &str, run: &str) -> Vec<u8> {
    let mut v = Vec::with_capacity(src.len() + run.len() + 32);
    v.extend_from_slice(b",\"src\":");
    write_str(&mut v, src);
    v.extend_from_slice(b",\"run\":");
    write_str(&mut v, run);
    v.extend_from_slice(b",\"pseq\":");
    v
}

fn opt_int(out: &mut Vec<u8>, v: Option<i64>) {
    match v {
        Some(x) => write_i64(out, x),
        None => out.extend_from_slice(b"null"),
    }
}

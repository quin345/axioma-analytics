//! Event types, subjects and the envelope v1 wire format (dataplane/envelope.py, dataplane/types.py,
//! dataplane/adapters.py). Payloads are encoded once, at the source, in Python's key order and
//! number formatting, so the bytes on the bus equal what the Python collector publishes.

use crate::pyjson::{write_f64, write_i64, write_str};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Kind {
    BookTicker,
    AggTrade,
    MarkPrice,
    DepthSnapshot,
    BookL5,
    CollectorEvent,
    /// `<symbol>@forceOrder` liquidation snapshot (table bn_force_order)
    ForceOrder,
    /// `tradingSession` (one per underlying market, not per symbol; table bn_trading_session)
    TradingSession,
    /// top N (6..20) levels of the local book when BOOK_LEVELS_STORED > 5 (table bn_book_l20)
    BookL20,
}

impl Kind {
    pub fn type_name(self) -> &'static str {
        match self {
            Kind::BookTicker => "binance.book_ticker",
            Kind::AggTrade => "binance.agg_trade",
            Kind::MarkPrice => "binance.mark_price",
            Kind::DepthSnapshot => "binance.depth_snapshot",
            Kind::BookL5 => "binance.book_l5",
            Kind::CollectorEvent => "binance.collector_event",
            // subject md.binance.forceorder.<SYMBOL> (the name chosen for the liquidation stream)
            Kind::ForceOrder => "binance.forceorder",
            Kind::TradingSession => "binance.trading_session",
            Kind::BookL20 => "binance.book_l20",
        }
    }

    /// Subject prefix: market data goes to MD_BINANCE (md.*), collector events to OPS (ops.*).
    pub fn prefix(self) -> &'static str {
        match self {
            Kind::CollectorEvent => "ops",
            _ => "md",
        }
    }
}

/// One message to publish (= dataplane.adapters.Event plus the symbol used for the subject).
#[derive(Clone, Debug, PartialEq)]
pub struct Event {
    pub kind: Kind,
    pub key: String,
    pub symbol: String,
    /// The payload object, already JSON-encoded (Python compact form).
    pub payload: Vec<u8>,
    pub ts_exch: Option<i64>,
    pub ts_event: Option<i64>,
    /// The payload held a NaN/Infinity: Python json.dumps(allow_nan=False) raises, so the
    /// message is not published (counted as a bus error), but it still consumes a pseq.
    pub nonfinite: bool,
}

impl Event {
    /// JetStream Nats-Msg-Id: "<type>:<key>".
    pub fn msg_id(&self) -> String {
        let t = self.kind.type_name();
        let mut s = String::with_capacity(t.len() + 1 + self.key.len());
        s.push_str(t);
        s.push(':');
        s.push_str(&self.key);
        s
    }

    pub fn subject(&self) -> String {
        subject(self.kind, &self.symbol)
    }
}

/// dataplane.types.token: everything outside [A-Za-z0-9_-] becomes "_" (one per character);
/// an empty token is "_".
pub fn token(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
            out.push(c);
        } else {
            out.push('_');
        }
    }
    if out.is_empty() {
        out.push('_');
    }
    out
}

/// md.binance.KIND.SYMBOL / ops.binance.collector_event.SYMBOL
pub fn subject(kind: Kind, symbol: &str) -> String {
    let t = kind.type_name();
    let tok = token(symbol);
    let mut s = String::with_capacity(4 + t.len() + 1 + tok.len());
    s.push_str(kind.prefix());
    s.push('.');
    s.push_str(t);
    s.push('.');
    s.push_str(&tok);
    s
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
        let mut buf = Vec::with_capacity(192);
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

    pub fn float(&mut self, k: &str, v: f64) -> &mut Self {
        self.key(k);
        if write_f64(&mut self.buf, v).is_err() {
            self.nonfinite = true;
            self.buf.extend_from_slice(b"null");
        }
        self
    }

    pub fn boolean(&mut self, k: &str, v: bool) -> &mut Self {
        self.key(k);
        self.buf.extend_from_slice(if v { b"true" } else { b"false" });
        self
    }

    /// [[price, qty], ...]
    pub fn levels(&mut self, k: &str, lv: &[(f64, f64)]) -> &mut Self {
        self.key(k);
        self.buf.push(b'[');
        for (i, (p, q)) in lv.iter().enumerate() {
            if i > 0 {
                self.buf.push(b',');
            }
            self.buf.push(b'[');
            if write_f64(&mut self.buf, *p).is_err() {
                self.nonfinite = true;
            }
            self.buf.push(b',');
            if write_f64(&mut self.buf, *q).is_err() {
                self.nonfinite = true;
            }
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

/// Encode one envelope v1 (dataplane.envelope.Envelope.to_bytes) into `out`.
/// `src_run` is the precomputed src/run/pseq-key fragment of the publisher (see src_run_fragment).
pub fn encode_envelope(out: &mut Vec<u8>, ev: &Event, src_run: &[u8], pseq: u64, ts_recv: i64, ts_pub: i64) {
    out.reserve(ev.payload.len() + ev.key.len() + src_run.len() + 160);
    out.extend_from_slice(b"{\"v\":1,\"type\":\"");
    out.extend_from_slice(ev.kind.type_name().as_bytes());
    out.extend_from_slice(b"\",\"sv\":1,\"key\":");
    write_str(out, &ev.key);
    out.extend_from_slice(src_run);
    write_i64(out, pseq as i64);
    out.extend_from_slice(b",\"ts_exch\":");
    opt_int(out, ev.ts_exch);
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

fn key2(a: &str, b: i64) -> String {
    let mut k = String::with_capacity(a.len() + 21);
    k.push_str(a);
    k.push(':');
    k.push_str(&itoa(b));
    k
}

pub fn itoa(x: i64) -> String {
    let mut v = Vec::with_capacity(20);
    write_i64(&mut v, x);
    String::from_utf8(v).expect("ascii")
}

// ---- builders (dataplane/adapters.py) ---------------------------------------------------------

#[allow(clippy::too_many_arguments)]
pub fn book_ticker(sym: &str, update_id: i64, bid_px: f64, bid_qty: f64, ask_px: f64, ask_qty: f64, t_us: i64, e_us: i64) -> Event {
    let mut o = Obj::new();
    o.str("symbol", sym)
        .int("update_id", update_id)
        .float("bid_px", bid_px)
        .float("bid_qty", bid_qty)
        .float("ask_px", ask_px)
        .float("ask_qty", ask_qty);
    let (payload, nonfinite) = o.finish();
    Event { kind: Kind::BookTicker, key: key2(sym, update_id), symbol: sym.to_string(), payload, ts_exch: Some(t_us), ts_event: Some(e_us), nonfinite }
}

#[allow(clippy::too_many_arguments)]
pub fn agg_trade(sym: &str, agg_id: i64, price: f64, qty: f64, first: i64, last: i64, maker: bool, t_us: i64, e_us: i64) -> Event {
    let mut o = Obj::new();
    o.str("symbol", sym)
        .int("agg_id", agg_id)
        .float("price", price)
        .float("qty", qty)
        .int("first_trade_id", first)
        .int("last_trade_id", last)
        .boolean("is_buyer_maker", maker);
    let (payload, nonfinite) = o.finish();
    Event { kind: Kind::AggTrade, key: key2(sym, agg_id), symbol: sym.to_string(), payload, ts_exch: Some(t_us), ts_event: Some(e_us), nonfinite }
}

#[allow(clippy::too_many_arguments)]
pub fn mark_price(sym: &str, e_ms: i64, mark: f64, index: f64, est: f64, funding: f64, next_funding_us: i64) -> Event {
    let mut o = Obj::new();
    o.str("symbol", sym)
        .float("mark_px", mark)
        .float("index_px", index)
        .float("est_settle_px", est)
        .float("funding_rate", funding)
        .int("next_funding_ts", next_funding_us);
    let (payload, nonfinite) = o.finish();
    let e_us = e_ms * 1000;
    Event { kind: Kind::MarkPrice, key: key2(sym, e_ms), symbol: sym.to_string(), payload, ts_exch: Some(e_us), ts_event: Some(e_us), nonfinite }
}

pub const SNAPSHOT_LEVELS: usize = 5;

/// binance.depth_snapshot: top 5 per side, best first. ts_exch = T or E (ms, if non-zero) else recv.
pub fn depth_snapshot(sym: &str, snap: &crate::parse::Snapshot, recv_us: i64) -> Event {
    let ts_ms = match (snap.t_ms, snap.e_ms) {
        (Some(t), _) if t != 0 => t,
        (_, Some(e)) if e != 0 => e,
        _ => recv_us.div_euclid(1000),
    };
    let mut bids = snap.bids.clone();
    // Python: sorted(..., key=price, reverse=True); equal prices cannot occur in a snapshot
    bids.sort_by(|a, b| b.0.total_cmp(&a.0));
    bids.truncate(SNAPSHOT_LEVELS);
    let mut asks = snap.asks.clone();
    asks.sort_by(|a, b| a.0.total_cmp(&b.0));
    asks.truncate(SNAPSHOT_LEVELS);
    let mut o = Obj::new();
    o.str("symbol", sym).int("snapshot_id", snap.last_update_id).levels("bids", &bids).levels("asks", &asks);
    let (payload, nonfinite) = o.finish();
    let mut key = key2(sym, snap.last_update_id);
    key.push(':');
    key.push_str(&itoa(recv_us));
    Event { kind: Kind::DepthSnapshot, key, symbol: sym.to_string(), payload, ts_exch: Some(ts_ms * 1000), ts_event: None, nonfinite }
}

/// binance.book_l5 from the derived top-N row (dataplane.adapters.binance_book_l5).
pub fn book_l5(row: &crate::book::L5Row) -> Event {
    let mut o = Obj::new();
    o.str("symbol", &row.symbol)
        .int("final_update_id", row.final_update_id)
        .levels("bids", &row.bids)
        .levels("asks", &row.asks);
    // Python: sum(q for _, q in side) starts from the int 0, so an empty side sums to 0 (an int)
    sum_field(&mut o, "bid_qty_sum_5", &row.bids);
    sum_field(&mut o, "ask_qty_sum_5", &row.asks);
    if let (Some(&(bp, bq)), Some(&(ap, aq))) = (row.bids.first(), row.asks.first()) {
        o.float("mid", (bp + ap) / 2.0);
        if bq + aq > 0.0 {
            o.float("microprice", (ap * bq + bp * aq) / (bq + aq));
        }
    }
    let (payload, nonfinite) = o.finish();
    Event {
        kind: Kind::BookL5,
        key: key2(&row.symbol, row.final_update_id),
        symbol: row.symbol.clone(),
        payload,
        ts_exch: Some(row.t_ms * 1000),
        ts_event: Some(row.e_ms * 1000),
        nonfinite,
    }
}

/// binance.forceorder: one `forceOrder` message (Binance pushes at most one liquidation snapshot per
/// symbol per 1000 ms). ts_exch = o.T (trade time), ts_event = E. key SYMBOL:T:E (E kept in the key so
/// a later push for the same order, e.g. a larger filled_qty, is not swallowed by the dedup window).
#[allow(clippy::too_many_arguments)]
pub fn force_order(
    sym: &str,
    side: &str,
    order_type: &str,
    tif: &str,
    qty: f64,
    price: f64,
    avg_price: f64,
    status: &str,
    last_filled_qty: f64,
    filled_qty: f64,
    t_ms: i64,
    e_ms: i64,
) -> Event {
    let mut o = Obj::new();
    o.str("symbol", sym)
        .str("side", side)
        .str("order_type", order_type)
        .str("tif", tif)
        .float("qty", qty)
        .float("price", price)
        .float("avg_price", avg_price)
        .str("status", status)
        .float("last_filled_qty", last_filled_qty)
        .float("filled_qty", filled_qty);
    let (payload, nonfinite) = o.finish();
    let mut key = key2(sym, t_ms);
    key.push(':');
    key.push_str(&itoa(e_ms));
    Event {
        kind: Kind::ForceOrder,
        key,
        symbol: sym.to_string(),
        payload,
        ts_exch: Some(t_ms.wrapping_mul(1000)),
        ts_event: Some(e_ms.wrapping_mul(1000)),
        nonfinite,
    }
}

/// binance.trading_session: one `tradingSession` message. `market` is the Binance event type verbatim
/// (EquityUpdate, CommodityUpdate, FXUpdate, KR_EquityUpdate, HK_EquityUpdate, CN_EquityUpdate,
/// TW_EquityUpdate, ...); start/end in us. ts_exch = ts_event = E. key MARKET:E, the same on every
/// instance, so a second instance with the switch on is absorbed by the JetStream duplicate window.
/// Subject md.binance.trading_session.<MARKET>.
pub fn trading_session(market: &str, session_type: &str, start_ms: i64, end_ms: i64, e_ms: i64) -> Event {
    let mut o = Obj::new();
    o.str("market", market)
        .str("session_type", session_type)
        .int("start_ts", start_ms.wrapping_mul(1000))
        .int("end_ts", end_ms.wrapping_mul(1000));
    let (payload, nonfinite) = o.finish();
    let e_us = e_ms.wrapping_mul(1000);
    Event { kind: Kind::TradingSession, key: key2(market, e_ms), symbol: market.to_string(), payload, ts_exch: Some(e_us), ts_event: Some(e_us), nonfinite }
}

/// binance.book_l20: the top N (6..20) levels per side, best first, after a depth diff that changed
/// any of them (the first after every (re)sync always). Same clocks and key shape as book_l5.
pub fn book_l20(row: &crate::book::L5Row) -> Event {
    let mut o = Obj::new();
    o.str("symbol", &row.symbol)
        .int("final_update_id", row.final_update_id)
        .levels("bids", &row.bids)
        .levels("asks", &row.asks);
    let (payload, nonfinite) = o.finish();
    Event {
        kind: Kind::BookL20,
        key: key2(&row.symbol, row.final_update_id),
        symbol: row.symbol.clone(),
        payload,
        ts_exch: Some(row.t_ms * 1000),
        ts_event: Some(row.e_ms * 1000),
        nonfinite,
    }
}

/// Python 3.12+ sum() of floats: Neumaier compensated summation (CPython builtin_sum_impl), so
/// e.g. 0.314 + 0.97 + 61.0 + 6.06 + 0.023 is 68.367, not 68.36699999999999. The production venv
/// runs Python 3.14.
pub fn py_sum(xs: impl Iterator<Item = f64>) -> f64 {
    let mut f = 0.0f64;
    let mut c = 0.0f64;
    for x in xs {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

fn sum_field(o: &mut Obj, k: &str, side: &[(f64, f64)]) {
    if side.is_empty() {
        o.int(k, 0);
    } else {
        o.float(k, py_sum(side.iter().map(|x| x.1)));
    }
}

/// binance.collector_event; key SYMBOL:KIND:AT_US, ts_exch/ts_event null.
pub fn collector_event(sym: &str, kind: &str, detail: &str, at_us: i64) -> Event {
    let mut o = Obj::new();
    o.str("symbol", sym).str("kind", kind).str("detail", detail);
    let (payload, nonfinite) = o.finish();
    let mut key = String::with_capacity(sym.len() + kind.len() + 22);
    key.push_str(sym);
    key.push(':');
    key.push_str(kind);
    key.push(':');
    key.push_str(&itoa(at_us));
    Event { kind: Kind::CollectorEvent, key, symbol: sym.to_string(), payload, ts_exch: None, ts_event: None, nonfinite }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn subjects_and_tokens() {
        assert_eq!(subject(Kind::BookTicker, "XAUUSDT"), "md.binance.book_ticker.XAUUSDT");
        assert_eq!(subject(Kind::CollectorEvent, "XAUUSDT,BTCUSDT"), "ops.binance.collector_event.XAUUSDT_BTCUSDT");
        assert_eq!(token(""), "_");
        assert_eq!(token("a.b*c d"), "a_b_c_d");
        assert_eq!(token("\u{e9}x"), "_x");
        assert_eq!(subject(Kind::ForceOrder, "XAUUSDT"), "md.binance.forceorder.XAUUSDT");
        assert_eq!(subject(Kind::TradingSession, "KR_EquityUpdate"), "md.binance.trading_session.KR_EquityUpdate");
        assert_eq!(subject(Kind::BookL20, "BTCUSDT"), "md.binance.book_l20.BTCUSDT");
    }
}

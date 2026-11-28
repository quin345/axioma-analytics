//! Envelope -> QuestDB ILP lines, byte-identical to `dataplane/rows/questdb.py` +
//! `dataplane/rows/ilp.py` (`qdb_rows` then `format_row`) for the Binance types and, with
//! `WRITE_CTRADER=1`, the cTrader types (ct_depth / ct_spot).
//!
//! Lines go straight into one byte buffer per physical table (no intermediate Row objects);
//! `Line` remembers the designated timestamp and the byte range so the batch can be sorted by
//! ts and bisected on a 4xx exactly like `QdbSink.write_rows` / `_write_chunk`.

use crate::envelope::{Env, MsgType, Payload};
use crate::json::{py_float_repr, py_json_dumps, py_str, F, J};
use std::collections::HashSet;

/// Logical tables (index = slot in `Names` and `Batch`).
pub const BN_BOOK_TICKER: usize = 0;
pub const BN_AGG_TRADE: usize = 1;
pub const BN_DEPTH_SNAPSHOT: usize = 2;
pub const BN_BOOK_L5: usize = 3;
pub const BN_MARK_PRICE: usize = 4;
pub const BN_COLLECTOR_EVENT: usize = 5;
pub const DP_GAP: usize = 6;
pub const DP_VISIBILITY: usize = 7;
pub const DP_WRITER_EVENT: usize = 8;
pub const CT_DEPTH: usize = 9;
pub const CT_SPOT: usize = 10;
// bn-collector only types (2026-11-28); appended so the existing indices keep their meaning
pub const BN_FORCE_ORDER: usize = 11;
pub const BN_TRADING_SESSION: usize = 12;
pub const BN_BOOK_L20: usize = 13;
pub const N_LOGICAL: usize = 14;
pub const LOGICAL: [&str; N_LOGICAL] = [
    "bn_book_ticker",
    "bn_agg_trade",
    "bn_depth_snapshot",
    "bn_book_l5",
    "bn_mark_price",
    "bn_collector_event",
    "dp_gap",
    "dp_visibility",
    "dp_writer_event",
    "ct_depth",
    "ct_spot",
    "bn_force_order",
    "bn_trading_session",
    "bn_book_l20",
];

/// The cTrader tables (written only with WRITE_CTRADER=1).
pub fn is_ct(logical: usize) -> bool {
    logical == CT_DEPTH || logical == CT_SPOT
}

/// The bn_* data tables (QDB_SKIP may name them).
pub fn is_bn_data(logical: usize) -> bool {
    logical < 6 || (BN_FORCE_ORDER..=BN_BOOK_L20).contains(&logical)
}

/// Most levels a binance.book_l20 row may carry per side (bn_book_l20 has 20 fixed level columns).
pub const L20_MAX_LEVELS: usize = 20;

pub fn logical_index(name: &str) -> Option<usize> {
    LOGICAL.iter().position(|n| *n == name)
}

/// Physical table names: bn_* get prefix + suffix, dp_* and ct_* the prefix only (qdb_writer.Config:
/// the cTrader tables never get the shadow suffix).
#[derive(Clone, Debug)]
pub struct Names {
    pub phys: Vec<String>,
}

impl Names {
    pub fn new(prefix: &str, suffix: &str) -> Names {
        let phys = LOGICAL
            .iter()
            .map(|l| {
                if l.starts_with("dp_") || l.starts_with("ct_") {
                    format!("{}{}", prefix, l)
                } else {
                    format!("{}{}{}", prefix, l, suffix)
                }
            })
            .collect();
        Names { phys }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Line {
    pub at: i128,
    pub start: u32,
    pub end: u32, // exclusive, includes the trailing newline
}

pub struct TableBuf {
    pub logical: usize,
    pub name: String,
    head: Vec<u8>, // escaped table name
    pub data: Vec<u8>,
    pub lines: Vec<Line>,
}

impl TableBuf {
    pub fn line(&self, i: usize) -> &[u8] {
        let l = self.lines[i];
        &self.data[l.start as usize..l.end as usize]
    }
}

/// Rows collected for one write, tables in first-appearance order (Python dict order).
pub struct Batch {
    pub tables: Vec<TableBuf>,
    slot: [u8; N_LOGICAL],
}

impl Default for Batch {
    fn default() -> Self {
        Batch { tables: Vec::new(), slot: [u8::MAX; N_LOGICAL] }
    }
}

impl Batch {
    pub fn table(&mut self, logical: usize, names: &Names) -> &mut TableBuf {
        let s = self.slot[logical];
        if s != u8::MAX {
            return &mut self.tables[s as usize];
        }
        self.slot[logical] = self.tables.len() as u8;
        let mut head = Vec::new();
        esc_key(&mut head, names.phys[logical].as_bytes());
        self.tables.push(TableBuf {
            logical,
            name: names.phys[logical].clone(),
            head,
            data: Vec::with_capacity(1 << 16),
            lines: Vec::with_capacity(1024),
        });
        self.tables.last_mut().unwrap()
    }
    pub fn rows(&self) -> usize {
        self.tables.iter().map(|t| t.lines.len()).sum()
    }
    pub fn bytes(&self) -> usize {
        self.tables.iter().map(|t| t.data.len()).sum()
    }
    pub fn is_empty(&self) -> bool {
        self.rows() == 0
    }
    /// Append all rows of `other` (the bookkeeping rows ride along with the data, as in Python).
    pub fn append(&mut self, other: &Batch, names: &Names) {
        for t in &other.tables {
            let dst = self.table(t.logical, names);
            for l in &t.lines {
                let start = dst.data.len() as u32;
                dst.data.extend_from_slice(&t.data[l.start as usize..l.end as usize]);
                dst.lines.push(Line { at: l.at, start, end: dst.data.len() as u32 });
            }
        }
    }
}

// -- escaping (rows/ilp.py _KEY_ESC / _STR_ESC) ------------------------------------------------------

const BS: u8 = 92; // backslash

#[inline]
fn key_esc_char(c: u8) -> Option<u8> {
    match c {
        b' ' | b',' | b'=' | BS => Some(c),
        b'\n' => Some(b'n'),
        b'\r' => Some(b'r'),
        _ => None,
    }
}

#[inline]
fn str_esc_char(c: u8) -> Option<u8> {
    match c {
        b'"' | BS => Some(c),
        b'\n' => Some(b'n'),
        b'\r' => Some(b'r'),
        _ => None,
    }
}

#[inline]
pub fn esc_key(out: &mut Vec<u8>, s: &[u8]) {
    if !s.iter().any(|&c| key_esc_char(c).is_some()) {
        out.extend_from_slice(s);
        return;
    }
    for &c in s {
        match key_esc_char(c) {
            Some(e) => {
                out.push(BS);
                out.push(e);
            }
            None => out.push(c),
        }
    }
}

#[inline]
fn esc_str(out: &mut Vec<u8>, s: &[u8]) {
    out.push(b'"');
    if !s.iter().any(|&c| str_esc_char(c).is_some()) {
        out.extend_from_slice(s);
    } else {
        for &c in s {
            match str_esc_char(c) {
                Some(e) => {
                    out.push(BS);
                    out.push(e);
                }
                None => out.push(c),
            }
        }
    }
    out.push(b'"');
}

#[inline]
fn put_int(out: &mut Vec<u8>, v: i128) {
    if let Ok(x) = i64::try_from(v) {
        let mut b = itoa::Buffer::new();
        out.extend_from_slice(b.format(x).as_bytes());
    } else {
        use std::io::Write;
        write!(out, "{}", v).unwrap();
    }
}

/// Writes one line: head (table + symbols), fields, timestamp.
struct LineW<'t> {
    t: &'t mut TableBuf,
    start: usize,
    first: bool,
}

impl<'t> LineW<'t> {
    fn new(t: &'t mut TableBuf) -> Self {
        let start = t.data.len();
        let TableBuf { head, data, .. } = &mut *t;
        data.extend_from_slice(head);
        LineW { t, start, first: true }
    }
    /// `,key=str(v)` unless v is null (Python drops None symbols).
    fn sym(&mut self, key: &[u8], v: &J) -> Result<(), String> {
        match py_str(v) {
            Ok(None) => Ok(()),
            Ok(Some(s)) => {
                self.t.data.push(b',');
                self.t.data.extend_from_slice(key);
                self.t.data.push(b'=');
                esc_key(&mut self.t.data, s.as_bytes());
                Ok(())
            }
            Err(()) => Err(format!("symbol {} is not a scalar", String::from_utf8_lossy(key))),
        }
    }
    fn sym_str(&mut self, key: &[u8], v: &str) {
        self.t.data.push(b',');
        self.t.data.extend_from_slice(key);
        self.t.data.push(b'=');
        esc_key(&mut self.t.data, v.as_bytes());
    }
    fn sep(&mut self, key: &[u8]) {
        self.t.data.push(if self.first { b' ' } else { b',' });
        self.first = false;
        self.t.data.extend_from_slice(key);
        self.t.data.push(b'=');
    }
    /// rows/ilp.py `_field`: None and non-finite floats are dropped; bool before int; ints in
    /// TS_COLUMNS get `t`, other ints `i`; strings quoted.
    fn field(&mut self, key: &[u8], v: &J, ts: bool) -> Result<(), String> {
        match v {
            J::Null => {}
            J::Bool(b) => {
                self.sep(key);
                self.t.data.push(if *b { b't' } else { b'f' });
            }
            J::Int(i) => self.int(key, *i, ts),
            J::Float(f) => {
                if f.is_finite() {
                    self.sep(key);
                    py_float_repr(&mut self.t.data, *f);
                }
            }
            J::Str(s) => {
                self.sep(key);
                esc_str(&mut self.t.data, s.as_bytes());
            }
            J::Arr(_) | J::Obj => {
                return Err(format!("column {} is not a scalar", String::from_utf8_lossy(key)))
            }
        }
        Ok(())
    }
    fn fieldf(&mut self, key: &[u8], f: &F, ts: bool) -> Result<(), String> {
        match f.get() {
            Some(v) => self.field(key, v, ts),
            None => Err(format!("KeyError('{}')", String::from_utf8_lossy(key))),
        }
    }
    fn int(&mut self, key: &[u8], v: i128, ts: bool) {
        self.sep(key);
        put_int(&mut self.t.data, v);
        self.t.data.push(if ts { b't' } else { b'i' });
    }
    fn opt_int(&mut self, key: &[u8], v: Option<i128>, ts: bool) {
        if let Some(v) = v {
            self.int(key, v, ts);
        }
    }
    fn string(&mut self, key: &[u8], s: &str) {
        self.sep(key);
        esc_str(&mut self.t.data, s.as_bytes());
    }
    /// A column holding `json.dumps(v, separators=(",", ":"))` (rows/questdb.py `_json`).
    fn json(&mut self, key: &[u8], v: &J, scratch: &mut Vec<u8>) -> Result<(), String> {
        scratch.clear();
        py_json_dumps(scratch, v).map_err(|_| format!("{}: an object inside the levels", String::from_utf8_lossy(key)))?;
        self.sep(key);
        esc_str(&mut self.t.data, scratch);
        Ok(())
    }
    fn finish(self, at: i128) {
        let d = &mut self.t.data;
        if self.first {
            d.push(b' '); // Python: f"{head} {''} {at}" -> two spaces
        }
        d.push(b' ');
        put_int(d, at);
        d.push(b'\n');
        let end = d.len() as u32;
        self.t.lines.push(Line { at, start: self.start as u32, end });
    }
}

// -- row builders (rows/questdb.py) -----------------------------------------------------------------

/// What `add` did with one envelope.
#[derive(Debug, PartialEq, Eq)]
pub enum Built {
    /// rows written to the batch, rows dropped by QDB_SKIP
    Rows(usize, usize),
    /// no QuestDB layout (`supported(type)` is False): legacy depth_update / book_l2; cTrader
    /// unless `WRITE_CTRADER=1`
    Unsupported,
}

pub struct Builder {
    pub names: Names,
    /// QDB_SKIP: (SYMBOL upper-cased, logical table index)
    pub skip: HashSet<(String, usize)>,
    /// WRITE_CTRADER: build ct_depth / ct_spot rows (else the cTrader types are Unsupported)
    pub ctrader: bool,
}

fn levels<'x>(f: &'x F, name: &str) -> Result<&'x [J<'x>], String> {
    match f.get() {
        None => Err(format!("KeyError('{}')", name)),
        Some(J::Arr(v)) => {
            for l in v {
                match l {
                    J::Arr(pq) if pq.len() == 2 => {}
                    _ => return Err(format!("{}: a level is not a [px, qty] pair", name)),
                }
            }
            Ok(v)
        }
        Some(_) => Err(format!("{}: not a list of levels", name)),
    }
}

fn pair<'x>(l: &'x J<'x>) -> (&'x J<'x>, &'x J<'x>) {
    match l {
        J::Arr(pq) => (&pq[0], &pq[1]),
        _ => unreachable!(),
    }
}

fn level_key(out: &mut Vec<u8>, side: &str, kind: &str, i: usize) {
    out.clear();
    out.extend_from_slice(side.as_bytes());
    out.push(b'_');
    out.extend_from_slice(kind.as_bytes());
    out.push(b'_');
    let mut b = itoa::Buffer::new();
    out.extend_from_slice(b.format(i).as_bytes());
}

fn sym<'x>(p: &'x Payload<'x>) -> Result<&'x J<'x>, String> {
    p.symbol.get().ok_or_else(|| "KeyError('symbol')".to_string())
}

impl Builder {
    pub fn new(names: Names, skip: HashSet<(String, usize)>) -> Builder {
        Builder { names, skip, ctrader: false }
    }

    pub fn with_ctrader(mut self, on: bool) -> Builder {
        self.ctrader = on;
        self
    }

    pub fn logical_of(ty: MsgType) -> Option<usize> {
        Some(match ty {
            MsgType::BookTicker => BN_BOOK_TICKER,
            MsgType::AggTrade => BN_AGG_TRADE,
            MsgType::MarkPrice => BN_MARK_PRICE,
            MsgType::DepthSnapshot => BN_DEPTH_SNAPSHOT,
            MsgType::BookL5 => BN_BOOK_L5,
            MsgType::CollectorEvent => BN_COLLECTOR_EVENT,
            MsgType::CtDepth => CT_DEPTH,
            MsgType::CtSpot => CT_SPOT,
            MsgType::ForceOrder => BN_FORCE_ORDER,
            MsgType::TradingSession => BN_TRADING_SESSION,
            MsgType::BookL20 => BN_BOOK_L20,
            _ => return None,
        })
    }

    /// `qdb_rows(env, names)` (+ the QDB_SKIP filter of QdbSink.write) appended to `b`.
    /// Err = the rows cannot be built (Python: bad_msgs, the message is acked and dropped);
    /// nothing of this envelope stays in the batch then.
    pub fn add(&self, b: &mut Batch, env: &Env) -> Result<Built, String> {
        let logical = match Self::logical_of(env.ty) {
            Some(l) if !is_ct(l) || self.ctrader => l,
            _ => return Ok(Built::Unsupported),
        };
        let t = b.table(logical, &self.names);
        let (d0, l0) = (t.data.len(), t.lines.len());
        match build(t, env) {
            Ok(()) => {}
            Err(e) => {
                t.data.truncate(d0);
                t.lines.truncate(l0);
                return Err(e);
            }
        }
        let n = t.lines.len() - l0;
        // QDB_SKIP never matches a ct_* row: Python keys the filter on the row's "symbol" symbol,
        // which ct rows do not have (and parse_skip keeps no ct entries)
        if !self.skip.is_empty() && !is_ct(logical) {
            let s = match env.payload.symbol.get() {
                Some(v) => py_str(v).ok().flatten().map(|c| c.into_owned()).unwrap_or_else(|| "None".into()),
                None => String::new(),
            };
            if self.skip.contains(&(s.to_uppercase(), logical)) {
                t.data.truncate(d0);
                t.lines.truncate(l0);
                return Ok(Built::Rows(0, n));
            }
        }
        Ok(Built::Rows(n, 0))
    }
}

fn build(t: &mut TableBuf, env: &Env) -> Result<(), String> {
    let p = &env.payload;
    let at_exch = || env.ts_exch.ok_or_else(|| "ts_exch is null".to_string());
    match env.ty {
        MsgType::BookTicker => {
            let s = sym(p)?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"update_id", &p.update_id, false)?;
            w.fieldf(b"bid_px", &p.bid_px, false)?;
            w.fieldf(b"bid_qty", &p.bid_qty, false)?;
            w.fieldf(b"ask_px", &p.ask_px, false)?;
            w.fieldf(b"ask_qty", &p.ask_qty, false)?;
            w.finish(at_exch()?);
        }
        MsgType::AggTrade => {
            let s = sym(p)?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"agg_id", &p.agg_id, false)?;
            w.fieldf(b"price", &p.price, false)?;
            w.fieldf(b"qty", &p.qty, false)?;
            w.fieldf(b"first_trade_id", &p.first_trade_id, false)?;
            w.fieldf(b"last_trade_id", &p.last_trade_id, false)?;
            w.fieldf(b"is_buyer_maker", &p.is_buyer_maker, false)?;
            w.finish(at_exch()?);
        }
        MsgType::MarkPrice => {
            let s = sym(p)?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"mark_px", &p.mark_px, false)?;
            w.fieldf(b"index_px", &p.index_px, false)?;
            w.fieldf(b"est_settle_px", &p.est_settle_px, false)?;
            w.fieldf(b"funding_rate", &p.funding_rate, false)?;
            w.fieldf(b"next_funding_ts", &p.next_funding_ts, true)?;
            w.finish(at_exch()?);
        }
        MsgType::DepthSnapshot => {
            let s = sym(p)?;
            let bids = levels(&p.bids, "bids")?;
            let asks = levels(&p.asks, "asks")?;
            let at = at_exch()?;
            for (side, lv) in [("bid", bids), ("ask", asks)] {
                for (i, l) in lv.iter().enumerate() {
                    let (px, qty) = pair(l);
                    let mut w = LineW::new(t);
                    w.sym(b"symbol", s)?;
                    w.sym_str(b"side", side);
                    w.int(b"recv_ts", env.ts_recv, true);
                    let snap = p.snapshot_id.get().ok_or_else(|| "KeyError('snapshot_id')".to_string())?;
                    w.field(b"snapshot_id", snap, false)?;
                    w.int(b"level", (i + 1) as i128, false);
                    w.field(b"price", px, false)?;
                    w.field(b"qty", qty, false)?;
                    w.finish(at);
                }
            }
        }
        MsgType::BookL5 => {
            let s = sym(p)?;
            let bids = levels(&p.bids, "bids")?;
            let asks = levels(&p.asks, "asks")?;
            let at = at_exch()?;
            let mut key = Vec::with_capacity(16);
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"final_update_id", &p.final_update_id, false)?;
            for (side, lv) in [("bid", bids), ("ask", asks)] {
                for (i, l) in lv.iter().enumerate() {
                    let (px, qty) = pair(l);
                    level_key(&mut key, side, "px", i + 1);
                    w.field(&key, px, false)?;
                    level_key(&mut key, side, "qty", i + 1);
                    w.field(&key, qty, false)?;
                }
            }
            w.fieldf(b"bid_qty_sum_5", &p.bid_qty_sum_5, false)?;
            w.fieldf(b"ask_qty_sum_5", &p.ask_qty_sum_5, false)?;
            if let Some(v) = p.mid.get() {
                w.field(b"mid", v, false)?;
            }
            if let Some(v) = p.microprice.get() {
                w.field(b"microprice", v, false)?;
            }
            w.finish(at);
        }
        MsgType::ForceOrder => {
            // rows/questdb.py _force_order: the symbols, then the columns (KeyError order)
            let s = sym(p)?;
            let side = req(&p.side, "side")?;
            let order_type = req(&p.order_type, "order_type")?;
            let tif = req(&p.tif, "tif")?;
            let status = req(&p.status, "status")?;
            let at = at_exch()?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.sym(b"side", side)?;
            w.sym(b"order_type", order_type)?;
            w.sym(b"tif", tif)?;
            w.sym(b"status", status)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"qty", &p.qty, false)?;
            w.fieldf(b"price", &p.price, false)?;
            w.fieldf(b"avg_price", &p.avg_price, false)?;
            w.fieldf(b"last_filled_qty", &p.last_filled_qty, false)?;
            w.fieldf(b"filled_qty", &p.filled_qty, false)?;
            w.finish(at);
        }
        MsgType::TradingSession => {
            // rows/questdb.py _trading_session; start_ts / end_ts are TS_COLUMNS
            let market = req(&p.market, "market")?;
            let st = req(&p.session_type, "session_type")?;
            let at = at_exch()?;
            let mut w = LineW::new(t);
            w.sym(b"market", market)?;
            w.sym(b"session_type", st)?;
            w.fieldf(b"start_ts", &p.start_ts, true)?;
            w.fieldf(b"end_ts", &p.end_ts, true)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.finish(at);
        }
        MsgType::BookL20 => {
            let s = sym(p)?;
            let bids = levels(&p.bids, "bids")?;
            let asks = levels(&p.asks, "asks")?;
            if bids.len() > L20_MAX_LEVELS || asks.len() > L20_MAX_LEVELS {
                return Err(format!("ValueError(more than {} levels)", L20_MAX_LEVELS));
            }
            let at = at_exch()?;
            let mut key = Vec::with_capacity(16);
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.opt_int(b"event_ts", env.ts_event, true);
            w.int(b"recv_ts", env.ts_recv, true);
            w.fieldf(b"final_update_id", &p.final_update_id, false)?;
            for (side, lv) in [("bid", bids), ("ask", asks)] {
                for (i, l) in lv.iter().enumerate() {
                    let (px, qty) = pair(l);
                    level_key(&mut key, side, "px", i + 1);
                    w.field(&key, px, false)?;
                    level_key(&mut key, side, "qty", i + 1);
                    w.field(&key, qty, false)?;
                }
            }
            w.finish(at);
        }
        MsgType::CollectorEvent => {
            let s = sym(p)?;
            let kind = p.kind.get().ok_or_else(|| "KeyError('kind')".to_string())?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.sym(b"kind", kind)?;
            w.fieldf(b"detail", &p.detail, false)?;
            w.finish(env.ts_recv);
        }
        MsgType::CtDepth => {
            // rows/questdb.py _ct_depth: the columns are evaluated before the symbols (KeyError order)
            let at = at_exch()?;
            let seq = req(&p.eventSeq, "eventSeq")?;
            let aggs: [(&[u8], &J); 11] = [
                (b"total_bid", req(&p.total_bid, "total_bid")?),
                (b"total_ask", req(&p.total_ask, "total_ask")?),
                (b"best_bid", req(&p.best_bid, "best_bid")?),
                (b"best_ask", req(&p.best_ask, "best_ask")?),
                (b"imbalance", req(&p.imbalance, "imbalance")?),
                (b"imbalance_ratio", req(&p.imbalance_ratio, "imbalance_ratio")?),
                (b"vwap_bid", req(&p.vwap_bid, "vwap_bid")?),
                (b"vwap_ask", req(&p.vwap_ask, "vwap_ask")?),
                (b"vwap_spread", req(&p.vwap_spread, "vwap_spread")?),
                (b"rel_spread", req(&p.rel_spread, "rel_spread")?),
                (b"rel_vwap_spread", req(&p.rel_vwap_spread, "rel_vwap_spread")?),
            ];
            let valid = req(&p.valid, "valid")?;
            let bids = req(&p.bids, "bids")?;
            let asks = req(&p.asks, "asks")?;
            let account = req(&p.ctidTraderAccountId, "ctidTraderAccountId")?;
            let symbol_id = req(&p.symbolId, "symbolId")?;
            let broker = req(&p.broker, "broker")?;
            let mut scratch = Vec::with_capacity(256);
            let mut w = LineW::new(t);
            w.sym(b"account", account)?;
            w.sym(b"symbol_id", symbol_id)?;
            w.sym(b"broker", broker)?;
            w.int(b"ts_recv", env.ts_recv, true);
            w.field(b"event_seq", seq, false)?;
            for (k, v) in aggs {
                w.field(k, v, false)?;
            }
            w.field(b"valid", valid, false)?;
            w.json(b"bids", bids, &mut scratch)?;
            w.json(b"asks", asks, &mut scratch)?;
            w.finish(at);
        }
        MsgType::CtSpot => {
            // rows/questdb.py _ct_spot: the symbols are evaluated before the columns
            let at = at_exch()?;
            let account = req(&p.account, "account")?;
            let symbol_id = req(&p.symbol_id, "symbol_id")?;
            let broker = req(&p.broker, "broker")?;
            let seq = req(&p.seq, "seq")?;
            let bid = req(&p.bid, "bid")?;
            let ask = req(&p.ask, "ask")?;
            let mut w = LineW::new(t);
            w.sym(b"account", account)?;
            w.sym(b"symbol_id", symbol_id)?;
            w.sym(b"broker", broker)?;
            w.int(b"ts_recv", env.ts_recv, true);
            w.field(b"seq", seq, false)?;
            w.field(b"bid", bid, false)?;
            w.field(b"ask", ask, false)?;
            w.finish(at);
        }
        _ => unreachable!(),
    }
    Ok(())
}

/// `p[name]`: KeyError when the key is missing.
fn req<'x>(f: &'x F<'x>, name: &str) -> Result<&'x J<'x>, String> {
    f.get().ok_or_else(|| format!("KeyError('{}')", name))
}

// -- bookkeeping rows (qdb_writer.py dp_*) ----------------------------------------------------------

/// dp_gap: (src, run) symbols, from_pseq / to_pseq longs.
pub fn gap_row(b: &mut Batch, names: &Names, src: &str, run: &str, lo: i128, hi: i128, now_us: i128) {
    let mut w = LineW::new(b.table(DP_GAP, names));
    w.sym_str(b"src", src);
    w.sym_str(b"run", run);
    w.int(b"from_pseq", lo, false);
    w.int(b"to_pseq", hi, false);
    w.finish(now_us);
}

/// dp_visibility: target symbol, recv_ts timestamp, latency_us long.
pub fn visibility_row(b: &mut Batch, names: &Names, target: &str, recv_ts: i128, latency_us: i128, visible_us: i128) {
    let mut w = LineW::new(b.table(DP_VISIBILITY, names));
    w.sym_str(b"target", target);
    w.int(b"recv_ts", recv_ts, true);
    w.int(b"latency_us", latency_us, false);
    w.finish(visible_us);
}

/// dp_writer_event: kind symbol, detail string.
pub fn event_row(b: &mut Batch, names: &Names, kind: &str, detail: &str, now_us: i128) {
    let mut w = LineW::new(b.table(DP_WRITER_EVENT, names));
    w.sym_str(b"kind", kind);
    w.string(b"detail", detail);
    w.finish(now_us);
}

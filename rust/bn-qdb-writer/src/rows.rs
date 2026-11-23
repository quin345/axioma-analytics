//! Envelope -> QuestDB ILP lines, byte-identical to `dataplane/rows/questdb.py` +
//! `dataplane/rows/ilp.py` (`qdb_rows` then `format_row`) for the Binance types.
//!
//! Lines go straight into one byte buffer per physical table (no intermediate Row objects);
//! `Line` remembers the designated timestamp and the byte range so the batch can be sorted by
//! ts and bisected on a 4xx exactly like `QdbSink.write_rows` / `_write_chunk`.

use crate::envelope::{Env, MsgType, Payload};
use crate::json::{py_float_repr, py_str, F, J};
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
pub const N_LOGICAL: usize = 9;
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
];

pub fn logical_index(name: &str) -> Option<usize> {
    LOGICAL.iter().position(|n| *n == name)
}

/// Physical table names: bn_* get prefix + suffix, dp_* the prefix only (qdb_writer.Config).
#[derive(Clone, Debug)]
pub struct Names {
    pub phys: Vec<String>,
}

impl Names {
    pub fn new(prefix: &str, suffix: &str) -> Names {
        let phys = LOGICAL
            .iter()
            .map(|l| if l.starts_with("dp_") { format!("{}{}", prefix, l) } else { format!("{}{}{}", prefix, l, suffix) })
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
    /// no QuestDB layout (`supported(type)` is False): legacy depth_update / book_l2, cTrader
    Unsupported,
}

pub struct Builder {
    pub names: Names,
    /// QDB_SKIP: (SYMBOL upper-cased, logical table index)
    pub skip: HashSet<(String, usize)>,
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
        Builder { names, skip }
    }

    pub fn logical_of(ty: MsgType) -> Option<usize> {
        Some(match ty {
            MsgType::BookTicker => BN_BOOK_TICKER,
            MsgType::AggTrade => BN_AGG_TRADE,
            MsgType::MarkPrice => BN_MARK_PRICE,
            MsgType::DepthSnapshot => BN_DEPTH_SNAPSHOT,
            MsgType::BookL5 => BN_BOOK_L5,
            MsgType::CollectorEvent => BN_COLLECTOR_EVENT,
            _ => return None,
        })
    }

    /// `qdb_rows(env, names)` (+ the QDB_SKIP filter of QdbSink.write) appended to `b`.
    /// Err = the rows cannot be built (Python: bad_msgs, the message is acked and dropped);
    /// nothing of this envelope stays in the batch then.
    pub fn add(&self, b: &mut Batch, env: &Env) -> Result<Built, String> {
        let logical = match Self::logical_of(env.ty) {
            Some(l) => l,
            None => return Ok(Built::Unsupported),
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
        if !self.skip.is_empty() {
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
        MsgType::CollectorEvent => {
            let s = sym(p)?;
            let kind = p.kind.get().ok_or_else(|| "KeyError('kind')".to_string())?;
            let mut w = LineW::new(t);
            w.sym(b"symbol", s)?;
            w.sym(b"kind", kind)?;
            w.fieldf(b"detail", &p.detail, false)?;
            w.finish(env.ts_recv);
        }
        _ => unreachable!(),
    }
    Ok(())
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

//! Local L2 book + Binance's futures diff-stream synchronisation (binance_collector/book.py).
//!
//!   1. buffer diff events, 2. fetch a REST snapshot (lastUpdateId = L),
//!   3. drop events with u < L, 4. the first applied event must satisfy U <= L <= u,
//!   5. every later event must have pu == previous u, otherwise resync.
//!
//! Pure (no I/O, no clock). Unlike the Python dict + heapq.nlargest (O(levels) per event), the
//! sides are ordered maps, so the top N costs O(N).

use std::cmp::Ordering;
use std::collections::BTreeMap;

use crate::parse::DepthEvent;

pub const MAX_BUFFER: usize = 50_000;

/// f64 price usable as an ordered map key (prices are finite; total order otherwise).
#[derive(Clone, Copy, Debug)]
pub struct Px(pub f64);

impl PartialEq for Px {
    fn eq(&self, o: &Self) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for Px {}
impl PartialOrd for Px {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for Px {
    fn cmp(&self, o: &Self) -> Ordering {
        // 0.0 == -0.0 like a Python dict key
        if self.0 == o.0 {
            Ordering::Equal
        } else {
            self.0.total_cmp(&o.0)
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct LocalBook {
    pub bids: BTreeMap<Px, f64>,
    pub asks: BTreeMap<Px, f64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    Bid,
    Ask,
}

impl LocalBook {
    pub fn from_snapshot(bids: &[(f64, f64)], asks: &[(f64, f64)]) -> Self {
        let mut b = LocalBook::default();
        b.apply(bids, asks);
        b
    }

    pub fn apply(&mut self, bids: &[(f64, f64)], asks: &[(f64, f64)]) {
        for (side, levels) in [(&mut self.bids, bids), (&mut self.asks, asks)] {
            for &(px, qty) in levels {
                if qty == 0.0 {
                    side.remove(&Px(px));
                } else {
                    side.insert(Px(px), qty);
                }
            }
        }
    }

    /// Best n (price, qty): bids descending, asks ascending.
    pub fn top(&self, side: Side, n: usize) -> Vec<(f64, f64)> {
        match side {
            Side::Bid => self.bids.iter().rev().take(n).map(|(p, q)| (p.0, *q)).collect(),
            Side::Ask => self.asks.iter().take(n).map(|(p, q)| (p.0, *q)).collect(),
        }
    }

    fn top_into(&self, side: Side, n: usize, out: &mut Vec<(f64, f64)>) {
        out.clear();
        match side {
            Side::Bid => out.extend(self.bids.iter().rev().take(n).map(|(p, q)| (p.0, *q))),
            Side::Ask => out.extend(self.asks.iter().take(n).map(|(p, q)| (p.0, *q))),
        }
    }
}

/// Mismatch descriptions between two books over the top n levels (book.compare_top).
pub fn compare_top(a: &LocalBook, b: &LocalBook, n: usize) -> Vec<String> {
    let mut out = Vec::new();
    for (name, side) in [("bid", Side::Bid), ("ask", Side::Ask)] {
        let (ta, tb) = (a.top(side, n), b.top(side, n));
        if ta != tb {
            let m = ta.len().max(tb.len());
            let diff: Vec<String> = (0..m).filter(|&i| ta.get(i) != tb.get(i)).map(|i| (i + 1).to_string()).collect();
            out.push(format!("{} levels differ at [{}]", name, diff.join(", ")));
        }
    }
    out
}

/// A derived top-N row (the bn_book_l5 row / binance.book_l5 payload).
#[derive(Clone, Debug, PartialEq)]
pub struct L5Row {
    pub symbol: String,
    pub t_ms: i64,
    pub e_ms: i64,
    pub recv_us: i64,
    pub final_update_id: i64,
    pub bids: Vec<(f64, f64)>,
    pub asks: Vec<(f64, f64)>,
}

#[derive(Debug, PartialEq)]
pub enum Status {
    Buffered,
    /// Applied; Some(row) when the top N changed since the last emitted row.
    Applied(Option<L5Row>),
    Dropped,
    Gap,
}

#[derive(Debug)]
pub struct BookSync {
    pub symbol: String,
    pub levels: usize,
    pub book: LocalBook,
    pub synced: bool,
    pub epoch: u64,
    pub last_u: Option<i64>,
    pub snapshot_id: Option<i64>,
    awaiting_first: bool,
    pub buffer: Vec<DepthEvent>,
    pub gap_reason: Option<String>,
    last_l5: Option<(Vec<(f64, f64)>, Vec<(f64, f64)>)>,
    pub tap: Option<Vec<DepthEvent>>,
    scratch_b: Vec<(f64, f64)>,
    scratch_a: Vec<(f64, f64)>,
    /// BOOK_LEVELS_STORED: > 5 turns on the top-N (binance.book_l20) rows; <= 5 = off (nothing below
    /// runs, the top-5 path is untouched).
    pub levels_stored: usize,
    last_l20: Option<(Vec<(f64, f64)>, Vec<(f64, f64)>)>,
    /// top-N rows produced by on_event / load_snapshot, drained by the caller (take_l20)
    l20_out: Vec<L5Row>,
}

fn fmt_opt(v: Option<i64>) -> String {
    match v {
        Some(x) => x.to_string(),
        None => "None".to_string(),
    }
}

impl BookSync {
    pub fn new(symbol: &str, levels: usize) -> Self {
        BookSync {
            symbol: symbol.to_string(),
            levels,
            book: LocalBook::default(),
            synced: false,
            epoch: 0,
            last_u: None,
            snapshot_id: None,
            awaiting_first: false,
            buffer: Vec::new(),
            gap_reason: None,
            last_l5: None,
            tap: None,
            scratch_b: Vec::with_capacity(5),
            scratch_a: Vec::with_capacity(5),
            levels_stored: 5,
            last_l20: None,
            l20_out: Vec::new(),
        }
    }

    /// BookSync::new plus BOOK_LEVELS_STORED (6..20 emits top-N rows; 5 or less = off).
    pub fn with_levels_stored(mut self, n: usize) -> Self {
        self.levels_stored = n;
        self
    }

    pub fn l20_on(&self) -> bool {
        self.levels_stored > 5
    }

    /// The top-N rows emitted since the last call, in order.
    pub fn take_l20(&mut self) -> Vec<L5Row> {
        std::mem::take(&mut self.l20_out)
    }

    pub fn has_l20(&self) -> bool {
        !self.l20_out.is_empty()
    }

    pub fn reset(&mut self) {
        self.synced = false;
        self.epoch += 1;
        self.last_u = None;
        self.awaiting_first = false;
        self.last_l5 = None;
        self.tap = None;
        self.last_l20 = None;
    }

    pub fn on_event(&mut self, ev: DepthEvent) -> Status {
        if !self.synced {
            self.buffer.push(ev);
            if self.buffer.len() > MAX_BUFFER {
                let n = self.buffer.len() / 2;
                self.buffer.drain(..n);
            }
            return Status::Buffered;
        }
        let sid = self.snapshot_id.unwrap_or(i64::MIN);
        if self.awaiting_first {
            if ev.last_id < sid {
                return Status::Dropped;
            }
            if ev.first_id > sid {
                let why = format!("first event U={} > lastUpdateId={}", ev.first_id, fmt_opt(self.snapshot_id));
                return self.gap(ev, why);
            }
            self.awaiting_first = false;
        } else if Some(ev.prev_id) != self.last_u {
            let why = format!("pu={} != previous u={}", ev.prev_id, fmt_opt(self.last_u));
            return self.gap(ev, why);
        }
        self.book.apply(&ev.bids, &ev.asks);
        self.last_u = Some(ev.last_id);
        let row = self.l5_row(&ev);
        if self.levels_stored > 5 {
            if let Some(r) = self.l20_row(&ev) {
                self.l20_out.push(r);
            }
        }
        if let Some(t) = self.tap.as_mut() {
            t.push(ev);
        }
        Status::Applied(row)
    }

    fn gap(&mut self, ev: DepthEvent, why: String) -> Status {
        self.reset();
        self.buffer = vec![ev];
        self.gap_reason = Some(why);
        Status::Gap
    }

    /// Install a REST snapshot and replay the buffered events. Returns (ok, l5 rows); ok false means
    /// the snapshot is too old or the chain broke: fetch again (the buffer is kept).
    pub fn load_snapshot(&mut self, last_update_id: i64, bids: &[(f64, f64)], asks: &[(f64, f64)]) -> (bool, Vec<L5Row>) {
        self.book = LocalBook::from_snapshot(bids, asks);
        self.snapshot_id = Some(last_update_id);
        self.last_u = Some(last_update_id);
        self.synced = true;
        self.awaiting_first = true;
        self.last_l5 = None;
        self.last_l20 = None;
        self.l20_out.clear();
        let pending = std::mem::take(&mut self.buffer);
        let mut rows = Vec::new();
        let mut it = pending.into_iter();
        while let Some(ev) = it.next() {
            match self.on_event(ev) {
                Status::Gap => {
                    // later snapshots can still use these: buffer = pending[i:]
                    self.buffer.extend(it);
                    // like the l5 rows of a failed replay: nothing is published
                    self.l20_out.clear();
                    return (false, rows);
                }
                Status::Applied(Some(row)) => rows.push(row),
                _ => {}
            }
        }
        (true, rows)
    }

    /// The top-N row after applying ev, or None if the top N equal the last emitted row (the first
    /// row after a (re)sync is always emitted). Separate state from the top-5 rows.
    fn l20_row(&mut self, ev: &DepthEvent) -> Option<L5Row> {
        let n = self.levels_stored;
        let b = self.book.top(Side::Bid, n);
        let a = self.book.top(Side::Ask, n);
        if let Some((lb, la)) = &self.last_l20 {
            if *lb == b && *la == a {
                return None;
            }
        }
        let row = L5Row {
            symbol: self.symbol.clone(),
            t_ms: ev.t_ms,
            e_ms: ev.e_ms,
            recv_us: ev.recv_us,
            final_update_id: ev.last_id,
            bids: b.clone(),
            asks: a.clone(),
        };
        self.last_l20 = Some((b, a));
        Some(row)
    }

    pub fn start_tap(&mut self) {
        self.tap = Some(Vec::new());
    }

    pub fn stop_tap(&mut self) -> Vec<DepthEvent> {
        self.tap.take().unwrap_or_default()
    }

    /// The top-N row after applying ev, or None if the top-N prices/qtys equal the last emitted row
    /// (the first row after a (re)sync is always emitted).
    fn l5_row(&mut self, ev: &DepthEvent) -> Option<L5Row> {
        let n = self.levels;
        let mut b = std::mem::take(&mut self.scratch_b);
        let mut a = std::mem::take(&mut self.scratch_a);
        self.book.top_into(Side::Bid, n, &mut b);
        self.book.top_into(Side::Ask, n, &mut a);
        if let Some((lb, la)) = &self.last_l5 {
            if *lb == b && *la == a {
                self.scratch_b = b;
                self.scratch_a = a;
                return None;
            }
        }
        let row = L5Row {
            symbol: self.symbol.clone(),
            t_ms: ev.t_ms,
            e_ms: ev.e_ms,
            recv_us: ev.recv_us,
            final_update_id: ev.last_id,
            bids: b.clone(),
            asks: a.clone(),
        };
        // keep the emitted levels as the comparison key; reuse the old key allocation as scratch
        let old = self.last_l5.replace((b, a));
        match old {
            Some((ob, oa)) => {
                self.scratch_b = ob;
                self.scratch_a = oa;
            }
            None => {
                self.scratch_b = Vec::with_capacity(n);
                self.scratch_a = Vec::with_capacity(n);
            }
        }
        Some(row)
    }
}

/// Replay events applied since a snapshot was requested on top of that snapshot.
/// Returns (book, final u) or None if the snapshot cannot be aligned.
pub fn shadow_from_snapshot(last_update_id: i64, bids: &[(f64, f64)], asks: &[(f64, f64)], tapped: &[DepthEvent]) -> Option<(LocalBook, i64)> {
    let mut book = LocalBook::from_snapshot(bids, asks);
    let mut last = last_update_id;
    let mut first = true;
    for ev in tapped {
        if ev.last_id <= last_update_id {
            continue;
        }
        if first {
            if ev.prev_id > last_update_id {
                return None;
            }
            first = false;
        }
        book.apply(&ev.bids, &ev.asks);
        last = ev.last_id;
    }
    Some((book, last))
}

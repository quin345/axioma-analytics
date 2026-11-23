//! order_book.py: the local book of one symbol, keyed by cTrader quote id.

use std::collections::HashMap;

use crate::proto::ProtoOaDepthEvent;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Side {
    Bid,
    Ask,
}

pub struct OrderBook {
    quotes: HashMap<u64, (Side, u64, u64)>,
    count: i64,
    /// Always true (kept for the record field `valid`, as in Python).
    pub valid: bool,
}

/// (price, size), cTrader's raw integers.
pub type Level = (u64, u64);

impl OrderBook {
    /// `start_seq`: Python starts the event counter at wall-clock microseconds (time.time_ns() // 1000)
    /// when the book is created, so eventSeq keeps rising across restarts.
    pub fn new(start_seq: i64) -> Self {
        OrderBook { quotes: HashMap::new(), count: start_seq, valid: true }
    }

    /// Apply one ProtoOADepthEvent; returns its sequence number. Deletions first, then new quotes;
    /// a quote with a bid is a bid (even if it also has an ask), one with neither is ignored.
    pub fn apply(&mut self, ev: &ProtoOaDepthEvent) -> i64 {
        self.count += 1;
        for id in &ev.deleted_quotes {
            self.quotes.remove(id);
        }
        for q in &ev.new_quotes {
            if let Some(b) = q.bid {
                self.quotes.insert(q.id, (Side::Bid, b, q.size));
            } else if let Some(a) = q.ask {
                self.quotes.insert(q.id, (Side::Ask, a, q.size));
            }
        }
        self.count
    }

    /// (bids, asks) best first. Python sorts the (price, size) tuples: bids descending, asks ascending,
    /// so equal prices are ordered by size the same way.
    pub fn snapshot(&self) -> (Vec<Level>, Vec<Level>) {
        let mut bids: Vec<Level> = Vec::new();
        let mut asks: Vec<Level> = Vec::new();
        for (side, p, s) in self.quotes.values() {
            match side {
                Side::Bid => bids.push((*p, *s)),
                Side::Ask => asks.push((*p, *s)),
            }
        }
        bids.sort_unstable_by(|a, b| b.cmp(a));
        asks.sort_unstable();
        (bids, asks)
    }

    pub fn len(&self) -> usize {
        self.quotes.len()
    }

    pub fn is_empty(&self) -> bool {
        self.quotes.is_empty()
    }
}

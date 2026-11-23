//! The message source: a JetStream pull consumer behind a small trait, so the loop can be tested
//! with a fake bus (ordering of writes and acks, lag-cap skips).

use async_nats::Subject;
use bytes::Bytes;
use std::time::Duration;

/// Delivery metadata from the ack reply subject (dataplane/pull.py ack_meta), without
/// async-nats Info parsing:
///   v1: $JS.ACK.<stream>.<consumer>.<delivered>.<sseq>.<cseq>.<ts>.<pending>
///   v2: $JS.ACK.<domain>.<account>.<stream>.<consumer>.<delivered>.<sseq>.<cseq>.<ts>.<pending>.<token>
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct AckMeta {
    pub delivered: u64,
    pub stream_seq: u64,
    /// when the server stored the message (ns since the epoch)
    pub ts_ns: i128,
    /// messages left in the consumer after this one
    pub pending: u64,
}

pub fn ack_meta(reply: &str) -> Option<AckMeta> {
    let mut t = [""; 12];
    let mut n = 0;
    for tok in reply.split('.') {
        if n == 12 {
            return None;
        }
        t[n] = tok;
        n += 1;
    }
    let o = match n {
        9 => 4,
        11 | 12 => 6,
        _ => return None,
    };
    Some(AckMeta {
        delivered: t[o].parse().ok()?,
        stream_seq: t[o + 1].parse().ok()?,
        ts_ns: t[o + 3].parse().ok()?,
        pending: t[o + 4].parse().ok()?,
    })
}

pub struct BusMsg {
    pub data: Bytes,
    pub subject: Subject,
    pub reply: Option<Subject>,
    pub meta: AckMeta,
}

/// What to ack after a batch is written.
#[derive(Debug, Clone)]
pub enum Acks {
    /// AckPolicy::All: the last message acks everything delivered before it
    Last(Option<Subject>),
    /// AckPolicy::Explicit: every message
    Each(Vec<Subject>),
}

impl Acks {
    pub fn new(ack_all: bool) -> Acks {
        if ack_all {
            Acks::Last(None)
        } else {
            Acks::Each(Vec::new())
        }
    }
    pub fn add(&mut self, reply: Option<&Subject>) {
        if let Some(r) = reply {
            match self {
                Acks::Last(l) => *l = Some(r.clone()),
                Acks::Each(v) => v.push(r.clone()),
            }
        }
    }
    pub fn count(&self) -> usize {
        match self {
            Acks::Last(l) => l.is_some() as usize,
            Acks::Each(v) => v.len(),
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct ConsumerState {
    pub num_pending: u64,
    pub num_ack_pending: u64,
    pub num_redelivered: u64,
    pub ack_floor_age_s: Option<f64>,
}

#[allow(async_fn_in_trait)]
pub trait Bus {
    /// The next message, None after `timeout` without one. Err = a transient fetch problem.
    async fn recv(&mut self, timeout: Duration) -> Result<Option<BusMsg>, String>;
    async fn ack(&mut self, acks: Acks) -> Result<(), String>;
    /// Copy a message that fails validation to ops.reject.<stream> (then it is acked with the batch).
    async fn reject(&mut self, msg: &BusMsg, reason: &str) -> Result<(), String>;
    async fn state(&mut self) -> Result<ConsumerState, String>;
    /// Lag cap: move the consumer to the end of the stream. Ok(Some((lo, hi))) = the stream
    /// sequences skipped (never delivered to this writer).
    async fn skip_to_end(&mut self) -> Result<Option<(u64, u64)>, String>;
    /// The ack policy of the consumer actually in use (true = All).
    fn ack_all(&self) -> bool;
    async fn close(&mut self);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_both_reply_formats() {
        let v1 = ack_meta("$JS.ACK.MD_BINANCE.bn_writer.1.12345.678.1795184745700123456.42").unwrap();
        assert_eq!(v1, AckMeta { delivered: 1, stream_seq: 12345, ts_ns: 1795184745700123456, pending: 42 });
        let v2 = ack_meta("$JS.ACK.dom.ACCHASH.MD_BINANCE.bn_writer.2.99.7.1795184745700123456.0.tok").unwrap();
        assert_eq!(v2, AckMeta { delivered: 2, stream_seq: 99, ts_ns: 1795184745700123456, pending: 0 });
        assert!(ack_meta("_INBOX.abc").is_none());
    }
}

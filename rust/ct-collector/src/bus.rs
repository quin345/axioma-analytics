//! The bus side (copied from rust/bn-collector): a bounded outbox per publisher (depth, spot) and a JetStream
//! publisher task per outbox.
//!
//! publish() is synchronous and O(1) (dataplane/publisher.py semantics): it assigns the next pseq,
//! stamps ts_pub, encodes the envelope and appends it to the outbox. It never awaits, so the
//! cTrader reader never waits on NATS. Unlike the Python publisher (drop OLDEST), a full outbox
//! drops the NEWEST message: nothing already queued is touched, the pseq is consumed anyway so the
//! loss shows downstream as a (run, pseq) gap, and it is counted (depth_dropped / spot_dropped).
//!
//! The publisher task puts messages on the wire strictly in pseq order with Nats-Msg-Id
//! "<type>:<key>" and keeps up to inflight_batches * batch acks pending. Failed messages (no ack,
//! timeout, no stream) are retried in pseq order with the same bytes after the in-flight ones have
//! settled; a retry can land after later messages (a gap that fills in as late), as in Python.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex};


use bytes::Bytes;
use tokio::sync::Notify;

use crate::event::{encode_envelope, src_run_fragment, Event};
use crate::log::V;

/// Counters with the key names of dataplane.metrics / Publisher (prefixed depth_ / spot_ in the log).
#[derive(Default)]
pub struct Metrics {
    pub published: AtomicU64,
    pub acked: AtomicU64,
    pub dropped: AtomicU64,
    pub dup_acks: AtomicU64,
    pub retried: AtomicU64,
    pub rejected: AtomicU64,
    pub ack_errors: AtomicU64,
    pub connect_errors: AtomicU64,
    pub disconnects: AtomicU64,
    pub reconnects: AtomicU64,
    pub nats_errors: AtomicU64,
    pub buffered: AtomicU64,
    pub inflight_batches: AtomicU64,
    /// f64 bits
    pub ack_ms_last: AtomicU64,
}

impl Metrics {
    pub fn inc(c: &AtomicU64, n: u64) {
        c.fetch_add(n, Relaxed);
    }

    /// Sorted (name, value) pairs, like Metrics.snapshot().
    pub fn snapshot(&self, prefix: &str) -> Vec<(String, V<'static>)> {
        let g = |c: &AtomicU64| c.load(Relaxed) as i64;
        let mut v: Vec<(String, V<'static>)> = vec![
            ("ack_errors".into(), V::I(g(&self.ack_errors))),
            ("ack_ms_last".into(), V::F(f64::from_bits(self.ack_ms_last.load(Relaxed)))),
            ("acked".into(), V::I(g(&self.acked))),
            ("buffered".into(), V::I(g(&self.buffered))),
            ("connect_errors".into(), V::I(g(&self.connect_errors))),
            ("disconnects".into(), V::I(g(&self.disconnects))),
            ("dropped".into(), V::I(g(&self.dropped))),
            ("dup_acks".into(), V::I(g(&self.dup_acks))),
            ("inflight_batches".into(), V::I(g(&self.inflight_batches))),
            ("nats_errors".into(), V::I(g(&self.nats_errors))),
            ("published".into(), V::I(g(&self.published))),
            ("reconnects".into(), V::I(g(&self.reconnects))),
            ("rejected".into(), V::I(g(&self.rejected))),
            ("retried".into(), V::I(g(&self.retried))),
        ];
        for (k, _) in v.iter_mut() {
            k.insert_str(0, prefix);
        }
        v
    }
}

pub struct Msg {
    pub subject: String,
    pub msg_id: String,
    pub data: Bytes,
    pub pseq: u64,
    pub attempts: u32,
}

struct Inner {
    q: VecDeque<Msg>,
    bytes: usize,
    pseq: u64,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Publish {
    Queued(u64),
    /// Outbox full: the newest message was dropped (its pseq is a gap).
    Dropped(u64),
    /// NaN/Infinity in the payload: not encodable (Python raises); pseq consumed.
    Invalid(u64),
}

pub type Clock = Arc<dyn Fn() -> i64 + Send + Sync>;

pub struct Outbox {
    inner: Mutex<Inner>,
    pub notify: Notify,
    pub max_msgs: usize,
    pub max_bytes: usize,
    pub metrics: Metrics,
    pub src: String,
    pub run: String,
    src_run: Vec<u8>,
    ts_pub: Clock,
    /// messages taken by the publisher task and not yet acked / given up
    pub outstanding: AtomicUsize,
    pub closing: AtomicBool,
}

impl Outbox {
    pub fn new(src: &str, run: &str, max_msgs: usize, max_bytes: usize, ts_pub: Clock) -> Self {
        Outbox {
            inner: Mutex::new(Inner { q: VecDeque::with_capacity(max_msgs.min(65_536)), bytes: 0, pseq: 0 }),
            notify: Notify::new(),
            max_msgs,
            max_bytes,
            metrics: Metrics::default(),
            src: src.to_string(),
            run: run.to_string(),
            src_run: src_run_fragment(src, run),
            ts_pub,
            outstanding: AtomicUsize::new(0),
            closing: AtomicBool::new(false),
        }
    }

    /// Enqueue one message (never blocks on I/O). ts_recv in microseconds.
    pub fn publish(&self, ev: &Event, ts_recv: i64) -> Publish {
        let mut g = self.inner.lock().unwrap();
        g.pseq += 1;
        let pseq = g.pseq;
        if ev.nonfinite {
            return Publish::Invalid(pseq);
        }
        Metrics::inc(&self.metrics.published, 1);
        if g.q.len() >= self.max_msgs || g.bytes >= self.max_bytes {
            Metrics::inc(&self.metrics.dropped, 1);
            return Publish::Dropped(pseq);
        }
        let mut data = Vec::with_capacity(ev.payload.len() + 256);
        encode_envelope(&mut data, ev, &self.src_run, pseq, ts_recv, (self.ts_pub)());
        g.bytes += data.len();
        g.q.push_back(Msg { subject: ev.subject.clone(), msg_id: ev.msg_id(), data: Bytes::from(data), pseq, attempts: 0 });
        self.metrics.buffered.store(g.q.len() as u64, Relaxed);
        drop(g);
        self.notify.notify_one();
        Publish::Queued(pseq)
    }

    /// Take up to n messages, oldest first.
    pub fn take(&self, n: usize) -> VecDeque<Msg> {
        let mut g = self.inner.lock().unwrap();
        let k = n.min(g.q.len());
        let out: VecDeque<Msg> = g.q.drain(..k).collect();
        for m in &out {
            g.bytes -= m.data.len();
        }
        self.metrics.buffered.store(g.q.len() as u64, Relaxed);
        out
    }

    pub fn len(&self) -> usize {
        self.inner.lock().unwrap().q.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn last_pseq(&self) -> u64 {
        self.inner.lock().unwrap().pseq
    }

    /// Messages not yet acknowledged by the bus (queued + taken by the publisher).
    pub fn unsent(&self) -> usize {
        self.len() + self.outstanding.load(Relaxed)
    }
}

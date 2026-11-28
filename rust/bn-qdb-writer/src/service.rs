//! The writer loop: pull -> decode/validate -> gap tracking -> ILP rows -> (one batch written
//! while the next is collected) -> ack after QuestDB confirmed the write.
//!
//! Ordering guarantee: a batch is acked only after its write returned success, and batches are
//! written and acked strictly in order (one in flight). With AckPolicy::All the single ack of
//! the last message of a batch therefore never covers an unwritten message (see README for the
//! redelivery caveat).

use crate::bus::{AckMeta, Acks, Bus, BusMsg};
use crate::config::Config;
use crate::envelope::{decode, MsgType};
use crate::gaps::{GapReporter, Obs};
use crate::json::py_str;
use crate::log;
use crate::metrics::{round, Metrics};
use crate::rows::{event_row, gap_row, visibility_row, Batch, Builder, Built, Names, BN_AGG_TRADE, BN_BOOK_TICKER, CT_DEPTH};
use crate::session::SessionDedupe;
use crate::sink::{execute, plan, IlpSend, WriteStats};
use bytes::Bytes;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::SyncSender;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, oneshot, watch};

// -- the writer thread -----------------------------------------------------------------------------

pub struct Job {
    pub batch: Batch,
    pub done: oneshot::Sender<Result<WriteStats, String>>,
}

/// One thread owns the ILP client. A failed write is retried in place (exponential backoff,
/// 1 s .. 30 s) until it succeeds or `abort` is set; nothing after it is written or acked
/// meanwhile, so the bus cursor never passes unwritten data.
pub fn spawn_writer<S: IlpSend + Send + 'static>(mut sink: S, chunk_rows: usize, abort: Arc<AtomicBool>) -> SyncSender<Job> {
    let (tx, rx) = std::sync::mpsc::sync_channel::<Job>(1);
    std::thread::Builder::new()
        .name("ilp-writer".into())
        .spawn(move || {
            let mut body = Vec::with_capacity(1 << 20);
            for job in rx {
                let mut p = plan(&job.batch, chunk_rows);
                let mut st = WriteStats::default();
                let mut delay = 1.0f64;
                let res = loop {
                    match execute(&job.batch, &mut p, &mut sink, &mut st, &mut body) {
                        Ok(()) => break Ok(()),
                        Err(e) => {
                            if abort.load(Ordering::SeqCst) {
                                break Err(e);
                            }
                            log::warn(&format!("sink write failed ({} rows): {}; retry in {:.0} s", job.batch.rows(), e, delay));
                            let until = Instant::now() + Duration::from_secs_f64(delay);
                            while Instant::now() < until && !abort.load(Ordering::SeqCst) {
                                std::thread::sleep(Duration::from_millis(50));
                            }
                            delay = f64::min(delay * 2.0, 30.0);
                        }
                    }
                };
                let _ = job.done.send(res.map(|_| st));
            }
        })
        .expect("spawn writer thread");
    tx
}

// -- the visibility probe thread ------------------------------------------------------------------

pub struct ProbeReq {
    /// probe group (PROBE_BN / PROBE_CT): one probe at a time per group
    pub group: usize,
    pub table: String,
    pub sql: String,
    pub recv_ts: i128,
}

pub struct ProbeRes {
    pub group: usize,
    pub table: String,
    pub recv_ts: i128,
    /// Ok(visible_us) | Err(true = timeout, false = error)
    pub visible: Result<i128, bool>,
}

/// Polls `SELECT 1 ... LIMIT 1` until the row is queryable (qdb_writer._probe_row).
pub fn spawn_prober(base: String, timeout_s: f64) -> (std::sync::mpsc::Sender<ProbeReq>, mpsc::UnboundedReceiver<ProbeRes>) {
    let (tx, rx) = std::sync::mpsc::channel::<ProbeReq>();
    let (otx, orx) = mpsc::unbounded_channel();
    std::thread::Builder::new()
        .name("probe".into())
        .spawn(move || {
            let agent = crate::sink::agent(Duration::from_secs(10));
            for req in rx {
                let end = Instant::now() + Duration::from_secs_f64(timeout_s);
                let mut visible = Err(true);
                while Instant::now() < end {
                    match crate::sink::exec(&agent, &base, &req.sql) {
                        Ok(body) => {
                            let now = log::now_us();
                            let count = body.get("count").and_then(|c| c.as_i64()).unwrap_or(0);
                            let has = body.get("dataset").and_then(|d| d.as_array()).map(|d| !d.is_empty()).unwrap_or(false);
                            if count >= 1 || has {
                                visible = Ok(now);
                                break;
                            }
                        }
                        Err(_) => {
                            visible = Err(false);
                            break;
                        }
                    }
                    std::thread::sleep(Duration::from_millis(10));
                }
                if otx.send(ProbeRes { group: req.group, table: req.table, recv_ts: req.recv_ts, visible }).is_err() {
                    break;
                }
            }
        })
        .expect("spawn probe thread");
    (tx, orx)
}

// -- the loop ---------------------------------------------------------------------------------------

/// Visibility probe groups (qdb_writer.PROBE_GROUP): bn_book_ticker and bn_agg_trade share the "bn"
/// slot, ct_depth has its own "ct" slot (a ct probe is not starved by Binance volume).
pub const PROBE_BN: usize = 0;
pub const PROBE_CT: usize = 1;
/// Probe candidate slots: the newest message with a row of book_ticker, agg_trade, ct_depth.
const CAND_BOOK_TICKER: usize = 0;
const CAND_AGG_TRADE: usize = 1;
const CAND_CT_DEPTH: usize = 2;
type Cands = [Option<Bytes>; 3];

struct Pending {
    batch: Batch,
    acks: Acks,
    msgs: u64,  // every message (valid or rejected): all are acked with the batch
    valid: u64, // envelopes that passed validation (Python sink "msgs")
    since: Instant,
    newest_pub: Option<i128>,
    newest_recv: Option<i128>,
    probe: Cands, // newest book_ticker / agg_trade / ct_depth message with a row
}

impl Pending {
    fn new(ack_all: bool) -> Pending {
        Pending {
            batch: Batch::default(),
            acks: Acks::new(ack_all),
            msgs: 0,
            valid: 0,
            since: Instant::now(),
            newest_pub: None,
            newest_recv: None,
            probe: [None, None, None],
        }
    }
}

struct InFlight {
    rx: oneshot::Receiver<Result<WriteStats, String>>,
    acks: Acks,
    msgs: u64,
    valid: u64,
    newest_pub: Option<i128>,
    newest_recv: Option<i128>,
    probe: Cands,
    t0: Instant,
}

/// Per-message counters, folded into the metrics at each metrics line.
#[derive(Default)]
struct Hot {
    fetched: i64,
    redelivered: i64,
    rejected: i64,
    bad_msgs: i64,
    skipped_msgs: i64,
    skipped_rows: i64,
    gaps: i64,
    gap_msgs: i64,
    late: i64,
    dups: i64,
    /// binance.trading_session messages equal to the last stored session of their market (not written)
    session_unchanged: i64,
}

enum Ev {
    Stop,
    Done(Result<Result<WriteStats, String>, oneshot::error::RecvError>),
    Msg(Result<Option<BusMsg>, String>),
}

pub struct Loop<'a, B: Bus> {
    cfg: &'a Config,
    pub bus: &'a mut B,
    names: Names,
    builder: Builder,
    writer: SyncSender<Job>,
    abort: Arc<AtomicBool>,
    stop: watch::Receiver<bool>,
    probe_tx: Option<std::sync::mpsc::Sender<ProbeReq>>,
    probe_rx: Option<mpsc::UnboundedReceiver<ProbeRes>>,
    probe_running: [bool; 2],
    last_probe: [Option<Instant>; 2],
    latencies: VecDeque<f64>,
    pub sink_m: Metrics,
    pub cons_m: Metrics,
    hot: Hot,
    pub gaps: GapReporter,
    t_mono: Instant,
    pend: Pending,
    extras: Batch,
    inflight: Option<InFlight>,
    last_skip: Option<Instant>,
    last_state: Instant,
    last_gaps: Instant,
    last_metrics: Instant,
    pub exit_code: i32,
    /// tests: every ack in order (number of messages acked)
    pub acked_msgs: u64,
    /// bn_trading_session change-only filter (seeded by main from the table before run)
    pub sessions: SessionDedupe,
}

impl<'a, B: Bus> Loop<'a, B> {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        cfg: &'a Config,
        bus: &'a mut B,
        writer: SyncSender<Job>,
        abort: Arc<AtomicBool>,
        stop: watch::Receiver<bool>,
        prober: Option<(std::sync::mpsc::Sender<ProbeReq>, mpsc::UnboundedReceiver<ProbeRes>)>,
    ) -> Self {
        let names = cfg.names();
        let ack_all = bus.ack_all();
        let (probe_tx, probe_rx) = match prober {
            Some((t, r)) => (Some(t), Some(r)),
            None => (None, None),
        };
        let now = Instant::now();
        Loop {
            cfg,
            bus,
            builder: cfg.builder(),
            names,
            writer,
            abort,
            stop,
            probe_tx,
            probe_rx,
            probe_running: [false; 2],
            last_probe: [None; 2],
            latencies: VecDeque::with_capacity(1000),
            sink_m: Metrics::default(),
            cons_m: Metrics::default(),
            hot: Hot::default(),
            gaps: GapReporter::new(cfg.gap_grace_s),
            t_mono: now,
            pend: Pending::new(ack_all),
            extras: Batch::default(),
            inflight: None,
            last_skip: None,
            last_state: now,
            last_gaps: now,
            last_metrics: now,
            exit_code: 0,
            acked_msgs: 0,
            sessions: SessionDedupe::default(),
        }
    }

    fn mono(&self) -> f64 {
        self.t_mono.elapsed().as_secs_f64()
    }

    pub async fn run(&mut self) -> i32 {
        let linger = Duration::from_secs_f64(self.cfg.linger_ms / 1000.0);
        loop {
            let timeout = if self.pend.msgs > 0 {
                linger.saturating_sub(self.pend.since.elapsed()).max(Duration::from_millis(1))
            } else {
                Duration::from_millis(500)
            };
            let ev = {
                let bus = &mut *self.bus;
                let infl = &mut self.inflight;
                let stop = &mut self.stop;
                let has_infl = infl.is_some();
                tokio::select! {
                    biased;
                    _ = stop.changed() => Ev::Stop,
                    r = async { (&mut infl.as_mut().unwrap().rx).await }, if has_infl => Ev::Done(r),
                    m = bus.recv(timeout) => Ev::Msg(m),
                }
            };
            match ev {
                Ev::Stop => break,
                Ev::Done(r) => {
                    let f = self.inflight.take().unwrap();
                    if !self.complete(f, r.unwrap_or_else(|_| Err("writer thread gone".into()))).await {
                        self.exit_code = 1;
                        break;
                    }
                }
                Ev::Msg(Ok(Some(m))) => self.handle(m).await,
                Ev::Msg(Ok(None)) => {}
                Ev::Msg(Err(e)) => {
                    self.cons_m.inc("fetch_errors", 1);
                    log::warn(&format!("fetch failed: {}", e));
                    tokio::time::sleep(Duration::from_millis(200)).await;
                }
            }
            if *self.stop.borrow() {
                break;
            }
            // flush: size -> now (waiting for the batch in flight); linger -> as soon as the writer is free
            let full = self.pend.msgs as usize >= self.cfg.max_batch_msgs;
            let due = self.pend.msgs > 0 && self.pend.since.elapsed() >= linger;
            let idle_extras = self.pend.msgs == 0 && !self.extras.is_empty();
            if (full || ((due || idle_extras) && self.inflight.is_none())) && !self.dispatch().await {
                self.exit_code = 1;
                break;
            }
            self.periodic().await;
        }
        self.shutdown().await;
        self.exit_code
    }

    async fn handle(&mut self, m: BusMsg) {
        let now_us = log::now_us();
        self.hot.fetched += 1;
        if m.meta.delivered > 1 {
            self.hot.redelivered += 1;
        }
        let mut rejected = None;
        match decode(&m.data, now_us) {
            Err(reason) => rejected = Some(reason),
            Ok(env) => {
                match self.gaps.observe(&env.src, &env.run, env.pseq, self.t_mono.elapsed().as_secs_f64()) {
                    Obs::Gap(lo, hi) => {
                        self.hot.gaps += 1;
                        self.hot.gap_msgs += (hi - lo + 1) as i64;
                        let run: String = env.run.chars().take(8).collect();
                        log::warn(&format!("gap: src={} run={} pseq {}..{} missing ({} messages)", env.src, run, lo, hi, hi - lo + 1));
                    }
                    Obs::Late => self.hot.late += 1,
                    Obs::Dup => self.hot.dups += 1,
                    _ => {}
                }
                let session = SessionDedupe::key(&env);
                let repeat = session.as_ref().is_some_and(|k| self.sessions.unchanged(k));
                let built = if repeat { Ok(Built::Rows(0, 0)) } else { self.builder.add(&mut self.pend.batch, &env) };
                if repeat {
                    self.hot.session_unchanged += 1;
                }
                match built {
                    Ok(Built::Rows(n, skipped)) => {
                        self.hot.skipped_rows += skipped as i64;
                        if n > 0 {
                            if let Some(k) = session {
                                self.sessions.record(k);
                            }
                        }
                        if n > 0 {
                            match env.ty {
                                MsgType::BookTicker => self.pend.probe[CAND_BOOK_TICKER] = Some(m.data.clone()),
                                MsgType::AggTrade => self.pend.probe[CAND_AGG_TRADE] = Some(m.data.clone()),
                                MsgType::CtDepth => self.pend.probe[CAND_CT_DEPTH] = Some(m.data.clone()),
                                _ => {}
                            }
                        }
                    }
                    Ok(Built::Unsupported) => self.hot.skipped_msgs += 1,
                    Err(e) => {
                        self.hot.bad_msgs += 1;
                        log::error(&format!("cannot build rows for {} seq {} ({}), skipped", m.subject, m.meta.stream_seq, e));
                    }
                }
                self.pend.valid += 1;
                self.pend.newest_pub = Some(env.ts_pub);
                self.pend.newest_recv = Some(env.ts_recv);
            }
        }
        if let Some(reason) = rejected {
            let mut delay = 1.0;
            loop {
                match self.bus.reject(&m, &reason).await {
                    Ok(()) => break,
                    Err(e) => {
                        log::warn(&format!("cannot publish reject ({}); retrying in {:.0} s", e, delay));
                        if *self.stop.borrow() {
                            break;
                        }
                        tokio::time::sleep(Duration::from_secs_f64(delay)).await;
                        delay = f64::min(delay * 2.0, 30.0);
                    }
                }
            }
            self.hot.rejected += 1;
            log::warn(&format!("rejected {}: {}", m.subject, reason));
        }
        if self.pend.msgs == 0 {
            self.pend.since = Instant::now();
        }
        self.pend.msgs += 1;
        self.pend.acks.add(m.reply.as_ref());
        self.cons_m.set("pending_last", m.meta.pending);
        if let Some(reason) = self.lag_exceeded(&m.meta, now_us) {
            self.skip(&reason).await;
        }
    }

    /// The lag cap: Some(reason) when the message is older than LAG_CAP_S (server store time)
    /// or more than LAG_CAP_PENDING messages wait behind it.
    fn lag_exceeded(&self, meta: &AckMeta, now_us: i128) -> Option<String> {
        if self.cfg.lag_cap_s <= 0.0 && self.cfg.lag_cap_pending == 0 {
            return None;
        }
        if let Some(t) = self.last_skip {
            if t.elapsed().as_secs_f64() < self.cfg.lag_cap_min_interval_s {
                return None;
            }
        }
        if self.cfg.lag_cap_s > 0.0 && meta.ts_ns > 0 {
            let age = (now_us * 1000 - meta.ts_ns) as f64 / 1e9;
            if age > self.cfg.lag_cap_s {
                return Some(format!("message age {:.1} s > LAG_CAP_S {} s", age, self.cfg.lag_cap_s));
            }
        }
        if self.cfg.lag_cap_pending > 0 && meta.pending > self.cfg.lag_cap_pending {
            return Some(format!("{} pending > LAG_CAP_PENDING {}", meta.pending, self.cfg.lag_cap_pending));
        }
        None
    }

    /// Write and ack what is in hand, move the durable to the end of the stream, record the
    /// skipped range (dp_gap src=lagskip:<stream>, from/to = stream sequences; dp_writer_event
    /// kind=lag_skip) and forget the per-producer sequences (the hole is not a producer gap).
    async fn skip(&mut self, reason: &str) {
        log::warn(&format!("lag cap: {}: writing the batch in hand, then skipping to the end of {}", reason, self.cfg.stream));
        if !self.dispatch().await || !self.wait_inflight().await {
            self.exit_code = 1;
            return;
        }
        let now = log::now_us();
        match self.bus.skip_to_end().await {
            Ok(Some((lo, hi))) => {
                let n = hi - lo + 1;
                self.sink_m.inc("lag_skips", 1);
                self.sink_m.inc("lag_skipped_msgs", n as i64);
                let src = format!("lagskip:{}", self.cfg.stream);
                gap_row(&mut self.extras, &self.names, &src, &self.cfg.durable, lo as i128, hi as i128, now);
                let detail = format!("stream={} durable={} skipped stream seq {}..{} ({} messages): {}", self.cfg.stream, self.cfg.durable, lo, hi, n, reason);
                event_row(&mut self.extras, &self.names, "lag_skip", &detail, now);
                log::warn(&format!("lag cap: skipped {} messages ({}..{}) on {}", n, lo, hi, self.cfg.stream));
            }
            Ok(None) => log::info("lag cap: nothing left to skip"),
            Err(e) => {
                self.sink_m.inc("lag_skip_errors", 1);
                log::error(&format!("lag cap: skip failed: {}", e));
            }
        }
        self.gaps.reset();
        self.last_skip = Some(Instant::now());
    }

    /// Hand the pending batch (+ bookkeeping rows) to the writer; waits for the batch in flight
    /// first. false = the writer is gone or gave up (shutdown).
    async fn dispatch(&mut self) -> bool {
        if !self.wait_inflight().await {
            return false;
        }
        let mut p = std::mem::replace(&mut self.pend, Pending::new(self.bus.ack_all()));
        if !self.extras.is_empty() {
            p.batch.append(&self.extras, &self.names);
            self.extras = Batch::default();
        }
        if p.msgs == 0 && p.batch.is_empty() {
            return true;
        }
        let (tx, rx) = oneshot::channel();
        if self.writer.send(Job { batch: p.batch, done: tx }).is_err() {
            log::error("writer thread is gone");
            return false;
        }
        self.inflight = Some(InFlight {
            rx,
            acks: p.acks,
            msgs: p.msgs,
            valid: p.valid,
            newest_pub: p.newest_pub,
            newest_recv: p.newest_recv,
            probe: p.probe,
            t0: Instant::now(),
        });
        true
    }

    async fn wait_inflight(&mut self) -> bool {
        match self.inflight.take() {
            None => true,
            Some(mut f) => {
                let r = (&mut f.rx).await.unwrap_or_else(|_| Err("writer thread gone".into()));
                self.complete(f, r).await
            }
        }
    }

    /// The write of a batch returned: ack it (only on success), then the metrics and the probe.
    async fn complete(&mut self, f: InFlight, r: Result<WriteStats, String>) -> bool {
        let st = match r {
            Ok(st) => st,
            Err(e) => {
                self.cons_m.inc("sink_errors", 1);
                log::error(&format!("batch of {} messages not written ({}); not acked, it will be redelivered", f.msgs, e));
                return false;
            }
        };
        let n_acks = f.acks.count();
        if n_acks > 0 {
            if let Err(e) = self.bus.ack(f.acks).await {
                self.cons_m.inc("ack_errors", 1);
                log::warn(&format!("{}", e));
            }
        }
        self.acked_msgs += f.msgs;
        let m = &mut self.sink_m;
        m.inc("rows", st.rows as i64);
        m.inc("batches", st.commits.values().sum::<u64>() as i64);
        m.inc("bad_rows", st.bad_rows as i64);
        m.inc("write_errors", st.write_errors as i64);
        if st.write_errors > 0 {
            self.cons_m.inc("sink_errors", st.write_errors as i64);
        }
        for (t, n) in &st.commits {
            m.inc(&format!("commits.{}", t), *n as i64);
        }
        for (t, n) in &st.rows_by_table {
            m.inc(&format!("rows.{}", t), *n as i64);
        }
        m.set("write_ms_last", round(f.t0.elapsed().as_secs_f64() * 1000.0, 2));
        m.inc("msgs", f.valid as i64);
        let now = log::now_us();
        if let Some(r) = f.newest_recv {
            m.set("ilp_lag_ms_last", round((now - r) as f64 / 1000.0, 2));
            self.cons_m.set("recv_lag_ms_last", round((now - r) as f64 / 1000.0, 2));
        }
        if let Some(p) = f.newest_pub {
            self.cons_m.set("lag_ms_last", round((now - p) as f64 / 1000.0, 2));
        }
        self.cons_m.inc("processed", f.valid as i64);
        self.maybe_probe(&f.probe);
        true
    }

    /// One probe at a time per group, every PROBE_INTERVAL_S (qdb_writer._maybe_probe): group bn = the
    /// newest book_ticker row of the batch, else the newest agg_trade row; group ct = the newest
    /// ct_depth row.
    fn maybe_probe(&mut self, cand: &Cands) {
        if self.cfg.probe_interval_s <= 0.0 || self.probe_tx.is_none() {
            return;
        }
        for (group, slots) in [(PROBE_BN, &[CAND_BOOK_TICKER, CAND_AGG_TRADE][..]), (PROBE_CT, &[CAND_CT_DEPTH][..])] {
            if self.probe_running[group] {
                continue;
            }
            if let Some(t) = self.last_probe[group] {
                if t.elapsed().as_secs_f64() < self.cfg.probe_interval_s {
                    continue;
                }
            }
            for &i in slots {
                let Some(data) = &cand[i] else { continue };
                let Some(req) = self.probe_request(group, i, data) else { continue };
                if self.probe_tx.as_ref().unwrap().send(req).is_ok() {
                    self.probe_running[group] = true;
                    self.last_probe[group] = Some(Instant::now());
                }
                break;
            }
        }
    }

    /// `SELECT 1 FROM <table> WHERE ts = .. AND <symbols> AND <key column> = .. LIMIT 1`
    /// (qdb_writer._probe_row with PROBE_KEYS); None if the message has no usable key.
    fn probe_request(&self, group: usize, cand: usize, data: &Bytes) -> Option<ProbeReq> {
        let env = decode(data, log::now_us()).ok()?;
        let p = &env.payload;
        let (logical, keycol, key, symbols) = match cand {
            CAND_BOOK_TICKER => (BN_BOOK_TICKER, "update_id", p.update_id.get(), vec![("symbol", p.symbol.get())]),
            CAND_AGG_TRADE => (BN_AGG_TRADE, "agg_id", p.agg_id.get(), vec![("symbol", p.symbol.get())]),
            _ => (CT_DEPTH, "event_seq", p.eventSeq.get(), vec![("account", p.ctidTraderAccountId.get()), ("symbol_id", p.symbolId.get())]),
        };
        let key = match key {
            Some(crate::json::J::Int(k)) => *k,
            Some(crate::json::J::Float(f)) => f.trunc() as i128,
            _ => return None,
        };
        let mut wh = Vec::new();
        for (col, v) in symbols {
            match v.map(py_str) {
                Some(Ok(Some(s))) => wh.push(format!("{} = '{}'", col, s.replace('\'', ""))),
                _ => return None,
            }
        }
        let at = env.ts_exch?;
        let table = self.names.phys[logical].clone();
        let sql = format!("SELECT 1 FROM {} WHERE ts = cast({} as timestamp) AND {} AND {} = {} LIMIT 1", table, at, wh.join(" AND "), keycol, key);
        Some(ProbeReq { group, table, sql, recv_ts: env.ts_recv })
    }

    fn drain_probes(&mut self) {
        let Some(rx) = self.probe_rx.as_mut() else { return };
        while let Ok(r) = rx.try_recv() {
            self.probe_running[r.group] = false;
            match r.visible {
                Ok(vis) => {
                    let lat = vis - r.recv_ts;
                    if self.latencies.len() == 1000 {
                        self.latencies.pop_front();
                    }
                    self.latencies.push_back(lat as f64 / 1000.0);
                    self.sink_m.set("visible_ms_last", round(lat as f64 / 1000.0, 2));
                    visibility_row(&mut self.extras, &self.names, &r.table, r.recv_ts, lat, vis);
                }
                Err(true) => self.sink_m.inc("probe_timeouts", 1),
                Err(false) => self.sink_m.inc("probe_errors", 1),
            }
        }
    }

    async fn periodic(&mut self) {
        self.drain_probes();
        if self.last_state.elapsed() >= Duration::from_secs(5) {
            self.last_state = Instant::now();
            match self.bus.state().await {
                Ok(s) => {
                    self.cons_m.set("num_pending", s.num_pending);
                    self.cons_m.set("num_ack_pending", s.num_ack_pending);
                    self.cons_m.set("num_redelivered_server", s.num_redelivered);
                    self.cons_m.set("ack_floor_age_s", s.ack_floor_age_s);
                }
                Err(e) => log::warn(&format!("consumer info failed: {}", e)),
            }
        }
        if self.last_gaps.elapsed() >= Duration::from_secs(5) {
            self.last_gaps = Instant::now();
            let now = log::now_us();
            let mono = self.mono();
            for (src, run, lo, hi) in self.gaps.due(mono) {
                let short: String = run.chars().take(8).collect();
                log::error(&format!(
                    "gap confirmed: stream={} src={} run={} pseq {}..{} missing ({} messages)",
                    self.cfg.stream, src, short, lo, hi, hi - lo + 1
                ));
                gap_row(&mut self.extras, &self.names, &src, &run, lo, hi, now);
                self.sink_m.inc("gaps_reported", 1);
            }
        }
        if self.last_metrics.elapsed().as_secs_f64() >= self.cfg.metrics_interval_s {
            self.last_metrics = Instant::now();
            log::info(&format!("metrics {}", self.metrics_json()));
        }
    }

    fn fold_hot(&mut self) {
        let h = std::mem::take(&mut self.hot);
        let c = &mut self.cons_m;
        for (k, v) in [
            ("fetched", h.fetched),
            ("redelivered", h.redelivered),
            ("rejected", h.rejected),
            ("gaps", h.gaps),
            ("gap_msgs", h.gap_msgs),
            ("late", h.late),
            ("dups", h.dups),
        ] {
            if v != 0 || c.get(k) != 0 {
                c.inc(k, v);
            }
        }
        let s = &mut self.sink_m;
        for (k, v) in [
            ("bad_msgs", h.bad_msgs),
            ("skipped_msgs", h.skipped_msgs),
            ("skipped_rows", h.skipped_rows),
            ("session_unchanged", h.session_unchanged),
        ] {
            if v != 0 || s.get(k) != 0 {
                s.inc(k, v);
            }
        }
    }

    /// {"sink":{...},"visible_ms_p50_p99":[p50,p99],"<stream>":{...,"open_gaps":n}} like Python.
    pub fn metrics_json(&mut self) -> String {
        self.fold_hot();
        let sink = serde_json::Value::Object(self.sink_m.snapshot());
        let mut cons = self.cons_m.snapshot();
        cons.insert("open_gaps".into(), self.gaps.open_count().into());
        let mut out = format!("{{\"sink\":{}", sink);
        if !self.latencies.is_empty() {
            let mut v: Vec<f64> = self.latencies.iter().copied().collect();
            v.sort_by(|a, b| a.partial_cmp(b).unwrap());
            let p50 = v[v.len() / 2];
            let p99 = v[usize::min(v.len() - 1, (v.len() as f64 * 0.99) as usize)];
            out += &format!(",\"visible_ms_p50_p99\":[{},{}]", round(p50, 1), round(p99, 1));
        }
        out += &format!(",{}:{}}}", serde_json::Value::from(self.cfg.stream.clone()), serde_json::Value::Object(cons));
        out
    }

    /// SIGTERM: write and ack the batch in hand within STOP_TIMEOUT_S, then a stop event.
    async fn shutdown(&mut self) {
        let budget = Duration::from_secs_f64(self.cfg.stop_timeout_s);
        let ok = matches!(
            tokio::time::timeout(budget, async {
                let a = self.dispatch().await;
                a && self.wait_inflight().await
            })
            .await,
            Ok(true)
        );
        if ok {
            let detail = format!("exit={}", self.exit_code);
            event_row(&mut self.extras, &self.names, "stop", &detail, log::now_us());
            let _ = tokio::time::timeout(Duration::from_secs(5), async {
                let a = self.dispatch().await;
                a && self.wait_inflight().await
            })
            .await;
        } else {
            self.abort.store(true, Ordering::SeqCst);
            self.exit_code = 1;
            log::error("the batch in hand was not written in time: left unacked (it will be redelivered)");
        }
        self.bus.close().await;
        let m = self.metrics_json();
        log::info(&format!("stopped: exit={} metrics {}", self.exit_code, m));
    }
}

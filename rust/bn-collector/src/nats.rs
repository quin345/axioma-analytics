//! JetStream publisher task (one per outbox) on a shared async-nats connection.

use std::collections::VecDeque;
use std::future::{Future, IntoFuture};
use std::pin::Pin;
use std::sync::atomic::Ordering::Relaxed;
use std::sync::Arc;
use std::time::{Duration, Instant};

use async_nats::jetstream::context::PublishErrorKind;
use async_nats::jetstream::publish::PublishAck;
use async_nats::jetstream::{self, context::PublishError};

use futures_util::FutureExt;

use crate::bus::{Metrics, Msg, Outbox};
use crate::log::{self, V};

pub const MSG_ID_HEADER: &str = "Nats-Msg-Id";
/// A message the server keeps refusing (API error) is dropped after this many attempts.
pub const MAX_API_ERRORS: u32 = 20;

type AckFut = Pin<Box<dyn Future<Output = Result<PublishAck, PublishError>> + Send>>;

pub struct PubCfg {
    pub batch: usize,
    pub window: usize,
    /// wait up to this long for a batch to fill before putting it on the wire (0 = never wait)
    pub linger: Duration,
}

/// Connect (retrying forever with backoff, like dataplane.Publisher), with event callbacks that
/// count into every given metrics set.
pub async fn connect(url: &str, name: &str, metrics: Vec<Arc<Outbox>>) -> async_nats::Client {
    let mut backoff = 0.5f64;
    loop {
        let m2 = metrics.clone();
        let had_disc = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let opts = async_nats::ConnectOptions::new()
            .name(name)
            .connection_timeout(Duration::from_secs(2))
            .max_reconnects(None::<usize>)
            .reconnect_delay_callback(|n| Duration::from_millis(if n == 0 { 0 } else { 500 }))
            .event_callback(move |ev| {
                let m = m2.clone();
                let hd = had_disc.clone();
                async move {
                    match ev {
                        async_nats::Event::Disconnected => {
                            hd.store(true, Relaxed);
                            for o in &m {
                                Metrics::inc(&o.metrics.disconnects, 1);
                            }
                            log::warn("nats disconnected, buffering", &[]);
                        }
                        async_nats::Event::Connected => {
                            if hd.swap(false, Relaxed) {
                                for o in &m {
                                    Metrics::inc(&o.metrics.reconnects, 1);
                                }
                                log::info("nats reconnected", &[]);
                            }
                        }
                        async_nats::Event::Closed | async_nats::Event::Draining => {
                            log::info("nats connection closed", &[]);
                        }
                        other => {
                            for o in &m {
                                Metrics::inc(&o.metrics.nats_errors, 1);
                            }
                            log::warn("nats error", &[("err", V::Str(other.to_string()))]);
                        }
                    }
                }
            });
        match opts.connect(url).await {
            Ok(c) => return c,
            Err(e) => {
                for o in &metrics {
                    Metrics::inc(&o.metrics.connect_errors, 1);
                }
                let buffered: usize = metrics.iter().map(|o| o.len()).sum();
                log::warn("cannot connect to NATS", &[("err", V::Str(e.to_string())), ("buffered", V::I(buffered as i64))]);
                tokio::time::sleep(Duration::from_secs_f64(backoff)).await;
                backoff = (backoff * 2.0).min(5.0);
            }
        }
    }
}

pub fn context(client: async_nats::Client, window: usize) -> jetstream::Context {
    jetstream::context::ContextBuilder::new()
        .timeout(Duration::from_secs(5))
        .ack_timeout(Duration::from_secs(5))
        .max_ack_inflight(window.max(1) + 16)
        .build(client)
}

struct InFlight {
    msg: Msg,
    ack: AckFut,
    t: Instant,
}

enum Outcome {
    Ok(bool),
    Retry,
    Api(String),
}

fn classify(r: Result<PublishAck, PublishError>) -> Outcome {
    match r {
        Ok(a) => Outcome::Ok(a.duplicate),
        Err(e) => match e.kind() {
            PublishErrorKind::Other | PublishErrorKind::WrongLastMessageId | PublishErrorKind::WrongLastSequence => {
                Outcome::Api(e.to_string())
            }
            _ => Outcome::Retry,
        },
    }
}

/// Drain `ob` to JetStream until `ob.closing` is set and everything is acked (or the task is
/// aborted by the caller's shutdown deadline).
pub async fn run_publisher(ob: Arc<Outbox>, client: async_nats::Client, js: jetstream::Context, cfg: PubCfg) {
    let m = &ob.metrics;
    let mut retry: VecDeque<Msg> = VecDeque::new();
    let mut local: VecDeque<Msg> = VecDeque::new();
    let mut inflight: VecDeque<InFlight> = VecDeque::new();
    let mut failed: Vec<Msg> = Vec::new();
    let mut send_backoff = 0.1f64;
    let mut last_err: Option<String> = None;
    let mut last_fill = Instant::now();
    loop {
        ob.outstanding.store(retry.len() + local.len() + inflight.len() + failed.len(), Relaxed);
        m.inflight_batches.store(inflight.len().div_ceil(cfg.batch.max(1)) as u64, Relaxed);
        if !failed.is_empty() && inflight.is_empty() {
            // everything in flight has settled: retry all failures first, in pseq order
            let n = failed.len();
            Metrics::inc(&m.retried, n as u64);
            log::warn(
                "publish failed, will retry",
                &[
                    ("stream", V::Str(ob.src.clone())),
                    ("failed", V::I(n as i64)),
                    ("err", V::Str(last_err.take().unwrap_or_else(|| "no/failed ack".into()))),
                    ("buffered", V::I(ob.len() as i64)),
                ],
            );
            let mut all: Vec<Msg> = failed.drain(..).chain(retry.drain(..)).chain(local.drain(..)).collect();
            all.sort_by_key(|x| x.pseq);
            retry = all.into();
            tokio::time::sleep(Duration::from_secs_f64(send_backoff)).await;
            send_backoff = (send_backoff * 2.0).min(1.0);
            continue;
        }
        if ob.closing.load(Relaxed) && retry.is_empty() && local.is_empty() && inflight.is_empty() && failed.is_empty() && ob.is_empty() {
            ob.outstanding.store(0, Relaxed);
            return;
        }
        if inflight.is_empty() && client.connection_state() != async_nats::connection::State::Connected {
            tokio::time::sleep(Duration::from_millis(200)).await;
            continue;
        }
        // linger: let a small batch accumulate (one write syscall for many messages instead of one each)
        if !cfg.linger.is_zero() && retry.is_empty() && local.is_empty() && failed.is_empty() && inflight.len() < cfg.window {
            let n = ob.len();
            let due = last_fill + cfg.linger;
            if n > 0 && n < cfg.batch && Instant::now() < due {
                tokio::time::sleep_until(due.into()).await;
            }
        }
        last_fill = Instant::now();
        // put messages on the wire, in order, while the ack window has room
        let mut sent = 0usize;
        while failed.is_empty() && inflight.len() < cfg.window {
            let next = match retry.pop_front() {
                Some(x) => Some(x),
                None => {
                    if local.is_empty() {
                        local = ob.take(cfg.batch);
                    }
                    local.pop_front()
                }
            };
            let Some(msg) = next else { break };
            let mut h = async_nats::HeaderMap::new();
            h.insert(MSG_ID_HEADER, msg.msg_id.as_str());
            match js.publish_with_headers(msg.subject.clone(), h, msg.data.clone()).await {
                Ok(f) => inflight.push_back(InFlight { msg, ack: f.into_future(), t: Instant::now() }),
                Err(e) if e.kind() == PublishErrorKind::MaxPayloadExceeded => {
                    Metrics::inc(&m.rejected, 1);
                    log::error("message rejected, dropped", &[("err", V::Str(e.to_string())), ("subject", V::Str(msg.subject.clone())), ("id", V::Str(msg.msg_id.clone()))]);
                }
                Err(e) => {
                    last_err = Some(e.to_string());
                    failed.push(msg);
                }
            }
            sent += 1;
            if sent % 128 == 0 {
                tokio::task::yield_now().await;
            }
        }
        if inflight.is_empty() {
            if failed.is_empty() {
                // idle: wait for new messages
                let _ = tokio::time::timeout(Duration::from_millis(500), ob.notify.notified()).await;
            }
            continue;
        }
        let can_send = failed.is_empty() && inflight.len() < cfg.window;
        let res = {
            let head = &mut inflight.front_mut().expect("non-empty").ack;
            tokio::select! {
                biased;
                r = head => Some(r),
                _ = ob.notify.notified(), if can_send => None,
            }
        };
        if let Some(res) = res {
            let f = inflight.pop_front().expect("non-empty");
            settle(m, f, res, &mut failed, &mut last_err, &mut send_backoff);
            // settle every ack that has already arrived, in order, without another loop round
            while let Some(front) = inflight.front_mut() {
                match (&mut front.ack).now_or_never() {
                    Some(r) => {
                        let f = inflight.pop_front().expect("non-empty");
                        settle(m, f, r, &mut failed, &mut last_err, &mut send_backoff);
                    }
                    None => break,
                }
            }
        }
    }
}

fn settle(m: &Metrics, f: InFlight, res: Result<PublishAck, PublishError>, failed: &mut Vec<Msg>, last_err: &mut Option<String>, send_backoff: &mut f64) {
    let InFlight { mut msg, t: t0, .. } = f;
    match classify(res) {
        Outcome::Ok(dup) => {
            Metrics::inc(&m.acked, 1);
            if dup {
                Metrics::inc(&m.dup_acks, 1);
            }
            *send_backoff = 0.1;
            // round(ms, 2) like the Python publisher
            m.ack_ms_last.store(((t0.elapsed().as_secs_f64() * 100_000.0).round() / 100.0).to_bits(), Relaxed);
        }
        Outcome::Retry => failed.push(msg),
        Outcome::Api(err) => {
            Metrics::inc(&m.ack_errors, 1);
            msg.attempts += 1;
            if msg.attempts >= MAX_API_ERRORS {
                Metrics::inc(&m.rejected, 1);
                log::error("message refused, dropped", &[("attempts", V::I(msg.attempts as i64)), ("err", V::Str(err)), ("subject", V::Str(msg.subject.clone())), ("id", V::Str(msg.msg_id.clone()))]);
            } else {
                *last_err = Some(err);
                failed.push(msg);
            }
        }
    }
}

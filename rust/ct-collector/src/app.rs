//! The async driver: the cTrader connection (TLS, framing, the 5 msg/s send queue, heartbeats, request
//! timeouts) and the timers of main.py (stall check, token watch, bus health, stats), on one
//! single-threaded tokio runtime. Mirrors the Twisted behaviour of ctrader_open_api + main.py:
//! no reconnect after a connection was made (any disconnect is fatal), connect attempts are retried
//! with backoff (Twisted ClientService), the first error wins.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::Arc;
use std::time::{Duration, Instant};

use bytes::BytesMut;
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadHalf, WriteHalf};
use tokio::net::TcpStream;
use tokio::signal::unix::{signal, SignalKind};
use tokio::time::{interval_at, MissedTickBehavior};

use crate::config::{Config, PORT};
use crate::core::Core;
use crate::log::{self, V};
use crate::session::{self, Action, Request, Session};
use crate::token::{self as tok, TokenWatch};

pub trait Io: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> Io for T {}

/// Why the main loop ended.
#[derive(Debug, Clone, PartialEq)]
pub enum Stop {
    /// SIGTERM / SIGINT: clean shutdown, exit 0
    Signal(&'static str),
    /// Collector.fatal: exit 1
    Fatal(String),
    /// a rejected or invalidated token: explain, then exit 1
    TokenError(String),
    /// Collector.restart (TokenWatch): exit 0, systemd restarts onto the new token
    Restart(String),
}

fn disc(e: impl std::fmt::Display) -> Stop {
    Stop::Fatal(format!("Disconnected from cTrader: {}", e))
}

/// Where to connect: (Some(SNI host) for TLS or None for plain TCP, address host, port).
pub fn endpoint(cfg: &Config) -> Result<(Option<String>, String, u16), String> {
    let Some(ep) = &cfg.ctrader_endpoint else {
        return Ok((Some(cfg.host().to_string()), cfg.host().to_string(), PORT));
    };
    let (tls, rest) = if let Some(r) = ep.strip_prefix("tcp://") {
        (false, r)
    } else if let Some(r) = ep.strip_prefix("tls://") {
        (true, r)
    } else {
        return Err(format!("CTRADER_ENDPOINT must be tcp://HOST:PORT or tls://HOST:PORT, got {}", tok::py_repr_str(ep)));
    };
    let (h, p) = rest.rsplit_once(':').ok_or_else(|| format!("CTRADER_ENDPOINT has no port: {}", tok::py_repr_str(ep)))?;
    let port: u16 = p.parse().map_err(|_| format!("CTRADER_ENDPOINT has a bad port: {}", tok::py_repr_str(ep)))?;
    Ok((if tls { Some(h.to_string()) } else { None }, h.to_string(), port))
}

async fn connect_once(sni: &Option<String>, host: &str, port: u16) -> Result<Box<dyn Io>, String> {
    let tcp = tokio::time::timeout(Duration::from_secs(30), TcpStream::connect((host, port)))
        .await
        .map_err(|_| "connect timed out after 30 s".to_string())?
        .map_err(|e| e.to_string())?;
    let _ = tcp.set_nodelay(true);
    let Some(name) = sni else {
        return Ok(Box::new(tcp));
    };
    let mut roots = rustls::RootCertStore::empty();
    roots.extend(webpki_roots::TLS_SERVER_ROOTS.iter().cloned());
    let config = rustls::ClientConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()))
        .with_safe_default_protocol_versions()
        .map_err(|e| e.to_string())?
        .with_root_certificates(roots)
        .with_no_client_auth();
    let server = rustls::pki_types::ServerName::try_from(name.clone()).map_err(|e| e.to_string())?;
    let connector = tokio_rustls::TlsConnector::from(Arc::new(config));
    let tls = tokio::time::timeout(Duration::from_secs(30), connector.connect(server, tcp))
        .await
        .map_err(|_| "TLS handshake timed out after 30 s".to_string())?
        .map_err(|e| e.to_string())?;
    Ok(Box::new(tls))
}

/// Twisted ClientService: retry a failed connect attempt forever, delay min(1.5^n, 60) s + jitter.
async fn connect_forever(sni: Option<String>, host: String, port: u16) -> Box<dyn Io> {
    let mut failures: i32 = 0;
    loop {
        match connect_once(&sni, &host, port).await {
            Ok(s) => return s,
            Err(e) => {
                failures += 1;
                let delay = 1.5f64.powi(failures).min(60.0) + jitter();
                log::warn(
                    "cTrader connect failed, retrying",
                    &[
                        ("host", V::Str(host.clone())),
                        ("port", V::I(port as i64)),
                        ("err", V::Str(e)),
                        ("retry_in_s", V::F((delay * 10.0).round() / 10.0)),
                    ],
                );
                tokio::time::sleep(Duration::from_secs_f64(delay)).await;
            }
        }
    }
}

fn jitter() -> f64 {
    let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.subsec_nanos()).unwrap_or(0);
    (n % 1000) as f64 / 1000.0
}

struct Queued {
    client_msg_id: Option<String>,
    data: Vec<u8>,
}

struct Conn {
    rd: ReadHalf<Box<dyn Io>>,
    wr: WriteHalf<Box<dyn Io>>,
    buf: BytesMut,
    queue: VecDeque<Queued>,
    last_send: Option<Instant>,
}

impl Conn {
    fn new(io: Box<dyn Io>) -> Self {
        let (rd, wr) = tokio::io::split(io);
        Conn { rd, wr, buf: BytesMut::with_capacity(64 * 1024), queue: VecDeque::new(), last_send: None }
    }

    /// Instant write (TcpProtocol.sendString), bounded so a stuck peer cannot hang the loop.
    async fn write(&mut self, data: &[u8]) -> Result<(), String> {
        match tokio::time::timeout(Duration::from_secs(30), self.wr.write_all(data)).await {
            Ok(Ok(())) => {
                self.last_send = Some(Instant::now());
                Ok(())
            }
            Ok(Err(e)) => Err(e.to_string()),
            Err(_) => Err("write timed out after 30 s".into()),
        }
    }
}

/// The next complete frame (cancel-safe: partial data stays in conn.buf). Never resolves without a conn.
async fn next_frame(conn: Option<&mut Conn>) -> Result<bytes::Bytes, String> {
    let Some(c) = conn else {
        return std::future::pending().await;
    };
    loop {
        if let Some(f) = session::take_frame(&mut c.buf)? {
            return Ok(f);
        }
        match c.rd.read_buf(&mut c.buf).await {
            Ok(0) => return Err("Connection was closed cleanly.".into()),
            Ok(_) => {}
            Err(e) => return Err(e.to_string()),
        }
    }
}

type ConnectFut = std::pin::Pin<Box<dyn std::future::Future<Output = Box<dyn Io>> + Send>>;

async fn connected(fut: &mut Option<ConnectFut>) -> Box<dyn Io> {
    match fut.as_mut() {
        Some(f) => f.await,
        None => std::future::pending().await,
    }
}

/// Timers of the loop (tests shorten them).
pub struct Timing {
    pub send_every: Duration,
    pub heartbeat_every: Duration,
    pub response_timeout: Duration,
    pub idle_heartbeat: Duration,
    pub token_check_every: Duration,
}

impl Default for Timing {
    fn default() -> Self {
        Timing {
            send_every: Duration::from_secs(1),
            heartbeat_every: Duration::from_secs_f64(session::HEARTBEAT_SECONDS),
            response_timeout: Duration::from_secs_f64(session::RESPONSE_TIMEOUT_S),
            idle_heartbeat: Duration::from_secs_f64(session::IDLE_HEARTBEAT_S),
            token_check_every: Duration::from_secs_f64(tok::CHECK_SECONDS),
        }
    }
}

pub fn wall_s() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

type Pending = HashMap<String, (&'static str, Instant, bool)>;

/// Queue the requests (each with a fresh clientMsgId and a reply deadline); the first Fatal/TokenError
/// ends the loop.
fn apply(acts: Vec<Action>, c: &mut Conn, pending: &mut Pending, next_id: &mut u64, t: &Timing) -> Option<Stop> {
    for a in acts {
        match a {
            Action::Send(r) => {
                if r.payload_type == session::HEARTBEAT {
                    c.queue.push_back(Queued { client_msg_id: None, data: session::heartbeat_frame() });
                    continue;
                }
                *next_id += 1;
                let id = format!("ctc-{}", next_id);
                pending.insert(id.clone(), (r.name, Instant::now() + t.response_timeout, r.fatal_on_timeout));
                let data = session::frame(r.payload_type, r.payload, Some(id.clone()));
                c.queue.push_back(Queued { data, client_msg_id: Some(id) });
            }
            Action::Fatal(s) => return Some(Stop::Fatal(s)),
            Action::TokenError(s) => return Some(Stop::TokenError(s)),
        }
    }
    None
}

pub fn clone_v(v: &V) -> V<'static> {
    match v {
        V::S(s) => V::Str(s.to_string()),
        V::Str(s) => V::Str(s.clone()),
        V::I(i) => V::I(*i),
        V::F(f) => V::F(*f),
        V::B(b) => V::B(*b),
        V::Null => V::Null,
        V::List(l) => V::List(l.clone()),
    }
}

/// One send-loop tick (TcpProtocol._sendStrings): up to 5 queued messages, or an instant heartbeat when
/// the queue is empty and nothing was sent for 20 s.
async fn send_tick(c: &mut Conn, pending: &Pending, t: &Timing) -> Result<(), String> {
    if c.queue.is_empty() {
        if c.last_send.is_none_or(|l| l.elapsed() > t.idle_heartbeat) {
            c.write(&session::heartbeat_frame()).await?;
        }
        return Ok(());
    }
    let n = c.queue.len().min(session::MESSAGES_PER_SECOND);
    let mut batch = Vec::new();
    for _ in 0..n {
        let q = c.queue.pop_front().expect("queued");
        // a request whose reply already timed out is not sent (isCanceled)
        if let Some(id) = &q.client_msg_id {
            if !pending.contains_key(id) {
                continue;
            }
        }
        batch.extend_from_slice(&q.data);
    }
    if !batch.is_empty() {
        c.write(&batch).await?;
    }
    c.last_send = Some(Instant::now());
    Ok(())
}

/// Request timeouts (Client.send addTimeout): Some(stop) for a fatal one, the others are logged.
fn expire(pending: &mut Pending) -> Option<Stop> {
    let now = Instant::now();
    let mut expired: Vec<(String, Instant)> = pending.iter().filter(|(_, v)| v.1 <= now).map(|(k, v)| (k.clone(), v.1)).collect();
    expired.sort_by_key(|x| x.1);
    for (id, _) in expired {
        let (name, _, fatal) = pending.remove(&id).expect("pending");
        if fatal {
            return Some(Stop::Fatal(format!("No reply to {} within timeout", name)));
        }
        log::info(&format!("No reply to {} within timeout", name), &[]);
    }
    None
}

/// Run until a stop condition and return it (the caller flushes the bus and decides the exit code).
pub async fn run(cfg: &Config, core: &mut Core, sess: &mut Session, watch: &mut Option<TokenWatch>, nats_up: Arc<AtomicBool>, t: Timing) -> Stop {
    let (sni, host, port) = match endpoint(cfg) {
        Ok(x) => x,
        Err(e) => return Stop::Fatal(e),
    };
    let mut term = signal(SignalKind::terminate()).expect("SIGTERM handler");
    let mut int = signal(SignalKind::interrupt()).expect("SIGINT handler");
    let mut connecting: Option<ConnectFut> = Some(Box::pin(connect_forever(sni, host, port)));
    let mut conn: Option<Conn> = None;
    let mut pending: Pending = HashMap::new();
    let mut next_id: u64 = 0;

    let now = tokio::time::Instant::now();
    let mut sends = interval_at(now + t.send_every, t.send_every);
    let mut hb = interval_at(now + t.heartbeat_every, t.heartbeat_every);
    let house_every = Duration::from_millis(250);
    let mut house = interval_at(now + house_every, house_every);
    let stall_every = Duration::from_secs(cfg.stall_seconds.clamp(1, 10) as u64);
    let mut stall = interval_at(now + stall_every, stall_every);
    let mut token = interval_at(now + t.token_check_every, t.token_check_every);
    let stats_every = Duration::from_secs_f64(cfg.stats_interval_s);
    let mut stats = interval_at(now + stats_every, stats_every);
    for i in [&mut sends, &mut hb, &mut house, &mut stall, &mut token, &mut stats] {
        i.set_missed_tick_behavior(MissedTickBehavior::Delay);
    }
    let mut down_since: Option<Instant> = None;

    loop {
        tokio::select! {
            _ = term.recv() => return Stop::Signal("SIGTERM"),
            _ = int.recv() => return Stop::Signal("SIGINT"),
            io = connected(&mut connecting), if conn.is_none() => {
                connecting = None;
                let mut c = Conn::new(io);
                // TcpProtocol.connectionMade: the send loop starts at once; nothing sent yet -> heartbeat
                if let Err(e) = c.write(&session::heartbeat_frame()).await {
                    return disc(e);
                }
                let now = tokio::time::Instant::now();
                sends.reset_at(now + t.send_every);
                hb.reset_at(now + t.heartbeat_every);
                let mut acts = sess.on_connected();
                // the session heartbeat LoopingCall starts immediately: one heartbeat queued now
                acts.push(Action::Send(Request { name: "ProtoHeartbeatEvent", payload_type: session::HEARTBEAT, payload: Vec::new(), fatal_on_timeout: false }));
                let stop = apply(acts, &mut c, &mut pending, &mut next_id, &t);
                conn = Some(c);
                if let Some(s) = stop {
                    return s;
                }
            }
            fr = next_frame(conn.as_mut()) => {
                let body = match fr {
                    Ok(b) => b,
                    Err(e) => return disc(e),
                };
                let msg = match session::unwrap_message(&body) {
                    Ok(m) => m,
                    Err(e) => return disc(e),
                };
                let c = conn.as_mut().expect("conn");
                if msg.payload_type == session::HEARTBEAT {
                    // TcpProtocol.stringReceived answers a heartbeat at once
                    if let Err(e) = c.write(&session::heartbeat_frame()).await {
                        return disc(e);
                    }
                }
                let acts = sess.on_message(msg.payload_type, msg.payload.as_deref().unwrap_or(&[]), core);
                if let Some(id) = &msg.client_msg_id {
                    pending.remove(id);
                }
                if let Some(s) = apply(acts, c, &mut pending, &mut next_id, &t) {
                    return s;
                }
            }
            _ = sends.tick(), if conn.is_some() => {
                if let Err(e) = send_tick(conn.as_mut().expect("conn"), &pending, &t).await {
                    return disc(e);
                }
            }
            _ = hb.tick(), if conn.is_some() => {
                let q = Queued { client_msg_id: None, data: session::heartbeat_frame() };
                conn.as_mut().expect("conn").queue.push_back(q);
            }
            _ = house.tick() => {
                if let Some(s) = expire(&mut pending) {
                    return s;
                }
                if cfg.bus_fatal_seconds > 0 {
                    if nats_up.load(Relaxed) {
                        down_since = None;
                    } else if let Some(d) = down_since {
                        let down = d.elapsed().as_secs_f64();
                        if down > cfg.bus_fatal_seconds as f64 {
                            return Stop::Fatal(format!("flush failed: bus unreachable for {:.0}s", down));
                        }
                    } else {
                        down_since = Some(Instant::now());
                    }
                }
            }
            _ = stall.tick(), if cfg.stall_seconds > 0 => {
                if let Some(r) = core.check_stall(cfg.stall_seconds) {
                    return Stop::Fatal(r);
                }
            }
            _ = token.tick(), if watch.is_some() => {
                if let Some(r) = watch.as_mut().expect("watch").check(wall_s()) {
                    return Stop::Restart(r);
                }
            }
            _ = stats.tick() => {
                let st = core.stats(nats_up.load(Relaxed));
                let kv: Vec<(&str, V)> = st.iter().map(|(k, v)| (k.as_str(), clone_v(v))).collect();
                log::info("bus stats", &kv);
            }
        }
    }
}

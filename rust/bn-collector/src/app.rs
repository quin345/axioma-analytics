//! The async parts: websocket connections, book maintenance (snapshots, drift checks), stats.
//! Mirrors binance_collector/collector.py: same events, details, backoff and stall rules.

use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};

use futures_util::{SinkExt, StreamExt};
use tokio_tungstenite::tungstenite::protocol::WebSocketConfig;
use tokio_tungstenite::tungstenite::Message;

use crate::book::{compare_top, shadow_from_snapshot};
use crate::config::Config;
use crate::core::Core;
use crate::log::{self, now_us, V};
use crate::parse::{parse_snapshot, Snapshot};

/// A condition that ends the process with exit code 1 (systemd restarts it).
pub type Fatal = String;

static START: OnceLock<Instant> = OnceLock::new();

/// Monotonic seconds since process start.
pub fn mono() -> f64 {
    START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

pub fn now_ns() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos() as i64).unwrap_or(0)
}

static RNG: AtomicU64 = AtomicU64::new(0);

/// uniform(lo, hi) for backoff jitter (xorshift64*, seeded from the clock).
pub fn uniform(lo: f64, hi: f64) -> f64 {
    let mut x = RNG.load(Relaxed);
    if x == 0 {
        x = (now_ns() as u64) | 1;
    }
    x ^= x >> 12;
    x ^= x << 25;
    x ^= x >> 27;
    RNG.store(x, Relaxed);
    let r = (x.wrapping_mul(0x2545_F491_4F6C_DD1D) >> 11) as f64 / (1u64 << 53) as f64;
    lo + (hi - lo) * r
}

/// Combined-stream names per connection. Routing verified against the live endpoints (2026-11-28):
/// `<sym>@forceOrder` and `tradingSession` are served on /market (nothing arrives on /public).
pub fn streams(cfg: &Config, public: bool) -> Vec<String> {
    let mut out = Vec::new();
    for s in &cfg.symbols {
        let s = s.to_lowercase();
        if public {
            out.push(format!("{}@depth@100ms", s));
            out.push(format!("{}@bookTicker", s));
        } else {
            out.push(format!("{}@aggTrade", s));
            out.push(format!("{}@markPrice@1s", s));
            out.push(format!("{}@forceOrder", s));
        }
    }
    // not per symbol: one instance per host collects it (BN_TRADING_SESSION=1)
    if !public && cfg.trading_session {
        out.push("tradingSession".to_string());
    }
    out
}

enum End {
    MaxAge,
    Stall(String),
    Error(String),
}

async fn session(core: &Core, cfg: &Config, name: &str, url: &str, public: bool, started: &mut Option<f64>, last_ok: &mut f64) -> End {
    // tungstenite zero-fills read_buffer_size bytes before every read (128 KiB by default): with one
    // small message per read that memset dominated the profile. 16 KiB fits a TLS record.
    let wcfg = WebSocketConfig::default().read_buffer_size(16 * 1024).max_message_size(Some(1 << 22)).max_frame_size(Some(1 << 22));
    let conn = tokio::time::timeout(Duration::from_secs(15), tokio_tungstenite::connect_async_with_config(url, Some(wcfg), true)).await;
    let mut ws = match conn {
        Err(_) => return End::Error("TimeoutError(opening handshake timed out)".into()),
        Ok(Err(e)) => return End::Error(format!("{}", e)),
        Ok(Ok((ws, _resp))) => ws,
    };
    let st = mono();
    *started = Some(st);
    let mut last_msg = st;
    let mut last_ping = st;
    core.touch_depth(st);
    core.event(&core.syms_joined, "connect", name);
    let mut tick = tokio::time::interval(Duration::from_secs(1));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    loop {
        tokio::select! {
            m = ws.next() => {
                match m {
                    None => return End::Error("ConnectionClosed(stream ended)".into()),
                    Some(Err(e)) => return End::Error(format!("{}", e)),
                    Some(Ok(Message::Text(t))) => {
                        let recv_ns = now_ns();
                        let now = mono();
                        last_msg = now;
                        *last_ok = now;
                        core.handle(public, t.as_str(), recv_ns);
                    }
                    Some(Ok(Message::Binary(b))) => {
                        let recv_ns = now_ns();
                        let now = mono();
                        last_msg = now;
                        *last_ok = now;
                        let s = String::from_utf8_lossy(&b);
                        core.handle(public, &s, recv_ns);
                    }
                    Some(Ok(Message::Close(f))) => return End::Error(format!("ConnectionClosed({:?})", f)),
                    Some(Ok(_)) => {}
                }
            }
            _ = tick.tick() => {
                let now = mono();
                if now - st > cfg.max_conn_age_s {
                    let _ = ws.close(None).await;
                    return End::MaxAge;
                }
                if now - last_msg > cfg.stall_s {
                    return End::Stall(format!("{}: no message for {:.0}s", name, cfg.stall_s));
                }
                if public {
                    for s in &core.symbols {
                        let t = core.books[s].lock().unwrap().last_depth;
                        if now - t > cfg.stall_s {
                            return End::Stall(format!("{}: no depth for {} for {:.0}s", name, s, cfg.stall_s));
                        }
                    }
                }
                if now - last_ping >= 20.0 {
                    last_ping = now;
                    if let Err(e) = ws.send(Message::Ping(Default::default())).await {
                        return End::Error(format!("{}", e));
                    }
                }
            }
        }
    }
}

/// Collector.run_ws: one websocket connection, reconnecting with backoff forever (Fatal after
/// fatal_after_s without data).
pub async fn run_ws(core: Arc<Core>, cfg: Arc<Config>, name: &'static str, base_url: String, public: bool) -> Result<(), Fatal> {
    let mut last_ok = mono();
    let mut attempt: u32 = 0;
    let url = format!("{}?streams={}", base_url, streams(&cfg, public).join("/"));
    let syms = core.syms_joined.clone();
    loop {
        let mut started = None;
        let end = session(&core, &cfg, name, &url, public, &mut started, &mut last_ok).await;
        let (reason, max_age) = match end {
            End::MaxAge => ("max connection age".to_string(), true),
            End::Stall(r) => {
                core.event(&syms, "stall", &r);
                (r, false)
            }
            End::Error(r) => {
                core.event(&syms, "error", &format!("{} connection: {}", name, r));
                (r, false)
            }
        };
        core.event(&syms, "disconnect", &format!("{}: {}", name, reason));
        if public {
            core.reset_books();
        }
        let now = mono();
        if started.is_some_and(|s| now - s > 10.0) {
            attempt = 0; // that connection was healthy; start the backoff over
        }
        if now - last_ok > cfg.fatal_after_s {
            return Err(format!("{}: no data for {:.0}s, reconnects failing", name, now - last_ok));
        }
        attempt += 1;
        let delay = if max_age { 0.0 } else { (2f64.powi(attempt.min(6) as i32) / 2.0).min(60.0) * uniform(0.5, 1.5) };
        tokio::time::sleep(Duration::from_secs_f64(delay)).await;
    }
}

pub async fn fetch_snapshot(http: &reqwest::Client, rest_url: &str, sym: &str) -> Result<(Snapshot, i64), String> {
    let url = format!("{}/fapi/v1/depth?symbol={}&limit=1000", rest_url, sym);
    let r = http.get(&url).timeout(Duration::from_secs(10)).send().await.map_err(|e| format!("{}", e))?;
    let status = r.status();
    let body = r.bytes().await.map_err(|e| format!("{}", e))?;
    let recv_us = now_us();
    if !status.is_success() {
        let head: String = String::from_utf8_lossy(&body).chars().take(200).collect();
        return Err(format!("HTTPError({} for url: {}: {})", status, url, head));
    }
    let text = std::str::from_utf8(&body).map_err(|e| format!("{}", e))?;
    Ok((parse_snapshot(text)?, recv_us))
}

async fn sync_once(core: &Core, http: &reqwest::Client, cfg: &Config, sym: &str) -> Result<(), String> {
    let (snap, recv_us) = fetch_snapshot(http, &cfg.rest_url, sym).await?;
    if !core.apply_snapshot(sym, &snap, recv_us) {
        tokio::time::sleep(Duration::from_millis(300)).await;
    }
    Ok(())
}

fn opt(v: Option<i64>) -> String {
    v.map(|x| x.to_string()).unwrap_or_else(|| "None".into())
}

/// Collector.drift_check: compare the top 20 levels of a fresh REST snapshot with the local book.
async fn drift_check(core: &Core, http: &reqwest::Client, cfg: &Config, sym: &str) {
    let st = &core.books[sym];
    let epoch = {
        let mut g = st.lock().unwrap();
        g.sync.start_tap();
        g.sync.epoch
    };
    let (snap, recv_us) = match fetch_snapshot(http, &cfg.rest_url, sym).await {
        Ok(x) => x,
        Err(e) => {
            st.lock().unwrap().sync.stop_tap();
            core.event(sym, "error", &format!("drift snapshot failed: {}", e));
            return;
        }
    };
    {
        let g = st.lock().unwrap();
        if g.sync.epoch != epoch || !g.sync.synced {
            return; // a resync happened meanwhile; nothing to compare
        }
    }
    let l = snap.last_update_id;
    core.snapshot(sym, &snap, recv_us);
    // The snapshot can be ahead of our book by a few in-flight diffs: keep tapping and retry for up
    // to 3 s until the local book has caught up to the snapshot.
    let mut shadow = None;
    for _ in 0..30 {
        let done = {
            let g = st.lock().unwrap();
            let tapped: &[crate::parse::DepthEvent] = g.sync.tap.as_deref().unwrap_or(&[]);
            shadow = shadow_from_snapshot(l, &snap.bids, &snap.asks, tapped);
            match &shadow {
                None => true,
                Some((_, u)) => Some(*u) <= g.sync.last_u || g.sync.epoch != epoch,
            }
        };
        if done {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    let detail = {
        let mut g = st.lock().unwrap();
        g.sync.stop_tap();
        if g.sync.epoch != epoch {
            return;
        }
        let last_u = g.sync.last_u;
        match &shadow {
            Some((book, u)) if Some(*u) == last_u => {
                let mism = compare_top(&g.sync.book, book, 20);
                if mism.is_empty() {
                    format!("ok top20 match at u={} (snapshot {})", opt(last_u), l)
                } else {
                    format!("mismatch at u={}: {}", opt(last_u), mism.join("; "))
                }
            }
            _ => format!("inconclusive: snapshot {} not alignable with local u={}", l, opt(last_u)),
        }
    };
    core.event(sym, "drift", &detail);
}

/// Collector.run_book: (re)sync the book from REST snapshots; drift check every snapshot_interval_s.
pub async fn run_book(core: Arc<Core>, cfg: Arc<Config>, http: reqwest::Client, sym: String) -> Result<(), Fatal> {
    let mut last_synced = mono();
    let mut next_drift = last_synced + cfg.snapshot_interval_s;
    let mut fails: i32 = 0;
    loop {
        let now = mono();
        let (synced, has_buffer) = {
            let g = core.books[&sym].lock().unwrap();
            (g.sync.synced, !g.sync.buffer.is_empty())
        };
        if synced {
            last_synced = now;
            fails = 0;
            if now >= next_drift {
                next_drift = now + cfg.snapshot_interval_s;
                drift_check(&core, &http, &cfg, &sym).await;
            }
            tokio::time::sleep(Duration::from_millis(200)).await;
            continue;
        }
        if now - last_synced > cfg.fatal_after_s {
            return Err(format!("{}: book not in sync for {:.0}s", sym, now - last_synced));
        }
        if !has_buffer {
            // official procedure: buffer diffs before the snapshot
            tokio::time::sleep(Duration::from_millis(100)).await;
            continue;
        }
        match sync_once(&core, &http, &cfg, &sym).await {
            Ok(()) => fails = 0,
            Err(e) => {
                fails += 1;
                core.event(&sym, "error", &format!("snapshot failed: {}", e));
                let d = 2f64.powi(fails.min(16)).min(30.0) * uniform(0.5, 1.5);
                tokio::time::sleep(Duration::from_secs_f64(d)).await;
            }
        }
    }
}

/// The periodic "sink stats" log line (Outputs.stats_loop).
pub async fn stats_loop(core: Arc<Core>, interval_s: f64) -> Result<(), Fatal> {
    loop {
        tokio::time::sleep(Duration::from_secs_f64(interval_s)).await;
        let st = core.stats();
        let kv: Vec<(&str, V)> = st.iter().map(|(k, v)| (k.as_str(), clone_v(v))).collect();
        log::info("sink stats", &kv);
    }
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

/// Rate-limited report of outbox drops: at most one log line and one collector_event (kind
/// "error": the OPS schema has no dedicated kind) per interval, covering every drop since the last.
pub async fn drop_reporter(core: Arc<Core>, interval_s: f64) -> Result<(), Fatal> {
    let (mut seen_md, mut seen_ops) = (0u64, 0u64);
    loop {
        tokio::time::sleep(Duration::from_secs_f64(interval_s)).await;
        if let Some(detail) = drop_report(&core, interval_s, &mut seen_md, &mut seen_ops) {
            core.event(&core.syms_joined, "error", &detail);
        }
    }
}

/// One drop-report step: Some(detail) when messages were dropped since the last call.
pub fn drop_report(core: &Core, interval_s: f64, seen_md: &mut u64, seen_ops: &mut u64) -> Option<String> {
    let md = core.md.metrics.dropped.load(Relaxed);
    let ops = core.ops.metrics.dropped.load(Relaxed);
    let (dm, dops) = (md - *seen_md, ops - *seen_ops);
    *seen_md = md;
    *seen_ops = ops;
    if dm == 0 && dops == 0 {
        return None;
    }
    log::error(
        "bus outbox full, dropped newest messages (pseq gap)",
        &[("md_dropped_now", V::I(dm as i64)), ("ops_dropped_now", V::I(dops as i64)), ("md_dropped", V::I(md as i64)), ("ops_dropped", V::I(ops as i64))],
    );
    Some(format!(
        "bus outbox full: dropped {} newest messages in the last {:.0}s (md {}, ops {}; total md {}, ops {})",
        dm + dops,
        interval_s,
        dm,
        dops,
        md,
        ops
    ))
}

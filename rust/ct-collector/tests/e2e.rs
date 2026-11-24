//! The async driver against a local fake cTrader server (plain TCP, CTRADER_ENDPOINT): handshake order,
//! the send queue, heartbeat replies, depth/spot to the outboxes, and the ways the loop ends.
//! No broker, no NATS (the outboxes are inspected directly).

use std::collections::HashMap;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;
use std::time::Duration;

use ct_collector::app::{self, Stop, Timing};
use ct_collector::bus::Outbox;
use ct_collector::config::{self, Config};
use ct_collector::core::Core;
use ct_collector::proto::*;
use ct_collector::session::{self, Session};
use prost::Message;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

const ACC: i64 = 48449283;

fn cfg(port: u16, extra: &[(&str, &str)]) -> Config {
    let base = [
        ("CTRADER_HOST", "demo"),
        ("symbols", "XAUUSD"),
        ("ctidTraderAccountId", "48449283"),
        ("TOKEN_SOURCE", "env"),
        ("access_token", "fake-test-token"),
        ("SINK", "bus"),
        ("ctrader_client_id", "cid"),
        ("ctrader_client_secret", "csecret"),
        ("broker", "icmarketssc"),
    ];
    let mut env: HashMap<String, String> = base.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    env.insert("CTRADER_ENDPOINT".into(), format!("tcp://127.0.0.1:{}", port));
    for (k, v) in extra {
        env.insert(k.to_string(), v.to_string());
    }
    config::load(&|k: &str| env.get(k).cloned(), 1.8e9).expect("config")
}

fn core() -> Core {
    let ts: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(|| 1);
    let d = Arc::new(Outbox::new("ctrader-collector@x", "depth-run", 1000, 1 << 20, ts.clone()));
    let s = Arc::new(Outbox::new("ctrader-collector@x/spot", "spot-run", 1000, 1 << 20, ts));
    let t0 = std::time::Instant::now();
    Core::new("icmarketssc", ACC, d, s, Box::new(|| 1_795_184_745_000_000), Box::new(move || t0.elapsed().as_secs_f64()))
}

fn fast() -> Timing {
    Timing {
        send_every: Duration::from_millis(30),
        heartbeat_every: Duration::from_millis(400),
        response_timeout: Duration::from_millis(600),
        idle_heartbeat: Duration::from_secs(20),
        token_check_every: Duration::from_secs(3600),
    }
}

async fn read_msg(s: &mut TcpStream) -> Option<ProtoMessage> {
    let mut len = [0u8; 4];
    s.read_exact(&mut len).await.ok()?;
    let mut body = vec![0u8; u32::from_be_bytes(len) as usize];
    s.read_exact(&mut body).await.ok()?;
    Some(ProtoMessage::decode(body.as_slice()).unwrap())
}

/// Read until a non-heartbeat message arrives; returns it and the number of heartbeats seen.
async fn next_req(s: &mut TcpStream) -> (ProtoMessage, usize) {
    let mut hb = 0;
    loop {
        let m = read_msg(s).await.expect("client message");
        if m.payload_type == session::HEARTBEAT {
            hb += 1;
            continue;
        }
        return (m, hb);
    }
}

async fn reply<M: Message>(s: &mut TcpStream, pt: ProtoOaPayloadType, m: &M, cid: Option<String>) {
    let f = session::frame(pt as i32 as u32, m.encode_to_vec(), cid);
    s.write_all(&f).await.unwrap();
}

/// The handshake as cTrader runs it; returns the open server socket.
async fn handshake(l: &TcpListener) -> TcpStream {
    let (mut s, _) = l.accept().await.unwrap();
    let (m, _) = next_req(&mut s).await;
    assert_eq!(m.payload_type, ProtoOaPayloadType::ProtoOaApplicationAuthReq as u32);
    let req = ProtoOaApplicationAuthReq::decode(m.payload.as_deref().unwrap()).unwrap();
    assert_eq!((req.client_id.as_str(), req.client_secret.as_str()), ("cid", "csecret"));
    let res = ProtoOaApplicationAuthRes::default();
    reply(&mut s, ProtoOaPayloadType::ProtoOaApplicationAuthRes, &res, m.client_msg_id).await;
    let (m, _) = next_req(&mut s).await;
    let req = ProtoOaAccountAuthReq::decode(m.payload.as_deref().unwrap()).unwrap();
    assert_eq!((req.ctid_trader_account_id, req.access_token.as_str()), (ACC, "fake-test-token"));
    let mut res = ProtoOaAccountAuthRes::default();
    res.ctid_trader_account_id = ACC;
    reply(&mut s, ProtoOaPayloadType::ProtoOaAccountAuthRes, &res, m.client_msg_id).await;
    let (m, _) = next_req(&mut s).await;
    assert_eq!(m.payload_type, ProtoOaPayloadType::ProtoOaSymbolsListReq as u32);
    let mut res = ProtoOaSymbolsListRes::default();
    res.ctid_trader_account_id = ACC;
    let mut sym = ProtoOaLightSymbol::default();
    sym.symbol_id = 41;
    sym.symbol_name = Some("XAUUSD".into());
    res.symbol.push(sym);
    reply(&mut s, ProtoOaPayloadType::ProtoOaSymbolsListRes, &res, m.client_msg_id).await;
    let (m, _) = next_req(&mut s).await;
    let d = ProtoOaSubscribeDepthQuotesReq::decode(m.payload.as_deref().unwrap()).unwrap();
    assert_eq!(d.symbol_id, vec![41]);
    let (m, _) = next_req(&mut s).await;
    let sp = ProtoOaSubscribeSpotsReq::decode(m.payload.as_deref().unwrap()).unwrap();
    assert_eq!(sp.symbol_id, vec![41]);
    assert_eq!(sp.subscribe_to_spot_timestamp, Some(true));
    s
}

async fn run_with(c: Config, t: Timing, nats_up: bool) -> (Stop, Core) {
    let mut core = core();
    let tok = c.token.clone();
    let mut sess = Session::new(c.ctid_trader_account_id, &c.ctrader_client_id, &c.ctrader_client_secret, tok.value(), &tok.fingerprint, &c.symbols);
    let mut watch = None;
    let stop = app::run(&c, &mut core, &mut sess, &mut watch, Arc::new(AtomicBool::new(nats_up)), t).await;
    (stop, core)
}

fn spot(bid: u64, ask: Option<u64>, ts: i64) -> ProtoOaSpotEvent {
    let mut e = ProtoOaSpotEvent::default();
    e.ctid_trader_account_id = ACC;
    e.symbol_id = 41;
    e.bid = Some(bid);
    e.ask = ask;
    e.timestamp = Some(ts);
    e
}

fn quote(id: u64, size: u64, bid: Option<u64>, ask: Option<u64>) -> ProtoOaDepthQuote {
    let mut q = ProtoOaDepthQuote::default();
    q.id = id;
    q.size = size;
    q.bid = bid;
    q.ask = ask;
    q
}

#[tokio::test(flavor = "current_thread")]
async fn handshake_data_and_token_rejection() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let mut s = handshake(&l).await;
        // a server heartbeat is answered at once
        s.write_all(&session::heartbeat_frame()).await.unwrap();
        let m = tokio::time::timeout(Duration::from_millis(500), read_msg(&mut s)).await.unwrap().unwrap();
        assert_eq!(m.payload_type, session::HEARTBEAT);
        reply(&mut s, ProtoOaPayloadType::ProtoOaSpotEvent, &spot(263015000, Some(263045000), 1795168801234), None).await;
        let mut depth = ProtoOaDepthEvent::default();
        depth.ctid_trader_account_id = ACC;
        depth.symbol_id = 41;
        depth.new_quotes.push(quote(1, 500, Some(263015000), None));
        depth.new_quotes.push(quote(2, 400, None, Some(263045000)));
        reply(&mut s, ProtoOaPayloadType::ProtoOaDepthEvent, &depth, None).await;
        let mut err = ProtoOaErrorRes::default();
        err.error_code = "CH_ACCESS_TOKEN_INVALID".into();
        err.description = Some("bad".into());
        reply(&mut s, ProtoOaPayloadType::ProtoOaErrorRes, &err, None).await;
        // keep the socket open until the client gives up
        let _ = tokio::time::timeout(Duration::from_secs(2), read_msg(&mut s)).await;
    });
    let c = cfg(port, &[]);
    let fp = c.token.fingerprint.clone();
    let (stop, core) = tokio::time::timeout(Duration::from_secs(10), run_with(c, fast(), true)).await.expect("loop ends");
    assert_eq!(stop, Stop::TokenError(format!("access token {} rejected, cTrader error CH_ACCESS_TOKEN_INVALID: bad", fp)));
    let d = core.depth.take(10);
    let s = core.spot.take(10);
    assert_eq!(d.len(), 1);
    assert_eq!(s.len(), 1);
    let body = String::from_utf8(d[0].data.to_vec()).unwrap();
    assert!(body.contains(r#""bids":[[263015000,500]],"asks":[[263045000,400]],"ts_recv":"2026-11-20T"#), "{}", body);
    assert!(body.contains(r#""eventSeq":1795184745000001,"#), "{}", body);
    assert!(body.contains(r#""best_bid":263015000.0,"#), "{}", body);
    assert_eq!(d[0].subject, "md.ctrader.depth.icmarketssc.48449283.41");
    assert_eq!(s[0].subject, "md.ctrader.spot.icmarketssc.48449283.41");
    server.abort();
}

#[tokio::test(flavor = "current_thread")]
async fn server_close_is_fatal() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    tokio::spawn(async move {
        let s = handshake(&l).await;
        drop(s);
    });
    let (stop, _) = tokio::time::timeout(Duration::from_secs(10), run_with(cfg(port, &[]), fast(), true)).await.unwrap();
    assert_eq!(stop, Stop::Fatal("Disconnected from cTrader: Connection was closed cleanly.".into()));
}

#[tokio::test(flavor = "current_thread")]
async fn no_reply_to_application_auth_is_fatal() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let (mut s, _) = l.accept().await.unwrap();
        while read_msg(&mut s).await.is_some() {}
    });
    let (stop, _) = tokio::time::timeout(Duration::from_secs(10), run_with(cfg(port, &[]), fast(), true)).await.unwrap();
    assert_eq!(stop, Stop::Fatal("No reply to ProtoOAApplicationAuthReq within timeout".into()));
    server.abort();
}

#[tokio::test(flavor = "current_thread")]
async fn requests_wait_for_the_send_tick() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let (mut s, _) = l.accept().await.unwrap();
        // first frame: the instant heartbeat of connectionMade
        let m = read_msg(&mut s).await.unwrap();
        assert_eq!(m.payload_type, session::HEARTBEAT);
        let t0 = std::time::Instant::now();
        let (m, hb) = next_req(&mut s).await;
        assert_eq!(m.payload_type, ProtoOaPayloadType::ProtoOaApplicationAuthReq as u32);
        assert!(hb <= 1);
        assert!(t0.elapsed() >= Duration::from_millis(15), "queued requests wait for the send tick");
        true
    });
    let (stop, _) = tokio::time::timeout(Duration::from_secs(10), run_with(cfg(port, &[]), fast(), true)).await.unwrap();
    assert!(matches!(stop, Stop::Fatal(_)));
    assert!(server.await.unwrap());
}

#[tokio::test(flavor = "current_thread")]
async fn depth_stall_while_spots_flow_is_fatal() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let mut s = handshake(&l).await;
        for _ in 0..40 {
            reply(&mut s, ProtoOaPayloadType::ProtoOaSpotEvent, &spot(1, None, 1795168801234), None).await;
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
    });
    let c = cfg(port, &[("stall_seconds", "1")]);
    let (stop, _) = tokio::time::timeout(Duration::from_secs(10), run_with(c, fast(), true)).await.unwrap();
    match stop {
        Stop::Fatal(r) => assert!(r.starts_with("No depth event for ") && r.ends_with("s while spots are flowing"), "{}", r),
        other => panic!("{:?}", other),
    }
    server.abort();
}

#[tokio::test(flavor = "current_thread")]
async fn bus_outage_longer_than_bus_fatal_seconds_is_fatal() {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    let server = tokio::spawn(async move {
        let (mut s, _) = l.accept().await.unwrap();
        while read_msg(&mut s).await.is_some() {}
    });
    let mut t = fast();
    t.response_timeout = Duration::from_secs(30);
    let c = cfg(port, &[("BUS_FATAL_SECONDS", "1")]);
    let (stop, _) = tokio::time::timeout(Duration::from_secs(10), run_with(c, t, false)).await.unwrap();
    match stop {
        Stop::Fatal(r) => assert!(r.starts_with("flush failed: bus unreachable for "), "{}", r),
        other => panic!("{:?}", other),
    }
    server.abort();
}

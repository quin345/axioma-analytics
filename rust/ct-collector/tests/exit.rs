//! The ct-collector process: exit codes for configuration errors, SINK, SIGTERM (clean and with
//! messages left unsent), a server disconnect and a token rejection. A local fake cTrader server
//! (plain TCP via CTRADER_ENDPOINT); NATS_URL points at a closed local port (bus down). Fake tokens only.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use ct_collector::proto::*;
use ct_collector::session;
use prost::Message;

const ACC: i64 = 48449283;

fn base_env(port: u16) -> Vec<(&'static str, String)> {
    vec![
        ("CTRADER_HOST", "demo".into()),
        ("symbols", "XAUUSD".into()),
        ("ctidTraderAccountId", ACC.to_string()),
        ("TOKEN_SOURCE", "env".into()),
        ("access_token", "fake-test-token".into()),
        ("SINK", "bus".into()),
        ("ctrader_client_id", "cid".into()),
        ("ctrader_client_secret", "csecret".into()),
        ("broker", "icmarketssc".into()),
        ("NATS_URL", "nats://127.0.0.1:9".into()),
        ("CTRADER_ENDPOINT", format!("tcp://127.0.0.1:{}", port)),
    ]
}

fn spawn(env: &[(&str, String)]) -> Child {
    let mut c = Command::new(env!("CARGO_BIN_EXE_ct-collector"));
    c.env_clear().stdout(Stdio::null()).stderr(Stdio::null());
    for (k, v) in env {
        c.env(k, v);
    }
    c.spawn().expect("spawn ct-collector")
}

fn wait(mut c: Child, limit: Duration) -> i32 {
    let t0 = Instant::now();
    loop {
        if let Some(s) = c.try_wait().unwrap() {
            return s.code().expect("exit code");
        }
        if t0.elapsed() > limit {
            let _ = c.kill();
            panic!("ct-collector did not exit within {:?}", limit);
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

fn read_msg(s: &mut TcpStream) -> Option<ProtoMessage> {
    let mut len = [0u8; 4];
    s.read_exact(&mut len).ok()?;
    let mut body = vec![0u8; u32::from_be_bytes(len) as usize];
    s.read_exact(&mut body).ok()?;
    Some(ProtoMessage::decode(body.as_slice()).unwrap())
}

fn next_req(s: &mut TcpStream) -> ProtoMessage {
    loop {
        let m = read_msg(s).expect("client message");
        if m.payload_type != session::HEARTBEAT {
            return m;
        }
    }
}

fn reply<M: Message>(s: &mut TcpStream, pt: ProtoOaPayloadType, m: &M, cid: Option<String>) {
    s.write_all(&session::frame(pt as i32 as u32, m.encode_to_vec(), cid)).unwrap();
}

/// Accept one client and run the handshake up to the two subscriptions.
fn handshake(l: &TcpListener) -> TcpStream {
    let (mut s, _) = l.accept().unwrap();
    let m = next_req(&mut s);
    reply(&mut s, ProtoOaPayloadType::ProtoOaApplicationAuthRes, &ProtoOaApplicationAuthRes::default(), m.client_msg_id);
    let m = next_req(&mut s);
    let mut r = ProtoOaAccountAuthRes::default();
    r.ctid_trader_account_id = ACC;
    reply(&mut s, ProtoOaPayloadType::ProtoOaAccountAuthRes, &r, m.client_msg_id);
    let m = next_req(&mut s);
    let mut res = ProtoOaSymbolsListRes::default();
    let mut sym = ProtoOaLightSymbol::default();
    sym.symbol_id = 41;
    sym.symbol_name = Some("XAUUSD".into());
    res.symbol.push(sym);
    reply(&mut s, ProtoOaPayloadType::ProtoOaSymbolsListRes, &res, m.client_msg_id);
    next_req(&mut s); // depth subscription
    next_req(&mut s); // spot subscription
    s
}

fn listener() -> (TcpListener, u16) {
    let l = TcpListener::bind("127.0.0.1:0").unwrap();
    let p = l.local_addr().unwrap().port();
    (l, p)
}

fn sigterm(c: &Child) {
    unsafe {
        libc::kill(c.id() as i32, libc::SIGTERM);
    }
}

#[test]
fn eventhub_and_both_sinks_exit_78() {
    for sink in ["eventhub", "both", ""] {
        let mut env = base_env(1);
        env.retain(|(k, _)| *k != "SINK");
        if !sink.is_empty() {
            env.push(("SINK", sink.into()));
        }
        env.push(("eventhub_namespace", "ns".into()));
        env.push(("eventhub_endpoint", "hub".into()));
        assert_eq!(wait(spawn(&env), Duration::from_secs(5)), 78, "SINK={}", sink);
    }
}

#[test]
fn configuration_errors_exit_1() {
    for (k, v) in [("symbols", ""), ("CTRADER_HOST", "staging"), ("SINK", "kafka"), ("stall_seconds", "-1"), ("BUS_BUFFER_MSGS", "0"), ("access_token", "")] {
        let mut env = base_env(1);
        env.retain(|(name, _)| name != &k);
        env.push((k, v.into()));
        assert_eq!(wait(spawn(&env), Duration::from_secs(5)), 1, "{}={}", k, v);
    }
}

#[test]
fn sigterm_after_the_handshake_exits_0() {
    let (l, port) = listener();
    let c = spawn(&base_env(port));
    let s = handshake(&l);
    sigterm(&c);
    assert_eq!(wait(c, Duration::from_secs(5)), 0);
    drop(s);
}

#[test]
fn sigterm_with_messages_left_unsent_exits_1() {
    let (l, port) = listener();
    let c = spawn(&base_env(port));
    let mut s = handshake(&l);
    let mut e = ProtoOaSpotEvent::default();
    e.ctid_trader_account_id = ACC;
    e.symbol_id = 41;
    e.bid = Some(263015000);
    e.timestamp = Some(1795168801234);
    reply(&mut s, ProtoOaPayloadType::ProtoOaSpotEvent, &e, None);
    std::thread::sleep(Duration::from_millis(300));
    sigterm(&c);
    // NATS is down: the spot message cannot be acked within the 10 s drain -> exit 1, as in Python
    assert_eq!(wait(c, Duration::from_secs(20)), 1);
}

#[test]
fn server_disconnect_exits_1() {
    let (l, port) = listener();
    let c = spawn(&base_env(port));
    drop(handshake(&l));
    assert_eq!(wait(c, Duration::from_secs(5)), 1);
}

#[test]
fn token_rejection_exits_1() {
    let (l, port) = listener();
    let c = spawn(&base_env(port));
    let (mut s, _) = l.accept().unwrap();
    let m = next_req(&mut s);
    reply(&mut s, ProtoOaPayloadType::ProtoOaApplicationAuthRes, &ProtoOaApplicationAuthRes::default(), m.client_msg_id);
    let m = next_req(&mut s);
    let mut err = ProtoOaErrorRes::default();
    err.error_code = "OA_AUTH_TOKEN_EXPIRED".into();
    reply(&mut s, ProtoOaPayloadType::ProtoOaErrorRes, &err, m.client_msg_id);
    assert_eq!(wait(c, Duration::from_secs(5)), 1);
}

//! The loop against a fake bus and a fake QuestDB: acks strictly after the confirmed write,
//! retry in place, lag-cap skip, rejects, explicit acks, flush on stop.

use async_nats::Subject;
use bn_qdb_writer::bus::{ack_meta, Acks, Bus, BusMsg, ConsumerState};
use bn_qdb_writer::config::{self, Config};
use bn_qdb_writer::service::{spawn_writer, Loop};
use bn_qdb_writer::sink::IlpSend;
use bytes::Bytes;
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::watch;

#[derive(Default)]
struct World {
    written: BTreeSet<u64>, // update_ids confirmed by the fake QuestDB
    bodies: Vec<String>,
    events: Vec<String>, // "write n" / "ack seq" in order
    violations: Vec<String>,
    fail_next: usize, // the next N sends fail (connection refused)
    rejects: Vec<String>,
    skips: usize,
    acked: BTreeSet<u64>,
}

type W = Arc<Mutex<World>>;

struct FakeSink(W);

impl IlpSend for FakeSink {
    fn send(&mut self, body: &[u8]) -> Result<(u16, String), String> {
        let mut w = self.0.lock().unwrap();
        if w.fail_next > 0 {
            w.fail_next -= 1;
            return Err("connection refused".into());
        }
        let s = String::from_utf8(body.to_vec()).unwrap();
        let mut n = 0;
        for line in s.lines() {
            if let Some(i) = line.find("update_id=") {
                let v: u64 = line[i + 10..].split('i').next().unwrap().parse().unwrap();
                w.written.insert(v);
                n += 1;
            }
        }
        w.events.push(format!("write {}", n));
        w.bodies.push(s);
        Ok((204, String::new()))
    }
}

struct FakeBus {
    w: W,
    q: VecDeque<BusMsg>,
    stop: watch::Sender<bool>,
    ack_all: bool,
    /// seqs of the valid book_ticker messages delivered so far
    delivered: Vec<u64>,
    skip_range: Option<(u64, u64)>,
}

fn env(seq: u64, ts_exch: i64) -> String {
    format!(
        r#"{{"v":1,"type":"binance.book_ticker","sv":1,"key":"BTCUSDT:{seq}","src":"binance-collector@BTCUSDT","run":"r1","pseq":{seq},"ts_exch":{ts_exch},"ts_event":{ts_exch},"ts_recv":{ts_exch},"ts_pub":{ts_exch},"payload":{{"symbol":"BTCUSDT","update_id":{seq},"bid_px":1.5,"bid_qty":2.0,"ask_px":1.6,"ask_qty":3.0}}}}"#
    )
}

fn msg(seq: u64, data: String, age_s: f64) -> BusMsg {
    let now_ns = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos() as i128;
    let ts = now_ns - (age_s * 1e9) as i128;
    let reply = format!("$JS.ACK.MD_BINANCE.bn_writer.1.{}.{}.{}.0", seq, seq, ts);
    BusMsg {
        data: Bytes::from(data),
        subject: Subject::from("md.binance.book_ticker.BTCUSDT"),
        meta: ack_meta(&reply).unwrap(),
        reply: Some(Subject::from(reply)),
    }
}

fn now_us() -> i64 {
    (std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_micros()) as i64
}

impl FakeBus {
    fn check_ack(&mut self, upto: u64) {
        let mut w = self.w.lock().unwrap();
        for &s in self.delivered.iter().filter(|&&s| s <= upto) {
            if !w.written.contains(&s) {
                w.violations.push(format!("ack {} before message {} was written", upto, s));
            }
            w.acked.insert(s);
        }
        w.events.push(format!("ack {}", upto));
    }
}

impl Bus for FakeBus {
    async fn recv(&mut self, timeout: Duration) -> Result<Option<BusMsg>, String> {
        match self.q.pop_front() {
            Some(m) => {
                let valid = std::str::from_utf8(&m.data).map(|s| s.contains("\"update_id\"") && s.contains("book_ticker")).unwrap_or(false);
                if valid {
                    self.delivered.push(m.meta.stream_seq);
                }
                Ok(Some(m))
            }
            None => {
                tokio::time::sleep(timeout.min(Duration::from_millis(20))).await;
                let _ = self.stop.send(true);
                Ok(None)
            }
        }
    }
    async fn ack(&mut self, acks: Acks) -> Result<(), String> {
        match acks {
            Acks::Last(Some(r)) => {
                let seq = ack_meta(&r).unwrap().stream_seq;
                self.check_ack(seq);
            }
            Acks::Last(None) => {}
            Acks::Each(v) => {
                for r in v {
                    let seq = ack_meta(&r).unwrap().stream_seq;
                    let mut w = self.w.lock().unwrap();
                    if self.delivered.contains(&seq) && !w.written.contains(&seq) {
                        w.violations.push(format!("explicit ack {} before write", seq));
                    }
                    w.acked.insert(seq);
                }
            }
        }
        Ok(())
    }
    async fn reject(&mut self, msg: &BusMsg, reason: &str) -> Result<(), String> {
        self.w.lock().unwrap().rejects.push(format!("{} {}", msg.meta.stream_seq, reason));
        Ok(())
    }
    async fn state(&mut self) -> Result<ConsumerState, String> {
        Ok(ConsumerState::default())
    }
    async fn skip_to_end(&mut self) -> Result<Option<(u64, u64)>, String> {
        self.w.lock().unwrap().skips += 1;
        self.q.clear(); // everything not yet delivered is skipped
        Ok(self.skip_range)
    }
    fn ack_all(&self) -> bool {
        self.ack_all
    }
    async fn close(&mut self) {}
}

fn cfg(extra: &[(&str, &str)]) -> Config {
    let mut e: BTreeMap<String, String> = [
        ("QDB_LINGER_MS", "5"),
        ("BN_MAX_BATCH_MSGS", "40"),
        ("BN_MAX_ACK_PENDING", "100"),
        ("PROBE_INTERVAL_S", "0"),
        ("METRICS_INTERVAL_S", "1"),
    ]
    .iter()
    .map(|(k, v)| (k.to_string(), v.to_string()))
    .collect();
    for (k, v) in extra {
        e.insert(k.to_string(), v.to_string());
    }
    config::load(&e).unwrap()
}

async fn run(cfg: &Config, msgs: Vec<BusMsg>, w: W, ack_all: bool, skip_range: Option<(u64, u64)>) -> (i32, String) {
    let (stop_tx, stop_rx) = watch::channel(false);
    let mut bus = FakeBus { w: w.clone(), q: msgs.into(), stop: stop_tx, ack_all, delivered: vec![], skip_range };
    let abort = Arc::new(AtomicBool::new(false));
    let writer = spawn_writer(FakeSink(w.clone()), cfg.chunk_rows, abort.clone());
    let mut l = Loop::new(cfg, &mut bus, writer, abort, stop_rx, None);
    let code = l.run().await;
    let m = l.metrics_json();
    (code, m)
}

#[tokio::test(flavor = "current_thread")]
async fn acks_only_after_the_write_and_retries_in_place() {
    let w: W = Arc::new(Mutex::new(World { fail_next: 3, ..Default::default() }));
    let ts = now_us();
    let msgs: Vec<BusMsg> = (1..=500).map(|s| msg(s, env(s, ts), 0.0)).collect();
    let (code, metrics) = run(&cfg(&[]), msgs, w.clone(), true, None).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    assert!(w.violations.is_empty(), "{:?}", w.violations);
    assert_eq!(w.written.len(), 500);
    assert_eq!(w.acked.len(), 500);
    // every ack follows a write; never two acks without a write in between
    let mut writes_since_ack = 0;
    for e in &w.events {
        if e.starts_with("write") {
            writes_since_ack += 1;
        } else {
            assert!(writes_since_ack != 0, "ack without a write: {:?}", w.events);
            writes_since_ack = 0;
        }
    }
    assert!(metrics.contains("\"write_errors\":3"), "{}", metrics);
    assert!(metrics.contains("\"processed\":500"), "{}", metrics);
    assert!(metrics.contains("\"rows.bn_book_ticker\":500"), "{}", metrics);
    // the stop event was written after the data
    assert!(w.bodies.last().unwrap().starts_with("dp_writer_event,kind=stop"));
}

#[tokio::test(flavor = "current_thread")]
async fn explicit_acks_each_message_after_its_write() {
    let w: W = Arc::new(Mutex::new(World { fail_next: 1, ..Default::default() }));
    let ts = now_us();
    let msgs: Vec<BusMsg> = (1..=120).map(|s| msg(s, env(s, ts), 0.0)).collect();
    let (code, _) = run(&cfg(&[("BN_ACK_POLICY", "explicit")]), msgs, w.clone(), false, None).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    assert!(w.violations.is_empty(), "{:?}", w.violations);
    assert_eq!(w.acked.len(), 120);
}

#[tokio::test(flavor = "current_thread")]
async fn lag_cap_writes_what_is_in_hand_then_skips_and_records_it() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    // 10 fresh messages, then old ones (300 s): the cap (120 s) fires on message 11
    let mut msgs: Vec<BusMsg> = (1..=10).map(|s| msg(s, env(s, ts), 0.0)).collect();
    msgs.extend((11..=50).map(|s| msg(s, env(s, ts), 300.0)));
    let (code, metrics) = run(&cfg(&[]), msgs, w.clone(), true, Some((12, 5000))).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    assert_eq!(w.skips, 1);
    assert!(w.violations.is_empty(), "{:?}", w.violations);
    assert_eq!(w.written.len(), 11); // 1..=11 written and acked before the skip
    assert!(w.acked.contains(&11));
    let all = w.bodies.join("");
    assert!(all.contains("dp_gap,src=lagskip:MD_BINANCE,run=bn_writer from_pseq=12i,to_pseq=5000i "), "{}", all);
    assert!(all.contains("dp_writer_event,kind=lag_skip detail=\"stream=MD_BINANCE durable=bn_writer skipped stream seq 12..5000 (4989 messages): message age"));
    assert!(metrics.contains("\"lag_skips\":1") && metrics.contains("\"lag_skipped_msgs\":4989"), "{}", metrics);
}

#[tokio::test(flavor = "current_thread")]
async fn lag_cap_by_pending_and_disabled() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let mut m = msg(1, env(1, ts), 0.0);
    m.meta.pending = 3_000_000;
    run(&cfg(&[]), vec![m], w.clone(), true, Some((2, 3))).await;
    assert_eq!(w.lock().unwrap().skips, 1);
    let w2: W = Arc::new(Mutex::new(World::default()));
    let mut m = msg(1, env(1, ts), 999.0);
    m.meta.pending = 3_000_000;
    run(&cfg(&[("LAG_CAP_S", "0"), ("LAG_CAP_PENDING", "0")]), vec![m], w2.clone(), true, None).await;
    assert_eq!(w2.lock().unwrap().skips, 0);
    assert_eq!(w2.lock().unwrap().written.len(), 1);
}

#[tokio::test(flavor = "current_thread")]
async fn rejects_are_copied_and_acked_with_the_batch() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let msgs = vec![
        msg(1, env(1, ts), 0.0),
        msg(2, "not json".into(), 0.0),
        msg(3, env(3, ts).replace("\"update_id\":3,", ""), 0.0), // BAD: KeyError
        msg(4, env(4, ts).replace("binance.book_ticker", "binance.depth_update"), 0.0), // legacy: skipped
        msg(5, env(5, ts), 0.0),
    ];
    let (code, metrics) = run(&cfg(&[]), msgs, w.clone(), true, None).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    assert_eq!(w.rejects.len(), 1);
    assert!(w.rejects[0].starts_with("2 not JSON"));
    assert_eq!(w.written, [1u64, 5].into_iter().collect());
    assert!(w.events.iter().any(|e| e == "ack 5"));
    assert!(metrics.contains("\"rejected\":1") && metrics.contains("\"bad_msgs\":1") && metrics.contains("\"skipped_msgs\":1"), "{}", metrics);
}

#[tokio::test(flavor = "current_thread")]
async fn producer_gaps_are_tracked() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let msgs: Vec<BusMsg> = [1u64, 2, 3, 7, 8, 5].iter().map(|&s| msg(s, env(s, ts), 0.0)).collect();
    let (_, metrics) = run(&cfg(&[]), msgs, w, true, None).await;
    assert!(metrics.contains("\"gaps\":1") && metrics.contains("\"gap_msgs\":3") && metrics.contains("\"late\":1"), "{}", metrics);
    assert!(metrics.contains("\"open_gaps\":2"), "{}", metrics);
}

// -- cTrader (WRITE_CTRADER=1, MD_CTRADER) ------------------------------------------------------------

fn ct_depth_env(seq: u64, ts_exch: i64) -> String {
    format!(
        r#"{{"v":1,"type":"ctrader.depth","sv":1,"key":"49208255-136-{seq}","src":"ctrader-collector@acgmarkets-136","run":"r1","pseq":{seq},"ts_exch":{ts_exch},"ts_exch_src":"last_spot","ts_event":null,"ts_recv":{ts_exch},"ts_pub":{ts_exch},"payload":{{"eventId":"49208255-136-{seq}","eventSeq":{seq},"total_bid":12.0,"total_ask":9.0,"best_bid":263015000.0,"best_ask":263045000.0,"imbalance":3.0,"imbalance_ratio":0.14285714285714285,"vwap_bid":2630.0625,"vwap_ask":2630.5333333333333,"vwap_spread":0.470833333333303,"rel_spread":0.00011405543093933282,"rel_vwap_spread":0.00017900366244660417,"broker":"acgmarkets","ctidTraderAccountId":"49208255","symbolId":"136","valid":true,"bids":[[263015000,500]],"asks":[[263045000,400]]}}}}"#
    )
}

fn ct_spot_env(seq: u64, ts_exch: i64) -> String {
    format!(
        r#"{{"v":1,"type":"ctrader.spot","sv":1,"key":"49208255-136-{seq}","src":"ctrader-collector@acgmarkets-136","run":"r2","pseq":{seq},"ts_exch":{ts_exch},"ts_event":null,"ts_recv":{ts_exch},"ts_pub":{ts_exch},"payload":{{"broker":"acgmarkets","account":"49208255","symbol_id":"136","seq":{seq},"bid":2630.15,"ask":null}}}}"#
    )
}

#[tokio::test(flavor = "current_thread")]
async fn ctrader_instance_writes_ct_rows_and_acks_after_the_write() {
    use bn_qdb_writer::service::{ProbeReq, ProbeRes, PROBE_BN, PROBE_CT};
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let mut msgs: Vec<BusMsg> = Vec::new();
    for s in 1..=30u64 {
        msgs.push(msg(2 * s - 1, ct_depth_env(s, ts + s as i64), 0.0));
        msgs.push(msg(2 * s, ct_spot_env(s, ts + s as i64), 0.0));
    }
    msgs.push(msg(61, env(61, ts), 0.0)); // a Binance message on the same instance: written as well
    let c = cfg(&[("BN_STREAM", "MD_CTRADER"), ("WRITE_CTRADER", "1"), ("PROBE_INTERVAL_S", "0.001")]);
    assert_eq!(c.durable, "ct_writer");
    // a prober that records the requests (no answers: the probes stay running, one per group)
    let (req_tx, req_rx) = std::sync::mpsc::channel::<ProbeReq>();
    let (_res_tx, res_rx) = tokio::sync::mpsc::unbounded_channel::<ProbeRes>();
    let (stop_tx, stop_rx) = watch::channel(false);
    let mut bus = FakeBus { w: w.clone(), q: msgs.into(), stop: stop_tx, ack_all: true, delivered: vec![], skip_range: None };
    let abort = Arc::new(AtomicBool::new(false));
    let writer = spawn_writer(FakeSink(w.clone()), c.chunk_rows, abort.clone());
    let mut l = Loop::new(&c, &mut bus, writer, abort, stop_rx, Some((req_tx, res_rx)));
    let code = l.run().await;
    let metrics = l.metrics_json();
    drop(l);
    assert_eq!(code, 0);
    let w = w.lock().unwrap();
    let all = w.bodies.join("");
    assert_eq!(all.lines().filter(|l| l.starts_with("ct_depth,account=49208255,symbol_id=136,broker=acgmarkets ")).count(), 30);
    assert_eq!(all.lines().filter(|l| l.starts_with("ct_spot,account=49208255,symbol_id=136,broker=acgmarkets ")).count(), 30);
    assert!(all.contains(r#",valid=t,bids="[[263015000,500]]",asks="[[263045000,400]]" "#), "{}", all);
    assert!(!all.contains(",ask=")); // the null side of ct_spot is left out
    assert!(w.violations.is_empty(), "{:?}", w.violations);
    assert!(w.events.iter().any(|e| e == "ack 61"), "{:?}", w.events);
    assert!(metrics.contains(r#""rows.ct_depth":30"#) && metrics.contains(r#""rows.ct_spot":30"#), "{}", metrics);
    assert!(metrics.contains(r#""MD_CTRADER":{"#) && !metrics.contains("skipped_msgs"), "{}", metrics);
    // one probe per group in flight: ct_depth (account, symbol_id, event_seq) and bn_book_ticker
    let reqs: Vec<ProbeReq> = req_rx.try_iter().collect();
    assert_eq!(reqs.len(), 2, "{:?}", reqs.iter().map(|r| r.sql.clone()).collect::<Vec<_>>());
    let ct = reqs.iter().find(|r| r.group == PROBE_CT).unwrap();
    assert_eq!(ct.table, "ct_depth");
    assert!(ct.sql.starts_with("SELECT 1 FROM ct_depth WHERE ts = cast("), "{}", ct.sql);
    // the newest ct_depth row of the first batch written (which one depends on the batching)
    let tail = ct.sql.split(" as timestamp) AND account = '49208255' AND symbol_id = '136' AND event_seq = ").nth(1).unwrap();
    let seq: u64 = tail.strip_suffix(" LIMIT 1").unwrap().parse().unwrap();
    assert!((1..=30).contains(&seq), "{}", ct.sql);
    let bn = reqs.iter().find(|r| r.group == PROBE_BN).unwrap();
    assert!(bn.sql.ends_with("AND symbol = 'BTCUSDT' AND update_id = 61 LIMIT 1"), "{}", bn.sql);
}

fn new_type_env(seq: u64, ty: &str, ts_exch: i64, payload: serde_json::Value) -> String {
    serde_json::json!({"v": 1, "type": ty, "sv": 1, "key": format!("K{}", seq), "src": "binance-collector@XAUUSDT", "run": "r9",
        "pseq": seq, "ts_exch": ts_exch, "ts_event": ts_exch + 8, "ts_recv": ts_exch + 50, "ts_pub": ts_exch + 60, "payload": payload})
    .to_string()
}

fn session_env(seq: u64, ts: i64, market: &str, st: &str, start: i64) -> String {
    let p = serde_json::json!({"market": market, "session_type": st, "start_ts": start, "end_ts": start + 3_600_000_000i64});
    new_type_env(seq, "binance.trading_session", ts + seq as i64, p)
}

async fn run_with_sessions(cfg: &Config, msgs: Vec<BusMsg>, w: W, sessions: bn_qdb_writer::session::SessionDedupe) -> (i32, String) {
    let (stop_tx, stop_rx) = watch::channel(false);
    let mut bus = FakeBus { w: w.clone(), q: msgs.into(), stop: stop_tx, ack_all: true, delivered: vec![], skip_range: None };
    let abort = Arc::new(AtomicBool::new(false));
    let writer = spawn_writer(FakeSink(w.clone()), cfg.chunk_rows, abort.clone());
    let mut l = Loop::new(cfg, &mut bus, writer, abort, stop_rx, None);
    l.sessions = sessions;
    let code = l.run().await;
    let m = l.metrics_json();
    (code, m)
}

#[tokio::test(flavor = "current_thread")]
async fn new_types_are_written_and_sessions_only_on_change() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let fo = serde_json::json!({"symbol": "XAUUSDT", "side": "SELL", "order_type": "LIMIT", "tif": "IOC", "qty": 0.05,
        "price": 3571.2, "avg_price": 3575.84, "status": "FILLED", "last_filled_qty": 0.05, "filled_qty": 0.05});
    let l20 = serde_json::json!({"symbol": "XAUUSDT", "final_update_id": 15, "bids": [[3564.5, 2.0]], "asks": [[3570.0, 1.5]]});
    let mut msgs = vec![
        msg(1, new_type_env(1, "binance.forceorder", ts, fo), 0.0),
        msg(2, new_type_env(2, "binance.book_l20", ts, l20), 0.0),
    ];
    // 1 s updates of two markets: Equity changes once (PRE_MARKET -> REGULAR), Commodity never
    let mut seq = 3;
    for i in 0..30 {
        let (st, start) = if i < 12 { ("PRE_MARKET", 1_795_100_000_000_000i64) } else { ("REGULAR", 1_795_110_000_000_000i64) };
        msgs.push(msg(seq, session_env(seq, ts, "EquityUpdate", st, start), 0.0));
        seq += 1;
        msgs.push(msg(seq, session_env(seq, ts, "CommodityUpdate", "NO_TRADING", 1_795_000_000_000_000), 0.0));
        seq += 1;
    }
    msgs.push(msg(seq, env(seq, ts), 0.0));
    let (code, metrics) = run_with_sessions(&cfg(&[]), msgs, w.clone(), Default::default()).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    let body = w.bodies.join("");
    let lines = |p: &str| body.lines().filter(|l| l.starts_with(p)).count();
    assert_eq!(lines("bn_force_order,symbol=XAUUSDT,side=SELL,order_type=LIMIT,tif=IOC,status=FILLED "), 1);
    assert_eq!(lines("bn_book_l20,symbol=XAUUSDT "), 1);
    assert_eq!(lines("bn_trading_session,market=EquityUpdate,session_type=PRE_MARKET "), 1);
    assert_eq!(lines("bn_trading_session,market=EquityUpdate,session_type=REGULAR "), 1);
    assert_eq!(lines("bn_trading_session,market=CommodityUpdate,session_type=NO_TRADING "), 1);
    assert!(body.contains("start_ts=1795100000000000t,end_ts=1795103600000000t,event_ts="), "{}", body);
    assert!(metrics.contains(r#""session_unchanged":57"#), "{}", metrics);
    assert!(w.acked.contains(&seq) && w.written.contains(&seq)); // everything acked after the write
    assert!(w.violations.is_empty(), "{:?}", w.violations);

    // a restart seeded with the stored sessions writes nothing for the same messages
    let w2: W = Arc::new(Mutex::new(World::default()));
    let mut seeded = bn_qdb_writer::session::SessionDedupe::default();
    let rows = serde_json::json!({"dataset": [["EquityUpdate", "REGULAR", 1_795_110_000_000_000i64, 1_795_113_600_000_000i64],
        ["CommodityUpdate", "NO_TRADING", 1_795_000_000_000_000i64, 1_795_003_600_000_000i64]]});
    assert_eq!(seeded.seed(&rows).unwrap(), 2);
    let again = (1..=4).map(|s| msg(s, session_env(s, ts, if s % 2 == 0 { "EquityUpdate" } else { "CommodityUpdate" },
        if s % 2 == 0 { "REGULAR" } else { "NO_TRADING" }, if s % 2 == 0 { 1_795_110_000_000_000 } else { 1_795_000_000_000_000 }), 0.0)).collect();
    let (code, metrics) = run_with_sessions(&cfg(&[]), again, w2.clone(), seeded).await;
    assert_eq!(code, 0);
    assert!(!w2.lock().unwrap().bodies.join("").contains("bn_trading_session"));
    assert!(metrics.contains(r#""session_unchanged":4"#), "{}", metrics);
}

#[tokio::test(flavor = "current_thread")]
async fn ctrader_messages_stay_skipped_with_the_switch_off() {
    let w: W = Arc::new(Mutex::new(World::default()));
    let ts = now_us();
    let msgs = vec![msg(1, ct_depth_env(1, ts), 0.0), msg(2, ct_spot_env(2, ts), 0.0), msg(3, env(3, ts), 0.0)];
    let (code, metrics) = run(&cfg(&[]), msgs, w.clone(), true, None).await;
    let w = w.lock().unwrap();
    assert_eq!(code, 0);
    assert!(!w.bodies.join("").contains("ct_"));
    assert!(metrics.contains(r#""skipped_msgs":2"#), "{}", metrics);
    assert!(w.events.iter().any(|e| e == "ack 3"));
}

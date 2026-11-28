//! The bn-collector-only streams: liquidations (forceOrder), the trading session and the optional
//! top-N book (BOOK_LEVELS_STORED > 5); and the proof that the default (BOOK_LEVELS_STORED=5) output of
//! the existing types does not change.
mod common;

use bn_collector::app::streams;
use bn_collector::book::{BookSync, Status};
use bn_collector::config;
use bn_collector::event::{self, encode_envelope, src_run_fragment, Kind};
use bn_collector::parse::{parse_message, parse_snapshot, DepthEvent, Parsed};
use common::*;
use std::collections::HashMap;

fn envelope(ev: &bn_collector::event::Event) -> String {
    let mut out = Vec::new();
    encode_envelope(&mut out, ev, &src_run_fragment(SRC, RUN), 1, RECV_US, RECV_US + 150);
    String::from_utf8(out).unwrap()
}

fn cfg(pairs: &[(&str, &str)]) -> config::Config {
    let m: HashMap<String, String> = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    config::load(&move |k: &str| m.get(k).cloned()).unwrap()
}

#[test]
fn stream_lists() {
    let c = cfg(&[("SINK", "bus")]);
    assert_eq!(streams(&c, true), vec!["xauusdt@depth@100ms", "xauusdt@bookTicker"]);
    assert_eq!(streams(&c, false), vec!["xauusdt@aggTrade", "xauusdt@markPrice@1s", "xauusdt@forceOrder"]);
    let c = cfg(&[("SINK", "bus"), ("BINANCE_SYMBOLS", "XAUUSDT,BTCUSDT"), ("BN_TRADING_SESSION", "1")]);
    let m = streams(&c, false);
    assert_eq!(m.iter().filter(|s| *s == "tradingSession").count(), 1); // once per connection, not per symbol
    assert_eq!(m.last().unwrap(), "tradingSession");
    assert!(m.contains(&"btcusdt@forceOrder".to_string()));
    assert!(!streams(&c, true).iter().any(|s| s == "tradingSession"));
}

#[test]
fn force_order_matches_golden() {
    let Parsed::Market(ev) = parse_message(WS_FORCE_ORDER, RECV_US).unwrap() else { panic!() };
    assert_eq!(ev.kind, Kind::ForceOrder);
    assert_eq!(envelope(&ev), golden_compact("binance.forceorder"));
    assert_eq!(ev.subject(), "md.binance.forceorder.XAUUSDT");
    assert_eq!(ev.msg_id(), "binance.forceorder:XAUUSDT:1795184745682:1795184745690");
}

#[test]
fn trading_session_matches_golden() {
    let Parsed::Global(ev) = parse_message(WS_TRADING_SESSION, RECV_US).unwrap() else { panic!() };
    assert_eq!(ev.kind, Kind::TradingSession);
    assert_eq!(envelope(&ev), golden_compact("binance.trading_session"));
    assert_eq!(ev.subject(), "md.binance.trading_session.CommodityUpdate");
    assert_eq!(ev.msg_id(), "binance.trading_session:CommodityUpdate:1795184745650");
}
#[test]
fn live_message_shapes_parse() {
    // copied from the live /market stream on 2026-11-28
    let fo = r#"{"stream":"!forceOrder@arr","data":{"e":"forceOrder","E":1795846271095,"o":{"s":"TAGUSDT","S":"SELL","o":"LIMIT","f":"IOC","q":"3520951","p":"0.0005022","ap":"0.0005067","X":"FILLED","l":"297783","z":"3520951","T":1795846270246,"ps":"TAGUSDT","st":1}}}"#;
    let Parsed::Market(ev) = parse_message(fo, 1).unwrap() else { panic!() };
    assert_eq!(
        String::from_utf8(ev.payload).unwrap(),
        r#"{"symbol":"TAGUSDT","side":"SELL","order_type":"LIMIT","tif":"IOC","qty":3520951.0,"price":0.0005022,"avg_price":0.0005067,"status":"FILLED","last_filled_qty":297783.0,"filled_qty":3520951.0}"#
    );
    assert_eq!((ev.ts_exch, ev.ts_event), (Some(1795846270246000), Some(1795846271095000)));
    for (e, s) in [("TW_EquityUpdate", "NO_TRADING"), ("FXUpdate", "REGULAR"), ("KR_EquityUpdate", "PRE_MARKET"), ("EquityUpdate", "OVERNIGHT")] {
        let raw = session_msg(e, s);
        let Parsed::Global(ev) = parse_message(&raw, 1).unwrap() else { panic!("{}", e) };
        let want = String::from("{\"market\":\"") + e + "\",\"session_type\":\"" + s + "\",\"start_ts\":1795757100000000,\"end_ts\":1796000400000000}";
        assert_eq!(String::from_utf8(ev.payload).unwrap(), want);
        assert_eq!(ev.symbol, e);
        assert_eq!((ev.ts_exch, ev.ts_event), (Some(1795846267564000), Some(1795846267564000)));
    }
    // a missing field is a bad message (reported), never a panic
    assert_eq!(parse_message(r#"{"e":"forceOrder","E":1,"o":{"s":"X","S":"BUY"}}"#, 1).unwrap_err(), "KeyError('o')");
    assert!(parse_message(r#"{"e":"forceOrder","E":1,"o":[1]}"#, 1).is_err());
    assert_eq!(parse_message(r#"{"e":"forceOrder","E":1}"#, 1).unwrap_err(), "KeyError('o')");
    // the existing kinds that end in "Update" are not taken for a session
    assert!(matches!(parse_message(r#"{"e":"markPriceUpdate","E":1,"s":"X","p":"1","P":"1","i":"1","r":"0","T":1}"#, 1).unwrap(), Parsed::Market(_)));
    assert!(matches!(parse_message(r#"{"e":"SomethingUpdate","E":1,"s":"X","t":1,"T":2,"S":"Y"}"#, 1).unwrap(), Parsed::Ignored));
}

fn session_msg(e: &str, s: &str) -> String {
    String::from("{\"stream\":\"tradingSession\",\"data\":{\"e\":\"") + e + "\",\"E\":1795846267564,\"t\":1795757100000,\"T\":1796000400000,\"S\":\"" + s + "\"}}"
}

#[test]
fn core_publishes_liquidations_of_its_symbols_and_every_session() {
    let core = core_with(5, 100, RECV_US);
    core.handle(false, WS_FORCE_ORDER, RECV_NS);
    core.handle(false, &WS_FORCE_ORDER.replace("XAUUSDT", "BTCUSDT"), RECV_NS); // not this instance
    core.handle(false, WS_TRADING_SESSION, RECV_NS);
    let md = drain(&core.md);
    assert_eq!(md.len(), 2);
    assert_eq!(md[0].0, "md.binance.forceorder.XAUUSDT");
    assert_eq!(md[0].2, golden_compact("binance.forceorder"));
    assert_eq!(md[1].0, "md.binance.trading_session.CommodityUpdate");
    assert_eq!(md[1].2, golden_compact("binance.trading_session").replacen("\"pseq\":1,", "\"pseq\":2,", 1));
    assert!(core.ops.is_empty());
}
#[test]
fn book_l20_from_the_real_book_path_matches_golden() {
    let mut s = BookSync::new("XAUUSDT", 5).with_levels_stored(20);
    let Parsed::Depth(_, d) = parse_message(WS_DEPTH, RECV_US).unwrap() else { panic!() };
    assert_eq!(s.on_event(d), Status::Buffered);
    let snap = parse_snapshot(BOOK_SNAPSHOT).unwrap();
    let (ok, rows) = s.load_snapshot(12, &snap.bids, &snap.asks);
    assert!(ok && rows.len() == 1);
    assert_eq!(envelope(&event::book_l5(&rows[0])), golden_compact("binance.book_l5")); // unchanged
    let l20 = s.take_l20();
    assert_eq!(l20.len(), 1);
    let ev = event::book_l20(&l20[0]);
    assert_eq!(ev.kind, Kind::BookL20);
    assert_eq!(envelope(&ev), golden_compact("binance.book_l20"));
    assert_eq!(ev.subject(), "md.binance.book_l20.XAUUSDT");
}

fn lv(base: f64, step: f64, n: usize) -> Vec<(f64, f64)> {
    (0..n).map(|i| (base + step * i as f64, 1.0 + i as f64)).collect()
}

fn dev(first: i64, last: i64, prev: i64, bids: Vec<(f64, f64)>, asks: Vec<(f64, f64)>) -> DepthEvent {
    DepthEvent { t_ms: 1000 + last, e_ms: 1001 + last, first_id: first, last_id: last, prev_id: prev, bids, asks, recv_us: 7 }
}

#[test]
fn book_l20_rows_follow_the_top_20() {
    let mut s = BookSync::new("X", 5).with_levels_stored(20);
    s.on_event(dev(1, 5, 0, vec![], vec![]));
    let (ok, rows) = s.load_snapshot(3, &lv(100.0, -0.5, 30), &lv(101.0, 0.5, 30));
    assert!(ok && rows.len() == 1);
    let r = s.take_l20();
    assert_eq!(r.len(), 1);
    assert_eq!((r[0].bids.len(), r[0].asks.len()), (20, 20));
    assert_eq!(r[0].bids[0], (100.0, 1.0));
    assert_eq!(r[0].bids[19], (90.5, 20.0));
    assert_eq!(r[0].asks[19], (110.5, 20.0));
    // level 15 of the bids changes: an l20 row, no l5 row
    let Status::Applied(l5) = s.on_event(dev(6, 6, 5, vec![(93.0, 9.0)], vec![])) else { panic!() };
    assert!(l5.is_none());
    let r = s.take_l20();
    assert_eq!(r.len(), 1);
    assert_eq!(r[0].bids[14], (93.0, 9.0));
    assert_eq!(r[0].final_update_id, 6);
    // level 25: outside both
    let Status::Applied(l5) = s.on_event(dev(7, 7, 6, vec![(88.0, 9.0)], vec![])) else { panic!() };
    assert!(l5.is_none() && s.take_l20().is_empty());
    // the best ask: both
    let Status::Applied(l5) = s.on_event(dev(8, 8, 7, vec![], vec![(101.0, 3.0)])) else { panic!() };
    assert!(l5.is_some());
    assert_eq!(s.take_l20().len(), 1);
    // a gap: after the resync the first row is emitted again
    assert_eq!(s.on_event(dev(10, 10, 9, vec![], vec![])), Status::Gap);
    let (ok, _) = s.load_snapshot(10, &lv(100.0, -0.5, 30), &lv(101.0, 0.5, 30));
    assert!(ok);
    assert_eq!(s.take_l20().len(), 1);
    // BOOK_LEVELS_STORED=10: ten levels
    let mut s = BookSync::new("X", 5).with_levels_stored(10);
    s.on_event(dev(1, 5, 0, vec![], vec![]));
    s.load_snapshot(3, &lv(100.0, -0.5, 30), &lv(101.0, 0.5, 30));
    let r = s.take_l20();
    assert_eq!((r[0].bids.len(), r[0].asks.len()), (10, 10));
}

#[test]
fn failed_replay_publishes_no_l20_rows() {
    let mut s = BookSync::new("X", 5).with_levels_stored(20);
    for x in [dev(1, 5, 0, vec![], vec![]), dev(6, 7, 5, vec![(100.0, 2.0)], vec![]), dev(9, 9, 8, vec![], vec![])] {
        s.on_event(x);
    }
    let (ok, _) = s.load_snapshot(6, &lv(100.0, -0.5, 30), &lv(101.0, 0.5, 30)); // applies u=7, then pu=8 != 7
    assert!(!ok);
    assert!(s.take_l20().is_empty());
}
// -- the default output is unchanged ------------------------------------------------------------------

const SNAP_30: &str = r#"{"lastUpdateId": 12, "T": 1795184745000, "bids": [["3564.50", "1"], ["3564.40", "3"], ["3564.54", "5"], ["3564.30", "1"], ["3564.20", "2"], ["3564.10", "4"], ["3564.00", "7"], ["3563.90", "1"]], "asks": [["3570.00", "2"], ["3571.00", "4"], ["3572.00", "1"], ["3573.00", "1"], ["3574.00", "3"], ["3575.00", "6"], ["3576.00", "2"]]}"#;

fn diff(u: i64, pu: i64, b: &str, a: &str) -> String {
    let mut s = String::from("{\"stream\":\"xauusdt@depth@100ms\",\"data\":{\"e\":\"depthUpdate\",\"E\":");
    s += &(1795184765200 + u).to_string();
    s += ",\"T\":";
    s += &(1795184765100 + u).to_string();
    s += ",\"s\":\"XAUUSDT\",\"U\":";
    s += &u.to_string();
    s += ",\"u\":";
    s += &u.to_string();
    s += ",\"pu\":";
    s += &pu.to_string();
    s += ",\"b\":";
    s += b;
    s += ",\"a\":";
    s += a;
    s += "}}";
    s
}

/// A fixed session through the Core: market data of every kind, a buffered diff, the snapshot, diffs
/// changing the top 5 / only deeper levels / nothing, a liquidation, a gap (resync).
fn session(core: &bn_collector::core::Core) {
    core.handle(true, WS_BOOK_TICKER, RECV_NS);
    core.handle(false, WS_AGG_TRADE, RECV_NS);
    core.handle(false, WS_MARK_PRICE, RECV_NS);
    core.handle(true, WS_DEPTH, RECV_NS); // U=10 u=15 pu=9, buffered
    let snap = parse_snapshot(SNAP_30).unwrap();
    assert!(core.apply_snapshot("XAUUSDT", &snap, RECV_US));
    core.handle(true, &diff(16, 15, r#"[["3564.00","9"]]"#, "[]"), RECV_NS); // bid level 7: no l5 row
    core.handle(true, &diff(17, 16, r#"[["3564.55","1.25"]]"#, "[]"), RECV_NS); // new best bid
    core.handle(true, &diff(18, 17, "[]", r#"[["3576.00","0"]]"#), RECV_NS); // ask level 7 removed
    core.handle(true, &diff(19, 18, "[]", "[]"), RECV_NS); // nothing
    core.handle(false, WS_FORCE_ORDER, RECV_NS);
    core.handle(true, &diff(21, 20, r#"[["3564.50","0"]]"#, "[]"), RECV_NS); // gap: resync event
    core.handle(false, WS_AGG_TRADE, RECV_NS);
}

/// md messages without the pseq (it shifts when book_l20 messages are interleaved)
fn md_no_pseq(core: &bn_collector::core::Core) -> Vec<(String, String, String)> {
    drain(&core.md)
        .into_iter()
        .map(|(subj, id, data, pseq)| (subj, id, data.replacen(&(String::from("\"pseq\":") + &pseq.to_string() + ","), "", 1)))
        .collect()
}

#[test]
fn default_levels_stored_output_is_unchanged() {
    // the default Core (BOOK_LEVELS_STORED=5) publishes no book_l20 at all
    let base = core_with(5, 1000, RECV_US);
    session(&base);
    let md = drain(&base.md);
    let kinds: Vec<&str> = md.iter().map(|m| m.0.split('.').nth(2).unwrap()).collect();
    assert_eq!(kinds, vec!["book_ticker", "agg_trade", "mark_price", "depth_snapshot", "book_l5", "book_l5", "forceorder", "agg_trade"]);
    for (i, m) in md.iter().enumerate() {
        assert_eq!(m.3, i as u64 + 1); // pseq 1..n, no holes
    }
    // the existing golden envelopes, byte for byte
    for (i, name) in [(0usize, "binance.book_ticker"), (1, "binance.agg_trade"), (2, "binance.mark_price")] {
        let want = golden_compact(name).replacen("\"pseq\":1,", &(String::from("\"pseq\":") + &(i + 1).to_string() + ","), 1);
        assert_eq!(md[i].2, want);
    }
    let ops = drain(&base.ops);
    assert_eq!(ops.iter().filter(|o| o.2.contains("\"kind\":\"resync\"")).count(), 1);

    let reference = {
        let c = core_with(5, 1000, RECV_US);
        session(&c);
        md_no_pseq(&c)
    };
    // BOOK_LEVELS_STORED=5 set explicitly is the same; 20 only adds book_l20 messages
    for stored in [5usize, 20] {
        let c = core_stored(5, stored, 1000, RECV_US);
        session(&c);
        let all = md_no_pseq(&c);
        let others: Vec<_> = all.iter().filter(|m| !m.0.starts_with("md.binance.book_l20.")).cloned().collect();
        assert_eq!(others, reference, "stored={}", stored);
        let n20 = all.len() - others.len();
        if stored == 5 {
            assert_eq!(n20, 0);
            assert_eq!(drain(&c.ops), ops);
        } else {
            // the snapshot replay, bid level 7, the new best bid, ask level 7 removed (u=19 changed nothing)
            assert_eq!(n20, 4);
        }
    }
}

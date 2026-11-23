//! Book sync / resync / top-5 change detection: ports of binance_collector/tests/test_collector.py.
mod common;

use bn_collector::book::{compare_top, shadow_from_snapshot, BookSync, LocalBook, Side, Status};
use bn_collector::parse::{parse_message, DepthEvent, Parsed};
use common::*;

fn ev(first: i64, last: i64, prev: i64, bids: &[(f64, f64)], asks: &[(f64, f64)], t: i64) -> DepthEvent {
    DepthEvent { t_ms: t, e_ms: t + 1, first_id: first, last_id: last, prev_id: prev, bids: bids.to_vec(), asks: asks.to_vec(), recv_us: 5 }
}

fn e(first: i64, last: i64, prev: i64) -> DepthEvent {
    ev(first, last, prev, &[], &[], 1000)
}

const SNAP_B: [(f64, f64); 2] = [(100.0, 1.0), (99.0, 2.0)];
const SNAP_A: [(f64, f64); 2] = [(101.0, 1.0), (102.0, 3.0)];

fn applied(s: Status) -> Option<bn_collector::book::L5Row> {
    match s {
        Status::Applied(r) => r,
        other => panic!("expected applied, got {:?}", other),
    }
}

#[test]
fn parse_depth_update_gives_an_event() {
    let Parsed::Depth(sym, d) = parse_message(WS_DEPTH, RECV_US).unwrap() else { panic!() };
    assert_eq!(sym, "XAUUSDT");
    assert_eq!((d.last_id, d.prev_id, d.first_id), (15, 9, 10));
    assert_eq!(d.bids, vec![(3564.54, 0.0), (3564.5, 2.0)]);
    assert_eq!(d.asks, vec![(3570.0, 1.5)]);
    assert_eq!((d.t_ms, d.e_ms, d.recv_us), (1795184765097, 1795184765099, RECV_US));
}

#[test]
fn parse_unknown_and_bad_messages() {
    assert!(matches!(parse_message(r#"{"result":null,"id":1}"#, 1).unwrap(), Parsed::Ignored));
    assert!(matches!(parse_message("[1,2]", 1).unwrap(), Parsed::Ignored));
    assert!(matches!(parse_message(r#"{"stream":"x","data":[1]}"#, 1).unwrap(), Parsed::Ignored));
    assert!(parse_message("not json", 1).is_err());
    assert_eq!(parse_message(r#"{"e":"aggTrade","s":"XAUUSDT"}"#, 1).unwrap_err(), "KeyError('E')"); // parse.py reads E first
    // numbers as JSON numbers or strings, like float()/int()
    let Parsed::Market(m) = parse_message(r#"{"e":"aggTrade","E":"2","a":"7","s":"X","p":1.5,"q":2,"f":1,"l":2.0,"T":1,"m":0}"#, 1).unwrap() else { panic!() };
    assert_eq!(String::from_utf8(m.payload).unwrap(), r#"{"symbol":"X","agg_id":7,"price":1.5,"qty":2.0,"first_trade_id":1,"last_trade_id":2,"is_buyer_maker":false}"#);
    // bookTicker without E falls back to T (and vice versa)
    let Parsed::Market(m) = parse_message(r#"{"e":"bookTicker","u":1,"s":"X","b":"1","B":"1","a":"2","A":"1","T":5}"#, 1).unwrap() else { panic!() };
    assert_eq!((m.ts_exch, m.ts_event), (Some(5000), Some(5000)));
}

#[test]
fn snapshot_alignment_drops_old_and_requires_overlap() {
    let mut s = BookSync::new("XAUUSDT", 5);
    for x in [e(1, 5, 0), ev(6, 10, 5, &[(100.0, 9.0)], &[], 1000), ev(11, 14, 10, &[], &[(101.0, 0.0)], 1000)] {
        assert_eq!(s.on_event(x), Status::Buffered);
    }
    let (ok, rows) = s.load_snapshot(8, &SNAP_B, &SNAP_A); // drops u=5; 6<=8<=10 applies
    assert!(ok && s.synced && s.last_u == Some(14) && rows.len() == 2);
    assert_eq!(s.book.top(Side::Bid, 1), vec![(100.0, 9.0)]);
    assert_eq!(s.book.top(Side::Ask, 1), vec![(102.0, 3.0)]); // qty 0 deleted the 101 level
}

#[test]
fn snapshot_too_old_is_rejected_and_buffer_kept() {
    let mut s = BookSync::new("XAUUSDT", 5);
    s.on_event(e(20, 25, 19));
    let (ok, _) = s.load_snapshot(10, &SNAP_B, &SNAP_A); // first U=20 > L=10
    assert!(!ok && !s.synced && s.buffer.len() == 1);
    assert_eq!(s.gap_reason.as_deref(), Some("first event U=20 > lastUpdateId=10"));
    let (ok, _) = s.load_snapshot(22, &SNAP_B, &SNAP_A);
    assert!(ok && s.last_u == Some(25));
}

#[test]
fn gap_during_replay_keeps_the_rest_of_the_buffer() {
    let mut s = BookSync::new("XAUUSDT", 5);
    for x in [e(5, 10, 4), e(11, 12, 10), e(20, 21, 19), e(22, 23, 21)] {
        s.on_event(x);
    }
    let (ok, rows) = s.load_snapshot(7, &SNAP_B, &SNAP_A); // applies 5..10, 11..12, then pu=19 != 12
    assert!(!ok && rows.len() == 1);
    assert_eq!(s.buffer.iter().map(|x| x.last_id).collect::<Vec<_>>(), vec![21, 23]); // pending[i:]
    assert_eq!(s.gap_reason.as_deref(), Some("pu=19 != previous u=12"));
}

#[test]
fn empty_buffer_then_first_live_event_checked() {
    let mut s = BookSync::new("XAUUSDT", 5);
    assert_eq!(s.load_snapshot(50, &SNAP_B, &SNAP_A), (true, vec![]));
    assert_eq!(s.on_event(e(40, 45, 39)), Status::Dropped); // u < L
    let row = applied(s.on_event(ev(46, 55, 45, &[(100.5, 1.0)], &[], 1000))).unwrap();
    assert_eq!(row.bids[0].0, 100.5);
}

#[test]
fn pu_gap_triggers_resync() {
    let mut s = BookSync::new("XAUUSDT", 5);
    s.load_snapshot(10, &SNAP_B, &SNAP_A);
    applied(s.on_event(e(8, 12, 7)));
    let epoch = s.epoch;
    assert_eq!(s.on_event(e(14, 16, 13)), Status::Gap); // pu 13 != 12
    assert!(!s.synced && s.epoch == epoch + 1);
    assert_eq!(s.gap_reason.as_deref(), Some("pu=13 != previous u=12"));
    assert_eq!(s.buffer.len(), 1); // offending event kept for the next snapshot
    let (ok, _) = s.load_snapshot(15, &SNAP_B, &SNAP_A); // 14<=15<=16
    assert!(ok && s.last_u == Some(16));
}

#[test]
fn buffer_is_bounded() {
    let mut s = BookSync::new("XAUUSDT", 5);
    for i in 0..(bn_collector::book::MAX_BUFFER as i64 + 1) {
        s.on_event(e(i, i, i - 1));
    }
    assert_eq!(s.buffer.len(), bn_collector::book::MAX_BUFFER / 2 + 1);
}

#[test]
fn l5_row_top_n_and_microprice() {
    let mut s = BookSync::new("XAUUSDT", 2);
    let bids: Vec<(f64, f64)> = (0..5).map(|i| (100.0 - i as f64, 1.0 + i as f64)).collect();
    let asks: Vec<(f64, f64)> = (0..5).map(|i| (101.0 + i as f64, 2.0 + i as f64)).collect();
    s.load_snapshot(1, &bids, &asks);
    let row = applied(s.on_event(ev(1, 2, 0, &[], &[], 2000))).unwrap();
    assert_eq!((row.t_ms, row.e_ms), (2000, 2001));
    assert_eq!(row.bids, vec![(100.0, 1.0), (99.0, 2.0)]);
    assert_eq!(row.asks, vec![(101.0, 2.0), (102.0, 3.0)]);
    let ev = bn_collector::event::book_l5(&row);
    let p = String::from_utf8(ev.payload).unwrap();
    assert_eq!(
        p,
        r#"{"symbol":"XAUUSDT","final_update_id":2,"bids":[[100.0,1.0],[99.0,2.0]],"asks":[[101.0,2.0],[102.0,3.0]],"bid_qty_sum_5":3.0,"ask_qty_sum_5":5.0,"mid":100.5,"microprice":100.33333333333333}"#
    );
    assert_eq!((ev.ts_exch, ev.ts_event), (Some(2_000_000), Some(2_001_000)));
}

#[test]
fn l5_thin_book_has_no_mid_and_int_zero_sum() {
    let mut s = BookSync::new("XAUUSDT", 5);
    s.load_snapshot(1, &[], &[(101.0, 1.0)]);
    let row = applied(s.on_event(e(1, 2, 0))).unwrap();
    let p = String::from_utf8(bn_collector::event::book_l5(&row).payload).unwrap();
    // Python: sum() of an empty side is the int 0; mid/microprice absent
    assert_eq!(p, r#"{"symbol":"XAUUSDT","final_update_id":2,"bids":[],"asks":[[101.0,1.0]],"bid_qty_sum_5":0,"ask_qty_sum_5":1.0}"#);
}

#[test]
fn l5_emitted_only_when_the_top_five_change_and_always_after_a_resync() {
    let mut s = BookSync::new("XAUUSDT", 5);
    let bids: Vec<(f64, f64)> = (0..8).map(|i| (100.0 - i as f64, 1.0)).collect();
    let asks: Vec<(f64, f64)> = (0..8).map(|i| (101.0 + i as f64, 1.0)).collect();
    let (ok, rows) = s.load_snapshot(1, &bids, &asks);
    assert!(ok && rows.is_empty());
    assert!(applied(s.on_event(e(1, 2, 0))).is_some()); // first row
    assert!(applied(s.on_event(ev(3, 4, 2, &[(100.0, 1.0)], &[], 1000))).is_none()); // same px/qty re-sent
    assert!(applied(s.on_event(ev(5, 6, 4, &[(93.0, 9.0)], &[], 1000))).is_none()); // 8th level
    let r = applied(s.on_event(ev(7, 8, 6, &[], &[(105.0, 4.0)], 1000))).unwrap(); // 5th ask qty
    assert_eq!(r.asks[4], (105.0, 4.0));
    let r = applied(s.on_event(ev(9, 10, 8, &[(96.5, 1.0)], &[], 1000))).unwrap(); // new level in top 5
    assert_eq!(r.bids[4].0, 96.5);
    assert_eq!(s.on_event(e(20, 21, 15)), Status::Gap);
    let (ok, rows) = s.load_snapshot(30, &bids, &asks);
    assert!(ok && rows.is_empty());
    assert!(applied(s.on_event(e(29, 31, 30))).is_some()); // unchanged book, first after resync
}

#[test]
fn shadow_and_compare() {
    let mut local = BookSync::new("XAUUSDT", 5);
    local.load_snapshot(10, &SNAP_B, &SNAP_A);
    local.start_tap();
    local.on_event(ev(8, 12, 7, &[(100.0, 5.0)], &[], 1000));
    local.on_event(ev(13, 14, 12, &[], &[(101.0, 0.0)], 1000));
    let tapped = local.stop_tap();
    let (shadow, last) = shadow_from_snapshot(12, &[(100.0, 5.0), (99.0, 2.0)], &SNAP_A, &tapped).unwrap();
    assert_eq!(last, 14);
    assert!(compare_top(&local.book, &shadow, 20).is_empty());
    let (bad, _) = shadow_from_snapshot(12, &[(100.0, 6.0), (99.0, 2.0)], &SNAP_A, &tapped).unwrap();
    assert_eq!(compare_top(&local.book, &bad, 20), vec!["bid levels differ at [1]".to_string()]);
    assert!(shadow_from_snapshot(5, &SNAP_B, &SNAP_A, &[e(30, 31, 29)]).is_none());
}

#[test]
fn localbook_zero_removes() {
    let mut b = LocalBook::from_snapshot(&[(1.0, 1.0)], &[(2.0, 1.0)]);
    b.apply(&[(1.0, 0.0)], &[]);
    assert!(b.top(Side::Bid, 5).is_empty());
}

/// The Collector wiring (test_collector_book_path_publishes_l5_only_when_the_top_five_changed).
#[test]
fn core_book_path_publishes_l5_only_when_top_five_changed() {
    let core = core_with(5, 1000, RECV_US);
    core.on_public(WS_DEPTH, RECV_NS).unwrap();
    let snap = bn_collector::parse::parse_snapshot(BOOK_SNAPSHOT).unwrap();
    assert!(core.apply_snapshot("XAUUSDT", &snap, RECV_US));
    let md = drain(&core.md);
    assert_eq!(md.iter().map(|m| m.0.as_str()).collect::<Vec<_>>(), vec!["md.binance.depth_snapshot.XAUUSDT", "md.binance.book_l5.XAUUSDT"]);
    let ops = drain(&core.ops);
    assert!(ops[0].2.contains(r#""kind":"snapshot","detail":"synced lastUpdateId=12 replayed=1""#));
    let nxt = r#"{"stream": "x", "data": {"e": "depthUpdate", "E": 1795184765199, "T": 1795184765197, "s": "XAUUSDT", "U": 16, "u": 17, "pu": 15, "b": [["3564.5", "5"]], "a": []}}"#;
    core.on_public(nxt, RECV_NS).unwrap();
    assert_eq!(drain(&core.md).len(), 1);
    let same = nxt.replace(r#""U": 16, "u": 17, "pu": 15"#, r#""U": 18, "u": 19, "pu": 17"#);
    core.on_public(&same, RECV_NS).unwrap();
    assert!(core.md.is_empty());
    assert_eq!(core.books["XAUUSDT"].lock().unwrap().sync.last_u, Some(19)); // the book still advanced
    // a pu gap publishes a resync event on OPS
    let gap = nxt.replace(r#""U": 16, "u": 17, "pu": 15"#, r#""U": 30, "u": 31, "pu": 29"#);
    core.on_public(&gap, RECV_NS).unwrap();
    let ops = drain(&core.ops);
    assert!(ops[0].2.contains(r#""kind":"resync","detail":"pu=29 != previous u=19""#), "{}", ops[0].2);
}

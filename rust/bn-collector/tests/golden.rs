//! The envelopes built from the golden inputs must equal dataplane/tests/golden/binance.*.v1.json
//! byte for byte (after removing the pretty-printing whitespace).
mod common;

use bn_collector::book::{BookSync, Status};
use bn_collector::event::{self, encode_envelope, src_run_fragment, Kind};
use bn_collector::parse::{parse_message, parse_snapshot, Parsed};
use common::*;

fn envelope(ev: &bn_collector::event::Event) -> String {
    let mut out = Vec::new();
    encode_envelope(&mut out, ev, &src_run_fragment(SRC, RUN), 1, RECV_US, RECV_US + 150);
    String::from_utf8(out).unwrap()
}

fn market(raw: &str) -> bn_collector::event::Event {
    match parse_message(raw, RECV_US).unwrap() {
        Parsed::Market(ev) => ev,
        other => panic!("not a market message: {:?}", other),
    }
}

#[test]
fn book_ticker_matches_golden() {
    let ev = market(WS_BOOK_TICKER);
    assert_eq!(envelope(&ev), golden_compact("binance.book_ticker"));
    assert_eq!(ev.subject(), "md.binance.book_ticker.XAUUSDT");
    assert_eq!(ev.msg_id(), "binance.book_ticker:XAUUSDT:12179792477312");
}

#[test]
fn agg_trade_unwrapped_message_matches_golden() {
    let ev = market(WS_AGG_TRADE);
    assert_eq!(envelope(&ev), golden_compact("binance.agg_trade"));
    assert_eq!(ev.subject(), "md.binance.agg_trade.XAUUSDT");
}

#[test]
fn mark_price_matches_golden() {
    let ev = market(WS_MARK_PRICE);
    // funding_rate 2.485e-05: Python repr exponent form
    assert_eq!(envelope(&ev), golden_compact("binance.mark_price"));
}

#[test]
fn depth_snapshot_matches_golden() {
    let snap = parse_snapshot(SNAPSHOT).unwrap();
    let ev = event::depth_snapshot("XAUUSDT", &snap, RECV_US);
    assert_eq!(envelope(&ev), golden_compact("binance.depth_snapshot"));
    assert_eq!(ev.msg_id(), format!("binance.depth_snapshot:XAUUSDT:7:{}", RECV_US));
}

#[test]
fn book_l5_from_the_real_book_path_matches_golden() {
    let mut s = BookSync::new("XAUUSDT", 5);
    let Parsed::Depth(sym, d) = parse_message(WS_DEPTH, RECV_US).unwrap() else { panic!() };
    assert_eq!(sym, "XAUUSDT");
    assert_eq!(s.on_event(d), Status::Buffered);
    let snap = parse_snapshot(BOOK_SNAPSHOT).unwrap();
    let (ok, rows) = s.load_snapshot(12, &snap.bids, &snap.asks);
    assert!(ok && rows.len() == 1);
    let ev = event::book_l5(&rows[0]);
    assert_eq!(ev.kind, Kind::BookL5);
    assert_eq!(envelope(&ev), golden_compact("binance.book_l5"));
}

#[test]
fn collector_event_matches_golden() {
    let ev = event::collector_event("XAUUSDT", "resync", "pu=9 != previous u=8", RECV_US);
    assert_eq!(envelope(&ev), golden_compact("binance.collector_event"));
    assert_eq!(ev.subject(), "ops.binance.collector_event.XAUUSDT");
}

#[test]
fn depth_update_is_not_published() {
    let core = core_with(5, 100, RECV_US);
    core.on_public(WS_DEPTH, RECV_NS).unwrap();
    assert!(core.md.is_empty() && core.ops.is_empty());
}

/// The same sequence as test_outputs.test_envelopes_from_real_messages_match_the_golden_samples,
/// through the Core: md pseq 1..5 in order, the event on OPS with its own pseq 1.
#[test]
fn core_publishes_golden_envelopes_in_order() {
    let core = core_with(5, 100, RECV_US);
    core.handle(true, WS_BOOK_TICKER, RECV_NS);
    core.handle(false, WS_AGG_TRADE, RECV_NS);
    core.handle(false, WS_MARK_PRICE, RECV_NS);
    core.handle(true, WS_DEPTH, RECV_NS); // buffered: nothing
    let snap = parse_snapshot(SNAPSHOT).unwrap();
    core.snapshot("XAUUSDT", &snap, RECV_US);
    core.event("XAUUSDT", "resync", "pu=9 != previous u=8");
    let md = drain(&core.md);
    let names = ["binance.book_ticker", "binance.agg_trade", "binance.mark_price", "binance.depth_snapshot"];
    assert_eq!(md.len(), names.len());
    for (i, (subj, msg_id, data, pseq)) in md.iter().enumerate() {
        assert_eq!(*pseq, i as u64 + 1);
        let gold = golden_compact(names[i]).replacen("\"pseq\":1,", &format!("\"pseq\":{},", pseq), 1);
        assert_eq!(data, &gold, "{}", names[i]);
        assert!(subj.starts_with("md.binance.") && msg_id.starts_with(names[i]));
    }
    let ops = drain(&core.ops);
    assert_eq!(ops.len(), 1);
    assert_eq!(ops[0].2, golden_compact("binance.collector_event"));
    assert_eq!(ops[0].0, "ops.binance.collector_event.XAUUSDT");
}

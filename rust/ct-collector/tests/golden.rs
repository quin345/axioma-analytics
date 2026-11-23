//! The envelopes built from the inputs of dataplane/tests/golden_cases.py must equal
//! dataplane/tests/golden/ctrader.*.v1.json byte for byte (after removing the pretty-printing whitespace).

use std::path::PathBuf;

use ct_collector::aggregate::Agg;
use ct_collector::event::{self, encode_envelope, src_run_fragment, DepthRecord, Kind, Num};
use ct_collector::pynum::utc_from_ms;

const RECV_US: i64 = 1_795_184_745_700_123_456 / 1000;
const RUN: &str = "0123456789abcdef0123456789abcdef";
const SRC: &str = "ctrader-collector@acgmarkets-136";
const CT_TS_MS: i64 = 1795168801234;

fn golden_compact(name: &str) -> String {
    let p = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../dataplane/tests/golden").join(format!("{}.v1.json", name));
    let text = std::fs::read_to_string(p).expect("golden file");
    let mut out = String::with_capacity(text.len());
    let (mut in_str, mut esc) = (false, false);
    for c in text.chars() {
        if in_str {
            out.push(c);
            if esc {
                esc = false;
            } else if c == '\\' {
                esc = true;
            } else if c == '"' {
                in_str = false;
            }
        } else if c == '"' {
            in_str = true;
            out.push(c);
        } else if !c.is_whitespace() {
            out.push(c);
        }
    }
    out
}

fn envelope(ev: &event::Event) -> String {
    let mut out = Vec::new();
    encode_envelope(&mut out, ev, &src_run_fragment(SRC, RUN), 1, RECV_US, RECV_US + 150);
    String::from_utf8(out).unwrap()
}

/// golden_cases.CT_ROW (values from aggregate.build_aggregate, float levels).
fn ct_row_agg() -> Agg {
    Agg {
        total_bid: 12.0,
        total_ask: 9.0,
        best_bid: Some(2630.15),
        best_ask: Some(2630.45),
        imbalance: 3.0,
        imbalance_ratio: Some(0.14285714285714285),
        vwap_bid: Some(2630.0625),
        vwap_ask: Some(2630.5333333333333),
        vwap_spread: Some(0.470833333333303),
        rel_spread: Some(0.00011405543093933282),
        rel_vwap_spread: Some(0.00017900366244660417),
    }
}

#[test]
fn depth_matches_golden() {
    let utc = utc_from_ms(CT_TS_MS).unwrap();
    let (ts, date) = (utc.isoformat(), utc.date());
    assert_eq!(ts, "2026-11-20T10:00:01.234000+00:00");
    let agg = ct_row_agg();
    let bids = [(Num::F(2630.15), Num::F(5.0)), (Num::F(2630.0), Num::F(7.0))];
    let asks = [(Num::F(2630.45), Num::F(4.0)), (Num::F(2630.6), Num::F(5.0))];
    let rec = DepthRecord {
        account: "49208255",
        symbol_id: "136",
        seq: 5021,
        timestamp: &ts,
        date: &date,
        agg: &agg,
        broker: "acgmarkets",
        valid: true,
        bids: &bids,
        asks: &asks,
        ts_recv: None,
    };
    let ev = event::depth(&rec, CT_TS_MS);
    assert_eq!(ev.kind, Kind::Depth);
    assert_eq!(envelope(&ev), golden_compact("ctrader.depth"));
    assert_eq!(ev.subject, "md.ctrader.depth.acgmarkets.49208255.136");
    assert_eq!(ev.msg_id(), "ctrader.depth:49208255-136-5021");
}

#[test]
fn spot_matches_golden() {
    let ev = event::spot("acgmarkets", "49208255", "136", 77, CT_TS_MS, Some(Num::F(2630.15)), Some(Num::F(2630.45)));
    assert_eq!(envelope(&ev), golden_compact("ctrader.spot"));
    assert_eq!(ev.subject, "md.ctrader.spot.acgmarkets.49208255.136");
    assert_eq!(ev.msg_id(), "ctrader.spot:49208255-136-1795168801234-77");
}

#[test]
fn subject_tokens_are_sanitised_like_python() {
    let ev = event::spot("ic markets.sc", "1", "2", 1, CT_TS_MS, None, None);
    assert_eq!(ev.subject, "md.ctrader.spot.ic_markets_sc.1.2");
    assert!(String::from_utf8(ev.payload).unwrap().ends_with(r#""bid":null,"ask":null}"#));
}

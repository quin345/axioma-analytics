//! Python/Rust row parity on committed fixtures. The expected files are produced by the live
//! Python writer code (tests/parity/pyref.py, which imports dataplane/); regenerate them with the
//! commands in its docstring (and README.md, "Parity") after an intentional change on either side.
//! tests/parity/test_parity.py runs the same comparison live against the current dataplane code.

use bn_qdb_writer::config;
use bn_qdb_writer::tools::{batch_text, dump_text, read_messages};
use std::collections::BTreeMap;

const NOW_US: i128 = 1_795_184_800_000_000; // pyref.NOW_US

fn fixture(name: &str) -> String {
    std::fs::read_to_string(format!("{}/tests/fixtures/{}", env!("CARGO_MANIFEST_DIR"), name)).unwrap()
}

fn cases() -> Vec<Vec<u8>> {
    read_messages(std::io::Cursor::new(fixture("parity_cases.jsonl")))
}

/// REJECT / BAD reasons are compared by category only (parser messages differ).
fn norm(s: &str) -> String {
    s.lines()
        .map(|l| {
            if l.starts_with("REJECT\t") {
                "REJECT"
            } else if l.starts_with("BAD\t") {
                "BAD"
            } else {
                l
            }
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[test]
fn per_message_rows_match_python() {
    let cfg = config::load(&BTreeMap::new()).unwrap();
    let got = norm(&dump_text(&cfg, &cases(), NOW_US));
    let want = norm(&fixture("parity_expected.txt"));
    let (g, w): (Vec<&str>, Vec<&str>) = (got.lines().collect(), want.lines().collect());
    for (i, (a, b)) in g.iter().zip(w.iter()).enumerate() {
        assert_eq!(a, b, "line {} differs", i + 1);
    }
    assert_eq!(g.len(), w.len());
    // the fixture covers every outcome
    for kind in ["ROWS", "REJECT", "BAD", "UNSUPPORTED"] {
        assert!(w.iter().any(|l| l.starts_with(kind)), "no {} case", kind);
    }
    for table in ["bn_book_ticker,", "bn_agg_trade,", "bn_book_l5,", "bn_depth_snapshot,", "bn_mark_price,", "bn_collector_event,"] {
        assert!(w.iter().any(|l| l.starts_with(table)), "no {} row", table);
    }
}

/// The bn-collector-only types (binance.forceorder, binance.trading_session, binance.book_l20), own
/// fixtures: the existing ones above are unchanged.
#[test]
fn extra_types_rows_and_bodies_match_python() {
    let cfg = config::load(&BTreeMap::new()).unwrap();
    let c = read_messages(std::io::Cursor::new(fixture("extra_parity_cases.jsonl")));
    let got = norm(&dump_text(&cfg, &c, NOW_US));
    let want = norm(&fixture("extra_parity_expected.txt"));
    let (g, w): (Vec<&str>, Vec<&str>) = (got.lines().collect(), want.lines().collect());
    for (i, (a, b)) in g.iter().zip(w.iter()).enumerate() {
        assert_eq!(a, b, "line {} differs", i + 1);
    }
    assert_eq!(g.len(), w.len());
    for table in ["bn_force_order,", "bn_trading_session,", "bn_book_l20,"] {
        assert!(w.iter().filter(|l| l.starts_with(table)).count() > 500, "{}", table);
    }
    for kind in ["ROWS", "REJECT", "BAD"] {
        assert!(w.iter().any(|l| l.starts_with(kind)), "no {} case", kind);
    }
    assert_eq!(batch_text(&cfg, &c, NOW_US), fixture("extra_parity_batch_expected.txt"));
}

#[test]
fn batch_request_bodies_are_byte_identical() {
    let cfg = config::load(&BTreeMap::new()).unwrap();
    assert_eq!(batch_text(&cfg, &cases(), NOW_US), fixture("parity_batch_expected.txt"));
}

#[test]
fn goldens_match_python() {
    // the first 12 cases are the six binance.*.v1.json goldens (compact + as stored)
    let cfg = config::load(&BTreeMap::new()).unwrap();
    let c = cases();
    let got = dump_text(&cfg, &c[..12], NOW_US);
    let want: String = {
        let all = fixture("parity_expected.txt");
        let mut out = String::new();
        let mut msgs = 0;
        for l in all.lines() {
            if l.starts_with("ROWS") || l.starts_with("REJECT") || l.starts_with("BAD") || l.starts_with("UNSUPPORTED") {
                msgs += 1;
                if msgs > 12 {
                    break;
                }
            }
            out.push_str(l);
            out.push('\n');
        }
        out
    };
    assert_eq!(got, want);
    assert!(got.contains("bn_agg_trade,symbol=XAUUSDT event_ts=1795184783301000t,recv_ts=1795184745700123t,agg_id=109841043i,price=3578.52,qty=0.838,first_trade_id=252111133i,last_trade_id=252111134i,is_buyer_maker=t 1795184783151000\n"));
    assert!(got.contains("funding_rate=2.485e-05,next_funding_ts=1795190400000000t"));
}

//! Python/Rust row parity for the cTrader types (WRITE_CTRADER=1: ct_depth / ct_spot) on committed
//! fixtures produced by the live Python writer code (tests/parity/pyref.py `ctcases`, then `dump` and
//! `batch` on them; see its docstring). Also: the switch off (the default) leaves every output of
//! the MD_BINANCE writer unchanged, and the switch on does not change a Binance row.

use bn_qdb_writer::config::{self, Config};
use bn_qdb_writer::tools::{batch_text, dump_text, read_messages};
use std::collections::BTreeMap;

const NOW_US: i128 = 1_795_184_800_000_000; // pyref.NOW_US

fn fixture(name: &str) -> String {
    std::fs::read_to_string(format!("{}/tests/fixtures/{}", env!("CARGO_MANIFEST_DIR"), name)).unwrap()
}

fn cases(name: &str) -> Vec<Vec<u8>> {
    read_messages(std::io::Cursor::new(fixture(name)))
}

fn cfg(kv: &[(&str, &str)]) -> Config {
    config::load(&kv.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect::<BTreeMap<_, _>>()).unwrap()
}

fn ct_cfg() -> Config {
    cfg(&[("WRITE_CTRADER", "1")])
}

/// REJECT / BAD reasons are compared by category only (parser messages differ).
fn norm(s: &str) -> Vec<String> {
    s.lines()
        .map(|l| {
            if l.starts_with("REJECT\t") {
                "REJECT".to_string()
            } else if l.starts_with("BAD\t") {
                "BAD".to_string()
            } else {
                l.to_string()
            }
        })
        .collect()
}

fn assert_lines(got: &[String], want: &[String]) {
    for (i, (a, b)) in got.iter().zip(want.iter()).enumerate() {
        assert_eq!(a, b, "line {} differs", i + 1);
    }
    assert_eq!(got.len(), want.len());
}

/// Split per-message dump output into messages: (outcome line, its row lines).
fn messages(text: &str) -> Vec<Vec<String>> {
    let mut out: Vec<Vec<String>> = Vec::new();
    for l in norm(text) {
        if l.starts_with("ROWS\t") || l == "REJECT" || l == "BAD" || l == "UNSUPPORTED" {
            out.push(vec![l]);
        } else {
            out.last_mut().unwrap().push(l);
        }
    }
    out
}

/// The "--- table n" blocks of a batch dump, in request order.
fn blocks(text: &str) -> Vec<(String, String)> {
    let mut out: Vec<(String, String)> = Vec::new();
    for l in text.split_inclusive(10 as char) {
        if l.starts_with("--- ") {
            out.push((l.to_string(), String::new()));
        } else {
            out.last_mut().unwrap().1.push_str(l);
        }
    }
    out
}

#[test]
fn ct_rows_match_python() {
    let got = norm(&dump_text(&ct_cfg(), &cases("ct_parity_cases.jsonl"), NOW_US));
    let want = norm(&fixture("ct_parity_expected.txt"));
    assert_lines(&got, &want);
    for kind in ["ROWS", "REJECT", "BAD"] {
        assert!(want.iter().any(|l| l.starts_with(kind)), "no {} case", kind);
    }
    for (table, at_least) in [("ct_depth,", 1000), ("ct_spot,", 500)] {
        assert!(want.iter().filter(|l| l.starts_with(table)).count() >= at_least, "too few {} rows", table);
    }
}

#[test]
fn ct_prefix_applies_but_never_the_suffix() {
    let c = cases("ct_parity_cases.jsonl");
    let got = dump_text(&cfg(&[("WRITE_CTRADER", "1"), ("TABLE_PREFIX", "zz_"), ("TABLE_SUFFIX", "_v2")]), &c[..4], NOW_US);
    let lines: Vec<&str> = got.lines().collect();
    assert!(lines[1].starts_with("zz_ct_depth,account=49208255,") && lines[5].starts_with("zz_ct_spot,account=49208255,"), "{}", got);
    assert!(!got.contains("_v2"));
}

#[test]
fn ct_batch_request_bodies_match_python_per_table() {
    // The request bodies of each table are byte-identical. The order of the per-table requests inside a
    // batch can differ (README, known differences): a table whose first message in the batch is BAD keeps
    // its place here; Python orders the tables by their first row written.
    let got = blocks(&batch_text(&ct_cfg(), &cases("ct_parity_cases.jsonl"), NOW_US));
    let want = blocks(&fixture("ct_parity_batch_expected.txt"));
    let (mut g, mut w) = (got.clone(), want.clone());
    g.sort();
    w.sort();
    assert_eq!(g, w);
    assert_eq!(&got[..2], &want[..2]); // ct_depth, then ct_spot, as in Python
    assert!(got[0].0.starts_with("--- ct_depth ") && got[1].0.starts_with("--- ct_spot "));
}

#[test]
fn ct_goldens_and_adapter_inputs_match_python_exactly() {
    // the first 9 cases: ctrader.depth / ctrader.spot goldens (compact + as stored), then the five
    // adapter inputs of golden_cases / test_ct_writer (raw integers, null prices, ISO ts, null side)
    let c = cases("ct_parity_cases.jsonl");
    let got = messages(&dump_text(&ct_cfg(), &c[..9], NOW_US));
    let want = messages(&fixture("ct_parity_expected.txt"));
    assert_eq!(got, want[..9].to_vec());
    let golden_depth = concat!(
        "ct_depth,account=49208255,symbol_id=136,broker=acgmarkets ts_recv=1795184745700123t,event_seq=5021i,",
        "total_bid=12.0,total_ask=9.0,best_bid=2630.15,best_ask=2630.45,imbalance=3.0,imbalance_ratio=0.14285714285714285,",
        "vwap_bid=2630.0625,vwap_ask=2630.5333333333333,vwap_spread=0.470833333333303,rel_spread=0.00011405543093933282,",
        r#"rel_vwap_spread=0.00017900366244660417,valid=t,bids="[[2630.15,5.0],[2630.0,7.0]]",asks="[[2630.45,4.0],[2630.6,5.0]]" "#,
        "1795168801234000"
    );
    assert_eq!(got[0][1], golden_depth);
    assert_eq!(got[2][1], "ct_spot,account=49208255,symbol_id=136,broker=acgmarkets ts_recv=1795184745700123t,seq=77i,bid=2630.15,ask=2630.45 1795168801234000");
    // the raw integers of the collector stay integers inside the levels
    assert!(got[4][1].contains(r#"bids="[[263015000,500],[263000000,700]]""#), "{}", got[4][1]);
    // null prices are left out, an empty level list is "[]"
    assert!(!got[5][1].contains("best_bid=") && got[5][1].contains(r#"bids="[]""#), "{}", got[5][1]);
    // a null side is left out of ct_spot
    assert!(got[7][1].contains("seq=1795184745700001i,bid=263015000.0 "), "{}", got[7][1]);
}

#[test]
fn switch_off_leaves_ct_unsupported_and_the_rest_unchanged() {
    // the default (deployed) configuration: every ct message that Python turns into rows or a BAD is
    // UNSUPPORTED here (acked, counted as skipped_msgs), exactly as before; Binance and rejects unchanged
    let c = cases("ct_parity_cases.jsonl");
    let got = messages(&dump_text(&cfg(&[]), &c, NOW_US));
    let want = messages(&fixture("ct_parity_expected.txt"));
    assert_eq!(got.len(), want.len());
    let mut unsupported = 0;
    for (g, w) in got.iter().zip(want.iter()) {
        let ct_msg = (w.len() > 1 && w[1].starts_with("ct_")) || (w[0] == "BAD" && g[0] == "UNSUPPORTED");
        if ct_msg {
            assert_eq!(g, &vec!["UNSUPPORTED".to_string()]);
            unsupported += 1;
        } else {
            assert_eq!(g, w);
        }
    }
    assert!(unsupported > 2500, "{}", unsupported);
}

#[test]
fn switch_on_does_not_change_a_binance_row() {
    // the committed Binance fixtures (Python output) still match with WRITE_CTRADER=1
    let c = cases("parity_cases.jsonl");
    assert_lines(&norm(&dump_text(&ct_cfg(), &c, NOW_US)), &norm(&fixture("parity_expected.txt")));
    assert_eq!(batch_text(&ct_cfg(), &c, NOW_US), fixture("parity_batch_expected.txt"));
}

#[test]
fn an_object_inside_the_levels_is_a_bad_message() {
    // known difference: Python writes json.dumps of it; the parser here does not keep object content
    let golden = String::from_utf8(cases("ct_parity_cases.jsonl")[0].clone()).unwrap();
    let bad = golden.replace("[2630.15,5.0]", r#"[2630.15,{"x":1}]"#);
    assert_ne!(bad, golden);
    let got = dump_text(&ct_cfg(), &[bad.into_bytes()], NOW_US);
    assert!(got.starts_with("BAD\tbids: an object inside the levels"), "{}", got);
}

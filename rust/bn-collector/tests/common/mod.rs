//! Inputs of dataplane/tests/golden_cases.py, and helpers.
#![allow(dead_code)]

use std::path::PathBuf;
use std::sync::Arc;

use bn_collector::bus::Outbox;
use bn_collector::core::Core;

pub const RECV_NS: i64 = 1_795_184_745_700_123_456;
pub const RECV_US: i64 = RECV_NS / 1000;
pub const SRC: &str = "binance-collector@XAUUSDT";
pub const RUN: &str = "0123456789abcdef0123456789abcdef";

pub const WS_BOOK_TICKER: &str = r#"{"stream": "xauusdt@bookTicker", "data": {"e": "bookTicker", "u": 12179792477312, "s": "XAUUSDT", "b": "3581.95", "B": "41.313", "a": "3581.96", "A": "32.413", "T": 1795184745636, "E": 1795184745637, "st": 1}}"#;
pub const WS_AGG_TRADE: &str = r#"{"e": "aggTrade", "E": 1795184783301, "a": 109841043, "s": "XAUUSDT", "p": "3578.52", "q": "0.838", "nq": "0.838", "f": 252111133, "l": 252111134, "T": 1795184783151, "m": true, "st": 1}"#;
pub const WS_MARK_PRICE: &str = r#"{"stream": "xauusdt@markPrice@1s", "data": {"e": "markPriceUpdate", "E": 1795184800000, "s": "XAUUSDT", "p": "3580.1", "P": "3577.6", "i": "3578.3", "r": "0.00002485", "T": 1795190400000}}"#;
pub const WS_DEPTH: &str = r#"{"stream": "xauusdt@depth@100ms", "data": {"e": "depthUpdate", "E": 1795184765099, "T": 1795184765097, "s": "XAUUSDT", "U": 10, "u": 15, "pu": 9, "b": [["3564.54", "0.000"], ["3564.50", "2"]], "a": [["3570", "1.5"]]}}"#;
pub const SNAPSHOT: &str = r#"{"lastUpdateId": 7, "T": 1795184745000, "bids": [["3581.9", "2"], ["3581.95", "4"]], "asks": [["3582.1", "1"], ["3582.0", "1.5"]]}"#;
pub const BOOK_SNAPSHOT: &str = r#"{"lastUpdateId": 12, "bids": [["3564.50", "1"], ["3564.40", "3"], ["3564.54", "5"]], "asks": [["3570.00", "2"], ["3571.00", "4"]]}"#;

// dataplane/tests/golden_cases.py WS_EXTRA (bn-collector only types)
pub const WS_FORCE_ORDER: &str = r#"{"stream": "xauusdt@forceOrder", "data": {"e": "forceOrder", "E": 1795184745690, "o": {"s": "XAUUSDT", "S": "SELL", "o": "LIMIT", "f": "IOC", "q": "0.050", "p": "3571.20", "ap": "3575.84", "X": "FILLED", "l": "0.050", "z": "0.050", "T": 1795184745682, "ps": "XAUUSDT", "st": 1}}}"#;
pub const WS_TRADING_SESSION: &str = r#"{"stream": "tradingSession", "data": {"e": "CommodityUpdate", "E": 1795184745650, "t": 1795132800000, "T": 1795219200000, "S": "REGULAR"}}"#;

pub fn golden_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../dataplane/tests/golden")
}

/// The golden file (json.dumps(indent=2)) in the publisher's compact form: whitespace outside
/// strings removed, which is exactly separators=(",", ":").
pub fn golden_compact(name: &str) -> String {
    let text = std::fs::read_to_string(golden_dir().join(format!("{}.v1.json", name))).expect("golden file");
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

/// A Core with fixed run ids and clocks; ts_pub = RECV_US + 150 like the golden samples.
pub fn core_with(levels: usize, md_max: usize, wall_us: i64) -> Arc<Core> {
    let ts_pub: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(|| RECV_US + 150);
    let md = Arc::new(Outbox::new(SRC, RUN, md_max, 1 << 30, ts_pub.clone()));
    let ops = Arc::new(Outbox::new(SRC, RUN, 1000, 1 << 30, ts_pub));
    Arc::new(Core::new(&["XAUUSDT".to_string()], levels, md, ops, Arc::new(move || wall_us), Arc::new(|| 1000.0), false))
}

/// core_with plus BOOK_LEVELS_STORED.
pub fn core_stored(levels: usize, stored: usize, md_max: usize, wall_us: i64) -> Arc<Core> {
    let c = core_with(levels, md_max, wall_us);
    c.set_levels_stored(stored);
    c
}

pub fn drain(ob: &Outbox) -> Vec<(String, String, String, u64)> {
    ob.take(usize::MAX)
        .into_iter()
        .map(|m| (m.subject, m.msg_id, String::from_utf8(m.data.to_vec()).unwrap(), m.pseq))
        .collect()
}

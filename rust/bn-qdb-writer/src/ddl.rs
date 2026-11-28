//! Table DDL, identical to `qdb_writer.ddl_statements` (binance_collector.schema, rows.questdb.DDL for
//! ct_depth / ct_spot, DP_DDL) for the tables this writer touches; the parity test compares the strings.

use crate::rows::{Names, BN_BOOK_L20, BN_FORCE_ORDER, BN_TRADING_SESSION, CT_DEPTH, CT_SPOT};

pub const TTL_H: u32 = 47; // dataplane.p9.TTL_H

fn tbl(name: &str, cols: &[(String, &str)], keys: &[&str]) -> String {
    let body: Vec<String> = cols.iter().map(|(c, t)| format!("{} {}", c, t)).collect();
    let mut s = format!(
        "CREATE TABLE IF NOT EXISTS {} ({}) TIMESTAMP(ts) PARTITION BY HOUR TTL {} HOURS WAL",
        name,
        body.join(", "),
        TTL_H
    );
    if !keys.is_empty() {
        s += &format!(" DEDUP UPSERT KEYS({})", keys.join(", "));
    }
    s
}

fn c(cols: &[(&str, &'static str)]) -> Vec<(String, &'static str)> {
    cols.iter().map(|(a, b)| (a.to_string(), *b)).collect()
}

fn l5_cols() -> Vec<(String, &'static str)> {
    let mut cols = c(&[("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("final_update_id", "LONG")]);
    for side in ["bid", "ask"] {
        for kind in ["px", "qty"] {
            for i in 1..=5 {
                cols.push((format!("{}_{}_{}", side, kind, i), "DOUBLE"));
            }
        }
    }
    cols.extend(c(&[("bid_qty_sum_5", "DOUBLE"), ("ask_qty_sum_5", "DOUBLE"), ("mid", "DOUBLE"), ("microprice", "DOUBLE")]));
    cols
}

fn l20_cols() -> Vec<(String, &'static str)> {
    let mut cols = c(&[("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("final_update_id", "LONG")]);
    for side in ["bid", "ask"] {
        for kind in ["px", "qty"] {
            for i in 1..=crate::rows::L20_MAX_LEVELS {
                cols.push((format!("{}_{}_{}", side, kind, i), "DOUBLE"));
            }
        }
    }
    cols
}

/// The bn-collector-only tables (dataplane/rows/questdb.py BN_EXTRA_DDL), in its order.
fn extra_statements(names: &Names) -> Vec<(String, String)> {
    let n = |i: usize| names.phys[i].clone();
    vec![
        (n(BN_FORCE_ORDER), tbl(&n(BN_FORCE_ORDER), &c(&[("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"),
            ("symbol", "SYMBOL"), ("side", "SYMBOL"), ("order_type", "SYMBOL"), ("tif", "SYMBOL"), ("qty", "DOUBLE"), ("price", "DOUBLE"),
            ("avg_price", "DOUBLE"), ("status", "SYMBOL"), ("last_filled_qty", "DOUBLE"), ("filled_qty", "DOUBLE")]),
            &["ts", "symbol", "side"])),
        (n(BN_TRADING_SESSION), tbl(&n(BN_TRADING_SESSION), &c(&[("ts", "TIMESTAMP"), ("market", "SYMBOL"), ("session_type", "SYMBOL"),
            ("start_ts", "TIMESTAMP"), ("end_ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP")]),
            &["ts", "market"])),
        (n(BN_BOOK_L20), tbl(&n(BN_BOOK_L20), &l20_cols(), &["ts", "symbol", "final_update_id"])),
    ]
}

/// [(physical table, DDL)] in the order of qdb_writer.ddl_statements: bn tables (the six of the
/// Python collector, then the three bn-collector-only ones), the ct tables when `ctrader`
/// (WRITE_CTRADER), then the dp tables.
pub fn statements_for(names: &Names, ctrader: bool) -> Vec<(String, String)> {
    let mut out = statements(names);
    if ctrader {
        let ct = vec![
            (names.phys[CT_DEPTH].clone(), tbl(&names.phys[CT_DEPTH], &c(&[("ts", "TIMESTAMP"), ("ts_recv", "TIMESTAMP"),
                ("account", "SYMBOL"), ("symbol_id", "SYMBOL"), ("broker", "SYMBOL"), ("event_seq", "LONG"),
                ("total_bid", "DOUBLE"), ("total_ask", "DOUBLE"), ("best_bid", "DOUBLE"), ("best_ask", "DOUBLE"),
                ("imbalance", "DOUBLE"), ("imbalance_ratio", "DOUBLE"), ("vwap_bid", "DOUBLE"), ("vwap_ask", "DOUBLE"),
                ("vwap_spread", "DOUBLE"), ("rel_spread", "DOUBLE"), ("rel_vwap_spread", "DOUBLE"), ("valid", "BOOLEAN"),
                ("bids", "VARCHAR"), ("asks", "VARCHAR")]), &["ts", "account", "symbol_id", "event_seq"])),
            (names.phys[CT_SPOT].clone(), tbl(&names.phys[CT_SPOT], &c(&[("ts", "TIMESTAMP"), ("ts_recv", "TIMESTAMP"),
                ("account", "SYMBOL"), ("symbol_id", "SYMBOL"), ("broker", "SYMBOL"), ("seq", "LONG"), ("bid", "DOUBLE"),
                ("ask", "DOUBLE")]), &["ts", "account", "symbol_id", "seq"])),
        ];
        out.splice(9..9, ct);
    }
    out
}

/// [(physical table, DDL)] of the bn and dp tables (the MD_BINANCE writer), in the order of
/// qdb_writer.ddl_statements.
pub fn statements(names: &Names) -> Vec<(String, String)> {
    let n = |i: usize| names.phys[i].clone();
    let mut bn: Vec<(String, String)> = vec![
        (n(0), tbl(&n(0), &c(&[("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
            ("update_id", "LONG"), ("bid_px", "DOUBLE"), ("bid_qty", "DOUBLE"), ("ask_px", "DOUBLE"), ("ask_qty", "DOUBLE")]),
            &["ts", "symbol", "update_id"])),
        (n(1), tbl(&n(1), &c(&[("ts", "TIMESTAMP"), ("event_ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"),
            ("agg_id", "LONG"), ("price", "DOUBLE"), ("qty", "DOUBLE"), ("first_trade_id", "LONG"), ("last_trade_id", "LONG"),
            ("is_buyer_maker", "BOOLEAN")]), &["ts", "symbol", "agg_id"])),
        (n(2), tbl(&n(2), &c(&[("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("snapshot_id", "LONG"),
            ("side", "SYMBOL"), ("level", "INT"), ("price", "DOUBLE"), ("qty", "DOUBLE")]), &["ts", "symbol", "snapshot_id", "side", "level"])),
        (n(3), tbl(&n(3), &l5_cols(), &["ts", "symbol", "final_update_id"])),
        (n(4), tbl(&n(4), &c(&[("ts", "TIMESTAMP"), ("recv_ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("mark_px", "DOUBLE"),
            ("index_px", "DOUBLE"), ("est_settle_px", "DOUBLE"), ("funding_rate", "DOUBLE"), ("next_funding_ts", "TIMESTAMP")]),
            &["ts", "symbol"])),
        (n(5), tbl(&n(5), &c(&[("ts", "TIMESTAMP"), ("symbol", "SYMBOL"), ("kind", "SYMBOL"), ("detail", "STRING")]),
            &["ts", "symbol", "kind"])),
    ];
    bn.extend(extra_statements(names));
    bn.extend(vec![
        (n(6), tbl(&n(6), &c(&[("ts", "TIMESTAMP"), ("src", "SYMBOL"), ("run", "SYMBOL"), ("from_pseq", "LONG"), ("to_pseq", "LONG")]),
            &["ts", "src", "run", "from_pseq"])),
        (n(7), tbl(&n(7), &c(&[("ts", "TIMESTAMP"), ("target", "SYMBOL"), ("recv_ts", "TIMESTAMP"), ("latency_us", "LONG")]), &[])),
        (n(8), tbl(&n(8), &c(&[("ts", "TIMESTAMP"), ("kind", "SYMBOL"), ("detail", "STRING")]), &[])),
    ]);
    bn
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ddl_shapes() {
        let s = statements(&Names::new("zz_", ""));
        assert_eq!(s[0].0, "zz_bn_book_ticker");
        assert!(s[0].1.starts_with("CREATE TABLE IF NOT EXISTS zz_bn_book_ticker (ts TIMESTAMP, event_ts TIMESTAMP,"));
        assert!(s[0].1.ends_with("TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL DEDUP UPSERT KEYS(ts, symbol, update_id)"));
        assert!(s[3].1.contains("bid_px_5 DOUBLE, bid_qty_1 DOUBLE"));
        assert!(s[11].1.ends_with("TTL 47 HOURS WAL"));
        assert_eq!(s.len(), 12);
        assert_eq!(statements_for(&Names::new("zz_", ""), false), s);
        // the existing statements are unchanged and keep their order
        let names: Vec<&str> = s.iter().map(|x| x.0.as_str()).collect();
        assert_eq!(names, ["zz_bn_book_ticker", "zz_bn_agg_trade", "zz_bn_depth_snapshot", "zz_bn_book_l5", "zz_bn_mark_price",
            "zz_bn_collector_event", "zz_bn_force_order", "zz_bn_trading_session", "zz_bn_book_l20", "zz_dp_gap", "zz_dp_visibility",
            "zz_dp_writer_event"]);
    }

    #[test]
    fn new_tables_ddl() {
        // dataplane/rows/questdb.py BN_EXTRA_DDL, verbatim
        let s = statements(&Names::new("", ""));
        assert_eq!(s[6].1, "CREATE TABLE IF NOT EXISTS bn_force_order (ts TIMESTAMP, event_ts TIMESTAMP, recv_ts TIMESTAMP, \
            symbol SYMBOL, side SYMBOL, order_type SYMBOL, tif SYMBOL, qty DOUBLE, price DOUBLE, avg_price DOUBLE, \
            status SYMBOL, last_filled_qty DOUBLE, filled_qty DOUBLE) TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL \
            DEDUP UPSERT KEYS(ts, symbol, side)");
        assert_eq!(s[7].1, "CREATE TABLE IF NOT EXISTS bn_trading_session (ts TIMESTAMP, market SYMBOL, session_type SYMBOL, \
            start_ts TIMESTAMP, end_ts TIMESTAMP, event_ts TIMESTAMP, recv_ts TIMESTAMP) TIMESTAMP(ts) PARTITION BY HOUR \
            TTL 47 HOURS WAL DEDUP UPSERT KEYS(ts, market)");
        assert!(s[8].1.starts_with("CREATE TABLE IF NOT EXISTS bn_book_l20 (ts TIMESTAMP, event_ts TIMESTAMP, recv_ts TIMESTAMP, \
            symbol SYMBOL, final_update_id LONG, bid_px_1 DOUBLE, "));
        assert!(s[8].1.contains("bid_px_20 DOUBLE, bid_qty_1 DOUBLE"));
        assert!(s[8].1.ends_with("ask_qty_19 DOUBLE, ask_qty_20 DOUBLE) TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL \
            DEDUP UPSERT KEYS(ts, symbol, final_update_id)"));
        // shadow names: bn_* get the suffix
        assert_eq!(statements(&Names::new("zz_", "_v2"))[7].0, "zz_bn_trading_session_v2");
    }

    #[test]
    fn ct_ddl_is_rows_questdb_ddl() {
        // dataplane/rows/questdb.py DDL, verbatim (TTL p9.TTL_H = 47)
        let s = statements_for(&Names::new("", "_v2"), true);
        assert_eq!(s.len(), 14);
        assert_eq!(s[9].0, "ct_depth");
        assert_eq!(s[9].1, "CREATE TABLE IF NOT EXISTS ct_depth (ts TIMESTAMP, ts_recv TIMESTAMP, account SYMBOL, \
            symbol_id SYMBOL, broker SYMBOL, event_seq LONG, total_bid DOUBLE, total_ask DOUBLE, \
            best_bid DOUBLE, best_ask DOUBLE, imbalance DOUBLE, imbalance_ratio DOUBLE, \
            vwap_bid DOUBLE, vwap_ask DOUBLE, vwap_spread DOUBLE, rel_spread DOUBLE, \
            rel_vwap_spread DOUBLE, valid BOOLEAN, bids VARCHAR, asks VARCHAR) \
            TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL \
            DEDUP UPSERT KEYS(ts, account, symbol_id, event_seq)");
        assert_eq!(s[10].1, "CREATE TABLE IF NOT EXISTS ct_spot (ts TIMESTAMP, ts_recv TIMESTAMP, account SYMBOL, \
            symbol_id SYMBOL, broker SYMBOL, seq LONG, bid DOUBLE, ask DOUBLE) \
            TIMESTAMP(ts) PARTITION BY HOUR TTL 47 HOURS WAL \
            DEDUP UPSERT KEYS(ts, account, symbol_id, seq)");
        assert_eq!(s[0].0, "bn_book_ticker_v2");
        assert_eq!(s[11].0, "dp_gap");
        assert!(statements_for(&Names::new("zz_", ""), true)[9].1.starts_with("CREATE TABLE IF NOT EXISTS zz_ct_depth ("));
    }
}

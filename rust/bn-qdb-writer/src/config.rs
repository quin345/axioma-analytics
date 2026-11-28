//! Configuration from the environment, in the style of `qdb_writer.load_config`.

use crate::rows::{logical_index, Builder, Names};
use std::collections::{BTreeMap, HashSet};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Deliver {
    New,
    All,
    Last,
}

#[derive(Debug, Clone)]
pub struct Config {
    pub nats_url: String,
    pub questdb_http: String,
    pub prefix: String,
    pub suffix: String,
    pub stream: String,
    pub durable: String,
    /// start policy when the durable is created (an existing durable keeps its cursor)
    pub deliver: Deliver,
    /// AckPolicy::All (one ack per batch) or Explicit (one per message), on creation
    pub ack_all: bool,
    pub fetch_batch: usize,
    pub chunk_rows: usize,
    pub linger_ms: f64,
    pub max_batch_msgs: usize,
    pub max_ack_pending: i64,
    pub ack_wait_s: f64,
    pub lag_cap_s: f64,
    pub lag_cap_pending: u64,
    pub lag_cap_min_interval_s: f64,
    pub probe_interval_s: f64,
    pub probe_timeout_s: f64,
    pub gap_grace_s: f64,
    pub metrics_interval_s: f64,
    pub stop_timeout_s: f64,
    pub ensure_tables: bool,
    pub skip: HashSet<(String, usize)>,
    /// WRITE_CTRADER: also write ctrader.depth / ctrader.spot to ct_depth / ct_spot (and create
    /// those tables); off = they are counted as skipped_msgs, as before
    pub write_ctrader: bool,
}

/// Tables QDB_SKIP may name that never match a row: the retired bn_* tables (no rows of theirs are
/// built) and the cTrader tables (Python accepts them, but its filter keys on the row's "symbol"
/// symbol, which ct_depth / ct_spot rows do not have, so it never drops one).
const IGNORED: [&str; 4] = ["bn_depth_update", "bn_book_l2", "ct_depth", "ct_spot"];

/// QDB_SKIP "BTCUSDT:bn_agg_trade, ..." (qdb_writer.parse_skip); retired tables and the cTrader
/// tables are accepted and ignored.
pub fn parse_skip(text: &str) -> Result<HashSet<(String, usize)>, String> {
    let mut out = HashSet::new();
    for item in text.split(',') {
        let item = item.trim();
        if item.is_empty() {
            continue;
        }
        let (sym, table) = match item.split_once(':') {
            Some((s, t)) => (s.trim().to_uppercase(), t.trim()),
            None => (item.to_uppercase(), ""),
        };
        let idx = logical_index(table).filter(|&i| crate::rows::is_bn_data(i));
        if sym.is_empty() || (idx.is_none() && !IGNORED.contains(&table)) {
            return Err(format!("QDB_SKIP: expected SYMBOL:table with a known bn_* table, got '{}'", item));
        }
        if let Some(i) = idx {
            out.insert((sym, i));
        }
    }
    Ok(out)
}

fn num(e: &BTreeMap<String, String>, name: &str, default: f64) -> Result<f64, String> {
    match e.get(name).map(|s| s.trim()).filter(|s| !s.is_empty()) {
        None => Ok(default),
        Some(s) => match s.parse::<f64>() {
            Ok(v) if v >= 0.0 && v.is_finite() => Ok(v),
            _ => Err(format!("{} must be a number >= 0, got '{}'", name, s)),
        },
    }
}

fn pos_int(e: &BTreeMap<String, String>, name: &str, default: u64) -> Result<u64, String> {
    match e.get(name).map(|s| s.trim()).filter(|s| !s.is_empty()) {
        None => Ok(default),
        Some(s) => match s.parse::<u64>() {
            Ok(v) if v >= 1 => Ok(v),
            _ => Err(format!("{} must be an integer >= 1, got '{}'", name, s)),
        },
    }
}

fn nonneg_int(e: &BTreeMap<String, String>, name: &str, default: u64) -> Result<u64, String> {
    match e.get(name).map(|s| s.trim()).filter(|s| !s.is_empty()) {
        None => Ok(default),
        Some(s) => s.parse::<u64>().map_err(|_| format!("{} must be an integer >= 0, got '{}'", name, s)),
    }
}

fn flag(e: &BTreeMap<String, String>, name: &str, default: bool) -> bool {
    match e.get(name) {
        None => default,
        Some(v) => !matches!(v.trim().to_lowercase().as_str(), "0" | "false" | "no" | "off"),
    }
}

pub fn from_env() -> Result<Config, String> {
    load(&std::env::vars().collect())
}

pub fn load(e: &BTreeMap<String, String>) -> Result<Config, String> {
    let get = |k: &str, d: &str| e.get(k).cloned().unwrap_or_else(|| d.to_string());
    let deliver = match get("BN_DELIVER_POLICY", "new").trim().to_lowercase().as_str() {
        "new" => Deliver::New,
        "all" => Deliver::All,
        "last" => Deliver::Last,
        other => return Err(format!("BN_DELIVER_POLICY must be new, all or last, got '{}'", other)),
    };
    let ack_all = match get("BN_ACK_POLICY", "all").trim().to_lowercase().as_str() {
        "all" => true,
        "explicit" => false,
        other => return Err(format!("BN_ACK_POLICY must be all or explicit, got '{}'", other)),
    };
    let stream = get("BN_STREAM", "MD_BINANCE");
    let write_ctrader = flag(e, "WRITE_CTRADER", false);
    if stream == "MD_CTRADER" && !write_ctrader {
        return Err("BN_STREAM=MD_CTRADER needs WRITE_CTRADER=1: without it every message would be acked unwritten".into());
    }
    // the durable this writer owns on the stream: bn_writer (MD_BINANCE), ct_writer (MD_CTRADER)
    let durable_default = if stream == "MD_CTRADER" { "ct_writer" } else { "bn_writer" };
    let max_batch_msgs = pos_int(e, "BN_MAX_BATCH_MSGS", 50_000)? as usize;
    let max_ack_pending = pos_int(e, "BN_MAX_ACK_PENDING", 200_000)? as i64;
    if (max_batch_msgs as i64) * 2 > max_ack_pending {
        return Err(format!(
            "BN_MAX_ACK_PENDING ({}) must be at least twice BN_MAX_BATCH_MSGS ({}): one batch is written while the next is collected",
            max_ack_pending, max_batch_msgs
        ));
    }
    let cfg = Config {
        nats_url: get("NATS_URL", "nats://127.0.0.1:4222"),
        questdb_http: get("QUESTDB_HTTP", "http://127.0.0.1:9000").trim_end_matches('/').to_string(),
        prefix: get("TABLE_PREFIX", ""),
        suffix: get("TABLE_SUFFIX", ""),
        stream,
        durable: get("BN_DURABLE", durable_default),
        deliver,
        ack_all,
        fetch_batch: pos_int(e, "BN_FETCH_BATCH", 2_000)? as usize,
        chunk_rows: pos_int(e, "QDB_BATCH_ROWS", 50_000)? as usize,
        linger_ms: num(e, "QDB_LINGER_MS", 200.0)?,
        max_batch_msgs,
        max_ack_pending,
        ack_wait_s: num(e, "BN_ACK_WAIT_S", 60.0)?.max(1.0),
        lag_cap_s: num(e, "LAG_CAP_S", 120.0)?,
        lag_cap_pending: nonneg_int(e, "LAG_CAP_PENDING", 2_000_000)?,
        lag_cap_min_interval_s: num(e, "LAG_CAP_MIN_INTERVAL_S", 30.0)?,
        probe_interval_s: num(e, "PROBE_INTERVAL_S", 2.0)?,
        probe_timeout_s: num(e, "PROBE_TIMEOUT_S", 3.0)?,
        gap_grace_s: num(e, "GAP_GRACE_S", 30.0)?,
        metrics_interval_s: num(e, "METRICS_INTERVAL_S", 10.0)?.max(1.0),
        stop_timeout_s: num(e, "STOP_TIMEOUT_S", 20.0)?,
        ensure_tables: flag(e, "ENSURE_TABLES", true),
        skip: parse_skip(&get("QDB_SKIP", ""))?,
        write_ctrader,
    };
    Ok(cfg)
}

impl Config {
    pub fn names(&self) -> Names {
        Names::new(&self.prefix, &self.suffix)
    }
    /// The row builder for this configuration (QDB_SKIP, WRITE_CTRADER).
    pub fn builder(&self) -> Builder {
        Builder::new(self.names(), self.skip.clone()).with_ctrader(self.write_ctrader)
    }
    pub fn reject_subject(&self) -> String {
        format!("ops.reject.{}", self.stream.to_lowercase())
    }
    /// NATS connection name (shows in the server's connz)
    pub fn client_name(&self) -> &'static str {
        if self.stream == "MD_CTRADER" {
            "dataplane-ct-writer"
        } else {
            "dataplane-bn-writer"
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(kv: &[(&str, &str)]) -> BTreeMap<String, String> {
        kv.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect()
    }

    #[test]
    fn defaults() {
        let c = load(&env(&[])).unwrap();
        assert_eq!(c.stream, "MD_BINANCE");
        assert_eq!(c.durable, "bn_writer");
        assert_eq!(c.deliver, Deliver::New);
        assert!(c.ack_all);
        assert_eq!(c.lag_cap_s, 120.0);
        assert_eq!(c.names().phys[0], "bn_book_ticker");
        assert_eq!(c.reject_subject(), "ops.reject.md_binance");
        assert!(!c.write_ctrader);
        assert_eq!(c.client_name(), "dataplane-bn-writer");
    }

    #[test]
    fn ctrader_instance() {
        // MD_CTRADER without the switch would ack everything unwritten: refused
        assert!(load(&env(&[("BN_STREAM", "MD_CTRADER")])).is_err());
        let c = load(&env(&[("BN_STREAM", "MD_CTRADER"), ("WRITE_CTRADER", "1")])).unwrap();
        assert!(c.write_ctrader);
        assert_eq!(c.durable, "ct_writer");
        assert_eq!(c.reject_subject(), "ops.reject.md_ctrader");
        assert_eq!(c.client_name(), "dataplane-ct-writer");
        let c = load(&env(&[("BN_STREAM", "MD_CTRADER"), ("WRITE_CTRADER", "1"), ("BN_DURABLE", "x"),
                            ("TABLE_PREFIX", "zz_"), ("TABLE_SUFFIX", "_v2")])).unwrap();
        assert_eq!(c.durable, "x");
        // ct_* get the prefix only, like dp_*
        assert_eq!(c.names().phys[crate::rows::CT_DEPTH], "zz_ct_depth");
        assert_eq!(c.names().phys[crate::rows::CT_SPOT], "zz_ct_spot");
        assert_eq!(c.names().phys[0], "zz_bn_book_ticker_v2");
        // the switch alone keeps MD_BINANCE / bn_writer
        let c = load(&env(&[("WRITE_CTRADER", "yes")])).unwrap();
        assert!(c.write_ctrader && c.stream == "MD_BINANCE" && c.durable == "bn_writer");
        assert!(!load(&env(&[("WRITE_CTRADER", "0")])).unwrap().write_ctrader);
    }

    #[test]
    fn names_and_overrides() {
        let c = load(&env(&[("TABLE_PREFIX", "zz_"), ("TABLE_SUFFIX", "_v2"), ("BN_DELIVER_POLICY", "ALL"),
                            ("QUESTDB_HTTP", "http://h:1/"), ("LAG_CAP_S", "0")])).unwrap();
        assert_eq!(c.names().phys[0], "zz_bn_book_ticker_v2");
        assert_eq!(c.names().phys[6], "zz_dp_gap");
        assert_eq!(c.deliver, Deliver::All);
        assert_eq!(c.questdb_http, "http://h:1");
        assert_eq!(c.lag_cap_s, 0.0);
    }

    #[test]
    fn bad_values_fail() {
        assert!(load(&env(&[("QDB_LINGER_MS", "-1")])).is_err());
        assert!(load(&env(&[("QDB_BATCH_ROWS", "0")])).is_err());
        assert!(load(&env(&[("BN_DELIVER_POLICY", "x")])).is_err());
        assert!(load(&env(&[("BN_MAX_BATCH_MSGS", "150000")])).is_err());
        assert!(load(&env(&[("QDB_SKIP", "BTCUSDT:nope")])).is_err());
    }

    #[test]
    fn skip_parsing_matches_python() {
        let s = parse_skip(" btcusdt:bn_agg_trade, ETHUSDT:bn_depth_update ,").unwrap();
        assert_eq!(s.len(), 1);
        assert!(s.contains(&("BTCUSDT".to_string(), 1)));
        assert!(parse_skip(":bn_agg_trade").is_err());
        assert!(parse_skip("X:dp_gap").is_err());
        // Python accepts the cTrader tables; they never match a row, so nothing is kept
        assert!(parse_skip("X:ct_depth, Y:ct_spot").unwrap().is_empty());
    }
}

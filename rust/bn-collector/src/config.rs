//! Environment configuration: the same variables and defaults as binance_collector/config.py.
//! Only SINK=bus is supported (the direct QuestDB sink is not ported).

#[derive(Clone, Debug, PartialEq)]
pub struct Config {
    pub symbols: Vec<String>,
    pub questdb_http: String,
    pub book_levels: usize,
    /// BOOK_LEVELS_STORED: 5 (default) = only bn_book_l5 / bn_depth_snapshot, exactly as before;
    /// 6..20 additionally publishes binance.book_l20 (table bn_book_l20) with the top N levels.
    pub book_levels_stored: usize,
    /// BN_TRADING_SESSION: subscribe to the per-host `tradingSession` stream (enable on ONE instance).
    pub trading_session: bool,
    pub snapshot_interval_s: f64,
    pub stall_s: f64,
    pub fatal_after_s: f64,
    pub max_conn_age_s: f64,
    pub public_url: String,
    pub market_url: String,
    pub rest_url: String,
    pub sink: String,
    pub nats_url: String,
    pub bus_buffer_msgs: usize,
    pub bus_buffer_mb: usize,
    pub bus_inflight_batches: usize,
    pub bus_batch: usize,
    pub ops_buffer_msgs: usize,
    pub ops_buffer_mb: usize,
    pub stats_interval_s: f64,
    pub drop_event_s: f64,
    pub bus_linger_ms: f64,
}

impl Config {
    pub fn src(&self) -> String {
        format!("binance-collector@{}", self.symbols.join(","))
    }
}

fn parse_int(name: &str, v: &str) -> Result<i64, String> {
    v.trim().replace('_', "").parse::<i64>().map_err(|_| format!("{} must be an integer, got {:?}", name, v))
}

fn parse_float(name: &str, v: &str) -> Result<f64, String> {
    v.trim().parse::<f64>().map_err(|_| format!("{} must be a number, got {:?}", name, v))
}

/// Python config._pos: a positive number.
fn pos_float(name: &str, v: Option<String>, default: f64) -> Result<f64, String> {
    let x = match v {
        None => default,
        Some(s) => s.trim().parse::<f64>().map_err(|_| format!("{} must be a positive float, got {:?}", name, s))?,
    };
    if x <= 0.0 || x.is_nan() {
        return Err(format!("{} must be > 0, got {}", name, crate::pyjson::repr(x)));
    }
    Ok(x)
}

/// A 0/1 switch: 1/true/yes/on or 0/false/no/off (case-insensitive); unset or empty = default.
fn switch(name: &str, v: Option<String>, default: bool) -> Result<bool, String> {
    let Some(s) = v else { return Ok(default) };
    match s.trim().to_lowercase().as_str() {
        "" => Ok(default),
        "1" | "true" | "yes" | "on" => Ok(true),
        "0" | "false" | "no" | "off" => Ok(false),
        _ => Err(format!("{} must be 0 or 1, got {:?}", name, s)),
    }
}

pub const MAX_LEVELS_STORED: usize = 20;

fn pos_int(name: &str, v: Option<String>, default: i64) -> Result<i64, String> {
    let x = match v {
        None => default,
        Some(s) => s.trim().parse::<i64>().map_err(|_| format!("{} must be a positive int, got {:?}", name, s))?,
    };
    if x <= 0 {
        return Err(format!("{} must be > 0, got {}", name, x));
    }
    Ok(x)
}

/// Load from an environment lookup (std::env::var in production, a map in tests).
pub fn load(env: &dyn Fn(&str) -> Option<String>) -> Result<Config, String> {
    let syms: Vec<String> = env("BINANCE_SYMBOLS")
        .unwrap_or_else(|| "XAUUSDT".into())
        .split(',')
        .map(|s| s.trim().to_uppercase())
        .filter(|s| !s.is_empty())
        .collect();
    let symbols = if syms.is_empty() { vec!["XAUUSDT".to_string()] } else { syms };
    let levels = parse_int("BOOK_LEVELS", &env("BOOK_LEVELS").unwrap_or_else(|| "5".into()))?;
    if !(1..=5).contains(&levels) {
        return Err("BOOK_LEVELS must be 1..5 (bn_book_l5 has 5 fixed levels)".into());
    }
    // separate from BOOK_LEVELS (the bn_book_l5 depth, unchanged): above 5 adds bn_book_l20
    let stored = parse_int("BOOK_LEVELS_STORED", &env("BOOK_LEVELS_STORED").unwrap_or_else(|| "5".into()))?;
    if !(5..=MAX_LEVELS_STORED as i64).contains(&stored) {
        return Err(format!(
            "BOOK_LEVELS_STORED must be 5..{} (5 = top 5 only, as before; 6..{} adds bn_book_l20), got {}",
            MAX_LEVELS_STORED, MAX_LEVELS_STORED, stored
        ));
    }
    let trading_session = switch("BN_TRADING_SESSION", env("BN_TRADING_SESSION"), false)?;
    let sink_raw = env("SINK").unwrap_or_else(|| "questdb".into());
    let mut sink = sink_raw.trim().to_lowercase();
    if sink.is_empty() {
        sink = "questdb".into();
    }
    if !["questdb", "both", "bus"].contains(&sink.as_str()) {
        return Err(format!("SINK must be one of questdb|both|bus, got {:?}", sink));
    }
    if sink != "bus" {
        return Err(format!(
            "bn-collector only supports SINK=bus (got SINK={}); the direct QuestDB sink exists only in the Python collector (python -m binance_collector)",
            sink
        ));
    }
    // validated as in Python although only the direct QuestDB sink uses them
    pos_float("FLUSH_INTERVAL_S", env("FLUSH_INTERVAL_S"), 1.0)?;
    pos_int("FLUSH_ROWS", env("FLUSH_ROWS"), 5000)?;
    let inflight = pos_int("BUS_INFLIGHT_BATCHES", env("BUS_INFLIGHT_BATCHES"), 4)?;
    let snapshot_interval_s = parse_float("SNAPSHOT_INTERVAL_S", &env("SNAPSHOT_INTERVAL_S").unwrap_or_else(|| "900".into()))?;
    let bus_buffer_msgs = parse_int("BUS_BUFFER_MSGS", &env("BUS_BUFFER_MSGS").unwrap_or_else(|| "300000".into()))?;
    let bus_buffer_mb = parse_int("BUS_BUFFER_MB", &env("BUS_BUFFER_MB").unwrap_or_else(|| "160".into()))?;
    let qdb = env("QUESTDB_HTTP").unwrap_or_else(|| "http://127.0.0.1:9000".into());
    Ok(Config {
        symbols,
        questdb_http: qdb.trim_end_matches('/').to_string(),
        book_levels: levels as usize,
        book_levels_stored: stored as usize,
        trading_session,
        snapshot_interval_s,
        stall_s: 60.0,
        fatal_after_s: 600.0,
        max_conn_age_s: 23.0 * 3600.0,
        // Rust-only overrides (tests, replay benchmarks); production uses the defaults
        public_url: env("BN_PUBLIC_URL").unwrap_or_else(|| "wss://fstream.binance.com/public/stream".into()),
        market_url: env("BN_MARKET_URL").unwrap_or_else(|| "wss://fstream.binance.com/market/stream".into()),
        rest_url: env("BN_REST_URL").unwrap_or_else(|| "https://fapi.binance.com".into()).trim_end_matches('/').to_string(),
        sink,
        nats_url: env("NATS_URL").unwrap_or_else(|| "nats://127.0.0.1:4222".into()),
        bus_buffer_msgs: bus_buffer_msgs.max(1) as usize,
        bus_buffer_mb: bus_buffer_mb.max(1) as usize,
        bus_inflight_batches: inflight as usize,
        bus_batch: pos_int("BUS_BATCH", env("BUS_BATCH"), 1000)? as usize,
        ops_buffer_msgs: 20_000,
        ops_buffer_mb: 16,
        stats_interval_s: pos_float("STATS_INTERVAL_S", env("STATS_INTERVAL_S"), 60.0)?,
        drop_event_s: pos_float("BUS_DROP_EVENT_S", env("BUS_DROP_EVENT_S"), 10.0)?,
        bus_linger_ms: parse_float("BUS_LINGER_MS", &env("BUS_LINGER_MS").unwrap_or_else(|| "5".into()))?.clamp(0.0, 1000.0),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn env(pairs: &[(&str, &str)]) -> impl Fn(&str) -> Option<String> {
        let m: HashMap<String, String> = pairs.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
        move |k: &str| m.get(k).cloned()
    }

    #[test]
    fn defaults_with_bus() {
        let c = load(&env(&[("SINK", "bus")])).unwrap();
        assert_eq!(c.symbols, vec!["XAUUSDT"]);
        assert_eq!(c.book_levels, 5);
        assert_eq!(c.snapshot_interval_s, 900.0);
        assert_eq!(c.nats_url, "nats://127.0.0.1:4222");
        assert_eq!((c.bus_buffer_msgs, c.bus_buffer_mb, c.bus_inflight_batches), (300_000, 160, 4));
        assert_eq!(c.src(), "binance-collector@XAUUSDT");
        assert_eq!((c.book_levels_stored, c.trading_session), (5, false));
    }

    #[test]
    fn levels_stored_and_trading_session_switch() {
        let c = load(&env(&[("SINK", "bus"), ("BOOK_LEVELS_STORED", "20"), ("BN_TRADING_SESSION", "1")])).unwrap();
        assert_eq!((c.book_levels_stored, c.trading_session, c.book_levels), (20, true, 5));
        let c = load(&env(&[("SINK", "bus"), ("BOOK_LEVELS_STORED", " 10 "), ("BN_TRADING_SESSION", "")])).unwrap();
        assert_eq!((c.book_levels_stored, c.trading_session), (10, false));
        for v in ["0", "false", "OFF", "no"] {
            assert!(!load(&env(&[("SINK", "bus"), ("BN_TRADING_SESSION", v)])).unwrap().trading_session);
        }
        for v in ["true", "On", "YES"] {
            assert!(load(&env(&[("SINK", "bus"), ("BN_TRADING_SESSION", v)])).unwrap().trading_session);
        }
        assert!(load(&env(&[("SINK", "bus"), ("BN_TRADING_SESSION", "2")])).unwrap_err().contains("BN_TRADING_SESSION"));
        assert!(load(&env(&[("SINK", "bus"), ("BOOK_LEVELS_STORED", "21")])).unwrap_err().contains("5..20"));
        assert!(load(&env(&[("SINK", "bus"), ("BOOK_LEVELS_STORED", "4")])).unwrap_err().contains("5..20"));
        assert!(load(&env(&[("SINK", "bus"), ("BOOK_LEVELS_STORED", "x")])).is_err());
    }

    #[test]
    fn unit_env_file() {
        let c = load(&env(&[("BINANCE_SYMBOLS", " solusdt, btcusdt ,"), ("SINK", " BUS "), ("QUESTDB_HTTP", "http://127.0.0.1:9000/"), ("BOOK_LEVELS", "3")])).unwrap();
        assert_eq!(c.symbols, vec!["SOLUSDT", "BTCUSDT"]);
        assert_eq!(c.src(), "binance-collector@SOLUSDT,BTCUSDT");
        assert_eq!(c.questdb_http, "http://127.0.0.1:9000");
        assert_eq!(c.book_levels, 3);
    }

    #[test]
    fn refuses_other_sinks_and_bad_values() {
        assert!(load(&env(&[])).unwrap_err().contains("only supports SINK=bus"));
        assert!(load(&env(&[("SINK", "questdb")])).unwrap_err().contains("only supports SINK=bus"));
        assert!(load(&env(&[("SINK", "both")])).unwrap_err().contains("only supports SINK=bus"));
        assert!(load(&env(&[("SINK", "kafka")])).unwrap_err().contains("questdb|both|bus"));
        assert!(load(&env(&[("SINK", "bus"), ("BOOK_LEVELS", "6")])).unwrap_err().contains("1..5"));
        assert!(load(&env(&[("SINK", "bus"), ("BUS_INFLIGHT_BATCHES", "0")])).unwrap_err().contains("> 0"));
        assert!(load(&env(&[("SINK", "bus"), ("FLUSH_ROWS", "x")])).is_err());
    }
}

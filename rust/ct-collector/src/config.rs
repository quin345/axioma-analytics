//! config.py: the same environment variables, defaults, validation order and messages.
//! Only SINK=bus is implemented (Event Hub is not ported): eventhub / both are valid Python values but
//! make this binary exit with EX_CONFIG (78) and a clear message, see main.rs.

use std::path::PathBuf;

use crate::token::{self, AccessToken, Env};

pub const SINKS: [&str; 3] = ["eventhub", "both", "bus"];

#[derive(Debug)]
pub struct Config {
    pub ctrader_client_id: String,
    pub ctrader_client_secret: String,
    /// the token this process uses (never logged; token.rs)
    pub token: AccessToken,
    pub ctid_trader_account_id: i64,
    pub symbols: Vec<String>,
    pub broker: String,
    /// "live" or "demo"
    pub ctrader_host: String,
    /// 0 disables the depth stall check
    pub stall_seconds: i64,
    pub sink: String,
    pub nats_url: String,
    pub bus_buffer_msgs: usize,
    pub bus_buffer_mb: usize,
    /// a bus outage longer than this is fatal (0 = never; it buffers)
    pub bus_fatal_seconds: i64,
    /// the account store file TokenWatch re-reads (None with TOKEN_SOURCE=env)
    pub token_store_path: Option<PathBuf>,
    // ---- Rust only ----
    /// Publisher ack window = this x bus_batch (Python's Publisher reads the same env, default 4)
    pub bus_inflight_batches: usize,
    pub bus_batch: usize,
    pub bus_linger_ms: f64,
    /// period of the "bus stats" log line (Python: 60 s)
    pub stats_interval_s: f64,
    /// override of the cTrader endpoint for tests: tcp://HOST:PORT (plain TCP) or tls://HOST:PORT
    pub ctrader_endpoint: Option<String>,
}

impl Config {
    /// <broker>-<account>-<SYMBOLS>, the systemd instance name.
    pub fn instance(&self) -> String {
        format!("{}-{}-{}", self.broker, self.ctid_trader_account_id, self.symbols.join("+"))
    }

    /// The bus producer id of the depth publisher (the spot publisher appends "/spot").
    pub fn src(&self) -> String {
        format!("ctrader-collector@{}", self.instance())
    }

    pub fn uses_eventhub(&self) -> bool {
        self.sink == "eventhub" || self.sink == "both"
    }

    /// (host, port) of the Open API proxy.
    pub fn host(&self) -> &'static str {
        if self.ctrader_host == "live" {
            "live.ctraderapi.com"
        } else {
            "demo.ctraderapi.com"
        }
    }
}

pub const PORT: u16 = 5035;

fn get(env: Env, k: &str) -> String {
    env(k).map(|v| v.trim().to_string()).unwrap_or_default()
}

fn require(env: Env, name: &str) -> Result<String, String> {
    let v = get(env, name);
    if v.is_empty() {
        return Err(format!("Missing required environment variable: {}", name));
    }
    Ok(v)
}

/// Python int(): optional sign, digits, single underscores between digits.
pub fn py_int(s: &str) -> Option<i64> {
    let t = s.trim();
    let body = t.strip_prefix(['+', '-']).unwrap_or(t);
    if body.is_empty() || body.starts_with('_') || body.ends_with('_') || body.contains("__") {
        return None;
    }
    if !body.chars().all(|c| c.is_ascii_digit() || c == '_') {
        return None;
    }
    t.replace('_', "").parse::<i64>().ok()
}

fn int_min(env: Env, name: &str, default: i64, minimum: i64) -> Result<i64, String> {
    let raw = get(env, name);
    let v = if raw.is_empty() {
        default
    } else {
        py_int(&raw).ok_or_else(|| format!("{} must be an integer, got {}", name, token::py_repr_str(&raw)))?
    };
    if v < minimum {
        return Err(format!("{} must be >= {}", name, minimum));
    }
    Ok(v)
}

fn pos_f64(env: Env, name: &str, default: f64) -> Result<f64, String> {
    let raw = get(env, name);
    if raw.is_empty() {
        return Ok(default);
    }
    match raw.parse::<f64>() {
        Ok(x) if x.is_finite() && x >= 0.0 => Ok(x),
        _ => Err(format!("{} must be a non-negative number, got {}", name, token::py_repr_str(&raw))),
    }
}

/// load_config(): `now` = wall clock (epoch s) for the token expiry log line.
pub fn load(env: Env, now: f64) -> Result<Config, String> {
    let host = require(env, "CTRADER_HOST")?.to_lowercase();
    if host != "live" && host != "demo" {
        return Err("CTRADER_HOST must be 'live' or 'demo'".into());
    }
    let symbols: Vec<String> = require(env, "symbols")?.split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect();
    let acc_raw = require(env, "ctidTraderAccountId")?;
    let account = py_int(&acc_raw).ok_or_else(|| format!("invalid literal for int() with base 10: {}", token::py_repr_str(&acc_raw)))?;
    // the account store file when it exists, else the env access_token; read at every start
    let tok = token::load_access_token(account, &host, env, now, token::STARTUP_LOCK_WAIT_S)?;
    let store = if token::token_mode(env)? == "env" { None } else { Some(token::store_path(&token::token_dir(env)?, account)) };

    let stall_raw = get(env, "stall_seconds");
    let stall_seconds = if stall_raw.is_empty() {
        300
    } else {
        py_int(&stall_raw).ok_or_else(|| format!("invalid literal for int() with base 10: {}", token::py_repr_str(&stall_raw)))?
    };
    if stall_seconds < 0 {
        return Err("stall_seconds must be >= 0".into());
    }

    let mut sink = get(env, "SINK").to_lowercase();
    if sink.is_empty() {
        sink = "eventhub".into();
    }
    if !SINKS.contains(&sink.as_str()) {
        return Err(format!("SINK must be one of {}, got {}", SINKS.join(", "), token::py_repr_str(&sink)));
    }
    // SINK=bus does not talk to Event Hub, so its settings are optional there
    if sink != "bus" {
        require(env, "eventhub_namespace")?;
        require(env, "eventhub_endpoint")?;
    }
    let ctrader_client_id = require(env, "ctrader_client_id")?;
    let ctrader_client_secret = require(env, "ctrader_client_secret")?;
    let broker = require(env, "broker")?;
    let nats_url = {
        let v = get(env, "NATS_URL");
        if v.is_empty() { "nats://127.0.0.1:4222".to_string() } else { v }
    };
    let bus_buffer_msgs = int_min(env, "BUS_BUFFER_MSGS", 100_000, 1)? as usize;
    let bus_buffer_mb = int_min(env, "BUS_BUFFER_MB", 48, 1)? as usize;
    let bus_fatal_seconds = int_min(env, "BUS_FATAL_SECONDS", 0, 0)?;

    let bus_inflight_batches = int_min(env, "BUS_INFLIGHT_BATCHES", 4, 1)? as usize;
    let bus_batch = int_min(env, "BUS_BATCH", 1000, 1)? as usize;
    let bus_linger_ms = pos_f64(env, "BUS_LINGER_MS", 0.0)?;
    let stats_interval_s = pos_f64(env, "STATS_INTERVAL_S", 60.0)?.max(0.01);
    let ep = get(env, "CTRADER_ENDPOINT");
    let ctrader_endpoint = if ep.is_empty() { None } else { Some(ep) };

    Ok(Config {
        ctrader_client_id,
        ctrader_client_secret,
        token: tok,
        ctid_trader_account_id: account,
        symbols,
        broker,
        ctrader_host: host,
        stall_seconds,
        sink,
        nats_url,
        bus_buffer_msgs,
        bus_buffer_mb,
        bus_fatal_seconds,
        token_store_path: store,
        bus_inflight_batches,
        bus_batch,
        bus_linger_ms,
        stats_interval_s,
        ctrader_endpoint,
    })
}

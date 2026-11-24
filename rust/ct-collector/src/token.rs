//! token_source.py: where the access token comes from, and when the process must restart to change it.
//!
//! - The per-account store <TOKEN_DIR>/accounts/<ctidTraderAccountId>.json when that file exists (TOKEN_DIR,
//!   else AXIOMA_TOKEN_DIR, else /etc/axioma/tokens). Only READ: under a shared flock on <id>.json.lock when
//!   that lock file exists (opened read-only, O_NOFOLLOW, never created). Never written, never refreshed,
//!   the refresh token is never used.
//! - The env access_token only when no store file exists (or TOKEN_SOURCE=env forces it). A store file that
//!   exists but is unreadable, malformed or names another account is an error, never a silent fallback.
//!
//! Token values are never logged: only fingerprint() (sha256, first 16 hex). Messages are the Python ones.

use std::fs::File;
use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::log;

pub const DEFAULT_TOKEN_DIR: &str = "/etc/axioma/tokens";
pub const ACCOUNTS_SUBDIR: &str = "accounts";
/// cTrader error codes that mean "this access token is not (or no longer) valid"
pub const TOKEN_ERROR_CODES: [&str; 2] = ["CH_ACCESS_TOKEN_INVALID", "OA_AUTH_TOKEN_EXPIRED"];
/// how often TokenWatch re-reads the store
pub const CHECK_SECONDS: f64 = 600.0;
/// restart onto a refreshed store token when the one in use has less than this left
pub const EXPIRY_MARGIN_S: f64 = 3600.0;
/// at start, wait this long for a refresh in progress (lock held) to finish
pub const STARTUP_LOCK_WAIT_S: f64 = 30.0;
pub const LOCK_RETRY_S: f64 = 0.25;
pub const REFRESH_HINT: &str = "refresh the account: as user axioma in the repo root run \
'venv/bin/python -m token_refresh --accounts --force', or reconnect it on the admin page";

pub fn fingerprint(token: &str) -> String {
    let d = Sha256::digest(token.as_bytes());
    d.iter().take(8).map(|b| format!("{:02x}", b)).collect()
}

/// token_source.iso: "%Y-%m-%d %H:%M:%S UTC" or "unknown".
pub fn iso(epoch: Option<f64>) -> String {
    match epoch {
        None => "unknown".into(),
        Some(e) => crate::pynum::Utc::from_timestamp(e).map(|u| u.seconds_utc()).unwrap_or_else(|_| "unknown".into()),
    }
}

/// Python float(x) for a JSON value (None when Python raises TypeError/ValueError).
fn py_float(v: Option<&Value>) -> Option<f64> {
    match v? {
        Value::Number(n) => n.as_f64(),
        Value::Bool(b) => Some(if *b { 1.0 } else { 0.0 }),
        Value::String(s) => py_float_str(s),
        _ => None,
    }
}

fn py_float_str(s: &str) -> Option<f64> {
    let t = s.trim();
    if t.is_empty() || t.starts_with('_') || t.ends_with('_') || t.contains("__") {
        return None;
    }
    t.replace('_', "").parse::<f64>().ok()
}

/// _expiry: float(obtained) + float(expires_in), or None.
fn expiry(obtained: Option<f64>, expires_in: Option<f64>) -> Option<f64> {
    Some(obtained? + expires_in?)
}

const SQ: char = '\u{27}';
const DQ: char = '\u{22}';
const BS: char = '\u{5c}';

/// Python repr() of a JSON value, for messages.
fn py_repr(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "None".into(),
        Some(Value::Bool(b)) => (if *b { "True" } else { "False" }).into(),
        Some(Value::Number(n)) => match n.as_i64().map(|i| i.to_string()).or_else(|| n.as_u64().map(|u| u.to_string())) {
            Some(s) => s,
            None => crate::pyjson::repr(n.as_f64().unwrap_or(f64::NAN)),
        },
        Some(Value::String(s)) => py_repr_str(s),
        Some(other) => other.to_string(),
    }
}

/// Python repr() of a str (quote choice and the common escapes).
pub fn py_repr_str(s: &str) -> String {
    let q = if s.contains(SQ) && !s.contains(DQ) { DQ } else { SQ };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(q);
    for c in s.chars() {
        if c == BS {
            out.push(BS);
            out.push(BS);
        } else if c == q {
            out.push(BS);
            out.push(c);
        } else if c == '\n' {
            out.push_str("\\n");
        } else if c == '\r' {
            out.push_str("\\r");
        } else if c == '\t' {
            out.push_str("\\t");
        } else if (c as u32) < 0x20 || c as u32 == 0x7f {
            out.push_str(&format!("\\x{:02x}", c as u32));
        } else {
            out.push(c);
        }
    }
    out.push(q);
    out
}

/// str(x) == str(int(account)) for the store's account_id (an int or a digit string matches).
fn account_matches(v: Option<&Value>, account: i64) -> bool {
    match v {
        Some(Value::String(s)) => *s == account.to_string(),
        Some(Value::Number(n)) => !n.is_f64() && n.as_i64() == Some(account),
        _ => false,
    }
}

#[derive(Clone)]
pub struct AccessToken {
    value: String,
    /// "store" or "env"
    pub source: &'static str,
    pub fingerprint: String,
    pub expires_at: Option<f64>,
    /// the store file (source "store")
    pub path: Option<PathBuf>,
}

impl AccessToken {
    pub fn value(&self) -> &str {
        &self.value
    }
}

/// Never shows the value.
impl std::fmt::Debug for AccessToken {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AccessToken")
            .field("source", &self.source)
            .field("fingerprint", &self.fingerprint)
            .field("expires_at", &self.expires_at)
            .finish()
    }
}

pub type Env<'a> = &'a dyn Fn(&str) -> Option<String>;

fn env_trim(env: Env, k: &str) -> String {
    env(k).map(|v| v.trim().to_string()).unwrap_or_default()
}

pub fn token_dir(env: Env) -> Result<String, String> {
    let mut d = env_trim(env, "TOKEN_DIR");
    if d.is_empty() {
        d = env_trim(env, "AXIOMA_TOKEN_DIR");
    }
    if d.is_empty() {
        d = DEFAULT_TOKEN_DIR.into();
    }
    if !d.starts_with('/') {
        return Err(format!("TOKEN_DIR must be an absolute path, got {}", py_repr_str(&d)));
    }
    Ok(d)
}

pub fn token_mode(env: Env) -> Result<String, String> {
    let mut m = env_trim(env, "TOKEN_SOURCE").to_lowercase();
    if m.is_empty() {
        m = "auto".into();
    }
    if m != "auto" && m != "env" {
        return Err(format!("TOKEN_SOURCE must be one of auto, env, got {}", py_repr_str(&m)));
    }
    Ok(m)
}

/// <dir>/accounts/<account>.json, normalised like pathlib (no doubled or trailing slashes).
pub fn store_path(dir: &str, account: i64) -> PathBuf {
    let base: PathBuf = Path::new(dir).components().collect();
    base.join(ACCOUNTS_SUBDIR).join(format!("{}.json", account))
}

#[derive(Debug)]
pub enum ReadErr {
    /// no store file
    NotFound,
    /// a writer holds the lock (refresh in progress)
    Busy,
    /// anything else; the message never holds a token value
    Invalid(String),
}

fn exc_name(e: &std::io::Error) -> &'static str {
    match e.kind() {
        std::io::ErrorKind::PermissionDenied => "PermissionError",
        std::io::ErrorKind::NotFound => "FileNotFoundError",
        std::io::ErrorKind::IsADirectory => "IsADirectoryError",
        _ => "OSError",
    }
}

/// A file holding a shared flock on lock_path, or None when there is no lock file to take.
/// Err(Busy) if a writer still holds it after wait_s. Opened read-only, never created.
fn shared_lock(lock_path: &Path, wait_s: f64) -> Result<Option<File>, ReadErr> {
    let f = match std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW).open(lock_path) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(e) => {
            log::warn(&format!("token store lock {} not usable ({}); reading without it", lock_path.display(), exc_name(&e)), &[]);
            return Ok(None);
        }
    };
    let deadline = Instant::now() + Duration::from_secs_f64(wait_s.max(0.0));
    loop {
        match f.try_lock_shared() {
            Ok(()) => return Ok(Some(f)),
            Err(std::fs::TryLockError::WouldBlock) => {
                if Instant::now() >= deadline {
                    return Err(ReadErr::Busy);
                }
                std::thread::sleep(Duration::from_secs_f64(LOCK_RETRY_S));
            }
            Err(std::fs::TryLockError::Error(e)) => {
                log::warn(&format!("token store lock {} not usable ({}); reading without it", lock_path.display(), exc_name(&e)), &[]);
                return Ok(None);
            }
        }
    }
}

/// The validated store record.
pub fn read_store(path: &Path, account: i64, wait_s: f64) -> Result<serde_json::Map<String, Value>, ReadErr> {
    if !path.exists() {
        return Err(ReadErr::NotFound);
    }
    let lock = shared_lock(&PathBuf::from(format!("{}.lock", path.display())), wait_s)?;
    let r = File::open(path).and_then(|mut f| {
        let mut v = Vec::new();
        f.read_to_end(&mut v).map(|_| v)
    });
    if let Some(l) = lock {
        let _ = l.unlock();
    }
    let raw = match r {
        Ok(v) => v,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Err(ReadErr::NotFound),
        Err(e) => return Err(ReadErr::Invalid(format!("account store {} unreadable ({})", path.display(), exc_name(&e)))),
    };
    let p = path.display();
    let rec: Value = std::str::from_utf8(&raw)
        .ok()
        .and_then(|s| serde_json::from_str(s).ok())
        .ok_or_else(|| ReadErr::Invalid(format!("account store {} is not valid JSON", p)))?;
    let Value::Object(rec) = rec else {
        return Err(ReadErr::Invalid(format!("account store {} is not a JSON object", p)));
    };
    let has_token = matches!(rec.get("accessToken"), Some(Value::String(s)) if !s.trim().is_empty());
    if !has_token {
        return Err(ReadErr::Invalid(format!("account store {} has no accessToken", p)));
    }
    if !account_matches(rec.get("account_id"), account) {
        return Err(ReadErr::Invalid(format!(
            "account store {} names account {}, expected ctidTraderAccountId {}",
            p,
            py_repr(rec.get("account_id")),
            account
        )));
    }
    Ok(rec)
}

fn from_record(rec: &serde_json::Map<String, Value>, path: &Path) -> AccessToken {
    let value = rec.get("accessToken").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
    AccessToken {
        fingerprint: fingerprint(&value),
        value,
        source: "store",
        expires_at: expiry(py_float(rec.get("obtained_at_epoch")), py_float(rec.get("expiresIn"))),
        path: Some(path.to_path_buf()),
    }
}

fn from_env(env: Env) -> Result<AccessToken, String> {
    let value = env_trim(env, "access_token");
    if value.is_empty() {
        return Err("Missing required environment variable: access_token".into());
    }
    let ob = env_trim(env, "obtained_at_epoch");
    let ei = env_trim(env, "access_token_expires_in");
    let f = |s: &str| if s.is_empty() { None } else { py_float_str(s) };
    Ok(AccessToken { fingerprint: fingerprint(&value), value, source: "env", expires_at: expiry(f(&ob), f(&ei)), path: None })
}

/// "30" for 30.0 (Python format spec :g)
fn fmt_g(x: f64) -> String {
    let r = crate::pyjson::repr(x);
    r.strip_suffix(".0").map(|s| s.to_string()).unwrap_or(r)
}

/// The token for this process: the account store when its file exists, else the env access_token.
/// `now` = wall clock (epoch s), used only for the "already expired" log line.
pub fn load_access_token(account: i64, host: &str, env: Env, now: f64, lock_wait_s: f64) -> Result<AccessToken, String> {
    let mode = token_mode(env)?;
    if mode == "env" {
        let tok = from_env(env)?;
        log::warn(
            &format!("access token from env access_token (TOKEN_SOURCE=env) fingerprint {}, expires {}", tok.fingerprint, iso(tok.expires_at)),
            &[],
        );
        return Ok(tok);
    }
    let path = store_path(&token_dir(env)?, account);
    let rec = match read_store(&path, account, lock_wait_s) {
        Ok(r) => r,
        Err(ReadErr::NotFound) => {
            let tok = from_env(env)?;
            log::warn(
                &format!(
                    "no account store file {}: access token from env access_token (fallback) fingerprint {}, expires {}",
                    path.display(),
                    tok.fingerprint,
                    iso(tok.expires_at)
                ),
                &[],
            );
            return Ok(tok);
        }
        Err(ReadErr::Busy) => {
            return Err(format!(
                "account store {} is locked by a writer for more than {} s (refresh in progress?)",
                path.display(),
                fmt_g(lock_wait_s)
            ))
        }
        Err(ReadErr::Invalid(m)) => return Err(m),
    };
    let tok = from_record(&rec, &path);
    if let Some(Value::Bool(is_live)) = rec.get("is_live") {
        if *is_live != (host == "live") {
            let shown = if *is_live { "True" } else { "False" };
            log::warn(&format!("account store {} says is_live={} but CTRADER_HOST={}", path.display(), shown, host), &[]);
        }
    }
    log::info(
        &format!("access token from account store {} fingerprint {}, expires {}", path.display(), tok.fingerprint, iso(tok.expires_at)),
        &[],
    );
    if let Some(e) = tok.expires_at {
        if e <= now {
            log::error(
                &format!("the account store token {} expired at {}, cTrader will reject it: {}", tok.fingerprint, iso(tok.expires_at), REFRESH_HINT),
                &[],
            );
        }
    }
    Ok(tok)
}

/// Periodic (CHECK_SECONDS) look at the store while running; never writes, never blocks on the lock.
pub struct TokenWatch {
    tok: AccessToken,
    account: i64,
    path: PathBuf,
    margin: f64,
    /// fingerprint of a newer store token already logged
    announced: Option<String>,
    done: bool,
}

impl TokenWatch {
    pub fn new(in_use: AccessToken, account: i64, path: PathBuf) -> Self {
        TokenWatch { tok: in_use, account, path, margin: EXPIRY_MARGIN_S, announced: None, done: false }
    }

    pub fn with_margin(mut self, margin: f64) -> Self {
        self.margin = margin;
        self
    }

    pub fn in_use(&self) -> &AccessToken {
        &self.tok
    }

    /// The store record, or None (missing, busy or invalid; logged).
    fn read(&self) -> Option<serde_json::Map<String, Value>> {
        match read_store(&self.path, self.account, 0.0) {
            Ok(r) => Some(r),
            Err(ReadErr::NotFound) => None,
            Err(ReadErr::Busy) => {
                log::info(&format!("account store {} locked by a writer; checking again later", self.path.display()), &[]);
                None
            }
            Err(ReadErr::Invalid(m)) => {
                log::warn(&format!("account store check: {}", m), &[]);
                None
            }
        }
    }

    /// One check at wall time `now` (epoch s). Some(reason): restart now (flush, exit 0) onto the newer
    /// store token; returned at most once.
    pub fn check(&mut self, now: f64) -> Option<String> {
        if self.done {
            return None;
        }
        let left = self.tok.expires_at.map(|e| e - now);
        let new = self.read().map(|r| from_record(&r, &self.path));
        let new = match new {
            Some(n) if n.fingerprint != self.tok.fingerprint => n,
            _ => {
                if let Some(left) = left.filter(|l| *l <= self.margin) {
                    log::error(
                        &format!(
                            "access token {} ({}) expires in {:.0} min and the account store {} holds no newer token: {}",
                            self.tok.fingerprint,
                            self.tok.source,
                            left / 60.0,
                            self.path.display(),
                            REFRESH_HINT
                        ),
                        &[],
                    );
                }
                return None;
            }
        };
        if self.announced.as_deref() != Some(new.fingerprint.as_str()) {
            self.announced = Some(new.fingerprint.clone());
            log::info(
                &format!(
                    "account store now holds a newer token fingerprint {} (expires {}); in use {} (expires {}): switching at the next restart, or {} min before expiry",
                    new.fingerprint,
                    iso(new.expires_at),
                    self.tok.fingerprint,
                    iso(self.tok.expires_at),
                    (self.margin / 60.0).floor() as i64
                ),
                &[],
            );
        }
        let left = left.filter(|l| *l <= self.margin)?;
        let new_left = new.expires_at.map(|e| e - now);
        if new_left.is_none_or(|nl| nl > self.margin) {
            self.done = true;
            return Some(format!(
                "access token {} expires in {:.0} min; restarting onto the refreshed store token {}",
                self.tok.fingerprint,
                left / 60.0,
                new.fingerprint
            ));
        }
        log::error(
            &format!(
                "access token {} expires in {:.0} min and the store token {} too ({}): {}",
                self.tok.fingerprint,
                left / 60.0,
                new.fingerprint,
                iso(new.expires_at),
                REFRESH_HINT
            ),
            &[],
        );
        None
    }

    /// Log what the restart after a token rejection will use (it cannot fix a stale store itself).
    pub fn explain_rejection(&self) {
        let Some(rec) = self.read() else {
            if self.tok.source == "env" {
                log::error(
                    &format!(
                        "access token {} (env) rejected and no usable account store file {}: connect the account on the admin page",
                        self.tok.fingerprint,
                        self.path.display()
                    ),
                    &[],
                );
            }
            return;
        };
        let new = from_record(&rec, &self.path);
        if new.fingerprint != self.tok.fingerprint {
            log::info(&format!("account store holds a newer token {} (expires {}): the restart will use it", new.fingerprint, iso(new.expires_at)), &[]);
        } else {
            log::error(
                &format!(
                    "the account store still holds the rejected token {} (expires {}): the store is stale and systemd retries every 10 s until it is refreshed; {}",
                    new.fingerprint,
                    iso(new.expires_at),
                    REFRESH_HINT
                ),
                &[],
            );
        }
    }
}

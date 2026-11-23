//! Structured logging (copied from rust/bn-collector): one JSON object per line on stdout (journald), the
//! shape of binance_collector/log.py: {"t": <unix s, 3 decimals>, "level": ..., "msg": ..., ...}. The Python
//! cTrader collector logs plain text (logging.basicConfig); its messages are kept word for word in "msg".
//! Python uses json.dumps defaults, so the separators are ", " and ": ".

use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::pyjson::{write_i64, write_repr, write_str};

pub enum V<'a> {
    S(&'a str),
    Str(String),
    I(i64),
    F(f64),
    B(bool),
    Null,
    List(Vec<String>),
}

pub fn now_us() -> i64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_micros() as i64).unwrap_or(0)
}

fn write_val(out: &mut Vec<u8>, v: &V) {
    match v {
        V::S(s) => write_str(out, s),
        V::Str(s) => write_str(out, s),
        V::I(i) => write_i64(out, *i),
        V::F(f) => {
            // json.dumps default allow_nan=True: NaN / Infinity / -Infinity
            if f.is_nan() {
                out.extend_from_slice(b"NaN")
            } else if f.is_infinite() {
                out.extend_from_slice(if *f > 0.0 { b"Infinity" } else { b"-Infinity" })
            } else {
                write_repr(out, *f)
            }
        }
        V::B(b) => out.extend_from_slice(if *b { b"true" } else { b"false" }),
        V::Null => out.extend_from_slice(b"null"),
        V::List(items) => {
            out.push(b'[');
            for (i, s) in items.iter().enumerate() {
                if i > 0 {
                    out.extend_from_slice(b", ");
                }
                write_str(out, s);
            }
            out.push(b']');
        }
    }
}

/// Format one log line (without the newline). `t_ms` = wall clock in ms.
pub fn format_line(t_ms: i64, level: &str, msg: &str, kv: &[(&str, V)]) -> Vec<u8> {
    let mut out = Vec::with_capacity(128 + kv.len() * 24);
    out.extend_from_slice(b"{\"t\": ");
    // round(time.time(), 3): the double nearest to ms / 1000
    write_repr(&mut out, t_ms as f64 / 1000.0);
    out.extend_from_slice(b", \"level\": ");
    write_str(&mut out, level);
    out.extend_from_slice(b", \"msg\": ");
    write_str(&mut out, msg);
    for (k, v) in kv {
        out.extend_from_slice(b", ");
        write_str(&mut out, k);
        out.extend_from_slice(b": ");
        write_val(&mut out, v);
    }
    out.push(b'}');
    out
}

static TO_STDERR: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

/// Send log lines to stderr instead of stdout (bn-replay prints its data on stdout).
pub fn use_stderr() {
    TO_STDERR.store(true, std::sync::atomic::Ordering::Relaxed);
}

pub fn log(level: &str, msg: &str, kv: &[(&str, V)]) {
    let mut line = format_line(now_us().div_euclid(1000), level, msg, kv);
    line.push(b'\n');
    if TO_STDERR.load(std::sync::atomic::Ordering::Relaxed) {
        let _ = std::io::stderr().lock().write_all(&line);
        return;
    }
    let out = std::io::stdout();
    let mut g = out.lock();
    let _ = g.write_all(&line);
    let _ = g.flush();
}

pub fn info(msg: &str, kv: &[(&str, V)]) {
    log("info", msg, kv)
}

pub fn warn(msg: &str, kv: &[(&str, V)]) {
    log("warn", msg, kv)
}

pub fn error(msg: &str, kv: &[(&str, V)]) {
    log("error", msg, kv)
}

pub fn critical(msg: &str, kv: &[(&str, V)]) {
    log("critical", msg, kv)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn python_log_shape() {
        let l = format_line(1795184745700, "info", "sink stats", &[("md_acked", V::I(5)), ("x", V::List(vec!["A".into(), "B".into()])), ("n", V::Null), ("f", V::F(900.0))]);
        assert_eq!(
            String::from_utf8(l).unwrap(),
            r#"{"t": 1795184745.7, "level": "info", "msg": "sink stats", "md_acked": 5, "x": ["A", "B"], "n": null, "f": 900.0}"#
        );
    }
}

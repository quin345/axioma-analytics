//! ct-replay: feed recorded / synthetic cTrader frames through the same Session + Core the live binary
//! uses and print every request it would send, every fatal / token error and every bus message. Used by
//! tools/equivalence.py (Rust vs Python diff). Not needed in production.
//!
//!   ct-replay replay < ops.jsonl > out.jsonl
//!   ct-replay divs < pairs.txt        (one "a b" pair of integers per line -> repr(a / b), Python int semantics)
//!   ct-replay token ACCOUNT HOST NOW  (token.rs load_access_token with the process env -> one JSON line)
//!
//! ops.jsonl lines (first line = config):
//!   {"op":"config","broker":"b","account":1,"symbols":["XAUUSD"],"client_id":"..","client_secret":"..",
//!    "access_token":"..","token_fp":".."}
//!   {"op":"connected"}
//!   {"op":"frame","hex":"<ProtoMessage bytes>","wall_us":N,"mono":F}
//!   {"op":"stall","stall_seconds":N,"mono":F}

use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicI64, AtomicU64, Ordering::Relaxed};
use std::sync::Arc;

use ct_collector::bus::Outbox;
use ct_collector::core::Core;
use ct_collector::pyjson::{repr, write_str};
use ct_collector::pynum::true_div;
use ct_collector::session::{self, Action, Session};
use serde::Deserialize;

#[derive(Deserialize, Default)]
#[serde(default)]
struct Op {
    op: String,
    broker: String,
    account: i64,
    symbols: Vec<String>,
    client_id: String,
    client_secret: String,
    access_token: String,
    token_fp: String,
    hex: String,
    wall_us: Option<i64>,
    mono: Option<f64>,
    stall_seconds: i64,
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{:02x}", x)).collect()
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("hex")).collect()
}

fn line(out: &mut impl Write, pairs: &[(&str, String, bool)]) {
    let mut v = Vec::new();
    v.push(b'{');
    for (i, (k, val, is_str)) in pairs.iter().enumerate() {
        if i > 0 {
            v.push(b',');
        }
        write_str(&mut v, k);
        v.push(b':');
        if *is_str {
            write_str(&mut v, val);
        } else {
            v.extend_from_slice(val.as_bytes());
        }
    }
    v.extend_from_slice(b"}\n");
    out.write_all(&v).unwrap();
}

fn actions(out: &mut impl Write, acts: Vec<Action>) {
    for a in acts {
        match a {
            Action::Send(r) => line(out, &[("kind", "send".into(), true), ("name", r.name.into(), true), ("payload", hex(&r.payload), true)]),
            Action::Fatal(s) => line(out, &[("kind", "fatal".into(), true), ("reason", s, true)]),
            Action::TokenError(s) => line(out, &[("kind", "token_error".into(), true), ("reason", s, true)]),
        }
    }
}

fn drain(out: &mut impl Write, name: &str, ob: &Outbox) {
    for m in ob.take(usize::MAX) {
        line(
            out,
            &[
                ("stream", name.into(), true),
                ("subject", m.subject, true),
                ("msg_id", m.msg_id, true),
                ("pseq", m.pseq.to_string(), false),
                ("data", String::from_utf8(m.data.to_vec()).unwrap(), true),
            ],
        );
    }
}

fn replay() {
    let stdin = std::io::stdin();
    let mut lines = stdin.lock().lines();
    let cfg: Op = serde_json::from_str(&lines.next().expect("config line").unwrap()).expect("config");
    let wall = Arc::new(AtomicI64::new(0));
    let mono = Arc::new(AtomicU64::new(1000f64.to_bits()));
    let src = format!("ctrader-collector@{}-{}-{}", cfg.broker, cfg.account, cfg.symbols.join("+"));
    let ts_pub: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(|| 1);
    let depth = Arc::new(Outbox::new(&src, "depth-run", usize::MAX, usize::MAX, ts_pub.clone()));
    let spot = Arc::new(Outbox::new(&format!("{}/spot", src), "spot-run", usize::MAX, usize::MAX, ts_pub));
    let (w2, m2) = (wall.clone(), mono.clone());
    let mut core = Core::new(&cfg.broker, cfg.account, depth.clone(), spot.clone(), Box::new(move || w2.load(Relaxed)), Box::new(move || f64::from_bits(m2.load(Relaxed))));
    let mut sess = Session::new(cfg.account, &cfg.client_id, &cfg.client_secret, &cfg.access_token, &cfg.token_fp, &cfg.symbols);
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    for l in lines {
        let l = l.unwrap();
        if l.trim().is_empty() {
            continue;
        }
        let op: Op = serde_json::from_str(&l).expect("op");
        if let Some(w) = op.wall_us {
            wall.store(w, Relaxed);
        }
        if let Some(m) = op.mono {
            mono.store(m.to_bits(), Relaxed);
        }
        match op.op.as_str() {
            "connected" => {
                let mut acts = sess.on_connected();
                acts.push(Action::Send(session::Request { name: "ProtoHeartbeatEvent", payload_type: session::HEARTBEAT, payload: Vec::new(), fatal_on_timeout: false }));
                actions(&mut out, acts);
            }
            "frame" => match session::unwrap_message(&unhex(&op.hex)) {
                Ok(m) => {
                    let acts = sess.on_message(m.payload_type, m.payload.as_deref().unwrap_or(&[]), &mut core);
                    actions(&mut out, acts);
                }
                Err(e) => line(&mut out, &[("kind", "disconnect".into(), true), ("reason", e, true)]),
            },
            "stall" => {
                if let Some(r) = core.check_stall(op.stall_seconds) {
                    actions(&mut out, vec![Action::Fatal(r)]);
                }
            }
            other => panic!("unknown op {}", other),
        }
        drain(&mut out, "depth", &depth);
        drain(&mut out, "spot", &spot);
    }
}

fn divs() {
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    for l in stdin.lock().lines() {
        let l = l.unwrap();
        let mut it = l.split_whitespace();
        let a: i128 = it.next().unwrap().parse().unwrap();
        let b: i128 = it.next().unwrap().parse().unwrap();
        writeln!(out, "{}", repr(true_div(a, b))).unwrap();
    }
}

/// load_access_token with the process environment: {"source","fp","expires"} or {"err"} (never the value).
fn token() {
    let a: Vec<String> = std::env::args().collect();
    let account: i64 = a[2].parse().expect("account");
    let now: f64 = a[4].parse().expect("now");
    let env = |k: &str| std::env::var(k).ok();
    let mut out = std::io::stdout();
    match ct_collector::token::load_access_token(account, &a[3], &env, now, 0.3) {
        Ok(t) => {
            let exp = t.expires_at.map(repr).unwrap_or_else(|| "None".into());
            line(&mut out, &[("source", t.source.into(), true), ("fp", t.fingerprint.clone(), true), ("expires", exp, true)]);
        }
        Err(e) => line(&mut out, &[("err", e, true)]),
    }
}

fn main() {
    ct_collector::log::use_stderr();
    match std::env::args().nth(1).as_deref() {
        Some("replay") => replay(),
        Some("divs") => divs(),
        Some("token") => token(),
        _ => {
            eprintln!("usage: ct-replay replay|divs < input");
            std::process::exit(2);
        }
    }
}

//! bn-replay: feed recorded / synthetic collector inputs through the same Core the live binary uses
//! and print every message it would publish. Used by tools/equivalence.py (Rust vs Python diff)
//! and tools/bench (in-process CPU cost). Not needed in production.
//!
//!   bn-replay replay < ops.jsonl > published.jsonl
//!   bn-replay floats < bits.txt          (one f64 bit pattern in hex per line -> Python repr)
//!   bn-replay bench <ops.jsonl> <loops>  (CPU time per message, nothing printed per message)
//!
//! ops.jsonl lines (first line = config):
//!   {"op":"config","symbols":["XAUUSDT"],"levels":5}
//!   {"op":"public"|"market","raw":"...","recv_ns":N,"wall_us":N,"mono":F}
//!   {"op":"snapshot","symbol":"X","body":"<REST body>","recv_us":N,"wall_us":N,"mono":F}
//!   {"op":"disconnect_public"}
//!   {"op":"event","symbol":"X","kind":"connect","detail":"public","wall_us":N,"mono":F}

use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicI64, AtomicU64, Ordering::Relaxed};
use std::sync::Arc;

use bn_collector::bus::Outbox;
use bn_collector::core::Core;
use bn_collector::parse::parse_snapshot;
use bn_collector::pyjson::{write_repr, write_str};
use serde::Deserialize;

#[derive(Deserialize)]
struct Op {
    op: String,
    #[serde(default)]
    symbols: Vec<String>,
    #[serde(default)]
    levels: Option<usize>,
    #[serde(default)]
    raw: String,
    #[serde(default)]
    recv_ns: i64,
    #[serde(default)]
    recv_us: i64,
    #[serde(default)]
    wall_us: Option<i64>,
    #[serde(default)]
    mono: Option<f64>,
    #[serde(default)]
    symbol: String,
    #[serde(default)]
    body: String,
    #[serde(default)]
    kind: String,
    #[serde(default)]
    detail: String,
}

struct Clocks {
    wall: Arc<AtomicI64>,
    mono: Arc<AtomicU64>,
}

fn build(cfg: &Op, max_md: usize) -> (Arc<Core>, Clocks) {
    let wall = Arc::new(AtomicI64::new(0));
    let mono = Arc::new(AtomicU64::new(1000f64.to_bits()));
    let src = format!("binance-collector@{}", cfg.symbols.join(","));
    let ts_pub: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(|| 1);
    let md = Arc::new(Outbox::new(&src, "md-run", max_md, usize::MAX, ts_pub.clone()));
    let ops = Arc::new(Outbox::new(&src, "ops-run", max_md, usize::MAX, ts_pub));
    let (w2, m2) = (wall.clone(), mono.clone());
    let core = Arc::new(Core::new(
        &cfg.symbols,
        cfg.levels.unwrap_or(5),
        md,
        ops,
        Arc::new(move || w2.load(Relaxed)),
        Arc::new(move || f64::from_bits(m2.load(Relaxed))),
        false,
    ));
    (core, Clocks { wall, mono })
}

fn apply(core: &Core, clocks: &Clocks, op: &Op) {
    if let Some(w) = op.wall_us {
        clocks.wall.store(w, Relaxed);
    }
    if let Some(m) = op.mono {
        clocks.mono.store(m.to_bits(), Relaxed);
    }
    match op.op.as_str() {
        "public" => core.handle(true, &op.raw, op.recv_ns),
        "market" => core.handle(false, &op.raw, op.recv_ns),
        "snapshot" => match parse_snapshot(&op.body) {
            Ok(s) => {
                core.apply_snapshot(&op.symbol, &s, op.recv_us);
            }
            Err(e) => core.event(&op.symbol, "error", &format!("snapshot failed: {}", e)),
        },
        "disconnect_public" => core.reset_books(),
        "event" => core.event(&op.symbol, &op.kind, &op.detail),
        other => panic!("unknown op {}", other),
    }
}

fn emit(out: &mut impl Write, stream: &str, ob: &Outbox) {
    for m in ob.take(usize::MAX) {
        let mut line = Vec::with_capacity(m.data.len() + 128);
        line.extend_from_slice(b"{\"stream\":");
        write_str(&mut line, stream);
        line.extend_from_slice(b",\"subject\":");
        write_str(&mut line, &m.subject);
        line.extend_from_slice(b",\"msg_id\":");
        write_str(&mut line, &m.msg_id);
        line.extend_from_slice(format!(",\"pseq\":{},\"data\":", m.pseq).as_bytes());
        write_str(&mut line, std::str::from_utf8(&m.data).unwrap());
        line.extend_from_slice(b"}\n");
        out.write_all(&line).unwrap();
    }
}

fn read_ops(r: impl BufRead) -> Vec<Op> {
    r.lines().map(|l| serde_json::from_str::<Op>(&l.unwrap()).expect("op line")).collect()
}

fn main() {
    bn_collector::log::use_stderr();
    let args: Vec<String> = std::env::args().collect();
    let mode = args.get(1).map(String::as_str).unwrap_or("replay");
    let stdout = std::io::stdout();
    let mut out = std::io::BufWriter::new(stdout.lock());
    match mode {
        "replay" => {
            let ops = read_ops(std::io::stdin().lock());
            let (core, clocks) = build(&ops[0], usize::MAX);
            for op in &ops[1..] {
                apply(&core, &clocks, op);
                emit(&mut out, "md", &core.md);
                emit(&mut out, "ops", &core.ops);
            }
        }
        "floats" => {
            for l in std::io::stdin().lock().lines() {
                let l = l.unwrap();
                let bits = u64::from_str_radix(l.trim(), 16).expect("hex");
                let mut v = Vec::new();
                write_repr(&mut v, f64::from_bits(bits));
                v.push(b'\n');
                out.write_all(&v).unwrap();
            }
        }
        "bench" => {
            let f = std::fs::File::open(&args[2]).expect("ops file");
            let ops = read_ops(std::io::BufReader::new(f));
            let loops: usize = args.get(3).map(|s| s.parse().unwrap()).unwrap_or(10);
            let (core, clocks) = build(&ops[0], usize::MAX);
            let n_msgs = ops.iter().filter(|o| o.op == "public" || o.op == "market").count() * loops;
            let t0 = cpu_time();
            let mut published = 0usize;
            for _ in 0..loops {
                for op in &ops[1..] {
                    apply(&core, &clocks, op);
                }
                published += core.md.take(usize::MAX).len() + core.ops.take(usize::MAX).len();
                core.reset_books();
            }
            let cpu = cpu_time() - t0;
            writeln!(out, "{{\"impl\":\"rust\",\"ws_msgs\":{},\"published\":{},\"cpu_s\":{:.4},\"us_per_msg\":{:.3}}}", n_msgs, published, cpu, cpu * 1e6 / n_msgs as f64).unwrap();
        }
        other => panic!("unknown mode {}", other),
    }
}

fn cpu_time() -> f64 {
    let s = std::fs::read_to_string("/proc/self/stat").unwrap();
    let rest = &s[s.rfind(')').unwrap() + 2..];
    let f: Vec<&str> = rest.split_whitespace().collect();
    let tck = 100.0; // USER_HZ
    (f[11].parse::<f64>().unwrap() + f[12].parse::<f64>().unwrap()) / tck
}

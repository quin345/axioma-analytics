//! Offline tools: the parity dumps (compared with the Python writer by
//! dataplane/tests/test_bn_writer_parity.py), DDL, the hot-path benchmark, a float repr filter
//! and a fake QuestDB for end-to-end benchmarks.

use crate::config::Config;
use crate::envelope::decode;
use crate::gaps::GapReporter;
use crate::rows::{Batch, Builder, Built};
use crate::sink::plan;
use std::io::{BufRead, Read, Write};
use std::time::Instant;

/// One input line = a JSON string holding the raw message bytes.
pub fn read_messages(r: impl BufRead) -> Vec<Vec<u8>> {
    r.lines()
        .map_while(Result::ok)
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str::<String>(&l).expect("each line must be a JSON string").into_bytes())
        .collect()
}

fn now_arg(args: &[String]) -> i128 {
    args.windows(2)
        .find(|w| w[0] == "--now-us")
        .map(|w| w[1].parse().expect("--now-us N"))
        .unwrap_or_else(crate::log::now_us)
}

/// Per message: REJECT / BAD (+ reason) / UNSUPPORTED / ROWS n skipped + its ILP lines.
pub fn dump_text(cfg: &Config, msgs: &[Vec<u8>], now: i128) -> String {
    let b = Builder::new(cfg.names(), cfg.skip.clone());
    let mut out = Vec::new();
    for data in msgs {
        match decode(data, now) {
            Err(r) => writeln!(out, "REJECT\t{}", r.replace('\n', " ")).unwrap(),
            Ok(env) => {
                let mut batch = Batch::default();
                match b.add(&mut batch, &env) {
                    Err(e) => writeln!(out, "BAD\t{}", e).unwrap(),
                    Ok(Built::Unsupported) => writeln!(out, "UNSUPPORTED").unwrap(),
                    Ok(Built::Rows(n, s)) => {
                        writeln!(out, "ROWS\t{}\t{}", n, s).unwrap();
                        for t in &batch.tables {
                            for i in 0..t.lines.len() {
                                out.write_all(t.line(i)).unwrap();
                            }
                        }
                    }
                }
            }
        }
    }
    String::from_utf8(out).unwrap()
}

/// All valid messages as one batch: the ILP request bodies in order, each after "--- table n".
pub fn batch_text(cfg: &Config, msgs: &[Vec<u8>], now: i128) -> String {
    let b = Builder::new(cfg.names(), cfg.skip.clone());
    let mut batch = Batch::default();
    for data in msgs {
        if let Ok(env) = decode(data, now) {
            let _ = b.add(&mut batch, &env);
        }
    }
    let p = plan(&batch, cfg.chunk_rows);
    let mut out = Vec::new();
    for (ti, idx) in &p.chunks {
        let t = &batch.tables[*ti];
        writeln!(out, "--- {} {}", t.name, idx.len()).unwrap();
        for &i in idx {
            out.write_all(t.line(i as usize)).unwrap();
        }
    }
    String::from_utf8(out).unwrap()
}

pub fn dump(cfg: &Config, args: &[String]) -> i32 {
    let msgs = read_messages(std::io::stdin().lock());
    print!("{}", dump_text(cfg, &msgs, now_arg(args)));
    0
}

pub fn batch_dump(cfg: &Config, args: &[String]) -> i32 {
    let msgs = read_messages(std::io::stdin().lock());
    print!("{}", batch_text(cfg, &msgs, now_arg(args)));
    0
}

pub fn ddl(cfg: &Config) -> i32 {
    let s = crate::ddl::statements(&cfg.names());
    println!("{}", serde_json::to_string(&s).unwrap());
    0
}

/// `float-repr`: stdin lines of f64 bit patterns (16 hex digits) -> Python repr per line.
pub fn float_repr() -> i32 {
    let out = std::io::stdout();
    let mut out = out.lock();
    let mut buf = Vec::new();
    for line in std::io::stdin().lock().lines().map_while(Result::ok) {
        let bits = u64::from_str_radix(line.trim(), 16).expect("hex bits");
        buf.clear();
        crate::json::py_float_repr(&mut buf, f64::from_bits(bits));
        buf.push(b'\n');
        out.write_all(&buf).unwrap();
    }
    0
}

/// CPU time of this thread in seconds (/proc/thread-self/schedstat, ns resolution).
pub fn thread_cpu_s() -> f64 {
    std::fs::read_to_string("/proc/thread-self/schedstat")
        .ok()
        .and_then(|s| s.split_whitespace().next().and_then(|v| v.parse::<f64>().ok()))
        .map(|ns| ns / 1e9)
        .unwrap_or(0.0)
}

/// `bench FILE [REPEAT] [BATCH]`: the hot path without I/O (decode + validate + gap tracking +
/// row building + per-table sort and request bodies), single thread.
pub fn bench(cfg: &Config, args: &[String]) -> i32 {
    let path = args.get(2).expect("bench FILE [REPEAT] [BATCH]");
    let repeat: usize = args.get(3).map(|s| s.parse().unwrap()).unwrap_or(3);
    let batch_msgs: usize = args.get(4).map(|s| s.parse().unwrap()).unwrap_or(cfg.max_batch_msgs);
    let f = std::fs::File::open(path).expect("open FILE");
    let msgs: Vec<bytes::Bytes> = read_messages(std::io::BufReader::new(f)).into_iter().map(bytes::Bytes::from).collect();
    let b = Builder::new(cfg.names(), cfg.skip.clone());
    let now = crate::log::now_us() + 365 * 86_400 * 1_000_000;
    let mut best = f64::MAX;
    let mut rows = 0usize;
    let mut body = Vec::with_capacity(1 << 22);
    for _ in 0..repeat {
        let mut gaps = GapReporter::new(30.0);
        let (c0, w0) = (thread_cpu_s(), Instant::now());
        rows = 0;
        for chunk in msgs.chunks(batch_msgs) {
            let mut batch = Batch::default();
            for data in chunk {
                if let Ok(env) = decode(data, now) {
                    gaps.observe(&env.src, &env.run, env.pseq, 0.0);
                    let _ = b.add(&mut batch, &env);
                }
            }
            let p = plan(&batch, cfg.chunk_rows);
            for (ti, idx) in &p.chunks {
                body.clear();
                let t = &batch.tables[*ti];
                for &i in idx {
                    body.extend_from_slice(t.line(i as usize));
                }
                rows += idx.len();
            }
        }
        let cpu = thread_cpu_s() - c0;
        let wall = w0.elapsed().as_secs_f64();
        let cpu = if cpu > 0.0 { cpu } else { wall };
        best = best.min(cpu);
        eprintln!("run: {} msgs, {} rows, cpu {:.3} s, wall {:.3} s", msgs.len(), rows, cpu, wall);
    }
    println!(
        "{}",
        serde_json::json!({"msgs": msgs.len(), "rows": rows, "cpu_s": best, "msgs_per_cpu_s": (msgs.len() as f64 / best).round()})
    );
    0
}

/// `fake-qdb PORT`: a QuestDB stand-in for benchmarks: /write answers 204 and counts lines,
/// /exec answers a one-row result. Prints the totals every 5 s.
pub fn fake_qdb(args: &[String]) -> i32 {
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::sync::Arc;
    let port: u16 = args.get(2).and_then(|p| p.parse().ok()).unwrap_or(19000);
    let listener = std::net::TcpListener::bind(("127.0.0.1", port)).expect("bind");
    let lines = Arc::new(AtomicU64::new(0));
    let reqs = Arc::new(AtomicU64::new(0));
    {
        let (lines, reqs) = (lines.clone(), reqs.clone());
        std::thread::spawn(move || loop {
            std::thread::sleep(std::time::Duration::from_secs(5));
            eprintln!("fake-qdb: {} requests, {} lines", reqs.load(Ordering::Relaxed), lines.load(Ordering::Relaxed));
        });
    }
    for conn in listener.incoming() {
        let Ok(mut s) = conn else { continue };
        let (lines, reqs) = (lines.clone(), reqs.clone());
        std::thread::spawn(move || {
            let mut r = std::io::BufReader::new(s.try_clone().unwrap());
            loop {
                let mut head = String::new();
                let mut len = 0usize;
                let mut first = String::new();
                if r.read_line(&mut first).unwrap_or(0) == 0 {
                    return;
                }
                loop {
                    head.clear();
                    if r.read_line(&mut head).unwrap_or(0) == 0 {
                        return;
                    }
                    let h = head.trim_end();
                    if h.is_empty() {
                        break;
                    }
                    if let Some((k, v)) = h.split_once(':') {
                        if k.eq_ignore_ascii_case("content-length") {
                            len = v.trim().parse().unwrap_or(0);
                        }
                    }
                }
                let mut body = vec![0u8; len];
                if r.read_exact(&mut body).is_err() {
                    return;
                }
                reqs.fetch_add(1, Ordering::Relaxed);
                let resp: Vec<u8> = if first.contains("/write") {
                    lines.fetch_add(body.iter().filter(|&&c| c == b'\n').count() as u64, Ordering::Relaxed);
                    b"HTTP/1.1 204 No Content\r\n\r\n".to_vec()
                } else {
                    let j = br#"{"query":"x","columns":[],"timestamp":-1,"dataset":[[1]],"count":1}"#;
                    let mut v = format!("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n", j.len()).into_bytes();
                    v.extend_from_slice(j);
                    v
                };
                if s.write_all(&resp).is_err() {
                    return;
                }
            }
        });
    }
    0
}

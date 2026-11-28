use bn_qdb_writer::config::{self, Config};
use bn_qdb_writer::log;
use bn_qdb_writer::nats_bus::NatsBus;
use bn_qdb_writer::rows::{event_row, Batch};
use bn_qdb_writer::service::{spawn_prober, spawn_writer, Loop};
use bn_qdb_writer::sink::{agent, exec, execute, plan, HttpIlp, WriteStats};
use bn_qdb_writer::tools;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;
use std::time::{Duration, Instant};

const USAGE: &str = "bn-qdb-writer            run the writer (configuration by environment, see README.md)
bn-qdb-writer ddl        print the DDL statements (JSON)
bn-qdb-writer dump [--now-us N]        stdin JSON-string lines -> per-message ILP (parity tests)
bn-qdb-writer batch-dump [--now-us N]  stdin -> the ILP request bodies of one batch
bn-qdb-writer bench FILE [REPEAT] [BATCH]  hot-path benchmark (no I/O)
bn-qdb-writer float-repr               stdin hex f64 bits -> Python repr
bn-qdb-writer fake-qdb [PORT]          QuestDB stand-in for benchmarks";

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let cfg = match config::from_env() {
        Ok(c) => c,
        Err(e) => {
            log::error(&e);
            std::process::exit(2);
        }
    };
    let code = match args.get(1).map(|s| s.as_str()) {
        None | Some("run") => run(cfg),
        Some("ddl") => tools::ddl(&cfg),
        Some("dump") => tools::dump(&cfg, &args),
        Some("batch-dump") => tools::batch_dump(&cfg, &args),
        Some("bench") => tools::bench(&cfg, &args),
        Some("float-repr") => tools::float_repr(),
        Some("fake-qdb") => tools::fake_qdb(&args),
        _ => {
            eprintln!("{}", USAGE);
            2
        }
    };
    std::process::exit(code);
}

/// CREATE TABLE IF NOT EXISTS for every table, waiting up to 300 s for QuestDB.
fn ensure_tables(cfg: &Config) -> Result<(), String> {
    let a = agent(Duration::from_secs(15));
    let end = Instant::now() + Duration::from_secs(300);
    let stmts = bn_qdb_writer::ddl::statements_for(&cfg.names(), cfg.write_ctrader);
    for (name, ddl) in &stmts {
        let mut delay = 1.0;
        loop {
            let r = exec(&a, &cfg.questdb_http, ddl).and_then(|b| match b.get("error") {
                Some(e) => Err(e.to_string()),
                None => Ok(()),
            });
            match r {
                Ok(()) => break,
                Err(e) if Instant::now() > end => return Err(format!("cannot create {}: {}", name, e)),
                Err(e) => {
                    log::warn(&format!("schema setup failed for {} ({}), retrying", name, e));
                    std::thread::sleep(Duration::from_secs_f64(delay));
                    delay = f64::min(delay * 2.0, 15.0);
                }
            }
        }
    }
    log::info(&format!("tables ready: {}", stmts.iter().map(|(n, _)| n.as_str()).collect::<Vec<_>>().join(", ")));
    Ok(())
}

/// The last stored session per market (bn_trading_session change-only filter); empty when the table
/// cannot be read (at most one extra row per market then).
fn seed_sessions(cfg: &Config) -> bn_qdb_writer::session::SessionDedupe {
    use bn_qdb_writer::session::SessionDedupe;
    let table = cfg.names().phys[bn_qdb_writer::rows::BN_TRADING_SESSION].clone();
    let mut d = SessionDedupe::default();
    let a = agent(Duration::from_secs(15));
    match exec(&a, &cfg.questdb_http, &SessionDedupe::seed_query(&table)).and_then(|b| d.seed(&b)) {
        Ok(n) => log::info(&format!("{}: last stored session of {} markets loaded", table, n)),
        Err(e) => log::warn(&format!("{}: cannot load the stored sessions ({}); starting empty", table, e)),
    }
    d
}

fn write_now(cfg: &Config, b: &Batch) -> Result<(), String> {
    let mut sink = HttpIlp::new(&cfg.questdb_http, Duration::from_secs(10));
    let mut p = plan(b, cfg.chunk_rows);
    execute(b, &mut p, &mut sink, &mut WriteStats::default(), &mut Vec::new())
}

fn describe(cfg: &Config) -> String {
    let mut skip: Vec<String> = cfg.skip.iter().map(|(s, t)| format!("{}:{}", s, bn_qdb_writer::rows::LOGICAL[*t])).collect();
    skip.sort();
    let mut d = format!(
        "writer=bn-qdb-writer stream={} durable={} suffix='{}' prefix='{}' deliver={:?} ack={} linger_ms={} max_batch={} lag_cap_s={} lag_cap_pending={} skip={:?}",
        cfg.stream,
        cfg.durable,
        cfg.suffix,
        cfg.prefix,
        cfg.deliver,
        if cfg.ack_all { "all" } else { "explicit" },
        cfg.linger_ms,
        cfg.max_batch_msgs,
        cfg.lag_cap_s,
        cfg.lag_cap_pending,
        skip
    );
    if cfg.write_ctrader {
        d += " ctrader=1"; // only when on: the MD_BINANCE start event text is unchanged
    }
    d
}

fn run(cfg: Config) -> i32 {
    if cfg.ensure_tables {
        if let Err(e) = ensure_tables(&cfg) {
            log::error(&e);
            return 2;
        }
    }
    let names = cfg.names();
    let mut start = Batch::default();
    event_row(&mut start, &names, "start", &describe(&cfg), log::now_us());
    if let Err(e) = write_now(&cfg, &start) {
        log::error(&format!("cannot write the start event: {}", e));
        return 1;
    }
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("tokio runtime");
    rt.block_on(async move {
        let (stop_tx, stop_rx) = tokio::sync::watch::channel(false);
        tokio::spawn(async move {
            use tokio::signal::unix::{signal, SignalKind};
            let mut term = signal(SignalKind::terminate()).expect("SIGTERM handler");
            let mut int = signal(SignalKind::interrupt()).expect("SIGINT handler");
            tokio::select! {
                _ = term.recv() => {}
                _ = int.recv() => {}
            }
            log::info("signal received: finishing the batch in hand");
            let _ = stop_tx.send(true);
        });
        let mut wait_stop = stop_rx.clone();
        let mut bus = tokio::select! {
            r = NatsBus::connect(&cfg) => match r {
                Ok(b) => b,
                Err(e) => {
                    log::error(&e);
                    return 2;
                }
            },
            _ = wait_stop.changed() => return 0,
        };
        let abort = Arc::new(AtomicBool::new(false));
        let writer = spawn_writer(HttpIlp::new(&cfg.questdb_http, Duration::from_secs(10)), cfg.chunk_rows, abort.clone());
        let prober = if cfg.probe_interval_s > 0.0 { Some(spawn_prober(cfg.questdb_http.clone(), cfg.probe_timeout_s)) } else { None };
        log::info(&format!("starting: {} nats={} questdb={}", describe(&cfg), cfg.nats_url, cfg.questdb_http));
        let mut l = Loop::new(&cfg, &mut bus, writer, abort, stop_rx, prober);
        if !cfg.write_ctrader {
            l.sessions = seed_sessions(&cfg);
        }
        l.run().await
    })
}

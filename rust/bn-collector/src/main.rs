//! bn-collector entry point (binance_collector/__main__.py).

use std::sync::atomic::Ordering::Relaxed;
use std::sync::Arc;
use std::time::Duration;

use bn_collector::app::{self, mono};
use bn_collector::bus::Outbox;
use bn_collector::config::{self, Config};
use bn_collector::core::Core;
use bn_collector::log::{self, now_us, V};
use bn_collector::nats;
use bn_collector::pyjson::repr;
use tokio::signal::unix::{signal, SignalKind};
use tokio::task::JoinSet;

/// exit status for a configuration error (the unit drop-in sets RestartPreventExitStatus=78)
const EX_CONFIG: i32 = 78;

fn main() {
    let cfg = match config::load(&|k| std::env::var(k).ok()) {
        Ok(c) => c,
        Err(e) => {
            log::error("bad configuration", &[("err", V::Str(e.clone()))]);
            eprintln!("bn-collector: {}", e);
            std::process::exit(EX_CONFIG);
        }
    };
    let _ = rustls::crypto::ring::default_provider().install_default();
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().expect("tokio runtime");
    let code = rt.block_on(amain(cfg));
    std::process::exit(code);
}

/// Aborts the publisher tasks when the bus task itself is aborted at the shutdown deadline.
struct AbortOnDrop(tokio::task::JoinHandle<()>);

impl Drop for AbortOnDrop {
    fn drop(&mut self) {
        self.0.abort();
    }
}

fn run_id() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}

async fn amain(cfg: Config) -> i32 {
    mono();
    let cfg = Arc::new(cfg);
    let src = cfg.src();
    let wall: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(now_us);
    // Two publishers share src but have their own run id and pseq: market data to MD_BINANCE,
    // collector events to OPS (outputs.BusSink).
    let md = Arc::new(Outbox::new(&src, &run_id(), cfg.bus_buffer_msgs, cfg.bus_buffer_mb * 1024 * 1024, wall.clone()));
    let ops = Arc::new(Outbox::new(&src, &run_id(), cfg.ops_buffer_msgs, cfg.ops_buffer_mb * 1024 * 1024, wall.clone()));
    log::info(
        "starting",
        &[
            ("symbols", V::List(cfg.symbols.clone())),
            ("sink", V::Str(cfg.sink.clone())),
            ("questdb", V::Str(cfg.questdb_http.clone())),
            ("nats", V::Str(cfg.nats_url.clone())),
            ("levels", V::I(cfg.book_levels as i64)),
            ("levels_stored", V::I(cfg.book_levels_stored as i64)),
            ("trading_session", V::B(cfg.trading_session)),
            ("qdb_skip_tables", V::Null),
            ("impl", V::S("rust")),
            ("version", V::S(env!("CARGO_PKG_VERSION"))),
            ("md_run", V::Str(md.run.clone())),
            ("ops_run", V::Str(ops.run.clone())),
        ],
    );

    // bus: connect in the background (never blocks the collector), then drain both outboxes
    let window = cfg.bus_inflight_batches * cfg.bus_batch;
    let (md2, ops2, url, batch) = (md.clone(), ops.clone(), cfg.nats_url.clone(), cfg.bus_batch);
    let name = src.clone();
    let linger = Duration::from_secs_f64(cfg.bus_linger_ms / 1000.0);
    let bus_task = tokio::spawn(async move {
        let client = nats::connect(&url, &name, vec![md2.clone(), ops2.clone()]).await;
        let js = nats::context(client.clone(), window + 1000);
        // separate tasks: a wake-up of one publisher does not poll the other
        let a = tokio::spawn(nats::run_publisher(md2, client.clone(), js.clone(), nats::PubCfg { batch, window, linger }));
        let b = tokio::spawn(nats::run_publisher(ops2, client.clone(), js, nats::PubCfg { batch: 100, window: 1000, linger }));
        let (mut a, mut b) = (AbortOnDrop(a), AbortOnDrop(b));
        let _ = (&mut a.0).await;
        let _ = (&mut b.0).await;
        let _ = tokio::time::timeout(Duration::from_secs(2), client.flush()).await;
    });

    let core = Arc::new(Core::new(&cfg.symbols, cfg.book_levels, md.clone(), ops.clone(), wall.clone(), Arc::new(mono), true));
    core.set_levels_stored(cfg.book_levels_stored);
    // the new settings appear in the start event only when on: with the defaults it is unchanged
    let mut extra = String::new();
    if cfg.book_levels_stored > 5 {
        extra += &format!(" levels_stored={}", cfg.book_levels_stored);
    }
    if cfg.trading_session {
        extra += " trading_session=1";
    }
    core.event(
        &core.syms_joined,
        "start",
        &format!("sink={} levels={} snapshot_interval_s={}{}", cfg.sink, cfg.book_levels, repr(cfg.snapshot_interval_s), extra),
    );

    let http = reqwest::Client::builder().user_agent("bn-collector").build().expect("http client");
    let mut tasks: JoinSet<Result<(), app::Fatal>> = JoinSet::new();
    tasks.spawn(app::stats_loop(core.clone(), cfg.stats_interval_s));
    tasks.spawn(app::drop_reporter(core.clone(), cfg.drop_event_s));
    tasks.spawn(app::run_ws(core.clone(), cfg.clone(), "public", cfg.public_url.clone(), true));
    tasks.spawn(app::run_ws(core.clone(), cfg.clone(), "market", cfg.market_url.clone(), false));
    for s in &cfg.symbols {
        tasks.spawn(app::run_book(core.clone(), cfg.clone(), http.clone(), s.clone()));
    }

    let mut term = signal(SignalKind::terminate()).expect("SIGTERM handler");
    let mut int = signal(SignalKind::interrupt()).expect("SIGINT handler");
    let mut code = 0;
    tokio::select! {
        _ = term.recv() => {}
        _ = int.recv() => {}
        Some(res) = tasks.join_next() => {
            code = 1;
            let err = match res {
                Ok(Ok(())) => "task exited".to_string(),
                Ok(Err(f)) => f,
                Err(e) => format!("task failed: {}", e),
            };
            log::error("fatal", &[("err", V::Str(err.clone()))]);
            core.event(&core.syms_joined, "error", &format!("fatal: {}", err));
        }
    }
    tasks.abort_all();
    while tasks.join_next().await.is_some() {}

    // flush: up to ~10 s for the in-flight and queued messages to be acked
    md.closing.store(true, Relaxed);
    ops.closing.store(true, Relaxed);
    md.notify.notify_one();
    ops.notify.notify_one();
    let mut bus_task = bus_task;
    if tokio::time::timeout(Duration::from_secs(10), &mut bus_task).await.is_err() {
        bus_task.abort();
    }
    let left = md.unsent() + ops.unsent();
    let mut kv: Vec<(&str, V)> = vec![("exit_code", V::I(code as i64)), ("bus_unsent", V::I(left as i64))];
    let st = core.stats();
    kv.extend(st.iter().map(|(k, v)| (k.as_str(), app::clone_v(v))));
    log::info("stopped", &kv);
    code
}

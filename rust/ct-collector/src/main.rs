//! ct-collector entry point (ctrader_collector/collector/main.py, SINK=bus only).
//!
//! Exit codes as in Python: 0 after SIGTERM/SIGINT or a planned token restart, 1 for every fatal
//! condition (disconnect, cTrader error, rejected/invalidated token, depth stall, configuration error,
//! messages left unsent on the bus at exit). 78 (EX_CONFIG) only for SINK=eventhub/both, which this
//! binary does not implement (the unit drop-in sets RestartPreventExitStatus=78).

use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::Arc;
use std::time::Duration;

use ct_collector::app::{self, clone_v, wall_s, Stop, Timing};
use ct_collector::bus::Outbox;
use ct_collector::config::{self, Config};
use ct_collector::core::Core;
use ct_collector::log::{self, now_us, V};
use ct_collector::nats;
use ct_collector::session::Session;
use ct_collector::token::TokenWatch;

const EX_CONFIG: i32 = 78;

fn main() {
    let env = |k: &str| std::env::var(k).ok();
    let cfg = match config::load(&env, wall_s()) {
        Ok(c) => c,
        Err(e) => {
            // Python: the RuntimeError escapes main() -> traceback, exit status 1
            log::critical("configuration error, exiting with code 1", &[("err", V::Str(e.clone()))]);
            eprintln!("ct-collector: {}", e);
            std::process::exit(1);
        }
    };
    if cfg.uses_eventhub() {
        let msg = format!(
            "SINK={} is not supported by the Rust ct-collector (Event Hub is not ported): set SINK=bus, or run the Python collector",
            cfg.sink
        );
        log::critical(&msg, &[]);
        eprintln!("ct-collector: {}", msg);
        std::process::exit(EX_CONFIG);
    }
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
    let src = cfg.src();
    let wall: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(now_us);
    let bytes = cfg.bus_buffer_mb * 1024 * 1024;
    // two publishers, as bus_sink.BusSink: depth (src) and spot (src + "/spot"), each with its own run id
    // and contiguous pseq, so the depth-only es-forwarder sees no pseq holes caused by spot messages
    let depth = Arc::new(Outbox::new(&src, &run_id(), cfg.bus_buffer_msgs, bytes, wall.clone()));
    let spot = Arc::new(Outbox::new(&format!("{}/spot", src), &run_id(), cfg.bus_buffer_msgs, bytes, wall.clone()));
    log::info(
        &format!("starting {} sink={} token={}:{}", cfg.instance(), cfg.sink, cfg.token.source, cfg.token.fingerprint),
        &[
            ("impl", V::S("rust")),
            ("version", V::S(env!("CARGO_PKG_VERSION"))),
            ("nats", V::Str(cfg.nats_url.clone())),
            ("depth_run", V::Str(depth.run.clone())),
            ("spot_run", V::Str(spot.run.clone())),
        ],
    );

    // bus: connect in the background (never blocks the collector), then drain both outboxes
    let nats_up = Arc::new(AtomicBool::new(false));
    let window = cfg.bus_inflight_batches * cfg.bus_batch;
    let linger = Duration::from_secs_f64(cfg.bus_linger_ms / 1000.0);
    let (d2, s2, url, batch, up2, name) = (depth.clone(), spot.clone(), cfg.nats_url.clone(), cfg.bus_batch, nats_up.clone(), src.clone());
    let bus_task = tokio::spawn(async move {
        let client = nats::connect(&url, &name, vec![d2.clone(), s2.clone()]).await;
        let c2 = client.clone();
        let watch = tokio::spawn(async move {
            loop {
                up2.store(c2.connection_state() == async_nats::connection::State::Connected, Relaxed);
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        });
        let _watch = AbortOnDrop(watch);
        let js = nats::context(client.clone(), 2 * window + 1000);
        let a = tokio::spawn(nats::run_publisher(d2, client.clone(), js.clone(), nats::PubCfg { batch, window, linger }));
        let b = tokio::spawn(nats::run_publisher(s2, client.clone(), js, nats::PubCfg { batch, window, linger }));
        let (mut a, mut b) = (AbortOnDrop(a), AbortOnDrop(b));
        let _ = (&mut a.0).await;
        let _ = (&mut b.0).await;
        let _ = tokio::time::timeout(Duration::from_secs(2), client.flush()).await;
    });

    let start = std::time::Instant::now();
    let mut core = Core::new(&cfg.broker, cfg.ctid_trader_account_id, depth.clone(), spot.clone(), Box::new(now_us), Box::new(move || start.elapsed().as_secs_f64()));
    let mut sess = Session::new(
        cfg.ctid_trader_account_id,
        &cfg.ctrader_client_id,
        &cfg.ctrader_client_secret,
        cfg.token.value(),
        &cfg.token.fingerprint,
        &cfg.symbols,
    );
    let mut watch = cfg.token_store_path.clone().map(|p| TokenWatch::new(cfg.token.clone(), cfg.ctid_trader_account_id, p));

    let stop = app::run(&cfg, &mut core, &mut sess, &mut watch, nats_up.clone(), Timing::default()).await;
    let mut code = match &stop {
        Stop::Signal(sig) => {
            log::info(&format!("{} received, shutting down", sig), &[]);
            0
        }
        Stop::Restart(reason) => {
            log::warn(&format!("RESTART, exiting with code 0: {}", reason), &[]);
            0
        }
        Stop::TokenError(reason) | Stop::Fatal(reason) => {
            if let (Stop::TokenError(_), Some(w)) = (&stop, &watch) {
                w.explain_rejection();
            }
            log::critical(&format!("FATAL, exiting with code 1: {}", reason), &[]);
            1
        }
    };

    // flush: up to ~10 s (BusSink.close_timeout) for the queued and in-flight messages to be acked
    depth.closing.store(true, Relaxed);
    spot.closing.store(true, Relaxed);
    depth.notify.notify_one();
    spot.notify.notify_one();
    let deadline = std::time::Instant::now() + Duration::from_secs(10);
    while depth.unsent() + spot.unsent() > 0 && std::time::Instant::now() < deadline {
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    // everything acked (or the deadline passed): the publishers end once empty; never wait on a NATS
    // connect loop when there is nothing left to send
    let mut bus_task = bus_task;
    if tokio::time::timeout(Duration::from_secs(2), &mut bus_task).await.is_err() {
        bus_task.abort();
    }
    let left = depth.unsent() + spot.unsent();
    let st = core.stats(nats_up.load(Relaxed));
    let kv: Vec<(&str, V)> = st.iter().map(|(k, v)| (k.as_str(), clone_v(v))).collect();
    log::info("bus stopped", &kv);
    if left > 0 {
        // Python: BusSink.close raises, Collector.finish makes the exit code 1 in SINK=bus mode
        log::error("Could not flush pending events to the bus", &[("err", V::Str(format!("bus: {} messages unsent at exit, 0 dropped", left)))]);
        code = 1;
    }
    log::info("stopped", &[("exit_code", V::I(code as i64)), ("bus_unsent", V::I(left as i64))]);
    code
}

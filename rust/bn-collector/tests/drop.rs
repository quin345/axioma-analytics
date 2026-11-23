//! Overload policy: a full outbox drops the NEWEST messages, counts them, leaves a pseq gap and is
//! reported at most once per interval; publishing never blocks.
mod common;

use std::sync::atomic::Ordering::Relaxed;
use std::sync::Arc;
use std::time::Instant;

use bn_collector::app::drop_report;
use bn_collector::bus::{Outbox, Publish};
use bn_collector::event;
use common::*;

#[test]
fn full_outbox_drops_newest_counts_and_leaves_a_pseq_gap() {
    let core = core_with(5, 10, RECV_US);
    let t0 = Instant::now();
    for _ in 0..25 {
        core.handle(false, WS_AGG_TRADE, RECV_NS); // nothing drains: no publisher task, no NATS
    }
    assert!(t0.elapsed().as_millis() < 500, "publish must not block");
    let m = &core.md.metrics;
    assert_eq!(core.md.len(), 10);
    assert_eq!(m.dropped.load(Relaxed), 15);
    assert_eq!(m.published.load(Relaxed), 25);
    assert_eq!(core.md.last_pseq(), 25);
    // the oldest 10 are kept (drop newest); the next accepted message shows the hole 11..=25
    let kept: Vec<u64> = drain(&core.md).iter().map(|x| x.3).collect();
    assert_eq!(kept, (1..=10).collect::<Vec<_>>());
    core.handle(false, WS_AGG_TRADE, RECV_NS);
    assert_eq!(drain(&core.md)[0].3, 26);
    // stats keys of the Python "sink stats" line
    let names: Vec<String> = core.stats().into_iter().map(|(k, _)| k).collect();
    for k in ["md_published", "md_acked", "md_dropped", "md_buffered", "ops_published", "ops_dropped", "bus_errors"] {
        assert!(names.iter().any(|n| n == k), "missing {}", k);
    }
}

#[test]
fn byte_bound_also_drops_newest() {
    let ts: Arc<dyn Fn() -> i64 + Send + Sync> = Arc::new(|| 1);
    let ob = Outbox::new(SRC, RUN, 1_000_000, 1000, ts);
    let ev = event::collector_event("XAUUSDT", "error", &"x".repeat(300), 1);
    let mut r = Vec::new();
    for _ in 0..10 {
        r.push(ob.publish(&ev, 1));
    }
    let queued = r.iter().filter(|x| matches!(x, Publish::Queued(_))).count();
    assert!(queued >= 1 && queued <= 3, "{:?}", r);
    assert_eq!(ob.metrics.dropped.load(Relaxed) as usize, 10 - queued);
    assert_eq!(r[9], Publish::Dropped(10));
}

#[test]
fn drop_report_is_rate_limited_and_covers_every_drop() {
    let core = core_with(5, 2, RECV_US);
    let (mut a, mut b) = (0u64, 0u64);
    assert_eq!(drop_report(&core, 10.0, &mut a, &mut b), None);
    for _ in 0..7 {
        core.handle(false, WS_AGG_TRADE, RECV_NS);
    }
    let d = drop_report(&core, 10.0, &mut a, &mut b).expect("a report");
    assert!(d.starts_with("bus outbox full: dropped 5 newest messages in the last 10s (md 5, ops 0; total md 5, ops 0)"), "{}", d);
    assert_eq!(drop_report(&core, 10.0, &mut a, &mut b), None); // nothing new: no second event
    core.handle(false, WS_AGG_TRADE, RECV_NS);
    assert!(drop_report(&core, 10.0, &mut a, &mut b).unwrap().contains("dropped 1 newest"));
}

#[test]
fn non_finite_payload_is_a_counted_bus_error_and_consumes_a_pseq() {
    let core = core_with(5, 100, RECV_US);
    let nan = r#"{"e":"aggTrade","E":1,"a":1,"s":"XAUUSDT","p":"NaN","q":"1","f":1,"l":1,"T":1,"m":true}"#;
    core.handle(false, nan, RECV_NS);
    core.handle(false, WS_AGG_TRADE, RECV_NS);
    assert_eq!(core.bus_errors.load(Relaxed), 1);
    let md = drain(&core.md);
    assert_eq!(md.len(), 1);
    assert_eq!(md[0].3, 2);
}

#[test]
fn bad_messages_are_reported_at_most_every_10s() {
    let core = core_with(5, 100, RECV_US);
    core.handle(true, "not json", RECV_NS);
    core.handle(true, "not json either", RECV_NS);
    let ops = drain(&core.ops);
    assert_eq!(ops.len(), 1); // the mono clock of core_with is frozen: the second one is suppressed
    assert!(ops[0].2.contains(r#""kind":"error","detail":"bad message JSONDecodeError("#));
    assert!(ops[0].2.ends_with(r#": not json"}}"#), "{}", ops[0].2);
}

#[test]
fn messages_for_other_symbols_are_ignored() {
    let core = core_with(5, 100, RECV_US);
    core.handle(true, &WS_BOOK_TICKER.replace("XAUUSDT", "BTCUSDT"), RECV_NS);
    core.handle(true, &WS_DEPTH.replace("XAUUSDT", "BTCUSDT"), RECV_NS);
    assert!(core.md.is_empty() && core.ops.is_empty());
}

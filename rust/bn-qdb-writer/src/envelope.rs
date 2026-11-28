//! Envelope v1 decode + validate: the same accept/reject decisions as
//! `dataplane/envelope.py` (`Envelope.from_bytes` + `validate`) for the fields the writer uses.

use crate::json::{py_repr, FObj, F, J};
use serde::Deserialize;
use std::borrow::Cow;

pub const TS_MIN_US: i128 = 1_420_070_400_000_000; // 2015-01-01
pub const TS_FUTURE_SLACK_US: i128 = 86_400 * 1_000_000;

/// The registered event types (`dataplane/types.py` TYPES).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MsgType {
    BookTicker,
    BookL5,
    DepthUpdate,
    AggTrade,
    MarkPrice,
    DepthSnapshot,
    BookL2,
    CollectorEvent,
    CtDepth,
    CtSpot,
    /// bn-collector only (2026-11-28): liquidations, trading session, optional top-20 book
    ForceOrder,
    TradingSession,
    BookL20,
}

impl MsgType {
    pub fn parse(s: &str) -> Option<MsgType> {
        Some(match s {
            "binance.book_ticker" => MsgType::BookTicker,
            "binance.book_l5" => MsgType::BookL5,
            "binance.depth_update" => MsgType::DepthUpdate,
            "binance.agg_trade" => MsgType::AggTrade,
            "binance.mark_price" => MsgType::MarkPrice,
            "binance.depth_snapshot" => MsgType::DepthSnapshot,
            "binance.book_l2" => MsgType::BookL2,
            "binance.collector_event" => MsgType::CollectorEvent,
            "ctrader.depth" => MsgType::CtDepth,
            "ctrader.spot" => MsgType::CtSpot,
            "binance.forceorder" => MsgType::ForceOrder,
            "binance.trading_session" => MsgType::TradingSession,
            "binance.book_l20" => MsgType::BookL20,
            _ => return None,
        })
    }
    pub fn name(self) -> &'static str {
        match self {
            MsgType::BookTicker => "binance.book_ticker",
            MsgType::BookL5 => "binance.book_l5",
            MsgType::DepthUpdate => "binance.depth_update",
            MsgType::AggTrade => "binance.agg_trade",
            MsgType::MarkPrice => "binance.mark_price",
            MsgType::DepthSnapshot => "binance.depth_snapshot",
            MsgType::BookL2 => "binance.book_l2",
            MsgType::CollectorEvent => "binance.collector_event",
            MsgType::CtDepth => "ctrader.depth",
            MsgType::CtSpot => "ctrader.spot",
            MsgType::ForceOrder => "binance.forceorder",
            MsgType::TradingSession => "binance.trading_session",
            MsgType::BookL20 => "binance.book_l20",
        }
    }
    fn ts_exch_required(self) -> bool {
        !matches!(self, MsgType::CollectorEvent)
    }
    fn is_ctrader(self) -> bool {
        matches!(self, MsgType::CtDepth | MsgType::CtSpot)
    }
}

/// Every payload field any row builder reads: the Binance ones, the cTrader instrument fields that
/// `validate` needs for the subject, and the ct_depth / ct_spot columns. Unknown keys are ignored,
/// as in Python.
#[derive(Deserialize, Default, Debug)]
#[serde(default)]
#[allow(non_snake_case)]
pub struct Payload<'a> {
    #[serde(borrow)]
    pub symbol: F<'a>,
    #[serde(borrow)]
    pub update_id: F<'a>,
    #[serde(borrow)]
    pub bid_px: F<'a>,
    #[serde(borrow)]
    pub bid_qty: F<'a>,
    #[serde(borrow)]
    pub ask_px: F<'a>,
    #[serde(borrow)]
    pub ask_qty: F<'a>,
    #[serde(borrow)]
    pub agg_id: F<'a>,
    #[serde(borrow)]
    pub price: F<'a>,
    #[serde(borrow)]
    pub qty: F<'a>,
    #[serde(borrow)]
    pub first_trade_id: F<'a>,
    #[serde(borrow)]
    pub last_trade_id: F<'a>,
    #[serde(borrow)]
    pub is_buyer_maker: F<'a>,
    #[serde(borrow)]
    pub mark_px: F<'a>,
    #[serde(borrow)]
    pub index_px: F<'a>,
    #[serde(borrow)]
    pub est_settle_px: F<'a>,
    #[serde(borrow)]
    pub funding_rate: F<'a>,
    #[serde(borrow)]
    pub next_funding_ts: F<'a>,
    #[serde(borrow)]
    pub snapshot_id: F<'a>,
    #[serde(borrow)]
    pub bids: F<'a>,
    #[serde(borrow)]
    pub asks: F<'a>,
    #[serde(borrow)]
    pub final_update_id: F<'a>,
    #[serde(borrow)]
    pub bid_qty_sum_5: F<'a>,
    #[serde(borrow)]
    pub ask_qty_sum_5: F<'a>,
    #[serde(borrow)]
    pub mid: F<'a>,
    #[serde(borrow)]
    pub microprice: F<'a>,
    #[serde(borrow)]
    pub kind: F<'a>,
    #[serde(borrow)]
    pub detail: F<'a>,
    #[serde(borrow)]
    pub broker: F<'a>,
    #[serde(borrow)]
    pub ctidTraderAccountId: F<'a>,
    #[serde(borrow)]
    pub symbolId: F<'a>,
    #[serde(borrow)]
    pub account: F<'a>,
    #[serde(borrow)]
    pub symbol_id: F<'a>,
    // ct_depth (rows/questdb.py _ct_depth) and ct_spot (_ct_spot) columns
    #[serde(borrow)]
    pub eventSeq: F<'a>,
    #[serde(borrow)]
    pub total_bid: F<'a>,
    #[serde(borrow)]
    pub total_ask: F<'a>,
    #[serde(borrow)]
    pub best_bid: F<'a>,
    #[serde(borrow)]
    pub best_ask: F<'a>,
    #[serde(borrow)]
    pub imbalance: F<'a>,
    #[serde(borrow)]
    pub imbalance_ratio: F<'a>,
    #[serde(borrow)]
    pub vwap_bid: F<'a>,
    #[serde(borrow)]
    pub vwap_ask: F<'a>,
    #[serde(borrow)]
    pub vwap_spread: F<'a>,
    #[serde(borrow)]
    pub rel_spread: F<'a>,
    #[serde(borrow)]
    pub rel_vwap_spread: F<'a>,
    #[serde(borrow)]
    pub valid: F<'a>,
    #[serde(borrow)]
    pub seq: F<'a>,
    #[serde(borrow)]
    pub bid: F<'a>,
    #[serde(borrow)]
    pub ask: F<'a>,
    // binance.forceorder (qty and price are shared with agg_trade)
    #[serde(borrow)]
    pub side: F<'a>,
    #[serde(borrow)]
    pub order_type: F<'a>,
    #[serde(borrow)]
    pub tif: F<'a>,
    #[serde(borrow)]
    pub avg_price: F<'a>,
    #[serde(borrow)]
    pub status: F<'a>,
    #[serde(borrow)]
    pub last_filled_qty: F<'a>,
    #[serde(borrow)]
    pub filled_qty: F<'a>,
    // binance.trading_session
    #[serde(borrow)]
    pub market: F<'a>,
    #[serde(borrow)]
    pub session_type: F<'a>,
    #[serde(borrow)]
    pub start_ts: F<'a>,
    #[serde(borrow)]
    pub end_ts: F<'a>,
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct RawEnv<'a> {
    #[serde(borrow)]
    v: F<'a>,
    #[serde(borrow, rename = "type")]
    type_: F<'a>,
    #[serde(borrow)]
    sv: F<'a>,
    #[serde(borrow)]
    key: F<'a>,
    #[serde(borrow)]
    src: F<'a>,
    #[serde(borrow)]
    run: F<'a>,
    #[serde(borrow)]
    pseq: F<'a>,
    #[serde(borrow)]
    ts_exch: F<'a>,
    #[serde(borrow)]
    ts_event: F<'a>,
    #[serde(borrow)]
    ts_recv: F<'a>,
    #[serde(borrow)]
    ts_pub: F<'a>,
    #[serde(borrow)]
    ts_exch_src: F<'a>,
    #[serde(borrow)]
    payload: FObj<Payload<'a>>,
}

/// A decoded, validated envelope.
#[derive(Debug)]
pub struct Env<'a> {
    pub ty: MsgType,
    pub src: Cow<'a, str>,
    pub run: Cow<'a, str>,
    pub pseq: i128,
    pub ts_exch: Option<i128>,
    pub ts_event: Option<i128>,
    pub ts_recv: i128,
    pub ts_pub: i128,
    pub payload: Payload<'a>,
}

fn int_field(name: &str, f: &F) -> Result<i128, String> {
    match f.get() {
        Some(J::Int(v)) => Ok(*v),
        _ => Err(format!("{} must be an integer", name)),
    }
}

fn opt_int_field(name: &str, f: &F) -> Result<Option<i128>, String> {
    match f.get() {
        Some(J::Int(v)) => Ok(Some(*v)),
        Some(J::Null) => Ok(None),
        _ => Err(format!("{} must be an integer or null", name)),
    }
}

fn str_field<'a>(name: &str, f: F<'a>) -> Result<Cow<'a, str>, String> {
    match f {
        F::V(J::Str(s)) if !s.is_empty() => Ok(s),
        _ => Err(format!("{} must be a non-empty string", name)),
    }
}

/// `Envelope.from_bytes(data)` then `validate(env, now)`; Err(reason) = the message goes to
/// ops.reject.<stream> (reason texts follow Python closely, not byte for byte).
pub fn decode(data: &[u8], now_us: i128) -> Result<Env<'_>, String> {
    let raw: FObj<RawEnv> = serde_json::from_slice(data).map_err(|e| format!("not JSON: {}", e))?;
    let d = match raw {
        FObj::Obj(d) => d,
        _ => return Err("envelope is not an object".into()),
    };
    let present = [
        ("v", d.v.present()),
        ("type", d.type_.present()),
        ("sv", d.sv.present()),
        ("key", d.key.present()),
        ("src", d.src.present()),
        ("run", d.run.present()),
        ("pseq", d.pseq.present()),
        ("ts_exch", d.ts_exch.present()),
        ("ts_event", d.ts_event.present()),
        ("ts_recv", d.ts_recv.present()),
        ("ts_pub", d.ts_pub.present()),
        ("payload", !matches!(d.payload, FObj::Missing)),
    ];
    if present.iter().any(|(_, p)| !p) {
        let missing: Vec<String> =
            present.iter().filter(|(_, p)| !p).map(|(n, _)| format!("'{}'", n)).collect();
        return Err(format!("missing fields: [{}]", missing.join(", ")));
    }
    let v = d.v.get().unwrap();
    if *v != J::Int(1) {
        return Err(format!("unsupported envelope version {}", py_repr(v)));
    }
    let tyv = d.type_.get().unwrap();
    let ty = match tyv.as_str().and_then(MsgType::parse) {
        Some(t) => t,
        None => return Err(format!("unknown type {}", py_repr(tyv))),
    };
    int_field("sv", &d.sv)?;
    let pseq = int_field("pseq", &d.pseq)?;
    let ts_recv = int_field("ts_recv", &d.ts_recv)?;
    let ts_pub = int_field("ts_pub", &d.ts_pub)?;
    let ts_exch = opt_int_field("ts_exch", &d.ts_exch)?;
    let ts_event = opt_int_field("ts_event", &d.ts_event)?;
    str_field("key", d.key)?;
    let src = str_field("src", d.src)?;
    let run = str_field("run", d.run)?;
    let payload = match d.payload {
        FObj::Obj(p) => p,
        _ => return Err("payload must be an object".into()),
    };
    // -- validate() --
    if ts_recv <= 0 {
        return Err("ts_recv is mandatory".into());
    }
    match ts_exch {
        None => {
            if ty.ts_exch_required() {
                return Err(format!("{}: ts_exch is null", ty.name()));
            }
        }
        Some(t) => {
            if !(TS_MIN_US <= t && t <= now_us + TS_FUTURE_SLACK_US) {
                return Err(format!("ts_exch out of range: {}", t));
            }
        }
    }
    match d.ts_exch_src.get() {
        None | Some(J::Null) => {}
        Some(J::Str(s)) if s == "exchange" || s == "last_spot" => {}
        Some(other) => return Err(format!("bad ts_exch_src {}", py_repr(other))),
    }
    // subject_for(): the instrument fields must exist
    let need: &[(&str, bool)] = if ty == MsgType::TradingSession {
        &[("market", payload.market.present())] // types._market: one subject token per market
    } else if !ty.is_ctrader() {
        &[("symbol", payload.symbol.present())]
    } else if payload.ctidTraderAccountId.present() {
        &[("broker", payload.broker.present()), ("ctidTraderAccountId", true), ("symbolId", payload.symbolId.present())]
    } else {
        &[("broker", payload.broker.present()), ("account", payload.account.present()), ("symbol_id", payload.symbol_id.present())]
    };
    if let Some((k, _)) = need.iter().find(|(_, p)| !p) {
        return Err(format!("payload lacks the instrument fields: KeyError('{}')", k));
    }
    Ok(Env { ty, src, run, pseq, ts_exch, ts_event, ts_recv, ts_pub, payload })
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: i128 = 1_795_184_800_000_000;

    fn env(extra: &str) -> String {
        format!(
            r#"{{"v":1,"type":"binance.book_ticker","sv":1,"key":"K","src":"s","run":"r","pseq":3,"ts_exch":1795184745636000,"ts_event":null,"ts_recv":1795184745700123,"ts_pub":1795184745700273,"payload":{{"symbol":"XAUUSDT","update_id":1}}{}}}"#,
            extra
        )
    }

    #[test]
    fn decodes_a_valid_envelope() {
        let s = env("");
        let e = decode(s.as_bytes(), NOW).unwrap();
        assert_eq!(e.ty, MsgType::BookTicker);
        assert_eq!(e.pseq, 3);
        assert_eq!(e.ts_event, None);
        assert_eq!(e.payload.symbol, F::V(J::Str("XAUUSDT".into())));
        assert_eq!(e.payload.update_id, F::V(J::Int(1)));
        assert!(!e.payload.bid_px.present());
    }

    fn reason(s: &str) -> String {
        decode(s.as_bytes(), NOW).unwrap_err()
    }

    #[test]
    fn rejects_like_python() {
        assert!(reason("nope").starts_with("not JSON"));
        assert_eq!(reason("[1]"), "envelope is not an object");
        assert_eq!(reason(r#"{"v":1}"#).split(',').next().unwrap(), "missing fields: ['type'");
        assert_eq!(reason(&env("").replace(r#""v":1"#, r#""v":true"#)), "unsupported envelope version True");
        assert_eq!(reason(&env("").replace(r#""v":1"#, r#""v":1.0"#)), "unsupported envelope version 1.0");
        assert_eq!(reason(&env("").replace("binance.book_ticker", "x.y")), "unknown type 'x.y'");
        assert_eq!(reason(&env("").replace(r#""pseq":3"#, r#""pseq":3.0"#)), "pseq must be an integer");
        assert_eq!(reason(&env("").replace(r#""ts_event":null"#, r#""ts_event":"1""#)), "ts_event must be an integer or null");
        assert_eq!(reason(&env("").replace(r#""src":"s""#, r#""src":"""#)), "src must be a non-empty string");
        assert_eq!(reason(&env("").replace(r#""payload":{"symbol":"XAUUSDT","update_id":1}"#, r#""payload":[]"#)), "payload must be an object");
        assert_eq!(reason(&env("").replace(r#""ts_recv":1795184745700123"#, r#""ts_recv":0"#)), "ts_recv is mandatory");
        assert_eq!(reason(&env("").replace(r#""ts_exch":1795184745636000"#, r#""ts_exch":null"#)), "binance.book_ticker: ts_exch is null");
        assert_eq!(reason(&env("").replace(r#""ts_exch":1795184745636000"#, r#""ts_exch":5"#)), "ts_exch out of range: 5");
        assert_eq!(reason(&env(r#","ts_exch_src":"x""#)), "bad ts_exch_src 'x'");
        assert!(decode(env(r#","ts_exch_src":"last_spot""#).as_bytes(), NOW).is_ok());
        assert_eq!(reason(&env("").replace(r#""symbol":"XAUUSDT","#, "")), "payload lacks the instrument fields: KeyError('symbol')");
    }

    #[test]
    fn collector_event_may_have_null_ts_exch() {
        let s = env("").replace("binance.book_ticker", "binance.collector_event").replace(r#""ts_exch":1795184745636000"#, r#""ts_exch":null"#);
        assert_eq!(decode(s.as_bytes(), NOW).unwrap().ts_exch, None);
    }
}

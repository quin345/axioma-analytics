//! Binance futures websocket payloads (binance_collector/parse.py + dataplane/adapters.py).
//!
//! Values are converted the way Python does it: float(x) and int(x) accept a JSON number or a
//! numeric string, bool(x) is truthiness. A missing key is reported like Python's KeyError.

use serde::Deserialize;
use serde_json::value::RawValue;
use std::borrow::Cow;

use crate::event::{self, Event};

/// One depth diff (DepthEvent in parse.py). Times in ms, as received.
#[derive(Clone, Debug, PartialEq)]
pub struct DepthEvent {
    pub t_ms: i64,
    pub e_ms: i64,
    pub first_id: i64, // U
    pub last_id: i64,  // u
    pub prev_id: i64,  // pu
    pub bids: Vec<(f64, f64)>,
    pub asks: Vec<(f64, f64)>,
    pub recv_us: i64,
}

#[derive(Debug)]
pub enum Parsed {
    /// bookTicker / aggTrade / markPriceUpdate: published as is.
    Market(Event),
    /// depthUpdate: feeds the local book only.
    Depth(String, DepthEvent),
    /// Not tied to a symbol of this instance (tradingSession: one message per underlying market):
    /// published without the symbol filter.
    Global(Event),
    /// Unknown event type, non-object message, subscription reply...: ignored.
    Ignored,
}

#[derive(Deserialize, Default)]
struct Fields<'a> {
    #[serde(borrow, default)] // the combined-stream wrapper {"stream": ..., "data": {...}}, parsed in one pass
    data: Option<Box<Fields<'a>>>,
    #[serde(borrow, default)]
    e: Option<&'a RawValue>,
    #[serde(borrow, default)]
    s: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "E")]
    big_e: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "T")]
    big_t: Option<&'a RawValue>,
    #[serde(borrow, default)]
    u: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "U")]
    big_u: Option<&'a RawValue>,
    #[serde(borrow, default)]
    pu: Option<&'a RawValue>,
    #[serde(borrow, default)]
    b: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "B")]
    big_b: Option<&'a RawValue>,
    #[serde(borrow, default)]
    a: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "A")]
    big_a: Option<&'a RawValue>,
    #[serde(borrow, default)]
    p: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "P")]
    big_p: Option<&'a RawValue>,
    #[serde(borrow, default)]
    q: Option<&'a RawValue>,
    #[serde(borrow, default)]
    f: Option<&'a RawValue>,
    #[serde(borrow, default)]
    l: Option<&'a RawValue>,
    #[serde(borrow, default)]
    m: Option<&'a RawValue>,
    #[serde(borrow, default)]
    i: Option<&'a RawValue>,
    #[serde(borrow, default)]
    r: Option<&'a RawValue>,
    // forceOrder: the order object
    #[serde(borrow, default)]
    o: Option<&'a RawValue>,
    // tradingSession: t = session start, S = session type
    #[serde(borrow, default)]
    t: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "S")]
    big_s: Option<&'a RawValue>,
}

/// The `o` object of a forceOrder message.
#[derive(Deserialize, Default)]
struct OrderFields<'a> {
    #[serde(borrow, default)]
    s: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "S")]
    big_s: Option<&'a RawValue>,
    #[serde(borrow, default)]
    o: Option<&'a RawValue>,
    #[serde(borrow, default)]
    f: Option<&'a RawValue>,
    #[serde(borrow, default)]
    q: Option<&'a RawValue>,
    #[serde(borrow, default)]
    p: Option<&'a RawValue>,
    #[serde(borrow, default)]
    ap: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "X")]
    big_x: Option<&'a RawValue>,
    #[serde(borrow, default)]
    l: Option<&'a RawValue>,
    #[serde(borrow, default)]
    z: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "T")]
    big_t: Option<&'a RawValue>,
}

/// A string field as text: a JSON string unquoted, anything else as its JSON text.
fn text(v: &RawValue) -> Result<Cow<'_, str>, String> {
    if first_byte(v.get()) == b'"' {
        as_str(v)
    } else {
        Ok(Cow::Owned(v.get().trim().to_string()))
    }
}

fn first_byte(s: &str) -> u8 {
    s.as_bytes().iter().copied().find(|c| !c.is_ascii_whitespace()).unwrap_or(0)
}

fn req<'a>(v: Option<&'a RawValue>, name: &str) -> Result<&'a RawValue, String> {
    v.ok_or_else(|| format!("KeyError('{}')", name))
}

fn as_str(v: &RawValue) -> Result<Cow<'_, str>, String> {
    serde_json::from_str::<Cow<str>>(v.get()).map_err(|e| e.to_string())
}

/// Python float(x).
pub fn to_f64(v: &RawValue) -> Result<f64, String> {
    let t = v.get();
    match first_byte(t) {
        b'"' => {
            let s = as_str(v)?;
            s.trim().parse::<f64>().map_err(|_| format!("ValueError(could not convert string to float: {:?})", s))
        }
        b't' => Ok(1.0),
        b'f' => Ok(0.0),
        b'n' | b'[' | b'{' => Err(format!("TypeError(float() argument must be a string or a real number: {})", t)),
        _ => t.trim().parse::<f64>().map_err(|e| e.to_string()),
    }
}

/// Python int(x): integer, float (truncated) or integer string.
pub fn to_i64(v: &RawValue) -> Result<i64, String> {
    let t = v.get().trim();
    match first_byte(t) {
        b'"' => {
            let s = as_str(v)?;
            s.trim().parse::<i64>().map_err(|_| format!("ValueError(invalid literal for int() with base 10: {:?})", s))
        }
        b't' => Ok(1),
        b'f' => Ok(0),
        b'n' | b'[' | b'{' => Err(format!("TypeError(int() argument must be a string or a real number: {})", t)),
        _ => {
            if t.bytes().any(|c| c == b'.' || c == b'e' || c == b'E') {
                let f = t.parse::<f64>().map_err(|e| e.to_string())?;
                if !f.is_finite() {
                    return Err("OverflowError(cannot convert float infinity to integer)".into());
                }
                Ok(f.trunc() as i64)
            } else {
                t.parse::<i64>().map_err(|e| e.to_string())
            }
        }
    }
}

/// Python bool(x).
pub fn truthy(v: &RawValue) -> bool {
    let t = v.get().trim();
    match first_byte(t) {
        b't' => true,
        b'f' | b'n' => false,
        b'"' => t.len() > 2,
        b'[' | b'{' => t[1..t.len() - 1].trim().len() > 0,
        _ => t.parse::<f64>().map(|x| x != 0.0).unwrap_or(true),
    }
}

/// [(float(p), float(q)) for p, q in raw]
pub fn levels(v: &RawValue) -> Result<Vec<(f64, f64)>, String> {
    let raw: Vec<(&RawValue, &RawValue)> = serde_json::from_str(v.get()).map_err(|e| format!("ValueError({})", e))?;
    let mut out = Vec::with_capacity(raw.len());
    for (p, q) in raw {
        out.push((to_f64(p)?, to_f64(q)?));
    }
    Ok(out)
}

fn none_int() -> String {
    "TypeError(\"int() argument must be a string, a bytes-like object or a real number, not 'NoneType'\")".to_string()
}

fn us(v: &RawValue) -> Result<i64, String> {
    Ok(to_i64(v)?.wrapping_mul(1000))
}

/// parse_message + binance_from_ws in one pass. `recv_us` = time.time_ns() // 1000 taken before
/// the parse.
pub fn parse_message(raw: &str, recv_us: i64) -> Result<Parsed, String> {
    if first_byte(raw) != b'{' {
        // Python: valid JSON that is not an object is ignored; invalid JSON raises
        return match serde_json::from_str::<serde::de::IgnoredAny>(raw) {
            Ok(_) => Ok(Parsed::Ignored),
            Err(e) => Err(format!("JSONDecodeError({})", e)),
        };
    }
    let outer: Fields = match serde_json::from_str(raw) {
        Ok(f) => f,
        Err(e) => return slow_path(raw, e),
    };
    let d: Fields = match outer.data {
        None => outer,
        Some(inner) => *inner,
    };
    let e = match d.e {
        Some(v) if first_byte(v.get()) == b'"' => as_str(v)?,
        _ => return Ok(Parsed::Ignored),
    };
    let sym: Cow<str> = match d.s {
        Some(v) if first_byte(v.get()) == b'"' => as_str(v)?,
        Some(v) => Cow::Owned(v.get().to_string()),
        None => Cow::Borrowed("None"),
    };
    match e.as_ref() {
        // Fields are read in the order parse.py evaluates them, so a missing key raises the same KeyError.
        "bookTicker" => {
            let e_raw = d.big_e.or(d.big_t);
            let t_raw = d.big_t.or(e_raw);
            let e_us = us(e_raw.ok_or_else(none_int)?)?;
            let u = to_i64(req(d.u, "u")?)?;
            let bid_px = to_f64(req(d.b, "b")?)?;
            let bid_qty = to_f64(req(d.big_b, "B")?)?;
            let ask_px = to_f64(req(d.a, "a")?)?;
            let ask_qty = to_f64(req(d.big_a, "A")?)?;
            let t_us = us(t_raw.ok_or_else(none_int)?)?;
            Ok(Parsed::Market(event::book_ticker(&sym, u, bid_px, bid_qty, ask_px, ask_qty, t_us, e_us)))
        }
        "aggTrade" => {
            let e_us = us(req(d.big_e, "E")?)?;
            let agg = to_i64(req(d.a, "a")?)?;
            let price = to_f64(req(d.p, "p")?)?;
            let qty = to_f64(req(d.q, "q")?)?;
            let first = to_i64(req(d.f, "f")?)?;
            let last = to_i64(req(d.l, "l")?)?;
            let maker = truthy(req(d.m, "m")?);
            let t_us = us(req(d.big_t, "T")?)?;
            Ok(Parsed::Market(event::agg_trade(&sym, agg, price, qty, first, last, maker, t_us, e_us)))
        }
        "markPriceUpdate" => {
            let mark = to_f64(req(d.p, "p")?)?;
            let index = to_f64(req(d.i, "i")?)?;
            let est = to_f64(req(d.big_p, "P")?)?;
            let funding = to_f64(req(d.r, "r")?)?;
            let next_us = us(req(d.big_t, "T")?)?;
            let e_ms = to_i64(req(d.big_e, "E")?)?;
            Ok(Parsed::Market(event::mark_price(&sym, e_ms, mark, index, est, funding, next_us)))
        }
        "depthUpdate" => {
            let ev = DepthEvent {
                t_ms: to_i64(req(d.big_t, "T")?)?,
                e_ms: to_i64(req(d.big_e, "E")?)?,
                first_id: to_i64(req(d.big_u, "U")?)?,
                last_id: to_i64(req(d.u, "u")?)?,
                prev_id: to_i64(req(d.pu, "pu")?)?,
                bids: levels(req(d.b, "b")?)?,
                asks: levels(req(d.a, "a")?)?,
                recv_us,
            };
            Ok(Parsed::Depth(sym.into_owned(), ev))
        }
        "forceOrder" => {
            let raw_o = req(d.o, "o")?;
            if first_byte(raw_o.get()) != b'{' {
                return Err(format!("TypeError(o is not an object: {})", raw_o.get()));
            }
            let o: OrderFields = serde_json::from_str(raw_o.get()).map_err(|e| format!("ValueError({})", e))?;
            let e_ms = to_i64(req(d.big_e, "E")?)?;
            let osym = text(req(o.s, "s")?)?;
            let side = text(req(o.big_s, "S")?)?;
            let otype = text(req(o.o, "o")?)?;
            let tif = text(req(o.f, "f")?)?;
            let qty = to_f64(req(o.q, "q")?)?;
            let price = to_f64(req(o.p, "p")?)?;
            let avg = to_f64(req(o.ap, "ap")?)?;
            let status = text(req(o.big_x, "X")?)?;
            let last = to_f64(req(o.l, "l")?)?;
            let filled = to_f64(req(o.z, "z")?)?;
            let t_ms = to_i64(req(o.big_t, "T")?)?;
            Ok(Parsed::Market(event::force_order(&osym, &side, &otype, &tif, qty, price, avg, &status, last, filled, t_ms, e_ms)))
        }
        // tradingSession: e names the underlying market (EquityUpdate, CommodityUpdate, FXUpdate,
        // KR_/HK_/CN_/TW_EquityUpdate, ...), no symbol; any such *Update with t/T/S is accepted so a
        // market Binance adds later is collected too.
        m if d.s.is_none() && d.big_s.is_some() && d.t.is_some() && m.ends_with("Update") => {
            let e_ms = to_i64(req(d.big_e, "E")?)?;
            let start = to_i64(req(d.t, "t")?)?;
            let end = to_i64(req(d.big_t, "T")?)?;
            let st = text(req(d.big_s, "S")?)?;
            Ok(Parsed::Global(event::trading_session(m, &st, start, end, e_ms)))
        }
        _ => Ok(Parsed::Ignored),
    }
}

/// The one-pass parse failed: invalid JSON, or a "data" that is not an object (Python ignores the
/// message then), or a field of an unexpected JSON type.
fn slow_path(raw: &str, err: serde_json::Error) -> Result<Parsed, String> {
    #[derive(Deserialize)]
    struct Wrapper<'a> {
        #[serde(borrow, default)]
        data: Option<&'a RawValue>,
    }
    let w: Wrapper = serde_json::from_str(raw).map_err(|_| format!("JSONDecodeError({})", err))?;
    match w.data {
        Some(rv) if first_byte(rv.get()) != b'{' => Ok(Parsed::Ignored),
        _ => Err(format!("JSONDecodeError({})", err)),
    }
}

/// REST /fapi/v1/depth response.
#[derive(Clone, Debug, PartialEq)]
pub struct Snapshot {
    pub last_update_id: i64,
    pub t_ms: Option<i64>,
    pub e_ms: Option<i64>,
    pub bids: Vec<(f64, f64)>,
    pub asks: Vec<(f64, f64)>,
}

#[derive(Deserialize)]
struct SnapFields<'a> {
    #[serde(borrow, default, rename = "lastUpdateId")]
    last_update_id: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "T")]
    big_t: Option<&'a RawValue>,
    #[serde(borrow, default, rename = "E")]
    big_e: Option<&'a RawValue>,
    #[serde(borrow, default)]
    bids: Option<&'a RawValue>,
    #[serde(borrow, default)]
    asks: Option<&'a RawValue>,
}

fn opt_ms(v: Option<&RawValue>) -> Result<Option<i64>, String> {
    match v {
        None => Ok(None),
        Some(x) if x.get().trim() == "null" => Ok(None),
        Some(x) => to_i64(x).map(Some),
    }
}

pub fn parse_snapshot(body: &str) -> Result<Snapshot, String> {
    let f: SnapFields = serde_json::from_str(body).map_err(|e| format!("JSONDecodeError({})", e))?;
    Ok(Snapshot {
        last_update_id: to_i64(req(f.last_update_id, "lastUpdateId")?)?,
        t_ms: opt_ms(f.big_t)?,
        e_ms: opt_ms(f.big_e)?,
        bids: levels(req(f.bids, "bids")?)?,
        asks: levels(req(f.asks, "asks")?)?,
    })
}

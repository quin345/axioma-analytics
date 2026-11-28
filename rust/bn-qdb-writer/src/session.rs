//! bn_trading_session stores changes only. The collector publishes the `tradingSession` stream as
//! it comes (one message per market per second); the writer keeps the last STORED session per
//! market (session_type, start, end) and acks without writing every message that repeats it.
//!
//! State: updated only after the message produced a row in the batch. A batch that fails to write
//! ends the process (service::complete), so no state survives a lost write; at start-up the state is
//! seeded from the table (`seed_query`, LATEST ON ts PARTITION BY market), so a restart does not write
//! the current sessions again. If the seed query fails the writer starts empty: at most one extra row
//! per market. Not applied by the parity dumps (tools::dump_text), which mirror the stateless Python
//! row builders.

use crate::envelope::{Env, MsgType};
use crate::json::py_str;
use std::collections::HashMap;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Session {
    pub session_type: String,
    pub start_us: i128,
    pub end_us: i128,
}

#[derive(Default, Debug)]
pub struct SessionDedupe {
    last: HashMap<String, Session>,
}

impl SessionDedupe {
    /// (market, session) of a binance.trading_session envelope. None for any other type, or when the
    /// fields are not the expected scalars: the row builder then decides (BAD, or a row as Python writes it).
    pub fn key(env: &Env) -> Option<(String, Session)> {
        if env.ty != MsgType::TradingSession {
            return None;
        }
        let p = &env.payload;
        let market = py_str(p.market.get()?).ok().flatten()?.into_owned();
        let session_type = py_str(p.session_type.get()?).ok().flatten()?.into_owned();
        let start_us = p.start_ts.get()?.as_int()?;
        let end_us = p.end_ts.get()?.as_int()?;
        Some((market, Session { session_type, start_us, end_us }))
    }

    /// True when this is the session last stored for the market (the message is not written).
    pub fn unchanged(&self, k: &(String, Session)) -> bool {
        self.last.get(&k.0) == Some(&k.1)
    }

    pub fn record(&mut self, k: (String, Session)) {
        self.last.insert(k.0, k.1);
    }

    pub fn len(&self) -> usize {
        self.last.len()
    }

    pub fn is_empty(&self) -> bool {
        self.last.is_empty()
    }

    /// The newest stored row per market, start/end as microseconds.
    pub fn seed_query(table: &str) -> String {
        format!(
            "SELECT market, session_type, cast(start_ts AS LONG) start_us, cast(end_ts AS LONG) end_us FROM {} LATEST ON ts PARTITION BY market",
            table
        )
    }

    /// Load the /exec answer of seed_query; returns the number of markets seeded. Rows with a null
    /// field are skipped.
    pub fn seed(&mut self, body: &serde_json::Value) -> Result<usize, String> {
        if let Some(e) = body.get("error") {
            return Err(e.to_string());
        }
        let rows = body.get("dataset").and_then(|d| d.as_array()).ok_or("no dataset in the answer")?;
        let mut n = 0;
        for r in rows {
            let (Some(m), Some(st), Some(a), Some(b)) = (
                r.get(0).and_then(|v| v.as_str()),
                r.get(1).and_then(|v| v.as_str()),
                r.get(2).and_then(|v| v.as_i64()),
                r.get(3).and_then(|v| v.as_i64()),
            ) else {
                continue;
            };
            self.record((m.to_string(), Session { session_type: st.to_string(), start_us: a as i128, end_us: b as i128 }));
            n += 1;
        }
        Ok(n)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::envelope::decode;

    const NOW: i128 = 1_795_184_800_000_000;

    fn env(market: &str, st: &str, start: i64, end: i64, e_ms: i64) -> String {
        let p = serde_json::json!({"market": market, "session_type": st, "start_ts": start, "end_ts": end});
        serde_json::json!({"v": 1, "type": "binance.trading_session", "sv": 1, "key": format!("{}:{}", market, e_ms),
            "src": "binance-collector@XAUUSDT", "run": "r", "pseq": 1, "ts_exch": e_ms * 1000, "ts_event": e_ms * 1000,
            "ts_recv": e_ms * 1000 + 50, "ts_pub": e_ms * 1000 + 60, "payload": p})
        .to_string()
    }

    #[test]
    fn changes_only_per_market() {
        let mut d = SessionDedupe::default();
        let mut stored = Vec::new();
        let msgs = [
            env("EquityUpdate", "PRE_MARKET", 1, 2, 1795184745000),
            env("EquityUpdate", "PRE_MARKET", 1, 2, 1795184746000),       // repeat
            env("CommodityUpdate", "PRE_MARKET", 1, 2, 1795184746000),    // other market, same session
            env("EquityUpdate", "REGULAR", 2, 3, 1795184747000),          // change of type
            env("EquityUpdate", "REGULAR", 2, 3, 1795184748000),          // repeat
            env("EquityUpdate", "REGULAR", 2, 4, 1795184749000),          // end moved: a change
            env("CommodityUpdate", "PRE_MARKET", 1, 2, 1795184750000),    // repeat
            env("EquityUpdate", "PRE_MARKET", 1, 2, 1795184751000),       // back to an older session: a change
        ];
        for (i, m) in msgs.iter().enumerate() {
            let e = decode(m.as_bytes(), NOW).unwrap();
            let k = SessionDedupe::key(&e).unwrap();
            if !d.unchanged(&k) {
                stored.push(i);
                d.record(k);
            }
        }
        assert_eq!(stored, vec![0, 2, 3, 5, 7]);
        assert_eq!(d.len(), 2);
    }

    #[test]
    fn other_types_and_odd_fields_are_not_filtered() {
        let e = env("EquityUpdate", "REGULAR", 1, 2, 1795184745000);
        let odd = e.replace("\"start_ts\":1", "\"start_ts\":\"1\"");
        assert!(SessionDedupe::key(&decode(odd.as_bytes(), NOW).unwrap()).is_none());
        let bt = r#"{"v":1,"type":"binance.book_ticker","sv":1,"key":"K","src":"s","run":"r","pseq":3,"ts_exch":1795184745636000,"ts_event":null,"ts_recv":1795184745700123,"ts_pub":1795184745700273,"payload":{"symbol":"XAUUSDT","update_id":1}}"#;
        assert!(SessionDedupe::key(&decode(bt.as_bytes(), NOW).unwrap()).is_none());
    }

    #[test]
    fn seed_from_questdb_answer() {
        let mut d = SessionDedupe::default();
        let body = serde_json::json!({"query": "x", "columns": [], "dataset": [
            ["EquityUpdate", "REGULAR", 1795132800000000i64, 1795219200000000i64],
            ["FXUpdate", null, 1, 2],
            ["CommodityUpdate", "NO_TRADING", 5, 6]], "count": 3});
        assert_eq!(d.seed(&body).unwrap(), 2);
        let raw = env("EquityUpdate", "REGULAR", 1795132800000000, 1795219200000000, 1795184745000);
        let e = decode(raw.as_bytes(), NOW).unwrap();
        assert!(d.unchanged(&SessionDedupe::key(&e).unwrap()));
        assert!(d.seed(&serde_json::json!({"error": "table does not exist"})).is_err());
        assert!(SessionDedupe::seed_query("bn_trading_session").ends_with("FROM bn_trading_session LATEST ON ts PARTITION BY market"));
    }
}

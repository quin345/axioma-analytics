//! The QuestDB write: one ILP/HTTP request per table and QDB_BATCH_ROWS chunk, each table sorted
//! by its designated timestamp (stable), 4xx bisected down to the offending rows, which are
//! dropped and counted (`bad_rows`); anything else (5xx, timeouts, refused) is an error and the
//! batch is retried as a whole. Mirrors `QdbSink.write_rows` / `_write_chunk`.

use crate::rows::Batch;
use std::collections::BTreeMap;
use std::time::Duration;

/// `send(body) -> (status, text)`; Err = transport failure.
pub trait IlpSend {
    fn send(&mut self, body: &[u8]) -> Result<(u16, String), String>;
}

#[derive(Default, Debug, Clone)]
pub struct WriteStats {
    pub rows: u64,
    pub requests: u64,
    pub bad_rows: u64,
    pub write_errors: u64,
    pub commits: BTreeMap<String, u64>,
    pub rows_by_table: BTreeMap<String, u64>,
}

impl WriteStats {
    pub fn merge(&mut self, o: &WriteStats) {
        self.rows += o.rows;
        self.requests += o.requests;
        self.bad_rows += o.bad_rows;
        self.write_errors += o.write_errors;
        for (k, v) in &o.commits {
            *self.commits.entry(k.clone()).or_default() += v;
        }
        for (k, v) in &o.rows_by_table {
            *self.rows_by_table.entry(k.clone()).or_default() += v;
        }
    }
}

/// The requests of one batch: (table index, line indices sorted by ts) per chunk. `next` is
/// the first chunk not yet confirmed, so a retry resumes there (the tables dedup anyway).
pub struct Plan {
    pub chunks: Vec<(usize, Vec<u32>)>,
    pub next: usize,
}

pub fn plan(b: &Batch, chunk_rows: usize) -> Plan {
    let mut chunks = Vec::new();
    for (ti, t) in b.tables.iter().enumerate() {
        if t.lines.is_empty() {
            continue;
        }
        let mut idx: Vec<u32> = (0..t.lines.len() as u32).collect();
        // stable: equal ts keep arrival order (Python list.sort)
        idx.sort_by_key(|&i| t.lines[i as usize].at);
        for c in idx.chunks(chunk_rows.max(1)) {
            chunks.push((ti, c.to_vec()));
        }
    }
    Plan { chunks, next: 0 }
}

/// Write the remaining chunks of `plan`; Err leaves `plan.next` at the failed chunk.
pub fn execute(b: &Batch, plan: &mut Plan, sink: &mut dyn IlpSend, st: &mut WriteStats, body: &mut Vec<u8>) -> Result<(), String> {
    while plan.next < plan.chunks.len() {
        let (ti, ref idx) = plan.chunks[plan.next];
        write_chunk(b, ti, idx, sink, st, body)?;
        plan.next += 1;
    }
    Ok(())
}

fn write_chunk(b: &Batch, ti: usize, idx: &[u32], sink: &mut dyn IlpSend, st: &mut WriteStats, body: &mut Vec<u8>) -> Result<(), String> {
    if idx.is_empty() {
        return Ok(());
    }
    let t = &b.tables[ti];
    body.clear();
    for &i in idx {
        body.extend_from_slice(t.line(i as usize));
    }
    let (code, text) = match sink.send(body) {
        Ok(r) => r,
        Err(e) => {
            st.write_errors += 1;
            return Err(format!("questdb write failed: {}", e));
        }
    };
    st.requests += 1;
    if code == 200 || code == 204 {
        st.rows += idx.len() as u64;
        *st.commits.entry(t.name.clone()).or_default() += 1;
        *st.rows_by_table.entry(t.name.clone()).or_default() += idx.len() as u64;
        return Ok(());
    }
    if (400..500).contains(&code) {
        if idx.len() == 1 {
            st.bad_rows += 1;
            crate::log::error(&format!(
                "questdb rejected a row, skipped: status={} body={} table={} ts={}",
                code,
                text,
                t.name,
                t.lines[idx[0] as usize].at
            ));
            return Ok(());
        }
        let mid = idx.len() / 2;
        write_chunk(b, ti, &idx[..mid], sink, st, body)?;
        write_chunk(b, ti, &idx[mid..], sink, st, body)?;
        return Ok(());
    }
    st.write_errors += 1;
    Err(format!("questdb write error: status={} body={}", code, text))
}

/// ILP over HTTP: POST {base}/write?precision=u (QuestDB answers 204 after the rows are
/// committed to the WAL; one request = one transaction per table).
pub struct HttpIlp {
    agent: ureq::Agent,
    url: String,
}

impl HttpIlp {
    pub fn new(base: &str, timeout: Duration) -> HttpIlp {
        HttpIlp { agent: agent(timeout), url: format!("{}/write?precision=u", base) }
    }
}

pub fn agent(timeout: Duration) -> ureq::Agent {
    ureq::Agent::config_builder()
        .http_status_as_error(false)
        .timeout_global(Some(timeout))
        .build()
        .into()
}

impl IlpSend for HttpIlp {
    fn send(&mut self, body: &[u8]) -> Result<(u16, String), String> {
        let mut r = self
            .agent
            .post(&self.url)
            .header("Content-Type", "text/plain")
            .send(body)
            .map_err(|e| e.to_string())?;
        let code = r.status().as_u16();
        let text = if code == 204 { String::new() } else { r.body_mut().read_to_string().unwrap_or_default() };
        Ok((code, text.chars().take(300).collect()))
    }
}

/// GET {base}/exec?query=... -> JSON body.
pub fn exec(agent: &ureq::Agent, base: &str, sql: &str) -> Result<serde_json::Value, String> {
    let mut r = agent.get(&format!("{}/exec", base)).query("query", sql).call().map_err(|e| e.to_string())?;
    let text = r.body_mut().read_to_string().map_err(|e| e.to_string())?;
    serde_json::from_str(&text).map_err(|e| format!("bad /exec answer ({}): {}", e, text.chars().take(200).collect::<String>()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::rows::{event_row, Names, DP_WRITER_EVENT};

    /// Records bodies; rejects any body containing "BAD" with 400, fails while `down`.
    pub struct Fake {
        pub bodies: Vec<String>,
        pub down: bool,
    }
    impl IlpSend for Fake {
        fn send(&mut self, body: &[u8]) -> Result<(u16, String), String> {
            if self.down {
                return Err("connection refused".into());
            }
            let s = String::from_utf8(body.to_vec()).unwrap();
            self.bodies.push(s.clone());
            Ok(if s.contains("BAD") { (400, "{\"message\":\"bad\"}".into()) } else { (204, String::new()) })
        }
    }

    fn batch(details: &[(&str, i128)]) -> Batch {
        let names = Names::new("", "");
        let mut b = Batch::default();
        for (d, at) in details {
            event_row(&mut b, &names, "k", d, *at);
        }
        b
    }

    #[test]
    fn sorted_by_ts_stable_and_chunked() {
        let b = batch(&[("a", 3), ("b", 1), ("c", 3), ("d", 2), ("e", 1)]);
        let mut p = plan(&b, 2);
        let mut f = Fake { bodies: vec![], down: false };
        let mut st = WriteStats::default();
        execute(&b, &mut p, &mut f, &mut st, &mut Vec::new()).unwrap();
        let order: Vec<String> = f.bodies.iter().map(|s| s.lines().map(|l| l.split('"').nth(1).unwrap().to_string()).collect::<Vec<_>>().join("")).collect();
        assert_eq!(order, vec!["be", "da", "c"]);
        assert_eq!(st.rows, 5);
        assert_eq!(st.commits["dp_writer_event"], 3);
        let _ = DP_WRITER_EVENT;
    }

    #[test]
    fn bisects_4xx_to_the_bad_row() {
        let b = batch(&[("a", 1), ("BAD", 2), ("c", 3), ("d", 4)]);
        let mut p = plan(&b, 100);
        let mut f = Fake { bodies: vec![], down: false };
        let mut st = WriteStats::default();
        execute(&b, &mut p, &mut f, &mut st, &mut Vec::new()).unwrap();
        assert_eq!(st.bad_rows, 1);
        assert_eq!(st.rows, 3);
    }

    #[test]
    fn transport_errors_fail_and_resume() {
        let b = batch(&[("a", 1), ("b", 2), ("c", 3)]);
        let mut p = plan(&b, 1);
        let mut f = Fake { bodies: vec![], down: true };
        let mut st = WriteStats::default();
        assert!(execute(&b, &mut p, &mut f, &mut st, &mut Vec::new()).is_err());
        assert_eq!((p.next, st.write_errors), (0, 1));
        f.down = false;
        execute(&b, &mut p, &mut f, &mut st, &mut Vec::new()).unwrap();
        assert_eq!(f.bodies.len(), 3);
    }
}

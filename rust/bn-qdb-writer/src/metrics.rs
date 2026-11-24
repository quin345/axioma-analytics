//! Counters and last-value gauges (dataplane/metrics.py), snapshot as sorted JSON.

use serde_json::{Map, Value};
use std::collections::BTreeMap;

#[derive(Default, Debug, Clone)]
pub struct Metrics {
    c: BTreeMap<String, i64>,
    g: BTreeMap<String, Value>,
}

impl Metrics {
    pub fn inc(&mut self, name: &str, n: i64) {
        if let Some(v) = self.c.get_mut(name) {
            *v += n;
        } else {
            self.c.insert(name.to_string(), n);
        }
    }
    pub fn set<V: Into<Value>>(&mut self, name: &str, v: V) {
        self.g.insert(name.to_string(), v.into());
    }
    pub fn get(&self, name: &str) -> i64 {
        self.c.get(name).copied().unwrap_or(0)
    }
    pub fn gauge(&self, name: &str) -> Option<&Value> {
        self.g.get(name)
    }
    pub fn snapshot(&self) -> Map<String, Value> {
        let mut all: BTreeMap<String, Value> = self.c.iter().map(|(k, v)| (k.clone(), Value::from(*v))).collect();
        for (k, v) in &self.g {
            all.insert(k.clone(), v.clone());
        }
        all.into_iter().collect()
    }
}

/// Round to `d` decimals (Python round(x, d) for display).
pub fn round(x: f64, d: i32) -> f64 {
    let p = 10f64.powi(d);
    (x * p).round() / p
}

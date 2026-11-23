//! Gap detection by (src, run, pseq): a port of `dataplane/gaps.py` (GapTracker) and
//! `dataplane/qdb_writer.py` (GapReporter, the grace period before a gap is reported).

use std::collections::{BTreeSet, HashMap};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Obs {
    First,
    Ok,
    /// newly missing range lo..=hi
    Gap(i128, i128),
    Late,
    Dup,
}

struct St {
    next: i128,
    missing: Vec<(i128, i128)>, // sorted, disjoint
    received: u64,
}

pub struct GapTracker {
    s: HashMap<String, HashMap<String, St>>,
    pub max_ranges: usize,
    pub evicted: u64,
}

impl Default for GapTracker {
    fn default() -> Self {
        GapTracker { s: HashMap::new(), max_ranges: 10_000, evicted: 0 }
    }
}

impl GapTracker {
    pub fn observe(&mut self, src: &str, run: &str, pseq: i128) -> Obs {
        let runs = match self.s.get_mut(src) {
            Some(r) => r,
            None => self.s.entry(src.to_string()).or_default(),
        };
        let st = match runs.get_mut(run) {
            Some(st) => st,
            None => {
                runs.insert(run.to_string(), St { next: pseq + 1, missing: Vec::new(), received: 1 });
                return Obs::First;
            }
        };
        let nxt = st.next;
        if pseq == nxt {
            st.next = nxt + 1;
            st.received += 1;
            return Obs::Ok;
        }
        if pseq > nxt {
            st.missing.push((nxt, pseq - 1));
            if st.missing.len() > self.max_ranges {
                st.missing.remove(0);
                self.evicted += 1;
            }
            st.next = pseq + 1;
            st.received += 1;
            return Obs::Gap(nxt, pseq - 1);
        }
        // bisect_right(missing, [pseq, inf]) - 1: the last range with lo <= pseq
        let i = st.missing.partition_point(|r| r.0 <= pseq);
        if i > 0 {
            let i = i - 1;
            let (lo, hi) = st.missing[i];
            if lo <= pseq && pseq <= hi {
                st.missing.remove(i);
                let mut j = i;
                if lo < pseq {
                    st.missing.insert(j, (lo, pseq - 1));
                    j += 1;
                }
                if pseq < hi {
                    st.missing.insert(j, (pseq + 1, hi));
                }
                st.received += 1;
                return Obs::Late;
            }
        }
        Obs::Dup
    }

    /// Messages still missing: (src, run, lo, hi).
    pub fn missing(&self) -> Vec<(String, String, i128, i128)> {
        let mut out = Vec::new();
        for (src, runs) in &self.s {
            for (run, st) in runs {
                for &(lo, hi) in &st.missing {
                    out.push((src.clone(), run.clone(), lo, hi));
                }
            }
        }
        out
    }

    pub fn open_count(&self) -> usize {
        self.s.values().flat_map(|r| r.values()).map(|st| st.missing.len()).sum()
    }

    pub fn missing_count(&self) -> i128 {
        let open: i128 = self
            .s
            .values()
            .flat_map(|r| r.values())
            .flat_map(|st| st.missing.iter())
            .map(|(lo, hi)| hi - lo + 1)
            .sum();
        open + self.evicted as i128
    }

    pub fn received(&self, src: &str, run: &str) -> u64 {
        self.s.get(src).and_then(|r| r.get(run)).map(|st| st.received).unwrap_or(0)
    }

    pub fn reset(&mut self) {
        self.s.clear();
    }
}

type GapKey = (String, String, i128, i128);

/// Reports a gap only once it stayed open for `grace_s` (a producer retry can deliver a message
/// after later ones: first a gap, then late, which is not a loss).
pub struct GapReporter {
    pub tracker: GapTracker,
    pub grace_s: f64,
    seen: HashMap<GapKey, f64>,
    reported: HashMap<(String, String), Vec<(i128, i128)>>,
}

impl GapReporter {
    pub fn new(grace_s: f64) -> Self {
        GapReporter { tracker: GapTracker::default(), grace_s, seen: HashMap::new(), reported: HashMap::new() }
    }

    pub fn observe(&mut self, src: &str, run: &str, pseq: i128, now: f64) -> Obs {
        let r = self.tracker.observe(src, run, pseq);
        if let Obs::Gap(lo, hi) = r {
            self.seen.insert((src.to_string(), run.to_string(), lo, hi), now);
        }
        r
    }

    /// Gaps open for >= grace_s and not reported before, sorted.
    pub fn due(&mut self, now: f64) -> Vec<GapKey> {
        let cur: BTreeSet<GapKey> = self.tracker.missing().into_iter().collect();
        self.seen.retain(|k, _| cur.contains(k));
        let mut out = Vec::new();
        for k in cur {
            let t = *self.seen.entry(k.clone()).or_insert(now);
            if now - t < self.grace_s {
                continue;
            }
            let (src, run, lo, hi) = &k;
            let rep = self.reported.entry((src.clone(), run.clone())).or_default();
            if rep.iter().any(|&(a, b)| a <= *lo && *hi <= b) {
                continue;
            }
            rep.push((*lo, *hi));
            out.push(k);
        }
        out
    }

    pub fn open_count(&self) -> usize {
        self.tracker.open_count()
    }

    /// Forget everything (after a lag-cap skip the hole is recorded as a skip, not as gaps).
    pub fn reset(&mut self) {
        self.tracker.reset();
        self.seen.clear();
        self.reported.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tracker_matches_python_semantics() {
        // dataplane/tests/test_gaps.py scenarios
        let mut g = GapTracker::default();
        assert_eq!(g.observe("a", "r", 0), Obs::First);
        assert_eq!(g.observe("a", "r", 1), Obs::Ok);
        assert_eq!(g.observe("a", "r", 5), Obs::Gap(2, 4));
        assert_eq!(g.missing(), vec![("a".into(), "r".into(), 2, 4)]);
        assert_eq!(g.observe("a", "r", 3), Obs::Late);
        assert_eq!(g.missing(), vec![("a".into(), "r".into(), 2, 2), ("a".into(), "r".into(), 4, 4)]);
        assert_eq!(g.observe("a", "r", 3), Obs::Dup);
        assert_eq!(g.observe("a", "r", 1), Obs::Dup);
        assert_eq!(g.observe("a", "r", 2), Obs::Late);
        assert_eq!(g.observe("a", "r", 4), Obs::Late);
        assert!(g.missing().is_empty());
        assert_eq!(g.received("a", "r"), 6);
        assert_eq!(g.observe("a", "r2", 7), Obs::First); // a new run starts fresh
        assert_eq!(g.missing_count(), 0);
    }

    #[test]
    fn tracker_evicts_oldest_ranges() {
        let mut g = GapTracker { max_ranges: 2, ..Default::default() };
        g.observe("a", "r", 0);
        g.observe("a", "r", 2);
        g.observe("a", "r", 4);
        g.observe("a", "r", 6);
        assert_eq!(g.evicted, 1);
        assert_eq!(g.missing().len(), 2);
        assert_eq!(g.missing()[0].2, 3);
        assert_eq!(g.missing_count(), 3);
    }

    #[test]
    fn reporter_waits_for_the_grace_period_and_reports_once() {
        let mut r = GapReporter::new(30.0);
        r.observe("a", "r", 0, 0.0);
        r.observe("a", "r", 10, 0.0);
        assert!(r.due(10.0).is_empty());
        assert_eq!(r.due(31.0), vec![("a".into(), "r".into(), 1, 9)]);
        assert!(r.due(100.0).is_empty()); // reported once
        // a late message splits the range: the parts are covered by the reported one
        r.observe("a", "r", 5, 101.0);
        assert!(r.due(200.0).is_empty());
        // filled before the grace period: never reported
        r.observe("a", "r", 20, 300.0);
        for p in 11..20 {
            r.observe("a", "r", p, 301.0);
        }
        assert!(r.due(400.0).is_empty());
        assert_eq!(r.open_count(), 2);
        r.reset();
        assert_eq!(r.open_count(), 0);
    }
}

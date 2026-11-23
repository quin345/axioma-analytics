//! aggregate.py build_aggregate: the derived fields of one depth record, computed on cTrader's raw
//! integers with Python's int semantics (exact sums, correctly rounded true division, float(int)).

use crate::book::Level;
use crate::pynum::true_div;

/// The numeric fields of the record (aggregate.py), in record order. None is JSON null.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Agg {
    pub total_bid: f64,
    pub total_ask: f64,
    pub best_bid: Option<f64>,
    pub best_ask: Option<f64>,
    pub imbalance: f64,
    pub imbalance_ratio: Option<f64>,
    pub vwap_bid: Option<f64>,
    pub vwap_ask: Option<f64>,
    pub vwap_spread: Option<f64>,
    pub rel_spread: Option<f64>,
    pub rel_vwap_spread: Option<f64>,
}

/// Exact sum; sizes and prices are u64, their products and sums fit i128 for any real book
/// (Python ints never overflow: an overflow here would need ~2^64 levels of 2^64 x 2^63).
fn sum_sizes(levels: &[Level]) -> i128 {
    levels.iter().map(|&(_, s)| s as i128).sum()
}

fn sum_notional(levels: &[Level]) -> i128 {
    levels.iter().map(|&(p, s)| (p as i128) * (s as i128)).sum()
}

/// _vwap: None for an empty (zero-size) side.
fn vwap(levels: &[Level], total: i128) -> Option<f64> {
    if total == 0 {
        None
    } else {
        Some(true_div(sum_notional(levels), total))
    }
}

/// _safe_div(a, b) with a float b (b == 0 -> None).
fn safe_div_f(a: Option<f64>, b: Option<f64>) -> Option<f64> {
    match (a, b) {
        (Some(a), Some(b)) if b != 0.0 => Some(a / b),
        _ => None,
    }
}

pub fn build_aggregate(bids: &[Level], asks: &[Level]) -> Agg {
    let total_bid = sum_sizes(bids);
    let total_ask = sum_sizes(asks);
    let best_bid = bids.first().map(|l| l.0 as i128);
    let best_ask = asks.first().map(|l| l.0 as i128);
    let vwap_bid = vwap(bids, total_bid);
    let vwap_ask = vwap(asks, total_ask);
    let imbalance = total_bid - total_ask;
    let denom = total_bid + total_ask;
    let imbalance_ratio = if denom == 0 { None } else { Some(true_div(imbalance, denom)) };
    let vwap_spread = match (vwap_ask, vwap_bid) {
        (Some(a), Some(b)) => Some(a - b),
        _ => None,
    };
    // _mid: (best_bid + best_ask) / 2, an int true division
    let mid = match (best_bid, best_ask) {
        (Some(b), Some(a)) => Some(true_div(b + a, 2)),
        _ => None,
    };
    // _diff(best_ask, best_bid) is an int; int / float converts the int with float() first
    let spread = match (best_ask, best_bid) {
        (Some(a), Some(b)) => Some((a - b) as f64),
        _ => None,
    };
    Agg {
        total_bid: total_bid as f64,
        total_ask: total_ask as f64,
        best_bid: best_bid.map(|x| x as f64),
        best_ask: best_ask.map(|x| x as f64),
        imbalance: imbalance as f64,
        imbalance_ratio,
        vwap_bid,
        vwap_ask,
        vwap_spread,
        rel_spread: safe_div_f(spread, mid),
        rel_vwap_spread: safe_div_f(vwap_spread, mid),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_and_one_sided_books() {
        let a = build_aggregate(&[], &[]);
        assert_eq!(a.total_bid, 0.0);
        assert_eq!(a.imbalance_ratio, None);
        assert_eq!(a.best_bid, None);
        assert_eq!(a.vwap_bid, None);
        let a = build_aggregate(&[(263015000, 500)], &[]);
        assert_eq!(a.best_bid, Some(263015000.0));
        assert_eq!(a.vwap_bid, Some(263015000.0));
        assert_eq!(a.imbalance_ratio, Some(1.0));
        assert_eq!(a.rel_spread, None);
    }

    #[test]
    fn zero_size_side_has_no_vwap() {
        let a = build_aggregate(&[(10, 0)], &[(11, 0)]);
        assert_eq!(a.vwap_bid, None);
        assert_eq!(a.imbalance_ratio, None);
        assert_eq!(a.best_bid, Some(10.0));
        assert_eq!(a.rel_spread, Some(1.0 / 10.5));
    }
}

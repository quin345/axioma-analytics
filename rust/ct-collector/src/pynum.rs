//! Python-exact numerics and datetime formatting used by the aggregate row.
//!
//! The collector works on cTrader's raw integers (prices x 1e5, sizes in cents), and Python does the
//! arithmetic on exact ints: `sum(price * size) / total` is an int / int true division, which CPython
//! rounds correctly (round-half-even on the exact quotient). [`true_div`] does the same on i128, so the
//! floats are bit-identical even when the operands exceed 2^53.

/// `a / b` for Python ints: the exact quotient rounded to the nearest double, ties to even.
/// `b` must not be 0 (callers check first, as aggregate.py's _safe_div / _vwap do).
pub fn true_div(a: i128, b: i128) -> f64 {
    assert!(b != 0, "true_div by zero");
    if a == 0 {
        return 0.0; // Python: 0 / -5 == 0.0 (an int zero has no sign)
    }
    let neg = (a < 0) != (b < 0);
    let q = udiv(a.unsigned_abs(), b.unsigned_abs());
    if neg {
        -q
    } else {
        q
    }
}

fn bitlen(x: u128) -> u32 {
    128 - x.leading_zeros()
}

/// Correctly rounded a / b for a, b > 0.
fn udiv(a: u128, b: u128) -> f64 {
    // fast path: both exact doubles, IEEE division is correctly rounded
    if a < (1u128 << 53) && b < (1u128 << 53) {
        return a as f64 / b as f64;
    }
    // value = (m + r / b) * 2^exp; extend m with quotient bits until it has at least 55 of them
    let mut m = a / b;
    let mut r = a % b;
    let mut exp: i32 = 0;
    while bitlen(m) < 55 {
        // next bit: 2r >= b, computed without overflowing (r < b)
        let bit = r >= b - r;
        r = if bit { r - (b - r) } else { r + r };
        m = (m << 1) | bit as u128;
        exp -= 1;
    }
    let sticky = r != 0;
    let drop = bitlen(m) - 53;
    let low = m & ((1u128 << drop) - 1);
    let half = 1u128 << (drop - 1);
    let mut mant = m >> drop;
    exp += drop as i32;
    if low > half || (low == half && (sticky || mant & 1 == 1)) {
        mant += 1;
        if mant == 1u128 << 53 {
            mant >>= 1;
            exp += 1;
        }
    }
    (mant as f64) * pow2(exp)
}

fn pow2(e: i32) -> f64 {
    // exact for the normal range (the quotients here are far from subnormal)
    f64::from_bits(((e + 1023) as u64) << 52)
}

/// Days since 1970-01-01 -> (year, month, day) (proleptic Gregorian; H. Hinnant's algorithm).
pub fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// A UTC datetime split like Python's datetime fields.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Utc {
    pub year: i64,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
    pub second: u32,
    pub micro: u32,
}

impl Utc {
    pub fn from_parts(secs: i64, micro: u32) -> Result<Utc, String> {
        let days = secs.div_euclid(86_400);
        let sod = secs.rem_euclid(86_400);
        let (year, month, day) = civil_from_days(days);
        if !(1..=9999).contains(&year) {
            return Err(format!("year {} is out of range", year));
        }
        Ok(Utc { year, month, day, hour: (sod / 3600) as u32, minute: (sod / 60 % 60) as u32, second: (sod % 60) as u32, micro })
    }

    /// datetime.fromtimestamp(t, tz=timezone.utc) for a float t: CPython's
    /// _PyTime_ObjectToTimeval with ROUND_HALF_EVEN (modf, x 1e6, round, carry).
    pub fn from_timestamp(t: f64) -> Result<Utc, String> {
        if !t.is_finite() {
            return Err("cannot convert float NaN/infinity to integer".into());
        }
        let mut intpart = t.trunc();
        let mut frac = (t - intpart) * 1e6;
        frac = frac.round_ties_even();
        if frac >= 1e6 {
            frac -= 1e6;
            intpart += 1.0;
        } else if frac < 0.0 {
            frac += 1e6;
            intpart -= 1.0;
        }
        if intpart.abs() > 1e15 {
            return Err("timestamp out of range for platform time_t".into());
        }
        Utc::from_parts(intpart as i64, frac as u32)
    }

    /// datetime.isoformat() of an aware UTC datetime.
    pub fn isoformat(&self) -> String {
        let mut s = format!(
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        );
        if self.micro != 0 {
            s.push_str(&format!(".{:06}", self.micro));
        }
        s.push_str("+00:00");
        s
    }

    /// strftime("%Y-%m-%d") (glibc: no zero padding of the year beyond what the number has).
    pub fn date(&self) -> String {
        format!("{}-{:02}-{:02}", self.year, self.month, self.day)
    }

    /// strftime("%Y-%m-%d %H:%M:%S UTC") (token_source.iso).
    pub fn seconds_utc(&self) -> String {
        format!("{}-{:02}-{:02} {:02}:{:02}:{:02} UTC", self.year, self.month, self.day, self.hour, self.minute, self.second)
    }
}

/// aggregate._iso_utc / _date_utc: datetime.fromtimestamp(ms / 1000, tz=utc). ms / 1000 is an int true
/// division in Python (correctly rounded), equal to the IEEE division for |ms| < 2^53.
pub fn utc_from_ms(ms: i64) -> Result<Utc, String> {
    Utc::from_timestamp(true_div(ms as i128, 1000))
}

/// bus_sink.iso_us: datetime.fromtimestamp(us // 1_000_000, tz=utc).replace(microsecond=us % 1_000_000)
pub fn iso_us(us: i64) -> String {
    match Utc::from_parts(us.div_euclid(1_000_000), us.rem_euclid(1_000_000) as u32) {
        Ok(u) => u.isoformat(),
        Err(_) => String::from("out of range"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_division_matches_known_python_values() {
        assert_eq!(true_div(1, 3), 1.0 / 3.0);
        assert_eq!(true_div(-1, 3), -1.0 / 3.0);
        assert_eq!(true_div(0, -7), 0.0);
        assert!(true_div(0, -7).is_sign_positive());
        // (2^60 + 1) / 3: Python gives 3.843071682022823e+17
        assert_eq!(true_div((1i128 << 60) + 1, 3), 3.843071682022823e17);
        // 10**30 / 7: Python gives 1.4285714285714285e+29
        assert_eq!(true_div(10i128.pow(30), 7), 1.4285714285714285e29);
        // tie to even: (2^54 + 2) / 2 = 2^53 + 1 -> 2^53 (even), (2^54 + 6) / 2 = 2^53 + 3 -> 2^53 + 4
        assert_eq!(true_div((1i128 << 54) + 2, 2), 9007199254740992.0);
        assert_eq!(true_div((1i128 << 54) + 6, 2), 9007199254740996.0);
        // just above a tie rounds up (sticky bit)
        assert_eq!(true_div((1i128 << 55) + 4 + 1, 4), 9007199254740994.0);
    }

    #[test]
    fn iso_formats() {
        assert_eq!(utc_from_ms(1795168801234).unwrap().isoformat(), "2026-11-20T10:00:01.234000+00:00");
        assert_eq!(utc_from_ms(1795168801234).unwrap().date(), "2026-11-20");
        assert_eq!(utc_from_ms(0).unwrap().isoformat(), "1970-01-01T00:00:00+00:00");
        assert_eq!(utc_from_ms(1795168801000).unwrap().isoformat(), "2026-11-20T10:00:01+00:00");
        assert_eq!(iso_us(1795184745700123), "2026-11-20T14:25:45.700123+00:00");
        assert_eq!(iso_us(1795184745000000), "2026-11-20T14:25:45+00:00");
        assert_eq!(Utc::from_timestamp(1795184745.9).unwrap().seconds_utc(), "2026-11-20 14:25:45 UTC");
    }
}

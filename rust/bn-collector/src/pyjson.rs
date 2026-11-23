//! JSON output byte-compatible with Python's `json.dumps` (the publisher uses
//! `separators=(",", ":")`, `ensure_ascii=True`, `allow_nan=False`) and with `repr(float)`.
//!
//! Floats: Python prints the shortest round-trip digits (David Gay, mode 0) and switches to
//! exponent notation when the decimal point position is <= -4 or > 16 ("1e-05", "2.485e-05",
//! "1e+16"); integral values keep a ".0". `ryu` gives the same shortest digits, which are then
//! laid out the Python way.

use std::io::Write;

/// A float that JSON cannot carry (NaN, +-Infinity). Python raises ValueError for these.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NonFinite;

/// Append `repr(x)` (Python 3 float repr). Non-finite values are written as Python would print them
/// ("nan", "inf", "-inf"): only used for log lines; JSON callers must use [`write_f64`].
pub fn write_repr(out: &mut Vec<u8>, x: f64) {
    if x.is_nan() {
        out.extend_from_slice(b"nan");
        return;
    }
    if x.is_infinite() {
        out.extend_from_slice(if x < 0.0 { b"-inf" } else { b"inf" });
        return;
    }
    if x == 0.0 {
        out.extend_from_slice(if x.is_sign_negative() { b"-0.0" } else { b"0.0" });
        return;
    }
    let mut buf = ryu::Buffer::new();
    let s = buf.format_finite(x).as_bytes();
    let mut digits = [0u8; 40];
    let mut nd = 0usize;
    let mut point: Option<usize> = None;
    let mut exp: i32 = 0;
    let mut neg = false;
    let mut i = 0usize;
    if s[0] == b'-' {
        neg = true;
        i = 1;
    }
    while i < s.len() {
        let c = s[i];
        if c.is_ascii_digit() {
            digits[nd] = c;
            nd += 1;
        } else if c == b'.' {
            point = Some(nd);
        } else if c == b'e' || c == b'E' {
            let rest = std::str::from_utf8(&s[i + 1..]).unwrap_or("0");
            exp = rest.parse().unwrap_or(0);
            break;
        }
        i += 1;
    }
    let mut decpt = point.unwrap_or(nd) as i32 + exp;
    let mut start = 0usize;
    while start < nd && digits[start] == b'0' {
        start += 1;
        decpt -= 1;
    }
    let mut end = nd;
    while end > start && digits[end - 1] == b'0' {
        end -= 1;
    }
    let d = &digits[start..end];
    if neg {
        out.push(b'-');
    }
    if decpt <= -4 || decpt > 16 {
        out.push(d[0]);
        if d.len() > 1 {
            out.push(b'.');
            out.extend_from_slice(&d[1..]);
        }
        let e = decpt - 1;
        out.push(b'e');
        out.push(if e < 0 { b'-' } else { b'+' });
        let ea = e.unsigned_abs();
        if ea < 10 {
            out.push(b'0');
        }
        let _ = write!(out, "{}", ea);
    } else if decpt <= 0 {
        out.extend_from_slice(b"0.");
        for _ in 0..(-decpt) {
            out.push(b'0');
        }
        out.extend_from_slice(d);
    } else {
        let dp = decpt as usize;
        if dp >= d.len() {
            out.extend_from_slice(d);
            for _ in 0..(dp - d.len()) {
                out.push(b'0');
            }
            out.extend_from_slice(b".0");
        } else {
            out.extend_from_slice(&d[..dp]);
            out.push(b'.');
            out.extend_from_slice(&d[dp..]);
        }
    }
}

/// `repr(x)` as a String.
pub fn repr(x: f64) -> String {
    let mut v = Vec::with_capacity(24);
    write_repr(&mut v, x);
    String::from_utf8(v).expect("ascii")
}

/// Append a JSON float the way `json.dumps(..., allow_nan=False)` does.
#[inline]
pub fn write_f64(out: &mut Vec<u8>, x: f64) -> Result<(), NonFinite> {
    if !x.is_finite() {
        return Err(NonFinite);
    }
    write_repr(out, x);
    Ok(())
}

#[inline]
pub fn write_i64(out: &mut Vec<u8>, x: i64) {
    let mut b = itoa_buf(x);
    out.extend_from_slice(b.as_bytes_mut());
}

struct Itoa {
    buf: [u8; 20],
    start: usize,
}

impl Itoa {
    fn as_bytes_mut(&mut self) -> &[u8] {
        &self.buf[self.start..]
    }
}

fn itoa_buf(x: i64) -> Itoa {
    let mut buf = [0u8; 20];
    let mut pos = 20;
    let neg = x < 0;
    let mut n = x.unsigned_abs();
    loop {
        pos -= 1;
        buf[pos] = b'0' + (n % 10) as u8;
        n /= 10;
        if n == 0 {
            break;
        }
    }
    if neg {
        pos -= 1;
        buf[pos] = b'-';
    }
    Itoa { buf, start: pos }
}

const HEX: &[u8; 16] = b"0123456789abcdef";

fn push_u16_escape(out: &mut Vec<u8>, u: u16) {
    out.extend_from_slice(b"\\u");
    out.push(HEX[(u >> 12) as usize & 15]);
    out.push(HEX[(u >> 8) as usize & 15]);
    out.push(HEX[(u >> 4) as usize & 15]);
    out.push(HEX[u as usize & 15]);
}

/// Append a JSON string literal exactly as `json.dumps` (ensure_ascii=True) writes it: everything
/// outside printable ASCII (0x20..0x7e) is escaped, with \b \f \n \r \t short forms, lowercase
/// \uXXXX otherwise and UTF-16 surrogate pairs above the BMP.
pub fn write_str(out: &mut Vec<u8>, s: &str) {
    out.push(b'"');
    let bytes = s.as_bytes();
    // fast path: copy runs of plain ASCII
    let mut run_start = 0usize;
    let mut i = 0usize;
    while i < bytes.len() {
        let c = bytes[i];
        if (0x20..0x7f).contains(&c) && c != b'"' && c != b'\\' {
            i += 1;
            continue;
        }
        out.extend_from_slice(&bytes[run_start..i]);
        if c < 0x80 {
            match c {
                b'"' => out.extend_from_slice(b"\\\""),
                b'\\' => out.extend_from_slice(b"\\\\"),
                b'\n' => out.extend_from_slice(b"\\n"),
                b'\r' => out.extend_from_slice(b"\\r"),
                b'\t' => out.extend_from_slice(b"\\t"),
                0x08 => out.extend_from_slice(b"\\b"),
                0x0c => out.extend_from_slice(b"\\f"),
                _ => push_u16_escape(out, c as u16),
            }
            i += 1;
        } else {
            // a multi-byte UTF-8 char: decode it from the str
            let ch = s[i..].chars().next().expect("char boundary");
            let mut units = [0u16; 2];
            for u in ch.encode_utf16(&mut units) {
                push_u16_escape(out, *u);
            }
            i += ch.len_utf8();
        }
        run_start = i;
    }
    out.extend_from_slice(&bytes[run_start..]);
    out.push(b'"');
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(x: f64) -> String {
        repr(x)
    }

    #[test]
    fn python_float_repr() {
        assert_eq!(r(2650.0), "2650.0");
        assert_eq!(r(3581.95), "3581.95");
        assert_eq!(r(2.485e-05), "2.485e-05");
        assert_eq!(r(1e-05), "1e-05");
        assert_eq!(r(0.0001), "0.0001");
        assert_eq!(r(1e16), "1e+16");
        assert_eq!(r(1e15), "1000000000000000.0");
        assert_eq!(r(1.5e300), "1.5e+300");
        assert_eq!(r(-0.5), "-0.5");
        assert_eq!(r(0.0), "0.0");
        assert_eq!(r(-0.0), "-0.0");
        assert_eq!(r(123456789012345680.0), "1.2345678901234568e+17");
        assert_eq!(r(0.1 + 0.2), "0.30000000000000004");
        assert_eq!(r(5e-324), "5e-324");
        assert_eq!(r(3567.6428571428573), "3567.6428571428573");
        assert_eq!(r(1795184745.7), "1795184745.7");
    }

    #[test]
    fn non_finite_rejected() {
        let mut v = Vec::new();
        assert_eq!(write_f64(&mut v, f64::NAN), Err(NonFinite));
        assert_eq!(write_f64(&mut v, f64::INFINITY), Err(NonFinite));
    }

    #[test]
    fn python_string_escapes() {
        let mut v = Vec::new();
        write_str(&mut v, "a\"b\\c\nd\te\u{1}f\u{7f}g\u{e9}h\u{1F600}");
        assert_eq!(
            String::from_utf8(v).unwrap(),
            r#""a\"b\\c\nd\te\u0001f\u007fg\u00e9h\ud83d\ude00""#
        );
    }

    #[test]
    fn ints() {
        let mut v = Vec::new();
        write_i64(&mut v, -1234567890123);
        v.push(b' ');
        write_i64(&mut v, 0);
        v.push(b' ');
        write_i64(&mut v, i64::MIN);
        assert_eq!(String::from_utf8(v).unwrap(), "-1234567890123 0 -9223372036854775808");
    }
}

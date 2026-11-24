//! JSON scalars with Python semantics: the writer must format values exactly as
//! `dataplane/rows/ilp.py` does after `orjson.loads` (int vs float vs bool kept apart,
//! floats as `repr(float)`, `str(v)` for symbol values).

use serde::de::{self, Deserialize, Deserializer, IgnoredAny, MapAccess, SeqAccess, Visitor};
use std::borrow::Cow;
use std::fmt;

/// One JSON value as Python sees it after `orjson.loads`.
#[derive(Debug, Clone, PartialEq)]
pub enum J<'a> {
    Null,
    Bool(bool),
    /// JSON integer (Python `int`); i128 holds every i64 and u64.
    Int(i128),
    Float(f64),
    Str(Cow<'a, str>),
    Arr(Vec<J<'a>>),
    /// An object: the content is never needed by the writer.
    Obj,
}

impl<'a> J<'a> {
    pub fn as_int(&self) -> Option<i128> {
        match self {
            J::Int(v) => Some(*v),
            _ => None,
        }
    }
    pub fn as_str(&self) -> Option<&str> {
        match self {
            J::Str(s) => Some(s),
            _ => None,
        }
    }
}

struct JVisitor<'a>(std::marker::PhantomData<&'a ()>);

impl<'de: 'a, 'a> Visitor<'de> for JVisitor<'a> {
    type Value = J<'a>;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("any JSON value")
    }
    fn visit_bool<E>(self, v: bool) -> Result<Self::Value, E> {
        Ok(J::Bool(v))
    }
    fn visit_i64<E>(self, v: i64) -> Result<Self::Value, E> {
        Ok(J::Int(v as i128))
    }
    fn visit_u64<E>(self, v: u64) -> Result<Self::Value, E> {
        Ok(J::Int(v as i128))
    }
    fn visit_f64<E>(self, v: f64) -> Result<Self::Value, E> {
        Ok(J::Float(v))
    }
    fn visit_borrowed_str<E>(self, v: &'de str) -> Result<Self::Value, E> {
        Ok(J::Str(Cow::Borrowed(v)))
    }
    fn visit_str<E>(self, v: &str) -> Result<Self::Value, E> {
        Ok(J::Str(Cow::Owned(v.to_owned())))
    }
    fn visit_string<E>(self, v: String) -> Result<Self::Value, E> {
        Ok(J::Str(Cow::Owned(v)))
    }
    fn visit_unit<E>(self) -> Result<Self::Value, E> {
        Ok(J::Null)
    }
    fn visit_none<E>(self) -> Result<Self::Value, E> {
        Ok(J::Null)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
        let mut out = Vec::new();
        while let Some(v) = seq.next_element::<J<'a>>()? {
            out.push(v);
        }
        Ok(J::Arr(out))
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
        while map.next_entry::<IgnoredAny, IgnoredAny>()?.is_some() {}
        Ok(J::Obj)
    }
}

impl<'de: 'a, 'a> Deserialize<'de> for J<'a> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        d.deserialize_any(JVisitor(std::marker::PhantomData))
    }
}

/// A struct field that remembers whether the key was present (`Missing` = Python KeyError),
/// unlike `Option<J>`, which folds `null` into "absent".
#[derive(Debug, Clone, PartialEq, Default)]
pub enum F<'a> {
    #[default]
    Missing,
    V(J<'a>),
}

impl<'de: 'a, 'a> Deserialize<'de> for F<'a> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        Ok(F::V(J::deserialize(d)?))
    }
}

impl<'a> F<'a> {
    pub fn get(&self) -> Option<&J<'a>> {
        match self {
            F::Missing => None,
            F::V(v) => Some(v),
        }
    }
    pub fn present(&self) -> bool {
        matches!(self, F::V(_))
    }
}

/// A struct field that must be a JSON object (serde derive alone would also accept an array);
/// remembers presence too.
#[derive(Default)]
pub enum FObj<T> {
    #[default]
    Missing,
    NotObject,
    Obj(T),
}

impl<'de, T: Deserialize<'de>> Deserialize<'de> for FObj<T> {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        d.deserialize_any(ObjVisitor(std::marker::PhantomData))
    }
}

pub struct ObjVisitor<T>(pub std::marker::PhantomData<T>);

impl<'de, T: Deserialize<'de>> Visitor<'de> for ObjVisitor<T> {
    type Value = FObj<T>;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a JSON value")
    }
    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
        T::deserialize(de::value::MapAccessDeserializer::new(map)).map(FObj::Obj)
    }
    fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
        while seq.next_element::<IgnoredAny>()?.is_some() {}
        Ok(FObj::NotObject)
    }
    fn visit_bool<E>(self, _: bool) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_i64<E>(self, _: i64) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_u64<E>(self, _: u64) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_f64<E>(self, _: f64) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_str<E>(self, _: &str) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_unit<E>(self) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
    fn visit_none<E>(self) -> Result<Self::Value, E> {
        Ok(FObj::NotObject)
    }
}

// -- Python formatting ---------------------------------------------------------------------------

/// `repr(float)` of CPython (finite values): the shortest round-trip digits, exponent notation
/// when the decimal exponent is < -4 or >= 16 (`1e-05`, `1e+16`), otherwise fixed with at least
/// one fractional digit (`100.0`).
pub fn py_float_repr(out: &mut Vec<u8>, v: f64) {
    if v == 0.0 {
        out.extend_from_slice(if v.is_sign_negative() { b"-0.0" } else { b"0.0" });
        return;
    }
    // Shortest round-trip digits from Ryu ("3578.52", "1e16", "2.485e-5", "-1.5e-7"), parsed into
    // sign, digits d1d2...dn and decpt (value = 0.d1d2... x 10^decpt).
    let mut rb = ryu::Buffer::new();
    let s = rb.format_finite(v).as_bytes();
    let mut digits = [0u8; 40];
    let (neg, mut nd, mut decpt) = split_digits(s, &mut digits);
    // Ties: with two shortest candidates equally close to the exact value, CPython (dtoa mode 0)
    // takes the even one. Only values with >= 15 shortest digits can tie: re-round them exactly
    // (Rust exact formatting is half-even) and keep that if it round-trips.
    if nd >= 15 {
        use std::io::Write;
        let mut buf2 = [0u8; 48];
        let m = {
            let mut cur = std::io::Cursor::new(&mut buf2[..]);
            write!(cur, "{:.*e}", nd - 1, v).unwrap();
            cur.position() as usize
        };
        let exact = &buf2[..m];
        if std::str::from_utf8(exact).ok().and_then(|t| t.parse::<f64>().ok()) == Some(v) {
            let (_, n2, d2) = split_digits(exact, &mut digits);
            nd = n2;
            decpt = d2;
        }
    }
    let digits = &digits[..nd];
    if neg {
        out.push(b'-');
    }
    if decpt <= -4 || decpt > 16 {
        let exp = decpt - 1;
        out.push(digits[0]);
        if nd > 1 {
            out.push(b'.');
            out.extend_from_slice(&digits[1..]);
        }
        out.push(b'e');
        out.push(if exp < 0 { b'-' } else { b'+' });
        let a = exp.unsigned_abs();
        if a < 10 {
            out.push(b'0');
        }
        let mut ib = itoa::Buffer::new();
        out.extend_from_slice(ib.format(a).as_bytes());
    } else if decpt <= 0 {
        out.extend_from_slice(b"0.");
        for _ in 0..(-decpt) {
            out.push(b'0');
        }
        out.extend_from_slice(digits);
    } else {
        let d = decpt as usize;
        if d < nd {
            out.extend_from_slice(&digits[..d]);
            out.push(b'.');
            out.extend_from_slice(&digits[d..]);
        } else {
            out.extend_from_slice(digits);
            for _ in 0..(d - nd) {
                out.push(b'0');
            }
            out.extend_from_slice(b".0");
        }
    }
}

/// "-12.340e-5" style text: (negative, number of significant digits written to `digits`,
/// decpt) with leading and trailing zeros removed.
fn split_digits(s: &[u8], digits: &mut [u8; 40]) -> (bool, usize, i32) {
    let (neg, s) = if s[0] == b'-' { (true, &s[1..]) } else { (false, s) };
    let epos = s.iter().position(|&c| c == b'e' || c == b'E').unwrap_or(s.len());
    let mut exp: i32 = 0;
    if epos < s.len() {
        let mut e = &s[epos + 1..];
        let eneg = !e.is_empty() && e[0] == b'-';
        if !e.is_empty() && (e[0] == b'-' || e[0] == b'+') {
            e = &e[1..];
        }
        for &c in e {
            exp = exp * 10 + (c - b'0') as i32;
        }
        if eneg {
            exp = -exp;
        }
    }
    let mut nd = 0usize;
    let mut int_len: i32 = 0;
    let mut seen_point = false;
    let mut leading = true;
    for &c in &s[..epos] {
        if c == b'.' {
            seen_point = true;
            continue;
        }
        if leading && c == b'0' {
            if seen_point {
                int_len -= 1; // 0.00123: each zero after the point moves decpt down
            }
            continue;
        }
        leading = false;
        digits[nd] = c;
        nd += 1;
        if !seen_point {
            int_len += 1;
        }
    }
    while nd > 1 && digits[nd - 1] == b'0' {
        nd -= 1;
    }
    (neg, nd, int_len + exp)
}

pub fn py_float_repr_string(v: f64) -> String {
    let mut out = Vec::new();
    py_float_repr(&mut out, v);
    String::from_utf8(out).unwrap()
}

/// Python `str(v)` of a scalar (None for null; Err for a list/dict, which the writer refuses).
#[allow(clippy::result_unit_err)]
pub fn py_str<'b>(v: &'b J) -> Result<Option<Cow<'b, str>>, ()> {
    Ok(Some(match v {
        J::Null => return Ok(None),
        J::Bool(true) => Cow::Borrowed("True"),
        J::Bool(false) => Cow::Borrowed("False"),
        J::Int(i) => Cow::Owned(i.to_string()),
        J::Float(f) => Cow::Owned(py_float_repr_string(*f)),
        J::Str(s) => Cow::Borrowed(s.as_ref()),
        J::Arr(_) | J::Obj => return Err(()),
    }))
}

/// `json.dumps(v, separators=(",", ":"))` of the value `orjson.loads` produced (rows/questdb.py
/// `_json`, the ct_depth bids / asks columns): ensure_ascii escapes, floats as `repr(float)`.
/// Err for an object (its content is not kept by the parser; never sent by the collector).
#[allow(clippy::result_unit_err)]
pub fn py_json_dumps(out: &mut Vec<u8>, v: &J) -> Result<(), ()> {
    match v {
        J::Null => out.extend_from_slice(b"null"),
        J::Bool(true) => out.extend_from_slice(b"true"),
        J::Bool(false) => out.extend_from_slice(b"false"),
        J::Int(i) => {
            use std::io::Write;
            write!(out, "{}", i).unwrap();
        }
        J::Float(f) => {
            if f.is_finite() {
                py_float_repr(out, *f);
            } else if f.is_nan() {
                out.extend_from_slice(b"NaN");
            } else if *f > 0.0 {
                out.extend_from_slice(b"Infinity");
            } else {
                out.extend_from_slice(b"-Infinity");
            }
        }
        J::Str(s) => py_json_str(out, s),
        J::Arr(items) => {
            out.push(b'[');
            for (i, x) in items.iter().enumerate() {
                if i > 0 {
                    out.push(b',');
                }
                py_json_dumps(out, x)?;
            }
            out.push(b']');
        }
        J::Obj => return Err(()),
    }
    Ok(())
}

/// A JSON string as `json.dumps` (ensure_ascii=True) writes it: quote, backslash, \n \r \t \b \f by
/// name, every other character outside ' '..'~' as \uXXXX (lower-case hex, UTF-16 surrogate pairs).
fn py_json_str(out: &mut Vec<u8>, s: &str) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    const BS: u8 = 0x5c;
    const QT: u8 = 0x22;
    out.push(QT);
    for c in s.chars() {
        let named = match c {
            '\x22' => Some(QT),
            '\x5c' => Some(BS),
            '\n' => Some(b'n'),
            '\r' => Some(b'r'),
            '\t' => Some(b't'),
            '\x08' => Some(b'b'),
            '\x0c' => Some(b'f'),
            _ => None,
        };
        if let Some(e) = named {
            out.push(BS);
            out.push(e);
        } else if (' '..='~').contains(&c) {
            out.push(c as u8);
        } else {
            let mut units = [0u16; 2];
            for u in c.encode_utf16(&mut units) {
                out.push(BS);
                out.push(b'u');
                for shift in [12, 8, 4, 0] {
                    out.push(HEX[((*u >> shift) & 0xf) as usize]);
                }
            }
        }
    }
    out.push(QT);
}

/// Python `repr(v)` for error messages (strings always in single quotes here).
pub fn py_repr(v: &J) -> String {
    match v {
        J::Null => "None".into(),
        J::Str(s) => format!("'{}'", s.replace('\\', "\\\\").replace('\'', "\\'")),
        J::Arr(_) => "[...]".into(),
        J::Obj => "{...}".into(),
        other => py_str(other).unwrap().unwrap().into_owned(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(v: f64) -> String {
        py_float_repr_string(v)
    }

    #[test]
    fn rust_exact_mode_ties() {
        assert_eq!(format!("{:.0}", 0.5), "0");
        assert_eq!(format!("{:.0}", 1.5), "2");
        assert_eq!(format!("{:.0}", 2.5), "2");
        assert_eq!(format!("{:.16e}", 1582427911204418.25), "1.5824279112044182e15");
    }

    #[test]
    fn float_repr_matches_python() {
        assert_eq!(r(3578.52), "3578.52");
        assert_eq!(r(2.485e-05), "2.485e-05");
        assert_eq!(r(100.0), "100.0");
        assert_eq!(r(0.0001), "0.0001");
        assert_eq!(r(0.00001), "1e-05");
        assert_eq!(r(1e16), "1e+16");
        assert_eq!(r(1e15), "1000000000000000.0");
        assert_eq!(r(1.5e300), "1.5e+300");
        assert_eq!(r(-0.0), "-0.0");
        assert_eq!(r(0.0), "0.0");
        assert_eq!(r(-12.5), "-12.5");
        assert_eq!(r(0.1), "0.1");
        assert_eq!(r(1.0 / 3.0), "0.3333333333333333");
        assert_eq!(r(3567.6428571428573), "3567.6428571428573");
        assert_eq!(r(123456789012345678.0), "1.2345678901234568e+17");
        assert_eq!(r(5e-324), "5e-324");
        assert_eq!(r(1582427911204418.25), "1582427911204418.2");
        assert_eq!(r(-1947524520481145.25), "-1947524520481145.2");
        assert_eq!(r(1697391784249038.25), "1697391784249038.2");
    }

    #[test]
    fn json_types_are_kept_apart() {
        let v: Vec<J> = serde_json::from_str(
            r#"[1, 1.0, true, null, "x", -0, 1e2, 18446744073709551615, [1], {"a":1}]"#,
        )
        .unwrap();
        assert_eq!(v[0], J::Int(1));
        assert_eq!(v[1], J::Float(1.0));
        assert_eq!(v[2], J::Bool(true));
        assert_eq!(v[3], J::Null);
        assert_eq!(v[4], J::Str("x".into()));
        // serde_json reads the integer -0 as the float -0.0 (orjson: int 0); no producer writes -0
        assert_eq!(v[5], J::Float(-0.0));
        assert_eq!(v[6], J::Float(100.0));
        assert_eq!(v[7], J::Int(18446744073709551615));
        assert_eq!(v[8], J::Arr(vec![J::Int(1)]));
        assert_eq!(v[9], J::Obj);
    }

    fn dumps(text: &str) -> String {
        let v: J = serde_json::from_str(text).unwrap();
        let mut out = Vec::new();
        py_json_dumps(&mut out, &v).unwrap();
        String::from_utf8(out).unwrap()
    }

    #[test]
    fn json_dumps_matches_python() {
        // expected: json.dumps(orjson.loads(text), separators=(",", ":")) of Python
        assert_eq!(dumps("[[263015000, 500], [263000000, 700]]"), "[[263015000,500],[263000000,700]]");
        assert_eq!(dumps("[[2630.15, 5.0], [2630.0, 7]]"), "[[2630.15,5.0],[2630.0,7]]");
        assert_eq!(dumps("[]"), "[]");
        assert_eq!(dumps("null"), "null");
        assert_eq!(dumps("[true, false, null, 1e-05, 1e16, -0.0, 5e-324]"), "[true,false,null,1e-05,1e+16,-0.0,5e-324]");
        assert_eq!(
            dumps(r#"["a\u0022b\u005cc\n\r\t\b\f\u0001\u007f~ ", "\u00e9\u20ac\ud83d\ude00"]"#),
            r#"["a\"b\\c\n\r\t\b\f\u0001\u007f~ ","\u00e9\u20ac\ud83d\ude00"]"#
        );
        let v: J = serde_json::from_str(r#"[[1, {"a": 1}]]"#).unwrap();
        assert!(py_json_dumps(&mut Vec::new(), &v).is_err());
    }

    #[test]
    fn py_str_of_scalars() {
        assert_eq!(py_str(&J::Bool(true)).unwrap().unwrap(), "True");
        assert_eq!(py_str(&J::Int(-5)).unwrap().unwrap(), "-5");
        assert_eq!(py_str(&J::Float(2.0)).unwrap().unwrap(), "2.0");
        assert_eq!(py_str(&J::Null).unwrap(), None);
        assert!(py_str(&J::Obj).is_err());
        assert_eq!(py_repr(&J::Str("a'b".into())), "'a\\'b'");
    }
}

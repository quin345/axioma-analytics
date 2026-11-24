//! Minimal logger: "YYYY-mm-dd HH:MM:SS,mmm LEVEL bn_qdb_writer: message" on stderr (the
//! journal keeps it), the same shape as the Python services.

use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_us() -> i128 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_micros() as i128).unwrap_or(0)
}

/// (year, month, day) from days since 1970-01-01 (H. Hinnant civil_from_days).
pub fn civil(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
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

pub fn stamp(us: i128) -> String {
    let ms = (us / 1000) as i64;
    let secs = ms.div_euclid(1000);
    let (y, mo, d) = civil(secs.div_euclid(86_400));
    let sod = secs.rem_euclid(86_400);
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02},{:03}", y, mo, d, sod / 3600, sod % 3600 / 60, sod % 60, ms.rem_euclid(1000))
}

fn emit(level: &str, msg: &str) {
    let line = format!("{} {} bn_qdb_writer: {}\n", stamp(now_us()), level, msg);
    let _ = std::io::stderr().lock().write_all(line.as_bytes());
}

pub fn info(msg: &str) {
    emit("INFO", msg)
}
pub fn warn(msg: &str) {
    emit("WARNING", msg)
}
pub fn error(msg: &str) {
    emit("ERROR", msg)
}

#[cfg(test)]
mod tests {
    #[test]
    fn stamps() {
        assert_eq!(super::stamp(0), "1970-01-01 00:00:00,000");
        assert_eq!(super::stamp(1_795_184_745_700_123), "2026-11-20 14:25:45,700");
        assert_eq!(super::stamp(951_782_400_000_000), "2000-02-29 00:00:00,000");
    }
}

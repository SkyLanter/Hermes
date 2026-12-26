//! Std-only Pacific time helpers (US DST rules since 2007, no tzdata needed).

pub fn unix_from_utc(y: i64, m: i64, d: i64, hh: i64, mi: i64, ss: i64) -> i64 {
    days_from_civil(y, m, d) * 86400 + hh * 3600 + mi * 60 + ss
}

pub fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = y - if m <= 2 { 1 } else { 0 };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = if m > 2 { m - 3 } else { m + 9 };
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

pub fn civil_from_days(z: i64) -> (i64, i64, i64) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = y + if m <= 2 { 1 } else { 0 };
    (y, m, d)
}

pub fn utc_parts(unix: i64) -> (i64, i64, i64, i64, i64, i64) {
    let days = unix.div_euclid(86400);
    let sod = unix.rem_euclid(86400);
    let (y, m, d) = civil_from_days(days);
    (y, m, d, sod / 3600, (sod % 3600) / 60, sod % 60)
}

fn is_leap(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if is_leap(y) {
                29
            } else {
                28
            }
        }
        _ => 30,
    }
}

/// Day-of-week with Sunday = 0 for a civil date.
fn weekday(y: i64, m: i64, d: i64) -> i64 {
    (days_from_civil(y, m, d) + 4).rem_euclid(7)
}

fn nth_sunday_days(y: i64, m: i64, n: i64) -> i64 {
    let first_wd = weekday(y, m, 1);
    let day = 1 + (7 - first_wd) % 7 + 7 * (n - 1);
    days_from_civil(y, m, day.min(days_in_month(y, m)))
}

pub fn is_dst_utc(unix: i64) -> bool {
    let (y, _, _, _, _, _) = utc_parts(unix);
    if y < 2007 {
        return false;
    }
    let start = nth_sunday_days(y, 3, 2) * 86400 + 10 * 3600;
    let end = nth_sunday_days(y, 11, 1) * 86400 + 9 * 3600;
    unix >= start && unix < end
}

pub fn pt_offset_hours(unix: i64) -> i64 {
    if is_dst_utc(unix) {
        -7
    } else {
        -8
    }
}

pub fn pt_parts(unix: i64) -> (i64, i64, i64, i64, i64, i64) {
    utc_parts(unix + pt_offset_hours(unix) * 3600)
}

pub fn pt_datetime(unix: i64) -> String {
    let (y, m, d, hh, mi, ss) = pt_parts(unix);
    format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02} PT", y, m, d, hh, mi, ss)
}

pub fn pt_date(unix: i64) -> String {
    let (y, m, d, _, _, _) = pt_parts(unix);
    format!("{:04}-{:02}-{:02}", y, m, d)
}

fn parse_u(s: &str) -> Option<i64> {
    if s.is_empty() || !s.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    s.parse::<i64>().ok()
}

fn leading_digits(x: &str) -> &str {
    let end = x
        .char_indices()
        .find(|(_, c)| !c.is_ascii_digit())
        .map(|(i, _)| i)
        .unwrap_or(x.len());
    &x[..end]
}

fn parse_time_parts(s: &str) -> Option<(i64, i64, i64, i64, i64, i64)> {
    let s = s.trim();
    let sep = s.find(|c| c == ' ' || c == 'T')?;
    let date = &s[..sep];
    let rest = &s[sep + 1..];
    let dp: Vec<&str> = date.split('-').collect();
    if dp.len() != 3 {
        return None;
    }
    let y = parse_u(dp[0])?;
    let m = parse_u(dp[1])?;
    let d = parse_u(dp[2])?;
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    let tpart = rest.split(['-', '+', 'Z', 'z']).next().unwrap_or("");
    let tp: Vec<&str> = tpart.split(':').collect();
    let hh = parse_u(leading_digits(tp.first().copied().unwrap_or("0"))).unwrap_or(0);
    let mi = parse_u(leading_digits(tp.get(1).copied().unwrap_or("0"))).unwrap_or(0);
    let ss = parse_u(leading_digits(tp.get(2).copied().unwrap_or("0"))).unwrap_or(0);
    Some((y, m, d, hh, mi, ss))
}

/// Parse "YYYY-MM-DD HH:MM[:SS]" or "YYYY-MM-DD" as Pacific local time.
pub fn parse_pt_naive(s: &str) -> Option<i64> {
    let s = s.trim();
    if s.len() == 10 && s.as_bytes().get(4) == Some(&b'-') {
        let dp: Vec<&str> = s.split('-').collect();
        if dp.len() == 3 {
            let y = parse_u(dp[0])?;
            let m = parse_u(dp[1])?;
            let d = parse_u(dp[2])?;
            if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
                return None;
            }
            let naive = unix_from_utc(y, m, d, 0, 0, 0);
            let guess = naive + 8 * 3600;
            return Some(if is_dst_utc(guess) { naive + 7 * 3600 } else { guess });
        }
        return None;
    }
    let (y, m, d, hh, mi, ss) = parse_time_parts(s)?;
    let naive = unix_from_utc(y, m, d, hh, mi, ss);
    let guess = naive + 8 * 3600;
    Some(if is_dst_utc(guess) { naive + 7 * 3600 } else { guess })
}

/// Parse an ISO timestamp with an explicit numeric offset, e.g. "2026-12-25T20:19:08-08:00".
pub fn parse_iso_offset(s: &str) -> Option<i64> {
    let s = s.trim();
    if s.len() < 20 {
        return None;
    }
    let (y, m, d, hh, mi, ss) = parse_time_parts(s)?;
    let tail = &s[19..];
    let (sign, off) = match tail.as_bytes().first() {
        Some(b'-') => (-1i64, &tail[1..]),
        Some(b'+') => (1i64, &tail[1..]),
        _ => return None,
    };
    let op: Vec<&str> = off.split(':').collect();
    let oh = parse_u(op.first().copied().unwrap_or(""))?;
    let om = parse_u(op.get(1).copied().unwrap_or("0")).unwrap_or(0);
    let utc_naive = unix_from_utc(y, m, d, hh, mi, ss);
    Some(utc_naive - sign * (oh * 3600 + om * 60))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn epoch_and_winter() {
        // 0 = 1970-01-01 00:00 UTC = 1969-12-31 16:00 PST
        assert_eq!(pt_datetime(0), "1969-12-31 16:00:00 PT");
        let u = unix_from_utc(2026, 12, 26, 4, 30, 0);
        assert_eq!(pt_datetime(u), "2026-12-25 20:30:00 PT");
        assert_eq!(pt_date(u), "2026-12-25");
    }

    #[test]
    fn summer_dst() {
        let u = unix_from_utc(2026, 7, 1, 12, 0, 0);
        assert_eq!(pt_datetime(u), "2026-07-01 05:00:00 PT");
    }

    #[test]
    fn trailing_text_after_minutes() {
        // FLEET.md Updated line carries text after PT.
        let u = parse_pt_naive("2026-12-24 23:11 PT (auto, refreshed every 15 minutes)").unwrap();
        assert_eq!(pt_datetime(u), "2026-12-24 23:11:00 PT");
        let u2 = parse_pt_naive("2026-12-24 23:11 PT").unwrap();
        assert_eq!(u, u2);
    }

    #[test]
    fn roundtrip_parse() {
        let u = parse_pt_naive("2026-12-25 20:21:09").unwrap();
        assert_eq!(pt_datetime(u), "2026-12-25 20:21:09 PT");
        let u2 = parse_pt_naive("2026-12-25").unwrap();
        assert_eq!(pt_date(u2), "2026-12-25");
        let u3 = parse_iso_offset("2026-12-25T20:19:08-08:00").unwrap();
        assert_eq!(pt_datetime(u3), "2026-12-25 20:19:08 PT");
    }
}

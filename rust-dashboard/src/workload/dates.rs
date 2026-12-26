//! Timestamps in both ledgers use Yekaterinburg local time (UTC+05:00).
pub(super) use crate::access::parse_date as day;
use chrono::{DateTime, Duration, NaiveDateTime, NaiveTime};

pub(super) fn local_time(input: &str) -> Option<NaiveDateTime> {
    let s = input.trim();
    if s.starts_with("0001") || s.starts_with("9999") || s.is_empty() {
        return None;
    }
    if let Some(d) = day(s) {
        return Some(d.and_time(NaiveTime::MIN));
    }
    if let Ok(t) = s.parse::<NaiveDateTime>() {
        return Some(t);
    }
    if let Ok(t) = DateTime::parse_from_rfc3339(s) {
        return t.naive_utc().checked_add_signed(Duration::hours(5));
    }
    for format in ["%Y-%m-%d %H:%M:%S%.f", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"] {
        if let Ok(t) = NaiveDateTime::parse_from_str(s, format) {
            return Some(t);
        }
    }
    None
}

pub(super) fn stamp(time: NaiveDateTime) -> String {
    use chrono::Timelike;
    format!("{:?}", time.with_nanosecond(0).unwrap())
}

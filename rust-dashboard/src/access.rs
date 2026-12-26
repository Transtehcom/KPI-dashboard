//! Session and access checks for authenticated dashboard routes.
use crate::{Reply, View};
use chrono::NaiveDateTime;
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::time::{Instant, SystemTime, UNIX_EPOCH};

mod absences;
mod bootstrap;
mod policy;
mod presence;
mod session;
mod staff;
mod staff_edit;
pub(crate) use bootstrap::{bitrix_id, hr_login, portal_origin, profile};
pub use policy::authorize;
pub use session::session_user;

/// Load one consistent version of the roster, including split ZUP periods.
/// This reads the seeded test copy and never imports accounts from a config file.
pub fn refresh_roster(db: &Connection, cfg: &Value) -> Result<Value, String> {
    staff::refresh(db, cfg).map_err(internal_error)
}

type Checked<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

fn internal_error(_: impl std::fmt::Display) -> String {
    "Ошибка сервера".to_owned()
}

pub(crate) fn truthy(value: &Value) -> bool {
    match value {
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        Value::Bool(v) => *v,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::Null => false,
    }
}

/// Date forms accepted by Python date.fromisoformat, including ISO weeks.
pub fn parse_date(s: &str) -> Option<chrono::NaiveDate> {
    use chrono::{Datelike, NaiveDate};
    if !s.is_ascii() {
        return None;
    }
    let format = match (s.len(), s.contains('W')) {
        (10, false) => "%Y-%m-%d",
        (8, false) => "%Y%m%d",
        (10, true) => "%G-W%V-%u",
        (8, true) if !s.contains('-') => "%GW%V%u",
        (8, true) => return parse_date(&format!("{s}-1")),
        (7, true) => return parse_date(&format!("{s}1")),
        _ => return None,
    };
    let day = NaiveDate::parse_from_str(s, format).ok()?;
    ((1..=9999).contains(&day.year()) && day.format(format).to_string() == s).then_some(day)
}

/// File-backed mutations are confined to the marked detached dashboard.
/// In-memory databases are used by the local contract tests.
pub(crate) fn writable_snapshot(db: &Connection, cfg: &Value) -> rusqlite::Result<bool> {
    let file: String = db.query_row(
        "SELECT file FROM pragma_database_list WHERE name='main'",
        [],
        |r| r.get(0),
    )?;
    if file.is_empty() {
        return Ok(true);
    }
    if cfg["test_snapshot"] != 1 {
        return Ok(false);
    }
    db.query_row(
        "SELECT EXISTS(SELECT 1 FROM main.ttk_rust_snapshot WHERE id=1 AND captured_at=?)",
        [cfg["captured_at"].as_str()],
        |r| r.get(0),
    )
}

/// Recheck the roster version after taking a write lock.
pub(crate) fn same_staff_revision(db: &Connection, cfg: &Value) -> rusqlite::Result<bool> {
    let Some(version) = cfg["staff_rev"].as_i64() else {
        return Ok(true);
    };
    db.query_row(
        "SELECT staff_rev=? FROM main.ttk_rust_snapshot WHERE id=1",
        [version],
        |r| r.get(0),
    )
}

pub(crate) fn roster(cfg: &Value) -> &[Value] {
    cfg["employees"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
}

pub(crate) fn employee<'a>(cfg: &'a Value, login: &str) -> Option<&'a Value> {
    roster(cfg).iter().find(|e| e["login"] == login)
}

pub(crate) fn iso(now: NaiveDateTime) -> String {
    let mut stamp = now.format("%Y-%m-%dT%H:%M:%S").to_string();
    let micros = now.and_utc().timestamp_subsec_micros();
    if micros != 0 {
        stamp.push_str(&format!(".{micros:06}"));
    }
    stamp
}

fn epoch_seconds() -> Checked<i64> {
    Ok(SystemTime::now()
        .duration_since(UNIX_EPOCH)?
        .as_secs()
        .try_into()?)
}

fn random_token<const N: usize>() -> Checked<String> {
    use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
    let mut bytes = [0u8; N];
    getrandom::getrandom(&mut bytes).map_err(|_| "random bytes unavailable")?;
    Ok(URL_SAFE_NO_PAD.encode(bytes))
}

const ONLINE_SECONDS: i64 = 90;

#[derive(Default)]
pub struct Access {
    failures: HashMap<(String, String), Vec<Instant>>,
    next_cleanup: Option<Instant>,
    active: HashMap<String, i64>,
    refs: HashMap<String, String>,
}

impl Access {
    fn mark_seen(&mut self, token: &str, stamp: i64) {
        self.active
            .retain(|_, seen| stamp.saturating_sub(*seen) < ONLINE_SECONDS);
        self.active.insert(token.to_owned(), stamp);
    }

    pub fn respond(&mut self, view: &View<'_>, token: &str) -> Option<Reply> {
        let result = match (view.method, view.path) {
            ("GET" | "POST", "/api/bootstrap") => bootstrap::build(view).map(|data| (200, data)),
            ("GET", "/api/sync") => bootstrap::sync_progress(view).map(|data| (200, data)),
            (_, "/api/presence") => self.heartbeat(view, token),
            ("GET", "/api/staff") if staff::available(view) => {
                self.staff(view).map(|data| (200, data))
            }
            ("POST", "/api/staff") if staff::available(view) => self.edit_staff(view, token),
            _ => return None,
        };
        Some(result.map_err(internal_error))
    }
}

#[cfg(test)]
mod tests;

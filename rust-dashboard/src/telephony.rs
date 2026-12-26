//! Read projections and authorized playback of locally available call recordings.
use crate::access::parse_date as date;
use crate::{access, Reply, View};
use chrono::{NaiveDate, TimeDelta};
use rusqlite::{params, types::ValueRef, OptionalExtension};
use serde_json::{json, Value};

mod edit;
mod feedback;
mod jobs;
mod journal;
mod listing;
mod options;
pub(crate) use options::models as model_options;
mod playback;
mod transcript;

type Checked<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;
type Response = (u16, Value);
fn internal_error(_: impl std::fmt::Display) -> String {
    "Ошибка сервера".to_owned()
}

fn message(code: u16, detail: &str) -> Response {
    (code, json!({"error":detail}))
}

fn admin(v: &View<'_>) -> bool {
    v.me["role"] == "manager"
}

fn can_listen(v: &View<'_>, owner: Option<&str>) -> bool {
    if admin(v) {
        return true;
    }
    let Some(login) = owner else {
        return false;
    };
    if v.me["login"] == login {
        return v.cfg["call_records"]["listen_own"] != false;
    }
    v.me["listen_dept"] == true
        && v.me["department"].as_str().is_some_and(|s| !s.is_empty())
        && access::employee(v.cfg, login).is_some_and(|e| e["department"] == v.me["department"])
}

fn person_name(cfg: &Value, login: &Value) -> Value {
    login
        .as_str()
        .and_then(|key| access::employee(cfg, key))
        .map(|p| &p["name"])
        .unwrap_or(login)
        .clone()
}

fn query<'a>(v: &'a View<'_>, key: &str) -> Option<&'a str> {
    v.q.get(key).map(String::as_str).filter(|s| !s.is_empty())
}

fn dates(v: &View<'_>) -> Result<(Option<NaiveDate>, Option<NaiveDate>), Response> {
    let parse = |key| {
        query(v, key)
            .map(|s| date(s).ok_or_else(|| message(400, "Дата указывается в формате ГГГГ-ММ-ДД")))
            .transpose()
    };
    Ok((parse("date_from")?, parse("date_to")?))
}

fn value(row: &rusqlite::Row<'_>, key: &str) -> Checked<Value> {
    Ok(match row.get_ref(key)? {
        ValueRef::Null => Value::Null,
        ValueRef::Text(s) => std::str::from_utf8(s)?.into(),
        ValueRef::Integer(n) => n.into(),
        ValueRef::Real(x) => x.into(),
        ValueRef::Blob(_) => return Err("unexpected binary field".into()),
    })
}

fn fields(row: &rusqlite::Row<'_>, keys: &[&str]) -> Checked<Value> {
    let mut result = json!({});
    for &key in keys {
        result[key] = value(row, key)?;
    }
    Ok(result)
}

fn reference(origin: &str, reference: &str) -> Option<String> {
    let (kind, id) = reference.split_once(':')?;
    let kind = kind.to_ascii_lowercase();
    let id = access::bitrix_id(&Value::from(id))?;
    let suffix = match kind.as_str() {
        "lead" | "deal" | "company" | "contact" => format!("/crm/{kind}/details/{id}/"),
        "group" => format!("/workgroups/group/{id}/"),
        "user" => format!("/company/personal/user/{id}/"),
        "task" => format!("/company/personal/user/0/tasks/task/view/{id}/"),
        "activity" => format!("/crm/activity/?id={id}"),
        "event" => format!("/company/personal/user/0/calendar/?EVENT_ID={id}"),
        _ => return None,
    };
    Some(format!("{origin}{suffix}"))
}

fn urls(
    cfg: &Value,
    row: &rusqlite::Row<'_>,
    record_id: Option<&str>,
    out: &mut Value,
) -> Checked<()> {
    let origin = access::portal_origin(cfg);
    let base = |key: &str| -> Checked<Option<String>> {
        let value = row.get_ref(key)?.as_str_or_null()?;
        Ok(origin
            .zip(value)
            .and_then(|(origin, value)| reference(origin, value)))
    };
    let owner = base("crm_entity")?;
    let activity = value(row, "crm_activity_id")?;
    let activity = if activity.is_null() || activity == "" {
        record_id
            .and_then(|id| id.strip_prefix("act"))
            .and_then(|s| access::bitrix_id(&Value::from(s)))
    } else {
        access::bitrix_id(&activity)
    };
    out["url"] = match (owner, activity, origin) {
        (Some(url), Some(id), _) => format!("{url}?activity_id={id}").into(),
        (Some(url), _, _) => url.into(),
        (None, Some(id), Some(origin)) => format!("{origin}/crm/activity/?id={id}").into(),
        _ => Value::Null,
    };
    out["client_url"] = base("client_ref")?.into();
    Ok(())
}

struct Recording {
    id: String,
    owner: Option<String>,
    file: Option<String>,
}

fn recording(v: &View<'_>) -> Checked<Option<Recording>> {
    Ok(v.db
        .query_row(
            "SELECT id,emp,file FROM call_records WHERE id=?",
            [query(v, "id").unwrap_or_default()],
            |row| {
                Ok(Recording {
                    id: row.get(0)?,
                    owner: row.get(1)?,
                    file: row.get(2)?,
                })
            },
        )
        .optional()?)
}

pub type AudioResponse = (u16, Vec<(String, String)>, Vec<u8>);

pub fn respond(v: &View<'_>, ip: &str) -> Option<Reply> {
    let writing = v.method == "POST"
        && matches!(
            v.path,
            "/api/call-feedback"
                | "/api/call-feedback-review"
                | "/api/call-secretary"
                | "/api/calls-auto"
        );
    if !writing
        && !matches!(
            v.path,
            "/api/calls"
                | "/api/call-transcript"
                | "/api/listen-log"
                | "/api/calls-auto"
                | "/api/calls-job"
        )
    {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    if writing {
        return Some(edit::save(v).map_err(internal_error));
    }
    if !matches!(v.method, "GET" | "POST") {
        return None;
    }
    let result = match v.path {
        "/api/calls" => listing::build(v),
        "/api/call-transcript" => transcript::get(v, ip),
        "/api/listen-log" => journal::listing(v),
        "/api/calls-auto" => jobs::settings(v).map(|data| (200, data)),
        "/api/calls-job" => jobs::listing(v).map(|data| (200, data)),
        _ => return None,
    };
    Some(result.map_err(internal_error))
}

pub fn audio(v: &View<'_>, ip: &str, range: Option<&str>) -> Option<Result<AudioResponse, String>> {
    if v.path != "/api/call-audio" {
        return None;
    }
    Some(playback::read(v, ip, range).map_err(internal_error))
}

#[cfg(test)]
mod tests;

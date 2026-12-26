//! Task and 1C workload reports for the dashboard.

mod dates;
mod documents;
mod operations;
mod tasks;
mod team;
#[cfg(test)]
mod tests;

use crate::{access, access::truthy as truth, Reply, View};
use regex::Regex;
use rusqlite::{types::ValueRef, Connection, Params};
use serde_json::{json, Map, Value};
use std::{collections::HashMap, sync::LazyLock};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
type Response = (u16, Value);

fn error(status: u16, message: &str) -> Response {
    (status, json!({"error":message}))
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

fn integer(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_str()?.trim().parse().ok())
}

fn rows(db: &Connection, sql: &str, params: impl Params) -> Result<Vec<Value>> {
    let mut statement = db.prepare(sql)?;
    let columns: Vec<_> = statement
        .column_names()
        .into_iter()
        .map(str::to_owned)
        .collect();
    let mut cursor = statement.query(params)?;
    let mut result = Vec::new();
    while let Some(row) = cursor.next()? {
        let mut object = Map::with_capacity(columns.len());
        for (i, key) in columns.iter().enumerate() {
            let value = match row.get_ref(i)? {
                ValueRef::Null => Value::Null,
                ValueRef::Text(s) => Value::String(std::str::from_utf8(s)?.to_string()),
                ValueRef::Integer(n) => Value::from(n),
                ValueRef::Real(n) if n.is_finite() => Value::from(n),
                _ => return Err("unexpected SQLite report value".into()),
            };
            object.insert(key.clone(), value);
        }
        result.push(Value::Object(object));
    }
    Ok(result)
}

/// Return None for unported calls or incompatible snapshots before sending output.
/// The caller checks the session and section grants. Row visibility is checked here.
pub fn respond(v: &View<'_>) -> Option<Reply> {
    let operation = operations::supports(v.method, v.path);
    if !operation
        && !matches!(
            (v.method, v.path),
            ("GET", "/api/workload") | ("POST", "/api/workload-members")
        )
    {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    if v.method == "POST" && !access::writable_snapshot(v.db, v.cfg).unwrap_or(false) {
        return Some(Ok(error(403, "Доступно только на локальной копии")));
    }
    if operation {
        if v.method == "POST" {
            if !v.db.is_autocommit() || !v.body.is_object() {
                return None;
            }
            return Some(operations::handle(v).map_err(|_| "Не удалось сохранить решение".into()));
        }
        return operations::handle(v).ok().map(Ok);
    }
    if v.path == "/api/workload-members" {
        if v.me["role"] != "manager" {
            return Some(Ok(error(403, "Изменять данные может только руководитель")));
        }
        if !v.db.is_autocommit() {
            return None;
        }
        return Some(team::save(v).map_err(|_| "Не удалось сохранить состав команды".into()));
    }
    Some(Ok((200, report(v).ok()?)))
}

fn report(v: &View<'_>) -> Result<Value> {
    let home = v.q.get("view").is_some_and(|s| s == "home");
    let manager = v.me["role"] == "manager";
    let generated = v.now.format("%Y-%m-%dT%H:%M:%S").to_string();
    let roster = team::members(v)?;
    let mut visible: Vec<_> = roster
        .iter()
        .filter(|p| team::visible(v.me, p.entry))
        .collect();
    visible.sort_by_key(|p| p.name);
    let origin = team::origin(v.cfg);
    let portal = origin.split_once("://").map(|(_, host)| host);
    let snapshot =
        v.db.is_autocommit()
            .then(|| v.db.unchecked_transaction())
            .transpose()?;
    let settings: HashMap<_, _> = rows(
        v.db,
        "SELECT login,included,direction FROM workload_member_settings",
        [],
    )?
    .into_iter()
    .map(|row| (text(&row["login"]).to_string(), row))
    .collect();
    let configured: Vec<_> = visible
        .iter()
        .map(|p| p.configuration(settings.get(p.login)))
        .collect();
    let task_data = tasks::Snapshot::read(v.db, &roster, &visible, manager, home)?;
    let (documents, onec) = documents::load(v.db, &visible, home)?;
    if let Some(tx) = snapshot {
        tx.commit()?;
    }
    let has_data = task_data.has_data || (!manager && !documents.is_empty());
    let tasks = task_data.build(v, &generated, home)?;
    if home {
        let people:Vec<_>=configured.iter().map(|p|json!({
            "login":p["login"],"uid":p["uid"],"name":p["name"],"group":p["group"],"included":p["included"]
        })).collect();
        let mut out = json!({"generated":generated,"people":people,"onec":onec});
        out["tasks"] = Value::Array(tasks);
        out["documents"] = Value::Array(documents);
        return Ok(out);
    }
    let people:Vec<_>=visible.iter().zip(&configured).map(|(p,member)|{
        let department=text(&p.entry["department"]);
        let dept=v.rules["departments"].get(department).and_then(Value::as_str).unwrap_or(department);
        json!({"login":p.login,"uid":p.uid,"name":p.name,"position":p.entry["title"],
            "group":member["group"],"included":member["included"],"dept":if dept.is_empty(){"Без отдела"}else{dept},
            "url":team::user_url(origin,p.uid)})
    }).collect();
    let director = integer(&v.cfg["workload"]["director_b24_id"])
        .filter(|id| *id != 0)
        .or_else(|| {
            roster
                .iter()
                .find(|p| {
                    text(&p.entry["title"])
                        .to_lowercase()
                        .contains("исполнительный директор")
                })
                .map(|p| p.uid)
        });
    let mut out = json!({"generated":generated,"portal":portal,"has_data":has_data,"director":director,
        "people":people,"onec":onec});
    out["tasks"] = Value::Array(tasks);
    out["documents"] = Value::Array(documents);
    if manager {
        out["configuration"] = json!({"directions":team::DIRECTIONS,"members":configured});
    }
    Ok(out)
}

//! Local report handlers. The dashboard's section guard runs before this router.
use chrono::{Datelike, NaiveDate};
use rusqlite::{types::ValueRef, Connection, Params};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use ttk_dashboard::{Reply, View};

mod changes;
mod funnels;
mod kpi_sql;
mod partners;
mod reviews;

type Checked<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;
fn s(x: &Value) -> &str {
    x.as_str().unwrap_or_default()
}
fn n(x: &Value) -> f64 {
    x.as_f64().unwrap_or_default()
}
fn i(x: &Value) -> i64 {
    x.as_i64().unwrap_or_default()
}
fn yes(x: &Value) -> bool {
    match x {
        Value::Bool(b) => *b,
        Value::Number(_) => n(x) != 0.,
        Value::String(v) => !v.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
        _ => false,
    }
}
fn q<'a>(v: &'a View<'_>, k: &str) -> &'a str {
    v.q.get(k).map(String::as_str).unwrap_or_default()
}
fn group_key(k: &str) -> &str {
    match k {
        "Отдел логистики" | "Отдел логистики (ОЛ)" => "ОЛ",
        _ => k,
    }
}
fn roster<'a>(v: &'a View<'_>) -> impl Iterator<Item = &'a Value> {
    let me = v.me;
    let dep = group_key(s(&me["department"]));
    v.cfg["employees"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(move |e| {
            me["role"] == "manager"
                || e["login"] == me["login"]
                || (me["view_dept_kpi"] == true
                    && !dep.is_empty()
                    && group_key(s(&e["department"])) == dep)
        })
}

fn rows(db: &Connection, sql: &str, params: impl Params) -> Checked<Vec<Value>> {
    let mut stmt = db.prepare(sql)?;
    let names: Vec<_> = stmt
        .column_names()
        .into_iter()
        .map(str::to_string)
        .collect();
    let mut rows = stmt.query(params)?;
    let mut out = vec![];
    while let Some(row) = rows.next()? {
        let mut item = serde_json::Map::with_capacity(names.len());
        for (index, key) in names.iter().enumerate() {
            let val = match row.get_ref(index)? {
                ValueRef::Null => Value::Null,
                ValueRef::Text(bytes) => Value::from(std::str::from_utf8(bytes)?),
                ValueRef::Integer(k) => k.into(),
                ValueRef::Real(v) => v.into(),
                _ => return Err("unexpected binary value".into()),
            };
            item.insert(key.clone(), val);
        }
        out.push(Value::Object(item));
    }
    Ok(out)
}

fn date(x: &str, default: NaiveDate) -> Checked<String> {
    if x.is_empty() {
        return Ok(default.to_string());
    }
    let d = NaiveDate::parse_from_str(x, "%Y-%m-%d")?;
    if d.year() < 1 || d.to_string() != x {
        return Err("Invalid date".into());
    }
    Ok(x.to_owned())
}

fn round(value: f64, digits: usize) -> f64 {
    format!("{value:.digits$}").parse().unwrap_or(value)
}
fn sum(it: impl IntoIterator<Item = f64>) -> f64 {
    let (mut total, mut carry) = (0.0_f64, 0.0_f64);
    for value in it {
        let next = total + value;
        carry += if total.abs() >= value.abs() {
            (total - next) + value
        } else {
            (value - next) + total
        };
        total = next;
    }
    total + carry
}
pub fn export(v: &View<'_>) -> Checked<crate::http::Output> {
    use crate::http::Output;
    let (data, filename) = match v.path {
        "/api/supplier-directory.xlsx" => {
            let data = partners::directory(v)?;
            if !yes(&data["meta"]["synced_at"]) {
                return Ok(Output::error(
                    409,
                    "Дождитесь первой загрузки базы поставщиков из 1С",
                ));
            }
            (data, "supplier-directory.xlsx")
        }
        "/api/carriers.xlsx" => (partners::carriers(v)?, "carriers.xlsx"),
        _ => return Err("unexpected workbook".into()),
    };
    let bytes = crate::exports::workbook(v.path, &data, q(v, "search"))?;
    let mut out = Output::data(
        200,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        bytes,
    );
    out.header(
        "Content-Disposition",
        format!("attachment; filename=\"{filename}\""),
    );
    Ok(out)
}

pub fn respond(v: &View<'_>, token: &str) -> Option<Reply> {
    if v.method != "GET" {
        return changes::respond(v, token);
    }
    let result = match v.path {
        "/api/kpi-deleted" => return reviews::listing(v),
        "/api/overview" | "/api/employee" | "/api/employee-trend" => return kpi_sql::respond(v),
        "/api/funnel" if !matches!(q(v, "kind"), "" | "deals" | "leads" | "marketing") => {
            return Some(Ok((400, json!({"error":"Неизвестная воронка"}))))
        }
        "/api/call-funnel" => return ttk_dashboard::kpi::call_funnel(v),
        "/api/funnel" => funnels::build(v),
        "/api/suppliers" => partners::suppliers(v),
        "/api/supplier-directory" => partners::directory(v),
        "/api/carriers" => partners::carriers(v),
        _ => return None,
    };
    Some(Ok((200, result.ok()?)))
}

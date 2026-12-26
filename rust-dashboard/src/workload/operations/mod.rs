//! Sales and supply reports over observation-time snapshots of 1C and Bitrix.
//! A requested period controls actions. The open queue is evaluated separately
//! as of the most recent successful observation of each source.
mod aggregate;
mod audit;
mod comparison;
mod detail;
mod graph;
mod quotes;
mod records;
mod storage;
mod supply;

use super::{
    dates::{day, local_time, stamp},
    error, rows, team, text, truth, Response, Result, View,
};
use crate::access::iso as full_stamp;
use chrono::{NaiveDate, NaiveDateTime as Time, Timelike};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

const SOURCES: [&str; 2] = ["onec", "bitrix"];
const ALL: &str = "Все";

fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn otherwise<'a>(v: &'a Value, alternative: &'a Value) -> &'a Value {
    if truth(v) {
        v
    } else {
        alternative
    }
}
fn scalar(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        _ => v.to_string(),
    }
}
fn number(v: &Value) -> Option<f64> {
    let n = match v {
        Value::Bool(value) => {
            if *value {
                1.
            } else {
                0.
            }
        }
        Value::String(s) => s.trim().parse().ok()?,
        _ => v.as_f64()?,
    };
    n.is_finite().then_some(n)
}

fn at(v: &Value) -> Option<Time> {
    local_time(text(v))
}
fn seconds(t: Time) -> Time {
    t.with_nanosecond(0).unwrap()
}
fn end_of_day(d: NaiveDate) -> Time {
    d.and_hms_micro_opt(23, 59, 59, 999_999).unwrap()
}
fn deadline(value: &Value) -> Option<Time> {
    at(value).map(|d| {
        if d.time() == chrono::NaiveTime::MIN {
            end_of_day(d.date())
        } else {
            d
        }
    })
}
fn source_idx(v: &Value) -> usize {
    usize::from(v["_source"] == "bitrix")
}
fn query<'a>(v: &'a View<'_>, key: &str, default: &'a str) -> &'a str {
    v.q.get(key)
        .map(String::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(default)
}

struct Staff<'a> {
    manager: bool,
    employees: Vec<&'a Value>,
    by_login: HashMap<&'a str, &'a Value>,
    aliases: HashMap<String, &'a str>,
}

impl<'a> Staff<'a> {
    fn new(v: &View<'a>) -> Result<Self> {
        let manager = v.me["role"] == "manager";
        let employees: Vec<_> = v.cfg["employees"]
            .as_array()
            .ok_or("missing staff")?
            .iter()
            .filter(|e| team::visible(v.me, e))
            .collect();
        let mut aliases = HashMap::new();
        let mut by_login = HashMap::new();
        for e in &employees {
            let login = e["login"].as_str().ok_or("missing employee identity")?;
            by_login.insert(login, *e);
            for key in ["login", "name", "onec_manager", "b24_user_id"] {
                if !e[key].is_null() {
                    aliases.insert(audit::casefold(scalar(&e[key]).trim()), login);
                }
            }
        }
        Ok(Self {
            manager,
            employees,
            by_login,
            aliases,
        })
    }
    fn identity(&self, value: &Value) -> Value {
        if value.is_null() {
            return Value::Null;
        }
        let raw = scalar(value);
        match self.aliases.get(&audit::casefold(raw.trim())) {
            Some(login) => Value::from(*login),
            None => Value::String(raw),
        }
    }
    fn employee(&self, login: &Value) -> &Value {
        self.by_login
            .get(text(login))
            .copied()
            .unwrap_or(&Value::Null)
    }
    fn can_read(&self, doc: &Value) -> bool {
        self.manager
            || ["owner", "sales_owner"].iter().any(|key| {
                doc[*key]
                    .as_str()
                    .is_some_and(|owner| self.by_login.contains_key(owner))
            })
    }
    fn options(&self) -> Vec<Value> {
        self.employees
            .iter()
            .map(|e| json!({"login":e["login"],"name":otherwise(&e["name"],&e["login"])}))
            .collect()
    }
}

struct Filter<'a> {
    first: NaiveDate,
    last: NaiveDate,
    cutoff: Time,
    kind: &'a str,
    employee: &'a str,
    channel: &'a str,
}
impl Filter<'_> {
    fn sales(&self) -> bool {
        self.kind == "sales"
    }
    fn selected(&self, owner: &Value) -> bool {
        self.employee == ALL || owner == self.employee
    }
}

fn date_query(v: &View<'_>, name: &str, default: NaiveDate) -> Option<NaiveDate> {
    let raw = query(v, name, "");
    if raw.is_empty() {
        Some(default)
    } else {
        day(raw)
    }
}

pub(super) fn supports(method: &str, path: &str) -> bool {
    matches!(
        (method, path),
        (
            "GET",
            "/api/operations"
                | "/api/operations/document"
                | "/api/operations/prices"
                | "/api/operations/price-comparison"
        ) | (
            "POST",
            "/api/operations/item-scope"
                | "/api/operations/price-approval"
                | "/api/operations/deadline-approval"
        )
    )
}

pub(super) fn handle(v: &View<'_>) -> Result<Response> {
    if text(&v.me["login"]).is_empty() {
        return Ok(error(401, "Требуется вход"));
    }
    let panel = v.path == "/api/operations";
    let kind = if panel {
        query(v, "kind", "sales")
    } else {
        "sales"
    };
    let bad_date = || error(400, "Дата указывается в формате ГГГГ-ММ-ДД");
    if v.me["role"] != "manager" {
        let dept = team::department(text(&v.me["department"]));
        let granted = match dept {
            "ОП" | "Отдел продаж" | "Отдел продаж (ОП)" => {
                kind == "sales"
            }
            "ОС" | "Отдел снабжения" | "Отдел снабжения (ОС)" | "ОЛ" => {
                kind == "logistics"
            }
            _ => false,
        };
        if !granted {
            return Ok(error(403, "Направление метрик закрыто для вашего отдела"));
        }
        if v.method == "GET" && date_query(v, "date_to", v.now.date()).is_none() {
            return Ok(bad_date());
        }
    }
    if v.method == "POST" && v.me["role"] != "manager" {
        return Ok(error(403, "Доступно только руководителю"));
    }
    let Some(last) = date_query(v, "date_to", v.now.date()) else {
        return Ok(bad_date());
    };
    let Some(first) = date_query(v, "date_from", last) else {
        return Ok(bad_date());
    };
    if first > last {
        return Ok(error(400, "Начало периода позже его конца"));
    }
    if !matches!(kind, "sales" | "supply") {
        return Ok(error(400, "Неизвестная панель"));
    }
    let staff = Staff::new(v)?;
    let employee = if panel { query(v, "emp", ALL) } else { ALL };
    if employee != ALL && !staff.by_login.contains_key(employee) {
        return Ok(error(400, "Сотрудник не найден"));
    }
    let channel = if panel { query(v, "channel", ALL) } else { ALL };
    if !matches!(channel, ALL | "Прямые" | "Тендеры") {
        return Ok(error(400, "Неизвестный канал"));
    }
    let filter = Filter {
        kind,
        first,
        last,
        employee,
        channel,
        cutoff: v.now.min(end_of_day(last)),
    };
    let tx =
        v.db.is_autocommit()
            .then(|| v.db.unchecked_transaction())
            .transpose()?;
    if !panel {
        if v.method == "POST" && !crate::access::same_staff_revision(v.db, v.cfg)? {
            return Ok(error(403, "Доступ изменился. Обновите страницу."));
        }
        let response = detail::run(v, &staff, &filter)?;
        if let Some(tx) = tx {
            tx.commit()?;
        }
        return Ok(response);
    }
    let snapshot = storage::read(v.db, &staff, &filter)?;
    if let Some(tx) = tx {
        tx.commit()?;
    }
    Ok((200, aggregate::build(snapshot, &staff, &filter)?))
}

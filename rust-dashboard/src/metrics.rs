//! Native, read-only matrix and registry reports for /api/metrics.

use crate::{access, Reply, View};
use chrono::{Datelike, NaiveDate, NaiveDateTime};
use rusqlite::{types::ValueRef, Connection};
use serde_json::{json, Map, Value};
use std::collections::HashMap;

pub(crate) mod catalog;
mod logistics;
mod sales;
mod supply;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}

use crate::access::truthy as truth;

fn or<'a>(value: &'a Value, fallback: &'a Value) -> &'a Value {
    if truth(value) {
        value
    } else {
        fallback
    }
}

fn label<'a>(table: &'a [[&str; 2]], status: &'a str) -> &'a str {
    table
        .iter()
        .find(|r| r[0] == status)
        .map_or(status, |r| r[1])
}

pub(crate) use crate::access::parse_date;

fn day(v: &Value) -> Option<NaiveDate> {
    let s = v.as_str()?;
    parse_date(s.get(..10).unwrap_or(s))
}

pub(crate) fn department(person: &Value) -> &str {
    match text(&person["department"]) {
        "Отдел логистики" | "Отдел логистики (ОЛ)" => "ОЛ",
        s => s,
    }
}

/// Equivalent of department_reports.reader. Restrict every source query,
/// including lookups for the CRM, debt and acceptance flags, before projecting
/// rows. Login values are bound as a JSON parameter, never part of SQL text.
struct Reader<'a> {
    db: &'a Connection,
    names: HashMap<&'a str, &'a str>,
    scope: Option<String>,
}

impl<'a> Reader<'a> {
    fn new(view: &'a View<'_>) -> Option<Self> {
        let manager = view.me["role"] == "manager";
        let dept = department(view.me);
        let include_dept = !dept.is_empty() && truth(&view.me["view_dept_kpi"]);
        let mut names = HashMap::new();
        for person in view.cfg["employees"].as_array()? {
            if manager
                || person["login"] == view.me["login"]
                || (include_dept && department(person) == dept)
            {
                names.insert(person["login"].as_str()?, person["name"].as_str()?);
            }
        }
        let scope = if manager {
            None
        } else {
            if !names.contains_key(view.me["login"].as_str()?) {
                return None;
            }
            Some(serde_json::to_string(&names.keys().copied().collect::<Vec<_>>()).ok()?)
        };
        Some(Self {
            db: view.db,
            names,
            scope,
        })
    }

    fn rows(
        &self,
        table: &'static str,
        columns: &'static str,
        condition: &'static str,
        order: &'static str,
    ) -> Result<Vec<Value>> {
        let (prefix, guard) = if self.scope.is_some() {
            let guard = match table {
                "transport_requests" => "emp IN dept_people OR sales_manager IN
                    (SELECT onec_manager FROM employees WHERE login IN dept_people AND onec_manager <> '')",
                "sales_actions" => "obj_id IN (SELECT id FROM sales_objects WHERE emp IN dept_people)",
                "sales_objects"|"forwarder_orders"|"supply_funnel"|"supplier_orders"|
                    "sales"|"receivables"|"crm_deals" => "emp IN dept_people",
                _ => return Err("unsupported department source".into()),
            };
            (
                "WITH dept_people(login) AS (SELECT value FROM json_each(?1))",
                guard,
            )
        } else {
            ("", "1")
        };
        let sql = format!(
            "{prefix} SELECT {columns} FROM {table} WHERE ({guard}) AND ({condition}) {order}"
        );
        db_rows(self.db, &sql, rusqlite::params_from_iter(self.scope.iter()))
    }
}

pub(crate) fn db_rows(
    db: &Connection,
    sql: &str,
    params: impl rusqlite::Params,
) -> Result<Vec<Value>> {
    let mut stmt = db.prepare(sql)?;
    let keys: Vec<_> = stmt.column_names().into_iter().map(str::to_owned).collect();
    let mut cursor = stmt.query(params)?;
    let mut values = Vec::new();
    while let Some(row) = cursor.next()? {
        let mut item = Map::with_capacity(keys.len());
        for (index, key) in keys.iter().enumerate() {
            let value = match row.get_ref(index)? {
                ValueRef::Null => Value::Null,
                ValueRef::Text(s) => json!(std::str::from_utf8(s)?),
                ValueRef::Integer(n) => json!(n),
                ValueRef::Real(n) if n.is_finite() => json!(n),
                _ => return Err("unexpected report value".into()),
            };
            item.insert(key.clone(), value);
        }
        values.push(Value::Object(item));
    }
    Ok(values)
}

#[derive(Clone, Copy)]
struct Period {
    start: NaiveDate,
    end: NaiveDate,
    now: NaiveDateTime,
}

impl Period {
    fn contains(self, date: NaiveDate) -> bool {
        self.start <= date && date <= self.end
    }
}

fn bad_request(message: &str) -> Option<Reply> {
    Some(Ok((400, json!({"error":message}))))
}

pub fn respond(view: &View<'_>) -> Option<Reply> {
    if view.path != "/api/metrics" {
        return None;
    }
    if let Some(denied) = access::authorize(view) {
        return Some(Ok(denied));
    }
    let kind = view.q.get("kind").map(String::as_str).unwrap_or_default();
    if !matches!(kind, "sales" | "supply" | "logistics") {
        return bad_request("Неизвестный раздел метрик");
    }
    let today = view.now.date();
    let param = |name: &str, default| {
        view.q
            .get(name)
            .filter(|s| !s.is_empty())
            .map_or(Some(default), |s| parse_date(s))
    };
    let (Some(start), Some(end)) = (
        param("date_from", today.with_day(1)?),
        param("date_to", today),
    ) else {
        return bad_request("Дата указывается в формате ГГГГ-ММ-ДД");
    };
    if start > end {
        return bad_request("Начало периода позже его конца");
    }
    let period = Period {
        start,
        end,
        now: view.now,
    };
    let reader = Reader::new(view)?;
    let report = match kind {
        "sales" => sales::build(&reader, period, view),
        "supply" => supply::build(&reader, period, view.cfg),
        "logistics" => logistics::build(&reader, period, view),
        _ => return None,
    };
    Some(Ok((200, report.ok()?)))
}

#[cfg(test)]
mod tests;

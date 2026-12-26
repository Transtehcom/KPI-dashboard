//! Local payment calendar and the manual adjustments allowed by the dashboard.
mod edits;
mod report;
#[cfg(test)]
mod tests;

use crate::access::{parse_date as day, truthy as truth};
use crate::{access, Reply, View};
use chrono::{Datelike, NaiveDate};
use rusqlite::Connection;
use serde_json::{json, Value};

const IN_TYPES: [&str; 2] = ["Отгрузка", "Аванс"];
const OUT_TYPES: [&str; 7] = [
    "Аванс",
    "Изготовление",
    "Фин. платёж",
    "Доставка",
    "Монтаж",
    "Сводно",
    "Прочее",
];
const APPROVALS: [&str; 2] = ["Согласовано", "Не согласовано"];
const PRIORITIES: [&str; 2] = ["Обязательный", "Отложить"];
const RUB: &str = "руб.";

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}
fn cents(n: f64) -> f64 {
    // Decimal formatting rounds the actual binary value, including half cents.
    // Multiplying by 100 first would introduce a second rounding step.
    format!("{n:.2}").parse().unwrap_or(n)
}

fn copy_matches(v: &View<'_>) -> bool {
    let Some(captured) = v.cfg["captured_at"].as_str().filter(|s| !s.is_empty()) else {
        return false;
    };
    v.cfg["test_snapshot"] == 1
        && v.db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM ttk_rust_snapshot WHERE id=1 AND captured_at=?1)",
                [captured],
                |r| r.get::<_, bool>(0),
            )
            .unwrap_or(false)
}

pub fn respond(v: &View<'_>) -> Option<Reply> {
    if v.path != "/api/money" || !matches!(v.method, "GET" | "POST") {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    if !copy_matches(v) {
        return Some(Ok((
            403,
            json!({"error":"Доступно только на локальной копии"}),
        )));
    }
    if v.method == "GET" {
        return report::build(v).ok().map(Ok);
    }
    if v.me["role"] != "manager" {
        return Some(Ok((
            403,
            json!({"error":"Изменять данные может только руководитель"}),
        )));
    }
    // The compatibility layer owns snapshot refresh and its lifecycle.
    if v.body["action"] == "refresh" || !v.body.is_object() || !v.db.is_autocommit() {
        return None;
    }
    Some(edits::save(v))
}

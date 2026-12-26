//! Native call funnel and the call projection shared with the monthly KPI.
use super::sources::activity::{select_calls, timestamp};
use crate::{
    access,
    metrics::{department, parse_date},
    Reply, View,
};
use chrono::{Datelike, Months, NaiveDate, NaiveDateTime, TimeDelta};
use rusqlite::{types::ValueRef, Connection, OptionalExtension, Params};
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashSet};

fn rows(db: &Connection, sql: &str, params: impl Params) -> Option<Vec<Value>> {
    let mut statement = db.prepare(sql).ok()?;
    let size = statement.column_count();
    let mut cursor = statement.query(params).ok()?;
    let mut result = Vec::new();
    while let Some(row) = cursor.next().ok()? {
        let mut cells = Vec::with_capacity(size);
        for i in 0..size {
            cells.push(match row.get_ref(i).ok()? {
                ValueRef::Null => Value::Null,
                ValueRef::Integer(n) => json!(n),
                ValueRef::Real(n) if n.is_finite() => json!(n),
                ValueRef::Text(s) => json!(std::str::from_utf8(s).ok()?),
                _ => return None,
            });
        }
        result.push(Value::Array(cells));
    }
    Some(result)
}

fn stamp(date: NaiveDateTime) -> String {
    if date.and_utc().timestamp_subsec_micros() == 0 {
        date.format("%Y-%m-%dT%H:%M:%S").to_string()
    } else {
        date.format("%Y-%m-%dT%H:%M:%S%.6f").to_string()
    }
}

/// Read call inputs for an already authorized employee. This internal payload
/// never goes to the browser. The exposed funnel projects aggregate counts.
pub fn activity_data(
    v: &View<'_>,
    login: &str,
    first: NaiveDate,
    last: NaiveDate,
    params: &Value,
) -> Option<Value> {
    let person = v.cfg["employees"]
        .as_array()?
        .iter()
        .find(|p| p["login"] == login)?;
    let mode = &v.rules["secretary_by_call_analysis_from"];
    let minimum = params["min_call_seconds"]
        .as_i64()
        .or_else(|| v.cfg["bitrix24"]["min_call_seconds"].as_i64())
        .unwrap_or(120);
    let last_month = last.format("%Y-%m").to_string();
    let use_marks = mode
        .as_str()
        .is_some_and(|s| !s.is_empty() && last_month.as_str() >= s);
    let (marks, joins) = if use_marks {
        (
            "CASE WHEN c.result IS NOT NULL THEN c.secretary END,m.secretary",
            "LEFT JOIN call_analysis c ON c.id=a.id LEFT JOIN call_marks m ON m.id=a.id",
        )
    } else {
        ("NULL,NULL", "")
    };
    let sql = format!(
        "SELECT a.id,a.dt,a.direction,a.duration,a.is_lpr,a.secretary,a.next_step,a.contact,
                     a.next_step_deadline,a.call_started_at,a.company_id,a.crm_activity_id,{marks}
                     FROM activities a {joins}
                     WHERE a.emp=? AND a.kind='call' AND a.dt>=? AND a.dt<=? ORDER BY a.dt,a.id"
    );
    let calls = rows(
        v.db,
        &sql,
        (login, first.to_string(), format!("{last}T23:59:59")),
    )?;
    let mut output = json!({"minimum":minimum,"secretary_from":mode,"now":stamp(v.now)});
    if params["require_next_step"] != false
        && matches!(person["position"].as_str(), Some("pm" | "tender"))
    {
        let coverage =
            v.db.query_row(
                "SELECT date_from,date_to FROM dataset_state WHERE dataset='crm_followups'",
                [],
                |row| Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?)),
            )
            .optional()
            .ok()?;
        if let Some(span) = coverage {
            output["coverage"] = json!(span);
            if !calls.is_empty() {
                let mut lower = NaiveDateTime::MAX;
                let mut upper = NaiveDateTime::MIN;
                for row in &calls {
                    let start = timestamp(&row[9]).or_else(|| timestamp(&row[1]))?;
                    lower = lower.min(start);
                    upper = upper.max(start);
                }
                let last = stamp(upper.checked_add_signed(TimeDelta::days(1))?);
                let followups=rows(v.db,"SELECT id,created,deadline,completed,moves,override_moves,
                    override_baseline,companies FROM crm_followups WHERE present=1 AND created>=? AND created<=?",
                    (stamp(lower),last))?;
                output["followups"] = Value::Array(followups);
            }
        }
    }
    output["calls"] = Value::Array(calls);
    Some(output)
}

fn eligible(db: &Connection) -> Option<HashSet<String>> {
    let mut statement = db.prepare("SELECT login,title FROM employees").ok()?;
    let mut cursor = statement.query([]).ok()?;
    let mut result = HashSet::new();
    while let Some(row) = cursor.next().ok()? {
        let title = row.get::<_, Option<String>>(1).ok()?.unwrap_or_default();
        let normalized = title
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .to_lowercase();
        if matches!(
            normalized.as_str(),
            "менеджер оп"
                | "менеджер отдела продаж"
                | "менеджер по продажам"
                | "тендерный специалист"
                | "специалист тендерного отдела"
                | "ведущий тендерный специалист"
                | "ведущий специалист тендерного отдела"
        ) {
            result.insert(row.get::<_, String>(0).ok()?);
        }
    }
    Some(result)
}

fn has_calls(item: &Value) -> bool {
    item["code"] == "operational_activity"
        || (item["code"] == "base_development"
            && (item["params"].get("touches").is_some()
                || item["params"].get("result_calls_per_day").is_some()))
}

fn rule_boundaries(rules: &[Value], first: NaiveDate, last: NaiveDate) -> Option<Vec<NaiveDate>> {
    let mut starts = BTreeSet::from([first]);
    for item in rules
        .iter()
        .filter(|item| item["enabled"] != false && has_calls(item))
    {
        for key in ["from", "until"] {
            let Some(month) = item[key].as_str().filter(|s| !s.is_empty()) else {
                continue;
            };
            let mut start = format!("{month}-01").parse::<NaiveDate>().ok()?;
            if key == "until" {
                start = start.checked_add_months(Months::new(1))?;
            }
            if first < start && start <= last {
                starts.insert(start);
            }
        }
    }
    Some(starts.into_iter().collect())
}

pub(crate) fn steps_for_call_period(
    totals: [usize; 5],
    params: &Value,
    seconds: i64,
) -> Vec<Value> {
    let threshold = if seconds % 60 == 0 {
        format!("От {} мин", seconds / 60)
    } else {
        format!("От {seconds} с")
    };
    let mut steps = vec![
        json!(["Входящие и исходящие звонки", totals[0]]),
        json!([threshold, totals[1]]),
        json!(["Не секретарь", totals[2]]),
    ];
    if params["require_lpr"] != false {
        steps.push(json!(["Есть информация о ЛПР", totals[3]]));
    }
    if params["require_next_step"] != false {
        steps.push(json!(["Зафиксирован след. шаг", totals[4]]));
    }
    steps
}

fn person_funnel(
    view: &View<'_>,
    person: &Value,
    first: NaiveDate,
    last: NaiveDate,
) -> Option<Value> {
    let login = person["login"].as_str()?;
    let position = person["position"].as_str().unwrap_or_default();
    let rules = view.rules["positions"][position]["items"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let starts = rule_boundaries(rules, first, last)?;
    let multi = starts.len() > 1;
    let fallback = json!({"require_lpr":false});
    let mut kpi = None;
    let mut unique = false;
    let mut minimum = None;
    let mut lpr = None;
    let mut summary = None;
    let mut steps = Vec::new();
    let mut totals = [0usize; 5];
    for (index, &start) in starts.iter().enumerate() {
        let end = if let Some(date) = starts.get(index + 1) {
            date.pred_opt()?
        } else {
            last
        };
        let month = start.format("%Y-%m").to_string();
        let active = rules
            .iter()
            .filter(|it| super::active(it, &month))
            .enumerate()
            .find(|(_, it)| has_calls(it));
        kpi = active.map(|(i, item)| {
            format!(
                "KPI {}. {}",
                i + 1,
                item["title"].as_str().unwrap_or_default()
            )
        });
        let params = active.map_or(&fallback, |(_, item)| &item["params"]);
        unique = params["one_call_per_contact_day"] == true;
        let data = activity_data(view, login, start, end, params)?;
        let result = select_calls(&data, params, true)?;
        for (total, n) in totals.iter_mut().zip(result.counts) {
            *total += n;
        }
        if !multi {
            let seconds = data["minimum"].as_i64()?;
            minimum = Some(seconds);
            lpr = Some(params["require_lpr"] != false);
            summary = result.summary;
            steps = steps_for_call_period(totals, params, seconds);
        }
    }
    if multi {
        steps = vec![
            json!(["Входящие и исходящие звонки", totals[0]]),
            json!(["Длительность по норме месяца", totals[1]]),
            json!(["Не секретарь", totals[2]]),
            json!(["Зачтено по правилам месяца", totals[4]]),
        ];
    }
    Some(json!({
        "login":login,"name":person["name"],"steps":steps,"result":totals[4],
        "followup_summary":summary,"kpi":kpi,"one_per_contact_day":unique,"min_call":minimum,
        "require_lpr":lpr
    }))
}

pub fn call_funnel(view: &View<'_>) -> Option<Reply> {
    if view.path != "/api/call-funnel" {
        return None;
    }
    if let Some(denied) = access::authorize(view) {
        return Some(Ok(denied));
    }
    let today = view.now.date();
    let query = |key: &str| {
        view.q
            .get(key)
            .map(String::as_str)
            .filter(|s| !s.is_empty())
    };
    let (a, b) = (query("date_from"), query("date_to"));
    let (first, last) = if a.is_none() && b.is_none() {
        let start = today.with_day(1)?;
        (start, start.checked_add_months(Months::new(1))?.pred_opt()?)
    } else {
        let first = parse_date(a.unwrap_or("2000-01-01"));
        let last = b.map_or(Some(today), parse_date);
        let (Some(first), Some(last)) = (first, last) else {
            return Some(Ok((
                400,
                json!({"error":"Дата указывается в формате ГГГГ-ММ-ДД"}),
            )));
        };
        (first, last)
    };
    if first > last {
        return Some(Ok((400, json!({"error":"Начало периода позже его конца"}))));
    }
    let staff = view.cfg["employees"].as_array()?;
    let allowed = eligible(view.db)?;
    let dept = department(view.me);
    let include_dept = view.me["view_dept_kpi"] == true && !dept.is_empty();
    let mut people = Vec::new();
    let mut minimum = HashSet::new();
    for login in query("login")
        .unwrap_or("")
        .split(',')
        .filter(|s| !s.is_empty())
        .take(20)
    {
        if !allowed.contains(login) {
            continue;
        }
        let Some(person) = staff.iter().find(|p| p["login"] == login) else {
            continue;
        };
        let granted = view.me["role"] == "manager"
            || view.me["login"] == login
            || (include_dept && dept == department(person));
        if !granted {
            people.push(json!({"login":login,"error":"Нет доступа к воронке звонков сотрудника"}));
            continue;
        }
        let result = person_funnel(view, person, first, last)?;
        minimum.insert(result["min_call"].as_i64());
        people.push(result);
    }
    let threshold = if minimum.len() == 1 {
        minimum.into_iter().next().flatten()
    } else {
        None
    };
    Some(Ok((
        200,
        json!({"date_from":first,"date_to":last,"min_call":threshold,"people":people}),
    )))
}

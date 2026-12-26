//! Logistics queues and movement. Deletions affect the current queue and
//! registry only. The period tile includes them, as does the status breakdown.
use super::catalog::{FORWARDER_STATUSES, LOGISTICS_STAGES, TRANSPORT_STATUSES};
use super::{day, label, or, parse_date, text, truth, Period, Reader, Result, View};
use chrono::{Datelike, Months, NaiveDate};
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;

const LOGIST: &str = "Логист";
const NO_HISTORY: &str = "В поручении экспедитору нет истории статусов";

fn calc(status: &str) -> bool {
    matches!(status, "Поступила" | "ВРаботе")
}

fn assigned_stage(status: &str) -> Option<usize> {
    match status {
        "ГотовКОтгрузке" | "ПоискТС" | "НазначенаМашина" => {
            Some(1)
        }
        "ВПути" => Some(2),
        "ГотовКВыдачи" => Some(3),
        "Выдан" | "Завершено" => Some(4),
        _ => None,
    }
}

fn delta(plan: &Value, actual: &Value) -> Option<i64> {
    Some((day(plan)? - day(actual)?).num_days())
}

fn born(row: &Value) -> &Value {
    or(&row["created_at"], &row["dt"])
}

fn day_at(at: &str) -> Result<NaiveDate> {
    Ok(parse_date(at.get(..10).unwrap_or(at)).ok_or("invalid logistics timestamp")?)
}

fn keep_max(dest: &mut Option<i64>, candidate: i64) {
    *dest = Some(dest.map_or(candidate, |current| current.max(candidate)));
}

#[derive(Default)]
struct Calculation {
    came: usize,
    left: usize,
    oldest: Option<i64>,
}

// Copied requests can carry earlier status changes. Clamp each timestamp to
// the creation time. Multiple visits to calculation count separately.
fn movement(row: &Value, history: &[Value], period: Period, stats: &mut Calculation) -> Result<()> {
    let birth = text(born(row));
    let today = period.now.date();
    let mut latest = None;
    let mut inside = false;
    if history.is_empty() && calc(text(&row["status"])) {
        let start = day_at(birth)?;
        stats.came += usize::from(period.contains(start) && start <= today);
        latest = Some(start);
    }
    for event in history {
        let next = calc(text(&event[0]));
        if inside != next {
            let at = day_at(text(&event[1]).max(birth))?;
            if next {
                stats.came += usize::from(period.contains(at) && at <= today);
                latest = Some(at);
            } else {
                stats.left += usize::from(period.contains(at));
            }
            inside = next;
        }
    }
    if calc(text(&row["status"])) {
        if let Some(start) = latest {
            keep_max(&mut stats.oldest, (today - start).num_days());
        }
    }
    Ok(())
}

fn request_row(row: &Value, history: &[Value]) -> Value {
    let closed = history
        .iter()
        .filter(|e| matches!(text(&e[0]), "Отработана" | "Отменена"))
        .filter_map(|e| e[1].as_str())
        .map(|s| s.get(..19).unwrap_or(s))
        .max();
    let closed = json!(closed);
    let status = if row["status"].is_null() {
        Value::Null
    } else {
        json!(label(TRANSPORT_STATUSES, text(&row["status"])))
    };
    json!({
        "doc":row["doc"],"dt":born(row),"status":status,"route":or(&row["route"],&row["address"]),
        "carrier":row["carrier"],"customer":row["sales_manager"],"plan":row["cost"],"due":row["due_at"],
        "closed":closed,"late_delta":delta(&row["due_at"],&closed)
    })
}

fn forwarder_row(row: &Value) -> Value {
    let status = text(&row["status"]);
    json!({
        "doc":row["doc"],"dt":born(row),"status":if status.is_empty() {"—"} else {label(FORWARDER_STATUSES,status)},
        "logist":LOGIST,"ship_date":row["ship_date"],"delivery_date":row["delivery_date"],
        "route":row["route"],"carrier":row["carrier"],"plan":row["plan_sum"],"fact":row["fact_sum"],
        "dop":row["dop"],"dof":row["dof"],"dpp":row["dpp"],"dfp":row["dfp"],
        "ship_delta":delta(&row["dop"],&row["dof"]),"delivery_delta":delta(&row["dpp"],&row["dfp"])
    })
}

fn forwarder_stage(index: usize, count: usize, oldest: Option<i64>, overdue: usize) -> Value {
    let [key, title, note] = LOGISTICS_STAGES[index];
    let last = index == 4;
    let deadline = match index {
        1 => Some("плановая дата отгрузки"),
        2 => Some("плановая дата поставки"),
        _ => None,
    };
    json!({
        "key":key,"title":title,"sourced":true,"note":note,"now":count,"came":null,"left":null,"final":last,
        "max_days":oldest,"overdue":deadline.map(|_|overdue),
        "hints":{
            "now":if last {"Поручения выбранного периода (по дате поручения)"} else {""},
            "came":NO_HISTORY,"left":NO_HISTORY,
            "max_days":if last {"Конечный этап"} else {"С даты поручения: истории статусов в 1С нет"},
            "overdue":deadline.map(|s|format!("Прошла {s} в поручении"))
                        .unwrap_or_else(||"Плановой даты для этого этапа в поручении нет".into())
        }
    })
}

pub(super) fn build(reader: &Reader<'_>, period: Period, view: &View<'_>) -> Result<Value> {
    let today = period.now.date();
    let first = today.with_day(1).ok_or("invalid month")?;
    let months = view.cfg["sync"]["months_back"].as_i64().unwrap_or(6);
    let distance = Months::new(u32::try_from(months.unsigned_abs())?);
    let since = if months < 0 {
        first.checked_add_months(distance)
    } else {
        first.checked_sub_months(distance)
    }
    .ok_or("invalid synchronization window")?
    .to_string();
    let from = period.start.to_string();
    let to = period.end.to_string();
    let in_range =
        |row: &Value| from.as_str() <= text(&row["dt"]) && text(&row["dt"]) <= to.as_str();
    let requests = reader.rows("transport_requests", "*", "1", "ORDER BY created_at DESC")?;
    let available = !requests.is_empty();
    let mut totals = [0usize; 5];
    let mut oldest = [None; 5];
    let mut late = [0usize; 5];
    let mut statuses: BTreeMap<String, usize> = BTreeMap::new();
    let mut activity = Calculation::default();
    let (mut total, mut deleted) = (0usize, 0usize);
    let mut registry = Vec::new();
    for row in &requests {
        let selected = in_range(row);
        let status = text(&row["status"]);
        let removed = truth(&row["deleted"]);
        if selected {
            total += 1;
            deleted += usize::from(removed);
            let name = if status.is_empty() {
                "—"
            } else {
                label(TRANSPORT_STATUSES, status)
            };
            *statuses.entry(name.to_string()).or_default() += 1;
        }
        let live = text(&row["dt"]) >= since.as_str();
        if removed || (!live && !selected) {
            continue;
        }
        let history: Vec<Value> = match text(&row["history"]) {
            "" | "null" => vec![],
            s => serde_json::from_str(s)?,
        };
        if live {
            totals[0] += usize::from(calc(status));
            movement(row, &history, period, &mut activity)?;
        }
        if selected {
            registry.push(request_row(row, &history));
        }
    }
    let mut by_status: Vec<_> = TRANSPORT_STATUSES
        .iter()
        .map(|pair| json!([pair[1], statuses.remove(pair[1]).unwrap_or_default()]))
        .collect();
    by_status.extend(statuses.into_iter().map(|(key, n)| json!([key, n])));
    let [key, title, note] = LOGISTICS_STAGES[0];
    let mut stages = vec![json!({
        "key":key,"title":title,"sourced":true,"note":note,"now":totals[0],
        "came":activity.came,"left":activity.left,"max_days":activity.oldest,"overdue":null,
        "hints":{"overdue":"Срок расчёта в заявке 1С не задан"}
    })];

    let mut forwarders = Vec::new();
    let today_iso = today.to_string();
    let (mut ship_today, mut deliver_today) = (0usize, 0usize);
    for row in reader.rows("forwarder_orders", "*", "NOT deleted", "")? {
        let selected = in_range(&row);
        if selected {
            forwarders.push(forwarder_row(&row));
        }
        let Some(index) = assigned_stage(text(&row["status"])) else {
            continue;
        };
        // The transit tile includes all active trips, even older orders.
        deliver_today += usize::from(index == 2);
        if text(&row["dt"]) < since.as_str() || (index == 4 && !selected) {
            continue;
        }
        totals[index] += 1;
        if index == 4 {
            continue;
        }
        let start = day(born(&row)).ok_or("missing forwarder date")?;
        keep_max(&mut oldest[index], (today - start).num_days());
        ship_today += usize::from(index == 1 && row["ship_date"] == today_iso);
        let date = match index {
            1 => day(&row["ship_date"]),
            2 => day(&row["delivery_date"]),
            _ => None,
        };
        late[index] += usize::from(date.is_some_and(|d| d < today));
    }
    forwarders
        .sort_by(|x, y| (text(&y["dt"]), text(&y["doc"])).cmp(&(text(&x["dt"]), text(&x["doc"]))));
    for i in 1..5 {
        stages.push(forwarder_stage(i, totals[i], oldest[i], late[i]));
    }
    let in_work = totals[..4].iter().sum::<usize>();
    let overdue = late.iter().sum::<usize>();
    let mut groups = Vec::new();
    if totals.iter().any(|n| *n > 0) {
        let stages: Map<_, _> = LOGISTICS_STAGES
            .iter()
            .zip(totals)
            .filter(|(_, count)| *count > 0)
            .map(|(s, n)| (s[0].to_owned(), json!(n)))
            .collect();
        groups.push(json!({"name":LOGIST,"stages":stages,"total":in_work,"overdue":overdue}));
    }
    let mut out = json!({
        "available":available,"date_from":period.start,"date_to":period.end,"today":today,
        "tiles":{"total":total,"deleted":deleted,"in_work":in_work,"overdue":overdue,
            "ship_today":ship_today,"deliver_today":deliver_today},
        "statuses":by_status,"stages":stages,"sourced":["calc","closed","delivered","prepare","transit"],
        "people":groups
    });
    out["forwarder_orders"] = Value::Array(forwarders);
    out["registry"] = Value::Array(registry);
    Ok(out)
}

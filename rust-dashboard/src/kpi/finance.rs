//! Receivables, penalties and historical guarantee payments.
use super::{covered, flag, Review};
use crate::kpi::calendar::{day, Calendar};
use serde_json::{json, Value};

const MANUAL: &str = "1С + ввод руководителя";
const HAND: &str = "Ввод руководителя";
const ONEC: &str = "1С";

fn fines(data: &Value, known: bool) -> Option<Value> {
    let rows = data["fines"].as_array()?;
    if rows.is_empty() && !known && data["checked"] != true {
        return Some(Value::Null);
    }
    let review = Review::new(&data["fine_review"]);
    let mut count = 0usize;
    for id in rows {
        count += usize::from(review.accepted(id.as_str()?, true));
    }
    Some(json!(count))
}

pub(super) fn guarantees(spec: &Value) -> Option<Value> {
    let data = &spec["data"];
    let params = &spec["params"];
    let first = day(&data["first"])?;
    let last = day(&data["last"])?;
    let calendar = Calendar::new(data);
    let returns = Review::new(&data["returns"]);
    let applications = Review::new(&data["applications"]);
    let (mut contracts, mut days, mut on_time, mut total) = (0i64, 0i64, 0usize, 0usize);
    for row in data["guarantees"].as_array()? {
        let id = row[0].as_str()?;
        let returned = day(&row[4]);
        match row[1].as_str().unwrap_or("") {
            "contract" => {
                let Some(paid) = returned.filter(|d| first <= *d && *d <= last) else {
                    continue;
                };
                if let Some(start) = day(&row[2]).filter(|_| returns.accepted(id, true)) {
                    contracts += 1;
                    days += (paid - start).num_days();
                }
            }
            "application" => {
                let Some(start) = day(&row[3]).filter(|d| first <= *d && *d <= last) else {
                    continue;
                };
                if applications.excluded(id) {
                    continue;
                }
                let auto = returned.is_some_and(|paid| calendar.between(start, paid) <= 1);
                on_time += usize::from(applications.accepted(id, auto));
                total += 1;
            }
            _ => {}
        }
    }
    let mean = (contracts > 0).then(|| days as f64 / contracts as f64);
    let share = (total > 0).then(|| on_time as f64 / total as f64);
    let known = data["any_penalty"] == true;
    Some(json!({"components":[
        {"fact":mean,"target":params["contract_return_days_max"],"op":"<="},
        {"fact":share,"target":params["unblock_share_min"]},
        {"fact":fines(data,known)?,"target":params["penalties_max"],"op":"<=","source":if known{ONEC}else{HAND}}
    ]}))
}

pub(super) fn historical_sales(spec: &Value) -> Option<Value> {
    let data = &spec["data"];
    let params = &spec["params"];
    let first = day(&data["first"])?;
    let asof = day(&data["asof"])?;
    let payments = Review::new(&data["payments"]);
    let overdue = Review::new(&data["review"]);
    let rows = data["rows"].as_array()?;
    let (mut on_time, mut total, mut worst) = (0usize, 0usize, 0i64);
    for row in rows {
        let id = row[0].as_str()?;
        let Some(due) = day(&row[2]).filter(|d| *d <= asof) else {
            continue;
        };
        let paid = day(&row[3]);
        if due >= first && !payments.excluded(id) {
            total += 1;
            on_time += usize::from(payments.accepted(id, paid.is_some_and(|d| d <= due)));
        }
        if paid.is_some_and(|d| d < first) || !overdue.accepted(id, true) {
            continue;
        }
        let end = paid.unwrap_or(asof).min(asof);
        worst = worst.max((end - due).num_days());
    }
    let share = (total > 0).then(|| on_time as f64 / total as f64);
    let threshold = &params["overdue_days_max"];
    let mut result = json!({"components":[
        {"fact":share,"target":1,"source":MANUAL},
        {"fact":(!rows.is_empty()).then_some(worst),"target":threshold,"op":"<=","source":MANUAL}
    ]});
    if worst as f64 > threshold.as_f64()? && params["zero_all_if_overdue"] == true {
        result["zero_all"]=json!(format!(
            "Просрочка дебиторской задолженности {worst} дн. (более {threshold}). По регламенту KPI не выплачивается."
        ));
    }
    Some(result)
}

fn worst_overdue(data: &Value) -> Option<i64> {
    let first = day(&data["first"])?;
    let asof = day(&data["asof"])?;
    let review = Review::new(&data["review"]);
    let calendar = Calendar::new(data);
    let mut worst = 0;
    for row in data["rows"].as_array()? {
        // id, ship_date, due_date, paid_date, amount, order_date, planned_amount, history.
        let id = row[0].as_str()?;
        if !review.accepted(id, true) || day(&row[5]).is_some_and(|d| d > asof) {
            continue;
        }
        let history = row[7].as_str().filter(|s| !s.is_empty());
        let states: Vec<Value> = match history {
            Some(s) => serde_json::from_str(s).ok()?,
            None => vec![],
        };
        let latest = states
            .iter()
            .rev()
            .find(|state| state["at"].as_str() <= data["asof"].as_str());
        // Before the first history entry the order has no outstanding shipment.
        if history.is_some() && latest.is_none() {
            continue;
        }
        let field = |key: &str, i: usize| latest.and_then(|s| s.get(key)).unwrap_or(&row[i]);
        let edits = &data["overrides"][id];
        let due = edits
            .get("due_date")
            .unwrap_or_else(|| field("due_date", 2));
        let Some(due) = day(due) else {
            continue;
        };
        let source_paid = field("paid_date", 3);
        let manual = edits.get("paid_date").filter(|v| !v.is_null());
        let paid = day(manual.unwrap_or(source_paid));
        if paid.is_some_and(|d| d < first) {
            continue;
        }
        let shipped = field("ship_date", 1);
        let mut amount = field("amount", 4).as_f64().unwrap_or_default();
        if manual.is_some() && flag(source_paid) && amount == 0.0 && flag(shipped) {
            amount = field("planned_amount", 6)
                .as_f64()
                .filter(|n| *n != 0.0)
                .or_else(|| row[4].as_f64())
                .unwrap_or_default();
        }
        if amount <= 0.0 || day(shipped).is_some_and(|d| d > asof) {
            continue;
        }
        let end = paid.unwrap_or(asof).min(asof);
        worst = worst.max(calendar.between(due, end));
    }
    Some(worst)
}

pub(super) fn current(spec: &Value, ctx: &Value) -> Option<Value> {
    let data = &spec["data"];
    let params = &spec["params"];
    let onec = data["onec"] == true;
    let known = onec || !data["rows"].as_array()?.is_empty();
    let worst = if known {
        Some(worst_overdue(data)?)
    } else {
        None
    };
    let threshold = params["scale"][0][0].as_f64().unwrap_or(7.0);
    let mut components = vec![json!({"fact":worst,"target":threshold,"op":"<=",
                                     "source":if onec {ONEC} else {MANUAL}})];
    let mut out = json!({});
    if ctx["payout"]["mode"] != "proportional" {
        if let Some(days) = worst {
            let ratio = params["scale"]
                .as_array()?
                .iter()
                .find(|row| row[0].as_f64().is_some_and(|d| days as f64 <= d))
                .and_then(|row| row[1].as_f64())
                .unwrap_or(0.0);
            out["payout_share"] = json!(ratio);
        }
    }
    if params["penalties_zero"] == true {
        let sourced = covered(data, "penalties");
        let penalty = fines(data, sourced)?;
        out["payout_pending"] = json!(!known || penalty.is_null());
        out["penalty_zero"] = json!(flag(&penalty));
        components
            .push(json!({"fact":penalty,"target":0,"op":"<=","source":if sourced{ONEC}else{HAND}}));
    }
    out["components"] = Value::Array(components);
    Some(out)
}

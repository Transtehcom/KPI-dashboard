//! Purchasing, credit terms and customer-level delivery KPIs.
use super::{flag, Review};
use crate::kpi::score::{Sum, EPS};
use serde_json::{json, Value};
use std::collections::HashMap;

const MANUAL: &str = "1С + ввод руководителя";

fn text(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| !s.is_empty())
}

fn delivery_key(row: &Value) -> Option<String> {
    if let Some(key) = text(&row[1]) {
        return Some(key.to_owned());
    }
    if let (Some(order), Some(date)) = (text(&row[2]), text(&row[3])) {
        return Some(format!("number:{order}:{}", date.get(..4).unwrap_or(date)));
    }
    Some(format!("supplier:{}", row[0].as_str()?))
}

fn delivery(data: &Value, params: &Value) -> Option<Value> {
    let (first, last, asof, today) = (
        data["first"].as_str()?,
        data["last"].as_str()?,
        data["asof"].as_str()?,
        data["today"].as_str()?,
    );
    let mut groups: HashMap<String, Vec<&Value>> = HashMap::new();
    for row in data["rows"].as_array()? {
        groups.entry(delivery_key(row)?).or_default().push(row);
    }
    let review = Review::new(&data["review"]);
    let (mut late, mut total) = (0usize, 0usize);
    for (key, rows) in groups {
        if review.excluded(&key) {
            continue;
        }
        let Some(plan) = rows.iter().filter_map(|row| text(&row[4])).min() else {
            continue;
        };
        if plan < first || plan > last {
            continue;
        }
        let actual = if let Some(date) = data["overrides"].get(&key) {
            text(date)
        } else {
            rows.iter().filter_map(|r| text(&r[5])).max()
        };
        let pending = plan >= today && actual.is_none_or(|d| d > asof);
        let on_time = actual.is_some_and(|date| date <= asof && date <= plan);
        let complete = rows.iter().all(|r| flag(&r[6]));
        let repaired = rows
            .iter()
            .all(|r| !flag(&r[7]) || text(&r[8]).is_some_and(|d| d <= asof && d <= plan));
        let auto = (!pending).then_some(on_time && complete && repaired);
        late += usize::from(review.resolve(&key, auto) == Some(false));
        total += 1;
    }
    let share = (total > 0).then(|| late as f64 / total as f64);
    Some(
        json!({"components":[{"fact":share,"target":params["late_share_max"],"op":"<=","source":MANUAL}]}),
    )
}

fn grouped_rubles(amount: f64) -> String {
    let digits = format!("{amount:.0}");
    let mut out = String::new();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(' ');
        }
        out.push(c);
    }
    out
}

fn deferred(data: &Value, params: &Value) -> Option<Value> {
    let threshold = params["threshold"].as_f64()?;
    let min_share = params["deferred_share_min"].as_f64()? - EPS;
    let min_days = params["deferral_days_min"].as_f64()?;
    let weighted = params["basis"] == "amount";
    let review = Review::new(&data["review"]);
    let mut pending = false;
    let (mut total, mut good) = (Sum::default(), Sum::default());
    let mut index = HashMap::new();
    let mut groups: Vec<(Vec<&str>, Sum)> = Vec::new();
    for row in data["rows"].as_array()? {
        // id, doc, amount_novat, deferred_share, deferral_days, lot, customer_order, supplier.
        let id = row[0].as_str()?;
        let Some(amount) = row[2].as_f64() else {
            continue;
        };
        if amount < threshold {
            let key = if let Some(lot) = text(&row[5]) {
                ("lot", lot, None)
            } else if let Some(order) = text(&row[6]) {
                ("order", order, row[7].as_str())
            } else {
                continue;
            };
            let n = *index.entry(key).or_insert_with(|| {
                groups.push((Vec::new(), Sum::default()));
                groups.len() - 1
            });
            groups[n].0.push(text(&row[1]).unwrap_or(id));
            groups[n].1.add(amount);
            continue;
        }
        if review.excluded(id) {
            continue;
        }
        let auto = row[3]
            .as_f64()
            .zip(row[4].as_f64())
            .map(|(fraction, days)| fraction >= min_share && days >= min_days);
        let value = if weighted { amount } else { 1.0 };
        total.add(value);
        match review.resolve(id, auto) {
            Some(true) => good.add(value),
            Some(false) => {}
            None => pending = true,
        }
    }
    let warnings: Vec<_> = groups
        .into_iter()
        .filter(|(docs, sum)| docs.len() > 1 && sum.value() >= threshold)
        .map(|(docs, sum)| {
            format!(
                "KPI 2: возможное дробление заказа — {} на {} ₽ без НДС",
                docs.join(", "),
                grouped_rubles(sum.value())
            )
        })
        .collect();
    let share = (!pending && total.value() != 0.0).then(|| good.value() / total.value());
    Some(
        json!({"components":[{"fact":share,"target":params["target"],"source":MANUAL}],"warnings":warnings}),
    )
}

#[derive(Default)]
struct Purchase {
    total: Sum,
    suppliers: Option<i64>,
    exempt: bool,
    justified: bool,
}

fn competitive(data: &Value, params: &Value) -> Option<Value> {
    let threshold = params["threshold"].as_f64()?;
    let minimum = params["supplier_min"].as_i64()?;
    let mut groups: HashMap<String, Purchase> = HashMap::new();
    for row in data["rows"].as_array()? {
        // The adapter uses Unicode casefold for lot names, exactly like the registry.
        let id = if let Some(lot) = text(&row[1]) {
            format!("lot:{lot}")
        } else {
            format!("order:{}", row[0].as_str()?)
        };
        let group = groups.entry(id).or_default();
        group.total.add(row[2].as_f64().unwrap_or_default());
        group.suppliers = group.suppliers.max(row[3].as_i64());
        group.exempt |= flag(&row[4]) || flag(&row[5]);
        group.justified |= flag(&row[6]);
    }
    let review = Review::new(&data["review"]);
    let (mut good, mut count, mut pending) = (0usize, 0usize, false);
    for (id, group) in groups {
        if group.total.value() < threshold || group.exempt || review.excluded(&id) {
            continue;
        }
        let auto = group.suppliers.map(|n| n >= minimum || group.justified);
        match review.resolve(&id, auto) {
            Some(true) => good += 1,
            Some(false) => {}
            None => pending = true,
        }
        count += 1;
    }
    let share = (!pending && count > 0).then(|| good as f64 / count as f64);
    let source = if share.is_some() { MANUAL } else { "1С" };
    Some(json!({"components":[{"fact":share,"target":params["target"],"source":source}]}))
}

pub(super) fn calculate(spec: &Value) -> Option<Value> {
    let (data, params) = (&spec["data"], &spec["params"]);
    match spec["code"].as_str()? {
        "on_time_delivery" => delivery(data, params),
        "deferred_payment" => deferred(data, params),
        "competitive_purchases" => competitive(data, params),
        _ => None,
    }
}

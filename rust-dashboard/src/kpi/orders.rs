//! Order conversion and revenue. Documents are selected by their own dates.
//! Deduplicate by the 1C order key before applying the decision for each KPI.
use super::{covered, Review};
use crate::kpi::score::Sum;
use serde_json::{json, Value};
use std::collections::HashMap;

fn included(data: &Value) -> Option<Vec<&Value>> {
    let review = Review::new(&data["order_review"]);
    let mut keys = HashMap::new();
    let mut candidates = Vec::new();
    for row in data["orders"].as_array()? {
        let id = row[1]
            .as_str()
            .filter(|s| !s.is_empty())
            .or_else(|| row[0].as_str())?;
        let auto = row[2] == "ТТК_ВЗакуп";
        if let Some(&index) = keys.get(id) {
            if auto {
                candidates[index] = (id, row, auto);
            }
        } else {
            keys.insert(id, candidates.len());
            candidates.push((id, row, auto));
        }
    }
    Some(
        candidates
            .into_iter()
            .filter_map(|(id, row, auto)| review.accepted(id, auto).then_some(row))
            .collect(),
    )
}

fn documents(data: &Value, kind: &str) -> Option<usize> {
    let review = Review::new(&data["reviews"][kind]);
    let mut count = 0usize;
    for id in data["documents"][kind].as_array()? {
        count += usize::from(review.accepted(id.as_str()?, true));
    }
    Some(count)
}

pub(super) fn conversion(spec: &Value) -> Option<Value> {
    let data = &spec["data"];
    let params = &spec["params"];
    let supply = spec["code"] == "supply_funnel";
    let required: &[(&str, &str)] = if supply {
        &[
            ("conversion_orders", "заказы клиента"),
            ("supply_funnel", "заявки в ОС"),
        ]
    } else {
        &[
            ("conversion_orders", "заказы клиента"),
            ("kp", "КП"),
            ("tenders_1c", "тендеры"),
        ]
    };
    let missing: Vec<_> = required
        .iter()
        .filter(|(name, _)| !covered(data, name))
        .map(|(_, label)| *label)
        .collect();
    let mut warnings = Vec::new();
    let fact = if !missing.is_empty() {
        warnings.push(format!(
            "Для конверсии нет полной выгрузки за выбранный период: {}. Обновите данные.",
            missing.join(", ")
        ));
        None
    } else {
        let count = if supply {
            documents(data, "supply_request")?
        } else {
            documents(data, "kp")? + documents(data, "tender")?
        };
        if count == 0 {
            let denominator = if supply {
                "все заявки в ОС"
            } else {
                "(КП + тендеры)"
            };
            warnings.push(format!(
                "Конверсия не определена: за выбранный период отсутствуют {denominator}."
            ));
            None
        } else {
            Some(included(data)?.len() as f64 / count as f64)
        }
    };
    let target = match (
        params["growth_vs_last_year"].as_f64(),
        data["baseline"].as_f64(),
    ) {
        (Some(growth), Some(base)) if base != 0.0 => Some(base * (1.0 + growth)),
        _ => params["target"].as_f64(),
    };
    Some(json!({"components":[{"fact":fact,"target":target}],"warnings":warnings}))
}

pub(super) fn revenue(spec: &Value) -> Option<Value> {
    let data = &spec["data"];
    let mut warnings = Vec::new();
    let target = if let Some(value) = data.get("plan") {
        value.as_f64()
    } else if let Some(team) = data.get("team") {
        let n = team["count"].as_u64()?;
        if n > 0 {
            Some((team["total"].as_f64()? / n as f64).round_ties_even())
        } else {
            None
        }
    } else {
        spec["params"]["default_plan"].as_f64()
    };
    let fact = if !covered(data, "conversion_orders") {
        warnings.push("Для плана продаж нет полной выгрузки заказов клиента за выбранный период. Обновите данные.".to_owned());
        None
    } else {
        let mut unknown = 0usize;
        let mut sum = Sum::default();
        for row in included(data)? {
            if let Some(amount) = row[3].as_f64() {
                sum.add(amount);
            } else {
                unknown += 1;
            }
        }
        if unknown > 0 {
            warnings.push(format!("У {unknown} заказов отсутствует поле «Сумма». Обновите данные из 1С; факт плана пока не определён."));
            None
        } else {
            Some(format!("{:.2}", sum.value()).parse::<f64>().ok()?)
        }
    };
    Some(json!({"components":[{"fact":fact,"target":target}],"warnings":warnings}))
}

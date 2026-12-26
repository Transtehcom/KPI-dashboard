//! Fact reducers for the overview and historical charts. These operate on
//! projected SQLite columns; none needs the labels, links or private notes
//! that the detailed card displays.
use serde_json::{json, Value};
use std::collections::HashSet;

#[path = "activity.rs"]
pub(crate) mod activity;
#[path = "discipline.rs"]
pub(crate) mod discipline;
#[path = "finance.rs"]
mod finance;
#[path = "logistics.rs"]
pub(crate) mod logistics;
#[path = "orders.rs"]
mod orders;
#[path = "supply.rs"]
mod supply;

fn covered(data: &Value, dataset: &str) -> bool {
    let range = &data["coverage"][dataset];
    match (
        range[0].as_str(),
        range[1].as_str(),
        data["first"].as_str(),
        data["asof"].as_str(),
    ) {
        (Some(from), Some(to), Some(start), Some(end)) => {
            from <= start && start <= end && end <= to
        }
        _ => false,
    }
}

fn flag(value: &Value) -> bool {
    value
        .as_bool()
        .or_else(|| value.as_f64().map(|n| n != 0.0))
        .unwrap_or_else(|| value.as_str().is_some_and(|s| !s.is_empty()))
}

#[derive(Clone)]
struct Review<'a> {
    decisions: &'a Value,
    excluded: HashSet<&'a str>,
}

impl<'a> Review<'a> {
    fn new(raw: &'a Value) -> Self {
        Self {
            decisions: &raw["decisions"],
            excluded: raw["excluded"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(Value::as_str)
                .collect(),
        }
    }

    fn excluded(&self, id: &str) -> bool {
        self.excluded.contains(id)
    }

    fn decision(&self, id: &str) -> Option<bool> {
        self.decisions.get(id).filter(|v| !v.is_null()).map(flag)
    }

    fn resolve(&self, id: &str, auto: Option<bool>) -> Option<bool> {
        if self.excluded(id) {
            Some(false)
        } else {
            self.decision(id).or(auto)
        }
    }

    fn accepted(&self, id: &str, auto: bool) -> bool {
        self.resolve(id, Some(auto)) == Some(true)
    }
}

fn active_clients(data: &Value) -> Option<usize> {
    let review = Review::new(&data["review"]);
    let prior = Review::new(&data["prior"]);
    let previous: HashSet<_> = data["previous"]
        .as_array()?
        .iter()
        .filter_map(Value::as_str)
        .collect();
    let mut count = 0;
    for row in data["candidates"].as_array()? {
        let id = row[0].as_str()?;
        let auto = flag(&row[1]) && flag(&row[2]) && !prior.accepted(id, previous.contains(id));
        count += usize::from(review.accepted(id, auto));
    }
    Some(count)
}

fn qualified_leads(data: &Value, month: &str) -> Option<usize> {
    let review = Review::new(&data["review"]);
    let mut count = 0;
    for row in data["candidates"].as_array()? {
        let id = row[0].as_str()?;
        let auto = row[1]
            .as_str()
            .is_some_and(|value| value.starts_with(month))
            && (2..7).all(|n| flag(&row[n]));
        count += usize::from(review.accepted(id, auto));
    }
    Some(count)
}

fn rejected(data: &Value) -> Option<usize> {
    let review = Review::new(&data["review"]);
    let mut count = 0;
    for row in data["candidates"].as_array()? {
        let id = row[0].as_str()?;
        count += usize::from(!review.excluded(id) && !review.accepted(id, row[1] != "Отклонён"));
    }
    Some(count)
}

pub(super) fn derive(spec: &Value, ctx: &Value) -> Option<Value> {
    let params = &spec["params"];
    let data = &spec["data"];
    let month = ctx["month"].as_str()?;
    let mut result = match spec["code"].as_str()? {
        "logistics_budget" | "logistics_delivery" | "logistics_request_speed" => {
            logistics::calculate(spec)?
        }
        "on_time_delivery" | "deferred_payment" | "competitive_purchases" => {
            supply::calculate(spec)?
        }
        "exec_discipline" | "logistics_documents" | "logistics_cargo_safety" => {
            discipline::calculate(spec, ctx)?
        }
        "receivables_overdue" => finance::current(spec, ctx)?,
        "receivables_pm" => finance::historical_sales(spec)?,
        "tender_receivables" => finance::guarantees(spec)?,
        "conversion_tender" | "conversion_kp_tenders" | "conversion_sales" | "supply_funnel" => {
            orders::conversion(spec)?
        }
        "gross_profit" if params["metric"] == "revenue" => orders::revenue(spec)?,
        "base_development" if params.get("active_clients").is_some() => {
            json!({"components":[{"fact":active_clients(data)?,"target":params["active_clients"]}]})
        }
        "base_development" | "operational_activity" => activity::calculate(spec, ctx)?,
        "qualified_leads" => {
            json!({"components":[{"fact":qualified_leads(data,month)?,"target":params["min_leads"]}]})
        }
        "tender_operations" => {
            let target = params["failures_max"].as_f64().unwrap_or(0.0);
            json!({"components":[{"fact":rejected(data)?,"target":target,"op":"<="}]})
        }
        _ => return None,
    };
    for key in ["code", "n", "title", "weight", "draft"] {
        result[key] = spec[key].clone();
    }
    Some(result)
}

//! Public projections are allow-lists. Private review rows, manual grades,
//! reasons for absences and document details belong only on the employee card.
use super::score::EPS;
use serde_json::{json, Value};
use std::collections::HashMap;

fn fields(row: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .map(|&key| (key.to_owned(), row[key].clone()))
            .collect(),
    )
}

fn point(row: &Value) -> Value {
    fields(row, &["month", "share", "payout"])
}

fn summary(row: &Value) -> Option<Value> {
    let mut result = fields(row, &["month", "payout", "share"]);
    result["items"] = Value::Array(
        row["items"]
            .as_array()?
            .iter()
            .map(|item| fields(item, &["n", "pct", "status", "payout"]))
            .collect(),
    );
    Some(result)
}

pub(super) fn trend(input: &Value) -> Option<Value> {
    input["rows"]
        .as_array()?
        .iter()
        .map(summary)
        .collect::<Option<Vec<_>>>()
        .map(Value::Array)
}

pub(super) fn year_trend(input: &Value) -> Option<Value> {
    let current = input["current"].as_str()?;
    let year = input["year"].as_str()?;
    let rows = input["rows"].as_array()?;
    let mut result = Vec::with_capacity(12);
    for n in 1..=12 {
        let month = format!("{year}-{n:02}");
        result.push(if month.as_str() > current {
            json!({"month":month,"payout":null,"share":null,"future":true})
        } else {
            summary(rows.iter().find(|r| r["month"] == month)?)?
        });
    }
    Some(Value::Array(result))
}

fn matrix_row(entry: &Value) -> Option<Value> {
    let row = &entry["row"];
    let mut out = fields(
        row,
        &[
            "login",
            "name",
            "draft",
            "absent",
            "zero_all",
            "payout",
            "share",
            "kpi_bonus",
            "met_count",
            "item_count",
        ],
    );
    if row["outside_fund"] == true {
        out["outside_fund"] = json!(true);
    }
    out["trend"] = Value::Array(
        entry["previous"]
            .as_array()?
            .iter()
            .chain(std::iter::once(row))
            .map(point)
            .collect(),
    );
    out["items"] = Value::Array(
        row["items"]
            .as_array()?
            .iter()
            .map(|item| {
                fields(
                    item,
                    &["code", "n", "title", "amount", "pct", "status", "payout"],
                )
            })
            .collect(),
    );
    Some(out)
}

fn alerts(row: &Value, out: &mut Vec<Value>) -> Option<()> {
    let mut add = |level: &str, text: &str| {
        out.push(json!({"login":row["login"],"name":row["name"],"level":level,"text":text}));
    };
    for (field, level) in [("zero_all", "critical"), ("warnings", "warning")] {
        for message in row[field].as_array()? {
            add(level, message.as_str()?);
        }
    }
    for item in row["items"].as_array()? {
        if item["status"] != "awaiting" {
            continue;
        }
        let reason = match item["code"].as_str()? {
            "hr_vacancy_time" => item["hr_note"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("проверьте данные приёма"),
            "hr_automation" => "проверьте задачи автоматизации",
            _ => "нет оценки руководителя за месяц",
        };
        add(
            "info",
            &format!("KPI {} «{}»: {reason}", item["n"], item["title"].as_str()?),
        );
    }
    Some(())
}

#[derive(Default)]
struct Totals {
    fund: f64,
    payout: i64,
    items: u64,
    items_met: u64,
    full: u64,
    employees: u64,
}

impl Totals {
    fn record(&mut self, row: &Value) -> Option<()> {
        self.fund += row["kpi_bonus"].as_f64()?;
        self.payout = self.payout.checked_add(row["payout"].as_i64()?)?;
        self.items = self.items.checked_add(row["item_count"].as_u64()?)?;
        self.items_met = self.items_met.checked_add(row["met_count"].as_u64()?)?;
        self.full += u64::from(row["share"].as_f64()? >= 1.0 - EPS);
        self.employees += 1;
        Some(())
    }

    fn result(self) -> Value {
        let fund = if self.fund.fract() == 0.0 {
            json!(self.fund as i64)
        } else {
            json!(self.fund)
        };
        json!({"fund":fund,"payout":self.payout,"items":self.items,"items_met":self.items_met,
            "full":self.full,"employees":self.employees})
    }
}

pub(super) fn overview(input: &Value) -> Option<Value> {
    let mut by_position: HashMap<&str, Vec<Value>> = HashMap::new();
    let mut messages = Vec::new();
    let mut totals = Totals::default();
    // Alert order follows the roster even when the group order differs.
    for entry in input["employees"].as_array()? {
        let row = &entry["row"];
        by_position
            .entry(row["position"].as_str()?)
            .or_default()
            .push(matrix_row(entry)?);
        if row["outside_fund"] == true {
            continue;
        }
        alerts(row, &mut messages)?;
        if row["absent"] != true && row["draft"] != true {
            totals.record(row)?;
        }
    }
    let mut groups = Vec::new();
    for position in input["positions"].as_array()? {
        if let Some(employees) = by_position.remove(position["position"].as_str()?) {
            let mut group = fields(position, &["position", "title", "department", "columns"]);
            group["employees"] = Value::Array(employees);
            groups.push(group);
        }
    }
    if !by_position.is_empty() {
        return None;
    }
    Some(json!({"month":input["month"],"groups":groups,"alerts":messages,"totals":totals.result()}))
}

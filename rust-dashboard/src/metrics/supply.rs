//! Procurement queues and movement. A segment includes its first day and
//! excludes its exit day; period counters include both date boundaries.
use super::catalog::{STATUS_TITLES, SUPPLY_STAGES};
use super::{day, label, or, text, truth, HashMap, Period, Reader, Result};
use chrono::{NaiveDate, TimeDelta};
use serde_json::{json, Map, Value};

struct Segment<'a> {
    stage: usize,
    owner: &'a Value,
    start: NaiveDate,
    end: Option<NaiveDate>,
    late: bool,
}

impl Segment<'_> {
    fn active(&self, today: NaiveDate) -> bool {
        self.start <= today && self.end.is_none_or(|d| d > today)
    }
}

fn name<'a>(reader: &Reader<'a>, owner: &'a Value) -> &'a str {
    let login = text(owner);
    if let Some(raw) = login.strip_prefix("1c:") {
        return if raw.is_empty() {
            "Не назначен"
        } else {
            raw
        };
    }
    reader
        .names
        .get(login)
        .copied()
        .filter(|s| !s.is_empty())
        .unwrap_or(if login.is_empty() {
            "Не назначен"
        } else {
            login
        })
}

fn minutes(value: &Value) -> &str {
    let s = text(value);
    s.get(..16).unwrap_or(s)
}

fn note(template: &str, params: &Value) -> String {
    ["handed_days", "approve_days", "ship_soon_days"]
        .iter()
        .fold(template.to_owned(), |value, key| {
            value.replace(&format!("{{{key}}}"), &params[*key].to_string())
        })
}

fn people(reader: &Reader<'_>, segments: &[Segment<'_>], today: NaiveDate) -> Vec<Value> {
    let mut ids = HashMap::new();
    let mut rows = Vec::new();
    let mut totals: Vec<([usize; 5], usize)> = Vec::new();
    for s in segments.iter().filter(|s| s.active(today)) {
        let index = *ids.entry(s.owner.as_str()).or_insert_with(|| {
            totals.push(([0; 5], 0));
            rows.push(json!({"login":s.owner,"name":name(reader,s.owner)}));
            rows.len() - 1
        });
        totals[index].0[s.stage] += 1;
        totals[index].1 += usize::from(s.late);
    }
    for (row, (stages, late)) in rows.iter_mut().zip(totals) {
        let counts: Map<_, _> = SUPPLY_STAGES
            .iter()
            .zip(stages)
            .map(|(spec, n)| (spec[0].to_owned(), json!(n)))
            .collect();
        row["stages"] = Value::Object(counts);
        row["overdue"] = json!(late);
        row["total"] = json!(stages.iter().sum::<usize>());
    }
    rows.sort_by(|x, y| {
        (x["name"] == "Не назначен", text(&x["name"]))
            .cmp(&(y["name"] == "Не назначен", text(&y["name"])))
    });
    rows
}

pub(super) fn build(reader: &Reader<'_>, period: Period, cfg: &Value) -> Result<Value> {
    let mut params = json!({"handed_days":30,"approve_days":30,"ship_soon_days":7});
    if let Some(custom) = cfg["metrics"]["supply"].as_object() {
        params.as_object_mut().unwrap().extend(custom.clone());
    }
    let duration = |key: &str| {
        params[key]
            .as_i64()
            .and_then(TimeDelta::try_days)
            .ok_or("invalid supply duration")
    };
    let handed = duration("handed_days")?;
    let approve = duration("approve_days")?;
    let soon = duration("ship_soon_days")?;
    let today = period.now.date();
    let now = period.now.format("%Y-%m-%dT%H:%M:%S").to_string();
    let reqs = reader.rows(
        "supply_funnel",
        "emp,dt,customer_order,stage,doc,status,created_at,closed_at,due_at,order_dt",
        "1",
        "",
    )?;
    let orders = reader.rows(
        "supplier_orders",
        "emp,doc,dt,supplier,amount_novat,planned_date,actual_date,customer_order",
        "1",
        "",
    )?;

    let mut first_supply: HashMap<&str, NaiveDate> = HashMap::new();
    for order in &orders {
        if truth(&order["customer_order"]) {
            let when = day(&order["dt"]).ok_or("missing supplier order date")?;
            first_supply
                .entry(text(&order["customer_order"]).trim())
                .and_modify(|d| *d = (*d).min(when))
                .or_insert(when);
        }
    }

    let mut segments = Vec::new();
    let mut requests = Vec::new();
    let (mut received, mut done_calc, mut done_orders) = (0usize, 0usize, 0usize);
    for row in &reqs {
        let status = match text(&row["status"]) {
            "" => match text(&row["stage"]) {
                "done" | "ordered" => "Отработана",
                "cancelled" => "Отменена",
                _ => "ВРаботе",
            },
            s => s,
        };
        let created_at = or(&row["created_at"], &row["dt"]);
        let born = day(created_at).ok_or("missing request date")?;
        let owner = &row["emp"];
        let finished = matches!(status, "Отработана" | "Отменена");
        let closed = day(&row["closed_at"]);
        let end = finished.then_some(closed.unwrap_or(born));
        let late = !finished && truth(&row["due_at"]) && text(&row["due_at"]) < now.as_str();
        segments.push(Segment {
            stage: 0,
            owner,
            start: born,
            end,
            late,
        });
        received += usize::from(period.contains(born));
        if status == "Отработана" {
            done_calc += usize::from(closed.is_some_and(|d| period.contains(d)));
            let mut start = closed.unwrap_or(born);
            match day(&row["order_dt"]) {
                None => {
                    let end = start
                        .checked_add_signed(handed)
                        .ok_or("invalid handover date")?;
                    segments.push(Segment {
                        stage: 1,
                        owner,
                        start,
                        end: Some(end),
                        late: false,
                    });
                    continue;
                }
                Some(order) if order > start => {
                    segments.push(Segment {
                        stage: 1,
                        owner,
                        start,
                        end: Some(order),
                        late: false,
                    });
                    start = order;
                }
                _ => {}
            }
            let supplied = text(&row["customer_order"])
                .split(',')
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .filter_map(|s| first_supply.get(s))
                .copied()
                .min();
            if supplied.is_none_or(|d| d > start) {
                let end = supplied
                    .or_else(|| start.checked_add_signed(approve))
                    .ok_or("invalid approval date")?;
                segments.push(Segment {
                    stage: 2,
                    owner,
                    start,
                    end: Some(end),
                    late: false,
                });
            }
        }
        if !finished && born <= today {
            let due = minutes(&row["due_at"]);
            let late_days = if late {
                (today - day(&row["due_at"]).ok_or("invalid deadline")?).num_days()
            } else {
                0
            };
            requests.push(json!({"doc":row["doc"],"emp":name(reader,owner),"created":minutes(created_at),
                "status":label(STATUS_TITLES,status),"due":(!due.is_empty()).then_some(due),"late_days":late_days}));
        }
    }
    requests.sort_by(|a, b| {
        b["late_days"]
            .as_i64()
            .cmp(&a["late_days"].as_i64())
            .then_with(|| text(&a["created"]).cmp(text(&b["created"])))
    });

    let mut registry = Vec::new();
    for row in &orders {
        let owner = &row["emp"];
        let placed = day(&row["dt"]).ok_or("missing order date")?;
        let plan = day(&row["planned_date"]);
        let got = day(&row["actual_date"]);
        let shipping = plan.and_then(|d| d.checked_sub_signed(soon));
        if shipping.is_none_or(|s| s > placed) {
            let end = shipping.into_iter().chain(got).min();
            segments.push(Segment {
                stage: 3,
                owner,
                start: placed,
                end,
                late: false,
            });
        }
        if let Some(s) = shipping.filter(|s| got.is_none_or(|d| *s < d)) {
            let late = got.is_none() && plan.is_some_and(|d| d < today);
            segments.push(Segment {
                stage: 4,
                owner,
                start: placed.max(s),
                end: got,
                late,
            });
        }
        done_orders += usize::from(got.is_some_and(|d| period.contains(d)));
        if got.map_or(placed > today, |d| {
            !period.contains(d) && !period.contains(placed)
        }) {
            continue;
        }
        registry.push(json!({"doc":row["doc"],"supplier":row["supplier"],"emp":name(reader,owner),
            "amount":row["amount_novat"],"dt":row["dt"],"plan":row["planned_date"],"fact":row["actual_date"],
            "late_days":plan.map(|d|(got.unwrap_or(today)-d).num_days().max(0))}));
    }
    fn order_key(row: &Value) -> (bool, i64, &str) {
        (
            !row["fact"].is_null(),
            -row["late_days"].as_i64().unwrap_or(0),
            row["plan"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("9999"),
        )
    }
    registry.sort_by(|a, b| order_key(a).cmp(&order_key(b)));

    let mut stages = Vec::new();
    let (mut in_work, mut overdue) = (0usize, 0usize);
    for (index, [key, title, description]) in SUPPLY_STAGES.iter().enumerate() {
        let (mut now, mut came, mut left, mut late) = (0usize, 0usize, 0usize, 0usize);
        let mut oldest: Option<i64> = None;
        for segment in segments.iter().filter(|s| s.stage == index) {
            came += usize::from(segment.start <= today && period.contains(segment.start));
            left += usize::from(
                segment
                    .end
                    .is_some_and(|d| d <= today && period.contains(d)),
            );
            if segment.active(today) {
                now += 1;
                late += usize::from(segment.late);
                let age = (today - segment.start).num_days();
                oldest = Some(oldest.map_or(age, |n| n.max(age)));
            }
        }
        in_work += now;
        overdue += late;
        stages.push(
            json!({"key":key,"title":title,"note":note(description,&params),
            "now":now,"came":came,"left":left,"max_days":oldest,"overdue":late}),
        );
    }
    let mut result = json!({"date_from":period.start,"date_to":period.end,"today":today,"params":params,
        "tiles":{"in_work":in_work,"received":received,"done_calc":done_calc,"done_orders":done_orders,"overdue":overdue},
        "stages":stages,"people":people(reader,&segments,today)});
    result["requests"] = Value::Array(requests);
    result["orders"] = Value::Array(registry);
    Ok(result)
}

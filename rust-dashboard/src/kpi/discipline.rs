//! Manual weeks, document acceptance and monthly task performance.
use super::{covered, flag, Review};
use crate::kpi::calendar::day;
use chrono::Months;
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MANUAL: &str = "Оценка руководителя";

fn weekly(spec: &Value) -> Option<Value> {
    let data = &spec["data"];
    let criteria: Vec<&str> = if spec["code"] == "logistics_cargo_safety" {
        vec!["cargo_safety"]
    } else if let Some(keys) = spec["params"]["criteria"].as_array() {
        keys.iter().filter_map(Value::as_str).collect()
    } else {
        vec!["docs", "tasks"]
    };
    let mut components = Vec::new();
    for criterion in criteria {
        let review = Review::new(&data["reviews"][criterion]);
        let mut sum = 0.0;
        let mut count = 0usize;
        for row in data["scores"].as_array()? {
            if row[0] != criterion {
                continue;
            }
            let Some(score) = row[2].as_f64() else {
                continue;
            };
            let id = row[1].as_str()?;
            if review.excluded(id) {
                continue;
            }
            if review.accepted(id, true) {
                sum += score;
            }
            count += 1;
        }
        let avg = (count > 0).then(|| sum / count as f64);
        components.push(json!({"fact":avg,"target":100,"source":MANUAL}));
    }
    Some(json!({"components":components}))
}

fn documents(data: &Value, logistics: bool) -> Option<(Option<f64>, bool)> {
    let known = covered(
        data,
        if logistics {
            "forwarder_contracts"
        } else {
            "supply_contracts"
        },
    );
    let review = Review::new(&data["doc_review"]);
    let mut complete = true;
    let (mut matched, mut total) = (0usize, 0usize);
    for row in data["documents"].as_array()? {
        let id = row[0].as_str()?;
        if review.excluded(id) {
            continue;
        }
        let accepted = review.resolve(id, known.then(|| flag(&row[1])));
        complete &= accepted.is_some();
        matched += usize::from(accepted == Some(true));
        total += 1;
    }
    let source = known || (!logistics && complete);
    let fact = (source && total > 0).then(|| matched as f64 / total as f64);
    Some((fact, known))
}

fn id_in(value: &Value, uid: i64) -> bool {
    if let Some(list) = value.as_array() {
        return list.iter().any(|id| {
            id.as_i64() == Some(uid) || id.as_str().is_some_and(|s| s.parse().ok() == Some(uid))
        });
    }
    value.as_str().is_some_and(|s| {
        s.split(|c: char| !c.is_ascii_digit())
            .any(|n| n.parse().ok() == Some(uid))
    })
}

fn as_str(value: &Value) -> String {
    value
        .as_str()
        .map(str::to_string)
        .unwrap_or_else(|| value.to_string())
}

struct State {
    status: String,
    deadline: String,
    responsible: bool,
    helper: bool,
    creator: bool,
}

impl State {
    fn member(&self) -> bool {
        (self.responsible || self.helper) && !(self.responsible && self.creator)
    }
    fn change(&mut self, field: &str, value: &Value, uid: i64) {
        match field {
            "STATUS" => self.status = as_str(value),
            "DEADLINE" => self.deadline = value.as_str().unwrap_or("").to_string(),
            "RESPONSIBLE_ID" => self.responsible = as_str(value) == uid.to_string(),
            "ACCOMPLICES" => self.helper = id_in(value, uid),
            "CREATED_BY" => self.creator = as_str(value) == uid.to_string(),
            _ => {}
        }
    }
}

pub(crate) struct History<'a> {
    created: &'a str,
    start: &'a str,
    finish: &'a str,
    counted: bool,
    pub completed: bool,
    pub roles: BTreeSet<&'static str>,
    pub violations: BTreeSet<String>,
}

impl History<'_> {
    fn include(&mut self, state: &State) {
        self.counted = true;
        self.roles.insert(if state.responsible {
            "Исполнитель"
        } else {
            "Соисполнитель"
        });
    }

    fn observe(&mut self, state: &State, since: &str, until: &str) {
        let end = until.min(self.finish);
        if since.max(self.start) >= end
            || !state.member()
            || !matches!(state.status.as_str(), "1" | "2" | "3" | "4" | "6")
        {
            return;
        }
        self.include(state);
        let due = state.deadline.as_str();
        // Submitting for review (status 4) pauses the employee's lateness.
        if state.status != "4" && !due.is_empty() && self.created <= due && due < end {
            self.violations.insert(due.to_owned());
        }
    }
}

// One task can miss several different deadlines. Replaying all changes keeps
// a late deadline from disappearing after it is moved to a later date.
pub(crate) fn task<'a>(
    row: &'a Value,
    uid: i64,
    start: &'a str,
    finish: &'a str,
) -> Option<Option<History<'a>>> {
    // id, responsible, creator, created, deadline, closed, status, accomplices, history.
    let mut state = State {
        responsible: row[1].as_i64() == Some(uid),
        creator: row[2].as_i64() == Some(uid),
        helper: id_in(&row[7], uid),
        deadline: row[4].as_str().unwrap_or("").to_owned(),
        status: if flag(&row[6]) {
            as_str(&row[6])
        } else {
            "2".into()
        },
    };
    let created = row[3].as_str().unwrap_or("");
    if !state.member() || created.is_empty() || created >= finish {
        return Some(None);
    }
    let mut events: Vec<Value> = match row[8].as_str().filter(|s| !s.is_empty()) {
        Some(s) => serde_json::from_str(s).ok()?,
        None => vec![],
    };
    let mut trace = History {
        created,
        start,
        finish,
        counted: false,
        completed: false,
        roles: BTreeSet::new(),
        violations: BTreeSet::new(),
    };
    events.retain(|e| {
        matches!(
            e[1].as_str(),
            Some("DEADLINE" | "STATUS" | "RESPONSIBLE_ID" | "ACCOMPLICES" | "CREATED_BY")
        )
    });
    events.sort_by(|x, y| x[0].as_str().cmp(&y[0].as_str()));
    // Reverse application leaves the first "before" value for each field.
    for event in events.iter().rev() {
        state.change(event[1].as_str()?, &event[2], uid);
    }
    if let Some(closed) = row[5].as_str().filter(|s| !s.is_empty()) {
        if !events
            .iter()
            .any(|e| e[1] == "STATUS" && as_str(&e[3]) == "5" && e[0] == closed)
        {
            if !events.iter().any(|e| e[1] == "STATUS") {
                state.status = "2".into();
            }
            events.push(json!([closed, "STATUS", "2", "5"]));
            events.sort_by(|x, y| x[0].as_str().cmp(&y[0].as_str()));
        }
    }
    let mut since = created;
    for event in &events {
        let at = event[0].as_str()?;
        let key = event[1].as_str()?;
        if at < created {
            state.change(key, &event[3], uid);
            continue;
        }
        if at >= finish {
            break;
        }
        trace.observe(&state, since, at);
        if key == "STATUS" && as_str(&event[3]) == "5" && at >= start && state.member() {
            trace.completed = true;
            trace.include(&state);
        }
        state.change(key, &event[3], uid);
        since = at;
    }
    trace.observe(&state, since, finish);
    Some(trace.counted.then_some(trace))
}

fn efficiency(data: &Value) -> Option<Value> {
    let first = data["first"].as_str()?;
    let Some(uid) = data["uid"].as_i64() else {
        return Some(Value::Null);
    };
    let span = &data["task_coverage"];
    if !(span[0].as_str() <= Some(first) && Some(first) <= span[1].as_str()) {
        return Some(Value::Null);
    }
    let start = format!("{first}T00:00:00");
    let end = day(&data["first"])?.checked_add_months(Months::new(1))?;
    let next = format!("{end}T00:00:00");
    let finish = next.as_str().min(data["now"].as_str()?);
    let review = Review::new(&data["task_review"]);
    let (mut total, mut remarks) = (0usize, 0usize);
    for row in data["tasks"].as_array()? {
        let id = row[0].as_str()?;
        if review.excluded(id) {
            continue;
        }
        if let Some(history) = task(row, uid, &start, finish)? {
            let count = history.violations.len();
            total += 1;
            if !review.accepted(id, count == 0) {
                remarks += count.max(1);
            }
        }
    }
    let pct = if total == 0 {
        100.0
    } else {
        (100.0 - remarks as f64 / total as f64 * 100.0).max(0.0)
    };
    Some(json!((pct + 0.5).floor() / 100.0))
}

pub(super) fn calculate(spec: &Value, ctx: &Value) -> Option<Value> {
    let params = &spec["params"];
    let data = &spec["data"];
    if spec["code"] == "logistics_documents" {
        let (fact, _) = documents(data, true)?;
        return Some(
            json!({"components":[{"fact":fact,"target":params["target"].as_f64().unwrap_or(0.98)}]}),
        );
    }
    if params["assessment_period"] != "month" {
        return weekly(spec);
    }
    let mut warnings = Vec::new();
    let docs = if params["docs_source"] == "contract_files" {
        let (fact, known) = documents(data, false)?;
        if !known {
            warnings.push("Документооборот снабжения — файлы договоров за выбранный период ещё не загружены из 1С.");
        }
        json!({"fact":fact.map(|n|n*100.0/100.0),"target":1})
    } else {
        let id = ctx["month"].as_str()?;
        let review = Review::new(&data["doc_review"]);
        let score = data["score"]
            .as_f64()
            .filter(|_| !review.excluded(id))
            .map(|v| if review.accepted(id, true) { v } else { 0.0 });
        json!({"fact":score,"target":100,"source":MANUAL})
    };
    Some(json!({
        "components":[docs,{"fact":efficiency(data)?,"target":1}],
        "aggregation":"equal_mean","pay_known_components":true,"warnings":warnings
    }))
}

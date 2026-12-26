//! Read the existing HR snapshot and add monthly task totals. No HR connector,
//! personal details, task names or task lists are part of this public projection.
use super::*;
use chrono::{Datelike, Months, NaiveDate, NaiveDateTime};
use regex::Regex;
use std::collections::{BTreeMap, HashSet};
use std::sync::LazyLock;

fn periods<'a>(months: impl Iterator<Item = Option<&'a str>>) -> Option<Vec<NaiveDate>> {
    let mut result = Vec::<NaiveDate>::new();
    for month in months {
        let month = month?;
        if month.len() != 7 || !month.starts_with("20") || result.len() >= 12 {
            return None;
        }
        let first = NaiveDate::parse_from_str(&format!("{month}-01"), "%Y-%m-%d").ok()?;
        if first.format("%Y-%m").to_string() != month {
            return None;
        }
        if let Some(prior) = result.last() {
            if prior.checked_add_months(Months::new(1))? != first {
                return None;
            }
        }
        result.push(first);
    }
    (!result.is_empty()).then_some(result)
}

fn valid_periods(settings: &Value, data: &Value) -> Option<Vec<NaiveDate>> {
    let initial = periods(settings["months"].as_array()?.iter().map(Value::as_str))?;
    let actual = periods(
        data["months"]
            .as_array()?
            .iter()
            .map(|row| row["month"].as_str()),
    )?;
    (actual[0] >= initial[0]).then_some(actual)
}

fn positive(v: &Value) -> Option<i64> {
    v.as_i64().filter(|n| *n > 0)
}

fn principals(settings: &Value) -> Option<(i64, HashSet<i64>)> {
    let owner = positive(&settings["hr_user_id"])?;
    let supervisors = settings["supervisor_ids"]
        .as_array()?
        .iter()
        .map(|s| positive(s).filter(|id| *id != owner))
        .collect::<Option<HashSet<_>>>()?;
    (!supervisors.is_empty()).then_some((owner, supervisors))
}

fn scalar(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        _ => value.to_string(),
    }
}

fn included(value: &Value, uid: i64) -> bool {
    static IDS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[0-9]+").unwrap());
    if let Some(group) = value.as_array() {
        return group
            .iter()
            .any(|id| scalar(id).parse::<i64>().ok() == Some(uid));
    }
    IDS.find_iter(&scalar(value))
        .any(|m| m.as_str().parse::<i64>().ok() == Some(uid))
}

#[derive(Clone)]
enum Change {
    Status(String),
    Deadline(String),
    Responsible(bool),
    Helper(bool),
    Creator(bool),
}

impl Change {
    fn parse(field: &str, value: &Value, uid: i64) -> Option<Self> {
        Some(match field {
            "STATUS" => Self::Status(scalar(value)),
            "DEADLINE" => Self::Deadline(scalar(value)),
            "RESPONSIBLE_ID" => Self::Responsible(scalar(value) == uid.to_string()),
            "ACCOMPLICES" => Self::Helper(included(value, uid)),
            "CREATED_BY" => Self::Creator(scalar(value) == uid.to_string()),
            _ => return None,
        })
    }

    fn closes(&self) -> bool {
        matches!(self,Self::Status(status) if status=="5")
    }
}

#[derive(Clone)]
struct State {
    status: String,
    deadline: String,
    responsible: bool,
    helper: bool,
    creator: bool,
}

impl State {
    fn apply(&mut self, change: &Change) {
        match change {
            Change::Status(s) => self.status.clone_from(s),
            Change::Deadline(d) => self.deadline.clone_from(d),
            Change::Responsible(v) => self.responsible = *v,
            Change::Helper(v) => self.helper = *v,
            Change::Creator(v) => self.creator = *v,
        }
    }

    fn member(&self) -> bool {
        (self.responsible || self.helper) && !(self.responsible && self.creator)
    }
}

struct Event {
    at: String,
    before: Change,
    after: Change,
}

struct Task {
    created: String,
    initial: State,
    events: Vec<Event>,
}

impl Task {
    fn parse(
        uid: i64,
        created: String,
        closed: String,
        status: String,
        deadline: String,
        raw: &str,
    ) -> Option<Self> {
        let mut initial = State {
            status,
            deadline,
            responsible: true,
            helper: false,
            creator: false,
        };
        let changes: Value = serde_json::from_str(if raw.is_empty() { "[]" } else { raw }).ok()?;
        let mut events = Vec::new();
        for row in changes.as_array()? {
            let at = row[0].as_str()?.to_owned();
            let field = row[1].as_str()?;
            if !matches!(
                field,
                "STATUS" | "DEADLINE" | "RESPONSIBLE_ID" | "ACCOMPLICES" | "CREATED_BY"
            ) {
                continue;
            }
            let before = Change::parse(field, row.get(2)?, uid)?;
            let after = Change::parse(field, row.get(3)?, uid)?;
            events.push(Event { at, before, after });
        }
        events.sort_by(|x, y| x.at.cmp(&y.at));
        // Rewind each field to its value before its earliest change.
        for event in events.iter().rev() {
            initial.apply(&event.before);
        }
        if !closed.is_empty() && !events.iter().any(|e| e.at == closed && e.after.closes()) {
            if !events.iter().any(|e| matches!(e.after, Change::Status(_))) {
                initial.status = "2".into();
            }
            events.push(Event {
                at: closed,
                before: Change::Status("2".into()),
                after: Change::Status("5".into()),
            });
            events.sort_by(|x, y| x.at.cmp(&y.at));
        }
        Some(Self {
            created,
            initial,
            events,
        })
    }

    fn contribution(&self, first: &str, finish: &str) -> Option<(bool, usize)> {
        if self.created.is_empty() || self.created.as_str() >= finish {
            return None;
        }
        let mut state = self.initial.clone();
        let mut since = self.created.as_str();
        let mut violations = HashSet::new();
        let mut counted = false;
        let mut completed = false;
        let mut segment = |state: &State, since: &str, until: &str| {
            let end = until.min(finish);
            if since.max(first) >= end
                || !state.member()
                || !matches!(state.status.as_str(), "1" | "2" | "3" | "4" | "6")
            {
                return false;
            }
            if state.status != "4"
                && self.created <= state.deadline
                && state.deadline.as_str() < end
            {
                violations.insert(state.deadline.clone());
            }
            true
        };
        for event in &self.events {
            if event.at < self.created {
                state.apply(&event.after);
                continue;
            }
            if event.at.as_str() >= finish {
                break;
            }
            counted |= segment(&state, since, &event.at);
            if event.after.closes() && first <= event.at.as_str() && state.member() {
                completed = true;
                counted = true;
            }
            state.apply(&event.after);
            since = &event.at;
        }
        counted |= segment(&state, since, finish);
        counted.then_some((completed, violations.len()))
    }
}

fn calculation(
    tasks: &[(String, Task)],
    day: NaiveDate,
    until: NaiveDateTime,
    details: bool,
) -> Value {
    let first = format!("{day}T00:00:00");
    let finish = format!("{}T00:00:00", day + Months::new(1))
        .min(until.format("%Y-%m-%dT%H:%M:%S").to_string());
    let (mut total, mut completed, mut violations) = (0usize, 0usize, 0usize);
    let mut evidence = Vec::new();
    for (id, task) in tasks {
        if let Some((done, n)) = task.contribution(&first, &finish) {
            total += 1;
            completed += usize::from(done);
            violations += n;
            if details {
                evidence.push(json!({"id":id,"completed":done,"violations":n}));
            }
        }
    }
    let efficiency = (total > 0).then(|| {
        let raw = (100.0 - violations as f64 / total as f64 * 100.0).clamp(0.0, 100.0);
        (raw + 0.5).floor() as i64
    });
    let mut result = json!({"total":total,"completed":completed,"violations":violations,"efficiency":efficiency});
    if details {
        result["rows"] = Value::Array(evidence);
    }
    result
}

type Totals = (String, BTreeMap<String, Value>);

fn task_totals(
    db: &Connection,
    settings: &Value,
    months: &[NaiveDate],
    details: bool,
) -> Checked<Option<Totals>> {
    let Some((owner, supervisors)) = principals(settings) else {
        return Ok(None);
    };
    let latest:Option<String>=db.query_row(
        "SELECT started FROM sync_log WHERE status='ok' AND instr(message,'task_ledger')>0 ORDER BY id DESC LIMIT 1",
        [],|r|r.get::<_,Option<String>>(0)).optional()?.flatten();
    let Some(stamp) = latest else {
        return Ok(None);
    };
    let now = stamp
        .get(..19)
        .and_then(|s| {
            NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S")
                .ok()
                .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S").ok())
        })
        .or_else(|| {
            NaiveDate::parse_from_str(&stamp, "%Y-%m-%d")
                .ok()?
                .and_hms_opt(0, 0, 0)
        });
    let Some(now) = now else {
        return Ok(None);
    };
    let mut statement=db.prepare(
        "SELECT creator,created,closed,status,deadline,history,id FROM task_ledger WHERE uid=? AND creator<>uid"
    )?;
    let mut rows = statement.query([owner])?;
    let mut tasks = Vec::new();
    while let Some(row) = rows.next()? {
        if !supervisors.contains(&row.get::<_, i64>(0)?) {
            continue;
        }
        let text = |n: usize| {
            row.get::<_, Option<String>>(n)
                .map(Option::unwrap_or_default)
        };
        let status = text(3)?;
        let Some(task) = Task::parse(
            owner,
            text(1)?,
            text(2)?,
            if status.is_empty() {
                "2".into()
            } else {
                status
            },
            text(4)?,
            &text(5)?,
        ) else {
            return Ok(None);
        };
        tasks.push((text(6)?, task));
    }
    let result = months
        .iter()
        .filter(|&&m| m <= now.date())
        .map(|&month| {
            (
                format!("{:04}-{:02}", month.year(), month.month()),
                calculation(&tasks, month, now, details),
            )
        })
        .collect();
    Ok(Some((stamp, result)))
}

pub(super) fn snapshot(v: &View<'_>) -> Checked<(Value, Option<Vec<NaiveDate>>)> {
    let settings = &v.cfg["zup"]["hr_trial"];
    if v.cfg["mode"] != "live" || settings["enabled"] != true {
        return Ok((json!({"available":false}), None));
    }
    let mut query =
        v.db.prepare("SELECT checked,updated,error,payload FROM hr_trial_report WHERE id=1")?;
    let mut rows = query.query([])?;
    let mut result = json!({"available":false,"checked":null,"updated":null,"error":null});
    let Some(row) = rows.next()? else {
        return Ok((result, None));
    };
    for key in ["checked", "updated", "error"] {
        result[key] = row.get::<_, Option<String>>(key)?.into();
    }
    let Some(raw) = row
        .get::<_, Option<String>>("payload")?
        .filter(|s| !s.is_empty())
    else {
        return Ok((result, None));
    };
    let data: Value = serde_json::from_str(&raw)?;
    let Some(months) = valid_periods(settings, &data) else {
        return Ok((result, None));
    };
    if let Value::Object(fields) = data {
        result
            .as_object_mut()
            .ok_or(Failure::Internal)?
            .extend(fields);
    }
    result["available"] = true.into();
    Ok((result, Some(months)))
}

pub(super) fn report(v: &View<'_>, details: bool) -> Checked<Value> {
    let (mut result, months) = snapshot(v)?;
    let Some(months) = months else {
        return Ok(result);
    };
    let totals = task_totals(v.db, &v.cfg["zup"]["hr_trial"], &months, details)?;
    for item in result["months"].as_array_mut().ok_or(Failure::Internal)? {
        item["tasks"] = item["month"]
            .as_str()
            .and_then(|month| totals.as_ref()?.1.get(month))
            .cloned()
            .unwrap_or(Value::Null);
    }
    result["tasks_asof"] = totals.map(|(stamp, _)| stamp).into();
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hiring_counts_do_not_require_the_b24_task_ledger() {
        // SAFETY: SQLite initialization has no arguments and is idempotent.
        assert_eq!(
            unsafe { rusqlite::ffi::sqlite3_initialize() },
            rusqlite::ffi::SQLITE_OK
        );
        let db = rusqlite::Connection::open_in_memory().unwrap();
        db.execute_batch(r#"CREATE TABLE hr_trial_report(id INTEGER,checked TEXT,updated TEXT,error TEXT,payload TEXT);
            INSERT INTO hr_trial_report(id,payload) VALUES(1,'{"months":[{"month":"2026-12","hired":3}]}');"#).unwrap();
        let cfg = json!({"mode":"live","zup":{"hr_trial":{"enabled":true,"months":["2026-11","2026-12"]}}});
        let v = View {
            db: &db,
            cfg: &cfg,
            rules: &Value::Null,
            me: &Value::Null,
            q: &Default::default(),
            body: &Value::Null,
            now: "2026-12-26T09:00:00".parse().unwrap(),
            path: "/api/employee",
            method: "GET",
        };
        let (data, _) = snapshot(&v).ok().expect("query detached snapshot");
        assert_eq!(data["months"][0]["hired"], 3);
        assert!(data["months"][0].get("tasks").is_none());
        db.execute(
            "UPDATE hr_trial_report SET payload=?",
            [r#"{"months":[{"month":"2020-12","hired":1}]}"#],
        )
        .unwrap();
        assert!(snapshot(&v)
            .ok()
            .expect("query detached snapshot")
            .0
            .get("months")
            .is_none());
    }
}

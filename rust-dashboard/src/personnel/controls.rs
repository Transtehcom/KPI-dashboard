//! Authorized HR card data, shared by the read view and its edit validation.
use super::*;
use chrono::{Months, NaiveDate, TimeDelta};
use rusqlite::params;
use std::collections::{HashMap, HashSet};

pub(super) fn text(value: &Value) -> &str {
    value.as_str().unwrap_or_default()
}
pub(super) fn array(value: &Value) -> &[Value] {
    value.as_array().map(Vec::as_slice).unwrap_or_default()
}
pub(super) fn day(value: &str) -> Checked<NaiveDate> {
    access::parse_date(value).ok_or(Failure::Internal)
}
pub(super) fn id(value: &Value) -> String {
    value
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| value.to_string())
}
pub(super) fn approval(value: &Value, hire: &str) -> Option<i64> {
    let s = value.as_str()?;
    if s.len() != 10 || s > hire {
        return None;
    }
    let date = access::parse_date(s)?;
    (date.to_string() == s).then_some((access::parse_date(hire)? - date).num_days())
}

pub(super) struct Review {
    pub values: HashMap<String, i64>,
    pub excluded: HashSet<String>,
}

impl Review {
    pub fn choose(&self, key: &str, auto: bool) -> bool {
        !self.excluded.contains(key) && self.values.get(key).map(|&n| n != 0).unwrap_or(auto)
    }

    pub fn row(
        &self,
        kind: &str,
        key: &str,
        label: String,
        auto: Option<bool>,
        counted: bool,
    ) -> Value {
        json!({"kind":kind,"ref":key,"label":label,"excluded":self.excluded.contains(key),
            "auto":auto,"value":self.values.get(key),"counted":counted})
    }
}

pub(super) struct Card<'a> {
    pub v: &'a View<'a>,
    pub login: &'a str,
    pub uid: i64,
    pub month: &'a str,
    pub first: NaiveDate,
    pub last: NaiveDate,
}

impl<'a> Card<'a> {
    pub fn new(v: &'a View<'a>, employee: &'a Value, month: &'a str) -> Checked<Self> {
        let Some(first) = access::parse_date(&format!("{month}-01")) else {
            return bad("Месяц указывается в формате ГГГГ-ММ");
        };
        Ok(Self {
            v,
            login: text(&employee["login"]),
            uid: employee["b24_user_id"].as_i64().unwrap_or_default(),
            month,
            first,
            last: (first + Months::new(1))
                .pred_opt()
                .ok_or(Failure::Internal)?,
        })
    }

    pub fn assigned(&self) -> bool {
        self.uid > 0
            && self.first <= self.v.now.date()
            && access::hr_login(self.v.cfg) == Some(self.login)
    }

    pub fn timestamp(&self) -> String {
        // View.now is the dashboard clock (UTC+05). Revisions use UTC.
        (self.v.now - TimeDelta::hours(5))
            .format("%Y-%m-%dT%H:%M:%S%.6f+00:00")
            .to_string()
    }

    pub fn params(&self, code: &str) -> Checked<&Value> {
        array(&self.v.rules["positions"]["hr"]["items"])
            .iter()
            .find(|row| row["code"] == code)
            .map(|row| &row["params"])
            .ok_or(Failure::Internal)
    }

    pub fn review(&self, code: &str, kind: &str) -> Checked<Review> {
        let mut query=self.v.db.prepare(
            "SELECT ref,approved FROM kpi_decisions WHERE emp=?1 AND month=?2 AND code=?3 AND kind=?4
             UNION ALL SELECT ref,NULL FROM kpi_exclusions WHERE emp=?1 AND month=?2 AND code=?3 AND kind=?4"
        )?;
        let mut rows = query.query([self.login, self.month, code, kind])?;
        let mut review = Review {
            values: HashMap::new(),
            excluded: HashSet::new(),
        };
        while let Some(row) = rows.next()? {
            if let Some(value) = row.get::<_, Option<i64>>(1)? {
                review.values.insert(row.get(0)?, value);
            } else {
                review.excluded.insert(row.get(0)?);
            }
        }
        Ok(review)
    }

    pub fn month_data(&self) -> Checked<Value> {
        if self.v.cfg["mode"] != "live" || self.v.cfg["zup"]["hr_trial"]["enabled"] != true {
            return Ok(Value::Null);
        }
        // This read only needs ZUP's hire count. Task totals are computed once for the KPI report.
        let (live, _) = hr::snapshot(self.v)?;
        if let Some(row) = array(&live["months"])
            .iter()
            .find(|row| row["month"] == self.month)
        {
            return Ok(row.clone());
        }
        self.read_payload("SELECT payload FROM hr_kpi_months WHERE month=?")
    }

    fn read_payload(&self, sql: &str) -> Checked<Value> {
        let raw = self
            .v
            .db
            .query_row(sql, [self.month], |r| r.get::<_, String>(0))
            .optional()?;
        Ok(serde_json::from_str(raw.as_deref().unwrap_or("null"))?)
    }

    pub fn probation(&self) -> Checked<Value> {
        self.read_payload("SELECT payload FROM hr_probation_months WHERE month=?")
    }

    pub fn feed(&self, project: &Value) -> Checked<(Option<String>, Vec<Value>)> {
        let saved = self
            .v
            .db
            .query_row(
                "SELECT observed,payload FROM hr_project_feeds WHERE project=?",
                [id(project)],
                |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?;
        match saved {
            Some((stamp, raw)) => Ok((Some(stamp), serde_json::from_str(&raw)?)),
            None => Ok((None, Vec::new())),
        }
    }

    pub fn task_url(&self, task: &Value) -> Option<String> {
        let origin = access::portal_origin(self.v.cfg)?;
        let task_id = access::bitrix_id(&task["id"])?;
        let owner = if !access::truthy(&task["uid"]) || task["uid"] == "0" {
            "0".to_owned()
        } else {
            access::bitrix_id(&task["uid"])?
        };
        Some(format!(
            "{origin}/company/personal/user/{owner}/tasks/task/view/{task_id}/"
        ))
    }

    pub fn quality(&self, data: &Value, details: bool) -> Checked<Value> {
        if !access::truthy(data) {
            return Ok(Value::Null);
        }
        let review = self.review("hr_probation", "trial")?;
        let (mut passed, mut failed, mut watch, mut unknown) = (0, 0, 0, 0);
        let mut rows = Vec::new();
        let mut reviews = Vec::new();
        for (index, row) in array(&data["rows"]).iter().enumerate() {
            let key = text(&row["event"]);
            let counted = !row["outcome"].is_null() && !review.excluded.contains(key);
            if !details {
                let auto = (!row["outcome"].is_null()).then(|| access::truthy(&row["outcome"]));
                reviews.push(review.row(
                    "trial",
                    key,
                    format!("Сотрудник № {}", index + 1),
                    auto,
                    counted,
                ));
            }
            if review.excluded.contains(key) {
                continue;
            }
            if access::truthy(&row["active"]) {
                watch += 1;
            }
            let chosen = counted.then(|| review.choose(key, access::truthy(&row["outcome"])));
            match chosen {
                Some(true) => passed += 1,
                Some(false) => failed += 1,
                None if !access::truthy(&row["no_trial"]) && !access::truthy(&row["end"]) => {
                    unknown += 1
                }
                _ => {}
            }
            if details {
                let mut item = row.clone();
                item["excluded"] = false.into();
                item["decision"] = review.values.get(key).copied().into();
                item["counted"] = counted.into();
                item["passed"] = chosen.into();
                rows.push(item);
            }
        }
        let mut result = json!({"passed":passed,"failed":failed,"total":passed+failed,
                              "watch":watch,"unknown":unknown,"at":data["at"]});
        if details {
            result["rows"] = Value::Array(rows);
            let mut older = self.v.db.prepare(
                "SELECT month FROM hr_probation_months WHERE month<? ORDER BY month DESC LIMIT 3",
            )?;
            let mut previous = Vec::new();
            for month in older.query_map([self.month], |r| r.get::<_, String>(0))? {
                let month = month?;
                let prior = Card {
                    month: &month,
                    ..*self
                };
                let summary = prior.quality(&prior.probation()?, false)?;
                if access::truthy(&summary["failed"]) {
                    previous.push(json!({"month":month,"count":summary["failed"]}));
                }
            }
            result["previous"] = Value::Array(previous);
        } else {
            result["review_rows"] = Value::Array(reviews);
        }
        Ok(result)
    }

    pub fn adaptation(&self, data: &Value, details: bool) -> Checked<Value> {
        if !access::truthy(data) {
            return Ok(Value::Null);
        }
        let at = day(text(&data["at"]))?;
        if !(self.first..=self.last).contains(&at) {
            return Ok(Value::Null);
        }
        let observed = day(data["observed"].as_str().unwrap_or(text(&data["at"])))?;
        let review = self.review("hr_productivity", "productivity")?;
        let mut query = self.v.db.prepare(
            "SELECT a.event,a.passed_on,a.updated,d.approved
             FROM hr_adaptations a LEFT JOIN kpi_decisions d
               ON d.emp=a.emp AND d.ref=a.event AND d.month=substr(a.passed_on,1,7)
              AND d.code='hr_productivity' AND d.kind='productivity'
             WHERE a.emp=? AND a.uid=?",
        )?;
        let saved = query
            .query_map(params![self.login, self.uid], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    (
                        r.get::<_, Option<String>>(1)?,
                        r.get::<_, String>(2)?,
                        r.get::<_, Option<i64>>(3)?,
                    ),
                ))
            })?
            .collect::<rusqlite::Result<HashMap<_, _>>>()?;
        let mut people: Vec<_> = array(&data["rows"])
            .iter()
            .chain(array(&data["adaptation_only"]))
            .collect();
        people.sort_by_key(|r| (text(&r["hire"]), text(&r["event"])));
        let mut rows = Vec::new();
        let mut prior = Vec::new();
        let mut reviews = Vec::new();
        let mut totals =
            json!({"plan":0,"passed":0,"pending":0,"expired":0,"dismissed":0,"at":data["at"]});
        for person in people {
            let key = text(&person["event"]);
            if access::truthy(&person["no_trial"]) || !access::truthy(&person["end"]) {
                continue;
            }
            let hired = day(text(&person["hire"]))?;
            let deadline = (hired + Months::new(3)).min(day(text(&person["end"]))?);
            let left = person["left"]
                .as_str()
                .filter(|s| !s.is_empty())
                .map(day)
                .transpose()?;
            if hired > at || deadline < self.first || left.is_some_and(|d| d < self.first) {
                continue;
            }
            let limit = deadline.min(at).min(left.unwrap_or(at));
            let old = saved.get(key);
            let marked = old.and_then(|m| m.0.as_deref()).map(day).transpose()?;
            let rejected = old.is_some_and(|m| m.2 == Some(0));
            let passed = marked.filter(|d| hired <= *d && *d <= limit && !rejected);
            let mut member = json!({
                "event":key,"name":person["name"],"position":person["position"],"hire":person["hire"],
                "deadline":deadline,"left":person["left"],"remaining":(deadline-at).num_days().max(0),
                "limit":limit,"passed_on":marked.filter(|d|*d<=at),
                "later_month":marked.filter(|d|*d>at).map(|d|d.format("%Y-%m").to_string()),
                "revision":old.map(|m|m.1.as_str()).unwrap_or_default()
            });
            if passed.is_some_and(|d| d < self.first) {
                if details && !review.excluded.contains(key) {
                    prior.push(member);
                }
                continue;
            }
            let dated = marked.is_some_and(|d| self.first <= d && d <= limit);
            let expired = deadline <= at && observed > deadline;
            let auto = (passed.is_some() || left.is_some() || expired).then_some(passed.is_some());
            let counted = dated && review.choose(key, passed.is_some());
            if !details {
                let mut control = review.row(
                    "productivity",
                    key,
                    format!("Сотрудник № {}", reviews.len() + 1),
                    auto,
                    counted,
                );
                control["dated"] = dated.into();
                reviews.push(control);
            }
            if review.excluded.contains(key) {
                continue;
            }
            let state = if counted {
                "passed"
            } else if left.is_some() {
                "dismissed"
            } else if expired {
                "expired"
            } else {
                "pending"
            };
            member["state"] = state.into();
            member["excluded"] = false.into();
            member["rejected"] = (rejected && marked.is_some_and(|d| d <= at)).into();
            totals[state] = (totals[state].as_i64().unwrap_or_default() + 1).into();
            rows.push(member);
        }
        totals["plan"] = rows.len().into();
        if details {
            totals["rows"] = Value::Array(rows);
            totals["previous"] = Value::Array(prior);
        } else {
            totals["review_rows"] = Value::Array(reviews);
        }
        Ok(totals)
    }

    pub fn automation(&self, details: bool) -> Checked<Value> {
        let params = self.params("hr_automation")?;
        let project = &params["project_id"];
        let (stamp, mut tasks) = self.feed(project)?;
        let mut result = json!({"project":id(project),"title":params["project_title"],"asof":stamp,
            "plan":null,"done":null,"no_deadline":0,"late":0});
        if !details {
            result["review_rows"] = json!([]);
        }
        let Some(stamp) = stamp.filter(|s| s.get(..7).is_some_and(|m| m >= self.month)) else {
            return Ok(result);
        };
        let review = self.review("hr_automation", "it_task")?;
        tasks.sort_by(|a, b| {
            (text(&a["created"]), text(&a["id"])).cmp(&(text(&b["created"]), text(&b["id"])))
        });
        let mut rows = Vec::new();
        let (mut done, mut late, mut missing) = (0, 0, 0);
        let mut reviews = Vec::new();
        let mut plan = 0;
        for task in tasks {
            let created = text(&task["created"]);
            let key = text(&task["id"]);
            if id(&task["creator"]) != self.uid.to_string()
                || !created.starts_with(self.month)
                || created > stamp.as_str()
            {
                continue;
            }
            let deadline = text(&task["deadline"]);
            let closed = (task["status"] == "5")
                .then(|| task["closed"].as_str())
                .flatten();
            let state = if task["status"] == "7" {
                "cancelled"
            } else if deadline.is_empty() {
                "no_deadline"
            } else if task["status"] == "5" && closed.is_none_or(str::is_empty) {
                "unknown"
            } else {
                let limit = if deadline.len() == 10 {
                    format!("{deadline}T23:59:59")
                } else {
                    deadline.to_owned()
                };
                if closed.unwrap_or(&stamp) > limit.as_str() {
                    "late"
                } else if closed.is_some() {
                    "done"
                } else {
                    "open"
                }
            };
            let auto = match state {
                "no_deadline" | "unknown" => None,
                _ => Some(matches!(state, "done" | "open")),
            };
            let counted = review.choose(key, auto.unwrap_or(false));
            if !details {
                reviews.push(review.row("it_task", key, format!("Задача № {key}"), auto, counted));
            }
            if review.excluded.contains(key) {
                continue;
            }
            plan += 1;
            done += i64::from(counted);
            late += i64::from(state == "late");
            missing += i64::from(state == "no_deadline");
            if details {
                rows.push(json!({"id":key,"title":text(&task["title"]),"created":created,"deadline":task["deadline"],
                    "closed":closed,"state":state,"parent":task["parent"],"url":self.task_url(&task)}));
            }
        }
        result["done"] = done.into();
        result["plan"] = plan.into();
        result["no_deadline"] = missing.into();
        result["late"] = late.into();
        if details {
            result["rows"] = Value::Array(rows);
        } else {
            result["review_rows"] = Value::Array(reviews);
        }
        Ok(result)
    }
}

pub(super) fn build(v: &View<'_>, employee: &Value, month: &str, details: bool) -> Checked<Value> {
    let card = Card::new(v, employee, month)?;
    if !card.assigned() {
        return Ok(json!({}));
    }
    let data = card.probation()?;
    let hiring = super::hiring::report(&card, card.month_data()?["hired"].as_i64(), details)?;
    let mut result = json!({"hiring":hiring,"quality":card.quality(&data,details)?,
        "adaptation":card.adaptation(&data,details)?,"automation":card.automation(details)?});
    if !details {
        return Ok(result);
    }
    let mut previous = Vec::new();
    let mut query = v.db.prepare(
        "SELECT substr(hired_on,1,7),count(*) FROM hr_hires WHERE substr(hired_on,1,7)<>?
           AND substr(hired_on,1,7)>=? GROUP BY 1 ORDER BY 1 DESC LIMIT 12",
    )?;
    let from = text(&v.rules["positions"]["hr"]["active_from"]);
    for row in query.query_map([month, from], |r| {
        Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
    })? {
        let (period, n) = row?;
        let pending = super::hiring::report(&Card::new(v, employee, &period)?, Some(n), false)?;
        if access::truthy(&pending["unresolved"]) {
            previous.push(json!({"month":period,"count":pending["unresolved"]}));
        }
    }
    result["pending_months"] = Value::Array(previous);
    Ok(result)
}

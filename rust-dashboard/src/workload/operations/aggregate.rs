//! Employee totals and drill-down IDs are derived from the same memberships.
use super::*;
use std::collections::BTreeMap;

const LABELS: [(&str, &str); 8] = [
    ("created", "Созданы"),
    ("closed", "Закрыты"),
    ("open", "В работе"),
    ("overdue", "Просрочены"),
    ("due_today", "Срок сегодня"),
    ("closed_late", "Закрыты с опозданием"),
    ("closed_without_plan", "Закрыты без плана"),
    ("closed_without_fact", "Закрыты без даты факта"),
];

#[derive(Default)]
struct Totals {
    members: [Vec<Value>; 8],
    people: BTreeMap<Option<String>, [usize; 7]>,
    known: Vec<Value>,
    on_time: usize,
    records: Vec<Value>,
    queue: Vec<Value>,
}

fn login(v: &Value) -> Option<String> {
    v.as_str().map(str::to_string)
}

impl Totals {
    fn person(&mut self, login: &Value) -> &mut [usize; 7] {
        self.people.entry(self::login(login)).or_default()
    }
    fn add(
        &mut self,
        record: graph::Record,
        documents: &[Value],
        staff: &Staff<'_>,
        acted: bool,
        start: Time,
        f: &Filter<'_>,
    ) {
        let row = record.row(documents);
        let owned = f.selected(&row["owner"]);
        let current = !truth(&row["is_closed"]) && !truth(&row["is_cancelled"]);
        let during = |d: &Value| at(d).is_some_and(|t| start <= t && t <= f.cutoff);
        let created = during(&row["date"]);
        let completed = during(&row["closed_at"]);
        if !(acted || owned && (current || created || completed || row["timeliness"] == "review")) {
            return;
        }
        let owner = login(&row["owner"]);
        let counts = self.people.entry(owner).or_default();
        let mut projected = records::project(row, &record.docs, documents);
        let dept = &staff.employee(&row["owner"])["department"];
        projected["group"] = if truth(dept) {
            dept.clone()
        } else if truth(&row["owner"]) {
            "other".into()
        } else {
            "unassigned".into()
        };
        projected["action_context"] = (!owned).into();
        if f.sales() && record.combined.is_none() && current {
            projected["active_obligation_id"] = row["id"].clone();
        }
        if owned {
            let closed = truth(&row["is_closed"]) && !truth(&row["is_cancelled"]);
            let finished = closed && completed;
            let known = finished && matches!(text(&row["timeliness"]), "on_time" | "late");
            if known {
                self.known.push(row["id"].clone());
                self.on_time += usize::from(row["timeliness"] == "on_time");
            }
            let membership = [
                created,
                finished,
                current,
                current && row["timeliness"] == "overdue",
                current
                    && row["due_verified"] != false
                    && at(&row["due"]).is_some_and(|d| d.date() == f.last),
                known && row["timeliness"] == "late",
                finished && (!truth(&row["due"]) || row["due_verified"] == false),
                closed && (!truth(&row["closed_at"]) || row["closed_at_verified"] == false),
            ];
            for (j, present) in membership.iter().copied().enumerate() {
                if present {
                    self.members[j].push(row["id"].clone());
                    if j < 6 {
                        counts[j] += 1;
                    }
                }
            }
            if current {
                self.queue.push(projected.clone());
            }
        }
        self.records.push(projected);
    }

    fn people(&self, staff: &Staff<'_>) -> Vec<Value> {
        self.people
            .iter()
            .map(|(owner, counts)| {
                let identity = json!(owner);
                let e = staff.employee(&identity);
                let name = if truth(&e["name"]) {
                    e["name"].clone()
                } else if truth(&identity) {
                    identity.clone()
                } else {
                    "Не назначен".into()
                };
                let group = if truth(&e["department"]) {
                    e["department"].clone()
                } else if owner.is_none() {
                    "unassigned".into()
                } else {
                    "other".into()
                };
                json!({"login":identity,"name":name,"department":e["department"],"group":group,
                "created":counts[0],"closed":counts[1],"open":counts[2],"overdue":counts[3],
                "due_today":counts[4],"closed_late":counts[5],"events":counts[6]})
            })
            .collect()
    }
    fn results(&self) -> Value {
        let mut totals = json!({
            "known_timeliness":self.known.len(),"on_time":self.on_time,
            "on_time_rate":(!self.known.is_empty()).then(||self.on_time as f64/self.known.len() as f64)
        });
        for ((key, _), members) in LABELS.iter().zip(&self.members) {
            totals[*key] = json!(members.len());
        }
        totals
    }
    fn tiles(
        &self,
        events: &[Value],
        submitted: Vec<Value>,
        sales: bool,
        results: &Value,
    ) -> Vec<Value> {
        let tile = |i: usize| {
            let (key, title) = LABELS[i];
            json!({"key":key,"title":title,"value":self.members[i].len(),"record_ids":self.members[i]})
        };
        let activity = |key: &str, title: &str, kinds: &[&str]| {
            let ids: Vec<_> = events
                .iter()
                .filter(|e| {
                    kinds.is_empty()
                        || (!truth(&e["observed_only"]) && kinds.contains(&text(&e["kind"])))
                })
                .map(|e| &e["id"])
                .collect();
            json!({"key":key,"title":title,"value":ids.len(),"event_ids":ids})
        };
        let mut tiles: Vec<Value> = (0..4).map(tile).collect();
        tiles.push(activity("events", "Действия", &[]));
        if sales {
            tiles.push(activity("calls", "Звонки", &["call"]));
            tiles.push(activity(
                "tasks",
                "Задачи",
                &["task_change", "task_completed", "task_created"],
            ));
            tiles.push(activity(
                "meetings",
                "Назначены встречи",
                &["meeting_planned"],
            ));
            let mut tender =
                json!({"key":"submitted","title":"Поданы КП и тендеры","value":submitted.len()});
            tender["documents"] = Value::Array(submitted);
            tiles.push(tender);
            let completed = activity("completed_meetings", "Проведены встречи", &["meeting"]);
            if completed["value"] != 0 {
                tiles.push(completed);
            }
        } else {
            tiles.extend((4..8).map(tile));
        }
        tiles.push(json!({"key":"on_time_rate","title":"В срок","value":results["on_time_rate"],"record_ids":self.known}));
        tiles
    }
}

pub(super) fn build(input: storage::Snapshot, staff: &Staff<'_>, f: &Filter<'_>) -> Result<Value> {
    let storage::Snapshot {
        coverage,
        mut documents,
        events,
        original_due,
        approvals,
    } = input;
    let start = f.first.and_time(chrono::NaiveTime::MIN);
    let common = coverage.baseline.unwrap_or(start).max(start);
    let starts = coverage.started.map(|s| s.unwrap_or(common).max(common));
    if !f.sales() {
        // The supply panel only includes supply documents and direct links
        // in either direction. Sales groups have their own transitive rules.
        let orders: HashSet<_> = documents
            .iter()
            .filter(|d| d["kind"] == "supply")
            .map(|d| text(&d["id"]).to_owned())
            .collect();
        let linked: HashSet<_> = documents
            .iter()
            .filter(|d| d["kind"] == "supply")
            .flat_map(|d| array(&d["links"]).iter().filter_map(Value::as_str))
            .map(str::to_owned)
            .collect();
        documents.retain(|d| {
            d["kind"] == "supply"
                || linked.contains(text(&d["id"]))
                || array(&d["links"])
                    .iter()
                    .any(|id| orders.contains(text(id)))
        });
    }
    let mut by_document = HashMap::<&str, Vec<&Value>>::new();
    for event in events.values() {
        by_document
            .entry(text(&event["entity_id"]))
            .or_default()
            .push(event);
    }
    for doc in &mut documents {
        let id = text(&doc["id"]);
        let source = source_idx(doc);
        let asof = coverage.asof[source].unwrap_or(f.cutoff);
        let original = original_due.get(id).copied();
        let approval = approvals.due.get(id);
        let stream = by_document.get(id).into_iter().flatten().copied();
        records::prepare(doc, stream, asof, staff, original, approval, false);
    }
    let records = graph::group(&mut documents, f);
    let mut backlinks = HashMap::<&str, Vec<Value>>::new();
    for record in &records {
        for &idx in &record.docs {
            backlinks
                .entry(text(&documents[idx]["id"]))
                .or_default()
                .push(record.row(&documents)["id"].clone());
        }
    }
    let mut submitted = Vec::new();
    let mut standalone = HashSet::new();
    if f.sales() {
        for doc in &documents {
            let id = text(&doc["id"]);
            if f.channel == ALL && matches!(text(&doc["kind"]), "call" | "task" | "activity") {
                standalone.insert(id);
            }
            if !backlinks.contains_key(id)
                || doc["_source"] != "onec"
                || !matches!(text(&doc["kind"]), "kp" | "tender")
                || text(&doc["status"]).trim().to_lowercase() != "действует"
                || !f.selected(&doc["owner"])
            {
                continue;
            }
            let submitted_at = by_document
                .get(id)
                .into_iter()
                .flatten()
                .filter(|e| e["kind"] == "submitted" && !truth(&e["observed_only"]))
                .map(|e| text(&e["at"]))
                .max();
            let moment = submitted_at
                .map(local_time)
                .unwrap_or_else(|| at(&doc["date"]));
            if let Some(t) = moment.filter(|&t| start <= t && t <= f.cutoff) {
                let mut out = records::project(doc, &[], &documents);
                out["submission_date"] = stamp(t).into();
                out["from_history"] = submitted_at.is_some().into();
                submitted.push(out);
            }
        }
        submitted.sort_unstable_by(|a, b| {
            (text(&b["submission_date"]), text(&b["id"]))
                .cmp(&(text(&a["submission_date"]), text(&a["id"])))
        });
    }
    drop(by_document);
    let mut totals = Totals::default();
    let mut period = Vec::new();
    let mut actions = HashSet::new();
    for mut event in events.into_values() {
        if event.get("_source").is_none() {
            continue;
        }
        let Some(when) = at(&event["at"]) else {
            continue;
        };
        if when < starts[source_idx(&event)] || when > f.cutoff {
            continue;
        }
        let id = text(&event["entity_id"]);
        let related = backlinks.get(id).map(Vec::as_slice).unwrap_or_default();
        if related.is_empty() && !standalone.contains(id) {
            continue;
        }
        let author = staff.identity(otherwise(&event["author"], &event["author_name"]));
        if !f.selected(&author) {
            continue;
        }
        let employee = staff.employee(&author);
        let name = otherwise(&employee["name"], otherwise(&event["author_name"], &author)).clone();
        event["department"] = employee["department"].clone();
        event["author"] = author;
        event["author_name"] = name;
        for key in related {
            actions.insert(key.clone());
        }
        event["record_id"] = related.first().cloned().unwrap_or_default();
        event["record_ids"] = json!(related);
        event["url"] = json!(records::safe_url(&event["url"]));
        totals.person(&event["author"])[6] += 1;
        period.push(event);
    }
    period.sort_unstable_by(|a, b| {
        (text(&b["at"]), text(&b["id"])).cmp(&(text(&a["at"]), text(&a["id"])))
    });
    for record in records {
        let row = record.row(&documents);
        let acted = actions.contains(&row["id"]);
        let from = starts[source_idx(row)];
        totals.add(record, &documents, staff, acted, from, f);
    }
    let results = totals.results();
    let mut value = json!({
        "kind":f.kind,"date_from":f.first.to_string(),"date_to":f.last.to_string(),"cutoff":stamp(f.cutoff),
        "history_start":coverage.value["from"],"coverage":coverage.value,
        "employees":staff.options(),"people":totals.people(staff),"warnings":coverage.warnings
    });
    value["tiles"] = Value::Array(totals.tiles(&period, submitted, f.sales(), &results));
    value["results"] = results;
    value["records"] = Value::Array(totals.records);
    value["queue"] = Value::Array(totals.queue);
    value["events"] = Value::Array(period);
    Ok(value)
}

//! Group only sales and supply documents into connected components. Transport
//! and Bitrix activities are contextual links that may belong to several groups.
use super::*;
use std::collections::BTreeSet;

pub(super) struct Record {
    pub combined: Option<Value>,
    anchor: usize,
    pub docs: Vec<usize>,
}
impl Record {
    pub fn row<'a>(&'a self, docs: &'a [Value]) -> &'a Value {
        self.combined.as_ref().unwrap_or(&docs[self.anchor])
    }
}

fn rank(doc: &Value) -> usize {
    match text(&doc["kind"]) {
        "tender" => 0,
        "kp" => 1,
        "crm_deal" => 2,
        "crm_lead" => 3,
        "order" => 4,
        "supply" => 5,
        _ => 6,
    }
}
fn key(doc: &Value) -> &str {
    text(&doc["id"])
}
fn open(doc: &Value) -> bool {
    !truth(&doc["is_closed"]) && !truth(&doc["is_cancelled"])
}
fn outgoing(doc: &Value) -> impl Iterator<Item = &str> {
    array(&doc["links"]).iter().filter_map(Value::as_str)
}

pub(super) fn group(docs: &mut [Value], filter: &Filter<'_>) -> Vec<Record> {
    let lookup: HashMap<_, _> = docs
        .iter()
        .enumerate()
        .map(|(i, d)| (key(d).to_owned(), i))
        .collect();
    let mut edges = vec![Vec::<usize>::new(); docs.len()];
    for (i, doc) in docs.iter().enumerate() {
        for j in outgoing(doc).filter_map(|id| lookup.get(id).copied()) {
            edges[i].push(j);
            edges[j].push(i);
        }
    }
    let mut records = if filter.sales() {
        // Follow explicit predecessor links, never reverse links, when closing
        // earlier submission duties. Cycles must not create extra obligations.
        for child in ["order", "kp"] {
            let mut active: Vec<_> = docs
                .iter()
                .enumerate()
                .filter(|(_, d)| d["kind"] == child && d["is_cancelled"] != true)
                .map(|(i, _)| i)
                .collect();
            let mut seen = HashSet::new();
            while let Some(i) = active.pop() {
                if rank(&docs[i]) > 5 || !seen.insert(i) {
                    continue;
                }
                if docs[i]["kind"] == "tender" || (child == "order" && docs[i]["kind"] == "kp") {
                    docs[i]["submission_obligation_finished"] = true.into();
                }
                active.extend(outgoing(&docs[i]).filter_map(|id| lookup.get(id).copied()));
            }
        }
        sales(docs, &edges)
    } else {
        docs.iter()
            .enumerate()
            .filter(|(_, doc)| doc["kind"] == "supply")
            .map(|(i, _)| {
                let mut indices = edges[i].clone();
                indices.push(i);
                indices.sort_unstable_by_key(|&j| key(&docs[j]));
                indices.dedup();
                Record {
                    combined: None,
                    anchor: i,
                    docs: indices,
                }
            })
            .collect()
    };
    if filter.channel != ALL {
        records.retain(|record| {
            if record.row(docs)["channel"] == filter.channel {
                return true;
            }
            let tender = record.docs.iter().any(|&i| docs[i]["kind"] == "tender");
            (filter.channel == "Тендеры") == tender
        });
    }
    records
}

fn sales(docs: &[Value], edges: &[Vec<usize>]) -> Vec<Record> {
    let mut nodes: Vec<_> = (0..docs.len()).filter(|&i| rank(&docs[i]) < 6).collect();
    nodes.sort_unstable_by_key(|&i| key(&docs[i]));
    let mut visited = vec![false; docs.len()];
    let mut records = Vec::new();
    for start in nodes {
        if visited[start] {
            continue;
        }
        let mut anchors = Vec::new();
        let mut pending = vec![start];
        while let Some(i) = pending.pop() {
            if visited[i] {
                continue;
            }
            visited[i] = true;
            anchors.push(i);
            pending.extend(
                edges[i]
                    .iter()
                    .copied()
                    .filter(|&j| !visited[j] && rank(&docs[j]) < 6),
            );
        }
        let mut linked = anchors.clone();
        linked.extend(
            anchors
                .iter()
                .flat_map(|&i| edges[i].iter().copied())
                .filter(|&i| docs[i]["kind"] == "transport"),
        );
        let activity: Vec<_> = linked
            .iter()
            .flat_map(|&i| edges[i].iter().copied())
            .filter(|&i| matches!(text(&docs[i]["kind"]), "call" | "task" | "activity"))
            .collect();
        linked.extend(activity);
        linked.sort_unstable_by_key(|&i| key(&docs[i]));
        linked.dedup();
        anchors.sort_unstable_by_key(|&i| (rank(&docs[i]), key(&docs[i])));
        // Standalone obligations already have the document's own status and
        // deadline. Avoid copying their complete payload for every panel row.
        if linked.len() == 1
            && array(&docs[start]["links"]).len() <= 1
            && docs[start]["submission_obligation_finished"] != true
        {
            records.push(Record {
                anchor: start,
                combined: None,
                docs: linked,
            });
            continue;
        }
        let mut row = docs[anchors[0]].clone();
        let all: BTreeSet<_> = linked.iter().flat_map(|&i| outgoing(&docs[i])).collect();
        row["links"] = json!(all);
        let active = linked
            .iter()
            .map(|&i| &docs[i])
            .filter(|d| {
                open(d) && d["submission_obligation_finished"] != true && d["kind"] != "call"
            })
            .min_by_key(|d| {
                (
                    d["timeliness"] != "overdue",
                    !truth(&d["due"]) || d["due_verified"] == false,
                    text(&d["due"]),
                    rank(d),
                    key(d),
                )
            });
        let effective: Vec<_> = anchors
            .iter()
            .map(|&i| &docs[i])
            .filter(|d| d["submission_obligation_finished"] != true)
            .collect();
        let terminal = effective.last().copied();
        row["is_closed"] =
            (terminal.is_some() && active.is_none() && effective.iter().all(|d| !open(d))).into();
        row["is_cancelled"] = (terminal.is_some()
            && active.is_none()
            && effective.iter().all(|d| d["is_cancelled"] == true))
        .into();
        if let Some(selected) = active.or(terminal) {
            for key in [
                "status",
                "due",
                "closed_at",
                "late_seconds",
                "timeliness",
                "asof",
                "due_change_pending",
                "due_raw",
                "current_due",
                "prior_due",
                "deadline_approval",
                "due_verified",
                "closed_at_verified",
            ] {
                row[key] = selected[key].clone();
            }
            if active.is_some() {
                row["active_obligation_id"] = selected["id"].clone();
            }
        } else {
            for key in ["due", "closed_at", "late_seconds"] {
                row[key] = Value::Null;
            }
            row["timeliness"] = "open".into();
            row["due_change_pending"] = false.into();
        }
        records.push(Record {
            anchor: anchors[0],
            combined: Some(row),
            docs: linked,
        });
    }
    records
}

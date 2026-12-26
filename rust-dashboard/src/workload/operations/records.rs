use super::*;
use regex::Regex;
use std::sync::LazyLock;

pub(super) fn encode(s: &str, link: bool) -> String {
    const HEX: &[u8; 16] = b"0123456789ABCDEF";
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || b"-_.~".contains(&b) || (link && b"/:?=&%".contains(&b)) {
            out.push(b as char);
        } else {
            out.push('%');
            out.push(HEX[(b >> 4) as usize] as char);
            out.push(HEX[(b & 15) as usize] as char);
        }
    }
    out
}
pub(super) fn document_link(id: &str) -> String {
    format!("#operations-document={}", encode(id, false))
}
pub(super) fn safe_url(v: &Value) -> Option<String> {
    static E1C: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^e1cib/data/[\w.]+\?ref=[a-zA-Z0-9-]+$").unwrap());
    static LOCAL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^#operations-document=[a-zA-Z0-9%._-]+$").unwrap());
    let s = text(v).trim();
    if E1C.is_match(s) {
        return Some(encode(s, true));
    }
    if LOCAL.is_match(s) {
        return Some(s.to_string());
    }
    let (scheme, rest) = s.split_once(':')?;
    if !matches!(
        scheme.to_ascii_lowercase().as_str(),
        "http" | "https" | "e1c"
    ) {
        return None;
    }
    if let Some(authority) = rest
        .strip_prefix("//")
        .and_then(|r| r.split(['/', '?', '#']).next())
    {
        if authority.contains('[') != authority.contains(']') {
            return None;
        }
    }
    Some(s.to_string())
}

#[derive(Clone, Copy, PartialEq)]
enum State {
    Open,
    Closed,
    Cancelled,
}

fn normalized_status(value: &Value) -> String {
    match value.as_str() {
        Some(s) => s.trim().to_lowercase(),
        None => scalar(value),
    }
}

fn closed(s: &str) -> bool {
    matches!(
        s,
        "closed"
            | "completed"
            | "done"
            | "отработана"
            | "отработано"
            | "закрыта"
            | "закрыт"
            | "завершена"
            | "завершено"
            | "5"
    )
}
fn cancelled(s: &str) -> bool {
    matches!(
        s,
        "cancelled"
            | "canceled"
            | "отменена"
            | "отменен"
            | "отменено"
            | "отклонен"
            | "проиграно"
            | "отклонён"
    )
}
fn event_state(event: &Value) -> Option<State> {
    if truth(&event["observed_only"]) || event["time_verified"] == false {
        return None;
    }
    transition(&event["kind"], &event["status"])
}
pub(super) fn changes_state(kind: &Value, status: &Value) -> bool {
    transition(kind, status).is_some()
}
fn transition(kind: &Value, status: &Value) -> Option<State> {
    let kind = text(kind).trim().to_lowercase();
    let status = normalized_status(status);
    if matches!(kind.as_str(), "closed" | "completed" | "close") || closed(&status) {
        Some(State::Closed)
    } else if matches!(kind.as_str(), "reopened" | "reopen")
        || matches!(
            status.as_str(),
            "reopened" | "reopen" | "возвращена" | "возврат" | "открыта" | "open"
        )
    {
        Some(State::Open)
    } else if cancelled(&status) {
        Some(State::Cancelled)
    } else {
        None
    }
}

pub(super) fn prepare<'a>(
    row: &mut Value,
    events: impl Iterator<Item = &'a Value>,
    asof: Time,
    staff: &Staff<'_>,
    original: Option<Time>,
    approval: Option<&Value>,
    detail: bool,
) {
    let id = text(&row["id"]);
    let url = if detail {
        Some(safe_url(&row["url"]).unwrap_or_else(|| document_link(id)))
    } else {
        None
    };
    let owner = staff.identity(otherwise(&row["owner"], &row["owner_name"]));
    let name = otherwise(
        &staff.employee(&owner)["name"],
        otherwise(&row["owner_name"], &owner),
    )
    .clone();
    let title = otherwise(&row["title"], otherwise(&row["number"], &row["id"])).clone();
    let current = deadline(&row["due"]).map(seconds);
    let effective = match approval {
        Some(a) => deadline(&a["due"]),
        None => original,
    }
    .map(seconds);
    let due_changed = current.is_some() && current != effective;
    let mut due = effective.filter(|_| approval.is_some() || row["due_verified"] != false);
    let mut completed = at(&row["closed_at"]);
    let status = normalized_status(&row["status"]);
    let submission_finished = row["kind"] == "tender" && status == "выиграно";
    if submission_finished {
        due = None;
    }
    let state = if closed(&status)
        || matches!(text(&row["semantic"]), "S" | "F")
        || (row["kind"] == "activity" && status == "y")
    {
        State::Closed
    } else if cancelled(&status) {
        State::Cancelled
    } else {
        State::Open
    };
    let last = events
        .filter_map(|e| event_state(e).map(|state| (e, state)))
        .max_by_key(|(e, _)| (text(&e["at"]), text(&e["id"])));
    let mut conflict = false;
    if let Some((event, transition)) = last {
        conflict = state != transition;
        if state == State::Closed && transition == State::Closed {
            if let Some(event_at) = at(&event["at"]) {
                if completed.is_some_and(|c| seconds(c) != seconds(event_at)) {
                    conflict = true;
                }
                completed = Some(event_at);
            }
        }
    }
    if completed.is_some_and(|c| c > asof) {
        conflict = true
    }
    if state == State::Open && completed.is_some() {
        conflict = !matches!(last, Some((_, State::Open)));
        completed = None;
    }
    let mut late = None;
    let timeliness = if conflict
        || (state == State::Closed && (completed.is_none() || row["closed_at_verified"] == false))
    {
        "review"
    } else if state == State::Closed {
        late = completed.zip(due).map(|(c, d)| (c - d).num_seconds());
        match late {
            None => "unknown",
            Some(n) if n > 0 => "late",
            _ => "on_time",
        }
    } else if state == State::Cancelled {
        "cancelled"
    } else {
        late = due.map(|d| (asof - d).num_seconds().max(0));
        match late {
            None => "unknown",
            Some(n) if n > 0 => "overdue",
            _ => "open",
        }
    };
    if let Some(links) = row["links"].as_array_mut() {
        links.retain(Value::is_string)
    } else {
        row["links"] = json!([]);
    }
    if let Some(url) = url {
        row["url"] = Value::String(url);
    }
    row["title"] = title;
    row["owner"] = owner;
    row["owner_name"] = name;
    if detail || due_changed {
        row["due_raw"] = row["due"].clone();
        row["current_due"] = json!(current.map(stamp));
        row["prior_due"] = json!(original.map(stamp));
    }
    row["due_change_pending"] = due_changed.into();
    row["deadline_approval"] = json!(approval);
    if approval.is_some() {
        row["due_verified"] = true.into();
    }
    row["due"] = json!(effective.map(stamp));
    row["closed_at"] = json!(completed.map(stamp));
    row["late_seconds"] = json!(late);
    row["timeliness"] = timeliness.into();
    row["is_closed"] = (state == State::Closed).into();
    row["is_cancelled"] = (state == State::Cancelled).into();
    row["asof"] = stamp(asof).into();
    row["submission_obligation_finished"] = submission_finished.into();
}

fn projection(row: &Value, keys: &[&str], reference: bool) -> Value {
    let mut out = json!({});
    for key in keys {
        let Some(value) = row.get(*key) else { continue };
        if value.is_null()
            || value == ""
            || (!reference && value.as_array().is_some_and(Vec::is_empty))
        {
            continue;
        }
        out[*key] = value.clone();
    }
    out
}
fn limit(out: &mut Value, key: &str, max: usize) {
    if let Some(s) = out[key].as_str() {
        if s.chars().nth(max).is_some() {
            out[key] = Value::from(s.chars().take(max - 1).chain(['…']).collect::<String>());
        }
    }
}
fn reference(row: &Value) -> Value {
    let mut out = projection(
        row,
        &[
            "id",
            "kind",
            "title",
            "status",
            "due",
            "closed_at",
            "owner_name",
            "timeliness",
            "item_count",
            "best_price_total",
            "submission_obligation_finished",
        ],
        true,
    );
    limit(&mut out, "title", 100);
    out
}
pub(super) fn project(row: &Value, indices: &[usize], docs: &[Value]) -> Value {
    let mut out = projection(
        row,
        &[
            "id",
            "kind",
            "title",
            "client",
            "owner",
            "owner_name",
            "status",
            "due",
            "closed_at",
            "late_seconds",
            "timeliness",
            "links",
            "date",
            "amount",
            "currency",
            "vat_included",
            "asof",
            "item_count",
            "required_count",
            "filled_count",
            "readiness",
            "selected_total",
            "estimate_total",
            "unestimated_count",
            "group",
            "due_change_pending",
            "deadline_approval",
            "action_context",
            "estimates_loaded",
            "submission_obligation_finished",
            "active_obligation_id",
            "best_price_total",
            "has_price_pair",
        ],
        false,
    );
    limit(&mut out, "title", 140);
    limit(&mut out, "client", 100);
    limit(&mut out, "owner_name", 80);
    if truth(&row["due_change_pending"]) {
        out["due_raw"] = otherwise(&row["due_raw"], &row["current_due"]).clone();
    }
    out["url"] = document_link(text(&row["id"])).into();
    out["items"] = json!([]);
    out["documents"] = Value::Array(indices.iter().map(|&i| reference(&docs[i])).collect());
    out
}

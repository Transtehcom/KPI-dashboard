//! Personnel and rules visible at startup, in the same order used by web/index.html.
use super::policy::{self, manager};
use super::*;
use chrono::Months;
use serde_json::Map;
use std::collections::HashSet;

fn text(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| !s.is_empty())
}

pub(crate) fn bitrix_id(value: &Value) -> Option<String> {
    match value {
        Value::String(s)
            if (1..=20).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit()) =>
        {
            Some(s.trim_start_matches('0').to_owned()).filter(|id| !id.is_empty())
        }
        Value::Number(n) => n.as_u64().filter(|&id| id > 0).map(|id| id.to_string()),
        _ => None,
    }
}

/// Only a sanitized portal origin may cross the config boundary.
pub(crate) fn portal_origin(cfg: &Value) -> Option<&str> {
    let origin = text(&cfg["portal_origin"])?.trim_end_matches('/');
    let host = origin
        .strip_prefix("https://")
        .or_else(|| origin.strip_prefix("http://"))?;
    if host.is_empty()
        || host.contains(['/', '\\', '@', '?', '#'])
        || host.contains(char::is_whitespace)
    {
        return None;
    }
    Some(origin)
}

pub(crate) fn profile(cfg: &Value, id: &Value) -> Option<String> {
    let origin = portal_origin(cfg)?;
    Some(format!(
        "{origin}/company/personal/user/{}/",
        bitrix_id(id)?
    ))
}

fn short_employee(person: &Value) -> Value {
    json!({"login":person["login"],"name":person["name"],"position":person["position"]})
}

fn card(view: &View<'_>, person: &Value) -> Value {
    let rule = &view.rules["positions"][text(&person["position"]).unwrap_or_default()];
    let department = text(&person["department"]).or_else(|| text(&rule["department"]));
    let dept_title = department.map(|d| view.rules["departments"][d].as_str().unwrap_or(d));
    let mut result = short_employee(person);
    result["position_title"] = text(&person["title"])
        .or_else(|| text(&rule["title"]))
        .into();
    result["department_title"] = dept_title.into();
    result["url"] = profile(view.cfg, &person["b24_user_id"]).into();
    result
}

fn active_items(position: &str, rule: &Value, month: &str) -> Vec<Value> {
    let mut items = Vec::new();
    for item in rule["items"].as_array().into_iter().flatten() {
        if item["enabled"] == false
            || text(&item["from"]).is_some_and(|s| month < s)
            || text(&item["until"]).is_some_and(|s| month > s)
        {
            continue;
        }
        let weight = item["weights"]
            .as_object()
            .and_then(|weights| {
                weights
                    .iter()
                    .filter(|(since, _)| since.as_str() <= month)
                    .max_by_key(|(since, _)| *since)
            })
            .map(|(_, weight)| weight)
            .unwrap_or(&item["weight"]);
        let mut current = json!({
            "n":items.len()+1,"title":item["title"],"weight":weight,
            "period":item["period"],"target_text":item["target_text"],"description":item["description"]
        });
        if position == "hr" {
            current["code"] = item["code"].clone();
        }
        if rule["draft"] == true && truthy(&item["draft_notes"]) {
            current["draft_notes"] = item["draft_notes"].clone();
        }
        items.push(current);
    }
    items
}

fn positions(rules: &Value, month: &str, admin: bool, allowed: &HashSet<&str>) -> Value {
    let mut result = Map::new();
    for (key, rule) in rules["positions"].as_object().into_iter().flatten() {
        if !admin && !allowed.contains(key.as_str()) {
            continue;
        }
        result.insert(
            key.clone(),
            json!({
                "title":rule["title"],"department":rule["department"],"salary":rule["salary"],
                "kpi_bonus":rule["kpi_bonus"],"doc":rule["doc"],"draft":rule["draft"]==true,
                "setup_issues":rule.get("setup_issues").cloned().unwrap_or_else(||json!([])),
                "items":active_items(key,rule,month)
            }),
        );
    }
    Value::Object(result)
}

fn marketing_author(cfg: &Value) -> bool {
    let pinned = &cfg["marketing"]["author_id"];
    let pinned = match pinned {
        Value::String(s) if !s.is_empty() => Some(s.clone()),
        Value::Number(n) if n.as_f64() != Some(0.0) => Some(n.to_string()),
        _ => None,
    };
    roster(cfg)
        .iter()
        .filter(|person| {
            let id = bitrix_id(&person["b24_user_id"]);
            person["position"] == "marketing" && id.is_some() && (pinned.is_none() || id == pinned)
        })
        .take(2)
        .count()
        == 1
}

pub(crate) fn hr_login(cfg: &Value) -> Option<&str> {
    let uid = cfg["zup"]["hr_trial"]["hr_user_id"]
        .as_u64()
        .filter(|&id| id > 0)?;
    let mut owners = roster(cfg)
        .iter()
        .filter(|person| person["position"] == "hr" && person["b24_user_id"] == uid);
    let first = owners.next()?;
    if owners.next().is_some() {
        None
    } else {
        text(&first["login"])
    }
}

// Keep the journal format and the masking rules aligned with app/sync.py.
fn recent_syncs(db: &Connection, admin: bool, limit: i64) -> Checked<Vec<Value>> {
    use std::sync::LazyLock;
    static PRIVATE: LazyLock<regex::Regex> = LazyLock::new(|| {
        regex::Regex::new(
        r#"(?i)https?://[^\s<>"']+|/rest/\d+/[^\s<>"']+|Bearer\s+\S+|\b(?:access_token|refresh_token|token|password|passwd|secret|client_secret|api[_-]?key|пароль)\s*[:=]\s*\S+"#
    ).expect("sync log masking pattern")
    });
    let mut stmt = db.prepare(
        "SELECT id,started,finished,status,message FROM sync_log ORDER BY id DESC LIMIT ?",
    )?;
    let records = stmt.query_map([limit], |row| {
        let mut item = json!({"id":row.get::<_,i64>(0)?,
            "started":row.get::<_,Option<String>>(1)?,"finished":row.get::<_,Option<String>>(2)?,
            "status":row.get::<_,Option<String>>(3)?});
        if admin {
            let text = row.get::<_, Option<String>>(4)?.unwrap_or_default();
            item["message"] = PRIVATE.replace_all(&text, "[СКРЫТО]").into_owned().into();
        }
        Ok(item)
    })?;
    Ok(records.collect::<rusqlite::Result<Vec<_>>>()?)
}

pub(super) fn sync_progress(view: &View<'_>) -> Checked<(u16, Value)> {
    let admin = manager(view.me);
    let journal = view.q.get("journal").is_some_and(|q| q == "1");
    if journal && !admin {
        return Ok((
            403,
            json!({"error":"Журнал доступен только администратору."}),
        ));
    }
    let history = recent_syncs(view.db, admin, if journal { 20 } else { 1 })?;
    let mut result = json!({"started":null,"running":false,"last_sync":history.first()});
    if admin {
        result["step"] = "".into();
    }
    if journal {
        result["current_log"] = "".into();
        result["history"] = history.into();
    }
    Ok((200, result))
}

fn mailbox(view: &View<'_>) -> Checked<bool> {
    if view.cfg["mode"] == "demo" {
        return Ok(false);
    }
    if manager(view.me) {
        return Ok(true);
    }
    Ok(view.db.query_row("SELECT EXISTS(SELECT 1 FROM workmail_accounts a JOIN employees e ON e.login=a.login WHERE a.login=?)",
        [view.me["login"].as_str().unwrap_or_default()],|row|row.get(0))?)
}

pub(super) fn build(view: &View<'_>) -> Checked<Value> {
    let View {
        db, cfg, me, rules, ..
    } = *view;
    let admin = manager(me);
    let all = roster(cfg);
    let mut sections: Vec<String> = if admin {
        policy::SECTIONS
            .iter()
            .map(|(key, _)| key.to_string())
            .collect()
    } else {
        policy::visible(db, policy::department(me))?
    };
    let has = |key: &str| sections.iter().any(|s| s == key);
    let metrics = if has("metrics") {
        policy::metric_kinds(me)
    } else {
        &[]
    };
    let marketing_funnel = has("funnel") && marketing_author(cfg);
    let kpi = has("kpi");
    let workload = has("workload") && policy::department_reports(me);

    sections.retain(|key| key != "personnel" && (key != "metrics" || !metrics.is_empty()));
    if policy::personnel(me) {
        sections.push("personnel".to_owned());
    }
    if mailbox(view)? {
        sections.push("mail".to_owned());
    }

    let mut authorized = HashSet::new();
    if kpi {
        if let Some(position) = text(&me["position"]) {
            authorized.insert(position);
        }
    }
    let mut department_kpi = Vec::new();
    let mut department_employees = Vec::new();
    for person in all {
        let own = person["login"] == me["login"];
        if kpi && !own && policy::can_view_colleague(me, person) {
            authorized.insert(person["position"].as_str().unwrap_or_default());
            department_kpi.push(short_employee(person));
        }
        if workload && (own || policy::department(person) == policy::department(me)) {
            department_employees.push(short_employee(person));
        }
    }
    let months: Vec<_> = (0..12)
        .map(|n| {
            (view.now.date() - Months::new(n))
                .format("%Y-%m")
                .to_string()
        })
        .collect();
    let month = &months[0];
    let mut response = json!({"me":{"login":me["login"],"name":me["name"],"url":profile(cfg,&me["b24_user_id"]),
        "role":me["role"].as_str().unwrap_or("employee")}});
    let cards = if admin {
        response["home_employees"] = all.iter().map(short_employee).collect();
        all.iter()
            .filter(|p| p["visible"].as_bool().unwrap_or(!manager(p)))
            .map(|p| card(view, p))
            .collect()
    } else {
        json!([card(view, me)])
    };
    let details = json!({
        "employees":cards, "positions":positions(rules,month,admin,&authorized),
        "months":months, "current_month":month, "department_employees":department_employees,
        "department_kpi":department_kpi,"metric_kinds":metrics,"marketing_funnel":marketing_funnel,
        "hr_login":if admin {hr_login(cfg)} else {None}, "visible_sections":sections,
        "mode":cfg["mode"].as_str().unwrap_or("demo"), "payout_mode":rules["payout"]["mode"].as_str().unwrap_or("binary"),
        "criteria_titles":cfg["criteria_titles"],"last_sync":recent_syncs(db,admin,1)?.first(),
        "sync_running":cfg["sync_running"]==true,"operations_enabled":cfg["operations"]["enabled"]==true
    });
    if let (Value::Object(result), Value::Object(fields)) = (&mut response, details) {
        result.extend(fields);
    }
    Ok(response)
}

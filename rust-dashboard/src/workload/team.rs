//! Department visibility and the manager's persistent team selection.
use super::{error, integer, text, truth, HashMap, LazyLock, Regex, Response, Result, Value, View};
use rusqlite::params;
use serde_json::json;
use std::collections::HashSet;

pub(super) const DIRECTIONS: [&str; 9] = [
    "ОП",
    "ОС",
    "ОЛ",
    "Маркетолог",
    "ФО",
    "ЮО",
    "HR",
    "IT",
    "Помощники руководителя",
];

pub(super) fn department(name: &str) -> &str {
    match name {
        "Отдел логистики" | "Отдел логистики (ОЛ)" => "ОЛ",
        other => other,
    }
}

pub(super) fn visible(viewer: &Value, employee: &Value) -> bool {
    let department_key = department(text(&viewer["department"]));
    viewer["role"] == "manager"
        || viewer["login"] == employee["login"]
        || (!department_key.is_empty()
            && truth(&viewer["view_dept_kpi"])
            && department_key == department(text(&employee["department"])))
}

pub(super) fn origin(cfg: &Value) -> &str {
    crate::access::portal_origin(cfg)
        .filter(|s| !s.chars().any(char::is_control))
        .unwrap_or_default()
}

pub(super) fn user_url(origin: &str, uid: i64) -> Option<String> {
    (uid > 0 && !origin.is_empty()).then(|| format!("{origin}/company/personal/user/{uid}/"))
}

fn group(entry: &Value, author_only: &[Value]) -> Option<&'static str> {
    static IT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:^|\W)(?:it|ит)[\s-]+специалист(?:\W|$)").unwrap());
    let title = text(&entry["title"]).trim().to_lowercase();
    let dept = text(&entry["department"]).trim().to_lowercase();
    if author_only.contains(&entry["login"]) {
        Some("Помощники руководителя")
    } else if title.contains("финансов") && title.contains("менеджер") {
        Some("ФО")
    } else if title.contains("юрист") {
        Some("ЮО")
    } else if IT.is_match(&title) {
        Some("IT")
    } else if dept == "оп" || dept.starts_with("отдел продаж") {
        Some("ОП")
    } else if dept == "ос" || dept.starts_with("отдел снабжения") {
        Some("ОС")
    } else if dept == "ол" || dept.starts_with("отдел логистики") {
        Some("ОЛ")
    } else if dept.contains("маркетинг") {
        Some("Маркетолог")
    } else if dept == "hr" || dept.contains("управления персоналом") {
        Some("HR")
    } else {
        None
    }
}

pub(super) struct Person<'a> {
    pub(super) entry: &'a Value,
    pub(super) uid: i64,
    pub(super) login: &'a str,
    pub(super) name: &'a str,
    default: Option<&'static str>,
}

pub(super) fn members<'a>(v: &View<'a>) -> Result<Vec<Person<'a>>> {
    let author_only = v.cfg["workload"]["author_only"]
        .as_array()
        .ok_or("missing workload configuration")?;
    let employees = v.cfg["employees"].as_array().ok_or("missing staff")?;
    let mut team = Vec::new();
    for entry in employees {
        let Some(uid) = integer(&entry["b24_user_id"]).filter(|id| *id != 0) else {
            continue;
        };
        let login = entry["login"].as_str().ok_or("missing login")?;
        let name = entry["name"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or(login);
        team.push(Person {
            entry,
            uid,
            login,
            name,
            default: group(entry, author_only),
        });
    }
    Ok(team)
}

impl Person<'_> {
    pub(super) fn configuration(&self, saved: Option<&Value>) -> Value {
        let direction = saved.and_then(|s| s["direction"].as_str());
        let included = saved.map_or(self.default.is_some(), |s| truth(&s["included"]));
        json!({"login":self.login,"uid":self.uid,"name":self.name,"default_group":self.default,
            "group":direction.filter(|s|!s.is_empty()).or(self.default),"direction":direction,"included":included})
    }
}

pub(super) fn save(v: &View<'_>) -> Result<Response> {
    let Some(rows) = v.body["members"].as_array() else {
        return Ok(error(400, "Ожидается список сотрудников"));
    };
    let candidates: HashMap<_, _> = members(v)?
        .into_iter()
        .map(|p| (p.login, p.default))
        .collect();
    let mut seen = HashSet::new();
    let mut updates = Vec::with_capacity(rows.len());
    for row in rows {
        if !row.is_object() {
            return Ok(error(400, "Некорректная запись сотрудника"));
        }
        let login = text(&row["login"]);
        let Some(default) = candidates.get(login) else {
            return Ok(error(400, "Сотрудник с ID Битрикс24 не найден"));
        };
        if !seen.insert(login) {
            return Ok(error(400, "Сотрудник повторяется в списке"));
        }
        let Some(included) = row["included"].as_bool() else {
            return Ok(error(400, "Укажите, включён ли сотрудник в таблицу"));
        };
        let direction = match &row["direction"] {
            Value::Null => None,
            Value::String(s) if s.is_empty() => None,
            Value::String(s) if DIRECTIONS.contains(&s.as_str()) => Some(s.as_str()),
            _ => return Ok(error(400, "Неизвестное направление")),
        };
        if included && direction.is_none() && default.is_none() {
            return Ok(error(
                400,
                "Выберите направление для включаемого сотрудника",
            ));
        }
        updates.push((login, included, direction));
    }
    // Validate the entire batch before obtaining a write transaction.
    let stamp = v.now.format("%Y-%m-%dT%H:%M:%S").to_string();
    let tx = rusqlite::Transaction::new_unchecked(v.db, rusqlite::TransactionBehavior::Immediate)?;
    if !crate::access::same_staff_revision(&tx, v.cfg)? {
        return Ok(error(403, "Доступ изменился. Обновите страницу."));
    }
    {
        let mut stmt=tx.prepare(
            "INSERT INTO workload_member_settings(login,included,direction,updated_by,updated_at)
             VALUES(?,?,?,?,?) ON CONFLICT(login) DO UPDATE SET included=excluded.included,
             direction=excluded.direction,updated_by=excluded.updated_by,updated_at=excluded.updated_at")?;
        for (login, included, direction) in updates {
            stmt.execute(params![
                login,
                included,
                direction,
                text(&v.me["login"]),
                stamp
            ])?;
        }
    }
    tx.commit()?;
    Ok((200, json!({"ok":true})))
}

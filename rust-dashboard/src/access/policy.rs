//! Section checks run on the server for both native and delegated endpoints.
//! The individual report remains responsible for restricting the rows it returns.
use super::*;

pub(super) const SECTIONS: &[(&str, &str)] = &[
    ("kpi", "Мой KPI"),
    ("funnel", "Воронки"),
    ("calls", "Звонки"),
    ("gpt", "ТТКGPT"),
    ("workload", "Загрузка"),
    ("metrics", "Метрики"),
    ("money", "Деньги"),
    ("suppliers", "Поставщики"),
    ("sellbird", "Sellbird"),
    ("carriers", "Перевозчики"),
    ("staff", "Сотрудники"),
];
const DEFAULT: [&str; 5] = ["kpi", "funnel", "calls", "gpt", "staff"];
pub(super) const LOGISTICS: [&str; 3] = ["ОЛ", "Отдел логистики", "Отдел логистики (ОЛ)"];

pub(super) fn department_key(dept: &str) -> &str {
    if LOGISTICS.contains(&dept) {
        "ОЛ"
    } else {
        dept
    }
}

pub(super) fn department(me: &Value) -> &str {
    department_key(me["department"].as_str().unwrap_or_default())
}

pub(super) fn manager(me: &Value) -> bool {
    me["role"] == "manager"
}

pub(super) fn personnel(me: &Value) -> bool {
    manager(me) || me["view_personnel"] == true
}

pub(super) fn department_reports(me: &Value) -> bool {
    !manager(me) && me["view_dept_kpi"] == true && !department(me).is_empty()
}

pub(super) fn can_view_colleague(me: &Value, candidate: &Value) -> bool {
    department_reports(me)
        && candidate["visible"] == true
        && candidate["position"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
        && department(candidate) == department(me)
}

pub(super) fn visible(db: &Connection, dept: &str) -> Checked<Vec<String>> {
    let key = department_key(dept);
    let names = if key == "ОЛ" {
        &LOGISTICS[..]
    } else {
        std::slice::from_ref(&key)
    };
    let mut statement =
        db.prepare("SELECT sections FROM department_section_access WHERE department=?")?;
    for name in names {
        if let Some(raw) = statement
            .query_row([*name], |r| r.get::<_, String>(0))
            .optional()?
        {
            return Ok(serde_json::from_str(&raw)?);
        }
    }
    Ok(DEFAULT.map(str::to_owned).into())
}

pub(super) fn metric_kinds(me: &Value) -> &'static [&'static str] {
    if manager(me) {
        return &["sales", "supply", "logistics"];
    }
    match department(me) {
        "ОП" | "Отдел продаж" | "Отдел продаж (ОП)" => &["sales"],
        "ОС" | "Отдел снабжения" | "Отдел снабжения (ОС)" | "ОЛ" => {
            &["logistics"]
        }
        _ => &[],
    }
}

fn section(path: &str) -> Option<&'static str> {
    let endpoint = path.strip_prefix("/api/")?.split('/').next()?;
    Some(match endpoint {
        "employee" | "employee-trend" | "kpi-records" | "kpi-deleted" | "hr-hire-link"
        | "hr-project" | "hr-adaptation" => "kpi",
        "funnel" | "call-funnel" | "calendar" => "funnel",
        "calls" | "call-audio" | "call-transcript" | "call-feedback" => "calls",
        "metrics" | "operations" => "metrics",
        "workload" => "workload",
        "money" => "money",
        "suppliers" | "supplier-directory" | "supplier-directory.xlsx" => "suppliers",
        "carriers" | "carriers.xlsx" => "carriers",
        "staff" => "staff",
        other if other.starts_with("gpt-") => "gpt",
        _ => return None,
    })
}

fn deny(status: u16, message: &str) -> Option<(u16, Value)> {
    Some((status, json!({"error":message})))
}

fn invalid_month(view: &View<'_>) -> bool {
    use std::sync::LazyLock;
    static MONTH: LazyLock<regex::Regex> =
        LazyLock::new(|| regex::Regex::new(r"^\d{4}-(0[1-9]|1[0-2])\n?$").unwrap());
    view.q
        .get("month")
        .is_some_and(|s| !s.is_empty() && !MONTH.is_match(s))
}

pub fn authorize(view: &View<'_>) -> Option<(u16, Value)> {
    let View {
        me, path, method, ..
    } = *view;
    let admin = manager(me);
    if me["login"].as_str().is_none_or(str::is_empty) {
        return deny(401, "Требуется вход");
    }

    // These handlers use their own grants and run before the section middleware.
    if path == "/api/personnel" || path.starts_with("/api/personnel/") {
        if !admin && method == "POST" && path.starts_with("/api/personnel/hh/") {
            return deny(403, "Подключение доступно только администратору.");
        }
        if !personnel(me) {
            return deny(403, "Нет доступа к разделу «Персонал».");
        }
        return None;
    }
    if matches!(
        (method, path),
        (_, "/api/presence") | ("POST", "/api/staff/workmail") | ("GET", "/api/mail")
    ) {
        return None;
    }

    let group = section(path);
    if let Some(group) = group.filter(|_| !admin) {
        match visible(view.db, department(me)) {
            Err(_) => return deny(500, "Ошибка сервера"),
            Ok(keys) if !keys.iter().any(|key| key == group) => {
                return deny(403, "Раздел закрыт для вашего отдела")
            }
            _ => {}
        }
    }
    if method != "GET"
        && matches!(
            path,
            "/api/metrics" | "/api/funnel" | "/api/call-funnel" | "/api/calendar"
        )
    {
        return deny(405, "Метод недоступен");
    }
    if group == Some("metrics") && !admin {
        let kind = view
            .q
            .get("kind")
            .map(String::as_str)
            .filter(|s| !s.is_empty());
        let requested = match path {
            "/api/metrics" => kind.unwrap_or_default(),
            "/api/operations" => kind.unwrap_or("sales"),
            _ => "sales",
        };
        if !metric_kinds(me).contains(&requested) {
            return deny(403, "Направление метрик закрыто для вашего отдела");
        }
    }
    if method == "POST" && matches!(path, "/api/help" | "/api/gpt-telegram") {
        return None;
    }
    if invalid_month(view) {
        return deny(400, "Месяц указывается в формате ГГГГ-ММ");
    }
    if admin {
        return None;
    }

    match (method, path) {
        (_, "/api/employee" | "/api/employee-trend") | ("GET", "/api/kpi-records") => {
            if let Some(login) = view.q.get("login").filter(|s| !s.is_empty()) {
                if me["login"] != *login
                    && !employee(view.cfg, login).is_some_and(|e| can_view_colleague(me, e))
                {
                    return deny(403, "Нет доступа к дашборду другого сотрудника");
                }
            }
            None
        }
        (_, "/api/staff") if method != "GET" => deny(403, "Доступно только администратору"),
        (_, "/api/hr-trial" | "/api/hr-summary") => deny(403, "Сводка HR доступна администраторам"),
        (_, "/api/kpi-deleted") => deny(403, "Удалённые записи доступны администратору."),
        (_, "/api/overview" | "/api/calls-job") | ("POST", "/api/supplier-directory/gpt") => {
            deny(403, "Доступно только руководителю")
        }
        ("GET", "/api/calls-auto") => deny(403, "Доступно только администратору"),
        (_, "/api/listen-log") => deny(403, "Журнал прослушиваний доступен только администратору"),
        ("POST", _) if group == Some("metrics") => deny(403, "Доступно только руководителю"),
        (
            "POST",
            "/api/workload"
            | "/api/workload-members"
            | "/api/money"
            | "/api/suppliers"
            | "/api/kpi-decision"
            | "/api/kpi-exclusion"
            | "/api/calls-auto"
            | "/api/call-feedback-review"
            | "/api/call-secretary"
            | "/api/sync",
        ) => deny(403, "Изменять данные может только руководитель"),
        _ => None,
    }
}

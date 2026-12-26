//! Changes to the HR controls use exactly the rows visible on the chosen card.
//! The whole batch succeeds or rolls back, including pending approval dates.
use super::{controls::*, *};
use rusqlite::{params, Transaction, TransactionBehavior};
use std::collections::{BTreeSet, HashMap};

fn editable(card: &Card<'_>, emp: &Value) -> bool {
    let v = card.v;
    let role = &v.rules["positions"]["hr"];
    if !card.assigned() || access::truthy(&role["draft"]) || card.month < text(&role["active_from"])
    {
        return false;
    }
    let absences: Vec<_> = array(&emp["absences"])
        .iter()
        .filter(|row| !access::truthy(&row["informational"]) && row["kind"] != "truancy")
        .map(|r| json!([r["from"], r["to"]]))
        .collect();
    let calendar = crate::kpi::calendar::context(&json!({
        "month":card.month,"today":v.now.date(),"absences":absences,
        "workdays":v.cfg["workdays"],"holidays":v.cfg["holidays"]
    }));
    calendar.is_some_and(|c| c["wd"] == 0 || c["days"].as_i64() < c["wd"].as_i64())
}

pub(super) fn save(v: &View<'_>) -> Checked<Value> {
    if v.method != "POST" {
        return Err(Failure::Http(405, "Метод недоступен".to_owned()));
    }
    let project = v.path == "/api/hr-project";
    if v.me["role"] != "manager"
        && (project || v.body["emp"] != v.me["login"] || v.me["position"] != "hr")
    {
        return Err(Failure::Http(
            403,
            "Нет доступа к настройкам KPI HR".to_owned(),
        ));
    }
    let Some(emp) =
        access::employee(v.cfg, text(&v.body["emp"])).filter(|e| access::truthy(&e["position"]))
    else {
        return bad("Сотрудник не найден");
    };
    let card = Card::new(v, emp, text(&v.body["month"]))?;
    if emp["position"] != "hr" {
        return bad("Сотруднику не назначен KPI HR.");
    }
    if project {
        return bad("Проекты подбора и автоматизации закреплены в регламенте HR.");
    }
    let adaptation = v.path == "/api/hr-adaptation";
    if !editable(&card, emp) {
        return bad(if adaptation {
            "За этот месяц отметить адаптацию нельзя."
        } else {
            "Нельзя изменить расчёт за этот месяц."
        });
    }
    if !access::writable_snapshot(v.db, v.cfg)? {
        return Err(Failure::Internal);
    }
    let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
    if !access::same_staff_revision(&tx, v.cfg)? {
        return Err(Failure::Http(
            403,
            "Доступ изменился. Обновите страницу.".to_owned(),
        ));
    }
    if adaptation {
        save_adaptations(&card)?;
    } else {
        save_hires(&card)?;
    }
    tx.commit()?;
    Ok(json!({"ok":true}))
}

fn save_adaptations(card: &Card<'_>) -> Checked<()> {
    let report = card.adaptation(&card.probation()?, true)?;
    if report.is_null() {
        return bad("Сначала загрузите данные ЗУП за этот месяц.");
    }
    let mut available = array(&report["rows"])
        .iter()
        .chain(array(&report["previous"]))
        .map(|row| (text(&row["event"]), row))
        .collect::<HashMap<_, _>>();
    let Some(changes) = card.v.body["changes"]
        .as_array()
        .filter(|a| !a.is_empty() && a.len() <= available.len())
    else {
        return bad("Выберите сотрудников для отметки об адаптации.");
    };
    let mut save = card.v.db.prepare(
        "INSERT INTO hr_adaptations(emp,uid,event,passed_on,author,updated)
        VALUES(?,?,?,?,?,?) ON CONFLICT(emp,uid,event) DO UPDATE SET
        passed_on=excluded.passed_on,author=excluded.author,updated=excluded.updated",
    )?;
    for change in changes {
        let event = text(&change["event"]);
        let Some(row) = available
            .remove(event)
            .filter(|r| change.get("passed_on").is_some() && !access::truthy(&r["excluded"]))
        else {
            return bad("Запись недоступна для изменения в этом месяце.");
        };
        if access::truthy(&row["later_month"]) || change["revision"] != row["revision"] {
            return bad("Уже есть более поздняя отметка. Обновите карточку и проверьте дату.");
        }
        let passed = &change["passed_on"];
        if !passed.is_null()
            && (approval(passed, text(&row["limit"])).is_none()
                || text(passed) < text(&row["hire"]))
        {
            return bad(
                "Выберите дату с момента приёма до конца адаптации, увольнения или даты отчёта.",
            );
        }
        save.execute(params![
            card.login,
            card.uid,
            event,
            passed.as_str(),
            text(&card.v.me["login"]),
            card.timestamp()
        ])?;
    }
    Ok(())
}

fn pending(
    report: &Value,
    tasks: &mut HashMap<String, Value>,
    input: Option<&Value>,
) -> Checked<BTreeSet<String>> {
    let mut changed = BTreeSet::new();
    let Some(input) = input else {
        return Ok(changed);
    };
    let asof = text(&report["open_searches"]["asof"]);
    let Some(changes) = input
        .as_array()
        .filter(|v| v.len() <= tasks.len() && (v.is_empty() || !asof.is_empty()))
    else {
        return bad("Проверьте список утверждений.");
    };
    for change in changes {
        let key = text(&change["task_id"]);
        let Some(task) = tasks
            .get_mut(key)
            .filter(|t| !changed.contains(key) && text(&t["start"]) <= asof)
        else {
            return bad("Задача подбора недоступна за выбранный период.");
        };
        if task["version"] != change["task_version"]
            || task["approval_revision"] != change["revision"]
        {
            return bad("Задача или утверждения изменились. Обновите карточку.");
        }
        if task["status"] == "5"
            && text(&task["closed"]) <= asof
            && array(&task["approval_dates"]).is_empty()
        {
            return bad("По закрытой задаче укажите дату в записи приёма.");
        }
        let Some(dates) = change["dates"]
            .as_array()
            .filter(|a| a.iter().all(|d| approval(d, asof).is_some()))
        else {
            return bad("Укажите дату утверждения не позже даты отчёта.");
        };
        let mut dates = dates.clone();
        dates.sort_by(|x, y| text(x).cmp(text(y)));
        task["approval_dates"] = Value::Array(dates);
        changed.insert(key.to_owned());
    }
    Ok(changed)
}

fn write_pending(card: &Card<'_>, report: &Value, task: &Value) -> Checked<()> {
    let db = card.v.db;
    let project = text(&report["project"]);
    let key = text(&task["id"]);
    let prior=db.query_row("SELECT dates,updated FROM hr_task_approvals WHERE emp=? AND uid=? AND project=? AND task=?",
        params![card.login,card.uid,project,key],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))).optional()?;
    let (raw, rev) = prior.unwrap_or_else(|| ("[]".to_owned(), String::new()));
    if task["approval_revision"] != rev {
        return bad("Утверждения уже изменены. Обновите карточку.");
    }
    let cutoff = text(&report["open_searches"]["asof"]);
    let mut dates = array(&task["approval_dates"]).to_vec();
    let prior: Vec<Value> = serde_json::from_str(&raw)?;
    dates.extend(prior.into_iter().filter(|date| text(date) > cutoff));
    db.execute(
        "INSERT INTO hr_task_approvals(emp,uid,project,task,dates,author,updated)
        VALUES(?,?,?,?,?,?,?) ON CONFLICT(emp,uid,project,task) DO UPDATE SET
        dates=excluded.dates,author=excluded.author,updated=excluded.updated",
        params![
            card.login,
            card.uid,
            project,
            key,
            serde_json::to_string(&dates)?,
            text(&card.v.me["login"]),
            card.timestamp()
        ],
    )?;
    Ok(())
}

fn save_hires(card: &Card<'_>) -> Checked<()> {
    let report = hiring::report(card, card.month_data()?["hired"].as_i64(), true)?;
    let body = card.v.body;
    let mut tasks = array(&report["tasks"])
        .iter()
        .map(|t| (text(&t["id"]).to_owned(), t.clone()))
        .collect::<HashMap<_, _>>();
    let mut changed = pending(&report, &mut tasks, body.get("task_approvals"))?;
    let changes = match body.get("links") {
        None if body.get("task_approvals").is_some() => &[][..],
        None => std::slice::from_ref(body),
        Some(Value::Array(entries)) => entries.as_slice(),
        _ => return bad("Выберите приёмы за этот месяц."),
    };
    let mut available = array(&report["rows"])
        .iter()
        .map(|row| (text(&row["event"]), row))
        .collect::<HashMap<_, _>>();
    if (changes.is_empty() && changed.is_empty()) || changes.len() > available.len() {
        return bad("Выберите приёмы за этот месяц.");
    }
    for change in changes {
        let Some(selected) = available.remove(text(&change["event"])) else {
            return bad("Приём отсутствует в расчёте за этот месяц. Обновите карточку.");
        };
        if let Some(task) = save_link(card, change, selected, &report, &mut tasks)? {
            changed.insert(task);
        }
    }
    for key in changed {
        write_pending(card, &report, &tasks[&key])?;
    }
    Ok(())
}

fn save_link(
    card: &Card<'_>,
    input: &Value,
    selected: &Value,
    report: &Value,
    tasks: &mut HashMap<String, Value>,
) -> Checked<Option<String>> {
    if input["revision"] != selected["revision"] {
        return bad("Данные приёма уже изменены. Обновите карточку.");
    }
    if !["choice", "task_id", "approved_on", "level"]
        .iter()
        .any(|key| input.get(*key).is_some())
    {
        return bad("Выберите звено, укажите дату утверждения или измените привязку.");
    }
    let hire = text(&selected["date"]);
    let level = input.get("level").unwrap_or(&selected["level"]);
    if !level.is_null()
        && level
            .as_str()
            .is_none_or(|key| report["levels"].get(key).is_none())
    {
        return bad("Выберите звено из списка.");
    }
    let approved = input.get("approved_on").unwrap_or(&selected["approved_on"]);
    if !approved.is_null() && approval(approved, hire).is_none() {
        return bad("Укажите корректную дату утверждения не позже даты приёма в ЗУП.");
    }
    let choice = text(input.get("choice").unwrap_or(&selected["choice"]));
    if input.get("choice").is_some()
        && !matches!(choice, "auto" | "external" | "review")
        && !array(&report["offers"])
            .iter()
            .any(|o| o["key"] == choice && text(&o["published"]) <= hire)
    {
        return bad("Выберите вакансию, опубликованную не позже даты приёма.");
    }
    let current = &selected["recruitment"];
    let changed = input.get("task_id").is_some();
    let mut task_id = text(&current["choice"]);
    let mut confirmed = None;
    if changed {
        if !input["task_id"].is_string() || input.get("confirm").is_some_and(|v| !v.is_boolean()) {
            return bad("Проверьте задачу подбора и подтверждение.");
        }
        task_id = text(&input["task_id"]);
        if !matches!(task_id, "auto" | "review") {
            let Some(task) = tasks.get(task_id).filter(|t| text(&t["start"]) <= hire) else {
                return bad(
                    "Задача должна относиться к проекту подбора и начаться не позже приёма.",
                );
            };
            if input["task_version"] != task["version"] {
                return bad("Задача изменилась в Б24. Обновите карточку и сверьте даты.");
            }
            if input["confirm"] == true {
                confirmed = Some(text(&task["version"]).to_owned());
            }
        }
    }
    let mut consumed = None;
    if let Some(take) = input.get("take_approval") {
        let key = if task_id == "auto" {
            text(&current["automatic"])
        } else {
            task_id
        };
        let stale = || {
            Failure::Http(
                400,
                "Дата больше недоступна для этой задачи. Проверьте утверждения.".to_owned(),
            )
        };
        let task = tasks
            .get_mut(key)
            .filter(|t| {
                take["task_id"] == key
                    && take["revision"] == t["approval_revision"]
                    && input.get("approved_on").is_some()
            })
            .ok_or_else(stale)?;
        let dates = task["approval_dates"].as_array_mut().ok_or_else(stale)?;
        let slot = dates.iter().position(|d| d == approved).ok_or_else(stale)?;
        dates.remove(slot);
        consumed = Some(key.to_owned());
    }
    card.v.db.execute(
        "INSERT INTO hr_hire_links(emp,uid,event,choice,task_choice,confirmed_version,approved_on,level,author,updated)
         VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(emp,uid,event) DO UPDATE SET
           choice=excluded.choice,
           task_choice=CASE WHEN ? THEN excluded.task_choice ELSE hr_hire_links.task_choice END,
           confirmed_version=CASE WHEN ? THEN excluded.confirmed_version ELSE hr_hire_links.confirmed_version END,
           approved_on=excluded.approved_on,level=excluded.level,author=excluded.author,updated=excluded.updated",
        params![card.login,card.uid,text(&selected["event"]),choice,task_id,confirmed,
            approved.as_str(),level.as_str(),text(&card.v.me["login"]),card.timestamp(),changed,changed])?;
    Ok(consumed)
}

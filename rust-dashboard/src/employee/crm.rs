use super::*;

fn identifier(value: &str) -> Option<String> {
    access::bitrix_id(&json!(value))
}

pub(super) fn url(card: &Card<'_, '_>, table: &str, row: &Value) -> Option<String> {
    let origin = access::portal_origin(card.view.cfg)?;
    let id = s(&row["id"]);
    let link = |kind: &str, num: &str| -> Option<String> {
        let kind = kind.to_ascii_lowercase();
        if !matches!(kind.as_str(), "contact" | "company" | "deal" | "lead") {
            return None;
        }
        Some(format!("{origin}/crm/{kind}/details/{}/", identifier(num)?))
    };
    match table {
        "clients" => link("company", id.strip_prefix("co")?),
        "leads" => link("lead", id.strip_prefix("lead")?),
        "tasks" => {
            let owner =
                access::bitrix_id(&card.person["b24_user_id"]).unwrap_or_else(|| "0".into());
            let task = identifier(id.strip_prefix("task")?)?;
            Some(format!(
                "{origin}/company/personal/user/{owner}/tasks/task/view/{task}/"
            ))
        }
        "activities" | "kp_letters" => {
            let (base, activity) = if table == "kp_letters" {
                let num = id.strip_prefix("mail")?;
                if num.is_empty() || !num.bytes().all(|c| c.is_ascii_digit()) {
                    return None;
                }
                (link("deal", s(&row["deal"])), identifier(num))
            } else {
                let base = first_of(row, &["contact", "crm_entity"])
                    .split_once(':')
                    .and_then(|(kind, id)| link(kind, id));
                let activity = if yes(&row["crm_activity_id"]) {
                    access::bitrix_id(&row["crm_activity_id"])
                } else {
                    id.strip_prefix("act").and_then(identifier)
                };
                (base, activity)
            };
            match (base, activity) {
                (Some(base), Some(num)) => Some(format!("{base}?activity_id={num}")),
                (None, Some(num)) => Some(format!("{origin}/crm/activity/?id={num}")),
                (base, None) => base,
            }
        }
        _ => None,
    }
}

pub(super) fn member(card: &Card<'_, '_>, table: &str, row: &Value) -> Value {
    let label = [
        s(&row["dt"]),
        first_of(row, &["name", "title", "doc", "subject", "id"]),
        first_of(row, &["client", "deal"]),
    ]
    .into_iter()
    .filter(|v| !v.is_empty())
    .collect::<Vec<_>>()
    .join(" · ");
    json!({"label":label,"url":url(card,table,row)})
}

pub(super) fn clients(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let previous = day(&card.ctx["first"])?
        .checked_sub_months(Months::new(1))?
        .format("%Y-%m")
        .to_string();
    let mut review = card.review("base_development", "clients")?;
    let old = card.review_for(&previous, "base_development", "clients")?;
    let snapshot = |month: &str| -> Option<bool> {
        Some(
            !card
                .rows(
                    "SELECT 1 FROM clients_monthly WHERE month=? LIMIT 1",
                    [month],
                )?
                .is_empty(),
        )
    };
    let (rows, state) = if snapshot(card.month)? && !yes(&card.ctx["in_progress"]) {
        (
            card.rows(
                "SELECT * FROM clients_monthly WHERE emp=? AND month=?",
                [card.login, card.month],
            )?,
            "состояние на конец месяца",
        )
    } else {
        (
            card.rows("SELECT * FROM clients WHERE emp=?", [card.login])?,
            if yes(&card.ctx["in_progress"]) || yes(&card.ctx["future"]) {
                "состояние на сегодня"
            } else {
                "снимка на конец месяца нет — показано текущее состояние CRM"
            },
        )
    };
    let mut prior: HashSet<_> = old
        .saved
        .iter()
        .filter(|(_, v)| yes(v))
        .map(|(k, _)| k.clone())
        .collect();
    let note = if snapshot(&previous)? {
        for r in card.rows(
            "SELECT id FROM clients_monthly WHERE emp=? AND month=? AND need=1 AND strategy=1",
            [card.login, &previous],
        )? {
            let id = s(&r["id"]);
            if old.saved.get(id).is_none_or(yes) {
                prior.insert(id.to_owned());
            }
        }
        "стали активными в месяце"
    } else {
        "первый месяц учёта"
    };
    prior.retain(|id| !old.removed.contains(id));
    let (mut approvals, mut members, mut names, mut links) = (vec![], vec![], vec![], vec![]);
    for row in &rows {
        let key = s(&row["id"]);
        if review.removed.contains(key) {
            continue;
        }
        let auto = yes(&row["need"]) && yes(&row["strategy"]) && !prior.contains(key);
        if review.apply(key, s(&row["name"]), Some(auto)) == Some(true) {
            let item = member(card, "clients", row);
            links.push(json!([item["url"]]));
            members.push(item);
            names.push(json!([row["name"]]));
        }
        approvals.push(json!({"ref":key,"label":row["name"],"url":url(card,"clients",row),"value":review.saved.get(key)}));
    }
    let component = at_least(
        "Клиенты, ставшие активными в месяце",
        members.len(),
        p["active_clients"].clone(),
        "шт",
        B24,
    );
    let mut active = extra("Новые активные клиенты", members);
    active["hint"] = json!(format!("{note}; {state}"));
    if card.person["position"] == "tender_lead" {
        active["client_approvals"] = Value::Array(approvals);
    }
    let (mut all, mut need, mut strategy) = (vec![], vec![], vec![]);
    for row in card.rows(
        "SELECT * FROM clients WHERE emp=? ORDER BY name,id",
        [card.login],
    )? {
        if review.removed.contains(s(&row["id"])) {
            continue;
        }
        let entry = member(card, "clients", &row);
        if yes(&row["need"]) {
            need.push(entry.clone());
        }
        if yes(&row["strategy"]) {
            strategy.push(entry.clone());
        }
        all.push(entry);
    }
    let mut current = extra("Компаний, где ответственный", all);
    current["hint"] = json!("сейчас в CRM");
    Some(
        json!({"components":[component],"review_rows":review.rows,"funnel":null,
       "extra":[active,current,extra("С выявленной потребностью",need),extra("Со стратегией и датами каждого пункта",strategy)],
       "details":{"columns":["Клиент, ставший активным в месяце"],"rows":names,"links":links}}),
    )
}

pub(super) fn weekly(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let mut components = vec![];
    let mut weeks = json!({});
    let mut reviews = vec![];
    for key in slice(&p["criteria"]) {
        let name = match s(key) {
            "docs" => "Документооборот",
            "tasks" => "Задачи в Битрикс24",
            "quality" => "Качество документации",
            _ => return None,
        };
        let (avg, scores, decisions) = card.week("exec_discipline", s(key), name)?;
        components.push(at_least(name, avg, 100, "балл", MANUAL));
        weeks[s(key)] = Value::Array(scores);
        reviews.extend(decisions);
    }
    let (mut all, mut late, mut details, mut links) = (vec![], vec![], vec![], vec![]);
    let (mut due, mut good) = (0, 0);
    for task in card.rows(
        "SELECT * FROM tasks WHERE emp=? AND deadline>=? AND deadline<=?",
        [card.login, card.first, &format!("{}T23:59:59", card.last)],
    )? {
        let link = url(card, "tasks", &task);
        let info = json!({"label":task["title"],"url":link});
        all.push(info.clone());
        let deadline = s(&task["deadline"]);
        let closed = s(&task["closed"]);
        if prefix(deadline, 10) > card.asof {
            continue;
        }
        due += 1;
        if !closed.is_empty() && prefix(closed, 19) <= prefix(deadline, 19) {
            good += 1;
            continue;
        }
        late.push(info);
        links.push(json!([link, null, null]));
        details.push(json!([
            task["title"],
            prefix(deadline, 10),
            if closed.is_empty() {
                "не закрыта"
            } else {
                prefix(closed, 10)
            }
        ]));
    }
    let mut info = at_least(
        "Задачи Б24 закрыты в срок (справочно)",
        share(good, due),
        1.0,
        "%",
        B24,
    );
    info["informative"] = json!(true);
    components.push(info);
    Some(
        json!({"components":components,"manual":{"criteria":p["criteria"],"weeks":weeks},"review_rows":reviews,
        "extra":[extra("Задач со сроком в месяце",all),extra("Просрочено / закрыто с опозданием",late)],
        "details":{"columns":["Задача","Срок","Закрыта"],"rows":details,"links":links}}),
    )
}

pub(super) fn leads(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let mut review = card.review("qualified_leads", "leads")?;
    let through = format!("{}T23:59:59", card.last);
    let mut candidates=card.rows("SELECT * FROM leads WHERE emp=? AND (qualified_date BETWEEN ? AND ? OR first_contact BETWEEN ? AND ?)",
                                  [card.login,card.first,&through,card.first,&through])?;
    let open = if yes(&card.ctx["in_progress"]) {
        card.rows(
            "SELECT * FROM leads WHERE emp=? AND qualified_date IS NULL",
            [card.login],
        )?
    } else {
        vec![]
    };
    let mut ids: HashSet<String> = candidates
        .iter()
        .chain(&open)
        .map(|row| identity(&row["id"]))
        .collect();
    let mut saved: Vec<_> = review
        .saved
        .keys()
        .chain(review.removed.iter())
        .filter(|id| ids.insert((*id).clone()))
        .collect();
    saved.sort();
    for chunk in saved.chunks(500) {
        let placeholders = vec!["?"; chunk.len()].join(",");
        candidates.extend(card.rows(
            &format!("SELECT * FROM leads WHERE emp=? AND id IN ({placeholders})"),
            rusqlite::params_from_iter(
                std::iter::once(card.login).chain(chunk.iter().map(|k| k.as_str())),
            ),
        )?);
    }
    let dated: HashSet<String> = candidates.iter().map(|r| identity(&r["id"])).collect();
    candidates.extend(
        open.iter()
            .filter(|r| !dated.contains(s(&r["id"])))
            .cloned(),
    );
    let keys = [
        ("need", "потребность"),
        ("budget", "бюджет и сроки"),
        ("lpr", "ЛПР"),
        ("solvency", "платёжеспособность"),
        ("next_step", "следующий шаг"),
    ];
    let (mut details, mut links, mut complete, mut good) = (vec![], vec![], vec![], 0usize);
    for row in &candidates {
        let key = s(&row["id"]);
        if review.removed.contains(key) {
            continue;
        }
        let missing: Vec<_> = keys
            .iter()
            .filter(|(k, _)| !yes(&row[*k]))
            .map(|(_, label)| *label)
            .collect();
        let qualified = s(&row["qualified_date"]);
        let auto = missing.is_empty() && prefix(qualified, 7) == card.month;
        if review.apply(key, s(&row["title"]), Some(auto)) == Some(true) {
            good += 1;
        }
        if auto {
            complete.push(member(card, "leads", row));
        }
        let mut status = if !missing.is_empty() {
            format!("не заполнено: {}", missing.join(", "))
        } else if auto {
            "целевой".into()
        } else {
            "не квалифицирован в этом месяце".into()
        };
        let approval = review.saved.get(key);
        if approval.is_some_and(|v| !yes(v)) {
            status += " · не согласовано администратором";
        }
        details.push(json!([
            row["title"],
            if qualified.is_empty() {
                "—"
            } else {
                prefix(qualified, 10)
            },
            status,
            approval
        ]));
        links.push(json!([url(card, "leads", row), null, null, null]));
    }
    let partial = open
        .iter()
        .filter(|r| !review.removed.contains(s(&r["id"])) && keys.iter().any(|(k, _)| yes(&r[*k])))
        .map(|r| member(card, "leads", r))
        .collect();
    let mut partial = extra("Лидов в работе, где выполнена часть условий", partial);
    partial["hint"] = json!("засчитаются, когда будут выполнены все пять");
    let mut component = at_least(
        "Новые целевые лиды",
        good,
        p["min_leads"].clone(),
        "шт",
        B24,
    );
    component["pace"] = card.pace(p["min_leads"].as_f64()?);
    Some(json!({"components":[component],"review_rows":review.rows,
        "extra":[extra("Лидов с выполненными 5 условиями в месяце",complete),partial],
        "details":{"columns":["Лид","Квалифицирован","Статус","Согласовано"],"rows":details,
                   "links":links,"lead_approval":{"column":3,"rows":review.rows}}}))
}

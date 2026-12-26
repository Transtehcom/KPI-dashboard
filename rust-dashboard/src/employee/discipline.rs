//! Visible source documents and deadline history for monthly supply KPIs.
use super::*;
use crate::kpi::sources::discipline::task;

fn contracts(
    card: &Card<'_, '_>,
    review: &mut Review,
    extras: &mut Vec<Value>,
) -> Option<(Value, Value)> {
    let known = card.covered("supply_contracts")?;
    let mut matched = Vec::new();
    let mut rows = Vec::new();
    for row in card.range(
        "SELECT * FROM supply_contracts WHERE emp=? AND dt BETWEEN ? AND ? ORDER BY dt,doc,id",
    )? {
        let id = s(&row["id"]);
        if review.removed.contains(id) {
            continue;
        }
        let label = format!("Заказ поставщику · {}", first_of(&row, &["doc", "id"]));
        let contract = yes(&row["has_contract"]);
        if review.apply(id, &label, known.then_some(contract)) == Some(true) {
            matched.push(json!(label));
        }
        let files: Vec<String> = serde_json::from_str(s(&row["files"])).ok()?;
        let description = files.join(", ");
        rows.push(json!({"ref":id,"cells":[row["doc"],row["dt"],row["supplier"],row["request_docs"],
            if yes(&row["contract_name"]){s(&row["contract_name"])}else{"—"},
            if description.is_empty(){"—"}else{&description},review.result(id,if contract{"Да"}else{"Нет"})]}));
    }
    let count = review.rows.len();
    let complete = known || (count > 0 && review.rows.iter().all(|r| !r["value"].is_null()));
    let fact = (complete && count > 0).then(|| matched.len() as f64 / count as f64 * 100.0 / 100.0);
    let note = if !complete {
        "Данные файлов договоров за период ещё не загружены".to_owned()
    } else if count == 0 {
        "Нет заказов для расчёта".to_owned()
    } else {
        format!("{} / {count} × 100%", matched.len())
    };
    extras.push(extra("Заказов поставщикам за месяц", review.labels()));
    extras.push(extra("Заказов зачтено", matched));
    extras.push(json!({"label":"Расчёт документооборота","value":note}));
    let entry = json!({"table":"supply_contracts","title":"Договоры к заказам поставщикам","readonly":true,
        "note":"Учитываются файлы самого заказа поставщику и карточки договора, указанного в заказе. Подходят названия с «договор», «договора», «дог.» или отдельным сокращением «дог» без учёта регистра. Один заказ учитывается один раз. Ответственный — из связанной заявки в отдел снабжения. Период — по дате заказа поставщику.",
        "columns":["Заказ поставщику","Дата заказа","Поставщик","Заявка в ОС","Договор","Файлы договора","Зачтён"],
        "fields":[],"rows":rows});
    Some((at_least("Документооборот", fact, 1, "%", ONE), entry))
}

pub(super) fn detail(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    if p["docs_source"] != "contract_files" {
        return None;
    }
    let mut documents = card.review("exec_discipline", "supply_contracts")?;
    let mut tasks = card.review("exec_discipline", "tasks")?;
    let mut extras = Vec::new();
    let (doc, entry) = contracts(card, &mut documents, &mut extras)?;
    let owner = access::bitrix_id(&card.person["b24_user_id"]);
    let origin = access::portal_origin(card.view.cfg);
    let uid = owner.as_ref().and_then(|id| id.parse::<i64>().ok());
    let link = origin.zip(owner.as_deref());
    let loaded = if let Some(user) = uid {
        card.rows(
            "SELECT updated_at FROM dataset_state WHERE dataset=? AND date_from<=? AND date_to>=?",
            [&format!("task_efficiency:{user}"), card.first, card.first],
        )?
        .into_iter()
        .next()
    } else {
        None
    };
    let known = loaded.is_some();
    let (mut all, mut done, mut late, mut details, mut urls) =
        (vec![], vec![], vec![], vec![], vec![]);
    let mut violations = 0usize;
    if known {
        let start = format!("{}T00:00:00", card.first);
        let last = day(&card.ctx["last"])?.succ_opt()?;
        let finish =
            format!("{last}T00:00:00").min(card.view.now.format("%Y-%m-%dT%H:%M:%S").to_string());
        for row in card.rows("SELECT * FROM task_efficiency_tasks", [])? {
            let id = s(&row["id"]);
            if tasks.removed.contains(id) {
                continue;
            }
            let raw = json!([
                id,
                row["responsible_id"],
                row["creator_id"],
                row["created"],
                row["deadline"],
                row["closed"],
                row["status"],
                row["accomplices"],
                row["history"]
            ]);
            let Some(state) = task(&raw, uid?, &start, &finish)? else {
                continue;
            };
            let title = first_of(&row, &["title", "id"]);
            let count = state.violations.len();
            let url = link.and_then(|(base, owner)| {
                let key = access::bitrix_id(&row["id"])?;
                Some(format!(
                    "{base}/company/personal/user/{owner}/tasks/task/view/{key}/"
                ))
            });
            let member = json!({"label":title,"url":url});
            all.push(member.clone());
            if state.completed {
                done.push(member);
            }
            if tasks.apply(id, format!("Задача · {title}"), Some(count == 0)) != Some(true) {
                violations += count.max(1);
                for deadline in &state.violations {
                    late.push(json!({"label":format!("{title} · срок {deadline}"),"url":url}));
                }
                if count == 0 {
                    late.push(
                        json!({"label":format!("{title} · решение администратора"),"url":url}),
                    );
                }
            }
            let role = state.roles.into_iter().collect::<Vec<_>>().join(" / ");
            let deadlines = if count == 0 {
                "—".to_owned()
            } else {
                state
                    .violations
                    .into_iter()
                    .map(|d| d.replace('T', " "))
                    .collect::<Vec<_>>()
                    .join(", ")
            };
            details.push(json!([
                title,
                role,
                row["created"],
                row["closed"],
                count,
                deadlines
            ]));
            urls.push(json!([url, null, null, null, null, null]));
        }
    }
    let total = all.len();
    let value = if total == 0 {
        100
    } else {
        ((100.0 - violations as f64 / total as f64 * 100.0).max(0.0) + 0.5).floor() as i64
    };
    let note = if !known {
        "Данные задач ещё не загружены".into()
    } else if total == 0 {
        "Нет задач — 100%".into()
    } else {
        format!("100 − ({violations} / {total}) × 100 ≈ {value}%")
    };
    let from = day(&card.ctx["first"])?.format("%d.%m.%Y").to_string();
    let to = day(&card.ctx["last"])?.format("%d.%m.%Y").to_string();
    let url=link.map(|(base,owner)|format!("{base}/company/personal/user/{owner}/tasks/effective/?apply_filter=Y&DATETIME_datesel=RANGE&DATETIME_from={from}&DATETIME_to={to}"));
    let hint = if let Some(row) = loaded {
        format!("Задачи и история обновлены: {}", s(&row["updated_at"]))
    } else {
        "Ожидается загрузка задач и истории за этот период.".into()
    };
    let links: Vec<_> = url
        .into_iter()
        .map(|url| json!({"label":"Открыть эффективность в Б24","url":url}))
        .collect();
    for (title, count, members) in [
        ("Всего задач в расчёте за месяц", total, all),
        ("Завершено за месяц", done.len(), done),
        (
            "Замечаний по срокам с учётом согласования",
            violations,
            late,
        ),
    ] {
        extras.push(json!({"label":title,"value":known.then_some(count),"members":known.then_some(members)}));
    }
    extras.push(
        json!({"label":"Расчёт эффективности","value":note,"links":links,
                       "hint":format!("Период: {from}–{to}. {hint}")}),
    );
    let c = at_least(
        "Эффективность задач Б24 за месяц",
        known.then_some(value as f64 / 100.0),
        1.0,
        "%",
        B24,
    );
    tasks.rows.extend(documents.rows);
    Some(
        json!({"components":[doc,c],"aggregation":"equal_mean","pay_known_components":true,
        "extra":extras,"review_rows":tasks.rows,"entry":entry,
        "details":{"columns":["Задача","Роль","Создана","Завершена","Замечаний","Нарушенные сроки"],"rows":details,"links":urls}}),
    )
}

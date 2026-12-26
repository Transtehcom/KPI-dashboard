//! Monthly evidence is transformed only in the response. CRM snapshots stay intact.
use super::*;
use ttk_dashboard::employee::{at_least, at_most};

fn take_rows(data: &mut Value, key: &str) -> Vec<Value> {
    data.as_object_mut()
        .and_then(|o| o.remove(key))
        .and_then(|x| match x {
            Value::Array(rows) => Some(rows),
            _ => None,
        })
        .unwrap_or_default()
}

fn tasks(group: &mut Value, kind: &str, r: &Value, out: &mut Vec<Value>) {
    if array(&group["rows"]).is_empty() {
        return;
    }
    let title = match kind {
        "instructions" => "Инструкции",
        "crm" => "CRM-процессы",
        "materials" => "Материалы",
        _ => "Дисциплина",
    };
    let mut active = vec![];
    for mut task in take_rows(group, "rows") {
        let key = id(&task["id"]);
        let desc = s(&task["title"]).trim();
        let mut label = format!("{title} · № {key}");
        if !desc.is_empty() {
            label.push_str(" · ");
            label.push_str(desc);
        }
        let auto = match s(&task["status"]) {
            "future" => None,
            "ok" => Some(true),
            _ => Some(false),
        };
        let mut row = decision(r, kind, &key, &label, auto);
        row["url"] = task["url"].clone();
        out.push(row);
        if excluded(r, &key) {
            continue;
        }
        if let Some(ok) = auto {
            let effective = approved(r, &key, ok);
            if effective != ok {
                task["source_status"] = task["status"].take();
                task["status"] = if effective { "ok" } else { "declined" }.into();
            }
        }
        active.push(task);
    }
    let status = |k: &str| active.iter().filter(|x| x["status"] == k).count();
    let due = active.len() - status("future");
    let good = status("ok");
    for key in ["late", "open", "declined", "future"] {
        group[key] = status(key).into();
    }
    for (field, key) in [("done", "delivered"), ("brief", "brief")] {
        group[field] = active.iter().filter(|x| yes(&x[key])).count().into();
    }
    group["total"] = active.len().into();
    group["due"] = due.into();
    group["ontime"] = good.into();
    group["rate"] = (due > 0)
        .then(|| round(100. * good as f64 / due as f64, 1))
        .into();
    group["rows"] = active.into();
}

fn leads(info: &mut Value, code: &str, r: &Value, out: &mut Vec<Value>) {
    if !info["rows"].is_array() {
        return;
    }
    let mut seen = HashSet::new();
    let mut active = vec![];
    let entries = take_rows(info, "rows");
    let total = entries.len();
    for entry in entries {
        let key = id(&entry["id"]);
        let label = format!("№ {key} · {}", s(&entry["stage"]));
        let auto = entry["strict"] == "review";
        let chosen = approved(r, &key, auto);
        let identity = lead_identity(code, &key, &entry);
        let counted = chosen && seen.insert(identity);
        let mut row = decision(r, "leads", &key, &label, Some(auto));
        row["duplicate"] = (chosen && !counted).into();
        row["counted"] = counted.into();
        out.push(row);
        if !excluded(r, &key) {
            active.push(entry);
        }
    }
    if active.len() != total {
        let count = active.iter().filter(|x| x["strict"] == "review").count();
        let goal = n(&info["goal"]);
        info["total"] = active.len().into();
        info["eligible"] = active
            .iter()
            .filter(|x| x["reason"] != "non_target")
            .count()
            .into();
        info["candidates"] = count.into();
        info["percent"] = (goal > 0.)
            .then(|| round(100. * (count as f64 / goal).min(1.), 1))
            .into();
    }
    info["rows"] = active.into();
}

fn queue(
    data: &mut Value,
    review: &impl Fn(&str) -> Checked<Value>,
    out: &mut Vec<Value>,
) -> Checked<()> {
    let full = data.get("rows").is_some();
    if !data["overdue"].is_array()
        || full && !data["rows"].is_array()
        || !full && data.get("recent").is_none()
    {
        *data = Value::Null;
        return Ok(());
    }
    let r = review("incoming")?;
    let mut recent = if full { 0 } else { i(&data["recent"]) };
    let mut late = vec![];
    for entry in take_rows(data, if full { "rows" } else { "overdue" }) {
        let key = id(&entry["id"]);
        if key.is_empty() {
            late.push(entry);
            continue;
        }
        let days = entry["days"].as_i64();
        let auto = full && days.is_some_and(|x| x <= 2);
        let suffix = days.map(|d| format!(" · {d} раб. дн.")).unwrap_or_default();
        let mut row = decision(
            &r,
            "incoming",
            &key,
            &format!("Входящий лид № {key}{suffix}"),
            Some(auto),
        );
        row["url"] = entry["url"].clone();
        out.push(row);
        if excluded(&r, &key) {
            if let Some(total) = data["total"].as_i64() {
                data["total"] = (total - 1).into();
            }
        } else if approved(&r, &key, auto) {
            recent += 1;
        } else {
            late.push(entry);
        }
    }
    late.sort_by(|x, y| s(&x["created"]).cmp(s(&y["created"])));
    data["overdue"] = late.into();
    data["recent"] = recent.into();
    if yes(&data["processed"]) {
        let p = &mut data["processed"];
        let mut total = 0;
        for (kind, title) in [("converted", "Сконвертирован"), ("rejected", "Забракован")]
        {
            let group = review(kind)?;
            let mut rows = take_rows(p, kind);
            rows.retain(|entry| {
                let key = id(&entry["id"]);
                out.push(decision(
                    &group,
                    kind,
                    &key,
                    &format!("{title} · лид № {key} · справочно"),
                    Some(true),
                ));
                approved(&group, &key, true)
            });
            total += rows.len();
            p[kind] = rows.into();
        }
        p["total"] = total.into();
    }
    Ok(())
}

fn clients(v: &View<'_>, data: &mut Value, r: &Value, out: &mut Vec<Value>) {
    let ids = take_rows(data, "client_ids");
    let Some(mut total) = data["audit"]["total"].as_i64() else {
        return;
    };
    let issues = take_rows(data, "issues");
    let issue = issues
        .iter()
        .map(|x| (id(&x["id"]), x))
        .collect::<HashMap<_, _>>();
    let mut seen = HashSet::new();
    let mut effective = vec![];
    for key in issues
        .iter()
        .map(|x| id(&x["id"]))
        .chain(ids.iter().map(id))
    {
        if !seen.insert(key.clone()) {
            continue;
        }
        let original = issue.get(&key);
        let mut label = format!("Клиент № {key}");
        if let Some(row) = original {
            let why = array(&row["missing"])
                .iter()
                .map(|key| match s(key) {
                    "name" => "наименование",
                    "inn" => "ИНН",
                    "region" => "регион",
                    "company_type" => "тип компании",
                    "source" => "источник",
                    "format" => "формат названия",
                    "duplicate" => "возможный дубль",
                    other => other,
                })
                .collect::<Vec<_>>()
                .join(", ");
            if !why.is_empty() {
                label.push_str(" · ");
                label.push_str(&why);
            }
        }
        let mut row = decision(r, "company", &key, &label, Some(original.is_none()));
        let origin = s(&v.cfg["portal_origin"]).trim_end_matches('/');
        let url = key
            .parse::<u64>()
            .ok()
            .filter(|n| *n > 0 && !origin.is_empty())
            .map(|n| format!("{origin}/crm/company/details/{n}/"));
        row["url"] = json!(url);
        out.push(row);
        if excluded(r, &key) {
            total -= 1;
        } else if !approved(r, &key, original.is_none()) {
            effective.push(
                original
                    .copied()
                    .cloned()
                    .unwrap_or_else(|| json!({"id":key,"missing":["manual"],"url":url})),
            );
        }
    }
    data["audit"]["total"] = total.into();
    data["issues"] = effective.into();
}

/// Both the browser and the review handler must use the same cohort.
pub(super) fn detail(
    v: &View<'_>,
    emp: &Value,
    ctx: &Value,
    report: &mut Value,
    rules: &[Value],
) -> Checked<()> {
    let login = s(&emp["login"]);
    let month = s(&ctx["month"]);
    let private = v.me["role"] == "manager" || v.me["login"] == login;
    let author = funnels::marketing_author(v.cfg).is_some_and(|who| who["login"] == login);
    let uid = id(&emp["b24_user_id"]);
    let mut snapshot = if author {
        read_json(
            v.db,
            "SELECT trial FROM marketing_months WHERE login=? AND author=? AND month=?",
            [login, &uid, month],
        )?
    } else {
        Value::Null
    };
    let has = snapshot["month"] == month && snapshot["items"].is_object();
    if yes(&report["draft"]) {
        if private && has {
            let before = s(&v.rules["positions"]["marketing"]["active_from"]);
            let mut trend = vec![];
            for row in tuples(v.db,"SELECT month, trial FROM marketing_months WHERE login=? AND author=? ORDER BY month",[login,&uid])?{
                if before.is_empty()||s(&row[0])<before{
                    let data:Value=serde_json::from_str(s(&row[1]))?;
                    trend.push(json!({"month":row[0],"scores":trial_scores(&data["items"])}));
                }
            }
            report["marketing_scores"] = trial_scores(&snapshot["items"]);
            report["marketing_trend"] = trend.into();
            report["marketing_trial"] = snapshot;
        }
        return Ok(());
    }
    if yes(&report["absent"]) {
        return Ok(());
    }
    let group = report["items"].as_array_mut().ok_or("marketing items")?;
    for (spec, it) in rules.iter().zip(group) {
        let code = s(&spec["code"]);
        if it["status"] == "draft" {
            continue;
        }
        let fact = marketing_component(v, emp, ctx, spec, &snapshot)?;
        let mut reviews = vec![];
        let mut missing = Value::Null;
        let data = snapshot
            .get_mut("items")
            .and_then(|entries| entries.get_mut(code))
            .unwrap_or(&mut missing);
        let review = |kind: &str| reviewed(v.db, login, month, code, kind);
        if yes(data) {
            match code {
                "marketing_companies" | "marketing_investments" => {
                    leads(data, code, &review("leads")?, &mut reviews)
                }
                "marketing_inbound" => queue(data, &review, &mut reviews)?,
                "marketing_crm" => {
                    for kind in ["instructions", "crm"] {
                        if let Some(part) = data.get_mut(kind) {
                            tasks(part, kind, &review(kind)?, &mut reviews);
                        }
                    }
                    clients(v, data, &review("company")?, &mut reviews);
                }
                "marketing_materials" | "marketing_discipline" => {
                    let kind = code.trim_start_matches("marketing_");
                    tasks(data, kind, &review(kind)?, &mut reviews);
                }
                _ => return Err("unknown marketing criterion".into()),
            }
        }
        let name = match code {
            "marketing_companies" => "Зачтено компаний",
            "marketing_investments" => "Зачтено инвестпроектов",
            "marketing_inbound" => "Просрочено вне отдела продаж",
            "marketing_crm" => "Контроль CRM и выполнение плана",
            "marketing_materials" => "Доля принятого плана",
            "marketing_discipline" => "Задачи, закрытые в срок",
            _ => return Err("unknown marketing criterion".into()),
        };
        let unit = if matches!(
            code,
            "marketing_crm" | "marketing_materials" | "marketing_discipline"
        ) {
            "%"
        } else {
            ""
        };
        let mut comp = if fact["op"] == "<=" {
            at_most(
                name,
                fact["fact"].clone(),
                fact["target"].clone(),
                unit,
                s(&fact["source"]),
            )
        } else {
            at_least(
                name,
                fact["fact"].clone(),
                fact["target"].clone(),
                unit,
                s(&fact["source"]),
            )
        };
        if matches!(code, "marketing_companies" | "marketing_investments")
            && yes(&ctx["in_progress"])
            && n(&ctx["wd"]) > 0.
        {
            comp["pace"] = round(
                n(&fact["target"]) * n(&ctx["wd_elapsed"]) / n(&ctx["wd"]),
                1,
            )
            .into();
        }
        let mut comps = vec![comp];
        if code == "marketing_crm" && i(&data["audit"]["total"]) > 0 {
            let total = i(&data["audit"]["total"]);
            let mut summary = at_least(
                "Карточки без замечаний",
                total - array(&data["issues"]).len() as i64,
                total,
                "",
                "Битрикс24",
            );
            summary["informative"] = true.into();
            comps.push(summary);
        }
        if private && author && fact["source"] == "Оценка руководителя" {
            let score = rows(
                v.db,
                "SELECT score,comment FROM monthly_scores WHERE emp=? AND month=? AND criterion=?",
                [login, month, code],
            )?
            .pop()
            .unwrap_or_else(|| json!({"score":null,"comment":""}));
            it["manual"] =
                json!({"period":"month","month":month,"criteria":[code],"scores":{(code):score}});
        }
        it["components"] = comps.into();
        if private {
            it["review_rows"] = reviews.into();
        }
    }
    if private && has {
        report["marketing_evidence"] = project(&snapshot, &["month", "asof", "cutoff", "items"]);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reviews_apply_once_and_preserve_the_original_status() {
        let mut data = json!({"rows":[{"id":"a","status":"late"},{"id":"b","status":"ok"},{"id":"c","status":"future"}]});
        let mut list = vec![];
        tasks(
            &mut data,
            "discipline",
            &json!({"decisions":{"a":1},"excluded":["b"]}),
            &mut list,
        );
        assert_eq!(list.len(), 3);
        assert_eq!(list[1]["excluded"], true);
        assert_eq!(data["total"], 2);
        assert_eq!(data["ontime"], 1);
        assert_eq!(data["due"], 1);
        assert_eq!(data["rows"][0]["source_status"], "late");
        assert!(list[2]["auto"].is_null());
    }
    #[test]
    fn same_company_counts_once_for_base_and_twice_for_projects() {
        for (code, duplicate) in [
            ("marketing_companies", true),
            ("marketing_investments", false),
        ] {
            let mut list = vec![];
            let mut info = json!({"rows":[{"id":"a","company":"1","strict":"review"},{"id":"b","company":"1","strict":"review"}]});
            leads(&mut info, code, &Value::Null, &mut list);
            assert_eq!(list[1]["duplicate"], duplicate);
            assert_eq!(list[1]["counted"], !duplicate);
        }
    }
}

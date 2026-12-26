//! The employee page and the team total use the same HR panels and review decisions.
use super::*;
use ttk_dashboard::employee::at_least;

pub(super) fn facts(v: &View<'_>, emp: &Value, ctx: &Value, history: &Value) -> Checked<Value> {
    let month = s(&ctx["month"]);
    if yes(&ctx["future"]) {
        return Ok(json!({"summary":{},"editable":false}));
    }
    let panels = personnel::hr_for_calculation(v, emp, month).ok_or("hr panels")?;
    if !yes(&panels) {
        return Err("unknown HR owner".into());
    }
    let (row, summary) = if v.cfg["zup"]["hr_trial"]["enabled"] != true {
        (json!({}), json!({}))
    } else if let Some(row) = array(&history["months"])
        .iter()
        .find(|r| r["month"] == month)
    {
        (
            row.clone(),
            project(
                history,
                &["asof", "updated", "error", "tasks_asof", "context"],
            ),
        )
    } else if let Some(saved) =
        rows(v.db, "SELECT * FROM hr_kpi_months WHERE month=?", [month])?.pop()
    {
        let mut row: Value = serde_json::from_str(s(&saved["payload"]))?;
        let same = saved["task_owner"] == emp["b24_user_id"];
        row["tasks"] = if same && yes(&saved["tasks"]) {
            serde_json::from_str(s(&saved["tasks"]))?
        } else {
            Value::Null
        };
        (
            row,
            json!({"asof":saved["observed"],"updated":saved["updated"],"archived":true,
            "tasks_asof":if same{&saved["tasks_asof"]}else{&Value::Null},"context":[]}),
        )
    } else {
        (json!({}), json!({"error":history["error"],"context":[]}))
    };
    Ok(json!({"row":row,"summary":summary,"editable":true,"panels":panels}))
}
fn extra(detail: &mut Value, label: &str, value: Value) {
    let value = if value.is_null() {
        Value::from("—")
    } else {
        value
    };
    detail["extra"]
        .as_array_mut()
        .expect("extra list")
        .push(json!({"label":label,"value":value}));
}
fn fields(detail: &mut Value, panel: &Value, keys: &[(&str, &str)]) {
    for (key, label) in keys {
        extra(detail, label, panel[*key].clone());
    }
}
fn pending(detail: &mut Value, state: &str, note: &str) {
    detail["hr_state"] = state.into();
    detail["hr_note"] = note.into();
}
fn hiring(data: &Value, detail: &mut Value) -> Option<f64> {
    if !yes(data) {
        return None;
    }
    detail["review_rows"] = data["review_rows"].clone();
    extra(detail, "Приёмов в KPI", data["total"].clone());
    if !yes(&data["complete"]) {
        pending(detail, "nodata", "Ждём полную загрузку приёмов из ЗУП.");
        return None;
    }
    if i(&data["total"]) == 0 {
        detail["hr_note"] = "В расчёте нет приёмов. KPI выполнен полностью.".into();
        return Some(1.);
    }
    fields(
        detail,
        data,
        &[
            ("on_time", "В срок"),
            ("late", "С просрочкой"),
            ("unresolved", "Нужно проверить"),
            ("missing_levels", "Не выбрано звено"),
            ("missing_links", "Проверить задачу"),
            ("matched_dates", "Даты совпадают"),
            ("mismatches", "Даты расходятся"),
            ("open_count", "Приёмы с открытой задачей"),
        ],
    );
    if yes(&data["missing_links"]) && !yes(&data["tasks_asof"]) {
        pending(detail,"nodata","Для приёмов без публикации на hh.ru нужны задачи подбора из Б24. Задачи ещё не загружены.");
        return None;
    }
    if yes(&data["unresolved"]) {
        let reasons = [
            ("missing_levels", "выберите звено"),
            (
                "missing_links",
                "выберите вакансию hh.ru или подтвердите задачу Б24",
            ),
            ("rejected", "проверьте решения «Нет»"),
        ]
        .into_iter()
        .filter(|(k, _)| yes(&data[*k]))
        .map(|(_, msg)| msg)
        .collect::<Vec<_>>();
        pending(
            detail,
            "awaiting",
            &format!("В разделе «Подбор сотрудников» {}.", reasons.join(", ")),
        );
    }
    yes(&data["counted"]).then(|| n(&data["on_time"]) / n(&data["total"]))
}
fn adaptation(state: &Value, detail: &mut Value, editable: bool) -> Option<f64> {
    let a = &state["panels"]["adaptation"];
    if !yes(&state["row"]) || !yes(a) {
        if editable {
            pending(
                detail,
                "nodata",
                "Ждём сведения об испытательных сроках из ЗУП.",
            );
        }
        return None;
    }
    detail["review_rows"] = a["review_rows"].clone();
    fields(
        detail,
        a,
        &[
            ("plan", "В плане на месяц"),
            ("passed", "Прошли адаптацию"),
            ("pending", "Продолжают адаптацию"),
            ("expired", "Без отметки к концу срока"),
            ("dismissed", "Уволены без адаптации"),
        ],
    );
    if i(&a["plan"]) > 0 {
        return Some(n(&a["passed"]) / n(&a["plan"]));
    }
    if yes(&state["summary"]["error"]) || yes(&state["row"]["unknown_trial"]) {
        pending(
            detail,
            "nodata",
            "Проверьте данные об испытательных сроках в ЗУП.",
        );
        return None;
    }
    detail["hr_note"] =
        "На этот месяц нет сотрудников на адаптации. KPI выполнен полностью.".into();
    Some(1.)
}
fn quality(state: &Value, detail: &mut Value, editable: bool) -> Option<f64> {
    let data = &state["panels"]["quality"];
    if yes(data) {
        detail["review_rows"] = data["review_rows"].clone();
        fields(
            detail,
            data,
            &[
                ("total", "Результатов за месяц"),
                ("passed", "Прошли испытание"),
                ("failed", "Не прошли"),
                ("watch", "Работают менее трёх месяцев"),
            ],
        );
        if yes(&data["unknown"]) {
            extra(
                detail,
                "Уточнить длительность испытания",
                data["unknown"].clone(),
            );
        }
        if i(&data["total"]) == 0 {
            pending(
                detail,
                "hr_empty",
                "Нет результатов испытания за этот месяц.",
            );
        }
    } else if editable {
        pending(
            detail,
            "nodata",
            "Сведения об испытаниях ещё не загружены из ЗУП.",
        );
    }
    let row = &state["row"];
    if yes(row) {
        extra(detail, "Уволились за месяц", row["left"].clone());
        extra(
            detail,
            "Из них в первые три месяца",
            (i(&row["early"]) + i(&row["excluded_early"]) + i(&row["unknown_early"])).into(),
        );
        extra(
            detail,
            "Текучесть по месяцу приёма, справочно",
            row["turnover"].as_f64().map(|n| format!("{n}%")).into(),
        );
        for cohort in array(&state["summary"]["context"]) {
            let period = s(&cohort["month"]);
            if row["origins"].get(period).is_some() && !cohort["turnover"].is_null() {
                if let Some((year, month)) = period.split_once('-') {
                    extra(
                        detail,
                        &format!("Среди принятых в {month}.{year}"),
                        format!(
                            "{} из {} ({}%)",
                            i(&cohort["lost"]),
                            i(&cohort["hired"]),
                            n(&cohort["turnover"])
                        )
                        .into(),
                    );
                }
            }
        }
    }
    (n(&data["total"]) > 0.).then(|| n(&data["passed"]) / n(&data["total"]))
}
fn automation(data: &Value, detail: &mut Value) -> Option<f64> {
    if !yes(data) {
        return None;
    }
    detail["review_rows"] = data["review_rows"].clone();
    extra(detail, "Проект", data["title"].clone());
    if data["done"].is_null() {
        pending(detail, "nodata", "Нет выгрузки проекта Б24 за этот месяц.");
    } else {
        fields(
            detail,
            data,
            &[
                ("plan", "Поставлено"),
                ("done", "Засчитано"),
                ("late", "Просрочено"),
                ("no_deadline", "Без срока"),
            ],
        );
        if yes(&data["no_deadline"]) {
            detail["hr_note"] = "Задачи без срока можно зачесть вручную.".into();
        }
    }
    data["done"].as_f64()
}

fn assignments(
    v: &View<'_>,
    emp: &Value,
    month: &str,
    state: &Value,
    detail: &mut Value,
) -> Checked<Option<f64>> {
    let mut tasks = state["row"]["tasks"].clone();
    if let Some(list) = tasks["rows"].as_array() {
        let review = reviewed(v.db, s(&emp["login"]), month, "hr_discipline", "assignment")?;
        let (mut total, mut completed, mut late) = (0, 0, 0);
        let mut reviews = vec![];
        let owner = id(&emp["b24_user_id"]);
        let origin = s(&v.cfg["portal_origin"]).trim_end_matches('/');
        for task in list {
            let key = id(&task["id"]);
            let moves = i(&task["violations"]);
            let label = format!("Поручение № {key} · нарушений срока по Б24: {moves}");
            let mut action = decision(&review, "assignment", &key, &label, Some(moves == 0));
            let url = key
                .parse::<u64>()
                .ok()
                .filter(|n| *n > 0 && !origin.is_empty())
                .map(|n| format!("{origin}/company/personal/user/{owner}/tasks/task/view/{n}/"));
            action["url"] = url.into();
            reviews.push(action);
            if excluded(&review, &key) {
                continue;
            }
            total += 1;
            completed += i64::from(yes(&task["completed"]));
            if !approved(&review, &key, moves == 0) {
                late += moves.max(1);
            }
        }
        let efficiency = (total > 0)
            .then(|| ((100.0 - late as f64 / total as f64 * 100.).max(0.) + 0.5).floor());
        tasks =
            json!({"total":total,"completed":completed,"violations":late,"efficiency":efficiency});
        detail["review_rows"] = reviews.into();
    }
    let complete = yes(&tasks) && yes(&state["summary"]["tasks_asof"]);
    if complete {
        fields(
            detail,
            &tasks,
            &[
                ("total", "Поручений в работе"),
                ("completed", "Закрыто"),
                ("violations", "Нарушений срока"),
            ],
        );
        if tasks["total"] == 0 {
            detail["hr_note"] = "За месяц нет подходящих поручений. KPI выполнен полностью.".into();
            return Ok(Some(1.));
        }
        if let Some(eff) = tasks["efficiency"].as_f64() {
            return Ok(Some(eff / 100.));
        }
    }
    if yes(&state["editable"]) {
        pending(
            detail,
            "nodata",
            "Нет полной выгрузки поручений из Битрикс24 за этот месяц.",
        );
    }
    Ok(None)
}
pub(super) fn detail(
    v: &View<'_>,
    emp: &Value,
    month: &str,
    spec: &Value,
    state: &Value,
) -> Checked<Value> {
    let mut data = json!({"extra":[]});
    let editable = yes(&state["editable"]);
    let (label, value, unit, source) = match s(&spec["code"]) {
        "hr_vacancy_time" => (
            "Доля приёмов в срок",
            hiring(&state["panels"]["hiring"], &mut data),
            "%",
            "hh.ru + Битрикс24 + 1С ЗУП",
        ),
        "hr_productivity" => (
            "Прошли адаптацию из плана месяца",
            adaptation(state, &mut data, editable),
            "%",
            "1С ЗУП + отметки HR",
        ),
        "hr_probation" => (
            "Прошли испытание",
            quality(state, &mut data, editable),
            "%",
            "1С ЗУП",
        ),
        "hr_automation" => (
            "Задачи без просрочки",
            automation(&state["panels"]["automation"], &mut data),
            "шт.",
            "Битрикс24",
        ),
        "hr_discipline" => (
            "Эффективность поручений",
            assignments(v, emp, month, state, &mut data)?,
            "%",
            "Битрикс24",
        ),
        _ => return Err("unknown HR criterion".into()),
    };
    data["components"] = json!([at_least(
        label,
        value,
        spec["params"]["target"].clone(),
        unit,
        source
    )]);
    Ok(data)
}
pub(super) fn authorize(v: &View<'_>, emp: &Value, month: &str, report: &mut Value) -> Option<()> {
    let admin = v.me["role"] == "manager";
    let private = admin || v.me["login"] == emp["login"];
    if private && !yes(&report["draft"]) && !yes(&report["absent"]) {
        let controls = personnel::hr_controls(v, emp, month)?;
        let names = array(&controls["adaptation"]["rows"])
            .iter()
            .filter(|p| yes(&p["name"]))
            .map(|p| (s(&p["event"]), &p["name"]))
            .collect::<HashMap<_, _>>();
        if let Some(it) = report["items"]
            .as_array_mut()?
            .iter_mut()
            .find(|it| it["code"] == "hr_productivity")
        {
            if let Some(list) = it.get_mut("review_rows").and_then(Value::as_array_mut) {
                for entry in list {
                    if let Some(name) = names.get(s(&entry["ref"])) {
                        entry["label"] = (**name).clone();
                    }
                }
            }
        }
        report["hr_controls"] = controls;
    }
    if !private {
        report.as_object_mut()?.remove("hr_summary");
        for item in report["items"].as_array_mut()? {
            let fields = item.as_object_mut()?;
            fields.remove("review_rows");
            fields.remove("extra");
            fields.remove("hr_note");
        }
    }
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_a_confirmed_empty_plan_is_a_full_success() {
        let mut state =
            json!({"row":{},"summary":{},"panels":{"adaptation":{"plan":0,"passed":0}}});
        let mut detail = json!({"extra":[]});
        assert_eq!(adaptation(&state, &mut detail, true), None);
        state["row"] = json!({"month":"2026-12"});
        assert_eq!(adaptation(&state, &mut detail, true), Some(1.));
        state["summary"]["error"] = true.into();
        assert_eq!(adaptation(&state, &mut detail, true), None);
        state["panels"]["adaptation"] = json!({"plan":5,"passed":1});
        assert_eq!(adaptation(&state, &mut detail, true), Some(0.2));
    }

    #[test]
    fn turnover_shows_the_original_hiring_cohort() {
        let state = json!({"row":{"origins":{"2026-10":1}},"summary":{"context":[
            {"month":"2026-10","lost":1,"hired":4,"turnover":25.0},
            {"month":"2026-09","lost":1,"hired":2,"turnover":50.0}]}});
        let mut detail = json!({"extra":[]});
        quality(&state, &mut detail, true);
        assert_eq!(
            detail["extra"][3],
            json!({"label":"Среди принятых в 10.2026","value":"1 из 4 (25%)"})
        );
        assert_eq!(array(&detail["extra"]).len(), 4);
    }

    #[test]
    fn unresolved_hire_holds_even_a_partial_payment() {
        let mut detail = json!({"extra":[]});
        let data = json!({"total":3,"complete":true,"counted":2,"on_time":2,"unresolved":1,"missing_levels":1});
        assert_eq!(hiring(&data, &mut detail), Some(2. / 3.));
        assert_eq!(detail["hr_state"], "awaiting");
        assert_eq!(
            detail["hr_note"],
            "В разделе «Подбор сотрудников» выберите звено."
        );
    }
}

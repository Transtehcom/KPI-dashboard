use super::*;

fn reason(row: &Value) -> &str {
    if yes(&row["reason"]) {
        s(&row["reason"])
    } else {
        "без описания"
    }
}

struct Fines {
    rows: Vec<Value>,
    reviews: Vec<Value>,
    block: Value,
    known: bool,
    sourced: bool,
}

fn fines(card: &Card<'_, '_>, code: &str) -> Option<Fines> {
    let mut review = card.review(code, "penalty")?;
    let mut rows = vec![];
    let mut any = false;
    for row in card.rows("SELECT '1c:' || id AS ref,dt,amount,reason FROM penalties WHERE emp=? AND dt>=? AND dt<=?
                    UNION ALL SELECT 'manual:' || id AS ref,dt,amount,reason FROM manual_penalties WHERE emp=? AND dt>=? AND dt<=?",
            [card.login,card.first,card.last,card.login,card.first,card.last])? {
        any=true;
        let amount=if yes(&row["amount"]){identity(&row["amount"])}else{"0".into()};
        let title=format!("Учитывать штраф от {} · {} · {amount} ₽",s(&row["dt"]),reason(&row));
        if review.apply(s(&row["ref"]),title,Some(true))==Some(true) {rows.push(row);}
    }
    let checked = !card
        .rows(
            "SELECT 1 FROM penalty_checks WHERE emp=? AND month=?",
            [card.login, card.month],
        )?
        .is_empty();
    let sourced = if code == "tender_receivables" {
        !card.rows("SELECT 1 FROM penalties LIMIT 1", [])?.is_empty()
    } else {
        card.covered("penalties")?
    };
    let mut block = json!({"month":card.month,"checked":checked,"source_known":sourced && code!="tender_receivables"});
    for (table, key, prefix) in [
        ("manual_penalties", "rows", "manual:"),
        ("penalties", "onec_rows", "1c:"),
    ] {
        let mut records=card.rows(&format!("SELECT id,dt,amount,reason FROM {table} WHERE emp=? AND substr(dt,1,7)=? ORDER BY dt"),
                                 [card.login,card.month])?;
        records.retain(|row| {
            !review
                .removed
                .contains(&format!("{prefix}{}", identity(&row["id"])))
        });
        block[key] = Value::Array(records);
    }
    Some(Fines {
        rows,
        reviews: review.rows,
        block,
        known: any || checked || sourced,
        sourced,
    })
}

fn entry(card: &Card<'_, '_>, code: &str) -> Option<Value> {
    let review = card.review(code, "sale_due")?;
    let manual = manual_fields(card, "sales")?;
    let mut result = vec![];
    for row in card.rows("SELECT * FROM sales WHERE emp=? AND (dt BETWEEN ? AND ? OR (dt < ? AND paid_date IS NULL)) ORDER BY dt",
                         [card.login,card.first,&format!("{}T23:59:59",card.last),card.first])? {
        let id=s(&row["id"]);
        if review.removed.contains(id){continue;}
        let fields=["due_date","paid_date"];
        let keys=manual_keys(&manual,id,&fields);
        result.push(json!({"ref":id,"cells":[row["doc"],prefix(s(&row["dt"]),10),row["client"],row["revenue"]],
                   "values":pick(&row,&fields),"manual":keys}));
    }
    Some(
        json!({"table":"sales","columns":["Реализация","Дата","Клиент","Выручка без НДС, ₽"],
       "fields":[{"key":"due_date","type":"date","title":"Срок оплаты"},{"key":"paid_date","type":"date","title":"Оплачено полностью"}],
       "rows":result}),
    )
}

pub(super) fn decorate(card: &Card<'_, '_>, code: &str, item: &mut Value) -> Option<()> {
    if code == "receivables_pm" || (code == "receivables_overdue" && !has_receivables(card)?) {
        item["entry"] = entry(card, code)?;
    }
    if code == "tender_receivables" && item.get("penalties").is_none() {
        item["penalties"] = fines(card, code)?.block;
    }
    Some(())
}

fn has_receivables(card: &Card<'_, '_>) -> Option<bool> {
    Some(
        !card
            .rows("SELECT 1 FROM receivables LIMIT 1", [])?
            .is_empty(),
    )
}

fn source_rows(card: &Card<'_, '_>, onec: bool) -> Option<Vec<Value>> {
    let sql = if onec {
        "SELECT * FROM receivables WHERE emp=?"
    } else {
        "SELECT id,doc,client,dt AS ship_date,due_date,paid_date,revenue AS amount FROM sales WHERE emp=? AND due_date IS NOT NULL"
    };
    card.rows(sql, [card.login])
}

fn historic_pm(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let rows = source_rows(card, false)?;
    let first = day(&card.ctx["first"])?;
    let asof = day(&card.ctx["asof"])?;
    let mut pay = card.review("receivables_pm", "payment_on_time")?;
    let mut late = card.review("receivables_pm", "sale_due")?;
    let mut details = vec![];
    let (mut good, mut worst) = (0usize, 0);
    for row in &rows {
        let id = s(&row["id"]);
        let doc = first_of(row, &["doc", "id"]);
        let Some(due) = day(&row["due_date"]).filter(|d| *d <= asof) else {
            continue;
        };
        let paid = day(&row["paid_date"]);
        if due >= first {
            let note = format!("Оплачено в срок · {doc} · {}", s(&row["due_date"]));
            good += usize::from(
                pay.apply(id, note, Some(paid.is_some_and(|d| d <= due))) == Some(true),
            );
        }
        if paid.is_some_and(|d| d < first) || late.removed.contains(id) {
            continue;
        }
        let days = (paid.unwrap_or(asof).min(asof) - due).num_days().max(0);
        if late.apply(
            id,
            format!(
                "Учитывать просрочку {doc} · срок {} · {days} дн.",
                s(&row["due_date"])
            ),
            Some(true),
        ) == Some(true)
        {
            worst = worst.max(days);
        }
        if days > 0 {
            let value = if yes(&row["paid_date"]) {
                s(&row["paid_date"])
            } else {
                "не оплачено"
            };
            details.push(json!([
                row["doc"],
                row["client"],
                row["amount"],
                row["due_date"],
                value,
                days
            ]));
        }
    }
    details.sort_by(|x, y| y[5].as_i64().cmp(&x[5].as_i64()));
    let components = json!([
        at_least(
            "Оплачено в срок (по отгрузкам со сроком в месяце)",
            share(good, pay.rows.len()),
            1.0,
            "%",
            INPUT
        ),
        at_most(
            "Максимальная просрочка",
            (!rows.is_empty()).then_some(worst),
            p["overdue_days_max"].clone(),
            "дн",
            INPUT
        )
    ]);
    if rows.is_empty() {
        return Some(json!({"components":components}));
    }
    pay.rows.extend(late.rows);
    Some(
        json!({"components":components,"review_rows":pay.rows,"details":{
        "columns":["Документ","Клиент","Сумма, ₽","Срок оплаты","Оплачено","Просрочка, дн"],"rows":details}}),
    )
}

fn guarantees(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let rows = card.rows("SELECT * FROM guarantees WHERE emp=?", [card.login])?;
    let mut contracts = card.review("tender_receivables", "contract_return")?;
    let mut applications = card.review("tender_receivables", "application_return")?;
    let mut delay = Vec::new();
    let mut details = vec![];
    let mut good = 0;
    let first = day(&card.ctx["first"])?;
    let last = day(&card.ctx["last"])?;
    let cal = Calendar::new(card.view.cfg);
    for row in rows.iter().filter(|r| r["kind"] == "contract") {
        let id = s(&row["id"]);
        if contracts.removed.contains(id) {
            continue;
        }
        let Some(paid) = day(&row["return_date"]).filter(|d| first <= *d && *d <= last) else {
            continue;
        };
        let Some(acts) = day(&row["acts_date"]) else {
            continue;
        };
        let days = (paid - acts).num_days();
        let title = format!(
            "Учитывать срок возврата обеспечения контракта {} · {days} дн.",
            first_of(row, &["ref", "id"])
        );
        if contracts.apply(id, title, Some(true)) == Some(true) {
            delay.push(days);
        }
        details.push(json!([
            "Обеспечение контракта",
            row["ref"],
            row["amount"],
            row["acts_date"],
            row["return_date"],
            format!("{days} дн.")
        ]));
    }
    for row in rows.iter().filter(|r| r["kind"] == "application") {
        let id = s(&row["id"]);
        if applications.removed.contains(id) {
            continue;
        }
        let Some(when) = day(&row["unblock_date"]).filter(|d| first <= *d && *d <= last) else {
            continue;
        };
        let auto = day(&row["return_date"]).is_some_and(|d| cal.between(when, d) <= 1);
        let title = format!(
            "Возврат обеспечения заявки {} в срок",
            first_of(row, &["ref", "id"])
        );
        let ok = applications.apply(id, title, Some(auto)) == Some(true);
        good += usize::from(ok);
        details.push(json!([
            "Обеспечение заявки",
            row["ref"],
            row["amount"],
            row["unblock_date"],
            if yes(&row["return_date"]) {
                s(&row["return_date"])
            } else {
                "не возвращено"
            },
            if ok {
                "в срок"
            } else {
                "просрочено"
            }
        ]));
    }
    let fines = fines(card, "tender_receivables")?;
    for row in &fines.rows {
        details.push(json!([
            "Штраф",
            row["reason"],
            row["amount"],
            row["dt"],
            "",
            ""
        ]));
    }
    let avg = (!delay.is_empty()).then(|| delay.iter().sum::<i64>() as f64 / delay.len() as f64);
    let list = json!([
        at_most(
            "Среднее время возврата обеспечения контракта",
            avg,
            p["contract_return_days_max"].clone(),
            "дн",
            ONE
        ),
        at_least(
            "Обеспечения заявок возвращены за 1 рабочий день",
            share(good, applications.rows.len()),
            p["unblock_share_min"].clone(),
            "%",
            ONE
        ),
        at_most(
            "Штрафы за нарушение фин. дисциплины",
            fines.known.then_some(fines.rows.len()),
            p["penalties_max"].clone(),
            "шт",
            if fines.sourced { ONE } else { HAND }
        )
    ]);
    contracts.rows.extend(applications.rows);
    contracts.rows.extend(fines.reviews);
    Some(
        json!({"components":list,"penalties":fines.block,"review_rows":contracts.rows,
       "details":{"columns":["Тип","Основание","Сумма, ₽","Дата события","Возврат","Итог"],"rows":details}}),
    )
}

fn current(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let onec = has_receivables(card)?;
    let rows = source_rows(card, onec)?;
    let source = if onec { ONE } else { INPUT };
    let first = day(&card.ctx["first"])?;
    let asof = day(&card.ctx["asof"])?;
    let cal = Calendar::new(card.view.cfg);
    let mut review = card.review(
        "receivables_overdue",
        if onec { "receivable" } else { "sale_due" },
    )?;
    let mut overrides = json!({});
    if onec {
        for r in card.rows(
            "SELECT m.ref,m.field,m.value FROM manual_fields m JOIN receivables r ON r.id=m.ref
            WHERE m.tbl='receivables' AND m.field IN ('due_date','paid_date') AND r.emp=?",
            [card.login],
        )? {
            overrides[s(&r["ref"])][s(&r["field"])] = r["value"].clone();
        }
    }
    let mut worst = 0;
    let mut considered = vec![];
    let mut lines = vec![];
    for raw in &rows {
        let id = s(&raw["id"]);
        if review.removed.contains(id) {
            continue;
        }
        let mut row = raw.clone();
        if onec && yes(&row["history"]) {
            let states: Vec<Value> = serde_json::from_str(s(&row["history"])).ok()?;
            if let Some(state) = states.into_iter().rev().find(|r| s(&r["at"]) <= card.asof) {
                if let Value::Object(fields) = state {
                    row.as_object_mut()?.extend(fields);
                }
            } else {
                row["amount"] = json!(0.0);
                row["ship_date"] = Value::Null;
                row["paid_date"] = Value::Null;
            }
        }
        let source_paid = row["paid_date"].clone();
        let edits = &overrides[id];
        if let Some(value) = edits.get("due_date") {
            row["due_date"] = value.clone();
        }
        if let Some(value) = edits.get("paid_date").filter(|x| !x.is_null()) {
            row["paid_date"] = if *value == "unpaid" {
                Value::Null
            } else {
                value.clone()
            };
            if yes(&source_paid) && !yes(&row["amount"]) && yes(&row["ship_date"]) {
                row["amount"] = if yes(&row["planned_amount"]) {
                    row["planned_amount"].clone()
                } else {
                    raw["amount"].clone()
                };
            }
        }
        let Some(due) = day(&row["due_date"]) else {
            continue;
        };
        let paid = day(&row["paid_date"]);
        let shipped = day(&row["ship_date"]);
        if paid.is_some_and(|d| d < first) || day(&row["order_date"]).is_some_and(|d| d > asof) {
            continue;
        }
        let paid_now = paid.filter(|d| *d <= asof);
        let debt =
            row["amount"].as_f64().is_some_and(|n| n > 0.0) && shipped.is_none_or(|d| d <= asof);
        let late = if debt {
            cal.between(due, paid_now.unwrap_or(asof))
        } else {
            0
        };
        let label = format!(
            "{} · срок {} · {late} раб. дн.",
            first_of(&row, &["doc", "id"]),
            s(&row["due_date"])
        );
        if review.apply(id, format!("Учитывать просрочку {label}"), Some(true)) == Some(true)
        {
            worst = worst.max(late);
            considered.push((late, label));
        }
        if late == 0 && !onec {
            continue;
        }
        let status = if paid_now.is_some() {
            if late > 0 {
                "Оплачен с просрочкой"
            } else {
                "Оплачен"
            }
        } else if !debt {
            if shipped.is_none_or(|d| d > asof) {
                "Не отгружен"
            } else {
                "Нет задолженности"
            }
        } else if late > 0 {
            "Просрочен"
        } else if due > asof {
            "Срок не наступил"
        } else {
            "Не просрочен"
        };
        let line = json!([
            row["doc"],
            row["client"],
            if yes(&row["planned_amount"]) {
                &row["planned_amount"]
            } else {
                &row["amount"]
            },
            row["due_date"],
            paid_now.map_or_else(|| "не оплачено".into(), |d| d.to_string()),
            late,
            if paid_now.is_some() || !debt {
                json!(0)
            } else {
                row["amount"].clone()
            },
            status,
            if paid_now.is_some() {
                "—"
            } else {
                "До полной оплаты"
            }
        ]);
        let date = json!({"ref":id,"manual":edits.get("due_date").is_some(),"source_value":raw["due_date"]});
        let payment = json!({"ref":id,"manual":!edits["paid_date"].is_null(),"source_value":source_paid,"effective_value":row["paid_date"]});
        lines.push((line, date, payment));
    }
    let threshold = &p["scale"][0][0];
    let known = onec || !rows.is_empty();
    let performance = at_most(
        "Самая большая просрочка оплаты",
        known.then_some(worst),
        threshold.clone(),
        "раб. дн",
        source,
    );
    let mut result = json!({"components":[performance]});
    if known {
        lines.sort_by(|x, y| {
            y.0[5]
                .as_i64()
                .cmp(&x.0[5].as_i64())
                .then_with(|| s(&x.0[3]).cmp(s(&y.0[3])))
        });
        let mut details = json!({"columns":[if onec{"Заказ клиента"}else{"Документ"},"Клиент","Сумма, ₽","Срок оплаты",
            "Оплачено полностью","Просрочка, раб. дн","Остаток на дату, ₽","Статус","Контроль в следующих месяцах"],
            "rows":lines.iter().map(|x|&x.0).collect::<Vec<_>>()});
        if onec {
            details["date_edit"] = json!({"table":"receivables","field":"due_date","column":3,"rows":lines.iter().map(|x|&x.1).collect::<Vec<_>>()});
            details["paid_edit"] = json!({"table":"receivables","field":"paid_date","column":4,"rows":lines.iter().map(|x|&x.2).collect::<Vec<_>>()});
        }
        if card.view.rules["payout"]["mode"] != "proportional" {
            return None;
        }
        result["details"] = details;
        result["extra"] = json!([{"label":"Доля стоимости KPI по выполнению",
            "value":format!("{:.0}%",score::fraction(performance["pct"].as_f64()?)*100.0),
            "members":considered.into_iter().filter(|(d,_)|*d==worst).map(|(_,label)|label).collect::<Vec<_>>(),
            "hint":"Стоимость пункта × процент выполнения, максимум 100%; штраф обнуляет этот пункт"},
            {"label":"Состояние на дату","value":card.asof}]);
        result["review_rows"] = Value::Array(review.rows);
    }
    if yes(&p["penalties_zero"]) {
        let f = fines(card, "receivables_overdue")?;
        let any = !f.rows.is_empty();
        let c = at_most(
            "Штрафы за нарушение финансовой дисциплины",
            f.known.then_some(f.rows.len()),
            0,
            "шт",
            if f.sourced { ONE } else { HAND },
        );
        result["components"].as_array_mut()?.push(c);
        result["uses_penalties"] = json!(true);
        result["penalties"] = f.block;
        result["penalties_source_known"] = json!(f.sourced);
        result["payout_pending"] = json!(!f.known || !known);
        result["penalty_zero"] =
            json!(any.then_some("Есть штраф за выбранный месяц: KPI 5 полностью обнулён."));
        let mut check = json!({"label":"Проверка штрафов","value":if any{"Есть штраф — выплата по пункту 0 ₽"}
            else if f.known{"Штрафов нет"}else{"Ожидает подтверждения руководителя"}});
        if f.known {
            check["members"] = json!(f
                .rows
                .iter()
                .map(|r| format!(
                    "Штраф от {} · {} · {}",
                    s(&r["dt"]),
                    reason(r),
                    rubles(&r["amount"])
                ))
                .collect::<Vec<_>>());
        }
        if !known {
            result["review_rows"] = json!([]);
            result["extra"] = json!([]);
        }
        result["extra"].as_array_mut()?.push(check);
        result["review_rows"].as_array_mut()?.extend(f.reviews);
    }
    Some(result)
}

pub(super) fn detail(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    match code {
        "receivables_pm" => historic_pm(card, p),
        "receivables_overdue" => current(card, p),
        "tender_receivables" => guarantees(card, p),
        _ => None,
    }
}

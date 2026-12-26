//! Orders, sales plan and conversion denominators use independent reviews.
use super::*;

fn label(kind: &str, row: &Value) -> String {
    let mut value = format!(
        "{kind} {} от {}",
        first_of(row, &["doc", "id"]),
        s(&row["dt"])
    );
    if yes(&row["client"]) {
        value += &format!(" · {}", s(&row["client"]));
    }
    value
}

fn eligible(card: &Card<'_, '_>, code: &str) -> Option<(Vec<Value>, Review, bool)> {
    let mut review = card.review(code, "order")?;
    let role = if code == "supply_funnel" {
        "supply"
    } else {
        "sales"
    };
    let mut candidates = Map::new();
    for row in card.rows("SELECT * FROM conversion_orders WHERE emp=? AND role=? AND dt>=? AND dt<=? ORDER BY dt,doc,id",
                          [card.login,role,card.first,card.last])? {
        let key=first_of(&row,&["order_key","id"]).to_owned();
        if !candidates.contains_key(&key) || row["status"]=="ТТК_ВЗакуп" {candidates.insert(key,row);}
    }
    let mut rows = Vec::new();
    let mut manual = false;
    for (key, row) in candidates {
        let doc = if yes(&row["doc"]) {
            s(&row["doc"])
        } else {
            &key
        };
        let name = if yes(&row["client"]) {
            s(&row["client"])
        } else {
            "—"
        };
        let status = if yes(&row["status"]) {
            s(&row["status"])
        } else {
            "без статуса"
        };
        let mut title = format!("Заказ {doc} от {} · {name} · {status}", s(&row["dt"]));
        if code == "gross_profit" {
            if let Some(value) = row["amount"].as_f64() {
                title += &format!(" · {} ₽", group_number(value, 2).replace(',', "."));
            }
        }
        manual |= review.saved.contains_key(&key) || review.removed.contains(&key);
        if review.apply(&key, title, Some(row["status"] == "ТТК_ВЗакуп")) == Some(true) {
            rows.push(row);
        }
    }
    Some((rows, review, manual))
}

fn revenue(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    if p["metric"] != "revenue" {
        return None;
    }
    let (orders, review, changed) = eligible(card, "gross_profit")?;
    let known = card.covered("conversion_orders")?;
    let plan = card.rows(
        "SELECT value FROM plans WHERE emp=? AND month=? AND metric='revenue'",
        [card.login, card.month],
    )?;
    let team = &card.view.rules["sales_team_plan"];
    let target = if let Some(row) = plan.first() {
        row["value"].clone()
    } else if yes(&p["team_plan"]) && !team.is_null() {
        let count = slice(&card.view.cfg["employees"])
            .iter()
            .filter(|e| {
                yes(&e["position"])
                    && e.get("visible").map(yes).unwrap_or(e["role"] != "manager")
                    && slice(&team["positions"]).contains(&e["position"])
            })
            .count();
        if count == 0 {
            Value::Null
        } else {
            json!((team["monthly_total"].as_f64()? / count as f64).round_ties_even() as i64)
        }
    } else {
        p["default_plan"].clone()
    };
    let name = if changed {
        "Сумма учтённых заказов клиента"
    } else {
        "Сумма заказов клиента в статусе «В закуп»"
    };
    let order_label = if changed {
        "Учтённые заказы клиента"
    } else {
        "Заказы клиента «В закуп»"
    };
    let (mut sum, mut unknown) = (score::Sum::default(), false);
    let mut members = vec![];
    let mut rows = vec![];
    for order in &orders {
        if let Some(n) = order["amount"].as_f64() {
            sum.add(n);
        } else {
            unknown = true;
        }
        members.push(json!(format!(
            "{} · {}",
            label("Заказ клиента", order),
            rubles(&order["amount"])
        )));
        rows.push(json!([
            order["doc"],
            order["client"],
            order["dt"],
            order["status"],
            order["amount"]
        ]));
    }
    let value = if known && !unknown {
        json!(format!("{:.2}", sum.value()).parse::<f64>().ok()?)
    } else {
        Value::Null
    };
    let mut component = at_least(name, value.clone(), target.clone(), "₽", ONE);
    if let Some(n) = target.as_f64() {
        component["pace"] = card.pace(n);
    }
    let mut first = json!({"label":order_label,"value":null});
    let mut second = json!({"label":"Сумма заказов","value":value,"fmt":"rub",
        "hint":"Поле «Сумма» заказа клиента в 1С; по дате заказа и его менеджеру"});
    if known {
        first = extra(order_label, members.clone());
    }
    if !value.is_null() {
        second["members"] = Value::Array(members);
    }
    Some(json!({"components":[component],"review_rows":review.rows,
        "plan":{"metric":"revenue","value":target,"is_default":plan.is_empty()},"extra":[first,second],
        "details":{"columns":["Заказ клиента","Клиент","Дата заказа","Статус","Сумма, ₽"],"rows":rows}}))
}

fn count(label: &str, members: Vec<Value>, known: bool) -> Value {
    if known {
        extra(label, members)
    } else {
        json!({"label":label,"value":null,"hint":"За период нет полной выгрузки"})
    }
}

fn conversion(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    let supply = code == "supply_funnel";
    let (orders, order_review, changed) = eligible(card, code)?;
    let mut review_rows = order_review.rows;
    let order_label = if changed {
        "Учтённые заказы клиента"
    } else {
        "Заказы клиента «В закуп»"
    };
    let mut known = card.covered("conversion_orders")?;
    let mut first = count(
        order_label,
        orders
            .iter()
            .map(|r| json!(label("Заказ клиента", r)))
            .collect(),
        known,
    );
    if known {
        first["hint"] = json!("По дате заказа; каждый заказ один раз");
    }
    let mut extras = vec![first];
    let mut details = vec![];
    for row in &orders {
        let mut title = "Числитель".to_owned();
        if yes(&row["request_docs"]) {
            title += &format!(": {}", s(&row["request_docs"]));
        }
        details.push(json!([
            row["doc"],
            "Заказ клиента",
            row["client"],
            row["dt"],
            row["status"],
            title
        ]));
    }
    let docs: &[(&str, &str, &str, &str)] = if supply {
        &[(
            "supply_funnel",
            "supply_request",
            "Заявка в ОС",
            "Все заявки в ОС",
        )]
    } else {
        &[
            ("kp", "kp", "КП", "КП за период"),
            ("tenders_1c", "tender", "Тендер", "Тендеры за период"),
        ]
    };
    let mut totals = true;
    let mut all = vec![];
    for &(table, kind, name, caption) in docs {
        let mut review = card.review(code, kind)?;
        let mut members = vec![];
        let coverage = card.covered(table)?;
        totals &= coverage;
        known &= coverage;
        for row in card.range(&format!(
            "SELECT * FROM {table} WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc"
        ))? {
            let client = if yes(&row["client"]) {
                s(&row["client"])
            } else {
                "—"
            };
            let note = format!(
                "{name} {} от {} · {client} · в знаменатель",
                first_of(&row, &["doc", "id"]),
                s(&row["dt"])
            );
            if review.apply(s(&row["id"]), note, Some(true)) != Some(true) {
                continue;
            }
            members.push(json!(label(name, &row)));
            details.push(json!([
                row["doc"],
                name,
                row["client"],
                row["dt"],
                first_of(&row, &["status", "stage"]),
                "Знаменатель"
            ]));
        }
        review_rows.extend(review.rows);
        all.extend_from_slice(&members);
        extras.push(count(caption, members, coverage));
    }
    let fact = if known {
        share(orders.len(), all.len())
    } else {
        Value::Null
    };
    let den = if supply {
        "все заявки в ОС"
    } else {
        "(КП + тендеры)"
    };
    if !supply {
        extras.push(count("Всего КП + тендеров", all, totals));
    }
    let mut target = p["target"].clone();
    let base = p.get("growth_vs_last_year").is_some();
    if base {
        let previous = card.rows(
            "SELECT value FROM baselines WHERE emp=? AND metric='conversion_last_year'",
            [card.login],
        )?;
        let note = if let Some(n) = previous
            .first()
            .and_then(|r| r["value"].as_f64())
            .filter(|n| *n != 0.0)
        {
            let growth = p["growth_vs_last_year"].as_f64()?;
            target = json!(n * (1.0 + growth));
            format!(
                "Базовый уровень прошлого года {:.1}% + {:.0}%",
                n * 100.0,
                growth * 100.0
            )
        } else {
            "Базовый уровень прошлого года не задан — используется целевая конверсия из регламента"
                .into()
        };
        extras.push(json!({"label":"Как задана цель","value":note}));
    }
    let c = at_least(
        format!("Конверсия: {} / {den}", order_label.to_lowercase()),
        fact,
        target,
        "%",
        ONE,
    );
    Some(
        json!({"components":[c],"review_rows":review_rows,"baseline":base,"extra":extras,
        "details":{"columns":["Документ","Вид","Клиент","Дата","Статус","Участие в расчёте"],"rows":details}}),
    )
}

fn tender_operations(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let mut review = card.review("tender_operations", "tenders")?;
    let mut details = vec![];
    for row in
        card.range("SELECT * FROM tenders_1c WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id")?
    {
        let id = s(&row["id"]);
        if review.removed.contains(id) {
            continue;
        }
        let label = [
            first_of(&row, &["doc", "id"]),
            s(&row["client"]),
            s(&row["title"]),
            s(&row["status"]),
        ]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" · ");
        if review.apply(id, label, Some(row["status"] != "Отклонён")) == Some(false) {
            details.push(json!([row["doc"], row["client"], row["dt"], row["title"]]));
        }
    }
    let c = at_most(
        "Тендеры в статусе «Отклонён»",
        details.len(),
        p["failures_max"].as_i64().unwrap_or(0),
        "шт",
        ONE,
    );
    Some(json!({"components":[c],"review_rows":review.rows,
        "details":{"columns":["Тендер","Клиент","Дата тендера","Лот"],"rows":details}}))
}

pub(super) fn detail(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    match code {
        "gross_profit" => revenue(card, p),
        "tender_operations" => tender_operations(card, p),
        "conversion_sales" | "conversion_tender" | "conversion_kp_tenders" | "supply_funnel" => {
            conversion(card, code, p)
        }
        _ => None,
    }
}

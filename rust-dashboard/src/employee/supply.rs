//! Source rows and editable fields for supplier orders.
use super::*;

fn sum(rows: &[Value]) -> f64 {
    let mut total = score::Sum::default();
    for row in rows {
        total.add(row["amount_novat"].as_f64().unwrap_or_default());
    }
    total.value()
}

fn grouped(rows: Vec<Value>, key: impl Fn(&Value) -> Option<String>) -> Map<String, Value> {
    let mut groups = Map::new();
    for row in rows {
        if let Some(k) = key(&row) {
            groups
                .entry(k)
                .or_insert_with(|| json!([]))
                .as_array_mut()
                .unwrap()
                .push(row);
        }
    }
    groups
}

fn docs(rows: &[Value]) -> String {
    rows.iter()
        .map(|r| first_of(r, &["doc", "id"]))
        .collect::<Vec<_>>()
        .join(", ")
}

fn delivery_key(row: &Value) -> String {
    if yes(&row["customer_order_key"]) {
        return identity(&row["customer_order_key"]);
    }
    if yes(&row["customer_order"]) && yes(&row["customer_order_date"]) {
        return format!(
            "number:{}:{}",
            s(&row["customer_order"]),
            prefix(s(&row["customer_order_date"]), 4)
        );
    }
    format!("supplier:{}", s(&row["id"]))
}

fn delivery(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let source = card.rows(
        "SELECT * FROM supplier_orders WHERE emp=? ORDER BY dt,doc,id",
        [card.login],
    )?;
    let groups = grouped(source, |r| Some(delivery_key(r)));
    let overrides: HashMap<_, _> = card
        .rows(
            "SELECT ref,value FROM manual_fields WHERE tbl='supplier_orders'
        AND field='customer_actual_date' AND ref LIKE 'delivery:%'",
            [],
        )?
        .into_iter()
        .map(|r| {
            (
                s(&r["ref"]).trim_start_matches("delivery:").to_owned(),
                r["value"].clone(),
            )
        })
        .collect();
    let mut review = card.review("on_time_delivery", "customer_order")?;
    let manual = manual_fields(card, "supplier_orders")?;
    let mut detail = Vec::new();
    let (mut good, mut late, mut waiting, mut entries, mut children) =
        (vec![], vec![], vec![], vec![], vec![]);
    let today = card.view.now.date();
    let asof = day(&card.ctx["asof"])?;
    for (key, values) in groups {
        if review.removed.contains(&key) {
            continue;
        }
        let orders = slice(&values);
        let Some(plan) = orders
            .iter()
            .filter_map(|row| day(&row["planned_date"]))
            .min()
        else {
            continue;
        };
        let planned = plan.to_string();
        if planned.as_str() < card.first || planned.as_str() > card.last {
            continue;
        }
        let original = orders
            .iter()
            .filter_map(|r| r["customer_actual_date"].as_str().filter(|d| !d.is_empty()))
            .max();
        let actual = overrides
            .get(&key)
            .cloned()
            .unwrap_or_else(|| json!(original));
        let fact = day(&actual);
        let pending = plan >= today && fact.is_none_or(|d| d > asof);
        let mut reasons = Vec::new();
        if let Some(date) = fact.filter(|d| *d <= asof) {
            if date > plan {
                reasons.push(format!("опоздание {} дн.", (date - plan).num_days()));
            }
        } else {
            reasons.push("не поставлено на дату расчёта".into());
        }
        if fact.is_some() && !orders.iter().all(|o| yes(&o["complete"])) {
            reasons.push("недопоставка".into());
        }
        let defects: Vec<_> = orders.iter().filter(|o| yes(&o["defect"])).collect();
        for row in &defects {
            let name = first_of(row, &["doc", "id"]);
            match day(&row["defect_fixed_date"]) {
                Some(fixed) if fixed <= asof => {
                    if fixed > plan {
                        reasons.push(format!(
                            "{name}: брак исправлен с опозданием {} дн.",
                            (fixed - plan).num_days()
                        ));
                    }
                }
                _ => reasons.push(format!("{name}: брак не исправлен на дату расчёта")),
            }
        }
        let doc = orders.first()?["customer_order"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or("Без заказа клиента");
        match review.apply(&key, doc, (!pending).then_some(reasons.is_empty())) {
            None => waiting.push(json!(doc)),
            Some(true) => good.push(json!(doc)),
            Some(false) => {
                let reason = review.result(&key, &reasons.join(", "));
                late.push(json!(format!("{doc} · {reason}")));
                detail.push(json!([
                    doc,
                    docs(orders),
                    planned,
                    fact.map_or_else(|| "—".into(), |d| d.to_string()),
                    reason
                ]));
            }
        }
        let delta = fact
            .or_else(|| (plan < today).then_some(today))
            .map(|d| (plan - d).num_days());
        let fixed = if defects.iter().all(|row| yes(&row["defect_fixed_date"])) {
            defects
                .iter()
                .filter_map(|row| row["defect_fixed_date"].as_str())
                .max()
        } else {
            None
        };
        let mut group_rows = vec![];
        for order in orders {
            let id = s(&order["id"]);
            let keys = ["planned_date", "defect", "defect_fixed_date"];
            let mut fields = pick(order, &keys);
            fields["customer_actual_date"] = actual.clone();
            fields["delivery_delta"] = json!(delta);
            group_rows.push(
                json!({"ref":id,"cells":[order["doc"],order["supplier"],order["amount_novat"]],
                "values":fields,"manual":manual_keys(&manual,id,&keys)}),
            );
        }
        children.extend_from_slice(&group_rows);
        entries.push(json!({"ref":key,"edit_ref":group_rows.first()?["ref"],
            "source_values":{"customer_actual_date":original},"manual":if overrides.contains_key(&key){json!(["customer_actual_date"])}else{json!([])},
            "cells":[doc,format!("Заказов поставщикам: {}",group_rows.len()),sum(orders)],
            "values":{"planned_date":planned,"customer_actual_date":actual,"delivery_delta":delta,
                "defect":!defects.is_empty(),"defect_fixed_date":fixed},"rows":group_rows}));
    }
    let mut c = at_most(
        "Доля просроченных поставок",
        share(detail.len(), review.rows.len()),
        p["late_share_max"].clone(),
        "%",
        INPUT,
    );
    c["pct"] = json!(score::ratio("on_time_delivery", &c));
    Some(json!({"components":[c],"review_rows":review.rows,
        "extra":[extra("Заказов клиента с плановой датой в месяце",review.labels()),
                 extra("Вовремя и в полном объёме",good),extra("Просрочено или с нарушениями",late),
                 extra("Ожидают поставки в пределах срока",waiting)],
        "details":{"columns":["Заказ клиента","Заказы поставщикам","Плановая дата поставки","Фактическая дата поставки","Нарушение"],"rows":detail},
        "entry":{"table":"supplier_orders","columns":["Заказ клиента","Заказы поставщикам","Сумма без НДС, ₽"],
            "fields":[{"key":"planned_date","type":"date","title":"Плановая дата поставки","readonly":true},
                {"key":"customer_actual_date","type":"date","title":"Фактическая дата поставки","parent_edit":true},
                {"key":"delivery_delta","type":"delivery_delta","title":"Просрочка, дн.","readonly":true},
                {"key":"defect","type":"bool","title":"Брак"},
                {"key":"defect_fixed_date","type":"date","title":"Дата исправления брака","visible_if":"defect"}],
            "groups":entries,"rows":children}}))
}

fn supplier_entry(
    card: &Card<'_, '_>,
    review: &Review,
    minimum: f64,
    eligible: Option<&HashSet<String>>,
) -> Option<Value> {
    let manual = manual_fields(card, "supplier_orders")?;
    let fields = if eligible.is_some() {
        json!([{"key":"lot","type":"text","title":"Лот"}])
    } else {
        json!([{"key":"deferred_share","type":"pct","title":"Отсрочка, % суммы"},
               {"key":"deferral_days","type":"int","title":"Отсрочка, дней"}])
    };
    let keys: Vec<_> = slice(&fields).iter().map(|r| s(&r["key"])).collect();
    let mut rows = Vec::new();
    let mut candidates = Vec::new();
    for row in
        card.range("SELECT * FROM supplier_orders WHERE emp=? AND dt BETWEEN ? AND ? ORDER BY dt")?
    {
        let id = s(&row["id"]);
        if eligible.is_none()
            && (row["amount_novat"].as_f64().is_none_or(|n| n < minimum)
                || review.removed.contains(id))
        {
            continue;
        }
        if eligible
            .is_some_and(|ids| ids.contains(id) && review.removed.contains(&purchase_key(&row)))
        {
            continue;
        }
        let entry = json!({"ref":id,"cells":[row["doc"],row["dt"],row["supplier"],row["amount_novat"]],
            "values":pick(&row,&keys),"manual":manual_keys(&manual,id,&keys)});
        if eligible.is_some_and(|ids| !ids.contains(id)) {
            candidates.push(entry);
        } else {
            rows.push(entry);
        }
    }
    let mut out = json!({"table":"supplier_orders","columns":["Заказ","Дата","Поставщик","Сумма без НДС, ₽"],"fields":fields,"rows":rows});
    if eligible.is_some() {
        out["lot_threshold"] = json!(minimum);
        out["lot_candidates"] = Value::Array(candidates);
    }
    Some(out)
}

fn deferred(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let mut review = card.review("deferred_payment", "supplier_order")?;
    let threshold = p["threshold"].as_f64()?;
    let mut details = vec![];
    let (mut good, mut pending, mut splits) = (vec![], vec![], vec![]);
    let (mut total, mut credit) = (score::Sum::default(), score::Sum::default());
    let mut smaller = vec![];
    for row in card.range("SELECT * FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=?")? {
        let id = s(&row["id"]);
        let Some(amount) = row["amount_novat"].as_f64() else {
            continue;
        };
        if amount < threshold {
            smaller.push(row);
            continue;
        }
        if review.removed.contains(id) {
            continue;
        }
        let accepted = row["deferred_share"]
            .as_f64()
            .zip(row["deferral_days"].as_f64())
            .map(|(fraction, days)| {
                fraction >= p["deferred_share_min"].as_f64().unwrap_or_default() - score::EPS
                    && days >= p["deferral_days_min"].as_f64().unwrap_or_default()
            });
        let label = json!(first_of(&row, &["doc", "id"]));
        total.add(amount);
        let status = match review.apply(id, s(&row["doc"]), accepted) {
            Some(true) => {
                credit.add(amount);
                good.push(label);
                "да"
            }
            Some(false) => "нет",
            None => {
                pending.push(label);
                "ждёт ввода"
            }
        };
        details.push(json!([
            row["doc"],
            row["supplier"],
            amount,
            row["deferred_share"],
            row["deferral_days"],
            review.result(id, status)
        ]));
    }
    for (_, group) in grouped(smaller, |row| {
        if yes(&row["lot"]) {
            Some(format!("lot:{}", s(&row["lot"])))
        } else if yes(&row["customer_order"]) {
            Some(json!([row["customer_order"], row["supplier"]]).to_string())
        } else {
            None
        }
    }) {
        let values = slice(&group);
        let subtotal = sum(values);
        if values.len() < 2 || subtotal < threshold {
            continue;
        }
        let docs = docs(values);
        splits.push(json!(docs));
        details.push(json!([
            docs,
            values[0]["supplier"],
            subtotal,
            null,
            null,
            "возможное дробление"
        ]));
    }
    let fact = if !pending.is_empty() {
        Value::Null
    } else if p["basis"] == "amount" {
        json!((total.value() != 0.0).then(|| credit.value() / total.value()))
    } else {
        share(good.len(), review.rows.len())
    };
    let c = at_least(
        "Доля заказов с отсрочкой",
        fact,
        p["target"].clone(),
        "%",
        INPUT,
    );
    let mut groups = extra("Возможное дробление заказов", splits);
    groups["hint"] = json!(
        "мелкие заказы одного лота или заказа клиента у одного поставщика в сумме выше порога"
    );
    let title = format!("Заказов от {} ₽ без НДС", group_number(threshold, 0));
    Some(json!({"components":[c],"review_rows":review.rows,
        "entry":supplier_entry(card,&review,threshold,None)?,
        "extra":[extra(&title,review.labels()),extra("С отсрочкой ≥ 30% суммы на ≥ 14 дней",good),
                 groups,extra("Ждут ввода условий отсрочки",pending)],
        "details":{"columns":["Заказ","Поставщик","Сумма без НДС, ₽","Доля отсрочки","Дней отсрочки","Засчитан"],
                   "rows":details,"pct_cols":[3]}}))
}

fn purchase_key(row: &Value) -> String {
    let lot = s(&row["lot"]).trim();
    if lot.is_empty() {
        format!("order:{}", s(&row["id"]))
    } else {
        format!("lot:{}", lot.to_lowercase())
    }
}

fn competition(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let threshold = p["threshold"].as_f64()?;
    let minimum = p["supplier_min"].as_i64()?;
    let mut review = card.review("competitive_purchases", "purchase")?;
    let orders = card
        .range("SELECT * FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc")?;
    let mut eligible = HashSet::new();
    let (mut groups, mut good, mut details) = (vec![], vec![], vec![]);
    let (mut total, mut pending) = (0usize, false);
    for (key, values) in grouped(orders, |r| Some(purchase_key(r))) {
        let rows = slice(&values);
        let amount = sum(rows);
        if amount < threshold {
            continue;
        }
        eligible.extend(rows.iter().map(|r| identity(&r["id"])));
        if review.removed.contains(&key) {
            continue;
        }
        let docs = docs(rows);
        let lot = s(&rows[0]["lot"]).trim();
        let title = if lot.is_empty() { &docs } else { lot };
        let mut suppliers = vec![];
        for row in rows {
            let name = if yes(&row["supplier"]) {
                s(&row["supplier"])
            } else {
                "—"
            };
            if !suppliers.contains(&name) {
                suppliers.push(name);
            }
        }
        let count = rows.iter().filter_map(|r| r["kp_count"].as_i64()).max();
        let contains = |key: &str| rows.iter().any(|r| yes(&r[key]));
        let result = if contains("single_source") {
            "исключена: монополия подтверждена письмом".to_owned()
        } else if contains("emergency") {
            "исключена: аварийная закупка".to_owned()
        } else {
            total += 1;
            let competitive = count.is_some_and(|n| n >= minimum);
            let auto = count.map(|_| competitive || contains("justified"));
            let note = match review.apply(&key, title, auto) {
                None => {
                    pending = true;
                    "нет данных о поставщиках в заявке"
                }
                Some(true) => {
                    good.push(json!(docs));
                    if competitive {
                        "да — не менее 3 поставщиков"
                    } else {
                        "да — утверждённое обоснование"
                    }
                }
                Some(false) => "нет: меньше 3 поставщиков и нет утверждённого обоснования",
            };
            review.result(&key, note)
        };
        groups.push(json!(format!("{docs} · {result}")));
        details.push(json!([title, suppliers.join(", "), amount, count, result]));
    }
    let fact = if pending {
        Value::Null
    } else {
        share(good.len(), total)
    };
    let source = if fact.is_null() { ONE } else { INPUT };
    let c = at_least(
        "Доля конкурентных или обоснованных закупок",
        fact,
        p["target"].clone(),
        "%",
        source,
    );
    let title = format!("Закупок от {} ₽ без НДС", group_number(threshold, 0));
    Some(json!({"components":[c],"review_rows":review.rows,
        "entry":supplier_entry(card,&review,threshold,Some(&eligible))?,
        "extra":[extra(&title,groups),extra("Не менее 3 поставщиков или есть обоснование",good)],
        "details":{"columns":["Лот / заказы","Поставщики по заказам","Сумма без НДС, ₽","Поставщиков в заявке отдела снабжения","Итог"],
                   "rows":details}}))
}

pub(super) fn detail(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    match code {
        "on_time_delivery" => delivery(card, p),
        "deferred_payment" => deferred(card, p),
        "competitive_purchases" => competition(card, p),
        _ => None,
    }
}

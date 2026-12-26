//! Manual KPI corrections are confined to the marked local snapshot.
use super::{s, yes};
use chrono::Datelike;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use ttk_dashboard::access::parse_date;
use ttk_dashboard::{Reply, View};

#[derive(Debug)]
enum Failure {
    Input(String),
    Sql,
    Legacy,
}
impl From<rusqlite::Error> for Failure {
    fn from(_: rusqlite::Error) -> Self {
        Self::Sql
    }
}
type Check<T> = Result<T, Failure>;
fn invalid(x: &str) -> Failure {
    Failure::Input(x.to_owned())
}
fn not_saved(x: &str) -> Failure {
    invalid(&format!("Не сохранено: {x}"))
}

fn value(v: &Value) -> String {
    match v {
        Value::String(x) => x.clone(),
        Value::Null => String::new(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        _ => v.to_string(),
    }
}
fn comment(v: &Value) -> String {
    if yes(v) {
        value(v).chars().take(500).collect()
    } else {
        String::new()
    }
}
fn month(x: &Value) -> Check<&str> {
    let m = s(x);
    if m.len() != 7
        || !m.is_ascii()
        || m.as_bytes()[4] != b'-'
        || !m[..4]
            .bytes()
            .chain(m[5..].bytes())
            .all(|c| c.is_ascii_digit())
        || !(1..=12).contains(&m[5..].parse().unwrap_or(0u8))
    {
        return Err(invalid("Месяц указывается в формате ГГГГ-ММ"));
    }
    Ok(m)
}
fn number(x: &Value, max: Option<f64>) -> Check<f64> {
    let num = x
        .as_f64()
        .or_else(|| x.as_str().and_then(|v| v.trim().parse::<f64>().ok()))
        .or_else(|| x.as_bool().map(|b| if b { 1. } else { 0. }))
        .ok_or_else(|| invalid("Значение должно быть числом"))?;
    if !num.is_finite() || num < 0. || max.is_some_and(|m| num > m) {
        return Err(invalid(&match max {
            Some(m) => format!("Значение должно быть от 0 до {m}"),
            None => "Значение должно быть от 0".into(),
        }));
    }
    Ok(num)
}
fn employee<'a>(cfg: &'a Value, login: &Value) -> Check<&'a Value> {
    cfg["employees"]
        .as_array()
        .into_iter()
        .flatten()
        .find(|row| &row["login"] == login && yes(&row["position"]))
        .ok_or_else(|| invalid("Сотрудник не найден"))
}

pub fn respond(v: &View<'_>, token: &str) -> Option<Reply> {
    if v.method != "POST"
        || !matches!(
            v.path,
            "/api/kpi-exclusion"
                | "/api/kpi-decision"
                | "/api/plan"
                | "/api/baseline"
                | "/api/score"
                | "/api/month-score"
                | "/api/hr-input"
                | "/api/penalty"
                | "/api/manual"
                | "/api/client-approval"
                | "/api/lead-approval"
                | "/api/logistics-budget-inclusion"
                | "/api/tender-followup-moves"
                | "/api/logistics-cargo-assessment"
        )
    {
        return None;
    }
    if v.me["role"] != "manager" {
        return Some(Ok((
            403,
            json!({"error":"Изменять данные может только руководитель"}),
        )));
    }
    if v.cfg["test_snapshot"] != 1 || !v.db.is_autocommit() {
        return None;
    }
    let tx = match v.db.unchecked_transaction() {
        Ok(tx) => tx,
        Err(_) => return Some(Err("Не удалось открыть транзакцию".into())),
    };
    if !matches!(ttk_dashboard::access::session_user(&tx,v.cfg,token,v.now),Ok(Some(user)) if &user==v.me)
        || !matches!(crate::revision(&tx), Ok((_,staff)) if Some(staff) == v.cfg["staff_rev"].as_i64())
    {
        return Some(Ok((
            403,
            json!({"error":"Доступ изменился. Обновите страницу."}),
        )));
    }
    let answer = match update(v, &tx) {
        Ok(()) => tx
            .commit()
            .map(|()| (200, json!({"ok":true})))
            .map_err(|_| "Не удалось сохранить данные".into()),
        Err(Failure::Input(msg)) => Ok((400, json!({"error":msg}))),
        Err(Failure::Sql) => Err("Ошибка сохранения".into()),
        Err(Failure::Legacy) => return None, // transaction rolled back before delegation
    };
    Some(answer)
}

fn update(v: &View<'_>, db: &Connection) -> Check<()> {
    let b = v.body;
    let author = s(&v.me["login"]);
    let metric = |default: &'static str| b.get("metric").map(s).unwrap_or(default);
    match v.path {
        "/api/hr-input" => {
            return Err(invalid(
                "Ручная оценка KPI HR отключена. Обновите страницу.",
            ))
        }
        "/api/tender-followup-moves" => {
            let identity = value(&b["id"]);
            let moves: Option<i64> = db
                .query_row(
                    "SELECT moves FROM crm_followups WHERE id=? AND present=1",
                    [&identity],
                    |r| r.get(0),
                )
                .optional()?;
            let moves = moves.ok_or_else(|| invalid("Дело не найдено в загруженных данных"))?;
            let override_value =
                if b["value"].is_null() {
                    None
                } else {
                    let raw = value(&b["value"]);
                    let txt = raw.trim();
                    if txt.is_empty() || !txt.bytes().all(|x| x.is_ascii_digit()) {
                        return Err(invalid(
                            "Количество переносов должно быть целым числом от нуля",
                        ));
                    }
                    Some(txt.parse::<i64>().map_err(|_| {
                        invalid("Количество переносов превышает допустимое значение")
                    })?)
                };
            let stamp = v.now.format("%Y-%m-%dT%H:%M:%S%.6f").to_string();
            db.execute("UPDATE crm_followups SET override_moves=?,override_baseline=?,author=?,manual_updated=? WHERE id=?",
                params![override_value,override_value.map(|_|moves),author,stamp,identity])?;
            return Ok(());
        }
        "/api/manual" => return manual(v, db, author),
        "/api/plan" if !matches!(metric("gross_profit"), "revenue" | "gross_profit") => {
            return Err(invalid("Неизвестный показатель плана"))
        }
        "/api/baseline" if metric("conversion_last_year") != "conversion_last_year" => {
            return Err(invalid("Неизвестный показатель"))
        }
        "/api/score" => {
            let score = if b["score"].is_null() {
                None
            } else {
                Some(number(&b["score"], Some(100.))?)
            };
            let criterion = s(&b["criterion"]);
            if v.cfg["criteria_titles"].get(criterion).is_none()
                || criterion.starts_with("marketing_")
            {
                return Err(invalid("Неизвестный критерий оценки"));
            }
            let emp = employee(v.cfg, &b["emp"])?;
            let week = s(&b["week"]);
            let date = parse_date(week)
                .ok_or_else(|| invalid("Неделя указывается датой понедельника ГГГГ-ММ-ДД"))?;
            if date.weekday() != chrono::Weekday::Mon {
                return Err(invalid("Неделя указывается датой понедельника"));
            }
            let login = s(&emp["login"]);
            if let Some(value) = score {
                db.execute(
                    "INSERT OR REPLACE INTO manual_scores VALUES(?,?,?,?,?,?,datetime('now'))",
                    params![
                        login,
                        week,
                        criterion,
                        value,
                        comment(&b["comment"]),
                        author
                    ],
                )?;
            } else {
                db.execute(
                    "DELETE FROM manual_scores WHERE emp=? AND week=? AND criterion=?",
                    [login, week, criterion],
                )?;
            }
            return Ok(());
        }
        _ => {}
    }
    let user = employee(v.cfg, &b["emp"])?;
    let login = s(&user["login"]);
    let role = s(&user["position"]);
    if v.path == "/api/baseline" {
        db.execute(
            "INSERT OR REPLACE INTO baselines VALUES(?,?,?)",
            params![
                login,
                "conversion_last_year",
                number(&b["value"], Some(1.0))?
            ],
        )?;
        return Ok(());
    }
    let period = month(&b["month"])?;
    let reference = value(&b["ref"]);
    match v.path {
        "/api/kpi-exclusion" | "/api/kpi-decision" => return review(v, user, period),
        "/api/plan" => {
            db.execute(
                "INSERT OR REPLACE INTO plans VALUES(?,?,?,?)",
                params![
                    login,
                    period,
                    metric("gross_profit"),
                    number(&b["value"], None)?
                ],
            )?;
        }
        "/api/month-score" | "/api/logistics-cargo-assessment" => {
            let criterion = if v.path == "/api/logistics-cargo-assessment" {
                if role != "logistics" {
                    return Err(invalid("Оценка KPI 4 доступна для логиста"));
                }
                cargo(db, login, period, author, b)?;
                "cargo_safety"
            } else {
                s(&b["criterion"])
            };
            if role == "marketing" && matches!(criterion, "marketing_crm" | "marketing_materials") {
                let card = super::kpi_sql::for_review(v, user, period).ok_or(Failure::Legacy)?;
                if b.get("score").is_none()
                    || !card["items"].as_array().is_some_and(|items| {
                        items.iter().any(|it| {
                            it["manual"]["criteria"]
                                .as_array()
                                .is_some_and(|list| list.iter().any(|c| c == criterion))
                        })
                    })
                {
                    return Err(invalid("Нет доступной оценки маркетолога за этот месяц"));
                }
            } else if !matches!(
                (role, criterion),
                ("supply", "docs") | ("logistics", "cargo_safety")
            ) {
                return Err(invalid("Этот критерий недоступен для должности сотрудника"));
            }
            if b["score"].is_null() {
                db.execute(
                    "DELETE FROM monthly_scores WHERE emp=? AND month=? AND criterion=?",
                    [login, period, criterion],
                )?;
            } else {
                if b["score"].is_boolean() {
                    return Err(invalid("Оценка должна быть числом от 0 до 100"));
                }
                let score = number(&b["score"], Some(100.))
                    .map_err(|_| invalid("Оценка должна быть от 0 до 100"))?;
                db.execute(
                    "INSERT OR REPLACE INTO monthly_scores VALUES(?,?,?,?,?,?,datetime('now'))",
                    params![
                        login,
                        period,
                        criterion,
                        score,
                        comment(&b["comment"]),
                        author
                    ],
                )?;
            }
        }
        "/api/penalty" => match s(&b["action"]) {
            "add" => {
                let date =
                    manual_value("date", &b["dt"])?.ok_or_else(|| not_saved("укажите дату"))?;
                let amount = if !yes(&b["amount"]) {
                    0.
                } else {
                    value(&b["amount"])
                        .replace(',', ".")
                        .replace(' ', "")
                        .parse::<f64>()
                        .map_err(|_| not_saved("неверная сумма"))?
                };
                if !amount.is_finite() || amount < 0. {
                    return Err(not_saved("сумма не может быть отрицательной"));
                }
                db.execute("INSERT INTO manual_penalties(emp,dt,amount,reason,author,updated) VALUES(?,?,?,?,?,datetime('now'))",
                    params![login,date,amount,value(&b["reason"]).trim().chars().take(300).collect::<String>(),author])?;
            }
            "delete" => {
                let pid = value(&b["id"]).parse::<i64>().unwrap_or_default();
                if db.execute(
                    "DELETE FROM manual_penalties WHERE id=? AND emp=?",
                    params![pid, login],
                )? == 0
                {
                    return Err(not_saved("штраф не найден, обновите страницу"));
                }
            }
            "check" => {
                if yes(&b["checked"]) {
                    db.execute(
                        "INSERT OR REPLACE INTO penalty_checks VALUES(?,?,?,datetime('now'))",
                        [login, period, author],
                    )?;
                } else {
                    db.execute(
                        "DELETE FROM penalty_checks WHERE emp=? AND month=?",
                        [login, period],
                    )?;
                }
            }
            _ => return Err(not_saved("неизвестное действие")),
        },
        "/api/logistics-budget-inclusion" => {
            if role != "logistics" {
                return Err(invalid("Учёт заказов доступен для KPI 2 логиста"));
            }
            let val = b["value"]
                .as_i64()
                .filter(|x| matches!(x, 0 | 1))
                .ok_or_else(|| invalid("Учёт заказа должен быть «Да» или «Нет»"))?;
            if !db.query_row("SELECT EXISTS(SELECT 1 FROM logistics_deliveries WHERE emp=? AND substr(dt,1,7)=? AND order_key=? AND order_status='ТТК_ВЗакуп')",
               [login,period,&reference],|r|r.get::<_,bool>(0))?{return Err(invalid("Заказ не найден в KPI 2 выбранного сотрудника за месяц"))}
            db.execute("INSERT OR REPLACE INTO logistics_budget_inclusions VALUES(?,?,?,?,?,datetime('now'))",params![login,period,reference,val,author])?;
        }
        "/api/client-approval" | "/api/lead-approval" => {
            let client = v.path == "/api/client-approval";
            if client && role != "tender_lead" {
                return Err(invalid(
                    "Согласование активных клиентов доступно для ведущего тендерного специалиста",
                ));
            }
            if !client
                && !v.rules["positions"][role]["items"]
                    .as_array()
                    .is_some_and(|items| {
                        items.iter().any(|it| {
                            it["code"] == "qualified_leads"
                                && it["enabled"] != false
                                && (!yes(&it["from"]) || period >= s(&it["from"]))
                                && (!yes(&it["until"]) || period <= s(&it["until"]))
                        })
                    })
            {
                return Err(invalid(
                    "Согласование доступно для KPI качества квалифицированных лидов",
                ));
            }
            if !b["value"].is_null() && !matches!(b["value"].as_i64(), Some(0 | 1)) {
                return Err(invalid("Согласование должно быть «Да», «Нет» или пустым"));
            }
            let table = if client {
                if db.query_row("SELECT 1 FROM clients WHERE emp=? AND id=? UNION ALL SELECT 1 FROM clients_monthly WHERE emp=? AND id=? AND month=? LIMIT 1",
                    [login,&reference,login,&reference,period], |_|Ok(())).optional()?.is_none(){return Err(invalid("Клиент не найден у выбранного сотрудника"))}
                "client_approvals"
            } else {
                if db
                    .query_row(
                        "SELECT 1 FROM leads WHERE emp=? AND id=?",
                        [login, &reference],
                        |_| Ok(()),
                    )
                    .optional()?
                    .is_none()
                {
                    return Err(invalid("Лид не найден у выбранного сотрудника"));
                }
                "lead_approvals"
            };
            if let Some(val) = b["value"].as_i64() {
                db.execute(
                    &format!("INSERT OR REPLACE INTO {table} VALUES(?,?,?,?,?,datetime('now'))"),
                    params![login, period, reference, val, author],
                )?;
            } else {
                db.execute(
                    &format!("DELETE FROM {table} WHERE emp=? AND month=? AND ref=?"),
                    [login, period, &reference],
                )?;
            }
        }
        _ => return Err(Failure::Legacy),
    }
    Ok(())
}

fn review(v: &View<'_>, emp: &Value, month: &str) -> Check<()> {
    let b = v.body;
    let author = s(&v.me["login"]);
    let login = s(&emp["login"]);
    let (code, kind, key) = (s(&b["code"]), s(&b["kind"]), s(&b["ref"]));
    if [code, kind, key].contains(&"") || b.get("value").is_none() {
        return Err(invalid("Не указана запись KPI или решение"));
    }
    if v.rules["positions"].get(s(&emp["position"])).is_none() {
        return Err(invalid("Сотруднику не назначен KPI"));
    }
    let db = v.db;
    let saved=db.query_row("SELECT updated FROM kpi_exclusions WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?",
        [login,month,code,kind,key],|r|r.get::<_,String>(0)).optional()?;
    let exclusion = v.path == "/api/kpi-exclusion";
    let kinds: &[&str] = if super::reviews::paired(code, kind) {
        &["payment_on_time", "sale_due"]
    } else {
        std::slice::from_ref(&kind)
    };
    if let Some(revision) = saved {
        if exclusion && b["value"] == false {
            if b.get("revision").is_some_and(|x| x != &revision) {
                return Err(invalid(
                    "Список изменился. Откройте удалённые записи заново.",
                ));
            }
            for k in kinds {
                db.execute("DELETE FROM kpi_exclusions WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?",[login,month,code,*k,key])?;
            }
            return Ok(());
        }
        return Err(invalid("Запись удалена из KPI. Сначала восстановите её."));
    }
    if b.get("revision").is_some() {
        return Err(invalid("Эта запись уже восстановлена. Обновите список."));
    }
    let card = super::kpi_sql::for_review(v, emp, month).ok_or(Failure::Legacy)?;
    let row = card["items"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|x| x["code"] == code)
        .flat_map(|it| it["review_rows"].as_array().into_iter().flatten())
        .find(|r| r["kind"] == kind && value(&r["ref"]) == key)
        .ok_or_else(|| invalid("Запись не входит в этот KPI сотрудника за выбранный месяц"))?;
    if exclusion {
        let remove = b["value"]
            .as_bool()
            .ok_or_else(|| invalid("Не указано действие с записью"))?;
        if remove {
            let label = (!super::reviews::hr(kind))
                .then(|| s(&row["label"]).chars().take(512).collect::<String>());
            let stamp = chrono::DateTime::<chrono::Utc>::from(std::time::SystemTime::now())
                .to_rfc3339_opts(chrono::SecondsFormat::Micros, false);
            for k in kinds {
                db.execute("INSERT OR IGNORE INTO kpi_exclusions(emp,month,code,kind,ref,author,updated,label)
                    VALUES(?,?,?,?,?,?,?,?)",params![login,month,code,*k,key,author,stamp,label])?;
            }
        }
        return Ok(());
    }
    if code == "hr_productivity" && b["value"] == 1 && !yes(&row["dated"]) {
        return Err(invalid(
            "Сначала укажите и сохраните дату прохождения адаптации.",
        ));
    }
    if !b["value"].is_null() && !matches!(b["value"].as_i64(), Some(0 | 1)) {
        return Err(invalid("Выберите Авто, Да или Нет"));
    }
    if matches!(
        (code, kind),
        ("base_development", "clients") | ("qualified_leads", "leads")
    ) {
        let path = if kind == "clients" {
            "/api/client-approval"
        } else {
            "/api/lead-approval"
        };
        return update(&View { path, ..*v }, db);
    }
    if let Some(val) = b["value"].as_i64() {
        db.execute(
            "INSERT OR REPLACE INTO kpi_decisions VALUES(?,?,?,?,?,?,?,datetime('now'))",
            params![login, month, code, kind, key, val, author],
        )?;
    } else {
        db.execute(
            "DELETE FROM kpi_decisions WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?",
            [login, month, code, kind, key],
        )?;
    }
    Ok(())
}

fn manual_value(kind: &str, raw: &Value) -> Check<Option<String>> {
    let string = value(raw);
    let input = string.trim();
    if input.is_empty() {
        return Ok(None);
    }
    Ok(Some(match kind {
        "date" => {
            let date = parse_date(input)
                .filter(|d| d.year() >= 1900)
                .ok_or_else(|| not_saved("неверная дата: укажите полный год (не ранее 1900)"))?;
            date.to_string()
        }
        "bool" => match input.to_lowercase().as_str() {
            "1" | "true" => "1".into(),
            "0" | "false" => "0".into(),
            _ => return Err(not_saved("ожидается да/нет")),
        },
        "pct" => {
            let percent = input
                .replace(',', ".")
                .parse::<f64>()
                .map_err(|_| Failure::Legacy)?;
            if !(0.0..=100.0).contains(&percent) {
                return Err(not_saved("доля от 0 до 100%"));
            }
            let decimal = percent / 100.;
            if decimal != 0.0 && decimal < 0.0001 {
                return Err(Failure::Legacy);
            }
            format!("{decimal:?}")
        }
        "int" => {
            let x = input
                .replace(',', ".")
                .parse::<f64>()
                .map_err(|_| Failure::Legacy)?;
            if !x.is_finite() || x.abs() >= i64::MAX as f64 {
                return Err(Failure::Legacy);
            }
            if (x as i64) < 0 {
                return Err(not_saved("ожидается число не меньше 0"));
            }
            (x as i64).to_string()
        }
        _ => input.chars().take(100).collect(),
    }))
}

fn manual(v: &View<'_>, db: &Connection, author: &str) -> Check<()> {
    let b = v.body;
    let (tbl, field) = (s(&b["table"]), s(&b["field"]));
    // Both SQL identifiers below come exclusively from this closed mapping.
    let kind = match (tbl, field) {
        ("sales" | "receivables", "due_date" | "paid_date") => "date",
        ("supplier_orders", "planned_date") => {
            return Err(not_saved(
                "Плановая дата берётся из конечной даты поставки заказа клиента в 1С",
            ))
        }
        ("supplier_orders", "customer_actual_date" | "defect_fixed_date") => "date",
        (
            "supplier_orders",
            "defect" | "mis_sort" | "relevant" | "evidence" | "single_source" | "emergency"
            | "justified" | "affiliated",
        ) => "bool",
        ("supplier_orders", "deferral_days" | "kp_count") => "int",
        ("supplier_orders", "deferred_share") => "pct",
        ("supplier_orders", "lot") => "text",
        _ => return Err(not_saved("Это поле нельзя вводить вручную")),
    };
    let mut reference = value(&b["ref"]);
    let query = format!("SELECT emp FROM {tbl} WHERE id=?");
    let emp = db
        .query_row(&query, [&reference], |r| r.get::<_, Option<String>>(0))
        .optional()?
        .ok_or_else(|| not_saved("Запись не найдена, обновите страницу"))?;
    employee(v.cfg, &emp.into()).map_err(|_| not_saved("Сотрудник не найден"))?;
    let input = if tbl == "receivables" && field == "paid_date" && s(&b["value"]).trim() == "unpaid"
    {
        Some("unpaid".to_owned())
    } else {
        manual_value(kind, &b["value"])?
    };
    if field == "customer_actual_date" {
        reference=db.query_row("SELECT 'delivery:'||CASE WHEN coalesce(customer_order_key,'')<>'' THEN customer_order_key
            WHEN coalesce(customer_order,'')<>'' AND coalesce(customer_order_date,'')<>'' THEN 'number:'||customer_order||':'||substr(customer_order_date,1,4)
            ELSE 'supplier:'||id END FROM supplier_orders WHERE id=?",[reference],|r|r.get(0))?;
    }
    if let Some(val) = &input {
        db.execute(
            "INSERT OR REPLACE INTO manual_fields VALUES(?,?,?,?,?,datetime('now'))",
            [tbl, &reference, field, val, author],
        )?;
    } else {
        db.execute(
            "DELETE FROM manual_fields WHERE tbl=? AND ref=? AND field=?",
            [tbl, &reference, field],
        )?;
    }
    if tbl != "receivables" && field != "customer_actual_date" {
        db.execute(
            &format!("UPDATE {tbl} SET {field}=? WHERE id=?"),
            params![input, reference],
        )?;
    }
    Ok(())
}

fn decimal_money(x: &Value) -> Check<Option<f64>> {
    if x.is_null() {
        return Ok(None);
    }
    let raw = value(x);
    let raw = raw.trim();
    if raw.contains(['e', 'E']) {
        return Err(Failure::Legacy);
    }
    let msg = || invalid("Укажите неотрицательную сумму в рублях");
    let num = raw.parse::<f64>().map_err(|_| msg())?;
    if num < 0. || !num.is_finite() {
        return Err(msg());
    }
    if num == 0. {
        return Ok(Some(0.));
    }
    let (whole, frac) = raw
        .trim_start_matches('+')
        .split_once('.')
        .unwrap_or((raw.trim_start_matches('+'), ""));
    if whole.len() > 12 {
        return Err(Failure::Legacy);
    }
    let mut pennies = whole.parse::<u64>().unwrap_or(0) * 100;
    let mut digits = frac.bytes().chain(std::iter::repeat(b'0'));
    pennies += 10 * (digits.next().unwrap() - b'0') as u64 + (digits.next().unwrap() - b'0') as u64;
    pennies += u64::from(digits.next().unwrap() >= b'5');
    Ok(Some(pennies as f64 / 100.))
}

fn cargo(db: &Connection, login: &str, month: &str, author: &str, b: &Value) -> Check<()> {
    let mut remaining = std::collections::HashSet::from([
        "damage",
        "loss",
        "moisture",
        "deformation",
        "packaging",
        "securing",
        "temperature",
        "repair",
        "repeat_transport",
        "claims",
    ]);
    let criteria = b["criteria"]
        .as_array()
        .filter(|items| items.len() == remaining.len())
        .ok_or_else(|| invalid("Передайте все 10 критериев KPI 4"))?;
    for entry in criteria {
        if !entry.is_object() {
            return Err(invalid("Некорректная строка критерия"));
        }
        let field = s(&entry["criterion"]);
        if !remaining.remove(field) {
            return Err(invalid("Неизвестный или повторяющийся критерий KPI 4"));
        }
        let cases = entry["cases"].as_i64().filter(|v| *v >= 0);
        if cases.is_none() && !entry["cases"].is_null() {
            return Err(invalid(
                "Количество случаев должно быть целым неотрицательным числом",
            ));
        }
        let amount = decimal_money(&entry["damage"])?;
        let note = comment(&entry["comment"]);
        if cases.is_none() && amount.is_none() && note.is_empty() {
            db.execute(
                "DELETE FROM logistics_cargo_checks WHERE emp=? AND month=? AND criterion=?",
                [login, month, field],
            )?;
        } else {
            db.execute("INSERT OR REPLACE INTO logistics_cargo_checks VALUES(?,?,?,?,?,?,?,datetime('now'))",
                params![login,month,field,cases,amount,note,author])?;
        }
    }
    if let Some(raw) = b.get("cargo_value") {
        db.execute(
            "INSERT OR REPLACE INTO logistics_cargo_summary VALUES(?,?,?,?,?,datetime('now'))",
            params![
                login,
                month,
                decimal_money(raw)?,
                comment(&b["comment"]),
                author
            ],
        )?;
    }
    Ok(())
}

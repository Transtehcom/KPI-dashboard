//! The cash calendar, outstanding debt and actual money movements deliberately
//! use different source rows. An expected receipt is not a confirmed debt.
use super::*;
use chrono::Days;
use rusqlite::{types::ValueRef, Params};
use serde_json::Map;
use std::collections::{HashMap, HashSet};
type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn rows(db: &Connection, sql: &str, params: impl Params) -> Result<Vec<Value>> {
    let mut stmt = db.prepare(sql)?;
    let names: Vec<_> = stmt.column_names().into_iter().map(str::to_owned).collect();
    let mut cursor = stmt.query(params)?;
    let mut rows = Vec::new();
    while let Some(row) = cursor.next()? {
        let mut obj = Map::with_capacity(names.len());
        for (i, key) in names.iter().enumerate() {
            let v = match row.get_ref(i)? {
                ValueRef::Null => Value::Null,
                ValueRef::Integer(n) => Value::from(n),
                ValueRef::Real(n) if n.is_finite() => Value::from(n),
                ValueRef::Text(s) => Value::from(std::str::from_utf8(s)?),
                _ => return Err("unexpected payment value".into()),
            };
            obj.insert(key.clone(), v);
        }
        rows.push(Value::Object(obj));
    }
    Ok(rows)
}

fn or<'a>(v: &'a Value, fallback: &'a Value) -> &'a Value {
    if truth(v) {
        v
    } else {
        fallback
    }
}
fn currency(row: &Value) -> &str {
    row["currency"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or(RUB)
}
fn rub(row: &Value) -> bool {
    currency(row) == RUB
}
fn number(v: &Value) -> f64 {
    v.as_f64().unwrap_or(0.)
}
fn date(v: &Value) -> Option<NaiveDate> {
    let s = text(v);
    day(s.get(..10).unwrap_or(s))
}

/// Match the compensated sum used by the Python reference. In particular an
/// empty sequence has integer value 0, even when every input column is REAL.
fn sum<'a>(values: impl Iterator<Item = &'a Value>) -> Value {
    let mut total: f64 = 0.;
    let mut correction = 0.;
    let mut floating = false;
    for v in values {
        floating |= v.is_f64();
        let value = number(v);
        let next = total + value;
        correction += if total.abs() >= value.abs() {
            (total - next) + value
        } else {
            (value - next) + total
        };
        total = next;
    }
    if floating {
        json!(cents(total + correction))
    } else {
        json!(total as i64)
    }
}
fn sum_amount<'a>(rows: impl Iterator<Item = &'a Value>) -> Value {
    sum(rows.map(|r| &r["amount"]))
}

#[derive(Default)]
struct Settings {
    adjust: f64,
    asof: Option<String>,
    synced: Option<String>,
    error: Option<String>,
    debt: Option<f64>,
    orders: i64,
    details: Value,
}
impl Settings {
    fn read(db: &Connection) -> Result<Self> {
        let mut result = Self::default();
        for row in rows(db, "SELECT key,value FROM money_settings", [])? {
            let value = text(&row["value"]);
            if value.is_empty() {
                continue;
            }
            match text(&row["key"]) {
                "adjust" => result.adjust = value.parse()?,
                "asof" => result.asof = Some(value.to_string()),
                "synced_at" => result.synced = Some(value.to_string()),
                "error" => result.error = Some(value.to_string()),
                "client_debt" => result.debt = Some(value.parse()?),
                "client_debt_orders" => result.orders = value.parse()?,
                "client_debt_rows" => result.details = serde_json::from_str(value)?,
                _ => {}
            }
        }
        Ok(result)
    }
}

struct Inputs {
    cash: Vec<Value>,
    receivables: Vec<Value>,
    promises: HashMap<String, Value>,
    overrides: HashMap<String, Value>,
    hidden: HashSet<String>,
    plan_in: Vec<Value>,
    plan_out: Vec<Value>,
    manual_in: Vec<Value>,
    manual_out: Vec<Value>,
    actual: Vec<Value>,
}
impl Inputs {
    fn fetch(db: &Connection, first: &str, last: &str) -> Result<Self> {
        let cash = rows(
            db,
            "SELECT account,currency,amount,last FROM money_cash ORDER BY ABS(amount) DESC",
            [],
        )?;
        let promises = rows(db, "SELECT rec_id,expected FROM money_expect", [])?
            .into_iter()
            .map(|mut r| (text(&r["rec_id"]).to_owned(), r["expected"].take()))
            .collect();
        let overrides = rows(db, "SELECT id,plan,approval FROM money_override", [])?
            .into_iter()
            .map(|r| (text(&r["id"]).to_owned(), r))
            .collect();
        let hidden = rows(db, "SELECT order_id FROM money_hidden_debtor_orders", [])?
            .into_iter()
            .map(|r| text(&r["order_id"]).to_owned())
            .collect();
        let receivables = rows(
            db,
            "SELECT id,client,doc,amount,due_date FROM receivables
            WHERE (paid_date IS NULL OR paid_date='') AND amount>0 ORDER BY due_date,client",
            [],
        )?;
        let plan = |kind: &str| {
            rows(
                db,
                "SELECT * FROM money_plan WHERE kind=? ORDER BY plan,party",
                [kind],
            )
        };
        let manual = |kind: &str| {
            rows(
                db,
                "SELECT * FROM money_items WHERE kind=? ORDER BY plan,id",
                [kind],
            )
        };
        let actual = rows(
            db,
            "SELECT * FROM money_actual WHERE dt>=? AND dt<=?",
            [first, last],
        )?;
        Ok(Self {
            cash,
            receivables,
            promises,
            overrides,
            hidden,
            plan_in: plan("in")?,
            plan_out: plan("out")?,
            manual_in: manual("in")?,
            manual_out: manual("out")?,
            actual,
        })
    }

    fn incoming(&self, first: NaiveDate) -> Vec<Value> {
        let mut incoming = Vec::new();
        for r in &self.receivables {
            let id = text(&r["id"]);
            if self
                .hidden
                .contains(id.rsplit_once('-').map_or("", |p| p.0))
            {
                continue;
            }
            let expected = self.promises.get(id);
            let plan = expected
                .filter(|v| truth(v))
                .or_else(|| date(&r["due_date"]).map(|_| &r["due_date"]));
            let detail = format!(
                "Дебиторская задолженность: неоплаченный этап графика оплаты заказа {}",
                text(&r["doc"])
            );
            incoming.push(json!({"id":r["id"],"src":"1c","party":r["client"],"basis":r["doc"],"type":"Отгрузка",
                "amount":r["amount"],"owed":r["amount"],"contract":r["due_date"],"plan":plan,"promised":expected.is_some(),
                "currency":RUB,"plan_source":"receivable","detail":detail}));
        }
        for r in &self.plan_in {
            let expected = self.promises.get(text(&r["id"]));
            let plan = expected.filter(|v| truth(v)).unwrap_or(&r["plan"]);
            incoming.push(json!({"id":r["id"],"src":"1c","party":r["party"],"basis":r["basis"],"type":"Аванс",
                "amount":r["amount"],"owed":0,"contract":r["contract"],"plan":plan,"promised":expected.is_some(),
                "currency":currency(r),"plan_source":r["source"],"detail":r["detail"]}));
        }
        for r in &self.manual_in {
            let owed = if truth(&r["owed"]) {
                r["owed"].clone()
            } else {
                json!(0)
            };
            incoming.push(json!({"id":r["id"],"src":"manual","party":r["party"],"basis":r["basis"],"type":r["type"],
                "amount":r["amount"],"owed":owed,"contract":r["contract"],"plan":r["plan"],"currency":RUB,
                "promised":truth(&r["plan"])&&r["plan"]!=r["contract"],"plan_source":"manual","detail":"Введено вручную"}));
        }
        for row in &mut incoming {
            let days = date(&row["contract"])
                .filter(|_| truth(&row["owed"]))
                .map(|d| (first - d).num_days().max(0))
                .unwrap_or(0);
            row["late_days"] = days.into();
            row["status"] = if truth(&row["promised"]) {
                "Обещание"
            } else if truth(&row["plan"]) {
                "По договору"
            } else {
                "Не обещано"
            }
            .into();
        }
        incoming
    }

    fn outgoing(&self, first: &str, last: &str) -> Vec<Value> {
        let mut outgoing = Vec::new();
        for r in &self.plan_out {
            let over = self.overrides.get(text(&r["id"])).unwrap_or(&Value::Null);
            let detail = format!(
                "{} · документ {}{}",
                text(&r["detail"]),
                if truth(&r["doc"]) {
                    text(&r["doc"])
                } else {
                    "—"
                },
                if truth(&r["doc_date"]) {
                    format!(" от {}", text(&r["doc_date"]))
                } else {
                    String::new()
                }
            );
            outgoing.push(json!({"id":r["id"],"src":"1c","party":r["party"],"basis":r["basis"],"type":r["purpose"],
                "amount":r["amount"],"contract":r["contract"],"plan":or(&over["plan"],&r["plan"]),
                "approval":or(&over["approval"],&r["approval"]),"priority":r["priority"],"currency":currency(r),
                "moved":truth(&over["plan"])||truth(&over["approval"]),"plan_source":r["source"],"detail":detail}));
        }
        for r in &self.manual_out {
            outgoing.push(json!({"id":r["id"],"src":"manual","party":r["party"],"basis":r["basis"],"type":r["type"],
                "amount":r["amount"],"contract":r["contract"],"plan":r["plan"],"approval":r["approval"],
                "priority":r["priority"],"currency":RUB,"moved":false,"plan_source":"manual","detail":"Введено вручную"}));
        }
        for row in &mut outgoing {
            let date = text(&row["plan"]);
            row["in_cal"] = (eligible(row) && rub(row) && first <= date && date <= last).into();
        }
        outgoing
    }
}
fn eligible(v: &Value) -> bool {
    truth(&v["plan"]) && (v["plan_source"] == "request" || v["approval"] == "Согласовано")
}

fn currencies(cash: &[Value], incoming: &[Value], outgoing: &[Value]) -> Vec<Value> {
    let mut foreign = Map::new();
    for (rows, key) in [(cash, "cash"), (incoming, "in"), (outgoing, "out")] {
        for r in rows.iter().filter(|r| !rub(r)) {
            let name = currency(r);
            let row = foreign
                .entry(name)
                .or_insert_with(|| json!({"currency":name,"cash":0.0,"in":0.0,"out":0.0}));
            row[key] = json!(number(&row[key]) + number(&r["amount"]));
        }
    }
    foreign
        .into_iter()
        .map(|(_, mut v)| {
            for k in ["cash", "in", "out"] {
                v[k] = json!(cents(number(&v[k])))
            }
            v
        })
        .collect()
}

fn date_param(v: &View<'_>, key: &str) -> std::result::Result<Option<NaiveDate>, ()> {
    v.q.get(key)
        .filter(|s| !s.is_empty())
        .map(|s| day(s).ok_or(()))
        .transpose()
}

pub(super) fn build(v: &View<'_>) -> Result<(u16, Value)> {
    let (Ok(mut from), Ok(mut to)) = (date_param(v, "date_from"), date_param(v, "date_to")) else {
        return Ok((
            400,
            json!({"error":"Дата указывается в формате ГГГГ-ММ-ДД"}),
        ));
    };
    if from.zip(to).is_some_and(|(x, y)| x > y) {
        std::mem::swap(&mut from, &mut to)
    }
    let tx =
        v.db.is_autocommit()
            .then(|| v.db.unchecked_transaction())
            .transpose()?;
    let st = Settings::read(v.db)?;
    let first = from
        .or_else(|| {
            st.asof
                .as_deref()
                .and_then(|s| day(s.get(..10).unwrap_or(s)))
        })
        .unwrap_or_else(|| v.now.date());
    let last = to
        .or_else(|| first.checked_add_days(Days::new(7)))
        .ok_or("period overflow")?;
    let span = (last - first).num_days();
    if span > 366 {
        return Ok((
            400,
            json!({"error":"период платёжного календаря не может быть больше 367 дней"}),
        ));
    }
    if span < 0 || last.year() > 9999 {
        return Err("invalid calendar days".into());
    }
    let start_date = first.to_string();
    let last_date = last.to_string();
    let source = Inputs::fetch(v.db, &start_date, &last_date)?;
    if let Some(tx) = tx {
        tx.commit()?;
    }
    let incoming = source.incoming(first);
    let outgoing = source.outgoing(&start_date, &last_date);
    let foreign = currencies(&source.cash, &incoming, &outgoing);
    let (pay, other): (Vec<_>, Vec<_>) = outgoing.into_iter().partition(eligible);
    let actual = |kind: &str| {
        source
            .actual
            .iter()
            .filter(|r| r["kind"] == kind && rub(r))
            .collect::<Vec<_>>()
    };
    let actual_in = actual("in");
    let actual_out = actual("out");
    let cash_rub = sum_amount(source.cash.iter().filter(|r| rub(r)));
    let start = cents(number(&cash_rub) - st.adjust);
    let mut balance = start;
    let mut calendar = Vec::new();
    let mut details = Map::new();
    let mut low = f64::INFINITY;
    let mut low_date = String::new();
    let mut credits: HashMap<&str, Vec<&Value>> = HashMap::new();
    let mut debits: HashMap<&str, Vec<&Value>> = HashMap::new();
    for r in incoming
        .iter()
        .filter(|r| matches!(text(&r["plan_source"]), "customer_plan" | "manual") && rub(r))
    {
        credits.entry(text(&r["plan"])).or_default().push(r);
    }
    for r in pay.iter().filter(|r| truth(&r["in_cal"])) {
        debits.entry(text(&r["plan"])).or_default().push(r);
    }
    for index in 0..=span {
        let date = (first + Days::new(index as u64)).to_string();
        let received = credits.remove(date.as_str()).unwrap_or_default();
        let paid = debits.remove(date.as_str()).unwrap_or_default();
        let inc = sum_amount(received.iter().copied());
        let out = sum_amount(paid.iter().copied());
        let end = cents(balance + number(&inc) - number(&out));
        calendar.push(json!({"date":date,"begin":cents(balance),"in":inc,"out":out,"end":end}));
        if end < low {
            low = end;
            low_date = date.clone();
        }
        details.insert(date, json!({"in":received,"out":paid}));
        balance += number(&inc) - number(&out);
    }
    let debtors: Vec<_> = incoming
        .into_iter()
        .filter(|r| number(&r["owed"]) > 0.)
        .collect();
    let last_move = source.cash.iter().filter_map(|r| r["last"].as_str()).max();
    let mut data = json!({
        "asof":start_date,"asof_manual":st.asof,"adjust":st.adjust,"cash_rub":cash_rub,
        "sync":{"at":st.synced,"error":st.error,"last_move":last_move},
        "tiles":{"start":start,"in":sum_amount(actual_in.iter().copied()),"out":sum_amount(actual_out.iter().copied()),
            "plan_out":sum(calendar.iter().map(|r|&r["out"])),"in_count":actual_in.len(),"out_count":actual_out.len(),
            "low":low,"shortfall":(-low).max(0.),"low_date":low_date},
        "client_debt":st.debt,"client_debt_orders":st.orders,
        "sources":{"debt":st.details,"in":actual_in,"out":actual_out},
        "owe_total":sum(debtors.iter().map(|r|&r["owed"])),
        "owe_late":sum(debtors.iter().filter(|r|number(&r["late_days"])>0.).map(|r|&r["owed"])),
        "owe_advance":sum_amount(debtors.iter().filter(|r|r["type"]=="Аванс")),
        "pay_total":sum_amount(pay.iter().filter(|r|rub(r))),
        "pay_beyond":sum_amount(pay.iter().filter(|r|rub(r)&&text(&r["plan"])>last_date.as_str())),
        "pay_other_total":sum_amount(other.iter().filter(|r|rub(r))),
        "options":{"in_types":IN_TYPES,"out_types":OUT_TYPES,"approvals":APPROVALS,"priorities":PRIORITIES},
        "refreshing":false
    });
    data["cash"] = Value::Array(source.cash);
    data["calendar"] = Value::Array(calendar);
    data["sources"]["calendar"] = Value::Object(details);
    data["foreign"] = Value::Array(foreign);
    data["pay"] = Value::Array(pay);
    data["pay_other"] = Value::Array(other);
    data["owe"] = Value::Array(debtors);
    Ok((200, data))
}

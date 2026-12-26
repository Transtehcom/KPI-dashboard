//! Manual calendar edits only. The imported cash, plan, actual and receivable
//! rows are never modified by these actions.
use super::*;
use rusqlite::params;

type Valid<T> = std::result::Result<T, String>;

fn scalar(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        _ => v.to_string(),
    }
}
fn trimmed(v: &Value) -> Option<&str> {
    v.as_str().map(str::trim).filter(|s| !s.is_empty())
}
fn clean_date(v: &Value, what: &str) -> Valid<Option<String>> {
    if !truth(v) {
        return Ok(None);
    }
    let input = scalar(v);
    let s = input.trim();
    if s.is_empty() {
        return Ok(None);
    }
    let first = s.get(..10).unwrap_or(s);
    if day(first).is_none() {
        return Err(format!("«{s}» — не дата ({what})"));
    }
    Ok(Some(first.to_string()))
}
fn amount(v: &Value, what: &str, required: bool) -> Valid<Option<f64>> {
    if v.is_null() || v == "" {
        return if required {
            Err(format!("укажите сумму ({what})"))
        } else {
            Ok(None)
        };
    }
    let raw = scalar(v);
    let clean = raw.replace(',', ".").replace(' ', "");
    let clean = clean.trim();
    let value = if clean.contains('_') {
        let bytes = clean.as_bytes();
        let valid = bytes.iter().enumerate().all(|(i, &c)| {
            c != b'_'
                || i > 0
                    && i + 1 < bytes.len()
                    && bytes[i - 1].is_ascii_digit()
                    && bytes[i + 1].is_ascii_digit()
        });
        if valid {
            clean.replace('_', "").parse::<f64>().ok()
        } else {
            None
        }
    } else {
        clean.parse::<f64>().ok()
    };
    value
        .filter(|n| n.is_finite())
        .map(|n| Some(cents(n)))
        .ok_or_else(|| format!("«{raw}» — не число ({what})"))
}
fn id(v: &Value) -> Valid<i64> {
    if let Some(n) = v.as_i64() {
        return Ok(n);
    }
    if let Some(n) = v.as_f64() {
        return Ok(n.trunc() as i64);
    }
    if let Some(n) = v.as_bool() {
        return Ok(n as i64);
    }
    if let Some(s) = v.as_str() {
        return s
            .trim()
            .parse::<i64>()
            .map_err(|_| format!("invalid literal for int() with base 10: '{s}'"));
    }
    let kind = if v.is_array() {
        "list"
    } else if v.is_object() {
        "dict"
    } else {
        "NoneType"
    };
    Err(format!(
        "int() argument must be a string, a bytes-like object or a real number, not '{kind}'"
    ))
}
fn choice<'a>(v: &'a Value, accepted: &[&str], error: &str) -> Valid<Option<&'a str>> {
    if !truth(v) {
        return Ok(None);
    }
    if accepted.contains(&text(v)) {
        Ok(Some(text(v)))
    } else {
        Err(error.to_owned())
    }
}
fn approval(v: &Value) -> Valid<Option<&str>> {
    choice(v, &APPROVALS, "недопустимое согласование")
}

struct Item<'a> {
    kind: &'a str,
    party: &'a str,
    basis: Option<&'a str>,
    category: Option<&'a str>,
    amount: f64,
    owed: Option<f64>,
    contract: Option<String>,
    plan: Option<String>,
    approval: Option<&'a str>,
    priority: Option<&'a str>,
    id: Option<i64>,
}
impl<'a> Item<'a> {
    fn parse(body: &'a Value) -> Valid<Self> {
        let kind = text(&body["kind"]);
        if !matches!(kind, "in" | "out") {
            return Err("неизвестный вид строки".into());
        }
        let incoming = kind == "in";
        let party = trimmed(&body["party"]).ok_or_else(|| {
            if incoming {
                "укажите клиента"
            } else {
                "укажите получателя"
            }
            .to_owned()
        })?;
        let category = trimmed(&body["type"]);
        if let Some(t) = category {
            if !(if incoming {
                IN_TYPES.contains(&t)
            } else {
                OUT_TYPES.contains(&t)
            }) {
                return Err(format!("«{t}» — недопустимый вид"));
            }
        }
        let (approval, priority) = if incoming {
            (None, None)
        } else {
            (
                approval(&body["approval"])?,
                choice(&body["priority"], &PRIORITIES, "недопустимый приоритет")?,
            )
        };
        Ok(Self {
            kind,
            party,
            basis: trimmed(&body["basis"]),
            category,
            amount: amount(&body["amount"], "к получению / к оплате", true)?.unwrap(),
            owed: if incoming {
                amount(&body["owed"], "долг за отгрузку", false)?
            } else {
                None
            },
            contract: clean_date(&body["contract"], "по договору")?,
            plan: clean_date(
                &body["plan"],
                if incoming {
                    "ожидаем"
                } else {
                    "план оплаты"
                },
            )?,
            approval,
            priority,
            id: truth(&body["id"]).then(|| id(&body["id"])).transpose()?,
        })
    }
}

enum Action<'a> {
    Settings(Option<String>, f64),
    Manual(Item<'a>),
    Delete(i64),
    Override(String, Option<String>, Option<&'a str>),
    Expected(String, Option<String>),
}
impl<'a> Action<'a> {
    fn parse(b: &'a Value) -> Valid<Self> {
        match text(&b["action"]) {
            "settings" => Ok(Self::Settings(
                clean_date(&b["asof"], "дата среза")?,
                amount(&b["adjust"], "недоступные средства", false)?.unwrap_or(0.),
            )),
            "item" => Ok(Self::Manual(Item::parse(b)?)),
            "delete" => Ok(Self::Delete(id(&b["id"])?)),
            "override" => Ok(Self::Override(
                scalar(&b["id"]),
                clean_date(&b["plan"], "план оплаты")?,
                approval(&b["approval"])?,
            )),
            "expect" => Ok(Self::Expected(
                scalar(&b["id"]),
                clean_date(&b["expected"], "ожидаем")?,
            )),
            _ => Err("неизвестное действие".into()),
        }
    }

    fn write(self, v: &View<'_>) -> rusqlite::Result<bool> {
        let tx =
            rusqlite::Transaction::new_unchecked(v.db, rusqlite::TransactionBehavior::Immediate)?;
        if !access::same_staff_revision(&tx, v.cfg)? {
            return Ok(false);
        }
        match self {
            Self::Settings(asof, adjust) => {
                let amount = if adjust == 0. {
                    "0.0".to_owned()
                } else {
                    format!("{adjust:?}")
                };
                tx.execute(
                    "INSERT OR REPLACE INTO money_settings(key,value) VALUES ('adjust',?)",
                    [amount],
                )?;
                tx.execute(
                    "INSERT OR REPLACE INTO money_settings(key,value) VALUES ('asof',?)",
                    [asof.unwrap_or_default()],
                )?;
            }
            Self::Manual(item) => {
                let author = text(&v.me["login"]);
                let stamp = v.now.format("%Y-%m-%dT%H:%M:%S").to_string();
                let fields = params![
                    item.kind,
                    item.party,
                    item.basis,
                    item.category,
                    item.amount,
                    item.owed,
                    item.contract,
                    item.plan,
                    item.approval,
                    item.priority,
                    author,
                    stamp,
                    item.id
                ];
                if item.id.is_some() {
                    tx.execute("UPDATE money_items SET
                        (kind,party,basis,type,amount,owed,contract,plan,approval,priority,updated_by,updated_at)
                        = (?,?,?,?,?,?,?,?,?,?,?,?) WHERE id=?",fields)?;
                } else {
                    tx.execute("INSERT INTO money_items
                        (kind,party,basis,type,amount,owed,contract,plan,approval,priority,updated_by,updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",&fields[..12])?;
                }
            }
            Self::Delete(id) => {
                tx.execute("DELETE FROM money_items WHERE id=?", [id])?;
            }
            Self::Override(id, None, None) => {
                tx.execute("DELETE FROM money_override WHERE id=?", [id])?;
            }
            Self::Override(id, plan, approval) => {
                tx.execute(
                    "INSERT OR REPLACE INTO money_override(id,plan,approval) VALUES(?,?,?)",
                    params![id, plan, approval],
                )?;
            }
            Self::Expected(id, None) => {
                tx.execute("DELETE FROM money_expect WHERE rec_id=?", [id])?;
            }
            Self::Expected(id, Some(when)) => {
                tx.execute(
                    "INSERT OR REPLACE INTO money_expect(rec_id,expected) VALUES(?,?)",
                    params![id, when],
                )?;
            }
        }
        tx.commit()?;
        Ok(true)
    }
}

pub(super) fn save(v: &View<'_>) -> Reply {
    let action = match Action::parse(v.body) {
        Ok(action) => action,
        Err(reason) => return Ok((400, json!({"error":format!("Не сохранено: {reason}")}))),
    };
    if !action.write(v).map_err(|_| "Ошибка сервера".to_string())? {
        return Ok((403, json!({"error":"Доступ изменился. Обновите страницу."})));
    }
    Ok((200, json!({"ok":true})))
}

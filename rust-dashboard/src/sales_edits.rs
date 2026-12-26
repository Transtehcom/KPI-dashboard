//! Manual edits to the sales register. Manager edits are applied to the
//! detached database only. Calculated fields from /api/metrics never become
//! manual inputs when the UI patches a single column.
use crate::{
    access,
    metrics::{catalog::*, parse_date},
    Reply, View,
};
use rusqlite::{
    params, params_from_iter, types::Value as Sql, Connection, OptionalExtension, Transaction,
    TransactionBehavior,
};
use serde_json::{json, Value};

#[cfg(test)]
mod tests;

const OBJECT: &str = "/api/sales-object";
const ACTION: &str = "/api/sales-action";
const OBJECT_FIELDS: [&str; 21] = [
    "id", "type", "client", "emp", "channel", "stage", "entered", "due", "f_req", "f_plant",
    "f_log", "f_extra", "f_price", "ready", "proof", "handover", "docs", "order_1c", "debt",
    "pay_due", "url",
];
const ACTION_FIELDS: [&str; 11] = [
    "id", "obj_id", "what", "dept", "executor", "due", "kind", "status", "needs_id", "question",
    "link",
];

enum Failure {
    Invalid(String),
    Revoked,
    Storage,
}
impl From<rusqlite::Error> for Failure {
    fn from(_: rusqlite::Error) -> Self {
        Self::Storage
    }
}
type Result<T> = std::result::Result<T, Failure>;
fn invalid<T>(message: impl Into<String>) -> Result<T> {
    Err(Failure::Invalid(message.into()))
}

fn string(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        Value::Null => String::new(),
        _ => v.to_string(),
    }
}
fn request_id(v: &Value) -> String {
    if v.is_null()
        || v == false
        || v.as_f64() == Some(0.)
        || v.as_array().is_some_and(Vec::is_empty)
        || v.as_object().is_some_and(serde_json::Map::is_empty)
    {
        String::new()
    } else {
        string(v)
    }
}
fn populated(v: &Sql) -> bool {
    match v {
        Sql::Null => false,
        Sql::Text(s) => !s.is_empty(),
        Sql::Integer(n) => *n != 0,
        Sql::Real(n) => *n != 0.,
        Sql::Blob(b) => !b.is_empty(),
    }
}

/// Date fields accept calendar dates and the UI's datetime-local format. The
/// reference validates just the first 16 characters, retaining the supplied value.
fn valid_date(raw: &str) -> bool {
    let s = raw.chars().take(16).collect::<String>();
    if parse_date(&s).is_some() {
        return true;
    }
    for size in [10, 8, 7] {
        let Some(date) = s.get(..size).and_then(parse_date) else {
            continue;
        };
        let mut tail = s[size..].chars();
        let _separator = tail.next();
        let time = tail.as_str().strip_suffix('Z').unwrap_or(tail.as_str());
        if !time.is_ascii() {
            continue;
        }
        let (hh, mm, ss) = match time.len() {
            2 => (time, "00", "00"),
            4 => (&time[..2], &time[2..], "00"),
            5 if time.as_bytes()[2] == b':' => (&time[..2], &time[3..], "00"),
            6 => (&time[..2], &time[2..4], &time[4..]),
            8 if time.as_bytes()[2] == b':' && time.as_bytes()[5] == b':' => {
                (&time[..2], &time[3..5], &time[6..])
            }
            _ => continue,
        };
        if !hh
            .bytes()
            .chain(mm.bytes())
            .chain(ss.bytes())
            .all(|b| b.is_ascii_digit())
        {
            continue;
        }
        if hh < "24" && mm < "60" && ss < "60" {
            return true;
        }
        if hh == "24"
            && mm == "00"
            && ss == "00"
            && date != chrono::NaiveDate::from_ymd_opt(9999, 12, 31).unwrap()
        {
            return true;
        }
    }
    false
}

fn allowed(db: &Connection, field: &str, candidate: &str) -> Result<bool> {
    let options = match field {
        "type" => TYPES,
        "channel" => CHANNELS,
        "stage" => return Ok(STAGES.iter().any(|stage| stage[0] == candidate)),
        "emp" => {
            return Ok(db.query_row(
                "SELECT EXISTS(SELECT 1 FROM employees WHERE department='ОП' AND login=?1)",
                [candidate],
                |row| row.get(0),
            )?)
        }
        name if FLAGS.iter().any(|flag| flag[0] == name) => FLAG_OPTS,
        "ready" => READY_OPTS,
        "handover" | "docs" => ACCEPT_OPTS,
        "dept" => DEPTS,
        "kind" => KINDS,
        "status" => STATUSES,
        "needs_id" => YN,
        _ => return Ok(true),
    };
    Ok(options.contains(&candidate))
}

fn clean(db: &Connection, field: &str, value: &Value) -> Result<Sql> {
    if value.is_null() {
        return Ok(Sql::Null);
    }
    let raw = string(value);
    let s = raw.trim();
    if s.is_empty() {
        return Ok(Sql::Null);
    }
    if !allowed(db, field, if value.is_string() { s } else { "" })? {
        return invalid(format!("«{s}» — недопустимое значение поля {field}"));
    }
    if matches!(field, "entered" | "due" | "pay_due") && !valid_date(s) {
        return invalid(format!("«{s}» — не дата"));
    }
    if field == "debt" {
        let parsed = s.replace(',', ".").replace(' ', "").parse::<f64>();
        return match parsed {
            Ok(n) if n.is_finite() => Ok(Sql::Real(n)),
            _ => invalid("сумма должна быть числом"),
        };
    }
    Ok(match value {
        Value::String(_) => Sql::Text(s.to_string()),
        Value::Number(n) => match n.as_i64() {
            Some(i) => Sql::Integer(i),
            None => Sql::Real(n.as_f64().ok_or(Failure::Storage)?),
        },
        Value::Bool(b) => Sql::Integer(i64::from(*b)),
        _ => return Err(Failure::Storage),
    })
}

fn fields(db: &Connection, b: &Value, keys: &[&str]) -> Result<Vec<Sql>> {
    keys.iter().map(|name| clean(db, name, &b[*name])).collect()
}
fn audit(values: &mut Vec<Sql>, v: &View<'_>) {
    values.push(Sql::Text(string(&v.me["login"])));
    values.push(Sql::Text(v.now.format("%Y-%m-%dT%H:%M:%S").to_string()));
}

struct Original {
    kind: Sql,
    stage: Sql,
    source: Sql,
}
fn require_type_and_stage(kind: &Sql, stage: &Sql, imported: bool) -> Result<()> {
    if !populated(kind) || (!populated(stage) && !imported) {
        return invalid("укажите тип и этап");
    }
    Ok(())
}

fn patch(db: &Connection, v: &View<'_>, id: &str, old: Original) -> Result<()> {
    let body = v.body.as_object().ok_or(Failure::Storage)?;
    let mut keys = body
        .keys()
        .filter(|s| !matches!(s.as_str(), "id" | "action"));
    let Some(key) = keys.next() else {
        return invalid("выберите одно поле реестра");
    };
    // The column in SQL must be the static whitelist entry, never user text.
    let Some(field) = OBJECT_FIELDS
        .iter()
        .copied()
        .find(|f| *f == key)
        .filter(|_| keys.next().is_none())
    else {
        return invalid("выберите одно поле реестра");
    };
    let value = clean(db, field, &body[key])?;
    let kind = if field == "type" { &value } else { &old.kind };
    let stage = if field == "stage" { &value } else { &old.stage };
    require_type_and_stage(kind, stage, populated(&old.source))?;
    let auto = if field == "stage" {
        ",stage_auto=CASE WHEN COALESCE(stage,'')<>COALESCE(?1,'') THEN 0 ELSE stage_auto END"
    } else {
        ""
    };
    db.execute(
        &format!(
            "UPDATE sales_objects SET {field}=?1,updated_by=?2,updated_at=?3{auto} WHERE id=?4"
        ),
        params![
            value,
            string(&v.me["login"]),
            v.now.format("%Y-%m-%dT%H:%M:%S").to_string(),
            id
        ],
    )?;
    Ok(())
}

fn object(db: &Connection, v: &View<'_>) -> Result<()> {
    let b = v.body;
    let raw = request_id(&b["id"]);
    let id = raw.trim();
    if id.is_empty() {
        return invalid("укажите ID объекта");
    }
    let old = db
        .query_row(
            "SELECT type,stage,source FROM sales_objects WHERE id=?1",
            [id],
            |row| {
                Ok(Original {
                    kind: row.get(0)?,
                    stage: row.get(1)?,
                    source: row.get(2)?,
                })
            },
        )
        .optional()?;
    if b["action"] == "patch" {
        let Some(old) = old else {
            return invalid("объект уже удалён");
        };
        return patch(db, v, id, old);
    }
    let mut values = fields(db, b, &OBJECT_FIELDS)?;
    require_type_and_stage(
        &values[1],
        &values[5],
        old.is_some_and(|r| populated(&r.source)),
    )?;
    audit(&mut values, v);
    let assignments = OBJECT_FIELDS
        .iter()
        .skip(1)
        .map(|name| format!("{name}=excluded.{name}"))
        .collect::<Vec<_>>()
        .join(",");
    let sql=format!("INSERT INTO sales_objects ({},updated_by,updated_at,stage_auto) VALUES ({},0)
        ON CONFLICT(id) DO UPDATE SET {assignments},updated_by=excluded.updated_by,updated_at=excluded.updated_at,
        stage_auto=CASE WHEN COALESCE(sales_objects.stage,'')<>COALESCE(excluded.stage,'') THEN 0 ELSE sales_objects.stage_auto END",
        OBJECT_FIELDS.join(","),vec!["?";values.len()].join(","));
    db.execute(&sql, params_from_iter(values))?;
    Ok(())
}

fn action(db: &Connection, v: &View<'_>) -> Result<()> {
    let mut values = fields(db, v.body, &ACTION_FIELDS)?;
    if !populated(&values[0]) {
        return invalid("укажите ID действия");
    }
    if !populated(&values[1]) {
        return invalid("укажите ID объекта");
    }
    // Existing actions keep their order. A deleted object can still have
    // actions in the register, where it is displayed as an unlinked record.
    let order = match db
        .query_row(
            "SELECT ord FROM sales_actions WHERE id=?1",
            [&values[0]],
            |r| r.get::<_, Sql>(0),
        )
        .optional()?
    {
        Some(ord) => ord,
        None => db.query_row(
            "SELECT COALESCE(MAX(ord),0)+1 FROM sales_actions",
            [],
            |r| r.get(0),
        )?,
    };
    values.push(order);
    audit(&mut values, v);
    let sql = format!(
        "INSERT OR REPLACE INTO sales_actions ({},ord,updated_by,updated_at) VALUES ({})",
        ACTION_FIELDS.join(","),
        vec!["?"; values.len()].join(",")
    );
    db.execute(&sql, params_from_iter(values))?;
    Ok(())
}

fn save(v: &View<'_>) -> Result<()> {
    // Serializing the order lookup with the insert prevents two concurrent
    // actions from deriving the same ordinal from MAX(ord).
    let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
    if !access::same_staff_revision(&tx, v.cfg)? {
        return Err(Failure::Revoked);
    }
    if v.body["action"] == "delete" {
        let sql = if v.path == OBJECT {
            "DELETE FROM sales_objects WHERE id=?1"
        } else {
            "DELETE FROM sales_actions WHERE id=?1"
        };
        tx.execute(sql, [request_id(&v.body["id"])])?;
    } else if v.path == OBJECT {
        object(&tx, v)?;
    } else {
        action(&tx, v)?;
    }
    tx.commit()?;
    Ok(())
}

pub fn respond(v: &View<'_>) -> Option<Reply> {
    if v.method != "POST" || !matches!(v.path, OBJECT | ACTION) {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    if v.me["role"] != "manager" {
        return Some(Ok((
            403,
            json!({"error":"Изменять данные может только руководитель"}),
        )));
    }
    let copy = v.cfg["test_snapshot"] == 1
        && v.cfg["captured_at"].as_str().is_some_and(|stamp| {
            v.db.query_row(
                "SELECT EXISTS(SELECT 1 FROM main.ttk_rust_snapshot WHERE id=1 AND captured_at=?1)",
                [stamp],
                |r| r.get::<_, bool>(0),
            )
            .unwrap_or(false)
        });
    if !copy {
        return Some(Ok((
            403,
            json!({"error":"Доступно только на локальной копии"}),
        )));
    }
    if !v.body.is_object() || !v.db.is_autocommit() {
        return None;
    }
    Some(match save(v) {
        Ok(()) => Ok((200, json!({"ok":true}))),
        Err(Failure::Invalid(message)) => {
            Ok((400, json!({"error":format!("Не сохранено: {message}")})))
        }
        Err(Failure::Revoked) => Ok((403, json!({"error":"Доступ изменился. Обновите страницу."}))),
        Err(Failure::Storage) => Err("Ошибка сервера".into()),
    })
}

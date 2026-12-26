//! Isolated recruitment statistics and HR summary projections.
use crate::{access, Reply, View};
use rusqlite::{Connection, OptionalExtension};
use serde_json::{json, Map, Value};

mod calendar;
mod controls;
mod edits;
mod hiring;
mod hr;
mod script;
mod upload;
pub use script::app_script;

enum Failure {
    Http(u16, String),
    Internal,
}

impl From<rusqlite::Error> for Failure {
    fn from(_: rusqlite::Error) -> Self {
        Self::Internal
    }
}
impl From<serde_json::Error> for Failure {
    fn from(_: serde_json::Error) -> Self {
        Self::Internal
    }
}
type Checked<T> = Result<T, Failure>;

fn bad<T>(message: impl Into<String>) -> Checked<T> {
    Err(Failure::Http(400, message.into()))
}

fn version(db: &Connection) -> Checked<i64> {
    Ok(db.query_row(
        "SELECT coalesce(max(id),0) FROM personnel_reports",
        [],
        |row| row.get(0),
    )?)
}

fn archive_version(db: &Connection) -> Checked<i64> {
    Ok(db.query_row(
        "SELECT coalesce(max(sequence),0) FROM personnel_archived",
        [],
        |row| row.get(0),
    )?)
}

fn report(db: &Connection, ident: &str) -> Checked<Value> {
    if !(1..=17).contains(&ident.len())
        || ident.starts_with('0')
        || !ident.bytes().all(|b| b.is_ascii_digit())
    {
        return bad("Некорректный номер отчёта.");
    }
    let id = ident.parse::<i64>().map_err(|_| Failure::Internal)?;
    let row = db
        .query_row(
            "SELECT title,payload FROM personnel_reports WHERE id=?",
            [id],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?;
    let Some((title, raw)) = row else {
        return bad("Отчёт не найден. Обновите список периодов.");
    };
    let mut result = json!({"id":id,"title":title,"source":"shared"});
    let data: Map<String, Value> = serde_json::from_str(&raw)?;
    result
        .as_object_mut()
        .ok_or(Failure::Internal)?
        .extend(data);
    Ok(result)
}

fn listing(db: &Connection) -> Checked<Value> {
    let mut query=db.prepare("SELECT id,title,created,row_count,base_id,is_previous FROM personnel_reports ORDER BY id DESC")?;
    let mut rows = query.query([])?;
    let mut items = Vec::new();
    let mut data = json!({"revision":0,"reports":[],"current":null,"previous":null});
    while let Some(row) = rows.next()? {
        let id: i64 = row.get(0)?;
        if items.is_empty() {
            data["revision"] = id.into();
            let (primary, other) = if row.get::<_, bool>(5)? {
                ("previous", "current")
            } else {
                ("current", "previous")
            };
            data[primary] = report(db, &id.to_string())?;
            if let Some(base) = row.get::<_, Option<i64>>(4)?.filter(|x| *x != 0) {
                data[other] = report(db, &base.to_string())?;
            }
        }
        items.push(json!({"id":id,"title":row.get::<_,String>(1)?,"created":row.get::<_,String>(2)?,"row_count":row.get::<_,i64>(3)?}));
    }
    data["reports"] = Value::Array(items);
    Ok(data)
}

fn data(v: &View<'_>) -> Checked<Value> {
    let calendar = v.q.get("calendar").is_some_and(|s| s == "1");
    match (v.path, v.method) {
        ("/api/hr-project" | "/api/hr-hire-link" | "/api/hr-adaptation", _) => edits::save(v),
        ("/api/hr-summary" | "/api/hr-trial", "GET") => hr::report(v, false),
        ("/api/hr-summary" | "/api/hr-trial", _) => {
            Err(Failure::Http(405, "Доступно только чтение".to_owned()))
        }
        ("/api/personnel/version", "GET") => {
            let mut response = json!({"revision":version(v.db)?});
            if calendar {
                response["archive_revision"] = archive_version(v.db)?.into();
            }
            Ok(response)
        }
        ("/api/personnel", "POST") => upload::save(v),
        ("/api/personnel", "GET") => match v.q.get("report") {
            Some(id) => report(v.db, id),
            None if calendar => calendar::view(v),
            None => listing(v.db),
        },
        _ => Err(Failure::Http(405, "Метод недоступен".to_owned())),
    }
}

/// Internal overview input only. Never return task-level details from the public HR routes.
pub fn hr_facts(v: &View<'_>) -> Result<Value, String> {
    hr::report(v, true).map_err(|_| "Ошибка сервера".to_owned())
}

/// Internal aggregate input. It deliberately omits names, task titles and editable data.
pub fn hr_for_calculation(v: &View<'_>, emp: &Value, month: &str) -> Option<Value> {
    controls::build(v, emp, month, false).ok()
}

pub fn hr_controls(v: &View<'_>, emp: &Value, month: &str) -> Option<Value> {
    if emp["position"] != "hr" || (v.me["role"] != "manager" && v.me["login"] != emp["login"]) {
        return None;
    }
    if access::authorize(&View {
        path: "/api/employee",
        method: "GET",
        ..*v
    })
    .is_some()
    {
        return None;
    }
    controls::build(v, emp, month, true).ok()
}

pub fn respond(v: &View<'_>) -> Option<Reply> {
    if !matches!(
        v.path,
        "/api/personnel"
            | "/api/personnel/version"
            | "/api/hr-summary"
            | "/api/hr-trial"
            | "/api/hr-project"
            | "/api/hr-hire-link"
            | "/api/hr-adaptation"
    ) {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    Some(match data(v) {
        Ok(data) => Ok((200, data)),
        Err(Failure::Http(code, message)) => Ok((code, json!({"error":message}))),
        Err(Failure::Internal) => Err("Ошибка сервера".to_owned()),
    })
}

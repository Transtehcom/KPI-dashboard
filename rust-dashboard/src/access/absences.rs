//! Read the existing ZUP snapshot for the administrator editor. There is no
//! connector here: employee and source fingerprints guard against stale data.
use super::*;
use chrono::NaiveDate;
use sha2::{Digest, Sha256};

pub(super) fn enabled(cfg: &Value) -> bool {
    cfg["mode"] == "live" && cfg["zup"]["absences"]["enabled"] == true
}

pub(super) fn labels() -> Value {
    json!({
        "vacation":"Отпуск","unpaid":"Отпуск без сохранения зарплаты","sick":"Больничный",
        "maternity":"Декрет","leave":"Освобождение от работы","truancy":"Прогул",
        "travel":"Командировка","unclear":"Неявка по невыясненной причине","study":"Учебный отпуск"
    })
}

fn profile(person: &Value) -> String {
    // Match json.dumps(...,ensure_ascii=False), including spaces after commas.
    let manager = person["onec_manager"].as_str().unwrap_or_default();
    let fields = format!(
        "[{}, {}, {}, {}]",
        person["login"],
        person["name"],
        json!(manager),
        person["b24_user_id"]
    );
    format!("{:x}", Sha256::digest(fields.as_bytes()))
}

fn date(value: &Value) -> Checked<NaiveDate> {
    let text = value
        .as_str()
        .and_then(|s| s.get(..10))
        .ok_or("missing absence date")?;
    Ok(NaiveDate::parse_from_str(text, "%Y-%m-%d")?)
}

fn merge(manual: &Value, imported: &Value) -> Checked<(Vec<Value>, i64)> {
    let mut rows: Vec<_> = manual.as_array().into_iter().flatten().collect();
    rows.sort_by_key(|r| r["from"].as_str());
    let mut count = 0;
    let mut effective = Vec::new();
    for period in imported.as_array().into_iter().flatten() {
        let mut cursor = date(&period["from"])?;
        let last = date(&period["to"])?;
        let mut covered = false;
        let mut fragment = |from: NaiveDate, to: NaiveDate| {
            let mut item = period.clone();
            item["from"] = from.to_string().into();
            item["to"] = to.to_string().into();
            item["source"] = "zup".into();
            effective.push(item);
        };
        for row in &rows {
            let from = date(&row["from"])?;
            if from > last {
                break;
            }
            let end = if row["to"].as_str().is_none_or(str::is_empty) {
                last
            } else {
                date(&row["to"])?
            };
            if end < cursor {
                continue;
            }
            if from > cursor {
                fragment(cursor, from.pred_opt().ok_or("invalid absence interval")?);
            }
            count += (end.min(last) - cursor.max(from)).num_days() + 1;
            if end >= last {
                covered = true;
                break;
            }
            cursor = end.succ_opt().ok_or("invalid absence interval")?;
        }
        if !covered {
            fragment(cursor, last);
        }
    }
    Ok((effective, count))
}

pub(super) fn apply(
    db: &Connection,
    cfg: &Value,
    people: &mut [Value],
    editor: bool,
) -> Checked<Option<Value>> {
    if !enabled(cfg) {
        return Ok(None);
    }
    let state = db
        .query_row(
            "SELECT checked,updated,error,info FROM zup_absence_sync WHERE id=1 AND source=?",
            [cfg["zup_absence_source"].as_str()],
            |r| {
                Ok((
                    r.get::<_, Option<String>>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<String>>(2)?,
                    r.get::<_, Option<String>>(3)?,
                ))
            },
        )
        .optional()?;
    let Some((checked, updated, error, info)) = state else {
        return Ok(Some(json!({"updated":null,"error":null})));
    };
    let mut meta: Value =
        serde_json::from_str(info.as_deref().filter(|s| !s.is_empty()).unwrap_or("{}"))?;
    if !meta.is_object() {
        return Err("invalid absence metadata".into());
    }
    meta["checked"] = checked.into();
    meta["updated"] = updated.into();
    meta["error"] = error.into();
    let mut query =
        db.prepare("SELECT payload FROM zup_absence_profiles WHERE login=? AND profile=?")?;
    for person in people {
        let params = rusqlite::params![person["login"].as_str(), profile(person)];
        let raw = query
            .query_row(params, |r| r.get::<_, String>(0))
            .optional()?;
        let mut data = match raw {
            Some(data) => serde_json::from_str(&data)?,
            None => json!({"status":"pending","periods":[],"warnings":0}),
        };
        if !data["periods"].is_array() {
            return Err("invalid absence profile".into());
        }
        let (imported, overlap) = merge(&person["absences"], &data["periods"])?;
        if editor {
            data["overlap_days"] = overlap.into();
            person["zup_absences"] = data;
        } else if !imported.is_empty() {
            let mut periods = person["absences"].as_array().cloned().unwrap_or_default();
            periods.extend(imported);
            periods.sort_by(|a, b| a["from"].as_str().cmp(&b["from"].as_str()));
            person["absences"] = Value::Array(periods);
        }
    }
    Ok(Some(meta))
}

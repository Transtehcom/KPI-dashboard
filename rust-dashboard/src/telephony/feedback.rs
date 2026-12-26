//! Fetch feedback only for audible calls. Even a department listener may see
//! only their own comments. Rechecks are joined by both call and author.
use super::*;
use rusqlite::params_from_iter;
use std::collections::HashMap;

fn reviews(
    v: &View<'_>,
    filter: &str,
    args: &[&str],
) -> Checked<HashMap<(String, String), Vec<Value>>> {
    let mut statement = v.db.prepare(&format!(
        "SELECT r.record,r.id,r.author,r.revision,r.status,r.created,r.finished,r.error,j.model,
                r.feedback,r.review,r.pii FROM call_feedback_rechecks r
         LEFT JOIN call_processing_jobs j ON j.id=r.id
         WHERE {filter} ORDER BY r.created DESC,r.rowid DESC"
    ))?;
    let mut rows = statement.query(params_from_iter(args))?;
    let mut result = HashMap::<(String, String), Vec<Value>>::new();
    while let Some(row) = rows.next()? {
        let mut item = fields(
            row,
            &[
                "id", "author", "revision", "status", "created", "finished", "error", "model",
            ],
        )?;
        let raw = row
            .get_ref("review")?
            .as_str_or_null()?
            .filter(|s| !s.is_empty())
            .unwrap_or("{}");
        let mut review: Value = serde_json::from_str(raw)?;
        transcript::restore(&mut review, row.get_ref("pii")?.as_str_or_null()?)?;
        let source: Value = serde_json::from_str(row.get_ref("feedback")?.as_str()?)?;
        item["source_comment"] = source["comment"].clone();
        for key in ["findings", "changed_fields"] {
            item[key] = review.get(key).cloned().unwrap_or_else(|| json!([]));
        }
        let key = (row.get("record")?, row.get("author")?);
        result.entry(key).or_default().push(item);
    }
    Ok(result)
}

fn decode(row: &rusqlite::Row<'_>) -> Checked<Value> {
    let mut item = fields(
        row,
        &[
            "record",
            "author",
            "rating",
            "comment",
            "criteria",
            "updated",
            "revision",
            "resolved_by",
            "resolved_at",
            "resolution",
        ],
    )?;
    item["criteria"] = serde_json::from_str(row.get_ref("criteria")?.as_str()?)?;
    item["status"] = if item["rating"] == 5 {
        "accepted"
    } else if access::truthy(&item["resolved_at"]) {
        "resolved"
    } else {
        "pending"
    }
    .into();
    Ok(item)
}

pub(super) fn get(v: &View<'_>, record: &str, author: &str) -> Checked<Value> {
    let mut query =
        v.db.prepare("SELECT * FROM call_feedback WHERE record=? AND author=?")?;
    let mut rows = query.query([record, author])?;
    match rows.next()? {
        Some(row) => decode(row),
        None => Ok(Value::Null),
    }
}

pub(super) fn attach(v: &View<'_>, calls: &mut [Value]) -> Checked<()> {
    for chunk in calls.chunks_mut(500) {
        let mut indices = HashMap::new();
        for (i, item) in chunk.iter().enumerate() {
            if item["can_listen"] == true {
                let key = item["id"].as_str().ok_or("missing record id")?.to_owned();
                indices.insert(key, i);
            }
        }
        if indices.is_empty() {
            continue;
        }
        let mut args: Vec<_> = indices.keys().map(String::as_str).collect();
        let placeholders = std::iter::repeat_n("?", args.len())
            .collect::<Vec<_>>()
            .join(",");
        let mut filter = format!("r.record IN ({placeholders})");
        if !admin(v) {
            filter.push_str(" AND r.author=?");
            args.push(v.me["login"].as_str().ok_or("missing viewer")?);
        }
        let mut reviews = reviews(v, &filter, &args)?;
        let mut statement = v.db.prepare(&format!(
            "SELECT r.record,r.author,r.rating,r.comment,r.criteria,r.updated,r.revision,
                    r.resolved_by,r.resolved_at,r.resolution
             FROM call_feedback r WHERE {filter} ORDER BY r.updated DESC"
        ))?;
        let mut rows = statement.query(params_from_iter(&args))?;
        while let Some(row) = rows.next()? {
            let mut item = decode(row)?;
            item["author_name"] = person_name(v.cfg, &item["author"]);
            let key: (String, String) = (row.get("record")?, row.get("author")?);
            let index = *indices.get(&key.0).ok_or("out of scope feedback")?;
            item["rechecks"] = Value::Array(reviews.remove(&key).unwrap_or_default());
            chunk[index]["feedback"]
                .as_array_mut()
                .ok_or("missing feedback")?
                .push(item);
        }
    }
    Ok(())
}

//! Document drill-down starts from the same observation and department as
//! the panel. A historical owner alone must not grant access to today's record.
use super::*;
use rusqlite::{params, OptionalExtension};

pub(super) struct Scope {
    pub source: &'static str,
    pub cutoff: Time,
    pub roster: Option<String>,
    pub allowed: Option<String>,
}

impl Scope {
    pub(super) fn new(
        db: &Connection,
        staff: &Staff<'_>,
        source: &'static str,
        cutoff: Time,
    ) -> Result<Self> {
        if staff.manager {
            return Ok(Self {
                source,
                cutoff,
                roster: None,
                allowed: None,
            });
        }
        let roster = serde_json::to_string(&staff.by_login.keys().collect::<Vec<_>>())?;
        let mut query=db.prepare("SELECT entity_id FROM operations_snapshots WHERE id IN (
            SELECT id FROM (SELECT id,ROW_NUMBER() OVER(
              PARTITION BY entity_id ORDER BY observed_at DESC,id DESC) AS position
              FROM operations_snapshots WHERE source=?1 AND observed_at<=?2) WHERE position=1)
            AND deleted=0 AND (
              json_extract(COALESCE(summary,payload),'$.owner') IN (SELECT value FROM json_each(?3))
              OR json_extract(COALESCE(summary,payload),'$.sales_owner') IN (SELECT value FROM json_each(?3)))")?;
        let ids = query
            .query_map(params![source, full_stamp(cutoff), roster], |r| {
                r.get::<_, String>(0)
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(Self {
            source,
            cutoff,
            roster: Some(roster),
            allowed: Some(serde_json::to_string(&ids)?),
        })
    }

    fn history(&self, db: &Connection, id: &str) -> Result<Vec<Value>> {
        let mut stmt=db.prepare(
            "SELECT observed_at,payload FROM operations_snapshots
             WHERE source=?1 AND entity_id=?2 AND observed_at<=?3 AND deleted=0 AND
               (?4 IS NULL OR json_extract(COALESCE(summary,payload),'$.owner') IN (SELECT value FROM json_each(?4))
                OR json_extract(COALESCE(summary,payload),'$.sales_owner') IN (SELECT value FROM json_each(?4)))
             ORDER BY observed_at,id")?;
        let mut cursor = stmt.query(params![
            self.source,
            id,
            full_stamp(self.cutoff),
            self.roster
        ])?;
        let mut history = Vec::new();
        while let Some(row) = cursor.next()? {
            let record: Value = serde_json::from_slice(row.get_ref(1)?.as_bytes()?)?;
            history.push(json!({"observed_at":row.get_ref(0)?.as_str()?,"status":record["status"],"due":record["due"],"owner":record["owner"]}));
        }
        Ok(history)
    }

    fn events(&self, db: &Connection, id: &str) -> Result<Vec<Value>> {
        let mut stmt = db.prepare(
            "SELECT observed_at,payload FROM operations_events WHERE id IN (
               SELECT id FROM (SELECT id, ROW_NUMBER() OVER(
                    PARTITION BY event_id ORDER BY observed_at DESC,id DESC) position
                    FROM operations_events WHERE source=?1 AND observed_at<=?2
                    AND (?3 IS NULL OR entity_id IN (SELECT value FROM json_each(?3))))
               WHERE position=1) AND entity_id=?4 AND event_at<=?5 ORDER BY id",
        )?;
        let mut cursor = stmt.query(params![
            self.source,
            stamp(self.cutoff),
            self.allowed,
            id,
            full_stamp(self.cutoff)
        ])?;
        let mut result = Vec::new();
        while let Some(r) = cursor.next()? {
            let mut event: Value = serde_json::from_slice(r.get_ref(1)?.as_bytes()?)?;
            if !event.is_object() || event["entity_id"] != id {
                return Err("invalid event target".into());
            }
            event["_observed_at"] = r.get_ref(0)?.as_str()?.into();
            result.push(event);
        }
        Ok(result)
    }
}

pub(super) fn latest(
    db: &Connection,
    staff: &Staff<'_>,
    source: &str,
    id: &str,
    cutoff: Option<Time>,
) -> Result<Option<Value>> {
    let mut stmt=db.prepare(
        "SELECT observed_at,deleted,payload,CASE WHEN ?4 THEN NULL ELSE summary END
         FROM operations_snapshots WHERE source=?1 AND entity_id=?2 AND (?3 IS NULL OR observed_at<=?3)
         ORDER BY observed_at DESC,id DESC LIMIT 1")?;
    let mut rows = stmt.query(params![source, id, cutoff.map(full_stamp), staff.manager])?;
    let Some(row) = rows.next()? else {
        return Ok(None);
    };
    if row.get::<_, bool>(1)? {
        return Ok(None);
    }
    let mut record: Value = serde_json::from_slice(row.get_ref(2)?.as_bytes()?)?;
    if !record.is_object() || record["id"] != id {
        return Err("invalid identity".into());
    }
    let summary: Option<Value> = row
        .get_ref(3)?
        .as_str_or_null()?
        .map(serde_json::from_str)
        .transpose()?;
    if !staff.can_read(summary.as_ref().unwrap_or(&record)) {
        return Ok(None);
    }
    storage::normalize(&mut record);
    record["_source"] = source.into();
    record["_observed_at"] = row.get_ref(0)?.as_str()?.into();
    Ok(Some(record))
}

fn document(db: &Connection, scope: &Scope, staff: &Staff<'_>, mut row: Value) -> Result<Response> {
    let id = scalar(&row["id"]);
    let history = scope.history(db, &id)?;
    let first = history.iter().find_map(|r| deadline(&r["due"]));
    let events = scope.events(db, &id)?;
    let approvals = storage::Decisions::read(db, scope.cutoff)?;
    let observed: Option<String> = db
        .query_row(
            "SELECT observed_at FROM operations_source_history WHERE source=?1 AND observed_at<=?2
         AND success ORDER BY observed_at DESC,id DESC LIMIT 1",
            params![scope.source, full_stamp(scope.cutoff)],
            |r| r.get(0),
        )
        .optional()?;
    let asof = observed
        .as_deref()
        .and_then(local_time)
        .unwrap_or(scope.cutoff)
        .min(scope.cutoff);
    let source_closed = row["closed_at"].clone();
    records::prepare(
        &mut row,
        events.iter(),
        asof,
        staff,
        first,
        approvals.due.get(&id),
        true,
    );
    if row["kind"] == "supply" {
        let index = quotes::Index::new(db, scope, array(&row["items"]), &id)?;
        quotes::enrich(&mut row, &index, approvals.scope.get(&id));
        comparison::attach(db, scope, &mut row, &source_closed)?;
    }
    row["events"] = Value::Array(events.clone());
    let mut out = json!({});
    out["document"] = row;
    out["history"] = Value::Array(history);
    out["events"] = Value::Array(events);
    Ok((200, out))
}

fn param(v: &View<'_>, key: &str) -> String {
    if v.method == "POST" && truth(&v.body[key]) {
        scalar(&v.body[key])
    } else {
        query(v, key, "").to_string()
    }
}

pub(super) fn run(v: &View<'_>, staff: &Staff<'_>, f: &Filter<'_>) -> Result<Response> {
    let mut id = param(v, "request_id");
    if id.is_empty() {
        id = query(v, "id", "").to_string()
    }
    let mut found = None;
    for source in SOURCES {
        if let Some(record) = latest(v.db, staff, source, &id, Some(f.cutoff))? {
            found = Some((source, record));
            break;
        }
    }
    let Some((source, mut record)) = found else {
        return Ok(error(404, "Документ не найден в выбранном срезе"));
    };
    if !staff.manager
        && !matches!(
            text(&record["kind"]),
            "tender" | "kp" | "order" | "crm_deal" | "crm_lead" | "supply"
        )
    {
        let data = storage::read(v.db, staff, f)?;
        let report = aggregate::build(data, staff, f)?;
        let linked = array(&report["records"])
            .iter()
            .any(|r| array(&r["documents"]).iter().any(|doc| doc["id"] == id));
        if !linked {
            return Ok(error(404, "Документ отсутствует в отчёте продаж"));
        }
    }
    if v.path == "/api/operations/deadline-approval" {
        return audit::deadline_approval(v, &id);
    }
    let scope = Scope::new(v.db, staff, source, f.cutoff)?;
    if v.path == "/api/operations/document" {
        return document(v.db, &scope, staff, record);
    }
    if v.path == "/api/operations/price-comparison" {
        if record["kind"] != "supply" || record["status"] != "Отработана" {
            return Ok(error(400, "Выберите отработанную заявку снабжения"));
        }
        let closed = record["closed_at"].clone();
        comparison::attach(v.db, &scope, &mut record, &closed)?;
        let items: Vec<_> = array(&record["items"])
            .iter()
            .map(|item| {
                let mut projected = json!({});
                for field in [
                    "name",
                    "title",
                    "unit",
                    "selected_price",
                    "currency",
                    "previous_price",
                    "comparison_note",
                ] {
                    projected[field] = item[field].clone();
                }
                projected
            })
            .collect();
        return Ok((200, json!({"items":items})));
    }
    let item_id = param(v, "item_id");
    let Some(item) = array(&record["items"])
        .iter()
        .find(|row| row["id"] == item_id)
    else {
        return Ok(error(404, "Позиция документа не найдена"));
    };
    if v.path == "/api/operations/item-scope" {
        return audit::scope(v, &id, &item_id);
    }
    let onec;
    let history_scope = if source == "onec" {
        &scope
    } else {
        onec = Scope::new(v.db, staff, "onec", f.cutoff)?;
        &onec
    };
    if v.path == "/api/operations/price-approval" {
        return audit::approve_price(v, staff, history_scope, &id, item);
    }
    let index = quotes::Index::new(v.db, history_scope, std::slice::from_ref(item), &id)?;
    Ok((200, json!({"history":index.history(item)})))
}

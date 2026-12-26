//! Address the most recent version of each entity first, then read the
//! lightweight summaries by rowid. Historical deadlines and sensitive event
//! streams are restricted to entities still visible at the selected cutoff.
use super::*;
use rusqlite::{params, OptionalExtension};

pub(super) struct Coverage {
    pub baseline: Option<Time>,
    pub started: [Option<Time>; 2],
    pub asof: [Option<Time>; 2],
    pub value: Value,
    pub warnings: Vec<String>,
}

impl Coverage {
    fn read(db: &Connection, f: &Filter<'_>) -> Result<Self> {
        let history: Option<String> = db.query_row(
            "SELECT MIN(started_at) FROM operations_sources",
            [],
            |row| row.get(0),
        )?;
        let baseline = history.as_deref().and_then(local_time);
        let available = baseline.is_some_and(|t| t <= f.cutoff);
        let mut warnings = Vec::new();
        match baseline {
            None => warnings.push("История ещё не загружена".to_string()),
            Some(t) if f.first.and_time(chrono::NaiveTime::MIN) < t => {
                warnings.push(format!("История доступна с {}", stamp(t)))
            }
            _ => {}
        }
        let mut sources = json!({});
        let mut queue_asof = json!({});
        let mut started = [None; 2];
        let mut asof = [None; 2];
        let cut = full_stamp(f.cutoff);
        for (i, key) in SOURCES.iter().copied().enumerate() {
            let first: Option<String> = db
                .query_row(
                    "SELECT started_at FROM operations_sources WHERE source=?1",
                    [key],
                    |r| r.get(0),
                )
                .optional()?
                .flatten();
            started[i] = first.as_deref().and_then(local_time);
            let updated: Option<String> = db
                .query_row(
                    "SELECT observed_at FROM operations_source_history
                 WHERE source=?1 AND observed_at<=?2 AND success
                 ORDER BY observed_at DESC,id DESC LIMIT 1",
                    params![key, cut],
                    |r| r.get(0),
                )
                .optional()?;
            let error:Option<String>=db.query_row(
                "SELECT error FROM operations_source_history WHERE source=?1 AND observed_at<=?2
                 ORDER BY observed_at DESC,id DESC LIMIT 1",params![key,cut],|r|r.get(0)).optional()?.flatten();
            let latest = updated.as_deref().and_then(local_time);
            asof[i] = latest.map(|d| seconds(d.min(f.cutoff)));
            let age = latest.map(|d| {
                ((f.cutoff - d).num_microseconds().unwrap_or(i64::MAX).max(0) as f64 / 1e6) / 60.
            });
            let stale = age.is_none_or(|minutes| minutes > 90.);
            if stale {
                warnings.push(format!("Данные {key} устарели"));
            }
            let age = age
                .map(|value| format!("{value:.1}").parse::<f64>())
                .transpose()?;
            sources[key] = json!({"updated_at":updated,"age_minutes":age,"stale":stale,"error":error,"started_at":first});
            queue_asof[key] = json!(asof[i].map(stamp));
        }
        let value = json!({"sources":sources,"available":available,"from":history,"to":stamp(f.cutoff),"queue_asof":queue_asof});
        Ok(Self {
            baseline,
            started,
            asof,
            value,
            warnings,
        })
    }
}

#[derive(Default)]
pub(super) struct Decisions {
    pub due: HashMap<String, Value>,
    pub scope: HashMap<String, HashMap<String, Value>>,
}
impl Decisions {
    pub(super) fn read(db: &Connection, cutoff: Time) -> Result<Self> {
        let mut out = Self::default();
        for row in rows(db,"SELECT * FROM operations_deadline_approval WHERE created_at<=?1 ORDER BY created_at,id",
            [stamp(cutoff)])?{
            out.due.insert(text(&row["request_id"]).to_string(),row);
        }
        for row in rows(
            db,
            "SELECT * FROM operations_item_scope WHERE created_at<=?1 ORDER BY created_at,id",
            [stamp(cutoff)],
        )? {
            out.scope
                .entry(text(&row["request_id"]).to_string())
                .or_default()
                .insert(text(&row["item_id"]).to_string(), row);
        }
        Ok(out)
    }
}

pub(super) struct Snapshot {
    pub coverage: Coverage,
    pub documents: Vec<Value>,
    pub events: HashMap<Value, Value>,
    pub original_due: HashMap<String, Time>,
    pub approvals: Decisions,
}

const OLD_PRICE_MESSAGES:[&str;2]=[
    "Цены поставщиков в заявках ОС указаны без НДС. Дата предложения и валюта не подтверждены. Первоначальные цены доступны справочно.",
    "Предложения ОС не содержат подтверждённых дат предложения, валюты и базы НДС. Первоначальные цены доступны справочно."
];
const PRICE_MESSAGE:&str="Цены поставщиков в заявках ОС указаны в рублях без НДС. Дата предложения не подтверждена. Первоначальные цены доступны справочно.";

pub(super) fn normalize(entity: &mut Value) {
    if entity["kind"] == "source_meta" {
        if let Some(warnings) = entity["warnings"].as_array_mut() {
            for value in warnings {
                if OLD_PRICE_MESSAGES.contains(&text(value)) {
                    *value = Value::from(PRICE_MESSAGE);
                }
            }
        }
        return;
    }
    if entity["kind"] != "supply" || !text(&entity["id"]).starts_with("onec:") {
        return;
    }
    if !truth(&entity["currency"]) {
        entity["currency"] = Value::from("RUB")
    }
    if entity["amount_source"] == "ТаблицаТовары.ЛучшаяСумма" {
        entity["vat_included"] = false.into();
    }
    let currency = entity["currency"].clone();
    if let Some(items) = entity.get_mut("items").and_then(Value::as_array_mut) {
        for item in items {
            if !truth(&item["currency"]) {
                item["currency"] = currency.clone();
            }
            item["vat_included"] = false.into();
            if item.get("offers").is_some() {
                let item_currency = item["currency"].clone();
                if let Some(offers) = item["offers"].as_array_mut() {
                    for offer in offers {
                        if !truth(&offer["currency"]) {
                            offer["currency"] = item_currency.clone();
                        }
                        offer["vat_included"] = false.into();
                    }
                }
            }
        }
    }
}

pub(super) fn read(db: &Connection, staff: &Staff<'_>, filter: &Filter<'_>) -> Result<Snapshot> {
    let coverage = Coverage::read(db, filter)?;
    let mut snapshot = Snapshot {
        coverage,
        documents: Vec::new(),
        events: HashMap::new(),
        original_due: HashMap::new(),
        approvals: Decisions::default(),
    };
    if snapshot.coverage.value["available"] != true {
        return Ok(snapshot);
    }
    snapshot.approvals = Decisions::read(db, filter.cutoff)?;
    for source in SOURCES {
        load_source(db, &mut snapshot, source, staff, filter)?;
    }
    Ok(snapshot)
}

struct Summary {
    items: Option<Vec<supply::ReportItem>>,
    fields: serde_json::Map<String, Value>,
}

// Deserialize the flat columns in one pass. Serde flatten would copy every
// field into an intermediate buffer before building the document map.
impl<'de> serde::Deserialize<'de> for Summary {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        struct Direct;
        impl<'de> serde::de::Visitor<'de> for Direct {
            type Value = Summary;
            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("a report summary")
            }
            fn visit_map<A: serde::de::MapAccess<'de>>(
                self,
                mut source: A,
            ) -> std::result::Result<Summary, A::Error> {
                let mut fields = serde_json::Map::with_capacity(36);
                let mut items = None;
                while let Some(key) = source.next_key::<String>()? {
                    if key == "items" {
                        items = source.next_value()?;
                    } else {
                        fields.insert(key, source.next_value()?);
                    }
                }
                Ok(Summary { items, fields })
            }
        }
        d.deserialize_map(Direct)
    }
}

fn load_source(
    db: &Connection,
    snapshot: &mut Snapshot,
    source: &str,
    staff: &Staff<'_>,
    filter: &Filter<'_>,
) -> Result<()> {
    let cut = full_stamp(filter.cutoff);
    // This first pass is covered by ix_operations_snapshots and does not
    // touch the large JSON payloads. Deleted latest versions still win.
    let mut versions = HashMap::<String, Vec<i64>>::new();
    {
        let mut stmt = db.prepare(
            "SELECT entity_id,id FROM operations_snapshots
            WHERE source=?1 AND observed_at<=?2 ORDER BY entity_id,observed_at,id",
        )?;
        let mut cursor = stmt.query(params![source, cut])?;
        while let Some(row) = cursor.next()? {
            let key = row.get_ref(0)?.as_str()?;
            versions
                .entry(key.to_owned())
                .or_default()
                .push(row.get(1)?);
        }
    }
    let ids: Vec<_> = versions.values_mut().filter_map(Vec::pop).collect();
    let mut previous = Vec::new();
    let mut allowed = HashSet::new();
    let first = snapshot.documents.len();
    let mut pair_candidates = Vec::new();
    {
        let mut stmt=db.prepare(
            "SELECT id,entity_id,observed_at,COALESCE(summary,payload)
             FROM operations_snapshots WHERE id IN (SELECT value FROM json_each(?1)) AND deleted=0 ORDER BY id")?;
        let mut cursor = stmt.query([serde_json::to_string(&ids)?])?;
        while let Some(r) = cursor.next()? {
            let summary: Summary = serde_json::from_slice(r.get_ref(3)?.as_bytes()?)?;
            let items = summary.items.unwrap_or_default();
            let mut entity = Value::Object(summary.fields);
            let key = r.get_ref(1)?.as_str()?;
            if !entity.is_object() || entity["id"] != key {
                return Err("invalid snapshot identity".into());
            }
            if !staff.can_read(&entity) {
                continue;
            }
            if !staff.manager {
                allowed.insert(key.to_owned());
            }
            normalize(&mut entity);
            if entity["kind"] == "source_meta" {
                for w in array(&entity["warnings"]).iter().take(50) {
                    let warning = scalar(w).chars().take(1000).collect::<String>();
                    if !warning.is_empty() && !snapshot.coverage.warnings.contains(&warning) {
                        snapshot.coverage.warnings.push(warning);
                    }
                }
                continue;
            }
            if let Some(ids) = versions.remove(key) {
                previous.extend(ids);
            }
            if !filter.sales()
                && source == "onec"
                && entity["kind"] == "supply"
                && entity["status"] == "Отработана"
                && truth(&entity["closed_at"])
                && !items.is_empty()
            {
                pair_candidates.push(r.get::<_, i64>(0)?);
            }
            entity["_source"] = source.into();
            entity["_observed_at"] = Value::from(r.get_ref(2)?.as_str()?);
            // Once summarized, the full item rows are not part of a panel response.
            if entity["kind"] == "supply" {
                supply::summarize(&mut entity, &items, snapshot.approvals.scope.get(key));
            } else {
                entity["item_count"] = items.len().into();
            }
            snapshot.documents.push(entity);
        }
    }
    if !pair_candidates.is_empty() {
        let pairs = supply::pair_ids(db, &pair_candidates)?;
        for doc in &mut snapshot.documents[first..] {
            if pairs.contains(text(&doc["id"])) {
                doc["has_price_pair"] = true.into();
            }
        }
    }
    if !previous.is_empty() {
        let scope = if staff.manager {
            ""
        } else {
            "AND (json_extract(COALESCE(summary,payload),'$.owner') IN (SELECT value FROM json_each(?2))
             OR json_extract(COALESCE(summary,payload),'$.sales_owner') IN (SELECT value FROM json_each(?2)))"
        };
        let mut stmt=db.prepare(&format!("SELECT entity_id,json_extract(COALESCE(summary,payload),'$.due')
            FROM operations_snapshots WHERE id IN (SELECT value FROM json_each(?1)) AND deleted=0 {scope}
            ORDER BY observed_at,id"))?;
        let mut args = vec![serde_json::to_string(&previous)?];
        if !staff.manager {
            args.push(serde_json::to_string(
                &staff.by_login.keys().collect::<Vec<_>>(),
            )?);
        }
        let mut cursor = stmt.query(rusqlite::params_from_iter(args))?;
        while let Some(row) = cursor.next()? {
            let id = row.get_ref(0)?.as_str()?;
            if snapshot.original_due.contains_key(id) {
                continue;
            }
            if let Some(d) = row.get_ref(1)?.as_str_or_null()?.and_then(local_time) {
                let due = if d.time() == chrono::NaiveTime::MIN {
                    end_of_day(d.date())
                } else {
                    d
                };
                snapshot.original_due.insert(id.to_string(), due);
            }
        }
    }
    for doc in &snapshot.documents[first..] {
        let id = text(&doc["id"]);
        if !snapshot.original_due.contains_key(id) {
            if let Some(due) = deadline(&doc["due"]) {
                snapshot.original_due.insert(id.to_string(), due);
            }
        }
    }
    if !staff.manager && allowed.is_empty() {
        return Ok(());
    }
    let condition = if staff.manager {
        ""
    } else {
        "AND entity_id IN (SELECT value FROM json_each(?4))"
    };
    // The existing source/event/time index is ascending. The last row in
    // each event's history has no successor, including equal-time edits.
    let mut stmt=db.prepare(&format!(
        "SELECT observed_at,payload,event_at FROM operations_events
        WHERE id IN (SELECT id FROM (
            SELECT id,LEAD(id) OVER(PARTITION BY event_id ORDER BY observed_at,id) AS next_id
            FROM operations_events WHERE source=?1 AND observed_at<=?2 {condition}) WHERE next_id IS NULL)
        AND event_at<=?3 ORDER BY id"))?;
    let mut args = vec![source.to_string(), stamp(filter.cutoff), cut];
    if !staff.manager {
        args.push(serde_json::to_string(&allowed)?);
    }
    let first = filter.first.to_string();
    let mut cursor = stmt.query(rusqlite::params_from_iter(args))?;
    while let Some(r) = cursor.next()? {
        let payload = r.get_ref(1)?.as_bytes()?;
        if r.get_ref(2)?.as_str()? < first.as_str() {
            let early: EarlierEvent = serde_json::from_slice(payload)?;
            let Some(moment) = at(&early.at).filter(|&t| t <= filter.cutoff) else {
                continue;
            };
            if moment.date() < filter.first {
                // Earlier actions never appear in the period table. Only
                // submissions and verified transitions can affect its rows.
                if truth(&early.observed_only)
                    || early.kind != "submitted"
                        && (early.time_verified == false
                            || !records::changes_state(&early.kind, &early.status))
                {
                    snapshot.events.remove(&early.id);
                    continue;
                }
                let mut event = json!({"at":stamp(moment)});
                event["id"] = early.id.clone();
                event["entity_id"] = early.entity_id;
                event["kind"] = early.kind;
                event["status"] = early.status;
                event["time_verified"] = early.time_verified;
                snapshot.events.insert(early.id, event);
                continue;
            }
        }
        let mut event: Value = serde_json::from_slice(payload)?;
        let Some(moment) = at(&event["at"]).filter(|&t| t <= filter.cutoff) else {
            continue;
        };
        event["at"] = stamp(moment).into();
        event["_observed_at"] = r.get_ref(0)?.as_str()?.into();
        event["_source"] = source.into();
        snapshot.events.insert(event["id"].clone(), event);
    }
    Ok(())
}

#[derive(Default, serde::Deserialize)]
#[serde(default)]
struct EarlierEvent {
    id: Value,
    entity_id: Value,
    at: Value,
    kind: Value,
    status: Value,
    observed_only: Value,
    time_verified: Value,
}

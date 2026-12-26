//! Compare against the last unambiguous price for the exact item and unit.
//! Nothing is inferred when two suppliers were selected at the same timestamp.
use super::*;
use detail::Scope;
use rusqlite::params;

#[derive(Clone, Eq, PartialEq, Hash)]
struct ItemKey(Value, Value, Value);
fn key(item: &Value) -> ItemKey {
    ItemKey(
        item["item_id"].clone(),
        item["characteristic"].clone(),
        item["unit_id"].clone(),
    )
}

struct Previous {
    number: Value,
    currency: Value,
    vat: Value,
    supplier: Value,
    price: f64,
}

pub(super) fn attach(
    db: &Connection,
    scope: &Scope,
    row: &mut Value,
    closed: &Value,
) -> Result<()> {
    if row["kind"] != "supply"
        || row["status"] != "Отработана"
        || !truth(closed)
        || array(&row["items"]).is_empty()
    {
        return Ok(());
    }
    if scope.source != "onec" {
        return Err("non-1C supply snapshot".into());
    }
    let id = text(&row["id"]);
    let prefix = id.rsplit_once(':').map_or(id, |(key, _)| key);
    let wanted: HashSet<_> = array(&row["items"])
        .iter()
        .filter(|item| truth(&item["item_id"]) && truth(&item["unit_id"]))
        .map(key)
        .collect();
    let prefilter = quotes::Needles::new(wanted.iter().map(|k| &k.0));
    let mut latest = HashMap::<ItemKey, (String, Option<Previous>)>::new();
    if !wanted.is_empty() {
        let mut query=db.prepare("SELECT payload FROM operations_snapshots
            WHERE deleted=0 AND id IN (
              SELECT id FROM (SELECT id,ROW_NUMBER() OVER(PARTITION BY entity_id ORDER BY observed_at DESC,id DESC) position
                FROM operations_snapshots WHERE source='onec' AND entity_id LIKE ?1 AND observed_at<=?2 AND
                (?3 IS NULL OR entity_id IN (SELECT value FROM json_each(?3)))) WHERE position=1)")?;
        let mut records = query.query(params![
            format!("{prefix}:%"),
            full_stamp(scope.cutoff),
            scope.allowed
        ])?;
        while let Some(record) = records.next()? {
            let raw = record.get_ref(0)?.as_bytes()?;
            if !prefilter.accepts(raw) {
                continue;
            }
            let mut doc: Value = serde_json::from_slice(raw)?;
            if doc["status"] != "Отработана"
                || !truth(&doc["closed_at"])
                || text(&doc["closed_at"]) >= text(closed)
                || doc["id"] == id
            {
                continue;
            }
            storage::normalize(&mut doc);
            let at = text(&doc["closed_at"]);
            for item in array(&doc["items"]) {
                let Some(price) = number(&item["selected_price"]).filter(|&p| p > 0.) else {
                    continue;
                };
                if !truth(&item["selected_supplier_id"]) {
                    continue;
                }
                let identity = key(item);
                if !wanted.contains(&identity) {
                    continue;
                }
                let prev = latest.entry(identity).or_default();
                match prev.0.as_str().cmp(at) {
                    std::cmp::Ordering::Less => {
                        *prev = (
                            at.to_owned(),
                            Some(Previous {
                                price,
                                number: doc["number"].clone(),
                                supplier: item["selected_supplier_name"].clone(),
                                currency: item["currency"].clone(),
                                vat: item["vat_included"].clone(),
                            }),
                        );
                    }
                    std::cmp::Ordering::Equal => prev.1 = None,
                    std::cmp::Ordering::Greater => {}
                }
            }
        }
    }
    for item in row["items"].as_array_mut().ok_or("missing supply items")? {
        let Some((at, previous)) = latest.get(&key(item)) else {
            item["comparison_note"] = "Нет предыдущей цены для этой позиции и единицы".into();
            continue;
        };
        let Some(old) = previous else {
            item["comparison_note"] = "Несколько предыдущих цен".into();
            continue;
        };
        let current = number(&item["selected_price"])
            .filter(|p| *p > 0. && truth(&item["selected_supplier_id"]));
        let delta = current
            .filter(|_| {
                truth(&item["currency"])
                    && item["currency"] == old.currency
                    && item["vat_included"].is_boolean()
                    && item["vat_included"] == old.vat
            })
            .map(|amount| amount - old.price);
        let mut info = json!({"number":old.number,"closed_at":at,"supplier":old.supplier,"price":old.price,
            "currency":old.currency,"delta":delta,"percent":delta.map(|d|100.*d/old.price)});
        if let Some(amount) = current.filter(|_| {
            !truth(&item["currency"])
                && !truth(&old.currency)
                && item["vat_included"] == false
                && old.vat == false
        }) {
            info["indicative_delta"] = json!(amount - old.price);
            info["indicative_percent"] = json!(100. * (amount - old.price) / old.price);
        }
        item["previous_price"] = info;
    }
    Ok(())
}

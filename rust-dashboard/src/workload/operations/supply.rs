//! Only the detailed document needs the full quote history. The queue uses
//! stored lightweight items, with support for snapshots recorded before summaries.
use super::*;
use serde::Deserialize;

#[derive(Default)]
pub(super) struct Total {
    sum: f64,
    correction: f64,
    present: bool,
}
impl Total {
    pub fn add(&mut self, v: f64) {
        // Keep the low-order part when adding differently sized amounts.
        let z = self.sum + v;
        self.correction += if self.sum.abs() >= v.abs() {
            (self.sum - z) + v
        } else {
            (v - z) + self.sum
        };
        self.sum = z;
        self.present = true;
    }
    pub fn value(&self, comparable: bool) -> Option<f64> {
        (self.present && comparable).then_some(self.sum + self.correction)
    }
}

/// Parsing each of the line items into an ordered JSON object is expensive.
/// The panel needs only these fields. Full offers are read only for legacy
/// rows that do not have a precomputed summary.
#[derive(Default, Deserialize)]
#[serde(default)]
pub(super) struct ReportItem {
    id: Value,
    quantity: Value,
    currency: Value,
    vat_included: Value,
    selected_supplier_id: Value,
    selected_price: Value,
    has_price: Value,
    offers: Value,
}

pub(super) fn summarize(
    row: &mut Value,
    items: &[ReportItem],
    scope: Option<&HashMap<String, Value>>,
) {
    let onec = text(&row["id"]).starts_with("onec:");
    let vat = Value::Bool(false);
    let mut total = Total::default();
    let mut selected_complete = true;
    let mut required = 0;
    let mut filled = 0;
    let mut basis = None;
    let mut comparable = true;
    for item in items {
        if scope
            .and_then(|m| m.get(text(&item.id)))
            .is_some_and(|s| !truth(&s["included"]))
        {
            continue;
        }
        required += 1;
        let mut selected_price = number(&item.selected_price);
        let mut has_price = truth(&item.has_price);
        if item.has_price.is_null() {
            for offer in array(&item.offers) {
                let Some(price) = number(&offer["price"]).filter(|p| *p > 0.) else {
                    continue;
                };
                has_price = true;
                if truth(&offer["selected"]) || offer["supplier_id"] == item.selected_supplier_id {
                    selected_price = Some(price);
                    break;
                }
            }
        }
        let selected =
            selected_price.filter(|&price| price > 0. && truth(&item.selected_supplier_id));
        if has_price || selected.is_some() {
            filled += 1;
        }
        let current = if onec {
            (otherwise(&item.currency, &row["currency"]), &vat)
        } else {
            (&item.currency, &item.vat_included)
        };
        if current.0.is_null() || current.1.is_null() || basis.is_some_and(|b| b != current) {
            comparable = false
        }
        basis = Some(current);
        if let Some(price) = selected {
            if let Some(quantity) = number(&item.quantity) {
                total.add(price * quantity);
            } else {
                selected_complete = false;
            }
        }
    }
    let count = items.len();
    row["item_count"] = json!(count);
    row["required_count"] = json!(required);
    row["filled_count"] = json!(filled);
    row["readiness"] = json!((required > 0).then(|| filled as f64 / required as f64));
    row["selected_total"] = json!(total.value(comparable && selected_complete));
    row["estimates_loaded"] = false.into();
    row["estimate_total"] = Value::Null;
    row["unestimated_count"] = json!(required - filled);
}

#[derive(Deserialize)]
struct QuoteRow {
    #[serde(default)]
    item_id: Value,
    #[serde(default)]
    characteristic: Value,
    #[serde(default)]
    unit_id: Value,
    #[serde(default)]
    selected_supplier_id: Value,
    #[serde(default)]
    selected_price: Value,
}
#[derive(Deserialize)]
struct HistoricalOrder {
    id: String,
    status: Option<String>,
    closed_at: Option<String>,
    items: Option<Vec<QuoteRow>>,
}

#[derive(Eq, PartialEq, Hash)]
struct Key(Value, Value, Value);

/// Count only uniquely identifiable prior prices. All documents with the same
/// close time see the same prior state. They cannot be one another's predecessor.
pub(super) fn pair_ids(db: &Connection, candidates: &[i64]) -> Result<HashSet<String>> {
    let mut query = db.prepare(
        "SELECT payload FROM operations_snapshots
        WHERE id IN (SELECT value FROM json_each(?1))",
    )?;
    let mut rows = query.query([serde_json::to_string(candidates)?])?;
    let mut history: std::collections::BTreeMap<_, Vec<_>> = Default::default();
    while let Some(row) = rows.next()? {
        let order: HistoricalOrder = serde_json::from_slice(row.get_ref(0)?.as_bytes()?)?;
        let Some((prefix, _)) = order.id.rsplit_once(':') else {
            continue;
        };
        if order.status.as_deref() != Some("Отработана") {
            continue;
        }
        let Some(closed) = order.closed_at.filter(|s| !s.is_empty()) else {
            continue;
        };
        let prices: Vec<_> = order
            .items
            .unwrap_or_default()
            .into_iter()
            .filter(|item| {
                truth(&item.item_id)
                    && truth(&item.unit_id)
                    && number(&item.selected_price).is_some_and(|v| v > 0.)
            })
            .map(|r| {
                (
                    Key(r.item_id, r.characteristic, r.unit_id),
                    truth(&r.selected_supplier_id),
                )
            })
            .collect();
        if !prices.is_empty() {
            history
                .entry((prefix.to_string(), closed))
                .or_default()
                .push((order.id, prices));
        }
    }
    let mut result = HashSet::new();
    let mut last_prefix = String::new();
    let mut latest = HashMap::<Key, usize>::new();
    for ((prefix, _), orders) in history {
        if last_prefix != prefix {
            latest.clear();
            last_prefix = prefix;
        }
        let mut counts = HashMap::<Key, usize>::new();
        for (id, prices) in orders {
            if prices.iter().any(|(key, _)| latest.get(key) == Some(&1)) {
                result.insert(id);
            }
            for (key, selected) in prices {
                if selected {
                    *counts.entry(key).or_default() += 1;
                }
            }
        }
        latest.extend(counts);
    }
    Ok(result)
}

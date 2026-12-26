//! Evidence is retained even for rejected prices. Only the newest eligible
//! offer from each supplier contributes to the estimate.
use super::*;
use detail::Scope;
use regex::bytes::Regex;
use rusqlite::params;
use std::collections::hash_map::Entry;

pub(super) struct Needles(Option<Regex>);
impl Needles {
    /// Skip JSON decoding if none of the requested identifiers occur in the
    /// serialized document. Escaped representations always take the full path.
    pub fn new<'a>(keys: impl Iterator<Item = &'a Value>) -> Self {
        let mut alternatives = vec![r"\\u".to_owned(), r"\\/".to_owned()];
        for key in keys {
            let Some(name) = key.as_str() else {
                return Self(None);
            };
            if name.len() > 512 || alternatives.len() > 512 {
                return Self(None);
            }
            alternatives.push(regex::escape(&Value::from(name).to_string()));
        }
        Self(Regex::new(&alternatives.join("|")).ok())
    }
    pub fn accepts(&self, raw: &[u8]) -> bool {
        self.0.as_ref().is_none_or(|re| re.is_match(raw))
    }
}

#[derive(Hash, Eq, PartialEq)]
struct Key(Value, Value, Value);
fn key(item: &Value) -> Key {
    Key(
        otherwise(&item["nomenclature"], &item["item_id"]).clone(),
        item["characteristic"].clone(),
        item["lot"].clone(),
    )
}
struct Source {
    request: Value,
    item: Value,
    observed: String,
    sequence: i64,
    offer: Value,
}
pub(super) struct Index<'a> {
    request: &'a str,
    cutoff: Time,
    evidence: HashMap<Key, Vec<Source>>,
    approvals: Vec<Value>,
}

impl<'a> Index<'a> {
    pub fn new(db: &Connection, scope: &Scope, items: &[Value], request: &'a str) -> Result<Self> {
        let approvals=rows(db,
            "SELECT * FROM operations_price_approval WHERE request_id=?1 AND created_at<=?2 ORDER BY created_at,id",
            params![request,stamp(scope.cutoff)])?;
        let mut index = Self {
            request,
            cutoff: scope.cutoff,
            evidence: HashMap::new(),
            approvals,
        };
        for id in items.iter().map(key).filter(|k| truth(&k.0)) {
            index.evidence.entry(id).or_default();
        }
        if index.evidence.is_empty() {
            return Ok(index);
        }
        let prefilter = Needles::new(index.evidence.keys().map(|k| &k.0));
        // Iterate rather than ORDER BY the full payload. Sorting only the
        // matched offers avoids materializing all 1C history in a temp table.
        let mut query=db.prepare("SELECT id,observed_at,payload FROM operations_snapshots
            WHERE source=?1 AND observed_at<=?2 AND deleted=0 AND
            (?3 IS NULL OR (entity_id IN (SELECT value FROM json_each(?3))
              AND (json_extract(COALESCE(summary,payload),'$.owner') IN (SELECT value FROM json_each(?4))
                OR json_extract(COALESCE(summary,payload),'$.sales_owner') IN (SELECT value FROM json_each(?4)))))")?;
        let mut cursor = query.query(params![
            scope.source,
            full_stamp(scope.cutoff),
            scope.allowed,
            scope.roster
        ])?;
        while let Some(row) = cursor.next()? {
            let raw = row.get_ref(2)?.as_bytes()?;
            if !prefilter.accepts(raw) {
                continue;
            }
            let mut document: Value = serde_json::from_slice(raw)?;
            storage::normalize(&mut document);
            let request = document["id"].clone();
            let sequence = row.get::<_, i64>(0)?;
            let observed = row.get_ref(1)?.as_str()?;
            if let Some(items) = document["items"].as_array_mut() {
                for item in items {
                    let Some(bucket) = index.evidence.get_mut(&key(item)) else {
                        continue;
                    };
                    let source_id = item["id"].clone();
                    if let Some(offers) = item["offers"].as_array_mut() {
                        for offer in offers.drain(..) {
                            bucket.push(Source {
                                request: request.clone(),
                                item: source_id.clone(),
                                observed: observed.to_owned(),
                                sequence,
                                offer,
                            });
                        }
                    }
                }
            }
        }
        for offers in index.evidence.values_mut() {
            offers.sort_by(|a, b| (&a.observed, a.sequence).cmp(&(&b.observed, b.sequence)));
        }
        Ok(index)
    }

    pub fn history(&self, item: &Value) -> Value {
        let quantity = number(&item["quantity"]);
        let target = audit::signature(item);
        let mut approved = HashMap::new();
        for row in &self.approvals {
            if row["item_id"] == item["id"] && row["target_signature"] == target {
                approved.insert(text(&row["supplier_id"]), row);
            }
        }
        let mut positions = HashMap::new();
        let mut offers = Vec::new();
        for record in self.evidence.get(&key(item)).into_iter().flatten() {
            let mut offer = record.offer.clone();
            let supplier = if truth(&offer["supplier_id"]) {
                scalar(&offer["supplier_id"])
            } else {
                String::new()
            };
            let observed = local_time(&record.observed);
            let offered = at(otherwise(&offer["offered_at"], &offer["quote_date"]));
            let first_seen = at(&offer["first_seen_at"]);
            let initial = offer.get("is_initial").is_none_or(truth);
            let date = offered
                .or(if initial { None } else { first_seen })
                .map(seconds);
            offer["request_id"] = record.request.clone();
            offer["item_id"] = record.item.clone();
            offer["observed_at"] = json!(observed.map(stamp));
            offer["price_date"] = json!(date.map(stamp));
            offer["date_verified"] = offered.is_some().into();
            let mut reasons = Vec::<String>::new();
            if supplier.is_empty() {
                reasons.push("supplier_unknown".into())
            }
            if number(&offer["price"]).is_none_or(|price| price <= 0.) {
                reasons.push("nonpositive_price".into())
            }
            match date {
                None => reasons.push("price_date_unknown".into()),
                Some(d) if d > self.cutoff => reasons.push("future_price".into()),
                Some(d) if (self.cutoff.date() - d.date()).num_days() > 30 => {
                    reasons.push("older_than_30_days".into())
                }
                _ => {}
            }
            if deadline(&offer["valid_until"]).is_some_and(|t| t < self.cutoff) {
                reasons.push("expired".into())
            }
            if observed.is_some_and(|t| t > self.cutoff) {
                reasons.push("not_observed".into())
            }
            for field in ["unit", "currency", "vat_included", "delivery"] {
                let (a, b) = (&offer[field], &item[field]);
                if a.is_null() || a == "" || b.is_null() || b == "" {
                    reasons.push(format!("{field}_unknown"));
                } else if a != b {
                    reasons.push(format!("{field}_mismatch"));
                }
            }
            let lower = number(&offer["quantity_min"]);
            let upper = number(&offer["quantity_max"]);
            let exact = quantity.is_some()
                && quantity == number(&offer["quantity"])
                && lower.is_none()
                && upper.is_none();
            let ranged = quantity
                .zip(lower)
                .zip(upper)
                .is_some_and(|((q, lo), hi)| lo <= q && q <= hi);
            let approval = approved.get(supplier.as_str());
            if !exact && !ranged && approval.is_none() {
                reasons.push("quantity_mismatch".into())
            }
            let own = record.request == self.request && record.item == item["id"];
            let excluded = otherwise(&item["comparison_offer_id"], &item["offer_id"]);
            if own && (excluded.is_null() || excluded == &offer["id"]) {
                reasons.push("own_quote".into())
            }
            offer["eligible"] = reasons.is_empty().into();
            offer["exclusion_reasons"] = json!(reasons);
            offer["approval"] = json!(approval);
            offer["quantity_approved"] = approval.is_some().into();
            let mut id = vec![
                record.request.clone(),
                record.item.clone(),
                offer["id"].clone(),
                supplier.into(),
                offer["price_date"].clone(),
                offer["first_seen_at"].clone(),
            ];
            for field in [
                "price",
                "quantity",
                "unit",
                "currency",
                "vat_included",
                "delivery",
                "valid_until",
                "quantity_min",
                "quantity_max",
            ] {
                id.push(if offer[field].is_null() {
                    "None".into()
                } else {
                    scalar(&offer[field]).into()
                });
            }
            match positions.entry(id) {
                Entry::Occupied(p) => offers[*p.get()] = offer,
                Entry::Vacant(p) => {
                    p.insert(offers.len());
                    offers.push(offer);
                }
            }
        }
        offers.sort_by(|a, b| {
            (text(&a["price_date"]), text(&a["observed_at"]))
                .cmp(&(text(&b["price_date"]), text(&b["observed_at"])))
                .then_with(|| scalar(&a["id"]).cmp(&scalar(&b["id"])))
        });
        let mut latest = HashMap::new();
        for row in &offers {
            if row["eligible"] == true {
                if let Some(price) = number(&row["price"]) {
                    latest.insert(&row["supplier_id"], price);
                }
            }
        }
        let mut prices: Vec<_> = latest.into_values().collect();
        prices.sort_unstable_by(f64::total_cmp);
        let n = prices.len();
        let median = if n == 0 {
            None
        } else if n % 2 == 1 {
            Some(prices[n / 2])
        } else {
            Some((prices[n / 2 - 1] + prices[n / 2]) / 2.)
        };
        let estimate = median.zip(quantity).map(|(price, q)| price * q);
        let amber = n >= 2 && number(&item["selected_price"]).is_some_and(|p| p > prices[n - 1]);
        let mut history = json!({"median":median,"min":prices.first(),"max":prices.last(),"supplier_count":n,
            "estimate":estimate,"amber":amber});
        history["offers"] = Value::Array(offers);
        history
    }
}

pub(super) fn enrich(row: &mut Value, index: &Index<'_>, scope: Option<&HashMap<String, Value>>) {
    let mut items = Vec::new();
    let mut selected_values = supply::Total::default();
    let mut estimates = supply::Total::default();
    let mut complete = true;
    let mut required = 0;
    let mut filled = 0;
    let mut missing = 0;
    let mut bases = HashSet::new();
    for raw in array(&row["items"]) {
        let mut item = raw.clone();
        let decision = scope.and_then(|m| m.get(text(&item["id"])));
        let included = decision.is_none_or(|s| truth(&s["included"]));
        item["request_id"] = row["id"].clone();
        item["scope"] = json!(decision);
        item["included"] = included.into();
        let positive: Vec<_> = array(&item["offers"])
            .iter()
            .filter(|o| number(&o["price"]).is_some_and(|p| p > 0.))
            .collect();
        let mut chosen = positive
            .iter()
            .copied()
            .find(|o| truth(&o["selected"]) || o["supplier_id"] == item["selected_supplier_id"])
            .cloned();
        if chosen.is_none() && truth(&item["selected_supplier_id"]) {
            if let Some(price) = number(&item["selected_price"]).filter(|p| *p > 0.) {
                chosen = Some(json!({"supplier_id":item["selected_supplier_id"],"price":price}));
            }
        }
        let priced = !positive.is_empty() || chosen.is_some();
        item["filled"] = priced.into();
        item["selected_offer"] = chosen.unwrap_or_default();
        item["history"] = index.history(&item);
        item["historical_estimate"] = if priced {
            Value::Null
        } else {
            item["history"]["estimate"].clone()
        };
        if included {
            required += 1;
            filled += usize::from(priced);
            bases.insert((item["currency"].clone(), item["vat_included"].clone()));
            if let Some(price) = number(&item["selected_offer"]["price"]) {
                if let Some(q) = number(&item["quantity"]) {
                    selected_values.add(price * q)
                } else {
                    complete = false
                }
            }
            if let Some(estimate) = number(&item["historical_estimate"]) {
                estimates.add(estimate)
            } else if !priced {
                missing += 1
            }
        }
        items.push(item);
    }
    let comparable = bases.len() <= 1
        && bases
            .iter()
            .all(|(currency, vat)| !currency.is_null() && !vat.is_null());
    row["item_count"] = json!(items.len());
    row["items"] = Value::Array(items);
    row["required_count"] = json!(required);
    row["filled_count"] = json!(filled);
    row["readiness"] = json!((required > 0).then(|| filled as f64 / required as f64));
    row["selected_total"] = json!(selected_values.value(comparable && complete));
    row["estimate_total"] = json!(estimates.value(comparable));
    row["estimates_loaded"] = true.into();
    row["unestimated_count"] = json!(missing);
}

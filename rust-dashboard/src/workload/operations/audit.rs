//! Append-only review decisions. The signature is shared with Python so a
//! change in quantity or supply conditions invalidates a prior comparison.
use super::*;
use detail::Scope;
use rusqlite::params;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::sync::LazyLock;

pub(super) fn casefold(s: &str) -> String {
    // Unicode mappings generated from the reference Python interpreter:
    // {c:c.casefold() for c in map(chr,range(0x110000)) if c.lower()!=c.casefold()}.
    static SPECIAL: LazyLock<HashMap<char, String>> = LazyLock::new(|| {
        serde_json::from_str(include_str!("casefold.json")).expect("Unicode folding table")
    });
    if s.is_ascii() {
        return s.to_ascii_lowercase();
    }
    let mut result = String::with_capacity(s.len());
    for c in s.chars() {
        if let Some(replacement) = SPECIAL.get(&c) {
            result.push_str(replacement)
        } else {
            result.extend(c.to_lowercase());
        }
    }
    result
}

fn canonical(value: &Value) -> String {
    match value {
        Value::Number(n) if n.is_f64() => {
            let repr = format!("{:?}", n.as_f64().unwrap());
            if let Some((mantissa, exponent)) = repr.split_once('e') {
                if let Ok(exp) = exponent.parse::<i32>() {
                    return format!("{mantissa}e{exp:+03}");
                }
            }
            repr
        }
        Value::Array(values) => format!(
            "[{}]",
            values.iter().map(canonical).collect::<Vec<_>>().join(",")
        ),
        Value::Object(object) => {
            let sorted: BTreeMap<_, _> = object.iter().collect();
            let pairs: Vec<_> = sorted
                .into_iter()
                .map(|(k, v)| format!("{}:{}", json!(k), canonical(v)))
                .collect();
            format!("{{{}}}", pairs.join(","))
        }
        _ => value.to_string(),
    }
}

pub(super) fn signature(item: &Value) -> String {
    let mut target = json!({});
    for key in [
        "unit",
        "unit_id",
        "characteristic",
        "drawing",
        "revision",
        "steel",
        "coating",
        "currency",
        "vat_included",
        "delivery",
        "lot",
        "quantity",
        "item_ref",
    ] {
        let value = match key {
            "quantity" => json!(number(&item["quantity"])),
            "item_ref" => otherwise(
                &item["item_ref"],
                otherwise(&item["nomenclature"], &item["item_id"]),
            )
            .clone(),
            _ => item[key].clone(),
        };
        target[key] = if let Some(s) = value.as_str() {
            casefold(&s.split_whitespace().collect::<Vec<_>>().join(" ")).into()
        } else {
            value
        };
    }
    format!("{:x}", Sha256::digest(canonical(&target).as_bytes()))
}

fn valid(request: &str, item: &str, author: &str) -> bool {
    [request, item, author].iter().all(|s| !s.trim().is_empty())
}

fn invalid_identity() -> Response {
    error(400, "Request, item and author are required")
}
fn reason(v: &View<'_>) -> String {
    if truth(&v.body["reason"]) {
        scalar(&v.body["reason"]).trim().to_string()
    } else {
        String::new()
    }
}
pub(super) fn scope(v: &View<'_>, request: &str, item: &str) -> Result<Response> {
    let author = text(&v.me["login"]);
    if !valid(request, item, author) {
        return Ok(invalid_identity());
    }
    let Some(included) = v.body["included"].as_bool() else {
        return Ok(error(400, "Included must be a boolean"));
    };
    let reason = reason(v);
    if !included && reason.is_empty() {
        return Ok(error(400, "An exclusion reason is required"));
    }
    v.db.execute(
        "INSERT INTO operations_item_scope
        (request_id,item_id,included,reason,author,created_at) VALUES(?,?,?,?,?,?)",
        params![request, item, included, reason, author, stamp(v.now)],
    )?;
    Ok((200, json!({"ok":true})))
}
pub(super) fn deadline_approval(v: &View<'_>, request: &str) -> Result<Response> {
    let author = text(&v.me["login"]);
    if !valid(request, request, author) {
        return Ok(invalid_identity());
    }
    let reason = reason(v);
    let Some(due) = deadline(&v.body["due"]).filter(|_| !reason.is_empty()) else {
        return Ok(error(400, "A deadline and approval reason are required"));
    };
    v.db.execute(
        "INSERT INTO operations_deadline_approval
        (request_id,due,reason,author,created_at) VALUES(?,?,?,?,?)",
        params![request, stamp(due), reason, author, stamp(v.now)],
    )?;
    Ok((200, json!({"ok":true})))
}

pub(super) fn approve_price(
    v: &View<'_>,
    staff: &Staff<'_>,
    scope: &Scope,
    request: &str,
    item: &Value,
) -> Result<Response> {
    let author = text(&v.me["login"]);
    let id = text(&item["id"]);
    let supplier = if truth(&v.body["supplier_id"]) {
        scalar(&v.body["supplier_id"])
    } else {
        String::new()
    };
    let offered = |offer: &Value| {
        let value = &offer["supplier_id"];
        if value.is_null() {
            supplier == "None"
        } else {
            scalar(value) == supplier
        }
    };
    if !array(&item["offers"]).iter().any(offered) {
        let index = quotes::Index::new(v.db, scope, std::slice::from_ref(item), request)?;
        if !array(&index.history(item)["offers"]).iter().any(offered) {
            return Ok(error(404, "Предложение поставщика не найдено"));
        }
    }
    if !valid(request, id, author) {
        return Ok(invalid_identity());
    }
    if supplier.trim().is_empty() {
        return Ok(error(400, "Supplier is required"));
    }
    let current = detail::latest(v.db, staff, "onec", request, None)?;
    let Some(target) = current
        .as_ref()
        .filter(|row| row["kind"] == "supply")
        .and_then(|row| array(&row["items"]).iter().find(|row| row["id"] == id))
    else {
        return Ok(error(400, "Current supply request item was not found"));
    };
    if number(&target["quantity"]).is_none_or(|q| q <= 0.) {
        return Ok(error(400, "A positive target quantity is required"));
    }
    v.db.execute(
        "INSERT INTO operations_price_approval
        (request_id,item_id,supplier_id,author,created_at,target_signature) VALUES(?,?,?,?,?,?)",
        params![
            request,
            id,
            supplier,
            author,
            stamp(v.now),
            signature(target)
        ],
    )?;
    Ok((200, json!({"ok":true})))
}

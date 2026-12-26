//! Monthly KPI calculation and projections for the dashboard.

use serde_json::{json, Value};
use std::ffi::{c_char, CString};

pub(crate) mod calendar;
mod call_funnel;
mod reports;
pub(crate) mod score;
pub(crate) mod sources;
pub(crate) use call_funnel::steps_for_call_period;
pub use call_funnel::{activity_data, call_funnel};

/// Static list of available fact reducers. Older worker libraries can still
/// use component scoring when a newly deployed adapter supports more sources.
#[no_mangle]
pub extern "C" fn ttk_kpi_sources() -> *const c_char {
    c"base_development operational_activity tender_operations qualified_leads \
      conversion_tender conversion_kp_tenders conversion_sales supply_funnel gross_profit \
      calendar receivables_overdue receivables_pm tender_receivables exec_discipline \
      logistics_documents logistics_cargo_safety logistics_budget logistics_delivery logistics_request_speed \
      on_time_delivery deferred_payment competitive_purchases".as_ptr()
}

pub fn dispatch(input: &Value) -> Option<Value> {
    match input["op"].as_str()? {
        "rules" => effective_rules(input),
        "compute" => score::compute(input),
        "calendar" => calendar::context(input),
        "trend" => reports::trend(input),
        "year_trend" => reports::year_trend(input),
        "overview" => reports::overview(input),
        _ => None,
    }
}

fn active(item: &Value, month: &str) -> bool {
    item["enabled"] != false
        && !item["from"].as_str().is_some_and(|s| month < s)
        && !item["until"]
            .as_str()
            .is_some_and(|s| !s.is_empty() && month > s)
}

// Keep descriptions and calculation parameters in the original rule objects.
// The index disambiguates two versions of the same KPI with different dates.
fn effective_rules(input: &Value) -> Option<Value> {
    let month = input["month"].as_str()?;
    let mut selected = Vec::new();
    for (index, item) in input["items"].as_array()?.iter().enumerate() {
        if !active(item, month) {
            continue;
        }
        let weight = item["weights"]
            .as_object()
            .and_then(|dates| {
                dates
                    .iter()
                    .filter(|(k, _)| k.as_str() <= month)
                    .max_by_key(|(k, _)| *k)
            })
            .map(|(_, v)| v)
            .unwrap_or(&item["weight"]);
        weight.as_f64()?;
        selected.push(json!({"index":index, "n":selected.len() + 1, "weight":weight}));
    }
    Some(Value::Array(selected))
}

/// Evaluate one request. A null result denotes a malformed or unsupported request.
///
/// # Safety
/// `data` must reference `len` readable bytes until the call returns. Free each
/// non-null result exactly once using [`ttk_kpi_release`].
#[no_mangle]
pub unsafe extern "C" fn ttk_kpi_json(data: *const u8, len: usize) -> *mut c_char {
    if data.is_null() || len == 0 || len > isize::MAX as usize {
        return std::ptr::null_mut();
    }
    std::panic::catch_unwind(|| {
        let bytes = unsafe { std::slice::from_raw_parts(data, len) };
        let input = serde_json::from_slice(bytes).ok()?;
        let output = serde_json::to_vec(&dispatch(&input)?).ok()?;
        Some(CString::new(output).ok()?.into_raw())
    })
    .ok()
    .flatten()
    .unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// Pass null or an unchanged, unreleased pointer returned by [`ttk_kpi_json`].
#[no_mangle]
pub unsafe extern "C" fn ttk_kpi_release(result: *mut c_char) {
    if !result.is_null() {
        drop(unsafe { CString::from_raw(result) });
    }
}

#[cfg(test)]
mod tests;

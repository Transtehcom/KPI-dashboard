//! Logistics targets derived from customer-order links and request histories.
use super::{covered, flag, Review};
use crate::kpi::calendar::day;
use chrono::{DateTime, NaiveDate, NaiveDateTime, TimeDelta};
use serde_json::{json, Value};
use std::collections::HashMap;

// Parse the finite decimal representation, then round in integer units.
// Monetary comparisons use kopecks, including the first rounding before VAT.
pub(crate) fn decimal(v: &Value) -> Option<(i128, i128)> {
    let literal = v
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| v.to_string());
    let s = literal.trim();
    let (mantissa, exponent) = match s.split_once(['e', 'E']) {
        Some((m, e)) => (m, e.parse::<i32>().ok()?),
        None => (s, 0),
    };
    let scale = mantissa
        .split_once('.')
        .map_or(0, |(_, tail)| tail.len() as i32)
        .checked_sub(exponent)?;
    let value = mantissa.replace('.', "").parse::<i128>().ok()?;
    let power = 10_i128.checked_pow(scale.unsigned_abs())?;
    if scale < 0 {
        Some((value.checked_mul(power)?, 1))
    } else {
        Some((value, power))
    }
}

pub(crate) fn round_fraction(n: i128, d: i128) -> Option<i128> {
    if d <= 0 {
        return None;
    }
    Some(n.signum() * (n.checked_abs()?.checked_add(d / 2)? / d))
}

pub(crate) fn cents(v: &Value) -> Option<i128> {
    let (n, d) = decimal(v)?;
    round_fraction(n.checked_mul(100)?, d)
}

pub(crate) fn within_budget(row: &Value, params: &Value) -> Option<bool> {
    let percent = row[7].as_f64().filter(|n| (0.0..=100.0).contains(n))?;
    if percent < 100.0 {
        return Some(false);
    }
    let expected = cents(&row[4])?;
    let actual = cents(&row[5]).or_else(|| {
        let (vat, scale) = decimal(&params["vat_rate"])?;
        round_fraction(cents(&row[6])?.checked_mul(scale)?, scale.checked_add(vat)?)
    })?;
    Some(expected >= actual)
}

fn customer_orders(data: &Value, params: &Value, budget: bool) -> Option<Value> {
    let review = Review::new(&data["review"]);
    let known = covered(data, "logistics_deliveries");
    let asof = day(&data["asof"])?;
    let mut orders = HashMap::new();
    for row in data["rows"].as_array()? {
        // order_key, order_status, plan, actual, expected net, actual net,
        // actual gross, shipment percentage. Latest linked document wins.
        if budget && row[1] != "ТТК_ВЗакуп" {
            continue;
        }
        if let Some(key) = row[0].as_str().filter(|key| !key.is_empty()) {
            orders.insert(key, row);
        }
    }
    let (mut total, mut matched, mut unknown) = (0usize, 0usize, false);
    for (key, row) in orders {
        if review.excluded(key) || (budget && data["inclusions"].get(key).is_some_and(|v| !flag(v)))
        {
            continue;
        }
        let auto = if budget {
            within_budget(row, params)
        } else {
            day(&row[2]).map(|date| day(&row[3]).unwrap_or(asof) <= date)
        };
        match review.resolve(key, auto) {
            Some(true) => matched += 1,
            Some(false) => {}
            None => unknown = true,
        }
        total += 1;
    }
    let mut warnings = Vec::new();
    if !known {
        warnings.push(if budget {
            "Не загружены данные заказов и связи за весь период."
        } else {
            "Не загружены связи и даты заказов клиентов за весь период."
        });
    }
    if unknown {
        warnings.push(if budget {
            "Для расчёта нужны ожидаемая доставка, суммы связанных объектов расчётов и процент отгрузки 1С. Причины ожидания указаны в таблице."
        } else {"Для расчёта KPI заполните конечную дату поставки каждого заказа клиента."});
    }
    let share = (known && total > 0 && !unknown).then(|| matched as f64 / total as f64);
    Some(json!({"components":[{"fact":share,"target":params["target"]}],"warnings":warnings}))
}

pub(crate) fn local_time(value: &Value) -> Option<NaiveDateTime> {
    let s = value.as_str()?.trim();
    if s.starts_with("0001") || s.starts_with("9999") {
        return None;
    }
    if let Ok(instant) = DateTime::parse_from_rfc3339(s) {
        return instant.naive_utc().checked_add_signed(TimeDelta::hours(5));
    }
    s.parse()
        .ok()
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M").ok())
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S%.f").ok())
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M").ok())
        .or_else(|| s.parse::<NaiveDate>().ok()?.and_hms_opt(0, 0, 0))
}

#[derive(Clone, Copy)]
pub(crate) enum Timing {
    Known(bool),
    Pending,
}

pub(crate) fn timing(row: &Value, now: NaiveDateTime, limit: TimeDelta) -> Option<Timing> {
    let events: Vec<Value> = serde_json::from_str(row[2].as_str()?).ok()?;
    let (mut start, mut end) = (None, None);
    for event in events {
        if event.as_array()?.len() != 2 {
            return None;
        }
        match event[0].as_str()? {
            "Поступила" => {
                let at = local_time(&event[1])?;
                start = Some(start.map_or(at, |d: NaiveDateTime| d.min(at)));
            }
            "Отработана" => end = end.max(Some(local_time(&event[1])?)),
            _ => {}
        }
    }
    let start = start.filter(|d| *d <= now)?;
    match end {
        Some(finished) if finished >= start && finished <= now => {
            Some(Timing::Known(finished - start <= limit))
        }
        None if row[1] != "Отработана" => Some(if now - start > limit {
            Timing::Known(false)
        } else {
            Timing::Pending
        }),
        _ => None,
    }
}

fn speed(data: &Value, params: &Value) -> Option<Value> {
    let now = local_time(&data["now"])?;
    let limit = TimeDelta::try_minutes(params["processing_minutes"].as_i64()?)?;
    let known = covered(data, "transport_requests");
    let review = Review::new(&data["review"]);
    let (mut good, mut assessed, mut unknown) = (0i128, 0i128, false);
    for row in data["rows"].as_array()? {
        let id = row[0].as_str()?;
        if review.excluded(id) {
            continue;
        }
        let decision = review
            .decision(id)
            .map(Timing::Known)
            .or_else(|| timing(row, now, limit));
        match decision {
            Some(Timing::Known(ok)) => {
                good += i128::from(ok);
                assessed += 1;
            }
            Some(Timing::Pending) => {}
            None => unknown = true,
        }
    }
    let mut warnings = Vec::new();
    if !known {
        warnings.push("История транспортных заявок загружена не за весь период.");
    }
    if unknown {
        warnings.push(
            "Для части заявок не хватает корректной истории статусов. Расчёт ожидает данных.",
        );
    }
    let share = (known && assessed > 0 && !unknown).then(|| good as f64 / assessed as f64);
    let pct = if share.is_some() {
        let (n, d) = decimal(&params["target"])?;
        let tenths = round_fraction(
            good.checked_mul(d)?.checked_mul(1000)?,
            assessed.checked_mul(n)?,
        )?
        .min(1000);
        Some(round_fraction(tenths, 10)? as f64 / 100.0)
    } else {
        None
    };
    Some(
        json!({"components":[{"fact":share,"target":params["target"],"pct":pct}],"warnings":warnings}),
    )
}

pub(crate) fn calculate(spec: &Value) -> Option<Value> {
    let (data, params) = (&spec["data"], &spec["params"]);
    match spec["code"].as_str()? {
        "logistics_budget" => customer_orders(data, params, true),
        "logistics_delivery" => customer_orders(data, params, false),
        "logistics_request_speed" => speed(data, params),
        _ => None,
    }
}

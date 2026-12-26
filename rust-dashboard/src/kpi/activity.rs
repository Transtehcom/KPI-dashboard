//! Compact activity KPIs. Source rows retain SQLite's (date, id) order.
use super::{flag, Review};
use chrono::{DateTime, NaiveDate, NaiveDateTime, TimeDelta};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};

fn day(s: &str) -> &str {
    s.get(..10).unwrap_or(s)
}

pub(crate) fn timestamp(value: &Value) -> Option<NaiveDateTime> {
    let s = value.as_str()?;
    if s.starts_with("0001") || s.starts_with("9999") {
        return None;
    }
    if let Ok(instant) = DateTime::parse_from_rfc3339(s) {
        return instant.naive_utc().checked_add_signed(TimeDelta::hours(5));
    }
    s.parse()
        .ok()
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M:%S%.f").ok())
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M").ok())
        .or_else(|| NaiveDateTime::parse_from_str(s, "%d.%m.%Y %H:%M:%S").ok())
        .or_else(|| NaiveDateTime::parse_from_str(s, "%d.%m.%Y %H:%M").ok())
        .or_else(|| {
            NaiveDate::parse_from_str(s, "%d.%m.%Y")
                .ok()?
                .and_hms_opt(0, 0, 0)
        })
        .or_else(|| s.parse::<NaiveDate>().ok()?.and_hms_opt(0, 0, 0))
}

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum Step {
    Unknown,
    Missing,
    Overdue,
    Open,
    Completed,
}

#[derive(Clone, Copy)]
struct Followup<'a> {
    id: &'a str,
    created: NaiveDateTime,
    state: Step,
}

type Followups<'a> = HashMap<String, Vec<Followup<'a>>>;

fn followups(data: &Value) -> Option<Followups<'_>> {
    let mut by_company: Followups = HashMap::new();
    if let Some(rows) = data["followups"].as_array() {
        let now = timestamp(&data["now"])?;
        for row in rows {
            // id, created, deadline, completed, moves, override, override baseline, companies.
            let mut moves = i128::from(row[4].as_i64()?);
            if let Some(base) = row[5].as_i64() {
                moves += i128::from(base) - i128::from(row[6].as_i64()?);
            }
            let state = if moves > 5 {
                Step::Overdue
            } else if flag(&row[3]) {
                Step::Completed
            } else if let Some(deadline) = timestamp(&row[2]) {
                if deadline >= now {
                    Step::Open
                } else {
                    Step::Overdue
                }
            } else {
                continue;
            };
            let entry = Followup {
                id: row[0].as_str()?,
                created: timestamp(&row[1])?,
                state,
            };
            let companies: Vec<Value> = serde_json::from_str(row[7].as_str()?).ok()?;
            for company in companies {
                if let Value::String(key) = company {
                    by_company.entry(key).or_default().push(entry);
                }
            }
        }
    }
    Some(by_company)
}

fn followup_status(data: &Value, row: &Value, active: &Followups<'_>) -> Option<Step> {
    if !data["coverage"].is_array() {
        let found = match row[8].as_str().filter(|s| !s.is_empty()) {
            Some(deadline) => deadline >= data["now"].as_str()?,
            None => flag(&row[6]),
        };
        return Some(if found { Step::Open } else { Step::Missing });
    }
    let coverage = &data["coverage"];
    let Some(company) = row[10].as_str() else {
        return Some(Step::Unknown);
    };
    let start = timestamp(&row[9]).or_else(|| timestamp(&row[1]))?;
    if start.date() < coverage[0].as_str()?.parse().ok()?
        || start.date() > coverage[1].as_str()?.parse().ok()?
    {
        return Some(Step::Unknown);
    }
    let Some(targets) = active.get(company) else {
        return Some(Step::Missing);
    };
    let end = start.checked_add_signed(TimeDelta::days(1))?;
    let own = row[11].as_str().unwrap_or("None");
    Some(
        targets
            .iter()
            .filter(|a| a.id != own && start <= a.created && a.created <= end)
            .map(|a| a.state)
            .max()
            .unwrap_or(Step::Missing),
    )
}

pub(crate) struct CallOutcome {
    pub counts: [usize; 5],
    pub summary: Option<Value>,
    pub reviewed: Value,
    pub selected: HashSet<String>,
    pub pending: HashSet<String>,
}

pub(crate) fn select_calls(data: &Value, params: &Value, funnel: bool) -> Option<CallOutcome> {
    let review = Review::new(&data["call_review"]);
    let rows = data["calls"].as_array()?;
    let minimum = data["minimum"].as_i64().unwrap_or(120);
    let since = data["secretary_from"].as_str().filter(|s| !s.is_empty());
    let require_lpr = params["require_lpr"] != false;
    let require_step = params["require_next_step"] != false;
    let unique = params["one_call_per_contact_day"] == true;
    let followups = followups(data)?;
    let mut selected = HashSet::new();
    let mut unresolved = Vec::new();
    let mut selected_ids = HashSet::new();
    let mut pending = Vec::new();
    let mut unknown = HashSet::new();
    let mut overdue = HashSet::new();
    let mut stages: [HashSet<(&str, &str)>; 4] = std::array::from_fn(|_| HashSet::new());
    let (mut count, mut open, mut completed) = (0usize, 0usize, 0usize);
    for row in rows {
        // id, dt, direction, duration, is_lpr, secretary, next_step, contact,
        // deadline, start, company, crm_activity_id, analysis flag, manual flag.
        let id = row[0].as_str()?;
        if review.excluded(id) {
            continue;
        }
        let dt = row[1].as_str()?;
        let key = if unique {
            (
                day(dt),
                row[7].as_str().filter(|s| !s.is_empty()).unwrap_or(id),
            )
        } else {
            ("", id)
        };
        let secretary = if since.is_some_and(|s| dt.get(..7).is_some_and(|m| m >= s)) {
            if row[13].is_null() {
                flag(&row[5]) || flag(&row[12])
            } else {
                flag(&row[13])
            }
        } else {
            flag(&row[5])
        };
        let incoming = matches!(row[2].as_str(), Some("in" | "out"));
        let long = incoming && row[3].as_i64().unwrap_or(0) >= minimum;
        let direct = long && !secretary;
        let qualifies = direct && (!require_lpr || flag(&row[4]));
        if funnel {
            for (bucket, ok) in stages.iter_mut().zip([incoming, long, direct, qualifies]) {
                if ok {
                    bucket.insert(key);
                }
            }
        }
        let state = if !qualifies {
            Step::Missing
        } else if require_step {
            followup_status(data, row, &followups)?
        } else {
            Step::Open
        };
        // Apply uniqueness only after all filters. A manual rejection preserves
        // the representative; an exclusion above allows the next call instead.
        let auto = matches!(state, Step::Completed | Step::Open) && selected.insert(key);
        if state == Step::Unknown && review.decision(id).is_none() {
            unresolved.push(key);
        }
        if funnel {
            if auto {
                selected_ids.insert(id.to_owned());
            }
            if state == Step::Unknown {
                pending.push((key, id));
            }
            match state {
                Step::Completed if auto => completed += 1,
                Step::Open if auto => open += 1,
                Step::Overdue => {
                    overdue.insert(key);
                }
                Step::Unknown => {
                    unknown.insert(key);
                }
                _ => {}
            }
        }
        count += usize::from(review.accepted(id, auto));
    }
    let reviewed = if unresolved.iter().any(|k| !selected.contains(k)) {
        Value::Null
    } else {
        json!(count)
    };
    let counts = [
        stages[0].len(),
        stages[1].len(),
        stages[2].len(),
        stages[3].len(),
        selected.len(),
    ];
    let summary=(funnel && require_step && data["coverage"].is_array()).then(||json!({
        "title":"Зафиксирован следующий шаг = Назначено дело не выполнено + Назначено выполнено",
        "rows":[["Назначено дело не выполнено",open],["Назначено выполнено",completed],
                ["Назначено просрочено",overdue.difference(&selected).count()]],
        "unknown":unknown.difference(&selected).count(),
        "hint":"Дело создано в течение 24 часов после звонка. В последней строке также дела с более чем пятью переносами."
    }));
    Some(CallOutcome {
        counts,
        summary,
        reviewed,
        selected: selected_ids,
        pending: pending
            .into_iter()
            .filter(|(k, _)| !selected.contains(k))
            .map(|(_, id)| id.to_owned())
            .collect(),
    })
}

fn calls(data: &Value, params: &Value) -> Option<Value> {
    Some(select_calls(data, params, false)?.reviewed)
}

fn meetings(data: &Value, same_day: bool) -> Option<usize> {
    let review = Review::new(&data["meeting_review"]);
    let mut count = 0;
    for row in data["meetings"].as_array()? {
        let late = row[5]
            .as_str()
            .is_some_and(|close| day(close) > day(row[1].as_str().unwrap_or_default()));
        let auto = row[2] == "done" && flag(&row[3]) && flag(&row[4]) && !(same_day && late);
        count += usize::from(review.accepted(row[0].as_str()?, auto));
    }
    Some(count)
}

fn organization(value: &Value) -> Option<String> {
    let lower = value.as_str()?.to_lowercase().replace('ё', "е");
    let mut normalized = String::new();
    let mut word = String::new();
    for c in lower.chars().chain(std::iter::once(' ')) {
        if c.is_alphanumeric() || matches!(c, '-' | '_') {
            word.push(c);
            continue;
        }
        if !matches!(
            word.as_str(),
            "ооо"
                | "оао"
                | "зао"
                | "пао"
                | "нао"
                | "ао"
                | "као"
                | "мкп"
                | "муп"
                | "гуп"
                | "фгуп"
                | "фгбу"
                | "ип"
                | "филиал"
                | "ф-л"
                | "корпорация"
        ) {
            normalized.push_str(&word);
        }
        word.clear();
        normalized.push(if "«»\"'“”„.,()".contains(c) {
            ' '
        } else {
            c
        });
    }
    let s = normalized.split_whitespace().collect::<Vec<_>>().join(" ");
    (s.chars().count() >= 3).then(|| format!(" {s} "))
}

pub(crate) fn paired_letters(data: &Value) -> HashMap<String, String> {
    let offers = data["kp"].as_array().map(Vec::as_slice).unwrap_or_default();
    let letters = data["letters"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let review = Review::new(&data["kp_review"]);
    let limit = data["days"].as_i64().unwrap_or(7);
    let mut pairs = HashMap::new();
    let mut used = HashSet::new();
    let candidates: Vec<_> = letters
        .iter()
        .filter_map(|row| {
            let id = row[0].as_str()?;
            if review.excluded(&format!("letter:{id}")) {
                return None;
            }
            Some((
                id,
                organization(&row[2])?,
                day(row[1].as_str()?).parse::<NaiveDate>().ok()?,
            ))
        })
        .collect();
    for row in offers {
        let Some(id) = row[0].as_str() else {
            continue;
        };
        if review.excluded(&format!("kp:{id}")) {
            continue;
        }
        let Some(name) = organization(&row[2]) else {
            continue;
        };
        let Some(date) = row[1]
            .as_str()
            .and_then(|s| day(s).parse::<NaiveDate>().ok())
        else {
            continue;
        };
        // min_by_key keeps the first match on ties (original registry order).
        if let Some((_, letter)) = candidates
            .iter()
            .filter_map(|(id, company, other)| {
                if used.contains(id) || !(name.contains(company) || company.contains(&name)) {
                    return None;
                }
                let gap = (*other - date).num_days().abs();
                (gap <= limit).then_some((gap, *id))
            })
            .min_by_key(|x| x.0)
        {
            pairs.insert(id.to_owned(), letter.to_owned());
            used.insert(letter);
        }
    }
    pairs
}

pub(crate) fn offers(data: &Value, params: &Value, tender: bool) -> Option<Value> {
    let review = Review::new(&data["kp_review"]);
    let offers = data["kp"].as_array()?;
    let letters = data["letters"].as_array()?;
    let union = data["union"] == true;
    let aggregate =
        !union && !tender && params["kp_confirmation"].as_str().unwrap_or("b24") == "b24";
    let journal = tender && data["journal"] == true;
    let known = union || !tender || journal || data["known_outside"] == true;
    let paired = if union {
        paired_letters(data).into_values().collect()
    } else {
        HashSet::new()
    };
    let (mut fixed, mut approved, mut raw_offers, mut raw_letters) =
        (0usize, 0usize, 0usize, 0usize);
    for (prefix, rows) in [("kp", offers), ("letter", letters)] {
        let is_offer = prefix == "kp";
        for row in rows {
            let id = row[0].as_str()?;
            let reference = format!("{prefix}:{id}");
            if review.excluded(&reference) {
                continue;
            }
            if aggregate && review.decision(&reference).is_none() {
                raw_offers += usize::from(is_offer);
                raw_letters += usize::from(!is_offer);
                continue;
            }
            let auto = if union {
                Some(is_offer || !paired.contains(id))
            } else if journal {
                Some(!is_offer)
            } else if is_offer {
                (known || !row[3].is_null()).then(|| flag(&row[3]))
            } else {
                Some(false)
            };
            let Some(chosen) = review.resolve(&reference, auto) else {
                return Some(Value::Null);
            };
            fixed += usize::from(chosen);
            approved += usize::from(chosen && is_offer);
        }
    }
    if !known && offers.is_empty() && fixed == 0 {
        return Some(Value::Null);
    }
    Some(json!(
        fixed + raw_offers.min(raw_letters.saturating_sub(approved))
    ))
}

pub(super) fn calculate(spec: &Value, ctx: &Value) -> Option<Value> {
    let tender = spec["code"] == "base_development";
    let p = &spec["params"];
    let data = &spec["data"];
    let wd = (ctx["wd"].as_i64()? - ctx["days"].as_i64()?).max(0) as f64;
    let call_target = p["result_calls_per_day"].as_f64()? * wd;
    let proposal_target = if tender {
        p["kp_out_of_tender"].as_f64()?
    } else {
        p["kp_per_day"].as_f64()? * wd
    };
    let calls = json!({"fact":calls(data,p)?,"target":call_target});
    let meetings = json!({"fact":meetings(data,!tender && p["meeting_same_day_close"] == true)?,"target":p["meetings_min"]});
    let offers = json!({"fact":offers(data,p,tender)?,"target":proposal_target});
    Some(if tender {
        json!({"components":[calls,meetings,offers]})
    } else {
        json!({"components":[calls,offers,meetings],"aggregation":"equal_mean"})
    })
}

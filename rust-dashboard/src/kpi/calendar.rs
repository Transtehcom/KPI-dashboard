//! Working calendar for monthly targets and overdue balances.
use chrono::{Datelike, Days, Months, NaiveDate, Weekday};
use serde_json::{json, Value};
use std::collections::HashSet;

pub(crate) fn day(value: &Value) -> Option<NaiveDate> {
    let source = value.as_str()?;
    let s = source.get(..10).unwrap_or(source);
    s.parse()
        .ok()
        .or_else(|| NaiveDate::parse_from_str(s, "%d.%m.%Y").ok())
}

fn weekday(date: NaiveDate) -> bool {
    date.weekday().num_days_from_monday() < 5
}

pub(crate) struct Calendar {
    holidays: HashSet<NaiveDate>,
    extra: HashSet<NaiveDate>,
}

impl Calendar {
    pub(crate) fn new(data: &Value) -> Self {
        let dates = |field: &str| {
            data[field]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(day)
                .collect()
        };
        Self {
            holidays: dates("holidays"),
            extra: dates("workdays"),
        }
    }

    pub(crate) fn working(&self, date: NaiveDate) -> bool {
        self.extra.contains(&date) || (weekday(date) && !self.holidays.contains(&date))
    }

    /// Count workdays *after* the due date through payment/statement date.
    /// Whole weeks are constant-time, even for long-running unpaid orders.
    pub(crate) fn between(&self, from: NaiveDate, to: NaiveDate) -> i64 {
        if to <= from {
            return 0;
        }
        let days = (to - from).num_days();
        let wd = i64::from(from.weekday().num_days_from_monday());
        let mut count = days / 7 * 5 + (1..=days % 7).filter(|n| (wd + n) % 7 < 5).count() as i64;
        for &d in &self.holidays {
            if from < d && d <= to && weekday(d) && !self.extra.contains(&d) {
                count -= 1;
            }
        }
        for &d in &self.extra {
            if from < d && d <= to && !weekday(d) {
                count += 1;
            }
        }
        count
    }
}

pub(crate) fn context(input: &Value) -> Option<Value> {
    let month = input["month"].as_str()?;
    let first = format!("{month}-01").parse::<NaiveDate>().ok()?;
    let last = first.checked_add_months(Months::new(1))?.pred_opt()?;
    let today = day(&input["today"])?;
    let asof = today.min(last);
    let calendar = Calendar::new(input);
    let periods: Vec<_> = input["absences"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|row| Some((day(&row[0])?, day(&row[1]).unwrap_or(last))))
        .collect();
    let mut weeks = Vec::new();
    let (mut working, mut elapsed, mut away) = (0, 0, 0);
    let mut date = first;
    while date <= last {
        if date.weekday() == Weekday::Thu {
            weeks.push(date.checked_sub_days(Days::new(3))?);
        }
        if calendar.working(date) {
            working += 1;
            if date <= asof {
                elapsed += 1;
            }
            if periods.iter().any(|&(from, to)| from <= date && date <= to) {
                away += 1;
            }
        }
        date = date.succ_opt()?;
    }
    Some(json!({
        "month":month,"first":first,"last":last,"asof":asof,"wd":working,"wd_elapsed":elapsed,
        "in_progress":first<=today&&today<=last,"future":today<first,"days":away,"weeks":weeks
    }))
}

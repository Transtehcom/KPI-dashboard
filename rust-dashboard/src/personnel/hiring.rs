//! Resolve publications and recruiting tasks using the local project snapshots.
use super::{controls::*, *};
use chrono::Datelike;
use regex::Regex;
use rusqlite::params;
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

fn words(s: &str) -> String {
    s.to_lowercase()
        .replace('ё', "е")
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

fn rank(job: &str, title: &str) -> u8 {
    static PARENS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\([^()]*\)").unwrap());
    let name = words(title);
    if job.is_empty() || name.is_empty() {
        return 0;
    }
    if job == name {
        return 3;
    }
    if !job.contains(' ') {
        return 0;
    }
    if job == words(&PARENS.replace_all(title, " ")) {
        return 2;
    }
    u8::from(format!(" {name} ").contains(&format!(" {job} ")))
}

fn publications(card: &Card<'_>) -> Checked<Vec<Value>> {
    let mut statement = card.v.db.prepare(
        "SELECT vacancy,published,closed,title,city,seen_on FROM hr_publications
         WHERE published<=? ORDER BY published DESC,vacancy",
    )?;
    let rows=statement.query_map([card.last.to_string()],|r|{
        let vacancy:String=r.get(0)?;
        let published:String=r.get(1)?;
        Ok(json!({"vacancy":vacancy,"published":published,"closed":r.get::<_,Option<String>>(2)?,
            "title":r.get::<_,String>(3)?,"city":r.get::<_,String>(4)?,"seen_on":r.get::<_,String>(5)?,
            "key":format!("{vacancy}:{published}")}))
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn resolve(row: &Value, offers: &[Value]) -> Checked<Value> {
    let job = words(text(&row["position"]));
    let hired = text(&row["date"]);
    let choice = row["choice"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("auto");
    let mut ranked = Vec::new();
    for offer in offers {
        let start = text(&offer["published"]);
        if start > hired {
            continue;
        }
        let score = rank(&job, text(&offer["title"]));
        if score > 0 {
            let end = offer["closed"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or(text(&offer["seen_on"]));
            ranked.push((hired <= end, score, start, text(&offer["key"])));
        }
    }
    ranked.sort_unstable_by(|a, b| b.cmp(a));
    let mut best = ranked
        .iter()
        .filter(|(valid, score, _, _)| *valid && *score >= 2);
    let automatic = best.next().map(|r| r.3).filter(|_| best.next().is_none());
    let chosen = if choice == "auto" {
        automatic
    } else {
        Some(choice)
    };
    let offer = chosen.and_then(|key| {
        offers
            .iter()
            .find(|r| r["key"] == key && text(&r["published"]) <= hired)
    });
    let status = if choice == "external" {
        "external"
    } else if choice != "auto" && offer.is_some() {
        "manual"
    } else if offer.is_some() {
        "automatic"
    } else {
        "review"
    };
    let start = offer.map(|r| text(&r["published"]));
    let days = if let Some(date) = start {
        Some((day(hired)? - day(date)?).num_days())
    } else {
        None
    };
    let approved = approval(&row["approved_on"], hired);
    Ok(json!({
        "event":row["event"],"date":hired,"position":row["position"],"choice":choice,"revision":text(&row["revision"]),
        "approved_on":approved.map(|_|&row["approved_on"]),"approval_days":approved,
        "suggested":ranked.iter().map(|r|r.3).collect::<Vec<_>>(),"auto":automatic,
        "selected":offer.map(|r|&r["key"]),"status":status,"days":days,"published":start,"level":row["level"]
    }))
}

fn task_day(raw: &Value) -> Option<&str> {
    let s = raw.as_str()?.get(..10)?;
    let parsed = access::parse_date(s)?;
    (1900..2200).contains(&parsed.year()).then_some(s)
}

fn candidates(card: &Card<'_>, project: &Value) -> Checked<(Option<String>, Vec<Value>)> {
    let (observed, source) = card.feed(project)?;
    let at = observed
        .as_deref()
        .and_then(|s| s.get(..10))
        .unwrap_or_default();
    let mut tasks = Vec::new();
    for task in source {
        if task["status"] == "7" {
            continue;
        }
        let started = task_day(&task["started"]);
        let Some(start) = started
            .or_else(|| task_day(&task["created"]))
            .filter(|&s| s <= at)
        else {
            continue;
        };
        let done = task["status"] == "5";
        let closed = done.then(|| task_day(&task["closed"])).flatten();
        // Keep the historical version string byte-for-byte, including JSON spaces.
        let fields = json!([project, task["id"], task["title"], start, closed, done]);
        let raw = array(&fields)
            .iter()
            .map(Value::to_string)
            .collect::<Vec<_>>()
            .join(", ");
        let version =
            format!("{:x}", Sha256::digest(format!("[{raw}]").as_bytes()))[..24].to_owned();
        tasks.push(json!({"id":task["id"],"title":text(&task["title"]),"start":start,"fallback":started.is_none(),
            "closed":closed,"deadline":task_day(&task["deadline"]),"status":task["status"],
            "url":card.task_url(&task),"version":version}));
    }
    tasks.sort_by(|a, b| {
        (text(&b["start"]), text(&b["id"])).cmp(&(text(&a["start"]), text(&a["id"])))
    });
    Ok((observed, tasks))
}

fn open_searches(
    card: &Card<'_>,
    project: &str,
    stamp: Option<&str>,
    tasks: &mut [Value],
) -> Checked<Value> {
    let Some(s) = stamp.and_then(|s| s.get(..10)) else {
        return Ok(Value::Null);
    };
    let cutoff = day(s)?.min(card.last);
    if cutoff < card.first {
        return Ok(Value::Null);
    }
    let asof = cutoff.to_string();
    let db = card.v.db;
    let mut links=db.prepare(
        "SELECT l.task_choice,h.hired_on,l.approved_on FROM hr_hire_links l JOIN hr_hires h ON h.event=l.event
         WHERE l.emp=? AND l.uid=? AND l.task_choice IS NOT NULL")?;
    let mut linked = HashSet::new();
    let mut later = HashMap::<String, Vec<String>>::new();
    let mut results = links.query(params![card.login, card.uid])?;
    while let Some(row) = results.next()? {
        let key: String = row.get(0)?;
        let hire: String = row.get(1)?;
        if hire <= asof {
            if tasks
                .iter()
                .any(|t| t["id"] == key && text(&t["start"]) <= hire.as_str())
            {
                linked.insert(key);
            }
        } else if let Some(approval) = row
            .get::<_, Option<String>>(2)?
            .filter(|date| *date <= asof)
        {
            later.entry(key).or_default().push(approval);
        }
    }
    let mut saved = db.prepare(
        "SELECT task,dates,updated FROM hr_task_approvals WHERE emp=? AND uid=? AND project=?",
    )?;
    let mut approvals = saved
        .query_map(params![card.login, card.uid, project], |r| {
            Ok((
                r.get::<_, String>(0)?,
                (r.get::<_, String>(1)?, r.get::<_, String>(2)?),
            ))
        })?
        .collect::<rusqlite::Result<HashMap<_, _>>>()?;
    let mut open = Vec::new();
    for task in tasks.iter_mut().rev() {
        let key = text(&task["id"]).to_owned();
        let start = text(&task["start"]);
        let closed = text(&task["closed"]);
        if !linked.contains(&key)
            && start <= asof.as_str()
            && !(task["status"] == "5" && (closed.is_empty() || closed <= asof.as_str()))
        {
            open.push(json!({"id":key,"title":task["title"],"url":task["url"],"start":start,
                "fallback":task["fallback"],"deadline":task["deadline"],"days":(cutoff-day(start)?).num_days()}));
        }
        let (raw, rev) = approvals
            .remove(&key)
            .unwrap_or_else(|| ("[]".to_owned(), String::new()));
        let mut dates: Vec<String> = serde_json::from_str(&raw)?;
        dates.retain(|d| *d <= asof);
        let mut next = later.remove(&key).unwrap_or_default();
        next.sort();
        task["approval_revision"] = rev.into();
        task["approval_dates"] = json!(dates);
        task["later_hire_approvals"] = json!(next);
    }
    Ok(json!({"asof":asof,"rows":open}))
}

fn match_task(row: &Value, tasks: &[Value], unique_day: bool) -> Checked<Value> {
    let hired = text(&row["date"]);
    let choice = row["task_choice"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("auto");
    let mut exact = tasks
        .iter()
        .filter(|t| text(&t["start"]) <= hired && t["closed"] == hired);
    let automatic = exact
        .next()
        .map(|r| text(&r["id"]))
        .filter(|_| unique_day && exact.next().is_none());
    let key = if choice == "auto" {
        automatic
    } else {
        Some(choice)
    };
    let task = key.and_then(|key| {
        tasks
            .iter()
            .find(|t| t["id"] == key && text(&t["start"]) <= hired)
    });
    let start = task.map(|t| text(&t["start"]));
    let closed = task.and_then(|t| t["closed"].as_str());
    let days = if let Some(d) = start {
        Some((day(hired)? - day(d)?).num_days())
    } else {
        None
    };
    let difference = if let Some(d) = closed {
        Some((day(d)? - day(hired)?).num_days())
    } else {
        None
    };
    let version = task.map(|t| text(&t["version"])).unwrap_or_default();
    let confirmed = task.is_some()
        && (difference == Some(0) || (choice != "auto" && row["confirmed_version"] == version));
    Ok(
        json!({"choice":choice,"automatic":automatic,"selected":task.map(|t|&t["id"]),"start":start,
        "closed":closed,"days":days,"difference":difference,"confirmed":confirmed,
        "needs_confirmation":task.is_some()&&!confirmed,"version":version}),
    )
}

fn hires(card: &Card<'_>) -> Checked<Vec<Value>> {
    let mut query=card.v.db.prepare(
        "SELECT h.event,h.hired_on,h.position,l.choice,l.updated,l.approved_on,l.task_choice,l.confirmed_version,l.level
         FROM hr_hires h LEFT JOIN hr_hire_links l ON l.event=h.event AND l.emp=? AND l.uid=?
         WHERE h.hired_on BETWEEN ? AND ? ORDER BY h.hired_on,h.position,h.event"
    )?;
    let rows = query.query_map(
        params![
            card.login,
            card.uid,
            card.first.to_string(),
            card.last.to_string()
        ],
        |r| {
            let field = |i: usize| r.get::<_, Option<String>>(i);
            Ok(
                json!({"event":field(0)?,"date":field(1)?,"position":field(2)?,"choice":field(3)?,
            "revision":field(4)?,"approved_on":field(5)?,"task_choice":field(6)?,
            "confirmed_version":field(7)?,"level":field(8)?}),
            )
        },
    )?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

fn mean(values: &[i64]) -> Option<f64> {
    (!values.is_empty()).then(|| values.iter().sum::<i64>() as f64 / values.len() as f64)
}

pub(super) fn report(card: &Card<'_>, expected: Option<i64>, details: bool) -> Checked<Value> {
    let params = card.params("hr_vacancy_time")?;
    let project = id(&params["project_id"]);
    let review = card.review("hr_vacancy_time", "hire")?;
    let mut hires = hires(card)?;
    let valid = expected == Some(hires.len() as i64);
    if !valid {
        hires.clear();
    }
    let mut offers = if hires.is_empty() {
        Vec::new()
    } else {
        publications(card)?
    };
    let (stamp, mut tasks) = candidates(card, &params["project_id"])?;
    let mut by_date = HashMap::<&str, usize>::new();
    for row in &hires {
        if !review.excluded.contains(text(&row["event"])) {
            *by_date.entry(text(&row["date"])).or_default() += 1;
        }
    }
    let mut rows = Vec::new();
    let mut reviews = Vec::new();
    let mut durations = Vec::new();
    let mut task_days = Vec::new();
    let (mut on_time, mut unresolved, mut missing_levels, mut missing_links, mut rejected) =
        (0, 0, 0, 0, 0);
    let (mut opened, mut consistent, mut different) = (0, 0, 0);
    for (index, hire) in hires.iter().enumerate() {
        let mut row = resolve(hire, &offers)?;
        let task = match_task(hire, &tasks, by_date.get(text(&hire["date"])) == Some(&1))?;
        let (start, days, source) = if !row["days"].is_null() {
            (&row["published"], row["days"].as_i64(), Some("hh"))
        } else if !task["selected"].is_null() {
            let fallback = tasks
                .iter()
                .any(|t| t["id"] == task["selected"] && t["fallback"] == true);
            (
                &task["start"],
                task["days"].as_i64(),
                Some(if fallback { "created" } else { "started" }),
            )
        } else {
            (&Value::Null, None, None)
        };
        row["kpi_start"] = start.clone();
        row["kpi_days"] = days.into();
        row["kpi_source"] = source.into();
        let max = params["levels"][text(&row["level"])]["max"].as_i64();
        let late = days.zip(max).map(|(d, limit)| (d - limit).max(0));
        row["late_days"] = late.into();
        row["on_time"] = late.map(|n| n == 0).into();
        let ready = source == Some("hh") || task["confirmed"] == true;
        let key = text(&row["event"]);
        let counted = ready && review.choose(key, true) && late.is_some();
        if !details {
            reviews.push(review.row(
                "hire",
                key,
                format!("Приём № {}", index + 1),
                ready.then_some(true),
                counted,
            ));
        }
        if review.excluded.contains(key) {
            continue;
        }
        missing_levels += i64::from(max.is_none());
        missing_links += i64::from(!ready);
        rejected += i64::from(review.values.get(key) == Some(&0));
        if counted {
            if let Some(n) = task["days"].as_i64().filter(|_| task["confirmed"] == true) {
                task_days.push(n);
            }
            if let Some(n) = days {
                durations.push(n);
            }
            on_time += usize::from(late == Some(0));
        } else {
            unresolved += 1;
        }
        if !task["selected"].is_null() {
            match task["difference"].as_i64() {
                None => opened += 1,
                Some(0) => consistent += 1,
                _ => different += 1,
            }
        }
        row["recruitment"] = task;
        rows.push(row);
    }
    let mut result = json!({"project":project,"project_title":params["project_title"],"tasks_asof":stamp,
        "task_mean":mean(&task_days),"kpi_mean":mean(&durations),"on_time":on_time,"late":durations.len()-on_time,
        "missing_levels":missing_levels,"missing_links":missing_links,"rejected":rejected,"counted":durations.len(),
        "unresolved":unresolved,"open_count":opened,"matched_dates":consistent,"mismatches":different});
    if details {
        let staff = card.probation()?;
        let names = array(&staff["rows"])
            .iter()
            .map(|row| (text(&row["event"]), text(&row["name"])))
            .collect::<HashMap<_, _>>();
        for row in &mut rows {
            row["name"] = names
                .get(text(&row["event"]))
                .copied()
                .unwrap_or_default()
                .into();
        }
        let latest = rows
            .iter()
            .map(|r| text(&r["date"]))
            .max()
            .unwrap_or_default();
        offers.retain(|offer| text(&offer["published"]) <= latest);
        result["levels"] = params["levels"].clone();
        result["open_searches"] = open_searches(card, &project, stamp.as_deref(), &mut tasks)?;
        result["tasks"] = Value::Array(tasks);
    } else {
        result["review_rows"] = Value::Array(reviews);
    }
    let counts = |kind: &str| rows.iter().filter(|r| r["status"] == kind).count();
    let days: Vec<_> = rows.iter().filter_map(|r| r["days"].as_i64()).collect();
    let approvals: Vec<_> = rows
        .iter()
        .filter_map(|r| r["approval_days"].as_i64())
        .collect();
    result["complete"] = valid.into();
    result["total"] = if valid {
        rows.len().into()
    } else {
        expected.into()
    };
    result["matched"] = days.len().into();
    result["pending"] = counts("review").into();
    result["approved"] = approvals.len().into();
    result["missing_approvals"] = (rows.len() - approvals.len()).into();
    result["approval_mean"] = mean(&approvals).into();
    for status in ["automatic", "manual", "external"] {
        result[status] = counts(status).into();
    }
    result["days"] = days.iter().sum::<i64>().into();
    result["mean"] = mean(&days).into();
    if details {
        result["rows"] = Value::Array(rows);
        result["offers"] = Value::Array(offers);
    }
    Ok(result)
}

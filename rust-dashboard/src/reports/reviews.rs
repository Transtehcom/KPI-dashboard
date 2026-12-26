//! Exclusions are local and reversible. A legacy invoice may have two criterion rows.
use super::*;

pub fn paired(code: &str, kind: &str) -> bool {
    code == "receivables_pm" && matches!(kind, "payment_on_time" | "sale_due")
}
pub fn hr(kind: &str) -> bool {
    matches!(kind, "hire" | "trial" | "productivity")
}
fn removed_at(text: &str) -> Option<String> {
    use chrono::{DateTime, FixedOffset, NaiveDateTime, Utc};
    let instant = DateTime::parse_from_rfc3339(text)
        .map(|d| d.with_timezone(&Utc))
        .ok()
        .or_else(|| {
            NaiveDateTime::parse_from_str(text, "%Y-%m-%d %H:%M:%S%.f")
                .or_else(|_| text.parse::<NaiveDateTime>())
                .ok()
                .or_else(|| ttk_dashboard::access::parse_date(text)?.and_hms_opt(0, 0, 0))
                .map(|d| d.and_utc())
        })?;
    Some(
        instant
            .with_timezone(&FixedOffset::east_opt(5 * 3600)?)
            .to_rfc3339_opts(chrono::SecondsFormat::Secs, false),
    )
}

pub fn listing(v: &View<'_>) -> Option<Reply> {
    if v.me["role"] != "manager" {
        return Some(Ok((
            403,
            json!({"error":"Удалённые записи доступны администратору."}),
        )));
    }
    let login = q(v, "login");
    let Some(emp) = roster(v).find(|e| e["login"] == login && yes(&e["position"])) else {
        return Some(Ok((400, json!({"error":"Сотрудник не найден"}))));
    };
    let current = v.now.format("%Y-%m").to_string();
    let month = if q(v, "month").is_empty() {
        &current
    } else {
        q(v, "month")
    };
    let tx = v.db.unchecked_transaction().ok()?;
    let list = rows(
        v.db,
        "SELECT code,kind,ref,updated,author,label FROM kpi_exclusions
                WHERE emp=? AND month=? ORDER BY updated DESC,code,ref,kind",
        [login, month],
    )
    .ok()?;
    let mut records = vec![];
    if !list.is_empty() {
        let card = kpi_sql::for_review(v, emp, month)?;
        let mut unique = HashSet::new();
        let mut people = Value::Null;
        if emp["position"] == "hr" && list.iter().any(|r| hr(s(&r["kind"]))) {
            use rusqlite::OptionalExtension;
            if let Some(text) =
                v.db.query_row(
                    "SELECT payload FROM hr_probation_months WHERE month=?",
                    [month],
                    |r| r.get::<_, Option<String>>(0),
                )
                .optional()
                .ok()?
                .flatten()
            {
                people = serde_json::from_str(&text).ok()?;
            }
        }
        for r in list {
            let (code, kind, key) = (s(&r["code"]), s(&r["kind"]), s(&r["ref"]));
            let canonical = if paired(code, kind) { "sale_due" } else { kind };
            if !unique.insert((code.to_owned(), canonical.to_owned(), key.to_owned())) {
                continue;
            }
            let item = card["items"]
                .as_array()?
                .iter()
                .find(|it| it["code"] == code)
                .unwrap_or(&Value::Null);
            let original = item["review_rows"]
                .as_array()
                .into_iter()
                .flatten()
                .find(|row| {
                    row["excluded"] == true
                        && row["ref"] == key
                        && (row["kind"] == kind
                            || paired(code, kind) && paired(code, s(&row["kind"])))
                });
            let kinds = v.cfg["review_kinds"].as_object()?;
            let category = kinds.get(canonical).and_then(Value::as_str).unwrap_or(
                if kind.ends_with("_week") {
                    "Недельная оценка"
                } else {
                    "Запись"
                },
            );
            let mut label = s(&r["label"]).to_owned();
            if label.is_empty() {
                label = original
                    .map(|row| s(&row["label"]))
                    .unwrap_or_default()
                    .into();
            }
            if hr(kind) {
                if let Some(person) = ["rows", "adaptation_only"]
                    .iter()
                    .flat_map(|k| people[*k].as_array().into_iter().flatten())
                    .find(|p| p["event"] == key)
                {
                    let hired = format!(
                        "приём {}",
                        s(&person["hire"])
                            .split('-')
                            .rev()
                            .collect::<Vec<_>>()
                            .join(".")
                    );
                    label = [s(&person["name"]), s(&person["position"]), &hired]
                        .into_iter()
                        .filter(|x| !x.is_empty())
                        .collect::<Vec<_>>()
                        .join(" · ");
                } else if label.is_empty() {
                    label = format!("{category} · {}", key.chars().take(8).collect::<String>());
                }
            }
            if label.is_empty() {
                label = format!("{category} · {key}");
            }
            let author = roster(v)
                .find(|x| x["login"] == r["author"])
                .map(|x| &x["name"])
                .unwrap_or(&r["author"]);
            records.push(json!({"code":code,"kind":kind,"ref":key,"n":item["n"],
                "title":item["title"].as_str().unwrap_or("Показатель прежнего регламента"),"category":category,
                "label":label,"author":author,"revision":r["updated"],"removed_at":removed_at(s(&r["updated"])),
                "available":original.is_some()}));
        }
    }
    tx.commit().ok()?;
    Some(Ok((
        200,
        json!({"login":login,"month":month,"records":records}),
    )))
}

#[cfg(test)]
mod tests {
    #[test]
    fn original_sqlite_timestamps_and_explicit_offsets_agree() {
        assert_eq!(
            super::removed_at("2026-11-29 21:00:00").unwrap(),
            "2026-11-30T02:00:00+05:00"
        );
        assert_eq!(
            super::removed_at("2026-11-29T21:00:00.234567+00:00"),
            super::removed_at("2026-11-29 21:00:00")
        );
        assert_eq!(
            super::removed_at("2026-12-04").unwrap(),
            "2026-12-04T05:00:00+05:00"
        );
        assert_eq!(
            super::removed_at("2026-12-04"),
            super::removed_at("2026-12-04T00:00:00")
        );
        assert!(super::removed_at("unknown").is_none());
    }
}

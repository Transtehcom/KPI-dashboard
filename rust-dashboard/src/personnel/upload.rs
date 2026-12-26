//! Accept only the normalized vacancy counters and summary fields. Never store
//! a raw import, applicant contacts, attachment bytes, or connector metadata.
use super::*;
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

const COUNTERS: &[&str] = &[
    "views",
    "responses",
    "calls",
    "progress",
    "invites",
    "unread",
    "interviews",
    "offers",
    "hires",
    "refused",
    "rejected",
    "lost",
    "unknown",
    "discard",
    "suitable",
];
const SUMMARY: &[&str] = &[
    "active",
    "archive",
    "drafts",
    "unique",
    "opened",
    "answered",
    "delay",
    "politeness",
    "connections",
    "expenses",
    "calls",
    "unread",
];
const TOP_LEVEL: &[&str] = &["title", "rows", "summary", "slot", "revision", "base_id"];
static CONTACT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)[\x00-\x1f<>@]|(?:https?://|www\.|/resume/)|(?:\+?7|8)[ ()-]*\d(?:[ ()-]*\d){9}",
    )
    .unwrap()
});
static CODE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[a-zA-Zа-яА-ЯёЁ0-9._-]{1,36}$").unwrap());

fn text(value: &Value, limit: usize, label: &str) -> Checked<Value> {
    let s = value.as_str().unwrap_or_default();
    if !(1..=limit).contains(&s.trim().chars().count()) || CONTACT.is_match(s) {
        return bad(format!(
            "{label}. Укажите текст без контактов, ссылок и данных соискателей."
        ));
    }
    Ok(s.split_whitespace().collect::<Vec<_>>().join(" ").into())
}

fn metrics(values: &Map<String, Value>, summary: bool) -> Checked<Map<String, Value>> {
    let mut result = Map::new();
    for (key, value) in values {
        if value.is_null() || (!summary && !COUNTERS.contains(&key.as_str())) {
            continue;
        }
        let max = match key.as_str() {
            "opened" | "answered" | "politeness" => 100.0,
            "expenses" => 1e12,
            _ => 1e9,
        };
        let fractional = summary
            && matches!(
                key.as_str(),
                "expenses" | "delay" | "opened" | "answered" | "politeness"
            );
        let Some(n) = value
            .as_f64()
            .filter(|n| (0.0..=max).contains(n) && (fractional || n.fract() == 0.0))
        else {
            return bad("Проверьте значения показателей. Количество должно быть целым, проценты — от 0 до 100.");
        };
        result.insert(
            key.clone(),
            if fractional {
                value.clone()
            } else {
                Value::from(n as i64)
            },
        );
    }
    Ok(result)
}

struct Upload {
    title: String,
    count: i64,
    payload: String,
}

fn normalize(data: &Value) -> Checked<Upload> {
    if data
        .as_object()
        .is_none_or(|o| o.keys().any(|k| !TOP_LEVEL.contains(&k.as_str())))
    {
        return bad("Допустимы только сводные показатели подбора.");
    }
    let title = text(&data["title"], 70, "Период отчёта")?;
    let empty = Map::new();
    let summary = match data.get("summary") {
        None => &empty,
        Some(Value::Object(o)) if o.keys().all(|k| SUMMARY.contains(&k.as_str())) => o,
        _ => return bad("В сводке есть недопустимые поля."),
    };
    let summary = metrics(summary, true)?;
    let Some(source) = data["rows"]
        .as_array()
        .filter(|rows| (1..=8000).contains(&rows.len()))
    else {
        return bad("Допустимо от 1 до 8 000 вакансий за период.");
    };
    let mut rows = Vec::with_capacity(source.len());
    let mut seen = HashSet::new();
    for (index, row) in source.iter().enumerate() {
        let n = index + 1;
        let Some(fields) = row.as_object().filter(|o| {
            o.keys().all(|key| {
                COUNTERS.contains(&key.as_str()) || matches!(key.as_str(), "name" | "city" | "id")
            })
        }) else {
            return bad(format!(
                "В позиции {n} есть посторонние поля. Загружайте только статистику вакансий."
            ));
        };
        let mut values = metrics(fields, false)?;
        if values.is_empty() {
            return bad(format!("У вакансии {n} нет показателей."));
        }
        values.insert(
            "name".into(),
            text(&row["name"], 200, &format!("Название вакансии {n}"))?,
        );
        if !row["city"].is_null() && row["city"] != "" {
            values.insert(
                "city".into(),
                text(&row["city"], 75, &format!("Регион вакансии {n}"))?,
            );
        }
        if !row["id"].is_null() && row["id"] != "" {
            let code = row["id"].as_str().unwrap_or_default();
            if CONTACT.is_match(code) || !CODE.is_match(code) {
                return bad(format!("Проверьте ID вакансии {n}."));
            }
            if !seen.insert(code.to_lowercase()) {
                return bad("ID вакансии повторяется. Нужна одна строка на вакансию.");
            }
            values.insert("id".into(), code.into());
        }
        rows.push(Value::Object(values));
    }
    let count = rows.len() as i64;
    let payload = serde_json::to_string(&json!({"rows":rows,"summary":summary}))?;
    Ok(Upload {
        title: title.as_str().unwrap_or_default().to_owned(),
        count,
        payload,
    })
}

fn require_grant(db: &Connection, v: &View<'_>) -> Checked<()> {
    let login = v.me["login"].as_str().ok_or(Failure::Internal)?;
    if !db.query_row(
        "SELECT EXISTS(SELECT 1 FROM employees WHERE login=? AND (admin=1 OR view_personnel=1))",
        [login],
        |r| r.get::<_, bool>(0),
    )? {
        return Err(Failure::Http(
            403,
            "Нет доступа к разделу «Персонал».".to_owned(),
        ));
    }
    Ok(())
}

pub(super) fn save(v: &View<'_>) -> Checked<Value> {
    use rusqlite::{params, Transaction, TransactionBehavior};
    let data = v.body;
    require_grant(v.db, v)?;
    let upload = normalize(data)?;
    if !access::writable_snapshot(v.db, v.cfg)? {
        return Err(Failure::Internal);
    }
    // Serialize the revision check and insert. Recheck permissions after parsing
    // the upload, since another administrator can revoke a personal grant.
    let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
    require_grant(&tx, v)?;
    if data["revision"].as_i64() != Some(version(&tx)?) {
        return Err(Failure::Http(
            409,
            "Отчёты уже обновлены другим сотрудником. Обновите список и повторите сохранение."
                .to_owned(),
        ));
    }
    let previous = match data["slot"].as_str() {
        Some("current") => false,
        Some("previous") if access::truthy(&data["base_id"]) => true,
        _ => return bad("Сначала сохраните основной период."),
    };
    let base = if data["base_id"].is_null() {
        None
    } else {
        let Some(id) = data["base_id"].as_i64() else {
            return bad("Для сравнения выберите разные периоды.");
        };
        let existing = report(&tx, &id.to_string())?;
        if existing["title"]
            .as_str()
            .unwrap_or_default()
            .to_lowercase()
            == upload.title.to_lowercase()
        {
            return bad("Для сравнения выберите разные периоды.");
        }
        Some(id)
    };
    tx.execute(
        "INSERT INTO personnel_reports(title,created,row_count,payload,base_id,is_previous) VALUES(?,?,?,?,?,?)",
        params![upload.title,v.now.format("%Y-%m-%dT%H:%M:%S").to_string(),upload.count,upload.payload,base,previous]
    )?;
    let data = listing(&tx)?;
    tx.commit()?;
    Ok(data)
}

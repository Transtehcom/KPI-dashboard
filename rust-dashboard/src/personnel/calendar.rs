//! Monthly projections keep the last reading per known vacancy. Anonymous
//! manual rows belong only to the most recent upload for their month.
use super::*;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::Mutex;

const FIRST_MONTH: &str = "2026-12";
const MONTH_NAMES: [&str; 12] = [
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
];

fn manual_month(title: &str) -> Option<String> {
    let title = title.to_lowercase();
    let parts: Vec<_> = title.split_whitespace().collect();
    let (year, month) = match parts.as_slice() {
        [label, year] | [label, year, "г" | "г."] => {
            let month = MONTH_NAMES
                .iter()
                .position(|name| name.to_lowercase() == *label)?
                + 1;
            (*year, month)
        }
        [digits] => {
            let (left, right) = digits.split_once(['.', '-'])?;
            let (year, month) = match (left.len(), right.len()) {
                (4, 2) => (left, right),
                (2, 4) => (right, left),
                _ => return None,
            };
            if !month.bytes().all(|b| b.is_ascii_digit()) {
                return None;
            }
            (year, month.parse::<usize>().ok()?)
        }
        _ => return None,
    };
    if year.len() != 4 || !year.bytes().all(|b| b.is_ascii_digit()) || !(1..=12).contains(&month) {
        return None;
    }
    Some(format!("{year}-{month:02}"))
}

#[derive(Clone)]
struct Reading {
    at: String,
    row: Value,
}

/// Preserve first insertion order while replacing repeated observations by ID.
#[derive(Default)]
struct Readings {
    order: Vec<String>,
    rows: HashMap<String, Reading>,
}

impl Readings {
    fn insert(&mut self, key: &str, at: &str, row: &Value) {
        if !self.rows.contains_key(key) {
            self.order.push(key.to_owned());
        }
        self.rows.insert(
            key.to_owned(),
            Reading {
                at: at.to_owned(),
                row: row.clone(),
            },
        );
    }

    fn remove_anonymous(&mut self) {
        self.order.retain(|key| !key.starts_with('\0'));
        self.rows.retain(|key, _| !key.starts_with('\0'));
    }

    fn entries(&self) -> impl Iterator<Item = (&str, &Reading)> {
        self.order.iter().map(|key| (key.as_str(), &self.rows[key]))
    }

    fn combine(&mut self, key: &str, item: &Reading) -> Checked<()> {
        if let Some(prior) = self.rows.get_mut(key) {
            let newer = item.at >= prior.at;
            let fields = prior.row.as_object_mut().ok_or(Failure::Internal)?;
            for (name, value) in item.row.as_object().ok_or(Failure::Internal)? {
                if newer || !fields.contains_key(name) {
                    fields.insert(name.clone(), value.clone());
                }
            }
            if newer {
                prior.at.clone_from(&item.at);
            }
        } else {
            self.insert(key, &item.at, &item.row);
        }
        Ok(())
    }

    fn into_rows(mut self) -> Vec<Value> {
        self.order
            .into_iter()
            .filter_map(|key| self.rows.remove(&key))
            .map(|r| r.row)
            .collect()
    }
}

struct Source {
    id: i64,
    created: String,
    data: Value,
}

#[derive(Default)]
struct Bucket {
    active: Option<Source>,
    manual: Option<Source>,
    known: Readings,
    uploads: Readings,
    archived: Readings,
}

#[derive(Default)]
struct Index {
    order: Vec<String>,
    buckets: BTreeMap<String, Bucket>,
    closed: HashMap<String, String>,
}

// Python keeps its month dictionary alive between imports. A newly uploaded
// month follows any archive-only months already shown in the navigation. Keep
// that order across local worker connections without caching report contents.
struct MonthOrder {
    source: String,
    revision: i64,
    archive: i64,
    months: Vec<String>,
}

impl Index {
    fn retain_order(&mut self, v: &View<'_>, revision: i64, archive: i64) {
        static LAST: Mutex<Option<MonthOrder>> = Mutex::new(None);
        let source = v.cfg["captured_at"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| format!("{:p}", v.db));
        let mut last = LAST.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(prior) = last.as_ref().filter(|old| {
            old.source == source && old.revision <= revision && old.archive <= archive
        }) {
            let mut retained: Vec<_> = prior
                .months
                .iter()
                .filter(|m| self.buckets.contains_key(*m))
                .cloned()
                .collect();
            for month in &self.order {
                if !retained.contains(month) {
                    retained.push(month.clone());
                }
            }
            self.order = retained;
        }
        *last = Some(MonthOrder {
            source,
            revision,
            archive,
            months: self.order.clone(),
        });
    }

    fn bucket(&mut self, month: &str) -> &mut Bucket {
        if !self.buckets.contains_key(month) {
            self.order.push(month.to_owned());
        }
        self.buckets.entry(month.to_owned()).or_default()
    }

    fn load(db: &Connection, revision: i64) -> Checked<Self> {
        let mut result = Self::default();
        let mut query=db.prepare("SELECT id,title,created,payload FROM personnel_reports WHERE id>0 AND id<=? ORDER BY id")?;
        let mut rows = query.query([revision])?;
        while let Some(row) = rows.next()? {
            let created: String = row.get("created")?;
            let data: Value = serde_json::from_str(&row.get::<_, String>("payload")?)?;
            let active = match data
                .get("source")
                .and_then(Value::as_str)
                .unwrap_or("shared")
            {
                "hh" => true,
                "shared" => false,
                _ => continue,
            };
            let month = if active {
                created.get(..7).map(str::to_owned)
            } else {
                manual_month(&row.get::<_, String>("title")?)
            };
            let Some(month) = month.filter(|m| m.as_str() >= FIRST_MONTH) else {
                continue;
            };
            let bucket = result.bucket(&month);
            if !active {
                bucket.uploads.remove_anonymous();
            }
            for (i, reading) in data["rows"]
                .as_array()
                .ok_or(Failure::Internal)?
                .iter()
                .enumerate()
            {
                let key = reading["id"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .map(str::to_lowercase);
                if active {
                    if let Some(id) = key {
                        bucket.known.insert(&id, &created, reading);
                    }
                } else {
                    // NUL cannot be a valid vacancy ID in an uploaded report.
                    let id = key.unwrap_or_else(|| format!("\0{i}"));
                    bucket.uploads.insert(&id, &created, reading);
                }
            }
            let source = Source {
                id: row.get("id")?,
                created,
                data,
            };
            if active {
                bucket.active = Some(source);
            } else {
                bucket.manual = Some(source);
            }
        }
        let mut query =
            db.prepare("SELECT vacancy,closed,payload FROM personnel_archived ORDER BY closed")?;
        let mut rows = query.query([])?;
        while let Some(row) = rows.next()? {
            let key: String = row.get(0)?;
            let closed: String = row.get(1)?;
            if let Some(month) = closed.get(..7).filter(|m| *m >= FIRST_MONTH) {
                let data = serde_json::from_str::<Value>(&row.get::<_, String>(2)?)?;
                result.bucket(month).archived.insert(&key, &closed, &data);
            }
            result.closed.insert(key, closed);
        }
        Ok(result)
    }

    fn period(&self, month: &str, bucket: &Bucket, scope: &str) -> Checked<Option<Value>> {
        let manual = bucket.manual.as_ref().filter(|_| scope != "active");
        let active = bucket.active.as_ref().filter(|_| scope != "manual");
        let latest = manual.into_iter().chain(active).max_by_key(|s| s.id);
        let mut asof = latest.map(|s| s.created.as_str()).unwrap_or_default();
        let has_archive = scope == "all" && !bucket.archived.order.is_empty();
        let mut closed_ids = BTreeSet::new();
        let mut excluded = 0;
        let rows = if scope == "all" {
            let mut merged = Readings::default();
            for (key, reading) in bucket.uploads.entries() {
                if !bucket.known.rows.contains_key(key)
                    && !bucket.archived.rows.contains_key(key)
                    && self
                        .closed
                        .get(key)
                        .and_then(|date| date.get(..7))
                        .is_some_and(|date| date < month)
                {
                    excluded += 1;
                    continue;
                }
                merged.combine(key, reading)?;
            }
            for (key, reading) in bucket.known.entries() {
                merged.combine(key, reading)?;
            }
            for (key, reading) in bucket.archived.entries() {
                merged.combine(key, reading)?;
                if bucket
                    .known
                    .rows
                    .get(key)
                    .is_none_or(|known| known.at <= reading.at)
                {
                    closed_ids.insert(key);
                }
                asof = asof.max(&reading.at);
            }
            merged.into_rows()
        } else if let Some(source) = latest {
            source.data["rows"]
                .as_array()
                .ok_or(Failure::Internal)?
                .clone()
        } else {
            return Ok(None);
        };
        if rows.is_empty() {
            return Ok(None);
        }
        let mut summary = Map::new();
        for source in manual.into_iter().chain(active) {
            if let Some(fields) = source.data["summary"].as_object() {
                summary.extend(fields.clone());
            }
        }
        let day = chrono::NaiveDate::parse_from_str(&format!("{month}-01"), "%Y-%m-%d")
            .map_err(|_| Failure::Internal)?;
        let label = format!(
            "{} {}",
            MONTH_NAMES[chrono::Datelike::month0(&day) as usize],
            &month[..4]
        );
        let mut period = json!({
            "id":latest.map(|s|s.id),"title":label,"month":month,"asof":asof,"source":"monthly",
            "rows":[],"summary":summary,"has_hh":active.is_some() || has_archive,"has_manual":manual.is_some(),
            "closed_ids":closed_ids,"excluded":excluded,"quality30":active.map(|s|&s.data["quality30"])
        });
        period["rows"] = Value::Array(rows);
        Ok(Some(period))
    }

    fn months_by_scope(&self) -> (Vec<&'static str>, Value) {
        let mut scopes = Vec::new();
        let mut months = json!({});
        for scope in ["all", "active", "manual"] {
            let available: Vec<_> = self
                .order
                .iter()
                .filter(|month| {
                    let bucket = &self.buckets[*month];
                    match scope {
                        "active" => bucket.active.is_some(),
                        "manual" => bucket.manual.is_some(),
                        _ => true,
                    }
                })
                .collect();
            if scope == "all" || !available.is_empty() {
                scopes.push(scope);
                months[scope] = json!(available);
            }
        }
        (scopes, months)
    }
}

fn point(period: &Value) -> Checked<Value> {
    let rows = period["rows"].as_array().ok_or(Failure::Internal)?;
    let mut point = json!({"month":period["month"],"count":rows.len(),"at":period["asof"]});
    for key in [
        "views",
        "responses",
        "calls",
        "invites",
        "interviews",
        "offers",
        "hires",
    ] {
        let total = rows
            .iter()
            .try_fold(0i64, |sum, row| sum.checked_add(row[key].as_i64()?));
        point[key] = total.into();
    }
    point["conversion"] = match (point["views"].as_i64(), point["responses"].as_i64()) {
        (Some(views), Some(responses)) if views > 0 => {
            let ratio = 100.0 * responses as f64 / views as f64;
            format!("{ratio:.2}")
                .parse::<f64>()
                .map_err(|_| Failure::Internal)?
                .into()
        }
        _ => Value::Null,
    };
    Ok(point)
}

pub(super) fn view(v: &View<'_>) -> Checked<Value> {
    let revision = version(v.db)?;
    let archive = archive_version(v.db)?;
    let mut index = Index::load(v.db, revision)?;
    index.retain_order(v, revision, archive);
    let param = |key: &str| v.q.get(key).map(String::as_str).filter(|s| !s.is_empty());
    let scope = param("scope").unwrap_or("all");
    if !matches!(scope, "all" | "active" | "manual") {
        return bad("Неизвестный состав вакансий.");
    }
    let mut periods = BTreeMap::new();
    for (month, bucket) in &index.buckets {
        if let Some(period) = index.period(month, bucket, scope)? {
            periods.insert(month.as_str(), period);
        }
    }
    let chosen = param("month").or_else(|| periods.last_key_value().map(|(&key, _)| key));
    if chosen.is_some_and(|key| !periods.contains_key(key)) {
        return bad("Нет данных за выбранный месяц.");
    }
    let previous = match param("compare") {
        None => chosen
            .and_then(|key| {
                chrono::NaiveDate::parse_from_str(&format!("{key}-01"), "%Y-%m-%d").ok()
            })
            .and_then(|day| day.pred_opt())
            .and_then(|day| periods.get(day.format("%Y-%m").to_string().as_str())),
        Some("none") => None,
        Some(key) if periods.contains_key(key) && Some(key) != chosen => periods.get(key),
        _ => return bad("Для сравнения выберите другой доступный месяц."),
    };
    let (scopes, scope_months) = index.months_by_scope();
    let months = periods.values().map(point).collect::<Checked<Vec<_>>>()?;
    let reports: Vec<_> = periods
        .iter()
        .rev()
        .map(|(key, p)| json!({"id":key,"title":p["title"]}))
        .collect();
    Ok(json!({
        "revision":revision,"archive_revision":archive,"scope":scope,"scopes":scopes,"scope_months":scope_months,
        "months":months,"reports":reports,"current":chosen.and_then(|key|periods.get(key)),"previous":previous
    }))
}

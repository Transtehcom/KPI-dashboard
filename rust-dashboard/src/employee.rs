//! Detailed employee report. The compact engine owns pay, statuses and trends.
//! This layer adds only the records the viewer can inspect in the card.
use crate::{
    access,
    kpi::{
        calendar::{day, Calendar},
        score,
    },
    metrics::db_rows,
    View,
};
use chrono::Months;
use rusqlite::{Connection, Params};
use serde_json::{json, Map, Value};
use std::collections::{HashMap, HashSet};

mod activity;
mod crm;
mod discipline;
mod finance;
mod logistics;
mod orders;
mod supply;

fn manual_fields(card: &Card<'_, '_>, table: &str) -> Option<HashMap<String, HashSet<String>>> {
    let mut fields: HashMap<String, HashSet<String>> = HashMap::new();
    for row in card.rows("SELECT ref,field FROM manual_fields WHERE tbl=?", [table])? {
        fields
            .entry(identity(&row["ref"]))
            .or_default()
            .insert(identity(&row["field"]));
    }
    Some(fields)
}

fn manual_keys(
    manual: &HashMap<String, HashSet<String>>,
    id: &str,
    fields: &[&str],
) -> Vec<String> {
    let mut selected: Vec<_> = manual
        .get(id)
        .into_iter()
        .flatten()
        .filter(|k| fields.contains(&k.as_str()))
        .cloned()
        .collect();
    selected.sort();
    selected
}

const B24: &str = "Битрикс24";
const ONE: &str = "1С";
const MANUAL: &str = "Оценка руководителя";
const INPUT: &str = "1С + ввод руководителя";
const HAND: &str = "Ввод руководителя";

fn s(value: &Value) -> &str {
    value.as_str().unwrap_or("")
}
use crate::access::truthy as yes;
fn first_of<'a>(row: &'a Value, fields: &[&str]) -> &'a str {
    fields
        .iter()
        .map(|key| s(&row[*key]))
        .find(|v| !v.is_empty())
        .unwrap_or_default()
}
fn prefix(s: &str, n: usize) -> &str {
    s.get(..n).unwrap_or(s)
}
fn identity(v: &Value) -> String {
    if v.is_string() {
        s(v).to_owned()
    } else {
        v.to_string()
    }
}
fn slice(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn pick(row: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .map(|k| ((*k).into(), row[*k].clone()))
            .collect(),
    )
}
pub fn at_least(
    name: impl Into<String>,
    fact: impl Into<Value>,
    target: impl Into<Value>,
    unit: &str,
    source: &str,
) -> Value {
    let mut c = json!({"name":name.into(),"fact":fact.into(),"target":target.into(),"unit":unit,"op":">=",
        "source":source,"informative":false,"pace":null,"fmt":null});
    c["pct"] = json!(score::ratio("", &c));
    c
}
pub fn at_most(
    name: &str,
    fact: impl Into<Value>,
    target: impl Into<Value>,
    unit: &str,
    source: &str,
) -> Value {
    let mut c = at_least(name, fact, target, unit, source);
    c["op"] = json!("<=");
    c["pct"] = json!(score::ratio("", &c));
    c
}
fn extra(label: &str, members: Vec<Value>) -> Value {
    let mut x = json!({"label":label,"value":members.len()});
    x["members"] = Value::Array(members);
    x
}
fn group_number(number: f64, places: usize) -> String {
    let literal = format!("{number:.places$}");
    let (main, fraction) = literal.split_once('.').unwrap_or((&literal, ""));
    let mut result = String::new();
    for (i, c) in main.chars().enumerate() {
        if i > 0 && !(i == 1 && main.starts_with('-')) && (main.len() - i).is_multiple_of(3) {
            result.push(' ');
        }
        result.push(c);
    }
    if !fraction.is_empty() {
        result.push(',');
        result.push_str(fraction);
    }
    result
}
fn rubles(value: &Value) -> String {
    value
        .as_f64()
        .map(|n| format!("{} ₽", group_number(n, 2)))
        .unwrap_or_else(|| "сумма неизвестна".into())
}
fn share(good: usize, total: usize) -> Value {
    json!((total != 0).then(|| good as f64 / total as f64))
}

#[derive(Clone, Copy)]
struct Card<'a, 'b> {
    view: &'a View<'b>,
    person: &'a Value,
    ctx: &'a Value,
    login: &'a str,
    month: &'a str,
    first: &'a str,
    last: &'a str,
    asof: &'a str,
    restore_candidates: bool,
}

impl Card<'_, '_> {
    fn db(&self) -> &Connection {
        self.view.db
    }
    fn rows(&self, sql: &str, params: impl Params) -> Option<Vec<Value>> {
        db_rows(self.db(), sql, params).ok()
    }
    fn range(&self, sql: &str) -> Option<Vec<Value>> {
        self.rows(sql, [self.login, self.first, self.last])
    }
    fn covered(&self, dataset: &str) -> Option<bool> {
        self.db().query_row("SELECT EXISTS(SELECT 1 FROM dataset_state WHERE dataset=? AND date_from<=? AND ?<=? AND date_to>=?)",
            [dataset,self.first,self.first,self.asof,self.asof],|r|r.get(0)).ok()
    }
    fn pace(&self, target: f64) -> Value {
        if self.ctx["in_progress"] != true {
            return Value::Null;
        }
        let total = self.ctx["wd"].as_f64().unwrap_or_default();
        if total <= 0.0 {
            return Value::Null;
        }
        let pace = target * self.ctx["wd_elapsed"].as_f64().unwrap_or_default() / total;
        json!(format!("{pace:.1}").parse::<f64>().ok())
    }
    fn review(&self, code: &str, kind: &str) -> Option<Review> {
        self.review_for(self.month, code, kind)
    }
    fn review_for(&self, month: &str, code: &str, kind: &str) -> Option<Review> {
        let saved=match (code,kind) {
            ("base_development","clients")=>self.rows("SELECT ref,approved FROM client_approvals WHERE emp=? AND month=?",[self.login,month])?,
            ("qualified_leads","leads")=>self.rows("SELECT ref,approved FROM lead_approvals WHERE emp=? AND month=?",[self.login,month])?,
            _=>self.rows("SELECT ref,approved FROM kpi_decisions WHERE emp=? AND month=? AND code=? AND kind=?",[self.login,month,code,kind])?,
        };
        let removed = self.rows(
            "SELECT ref FROM kpi_exclusions WHERE emp=? AND month=? AND code=? AND kind=?",
            [self.login, month, code, kind],
        )?;
        let mut review = Review {
            kind: kind.into(),
            saved: saved
                .iter()
                .map(|r| (identity(&r["ref"]), r["approved"].clone()))
                .collect(),
            removed: removed.iter().map(|r| identity(&r["ref"])).collect(),
            rows: Vec::new(),
        };
        if self.restore_candidates && month == self.month {
            if code == "qualified_leads" && kind == "leads" {
                // A reviewed lead stays eligible after qualification in a later month.
                for id in &review.removed {
                    review.saved.entry(id.clone()).or_insert(Value::Null);
                }
            }
            review.removed.clear();
        }
        Some(review)
    }
    fn week(
        &self,
        code: &str,
        criterion: &str,
        title: &str,
    ) -> Option<(Value, Vec<Value>, Vec<Value>)> {
        let mut review = self.review(code, &format!("{criterion}_week"))?;
        let saved = self.rows(
            "SELECT week,score,comment FROM manual_scores WHERE emp=? AND criterion=?",
            [self.login, criterion],
        )?;
        let mut weeks = Vec::new();
        let mut scores = score::Sum::default();
        let mut count = 0usize;
        for week in slice(&self.ctx["weeks"]) {
            let item = saved
                .iter()
                .find(|r| r["week"] == *week)
                .cloned()
                .unwrap_or_else(|| json!({"week":week,"score":null,"comment":null}));
            if let Some(value) = item["score"].as_f64() {
                let key = s(week);
                if review.removed.contains(key) {
                    weeks.push(Value::Null);
                    continue;
                }
                let label = format!(
                    "{title} · неделя с {key} · {} балл.",
                    identity(&item["score"])
                );
                if review.apply(key, label, Some(true)) == Some(true) {
                    scores.add(value);
                }
                count += 1;
            }
            weeks.push(item);
        }
        let avg = json!((count != 0).then(|| scores.value() / count as f64));
        Some((avg, weeks, review.rows))
    }
    fn absence(&self) -> Option<Value> {
        let cal = Calendar::new(self.view.cfg);
        let first = day(&self.ctx["first"])?;
        let last = day(&self.ctx["last"])?;
        let mut days = [HashSet::new(), HashSet::new()];
        let mut labels: [Vec<String>; 3] = std::array::from_fn(|_| Vec::new());
        let private = self.view.me["role"] == "manager" || self.view.me["login"] == self.login;
        for a in slice(&self.person["absences"]) {
            let from = day(&a["from"])?.max(first);
            let to = day(&a["to"]).unwrap_or(last).min(last);
            if from > to {
                continue;
            }
            let key = s(&a["kind"]);
            let index = if yes(&a["informational"]) {
                2
            } else {
                usize::from(key == "truancy")
            };
            if index < 2 {
                let mut date = from;
                let mut added = false;
                while date <= to {
                    if cal.working(date) {
                        added |= days[index].insert(date);
                    }
                    date = date.succ_opt()?;
                }
                if !added {
                    continue;
                }
            }
            let zup = a["source"] == "zup";
            let title = match key {
                "vacation" => "Отпуск",
                "sick" => "Больничный",
                "maternity" => "Декрет",
                "travel" => "Командировка",
                "truancy" => "Прогул",
                "leave" if zup => "Освобождение от работы",
                "leave" => "Отпросился(-лась)",
                "unpaid" if zup => "Отпуск без сохранения зарплаты",
                "unclear" if zup => "Неявка по невыясненной причине",
                "study" if zup => "Учебный отпуск",
                _ => "Отсутствие",
            };
            let note = if zup {
                if yes(&a["estimated"]) {
                    "ЗУП, конец предварительный"
                } else {
                    "ЗУП"
                }
            } else {
                s(&a["reason"])
            };
            let suffix = if note.is_empty() {
                String::new()
            } else {
                format!(" ({note})")
            };
            labels[index].push(format!(
                "{title} {}–{}{suffix}",
                from.format("%d.%m"),
                to.format("%d.%m")
            ));
        }
        if labels.iter().all(Vec::is_empty) {
            return Some(Value::Null);
        }
        let mut out =
            json!({"days":days[0].len(),"periods":[],"truancy_days":days[1].len(),"truancy":[]});
        if private {
            out["periods"] = json!(labels[0]);
            out["truancy"] = json!(labels[1]);
            if !labels[2].is_empty() {
                out["informational"] = json!(labels[2]);
            }
        }
        Some(out)
    }
}

struct Review {
    kind: String,
    saved: HashMap<String, Value>,
    removed: HashSet<String>,
    rows: Vec<Value>,
}
impl Review {
    fn apply(&mut self, id: &str, label: impl AsRef<str>, auto: Option<bool>) -> Option<bool> {
        if self.removed.contains(id) {
            return Some(false);
        }
        let label = label.as_ref();
        let value = self.saved.get(id);
        self.rows.push(
            json!({"kind":self.kind,"ref":id,"label":if label.is_empty(){id}else{label},
            "auto":auto,"value":value,"excluded":false}),
        );
        value.map(yes).or(auto)
    }
    fn result(&self, id: &str, default: &str) -> String {
        match self.saved.get(id).map(yes) {
            Some(true) => "Засчитан руководителем".into(),
            Some(false) => "Не засчитан руководителем".into(),
            None => default.into(),
        }
    }
    fn labels(&self) -> Vec<Value> {
        self.rows.iter().map(|r| r["label"].clone()).collect()
    }
}

pub fn supports(role: &str) -> bool {
    matches!(
        role,
        "pm" | "supply" | "logistics" | "tender_lead" | "tender"
    )
}

fn context<'a, 'b>(
    view: &'a View<'b>,
    employee: &'a Value,
    ctx: &'a Value,
) -> Option<Card<'a, 'b>> {
    Some(Card {
        view,
        person: employee,
        ctx,
        login: employee["login"].as_str()?,
        month: ctx["month"].as_str()?,
        first: ctx["first"].as_str()?,
        last: ctx["last"].as_str()?,
        asof: ctx["asof"].as_str()?,
        restore_candidates: false,
    })
}

pub fn build_base(
    view: &View<'_>,
    employee: &Value,
    mut report: Value,
    ctx: &Value,
    items: &[Value],
    trend: Value,
) -> Option<Value> {
    if view.path != "/api/employee" || view.method != "GET" || access::authorize(view).is_some() {
        return None;
    }
    let login = employee["login"].as_str()?;
    let requested = view
        .q
        .get("login")
        .map(String::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(s(&view.me["login"]));
    if requested != login
        || report["login"] != login
        || report["month"] != ctx["month"]
        || report["position"] != employee["position"]
    {
        return None;
    }
    let card = context(view, employee, ctx)?;
    report["url"] = json!(access::profile(view.cfg, &employee["b24_user_id"]));
    report["absence"] = card.absence()?;
    report["weeks"] = ctx["weeks"].clone();
    report["trend"] = trend;
    if view.me["role"] == "manager" {
        report["deleted_count"]=json!(card.db().query_row("SELECT count(*) FROM (SELECT DISTINCT code,
            CASE WHEN code='receivables_pm' AND kind='payment_on_time' THEN 'sale_due' ELSE kind END, ref
            FROM kpi_exclusions WHERE emp=? AND month=?)",[login,card.month],|r|r.get::<_,i64>(0)).ok()?);
    }
    if slice(&report["items"]).len() != items.len() {
        return None;
    }
    for (item, rule) in report["items"].as_array_mut()?.iter_mut().zip(items) {
        if item["code"] != rule["code"] || item["n"] != rule["n"] {
            return None;
        }
        for key in ["period", "target_text", "description"] {
            item[key] = rule[key].clone();
        }
        if item["status"] == "absent" || item["status"] == "draft" {
            item["components"] = json!([]);
            if item["status"] == "draft" && !rule["draft_notes"].is_null() {
                item["draft_notes"] = rule["draft_notes"].clone();
            }
        }
    }
    Some(report)
}

pub fn build(
    view: &View<'_>,
    employee: &Value,
    report: Value,
    ctx: &Value,
    items: &[Value],
    trend: Value,
) -> Option<Value> {
    build_internal(view, employee, report, ctx, items, trend, false)
}

fn build_internal(
    view: &View<'_>,
    employee: &Value,
    report: Value,
    ctx: &Value,
    items: &[Value],
    trend: Value,
    reviewing: bool,
) -> Option<Value> {
    if reviewing && view.me["role"] != "manager" {
        return None;
    }
    if !supports(s(&employee["position"])) {
        return None;
    }
    let card = context(view, employee, ctx)?;
    let mut report = build_base(view, employee, report, ctx, items, trend)?;
    let removed = if reviewing && yes(&report["deleted_count"]) {
        card.rows(
            "SELECT code,kind,ref FROM kpi_exclusions WHERE emp=? AND month=?",
            [card.login, card.month],
        )?
    } else {
        Vec::new()
    };
    for (item, rule) in report["items"].as_array_mut()?.iter_mut().zip(items) {
        let code = s(&rule["code"]);
        if item["status"] != "absent" && item["status"] != "draft" {
            let render = |card: Card<'_, '_>| -> Option<Value> {
                Some(match code {
                    _ if code.starts_with("logistics_") => {
                        logistics::detail(&card, code, &rule["params"])?
                    }
                    "receivables_pm" | "receivables_overdue" | "tender_receivables" => {
                        finance::detail(&card, code, &rule["params"])?
                    }
                    "exec_discipline" if rule["params"]["assessment_period"] != "month" => {
                        crm::weekly(&card, &rule["params"])?
                    }
                    "base_development" if rule["params"].get("active_clients").is_some() => {
                        crm::clients(&card, &rule["params"])?
                    }
                    "qualified_leads" => crm::leads(&card, &rule["params"])?,
                    "operational_activity" | "base_development" => {
                        activity::detail(&card, code, &rule["params"])?
                    }
                    "on_time_delivery" | "deferred_payment" | "competitive_purchases" => {
                        supply::detail(&card, code, &rule["params"])?
                    }
                    "exec_discipline" => discipline::detail(&card, &rule["params"])?,
                    _ => orders::detail(&card, code, &rule["params"])?,
                })
            };
            let mut detail = render(card)?;
            if removed.iter().any(|r| r["code"] == code) {
                // Recheck the live sources. A deleted record may since have vanished upstream.
                let all = render(Card {
                    restore_candidates: true,
                    ..card
                })?;
                for candidate in slice(&all["review_rows"]) {
                    if removed.iter().any(|r| {
                        r["code"] == code
                            && r["kind"] == candidate["kind"]
                            && r["ref"] == candidate["ref"]
                    }) {
                        let mut hidden = candidate.clone();
                        hidden["excluded"] = json!(true);
                        if detail["review_rows"].is_null() {
                            detail["review_rows"] = json!([]);
                        }
                        detail["review_rows"].as_array_mut()?.push(hidden);
                    }
                }
            }
            if let Value::Object(fields) = detail {
                item.as_object_mut()?.extend(fields);
            } else {
                return None;
            }
        } else if matches!(
            code,
            "on_time_delivery" | "deferred_payment" | "competitive_purchases"
        ) {
            // The input form remains available even when no KPI is payable.
            item["entry"] = supply::detail(&card, code, &rule["params"])?["entry"].take();
        }
        finance::decorate(&card, code, item)?;
    }
    Some(report)
}

mod records;
pub use records::records;

/// Manager-only source validation for corrections and the recycle bin.
pub fn review_card(
    view: &View<'_>,
    employee: &Value,
    report: Value,
    ctx: &Value,
    items: &[Value],
) -> Option<Value> {
    build_internal(view, employee, report, ctx, items, Value::Null, true)
}

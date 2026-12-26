//! Sales and lead funnels use two distinct time axes.
//! A record counts once in each fact section, at its last matching transition.
use super::*;
use chrono::NaiveDateTime;
use rusqlite::OptionalExtension;
use std::collections::{BTreeMap, BTreeSet};

const TAGS: [(&str, &str); 5] = [
    ("epc", "EPC"),
    ("bpla", "БПЛА"),
    ("kpi", "KPI"),
    ("investments", "Инвестиции"),
    ("factoring", "Факторинг"),
];

fn directions(input: &str) -> Checked<Option<Vec<&str>>> {
    if input.is_empty() || input == "all" {
        return Ok(None);
    }
    if input == "tagged" {
        return Ok(Some(TAGS.iter().map(|t| t.0).collect()));
    }
    let mut keys = vec![];
    for key in input.split(',') {
        if !TAGS.iter().any(|t| t.0 == key) {
            return Err("unknown direction".into());
        }
        if !keys.contains(&key) {
            keys.push(key);
        }
    }
    Ok(Some(keys))
}
fn has_tag(value: &Value, choices: &Option<Vec<&str>>) -> bool {
    let Some(choices) = choices else { return true };
    let raw = s(value);
    if raw.trim_start().starts_with('[') {
        if let Ok(parts) = serde_json::from_str::<Vec<Value>>(raw) {
            return parts
                .iter()
                .any(|part| has_tag(part, &Some(choices.clone())));
        }
    }
    raw.split([',', ';', '\n', '|']).any(|tag| {
        let lower = tag.trim().to_lowercase();
        let name = match lower.as_str() {
            "ерс" | "epc подрядчики" | "ерс подрядчики" => "epc",
            x => x,
        };
        TAGS.iter()
            .any(|(key, label)| choices.contains(key) && name == label.to_lowercase())
    })
}
fn days(x: &str, now: NaiveDateTime) -> Option<i64> {
    let d = if x.len() == 10 {
        NaiveDate::parse_from_str(x, "%Y-%m-%d")
            .ok()?
            .and_hms_opt(0, 0, 0)?
    } else {
        let prefix = x.get(..19)?;
        NaiveDateTime::parse_from_str(prefix, "%Y-%m-%dT%H:%M:%S")
            .or_else(|_| NaiveDateTime::parse_from_str(prefix, "%Y-%m-%d %H:%M:%S"))
            .ok()?
    };
    Some((now - d).num_days().max(0))
}
fn id(v: &Value) -> String {
    match v {
        Value::String(x) => x.clone(),
        Value::Number(x) => x.to_string(),
        _ => String::new(),
    }
}
fn url(origin: &str, kind: &str, key: &str) -> Value {
    if origin.is_empty() || key.len() > 20 || !key.bytes().all(|c| c.is_ascii_digit()) {
        return Value::Null;
    }
    let key = key.trim_start_matches('0');
    if key.is_empty() {
        return Value::Null;
    }
    match kind {
        "lead" | "company" | "contact" | "deal" => {
            format!("{origin}/crm/{kind}/details/{key}/").into()
        }
        "user" => format!("{origin}/company/personal/user/{key}/").into(),
        "activity" => format!("{origin}/crm/activity/?id={key}").into(),
        _ => Value::Null,
    }
}
fn array(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn inside(value: &str, from: &str, to: &str) -> bool {
    let d = value.get(..10).unwrap_or(value);
    !value.is_empty() && (from.is_empty() || d >= from) && (to.is_empty() || d <= to)
}
struct Section {
    ids: HashSet<String>,
    names: HashSet<String>,
    cats: HashSet<String>,
    semantic: String,
    open: bool,
}
impl Section {
    fn new(sc: &Value) -> Self {
        Self {
            ids: array(&sc["stages"]).iter().map(id).collect(),
            names: array(&sc["stage_names"])
                .iter()
                .map(|x| s(x).trim().to_lowercase())
                .collect(),
            cats: array(&sc["category_ids"]).iter().map(id).collect(),
            semantic: id(&sc["semantic"]),
            open: yes(&sc["all_open"]),
        }
    }
    fn matches(&self, r: &Value, fact: bool) -> bool {
        if !self.cats.is_empty() && !self.cats.contains(s(&r["category_id"])) {
            return false;
        }
        if fact && !self.semantic.is_empty() {
            return self.semantic == s(&r["semantic"]);
        }
        if self.open {
            return !fact || !matches!(s(&r["semantic"]), "S" | "F");
        }
        self.ids.contains(s(&r["stage_id"]))
            || self.names.contains(&s(&r["stage"]).trim().to_lowercase())
    }
}
fn sales_staff(v: &View<'_>) -> Checked<Vec<Value>> {
    let team: HashSet<_> = roster(v).map(|p| s(&p["login"])).collect();
    let others: HashSet<_> = array(&v.cfg["employees"])
        .iter()
        .filter(|p| !team.contains(s(&p["login"])) && yes(&p["b24_user_id"]))
        .map(|p| id(&p["b24_user_id"]))
        .collect();
    let data = rows(
        v.db,
        "SELECT login,name,title,department,b24_user_id FROM employees",
        [],
    )?;
    Ok(data
        .into_iter()
        .filter(|e| {
            matches!(
                s(&e["title"])
                    .to_lowercase()
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .as_str(),
                "менеджер оп"
                    | "менеджер отдела продаж"
                    | "менеджер по продажам"
                    | "тендерный специалист"
                    | "специалист тендерного отдела"
                    | "ведущий тендерный специалист"
                    | "ведущий специалист тендерного отдела"
            ) && team.contains(s(&e["login"]))
                && !others.contains(&id(&e["b24_user_id"]))
        })
        .collect())
}
fn make_option(value: &str, name: &str) -> Value {
    json!({"value":value,"name":name,"count":0})
}
fn increment(entry: &mut Value, amount: f64) {
    entry["count"] = (i(&entry["count"]) + 1).into();
    if let Some(total) = entry.get_mut("amount") {
        *total = (n(total) + amount).into();
    }
}
fn summary(
    sc: &Value,
    definitions: &[Value],
    chosen: &[&Value],
    origin: &str,
    now: NaiveDateTime,
) -> Value {
    let mut stages = Vec::<Value>::new();
    let mut people = Vec::<Value>::new();
    let mut stage_pos = HashMap::new();
    let mut people_pos = HashMap::new();
    let mut age = 0;
    let mut aged = 0;
    for r in chosen {
        let amt = n(&r["amount"]);
        let stage=*stage_pos.entry((s(&r["category"]),s(&r["stage"]))).or_insert_with(||{
            stages.push(json!({"category":r["category"],"stage":r["stage"],"sort":i(&r["stage_sort"]),"count":0,"amount":0}));
            stages.len()-1
        });
        increment(&mut stages[stage], amt);
        let employee=*people_pos.entry(s(&r["emp"])).or_insert_with(||{
            people.push(json!({"name":r["responsible"],"login":r["emp"],"value":r["emp"],"count":0,"amount":0}));
            people.len()-1
        });
        increment(&mut people[employee], amt);
        if let Some(t) = days(s(&r["stage_since"]), now) {
            age += t;
            aged += 1;
        }
    }
    stages.sort_by(|a, b| {
        s(&a["category"])
            .cmp(s(&b["category"]))
            .then(i(&a["sort"]).cmp(&i(&b["sort"])))
    });
    people.sort_by(|a, b| {
        n(&b["amount"])
            .total_cmp(&n(&a["amount"]))
            .then(i(&b["count"]).cmp(&i(&a["count"])))
    });
    let mut sorted = chosen.to_vec();
    sorted.sort_by(|a, b| n(&b["amount"]).total_cmp(&n(&a["amount"])));
    let deals=sorted.iter().take(300).map(|r|{
        let entity=if yes(&r["entity"]){s(&r["entity"])}else{"deal"};
        let client=s(&r["client_ref"]).split_once(':').map_or(Value::Null,|(kind,identity)|{
            match kind.to_ascii_lowercase().as_str(){
                kind@("company"|"contact"|"lead"|"deal")=>url(origin,kind,identity),_=>Value::Null
            }
        });
        json!({"id":r["id"],"title":r["title"],"client":r["client"],"client_url":client,
            "url":url(origin,entity,s(&r["id"]).strip_prefix(entity).unwrap_or_default()),
            "responsible_url":url(origin,"user",&id(&r["responsible_id"])),"responsible":r["responsible"],
            "category":r["category"],"stage":r["stage"],"amount":r["amount"],"days":days(s(&r["stage_since"]),now)})
    }).collect::<Vec<_>>();
    let rule = if yes(&sc["all_open"]) {
        "все открытые".to_string()
    } else if yes(&sc["sum_of"]) {
        format!(
            "сумма этапов: {}",
            array(&sc["sum_of"])
                .iter()
                .map(|k| {
                    definitions
                        .iter()
                        .find(|x| x["key"] == *k)
                        .map(|x| s(&x["title"]))
                        .filter(|n| !n.is_empty())
                        .unwrap_or_else(|| s(k))
                })
                .collect::<Vec<_>>()
                .join(", ")
        )
    } else {
        format!(
            "стадии: {}",
            array(&sc["stage_names"])
                .iter()
                .chain(array(&sc["stages"]))
                .map(s)
                .collect::<Vec<_>>()
                .join(", ")
        )
    };
    json!({"key":sc["key"],"title":sc["title"],"all_open":yes(&sc["all_open"]),"sum_of":sc["sum_of"],
        "rule":rule,"count":chosen.len(),"amount":sum(chosen.iter().map(|r|n(&r["amount"]))),
        "avg_days_on_stage":(aged>0).then(||(age as f64/aged as f64).round_ties_even() as i64),
        "by_stage":stages,"by_responsible":people,"deals":deals})
}
fn config_key(sc: &Value, index: usize) -> String {
    if yes(&sc["key"]) {
        id(&sc["key"])
    } else {
        index.to_string()
    }
}

pub fn build(v: &View<'_>) -> Checked<Value> {
    let kind = match q(v, "kind") {
        "" => "deals",
        x => x,
    };
    let from = q(v, "date_from");
    let to = q(v, "date_to");
    for day in [from, to] {
        if !day.is_empty() {
            date(day, v.now.date())?;
        }
    }
    if !from.is_empty() && !to.is_empty() && from > to {
        return Err("invalid range".into());
    }
    if kind == "marketing" {
        return marketing(v, from, to);
    }
    let (entity, cfg) = match kind {
        "deals" => ("deal", "deal_funnel"),
        "leads" => ("lead", "lead_funnel"),
        _ => return Err("kind".into()),
    };
    let mode = match q(v, "mode") {
        "" | "date" => "date",
        "fact" => "fact",
        _ => return Err("mode".into()),
    };
    let fact = mode == "fact";
    let (field, column) = match q(v, "date_field") {
        "" | "created" => ("created", "created"),
        "stage" => ("stage", "stage_since"),
        _ => return Err("date".into()),
    };
    let chosen = directions(q(v, "directions"))?;
    let logins = q(v, "login")
        .split(',')
        .filter(|x| !x.is_empty())
        .collect::<BTreeSet<_>>();
    let departments = q(v, "department")
        .split(',')
        .filter(|x| !x.is_empty())
        .map(|x| if x == "_none" { "" } else { x })
        .collect::<BTreeSet<_>>();
    let cat = q(v, "category");
    let origin = s(&v.cfg["portal_origin"]);
    let mut definitions = array(&v.cfg[cfg]["sections"]).to_vec();
    if definitions.is_empty() {
        return Err("missing sections".into());
    }
    let history: Option<String> = v.db.query_row(
        "SELECT min(ts) FROM stage_moves WHERE entity=?",
        [entity],
        |r| r.get(0),
    )?;
    let mut transitions: HashMap<String, Vec<Value>> = HashMap::new();
    let records = if fact {
        definitions.push(json!({"key":"_won","title":"Закрыто успешно","semantic":"S"}));
        definitions.push(json!({"key":"_lost","title":"Закрыто неуспешно","semantic":"F"}));
        for mv in rows(
            v.db,
            "SELECT * FROM stage_moves WHERE entity=? ORDER BY ts",
            [entity],
        )? {
            if inside(s(&mv["ts"]), from, to) {
                transitions.entry(id(&mv["rid"])).or_default().push(mv);
            }
        }
        let mut data = rows(v.db, "SELECT * FROM fact_records WHERE entity=?", [entity])?;
        data.retain(|r| transitions.contains_key(s(&r["id"])));
        data
    } else {
        let mut data = rows(
            v.db,
            "SELECT * FROM crm_deals WHERE coalesce(entity,'deal')=?",
            [entity],
        )?;
        if !yes(&v.cfg[cfg]["include_closed"]) {
            data.retain(|r| !matches!(s(&r["semantic"]), "S" | "F"));
        }
        data
    };
    let snap = records
        .iter()
        .filter_map(|r| r["snapshot"].as_str())
        .filter(|x| !x.is_empty())
        .max()
        .map(str::to_owned);
    let staff = sales_staff(v)?;
    let mut refs = HashMap::new();
    let mut choices = BTreeMap::new();
    let mut phone = BTreeMap::new();
    let mut cats = BTreeMap::new();
    let mut by_login = HashMap::new();
    for e in &staff {
        let login = s(&e["login"]);
        let dep = s(&e["department"]);
        if yes(&e["b24_user_id"]) {
            refs.insert(id(&e["b24_user_id"]), login);
        }
        by_login.insert(login, e);
        let title = if dep.is_empty() {
            "Без отдела"
        } else {
            v.rules["departments"][dep].as_str().unwrap_or(dep)
        };
        choices.insert(dep, make_option(dep, title));
        if departments.is_empty() || departments.contains(dep) {
            phone.insert(login, make_option(login, s(&e["name"])));
        }
    }
    let mut eligible = vec![];
    for mut row in records {
        let login = if yes(&row["responsible_id"]) {
            let Some(login) = refs.get(s(&row["responsible_id"])) else {
                continue;
            };
            *login
        } else {
            s(&row["emp"])
        };
        let Some(&e) = by_login.get(login) else {
            continue;
        };
        let login = s(&e["login"]);
        let dep = s(&e["department"]);
        let category = s(&row["category_id"]).to_string();
        let option = cats.entry(category.clone()).or_insert_with(
            || json!({"value":row["category_id"],"name":row["category"],"count":0}),
        );
        if !has_tag(&row["tags"], &chosen) {
            continue;
        }
        if !fact && (!from.is_empty() || !to.is_empty()) && !inside(s(&row[column]), from, to) {
            continue;
        }
        increment(option, 0.);
        increment(choices.get_mut(dep).ok_or("department")?, 0.);
        let Some(resp) = phone.get_mut(login) else {
            continue;
        };
        increment(resp, 0.);
        if (!logins.is_empty() && !logins.contains(login)) || (!cat.is_empty() && cat != category) {
            continue;
        }
        row["emp"] = e["login"].clone();
        row["responsible"] = e["name"].clone();
        eligible.push(row);
    }
    let mut hit = HashSet::new();
    let mut used = HashSet::new();
    let mut picked = HashMap::new();
    for (idx, sc) in definitions.iter().enumerate() {
        if yes(&sc["sum_of"]) {
            continue;
        }
        let mut items = vec![];
        let test = Section::new(sc);
        for (j, r) in eligible.iter().enumerate() {
            let row = if fact {
                let Some(step) = transitions[s(&r["id"])]
                    .iter()
                    .rev()
                    .find(|m| test.matches(m, true))
                else {
                    continue;
                };
                let mut row = r.clone();
                if yes(&step["category"]) {
                    row["category"] = step["category"].clone();
                }
                row["stage"] = step["stage"].clone();
                row["stage_sort"] = i(&step["stage_sort"]).into();
                row["stage_since"] = step["ts"].clone();
                row
            } else {
                if !test.matches(r, false) {
                    continue;
                }
                if !test.open {
                    hit.insert(j);
                }
                r.clone()
            };
            items.push(row);
            used.insert(j);
        }
        picked.insert(config_key(sc, idx), items);
    }
    let mut sections = Vec::new();
    for (idx, sc) in definitions.iter().enumerate() {
        let mut selection = Vec::new();
        if yes(&sc["sum_of"]) {
            let mut distinct = HashMap::new();
            for key in array(&sc["sum_of"]) {
                for r in picked.get(s(key)).into_iter().flatten() {
                    let pos = *distinct.entry(s(&r["id"])).or_insert_with(|| {
                        selection.push(r);
                        selection.len() - 1
                    });
                    selection[pos] = r;
                }
            }
        } else {
            selection.extend(picked[&config_key(sc, idx)].iter());
        }
        sections.push(summary(sc, &definitions, &selection, origin, v.now));
    }
    let counts = sections.iter().map(|r| i(&r["count"])).collect::<Vec<_>>();
    for (index, sc) in sections.iter_mut().enumerate() {
        let share = |total: i64| (total > 0).then(|| counts[index] as f64 / total as f64);
        sc["share_of_first"] = share(counts[0]).into();
        sc["share_of_prev"] = share(if index == 0 { 0 } else { counts[index - 1] }).into();
        sc["share_of_total"] = share(used.len() as i64).into();
    }
    let mut other_pos = HashMap::new();
    let mut other = vec![];
    if !fact {
        for (j, r) in eligible
            .iter()
            .enumerate()
            .filter(|(j, _)| !hit.contains(j))
        {
            let pos = *other_pos
                .entry((s(&r["category"]), s(&r["stage"])))
                .or_insert_with(|| {
                    other.push(
                        json!({"category":eligible[j]["category"],"stage":r["stage"],"count":0}),
                    );
                    other.len() - 1
                });
            increment(&mut other[pos], 0.);
        }
        other.sort_by_key(|r| std::cmp::Reverse(i(&r["count"])));
    }
    let order = |a: &Value, b: &Value| s(&a["name"]).cmp(s(&b["name"]));
    let mut cats = cats.into_values().collect::<Vec<_>>();
    cats.sort_by(order);
    let mut phone = phone.into_values().collect::<Vec<_>>();
    phone.sort_by(order);
    let mut deps = choices.into_values().collect::<Vec<_>>();
    deps.sort_by(|a, b| {
        s(&a["value"])
            .is_empty()
            .cmp(&s(&b["value"]).is_empty())
            .then_with(|| order(a, b))
    });
    let amount = sum(eligible
        .iter()
        .enumerate()
        .filter_map(|(j, r)| used.contains(&j).then(|| n(&r["amount"]))));
    Ok(
        json!({"kind":kind,"mode":mode,"config_key":cfg,"snapshot":snap,"history_from":history,
        "sections":sections,"total":used.len(),"total_amount":amount,"other_stages":other,
        "filters":{"directions":TAGS.iter().map(|(key,label)|json!({"value":key,"name":label})).collect::<Vec<_>>(),
        "responsibles":phone,"departments":deps,"categories":cats},
        "applied":{"login":logins.iter().copied().collect::<Vec<_>>().join(","),"logins":logins,
        "category":cat,"directions":chosen,"departments":departments,"date_from":from,"date_to":to,"date_field":field}}),
    )
}

type Times = BTreeMap<(String, String), (i64, usize)>;
fn average_times(times: Times) -> Vec<Value> {
    let mut result=times.into_iter().map(|((uid,name),(sum,k))|json!({
        "id":uid,"name":name,"count":k,"seconds":(sum as f64/k as f64).round_ties_even() as i64
    })).collect::<Vec<_>>();
    result.sort_by_cached_key(|r| s(&r["name"]).to_lowercase());
    result
}
pub(super) fn marketing_author(config: &Value) -> Option<&Value> {
    let pinned = id(&config["marketing"]["author_id"]);
    let mut candidates = array(&config["employees"]).iter().filter(|e| {
        e["position"] == "marketing"
            && yes(&e["b24_user_id"])
            && (pinned.is_empty() || pinned == id(&e["b24_user_id"]))
    });
    let author = candidates.next()?;
    candidates.next().is_none().then_some(author)
}
fn marketing(v: &View<'_>, from: &str, to: &str) -> Checked<Value> {
    let team = q(v, "department");
    let managers: Vec<_> = q(v, "manager")
        .split(',')
        .filter(|k| !k.is_empty())
        .collect();
    let tags: Vec<_> = q(v, "tag")
        .trim()
        .split('|')
        .filter(|k| !k.is_empty())
        .collect();
    if managers.len() > 50
        || managers
            .iter()
            .any(|k| k.len() > 16 || k.starts_with('0') || !k.bytes().all(|b| b.is_ascii_digit()))
        || tags.len() > 50
        || tags.iter().any(|t| t.chars().count() > 120)
        || team.chars().count() > 150
    {
        return Err("filter".into());
    }
    let staff = array(&v.cfg["employees"]);
    let Some(author) = marketing_author(v.cfg) else {
        return Ok(json!({"available":false,"message":"Не определён автор маркетинговых лидов."}));
    };
    let uid = id(&author["b24_user_id"]);
    let mut excluded = array(&v.cfg["marketing"]["funnel_excluded_ids"])
        .iter()
        .map(id)
        .collect::<HashSet<_>>();
    excluded.insert(uid.clone());
    let depts: HashMap<_, _> = staff
        .iter()
        .filter(|e| yes(&e["b24_user_id"]))
        .map(|e| (id(&e["b24_user_id"]), group_key(s(&e["department"]))))
        .collect();
    let user_scope = roster(v).map(|p| s(&p["login"])).collect::<HashSet<_>>();
    let outside = staff
        .iter()
        .filter(|e| !user_scope.contains(s(&e["login"])))
        .map(|e| id(&e["b24_user_id"]))
        .collect::<HashSet<_>>();
    let allowed =
        |k: &str| v.me["role"] == "manager" || (!outside.contains(k) && depts.contains_key(k));
    let identity = [s(&author["login"]), &uid];
    let months=rows(v.db,"SELECT month,updated,funnel FROM marketing_months WHERE login=? AND author=? ORDER BY month",identity)?;
    if months.is_empty() {
        return Ok(json!({"available":false,"message":"Данные воронки ещё не загружены."}));
    }
    let history: Option<(String, String, String)> =
        v.db.query_row(
            "SELECT before_month,updated,funnel FROM marketing_funnel_history
        WHERE login=? AND author=?",
            identity,
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
        )
        .optional()?;
    let stamp = months
        .iter()
        .map(|m| s(&m["updated"]))
        .max()
        .ok_or("time")?;
    let history_stamp = history.as_ref().map(|h| h.1.as_str());
    let mut series = serde_json::Map::new();
    let mut periods = BTreeSet::new();
    if let Some((_, _, raw)) = &history {
        for r in serde_json::from_str::<Vec<Value>>(raw)? {
            if allowed(s(&r["owner"])) {
                series.insert(id(&r["id"]), r);
            }
        }
    }
    for m in &months {
        if history
            .as_ref()
            .is_some_and(|h| s(&m["month"]) < h.0.as_str())
        {
            continue;
        }
        periods.insert(s(&m["month"]).to_owned());
        for r in serde_json::from_str::<Vec<Value>>(s(&m["funnel"]))? {
            series.insert(id(&r["id"]), r);
        }
    }
    series.retain(|_, r| allowed(s(&r["owner"])) && !excluded.contains(s(&r["owner"])));
    for r in series.values() {
        periods.insert(s(&r["created"]).get(..7).ok_or("date")?.into());
    }
    let defaults = from.is_empty() && to.is_empty();
    let start = if defaults {
        series
            .values()
            .filter_map(|r| s(&r["created"]).get(..10))
            .min()
            .map(str::to_string)
            .unwrap_or_else(|| format!("{}-01", periods.first().map_or("", String::as_str)))
    } else {
        from.to_owned()
    };
    let end = if defaults {
        stamp.get(..10).ok_or("date")?
    } else {
        to
    };
    let selected = periods
        .iter()
        .filter(|m| {
            start.get(..7).is_none_or(|a| m.as_str() >= a)
                && end.get(..7).is_none_or(|b| m.as_str() <= b)
        })
        .cloned()
        .collect::<Vec<_>>();
    let origin = s(&v.cfg["portal_origin"]);
    let mut data = vec![];
    let mut tag_counts = BTreeMap::<String, usize>::new();
    let mut by_dept = BTreeMap::<String, usize>::new();
    let mut by_owner = BTreeMap::<String, (String, usize)>::new();
    let (mut times, mut exact) = (Times::new(), Times::new());
    let (mut deals, mut won, mut pending) = (HashSet::new(), HashSet::new(), HashSet::new());
    for (_, mut r) in series {
        if !inside(s(&r["created"]), &start, end) {
            continue;
        }
        let owner = id(&r["owner"]);
        let dept = depts.get(&owner).copied().unwrap_or("");
        *by_dept.entry(dept.into()).or_default() += 1;
        if !team.is_empty() && (if team == "_none" { "" } else { team }) != dept {
            continue;
        }
        let row_tags = array(&r["tags"]).iter().map(s).collect::<HashSet<_>>();
        for label in &row_tags {
            *tag_counts.entry(label.to_string()).or_default() += 1;
        }
        let stat = by_owner.entry(owner.clone()).or_default();
        stat.0 = id(&r["manager"]);
        stat.1 += 1;
        if (!managers.is_empty() && !managers.contains(&owner.as_str()))
            || (!tags.is_empty() && !tags.iter().any(|t| row_tags.contains(t)))
        {
            continue;
        }
        r["url"] = url(origin, "lead", &id(&r["id"]));
        r["company_url"] = url(origin, "company", &id(&r["company"]));
        for key in ["deals", "check"] {
            let mut list = vec![];
            for mut deal in array(&r[key]).iter().cloned() {
                if !allowed(s(&deal["owner"])) {
                    continue;
                }
                let identity = id(&deal["id"]);
                if key == "check" {
                    pending.insert(identity.clone());
                } else {
                    deals.insert(identity.clone());
                    if yes(&deal["won"]) {
                        won.insert(identity.clone());
                    }
                }
                if excluded.contains(s(&deal["owner"])) {
                    deal["owner"] = Value::Null;
                }
                deal["url"] = url(origin, "deal", &identity);
                list.push(deal);
            }
            r[key] = list.into();
        }
        let visible = |x: &Value| allowed(s(&x["owner"])) && !excluded.contains(s(&x["owner"]));
        if yes(&r["assignment"]) && !visible(&r["assignment"]) {
            r["assignment"] = Value::Null;
        }
        if !yes(&r["first"]) || yes(&r["no_touch"]) {
            r["taken"] = Value::Null;
        }
        if yes(&r["first"]) {
            if !visible(&r["first"]) {
                r["first"] = json!({"name":"Другой сотрудник","kind":"Касание","at":null});
                r["seconds"] = Value::Null;
                r["exact_seconds"] = Value::Null;
            } else {
                let first = &r["first"];
                let identity = (id(&first["owner"]), id(&first["name"]));
                for (field, stats) in [("seconds", &mut times), ("exact_seconds", &mut exact)] {
                    if let Some(seconds) = r[field].as_f64() {
                        let group = stats.entry(identity.clone()).or_default();
                        group.0 += seconds as i64;
                        group.1 += 1;
                    }
                }
                r["first"]["url"] = url(origin, "activity", &id(&r["first"]["id"]));
            }
        }
        data.push(r);
    }
    data.sort_by_cached_key(|r| {
        std::cmp::Reverse((
            id(&r["created"]),
            id(&r["id"]).parse::<u64>().unwrap_or_default(),
        ))
    });
    let mut people = by_owner
        .into_iter()
        .map(|(k, (name, count))| json!({"id":k,"name":name,"count":count}))
        .collect::<Vec<_>>();
    people.sort_by_cached_key(|p| s(&p["name"]).to_lowercase());
    let departments = by_dept
        .into_iter()
        .map(|(d, c)| json!({"id":d,"name":if d.is_empty(){"Без отдела"}else{&d},"count":c}))
        .collect::<Vec<_>>();
    let count = |field: &str| data.iter().filter(|r| yes(&r[field])).count();
    let total = data.len();
    let created = count("deals");
    let won_count = data
        .iter()
        .filter(|r| array(&r["deals"]).iter().any(|d| yes(&d["won"])))
        .count();
    let pct = |value: usize| (total != 0).then(|| round(value as f64 * 100. / total as f64, 2));
    Ok(json!({
        "available":true,"months":periods,"selected":selected,"author":author["name"],"stamp":stamp,
        "history_complete":history_stamp==Some(stamp),"history_updated":history_stamp,"start":start,"end":end,
        "steps":{"total":total,"taken":count("taken"),"meeting":count("meeting"),"request":count("request"),"created":deals.len(),"won":won.len()},
        "created_leads":created,"won_leads":won_count,"created_pct":pct(created),"won_pct":pct(won_count),
        "no_touch":count("no_touch"),"unknown_touch":count("unknown_touch"),"unmatched":pending.len(),
        "missing_assignment":total-count("distributed"),"assignments":count("assignment"),
        "managers":average_times(times),"exact_managers":average_times(exact),
        "filters":{"departments":departments,"managers":people,"tags":tag_counts.keys().collect::<Vec<_>>(),"tag_counts":tag_counts},
        "rows":data
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_tags_and_directions() {
        assert_eq!(directions("all").unwrap(), None);
        assert!(directions("bpla,tagged").is_err());
        assert_eq!(directions("epc,epc").unwrap(), Some(vec!["epc"]));
        assert!(has_tag(
            &json!(r#"["ерс подрядчики", "ОП"]"#),
            &directions("epc").unwrap()
        ));
        assert!(has_tag(
            &json!("другое; Инвестиции"),
            &directions("tagged").unwrap()
        ));
        assert!(!has_tag(&json!("неKPI"), &directions("kpi").unwrap()));
    }
    #[test]
    fn periods_stage_and_links() {
        let now = NaiveDate::from_ymd_opt(2026, 12, 24)
            .unwrap()
            .and_hms_opt(11, 10, 9)
            .unwrap();
        assert_eq!(days("2026-12-22T11:10:10+05:00", now), Some(1));
        assert_eq!(days("2026-12-25T02:00:00", now), Some(0));
        assert_eq!(days("", now), None);
        assert_eq!(
            url("https://example.test", "deal", "001"),
            json!("https://example.test/crm/deal/details/1/")
        );
        assert_eq!(url("https://example.test", "user", "0"), Value::Null);
        let definition = Section::new(&json!({"stage_names":["Работа"],"category_ids":[1]}));
        assert!(definition.matches(&json!({"category_id":"1","stage":" работа "}), false));
        assert!(!definition.matches(&json!({"category_id":"2","stage":"Работа"}), false));
    }
}

#[cfg(test)]
mod marketing_tests {
    use super::*;
    #[test]
    fn hide_foreign_touch_exclude_disabled_do_not_count_companies_as_deals() {
        unsafe {
            rusqlite::ffi::sqlite3_initialize();
        }
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE marketing_months(login TEXT,author TEXT, month TEXT,updated TEXT,funnel TEXT);
            CREATE TABLE marketing_funnel_history(login TEXT,author TEXT,before_month TEXT,updated TEXT,funnel TEXT);").unwrap();
        let base = json!({"id":"1","owner":"2","company":"1","manager":"Тест","created":"2026-12-01",
          "tags":["Тест"],"taken":"2026-12-02","no_touch":false,"deals":[{"id":"555","won":true,"owner":"5"}],
          "check":[{"id":"555","won":true,"owner":"2"}],"first":{"id":"3","owner":"5","name":"Скрытый"},"seconds":100,"exact_seconds":98});
        let mut excluded = base.clone();
        excluded["id"] = "3".into();
        excluded["owner"] = "4".into();
        let mut own = base.clone();
        own["id"] = "10".into();
        own["owner"] = "1".into();
        db.execute(
            "INSERT INTO marketing_months VALUES('m','1','2026-12','2026-12-15',?)",
            [json!([base, excluded, own]).to_string()],
        )
        .unwrap();
        let cfg = json!({"marketing":{"author_id":1,"funnel_excluded_ids":[4]},"employees":[
        {"login":"m","b24_user_id":1,"position":"marketing"},{"login":"viewer","b24_user_id":2}]});
        let q = HashMap::from([("kind".into(), "marketing".into())]);
        let me = json!({"login":"viewer","b24_user_id":2,"role":"employee"});
        let v = View {
            db: &db,
            cfg: &cfg,
            rules: &Value::Null,
            me: &me,
            q: &q,
            body: &Value::Null,
            method: "GET",
            now: NaiveDateTime::default(),
            path: "/api/funnel",
        };
        let x = build(&v).unwrap();
        assert_eq!(x["steps"]["total"], 1);
        assert_eq!(x["unmatched"], 1);
        assert_eq!(x["steps"]["won"], 0);
        assert!(x["rows"][0]["seconds"].is_null());
        assert!(!x.to_string().contains("Скрытый"));
    }
}

//! Sales panel, object registry and actions. Channel and employee filters
//! apply to the calculated panel. Access restrictions apply to every source.
use super::catalog::*;
use super::{
    access, or, parse_date, text, truth, HashMap, Map, NaiveDateTime, Period, Reader, Result,
    Value, View,
};
use chrono::TimeDelta;
use serde_json::json;
use std::collections::HashSet;

const ALL: &str = "Все";
const MISSING_LINK: &str = "Нет связи";
const FAR: &str = "9999-12-31T00:00";

struct Filter<'a> {
    emp: &'a str,
    channel: &'a str,
    now: NaiveDateTime,
}

impl Filter<'_> {
    fn includes(&self, employee: &Value, channel: &Value) -> bool {
        (self.emp == ALL || *employee == self.emp)
            && (self.channel == ALL || *channel == self.channel)
    }
}

fn due(value: &Value) -> Option<NaiveDateTime> {
    let source = value.as_str()?;
    let s = source.get(..16).unwrap_or(source);
    NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M")
        .ok()
        .or_else(|| NaiveDateTime::parse_from_str(s, "%Y-%m-%d %H:%M").ok())
        .or_else(|| parse_date(s)?.and_hms_opt(0, 0, 0))
}

fn order_word(c: char) -> bool {
    c == '-' || c == '_' || c.is_alphanumeric()
}

fn includes_order(document: &str, order: &str) -> bool {
    document.match_indices(order).any(|(i, _)| {
        !document[..i].chars().next_back().is_some_and(order_word)
            && !document[i + order.len()..]
                .chars()
                .next()
                .is_some_and(order_word)
    })
}

fn identity(raw: &str) -> Option<(&'static str, &str)> {
    let (kind, id) = raw.strip_prefix("Б24-")?.split_once('-')?;
    if id.is_empty() || !id.bytes().all(|c| c.is_ascii_digit()) {
        return None;
    }
    match kind {
        "С" => Some(("deal", id)),
        "Л" => Some(("lead", id)),
        _ => None,
    }
}

fn crm_url(origin: Option<&str>, kind: &str, id: &str) -> Option<String> {
    let base = origin?;
    let kind = kind.to_ascii_lowercase();
    if !matches!(kind.as_str(), "lead" | "deal" | "company" | "contact") {
        return None;
    }
    let id = access::bitrix_id(&json!(id))?;
    Some(format!("{base}/crm/{kind}/details/{id}/"))
}

#[derive(Default)]
struct Debt {
    sum: f64,
    correction: f64,
    earliest: Option<String>,
    open: bool,
}

impl Debt {
    fn record(&mut self, row: &Value) {
        let amount = row["amount"].as_f64().unwrap_or_default();
        if amount <= 0.0 || truth(&row["paid_date"]) {
            return;
        }
        self.open = true;
        let next = self.sum + amount;
        self.correction += if self.sum >= amount {
            (self.sum - next) + amount
        } else {
            (amount - next) + self.sum
        };
        self.sum = next;
        if let Some(date) = row["due_date"].as_str().filter(|s| !s.is_empty()) {
            if self.earliest.as_deref().is_none_or(|saved| date < saved) {
                self.earliest = Some(date.to_string());
            }
        }
    }
}

struct Sources<'a> {
    origin: Option<&'a str>,
    crm: HashMap<String, Value>,
    handed: HashMap<String, Value>,
    signed: Vec<String>,
    debts: HashMap<String, Debt>,
}

impl<'a> Sources<'a> {
    fn read(reader: &Reader<'_>, cfg: &'a Value) -> Result<Self> {
        let mut crm = HashMap::new();
        for row in reader.rows("crm_deals", "id,client,client_ref", "1", "")? {
            crm.insert(text(&row["id"]).to_owned(), row);
        }
        let mut handed = HashMap::new();
        for row in reader.rows(
            "supply_funnel",
            "customer_order,doc",
            "stage='ordered' AND customer_order<>''",
            "",
        )? {
            handed.insert(
                text(&row["customer_order"]).trim().to_owned(),
                row["doc"].clone(),
            );
        }
        let signed = reader
            .rows("sales", "doc", "signed=1", "")?
            .iter()
            .map(|r| text(&r["doc"]).to_owned())
            .collect();
        let mut debts: HashMap<String, Debt> = HashMap::new();
        for row in reader.rows(
            "receivables",
            "doc,amount,due_date,paid_date",
            "doc IS NOT NULL",
            "",
        )? {
            debts
                .entry(text(&row["doc"]).to_owned())
                .or_default()
                .record(&row);
        }
        Ok(Self {
            origin: access::portal_origin(cfg),
            crm,
            handed,
            signed,
            debts,
        })
    }

    fn enrich(&self, o: &mut Value) -> Result<()> {
        let mut auto = Vec::new();
        let mut client_url = Value::Null;
        if let Some((kind, raw)) = identity(text(&o["id"])) {
            let source = self.crm.get(&format!("{kind}{raw}"));
            let url = crm_url(self.origin, kind, raw);
            if self.origin.is_some() && !truth(&o["url"]) {
                o["url"] = json!(url);
                auto.push("url");
            }
            if let Some(source) = source {
                if !truth(&source["client"]) {
                    client_url = o["url"].clone();
                } else if let Some((kind, id)) = text(&source["client_ref"]).split_once(':') {
                    client_url = json!(crm_url(self.origin, kind, id));
                }
            }
        }
        let order = text(&o["order_1c"]).trim().to_owned();
        if !order.is_empty() {
            if let Some(doc) = self.handed.get(&order).filter(|_| !truth(&o["handover"])) {
                o["handover"] = json!("Принято");
                auto.push("handover");
                if !truth(&o["proof"]) {
                    o["proof"] = json!(format!(
                        "Заявка снабжения {}",
                        doc.as_str().ok_or("missing supply document")?
                    ));
                    auto.push("proof");
                }
            }
            if !truth(&o["docs"]) && self.signed.iter().any(|doc| includes_order(doc, &order)) {
                o["docs"] = json!("Принято");
                auto.push("docs");
            }
        }
        o["auto"] = json!(auto);
        o["client_url"] = client_url;
        let linked = truth(&o["order_1c"]);
        o["debt_1c"] = json!(linked);
        if linked {
            if let Some(debt) = self.debts.get(&order) {
                o["debt"] = if debt.open {
                    json!(debt.sum + debt.correction)
                } else {
                    json!(0)
                };
                if let Some(due) = &debt.earliest {
                    o["pay_due"] = json!(due);
                }
            } else {
                o["debt"] = json!(0.0);
            }
        }
        Ok(())
    }
}

fn missing(v: &Value) -> bool {
    v.is_null() || *v == "Нет"
}

fn needed(o: &Value, expected: &str) -> String {
    if expected == "Закрыто" {
        return String::new();
    }
    let proved = o["ready"] == "Готово" && truth(&o["proof"]);
    match text(&o["stage"]) {
        "Расчёт" | "Решение об участии" => {
            if FLAGS
                .iter()
                .any(|f| !matches!(text(&o[f[0]]), "Готово" | "Не требуется"))
            {
                return FLAGS
                    .iter()
                    .filter(|f| missing(&o[f[0]]))
                    .map(|f| format!("{}; ", f[1]))
                    .collect();
            }
            if FLAGS.iter().all(|f| o[f[0]] == "Не требуется") {
                return "Проверить применимость расчёта".into();
            }
            if proved {
                String::new()
            } else {
                "Подтверждение калькуляции".into()
            }
        }
        "Передача в исполнение" => {
            if o["handover"] == "Принято" && truth(&o["proof"]) {
                String::new()
            } else {
                "Приём заказа смежниками".into()
            }
        }
        "Приёмка и оплата" => {
            let mut s = if o["docs"] == "Принято" {
                String::new()
            } else {
                "Подтверждение приёмки; ".into()
            };
            if o["debt"].is_null() {
                s.push_str("Остаток долга не загружен");
            } else if o["debt"].as_f64().is_some_and(|v| v > 0.0) {
                s.push_str("Оплата клиента");
            }
            s
        }
        _ => {
            if proved {
                String::new()
            } else {
                expected.into()
            }
        }
    }
}

fn classify(o: &mut Value, filter: &Filter<'_>, today: &str) {
    let stage = STAGES.iter().position(|s| o["stage"] == s[0]);
    let (result, group) = stage.map_or(
        ("Не задан этап", "Не классифицирован"),
        |i| (STAGES[i][1], STAGES[i][2]),
    );
    let closed = result == "Закрыто";
    let need = if stage.is_some() {
        needed(o, result)
    } else {
        String::new()
    };
    let late = due(&o["due"]).is_some_and(|d| d < filter.now) && !need.is_empty() && !closed;
    let pre_exec =
        stage.is_none_or(|n| !STAGES[..=n].iter().any(|s| s[0] == "Передача в исполнение"));
    let pay = text(&o["pay_due"]);
    let debt_late = if o["debt"].as_f64().is_some_and(|v| v <= 0.0) {
        json!(0)
    } else if o["debt"].is_null() || pay.is_empty() {
        Value::Null
    } else if pay.get(..10).unwrap_or(pay) < today {
        o["debt"].clone()
    } else {
        json!(0)
    };
    o["closed"] = json!(closed);
    o["result"] = json!(result);
    o["no_stage"] = json!(stage.is_none());
    o["group"] = json!(group);
    o["need"] = json!(need);
    o["late"] = json!(late);
    o["no_due"] = json!(!closed && !truth(&o["due"]));
    o["pre_exec"] = json!(pre_exec);
    o["debt_late"] = debt_late;
    o["selected"] = json!(!closed && filter.includes(&o["emp"], &o["channel"]));
}

fn classify_action(a: &mut Value, o: Option<&Value>, filter: &Filter<'_>) {
    let active = o.is_some_and(|o| o["closed"] != true) && a["status"] != "Закрыто";
    let when = due(&a["due"]);
    let hours = if active {
        when.map(|d| (filter.now - d).num_hours().max(0))
    } else {
        Some(0)
    };
    let late = hours.unwrap_or_default() > 0;
    let critical = active
        && when.is_some_and(|d| d - filter.now <= TimeDelta::hours(48))
        && CRITICAL_KINDS.contains(&text(&a["kind"]));
    a["manager"] = o.map_or_else(|| json!(MISSING_LINK), |o| o["emp"].clone());
    a["channel"] = o.map_or(Value::Null, |o| o["channel"].clone());
    let selected = active && filter.includes(&a["manager"], &a["channel"]);
    let prio = if !selected {
        0
    } else if critical {
        1
    } else if late {
        2
    } else if when.is_some_and(|d| d.date() == filter.now.date()) {
        3
    } else if a["needs_id"] == "Да" || when.is_none() {
        4
    } else {
        0
    };
    a["active"] = json!(active);
    a["late_hours"] = json!(hours);
    a["critical"] = json!(critical);
    a["sales_late"] = json!(active && a["dept"] == "Продажи" && late);
    a["waiting"] = json!(active && a["status"] == "Ожидание" && a["dept"] != "Продажи");
    a["selected"] = json!(selected);
    a["prio"] = json!(prio);
    a["sort"] = if active && truth(&a["due"]) {
        a["due"].clone()
    } else {
        json!(FAR)
    };
}

fn late(a: &Value) -> bool {
    a["late_hours"].as_i64().is_some_and(|n| n > 0)
}

fn critical_card(a: &Value) -> Value {
    let tag = if a["critical"] == true {
        "Жёсткий срок"
    } else if a["sales_late"] == true {
        "Просрочка продаж"
    } else if late(a) {
        "Просрочка ожидания"
    } else if a["needs_id"] == "Да" {
        "Решение ИД"
    } else {
        "Сегодня"
    };
    let empty = json!("Нет данных");
    json!({"obj":a["obj_id"],"what":or(&a["what"],&empty),"who":or(&a["executor"],&empty),
        "due":a["due"],"late":late(a),"tag":tag})
}

fn question_card(a: &Value) -> Value {
    json!({"obj":a["obj_id"],"question":or(&a["question"],&json!("Сформулировать вопрос для ИД")),
        "due":a["due"],"late":late(a)})
}

fn queue(
    team: &Map<String, Value>,
    emp: &str,
    objects: &[&Value],
    actions: &[&Value],
) -> Vec<Value> {
    let mut result = Vec::new();
    let mut add = |id: &str, name: &Value, outside: bool| {
        let matches = |v: &Value| {
            if outside {
                !team.contains_key(text(v))
            } else {
                *v == id
            }
        };
        let rows: Vec<_> = objects.iter().filter(|o| matches(&o["emp"])).collect();
        let count = |kind: &str| rows.iter().filter(|o| o["type"] == kind).count();
        let count_actions = |key: &str| {
            actions
                .iter()
                .filter(|a| a[key] == true && matches(&a["manager"]))
                .count()
        };
        let late = count_actions("sales_late");
        let waiting = count_actions("waiting");
        if !outside || !rows.is_empty() || late > 0 || waiting > 0 {
            result.push(
                json!({"login":id,"name":name,"leads":count("Лид"),"deals":count("Сделка"),
                "exec":count("Исполнение"),"late":late,"waiting":waiting}),
            );
        }
    };
    for (id, name) in team {
        if emp == ALL || id == emp {
            add(id, name, false);
        }
    }
    if emp == ALL {
        add("", &json!("Вне отдела ОП / без сотрудника"), true);
    }
    result
}

fn panel(
    objects: &[Value],
    actions: &[Value],
    team: &Map<String, Value>,
    filter: &Filter<'_>,
) -> Value {
    let selected: Vec<_> = objects.iter().filter(|o| o["selected"] == true).collect();
    let active: Vec<_> = actions.iter().filter(|a| a["selected"] == true).collect();
    let with_action: HashSet<_> = actions
        .iter()
        .filter(|a| a["active"] == true && a["dept"] == "Продажи")
        .map(|a| text(&a["obj_id"]))
        .collect();
    let mut ranked: Vec<_> = active
        .iter()
        .copied()
        .filter(|a| truth(&a["prio"]))
        .collect();
    ranked.sort_by(|x, y| {
        (x["prio"].as_i64(), text(&x["sort"])).cmp(&(y["prio"].as_i64(), text(&y["sort"])))
    });
    let mut asks: Vec<_> = active
        .iter()
        .copied()
        .filter(|a| a["needs_id"] == "Да")
        .collect();
    asks.sort_by(|x, y| text(&x["sort"]).cmp(text(&y["sort"])));
    let action_count = |key: &str| active.iter().filter(|a| a[key] == true).count();
    let today = active
        .iter()
        .filter(|a| due(&a["due"]).is_some_and(|d| d.date() == filter.now.date()))
        .count();
    let mut groups = Vec::new();
    let mut drill = Map::new();
    for &group in GROUPS {
        let mut members = Vec::new();
        let mut late = 0usize;
        for o in selected.iter().filter(|o| o["group"] == group) {
            late += usize::from(o["late"] == true);
            members.push(json!({"id":o["id"],"url":o["url"],"client_url":o["client_url"],"client":o["client"],
                "emp":team.get(text(&o["emp"])).unwrap_or(&o["emp"]),"stage":o["stage"],
                "need":o["need"],"due":o["due"],"late":o["late"]}));
        }
        groups.push(json!({"group":group,"total":members.len(),"late":late}));
        drill.insert(group.to_owned(), Value::Array(members));
    }
    let need: Vec<_> = FLAGS
        .iter()
        .map(|[field, _, title]| {
            let count = selected
                .iter()
                .filter(|o| o["group"] == "Расчёт / решение" && missing(&o[*field]))
                .count();
            json!({"title":title,"count":count})
        })
        .collect();
    let mut out = json!({
        "now":filter.now.format("%Y-%m-%dT%H:%M").to_string(),"channel":filter.channel,"emp":filter.emp,
        "tiles":{"today":today,"hard":action_count("critical"),"sales_late":action_count("sales_late"),
                 "waiting":action_count("waiting")},
        "objects":selected.len(),
        "no_action":selected.iter().filter(|o|!with_action.contains(text(&o["id"]))).count(),
        "no_due":selected.iter().filter(|o|o["no_due"]==true).count(),
        "no_stage":selected.iter().filter(|o|o["no_stage"]==true).count(),
        "critical":ranked.into_iter().take(6).map(critical_card).collect::<Vec<_>>(),
        "groups":groups,"need":need,"queue":queue(team,filter.emp,&selected,&active),
        "ask_count":asks.len(),"ask":asks.into_iter().take(4).map(question_card).collect::<Vec<_>>(),
        "control":{"no_link":actions.iter().filter(|a|a["manager"]==MISSING_LINK).count(),
                   "no_due":active.iter().filter(|a|a["late_hours"].is_null()).count()}
    });
    out["drill"] = Value::Object(drill);
    out
}

pub(super) fn build(reader: &Reader<'_>, period: Period, view: &View<'_>) -> Result<Value> {
    let value = |key: &str| {
        view.q
            .get(key)
            .map(String::as_str)
            .filter(|s| !s.is_empty())
            .unwrap_or(ALL)
    };
    let filter = Filter {
        emp: value("emp"),
        channel: value("channel"),
        now: period.now,
    };
    let mut team = Map::new();
    let mut stmt = reader
        .db
        .prepare("SELECT login,name FROM employees WHERE department='ОП' ORDER BY sort")?;
    let mut staff = stmt.query([])?;
    while let Some(row) = staff.next()? {
        let login = row.get::<_, String>(0)?;
        if reader.names.contains_key(login.as_str()) {
            team.insert(login, json!(row.get::<_, Option<String>>(1)?));
        }
    }
    let source = Sources::read(reader, view.cfg)?;
    let today = period.now.date().to_string();
    // The department-scoped Python view selects rowid explicitly; its public
    // JSON therefore includes rowid only for department-scoped reports.
    let fields = if reader.scope.is_some() {
        "rowid,*"
    } else {
        "*"
    };
    let mut objects = reader.rows("sales_objects", fields, "1", "ORDER BY rowid")?;
    for row in &mut objects {
        source.enrich(row)?;
        classify(row, &filter, &today);
    }
    let lookup: HashMap<_, _> = objects.iter().map(|o| (text(&o["id"]), o)).collect();
    let mut actions = reader.rows("sales_actions", "*", "1", "ORDER BY ord")?;
    for action in &mut actions {
        let object = lookup.get(text(&action["obj_id"])).copied();
        classify_action(action, object, &filter);
    }
    let mut result = json!({
        "options":{"types":TYPES,"channels":CHANNELS,"stages":STAGES.iter().map(|s|s[0]).collect::<Vec<_>>(),
            "flags":FLAG_OPTS,"ready":READY_OPTS,"accept":ACCEPT_OPTS,"depts":DEPTS,
            "kinds":KINDS,"statuses":STATUSES,"yn":YN},
        "flags":FLAGS.iter().map(|s|[s[0],s[1]]).collect::<Vec<_>>(),"stages":STAGES,
    });
    result["panel"] = panel(&objects, &actions, &team, &filter);
    result["objects"] = Value::Array(objects);
    result["actions"] = Value::Array(actions);
    result["team"] = Value::Object(team);
    Ok(result)
}

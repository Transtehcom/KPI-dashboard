use super::*;
use regex::Regex;
use rusqlite::{params, OptionalExtension};
use std::sync::LazyLock;

const DISPLAY: [&str; 8] = [
    "Название",
    "Реквизит: ИНН",
    "Рабочий телефон",
    "Мобильный телефон",
    "Рабочий e-mail",
    "Корпоративный сайт",
    "Регион",
    "Теги отдела снабжения",
];
const CARD: [&str; 6] = [
    "ИНН",
    "Регион",
    "Рабочий телефон",
    "Мобильный телефон",
    "Рабочий e-mail",
    "Корпоративный сайт",
];
const GROUPS: &[&str] = &[
    "ГК", "ТК", "ТД", "ТПК", "ПКФ", "ПТК", "НПК", "НПП", "НПО", "НТЦ", "СК", "ПФ", "АКБ",
];
static LEGAL: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
    r"(?i)\b(ООО|АО|ПАО|НАО|ОАО|ЗАО|ИП|ГУП|МУП|ФГУП|ФГБУ|ГБУ|МБУ|ФКУ|ГКУ|АНО|НКО|НП|ПТ|КФХ|СНТ|ГК|ТК|ТД|ТПК|ПКФ|ПТК|НПК|НПП|НПО|НТЦ|СК|ПФ|АКБ)\b").unwrap()
});
static SPELLING: LazyLock<Vec<(Regex, &str)>> = LazyLock::new(|| {
    [
        ("общество с ограниченной ответственностью", "ООО"),
        ("публичное акционерное общество", "ПАО"),
        ("открытое акционерное общество", "ОАО"),
        ("закрытое акционерное общество", "ЗАО"),
        ("акционерное общество", "АО"),
        ("индивидуальный предприниматель", "ИП"),
        ("группа компаний", "ГК"),
    ]
    .into_iter()
    .map(|(a, b)| (Regex::new(&format!(r"(?i)\b{a}\b")).unwrap(), b))
    .collect()
});
static EMPTY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\(\s*\)|\[\s*\]").unwrap());
fn normalize(x: &str) -> String {
    x.to_lowercase().replace('ё', "е")
}
fn compact(x: &str) -> String {
    x.split_whitespace().collect::<Vec<_>>().join(" ")
}
fn company_name(input: &str) -> String {
    let mut text = compact(input);
    for (form, abbr) in SPELLING.iter() {
        if let std::borrow::Cow::Owned(changed) = form.replace_all(&text, *abbr) {
            text = changed;
        }
    }
    let mut suffix = vec![];
    let mut parts = String::new();
    let mut previous = 0;
    for m in LEGAL.find_iter(&text) {
        let word = m.as_str().to_uppercase();
        if !suffix.contains(&word) {
            suffix.push(word);
        }
        parts.push_str(&text[previous..m.start()]);
        previous = m.end();
    }
    parts.push_str(&text[previous..]);
    let cleaned = compact(&EMPTY.replace_all(&parts, ""));
    let mut name = cleaned.trim_matches([' ', ',', ';', '-', '–', '—']);
    for (a, b) in [('"', '"'), ('\'', '\''), ('«', '»'), ('„', '“'), ('“', '”')] {
        if let Some(after) = name.strip_prefix(a) {
            let count = if a == b { 2 } else { 1 };
            if name.ends_with(b)
                && name.matches(a).count() == count
                && name.matches(b).count() == count
            {
                name = after.strip_suffix(b).unwrap_or_default().trim();
            } else if !after.contains(a) && (a == b || !name.contains(b)) {
                name = after.trim();
            }
        }
    }
    if name.is_empty() {
        return text;
    }
    suffix.sort_by_key(|x| !GROUPS.contains(&x.as_str()));
    if suffix.is_empty() {
        name.into()
    } else {
        format!("{name}, {}", suffix.join(" "))
    }
}

static REGIONS: LazyLock<HashMap<String, String>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../app/supplier_regions.json")).unwrap()
});
fn region_key(v: &str) -> String {
    normalize(v)
        .split(|c: char| !(c.is_ascii_lowercase() || ('а'..='я').contains(&c)))
        .filter(|w| {
            !matches!(
                *w,
                "республика"
                    | "респ"
                    | "область"
                    | "обл"
                    | "край"
                    | "город"
                    | "г"
                    | "россия"
                    | "российская"
                    | "федерация"
                    | "рф"
                    | "автономный"
                    | "автономная"
                    | "авт"
                    | "округ"
                    | "ао"
            )
        })
        .collect()
}
static REGION_KEYS: LazyLock<HashMap<String, String>> = LazyLock::new(|| {
    let mut keys: HashMap<String, String> = REGIONS
        .iter()
        .map(|(k, v)| (region_key(v), k.clone()))
        .collect();
    for (code, values) in [
        ("14", "Саха;Якутия"),
        ("15", "Северная Осетия;Алания"),
        ("13", "Саранск"),
        (
            "16",
            "Татарстан;Татарстан Татарстан;Казань;Набережные Челны",
        ),
        ("21", "Чувашия;Чувашская;Чувашская Республика Чувашия"),
        ("42", "Кемеровская область;Кузбасс"),
        ("54", "Новосибирск"),
        ("59", "Пермь"),
        ("66", "Екатеринбург"),
        ("86", "Ханты-Мансийский округ;ХМАО;Югра"),
        ("72", "Тюмень"),
        ("74", "Челябинскаяобласть"),
        ("78", "С-Петербург;Санкт-Петербург Финляндский округ"),
        ("89", "ЯНАО"),
    ] {
        for alias in values.split(';') {
            keys.insert(region_key(alias), code.to_string());
        }
    }
    keys
});
fn region(value: &str) -> String {
    let mut result = vec![];
    for part in value.split(';').map(str::trim).filter(|x| !x.is_empty()) {
        let code = if part.len() <= 2 && part.bytes().all(|c| c.is_ascii_digit()) {
            format!("{part:0>2}")
        } else {
            REGION_KEYS
                .get(&region_key(part))
                .cloned()
                .unwrap_or_default()
        };
        let Some(name) = REGIONS.get(&code) else {
            return String::new();
        };
        let display = format!("{code}-{name}");
        if !result.contains(&display) {
            result.push(display);
        }
    }
    result.join("; ")
}

pub fn directory(v: &View<'_>) -> Checked<Value> {
    let query = normalize(q(v, "search"));
    let words: Vec<_> = query.split_whitespace().collect();
    let mut regions = HashMap::new();
    let cutoff = (v.now - chrono::Duration::days(30))
        .format("%Y-%m-%dT%H:%M:%S")
        .to_string();
    for row in rows(
        v.db,
        "SELECT supplier_key,region FROM supplier_region_enrichment WHERE checked_at>=?",
        [cutoff],
    )? {
        regions.insert(s(&row["supplier_key"]).to_owned(), row["region"].clone());
    }
    let mut stmt =
        v.db.prepare("SELECT id,fields FROM supplier_directory ORDER BY name COLLATE NOCASE,id")?;
    let mut query = stmt.query([])?;
    let mut items = Vec::new();
    while let Some(row) = query.next()? {
        let id: String = row.get(0)?;
        let mut fields: Value = serde_json::from_str(row.get_ref(1)?.as_str()?)?;
        let name = company_name(s(&fields["Название"]));
        fields["Название"] = name.clone().into();
        let raw = s(&fields["Регион"]).trim();
        let display = region(raw);
        fields["Регион"] = if !display.is_empty() {
            display.into()
        } else {
            let inn = s(&fields["Реквизит: ИНН"]).trim();
            let key = if matches!(inn.len(), 10 | 12) && inn.bytes().all(|b| b.is_ascii_digit()) {
                format!("inn:{inn}")
            } else {
                format!("ref:{id}")
            };
            regions.get(&key).cloned().unwrap_or_else(|| raw.into())
        };
        if !words.is_empty() {
            let content = normalize(
                &fields
                    .as_object()
                    .ok_or("fields")?
                    .values()
                    .map(|val| match val {
                        Value::Null => "None".to_owned(),
                        Value::String(x) => x.clone(),
                        _ => val.to_string(),
                    })
                    .collect::<Vec<_>>()
                    .join(" "),
            );
            if !words.iter().all(|w| content.contains(*w)) {
                continue;
            }
        }
        items.push((name.to_lowercase(), id, fields));
    }
    items.sort_by(|x, y| x.0.cmp(&y.0).then(x.1.cmp(&y.1)));
    let list = items
        .into_iter()
        .map(|(_, id, fields)| json!({"id":id,"fields":fields}))
        .collect::<Vec<_>>();
    Ok(
        json!({"mode":"directory","list":list,"columns":DISPLAY,"meta":meta(v.db,"directory_")?,"refreshing":false}),
    )
}

pub fn carriers(v: &View<'_>) -> Checked<Value> {
    let allowed: HashSet<_> = roster(v).map(|p| s(&p["login"])).collect();
    let mut seen: HashMap<String, usize> = HashMap::new();
    let mut out: Vec<Vec<Value>> = Vec::new();
    for row in rows(v.db,"SELECT trim(carrier) AS name,doc,dt,route,carrier_key,carrier_card,emp FROM forwarder_orders
        WHERE coalesce(deleted,0)=0 AND trim(coalesce(carrier,''))<>'' ORDER BY dt DESC,created_at DESC,doc DESC,id DESC",[])?{
        if v.me["role"]!="manager" && !allowed.contains(s(&row["emp"])) {continue;}
        let key=if yes(&row["carrier_key"]){s(&row["carrier_key"]).to_owned()}else{s(&row["name"]).to_lowercase()};
        if let Some(&j)=seen.get(&key){out[j][1]=(i(&out[j][1])+1).into();continue;}
        let mut record=vec![row["name"].clone(),1.into(),row["doc"].clone(),row["dt"].clone(),row["route"].clone()];
        let extra:Value=if yes(&row["carrier_card"]){serde_json::from_str(s(&row["carrier_card"]))?}else{json!({})};
        record.extend(CARD.iter().map(|&field|extra[field].clone()));
        seen.insert(key,out.len());out.push(record);
    }
    out.sort_by_cached_key(|r| s(&r[0]).to_lowercase());
    let mut columns = vec![
        "Перевозчик",
        "Поручений",
        "Последнее поручение",
        "Дата поручения",
        "Маршрут последнего поручения",
    ];
    columns.extend(CARD);
    Ok(json!({"columns":columns,"rows":out}))
}

fn meta(db: &Connection, prefix: &str) -> Checked<Value> {
    let mut value = json!({});
    for what in ["synced_at", "error"] {
        let v: Option<String> = db
            .query_row(
                "SELECT value FROM supplier_meta WHERE key=?",
                [format!("{prefix}{what}")],
                |r| r.get(0),
            )
            .optional()?
            .flatten();
        value[what] = v
            .filter(|value| !value.is_empty() || (!prefix.is_empty() && what == "synced_at"))
            .into();
    }
    Ok(value)
}

fn bought(db: &Connection) -> Checked<HashSet<String>> {
    let mut stmt = db.prepare("SELECT DISTINCT partner_key FROM supplier_lines")?;
    let set = stmt
        .query_map([], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(set)
}
#[derive(Default)]
struct Partner {
    key: String,
    name: String,
    inn: Option<String>,
    last: String,
    items: HashSet<String>,
    docs: HashSet<String>,
    amounts: Vec<f64>,
    priced: i64,
    best: i64,
    chosen: i64,
    matches: Vec<bool>,
    products: Vec<String>,
    numbers: Vec<String>,
}
impl Partner {
    fn search(&mut self, words: &[&str], field: &str, product: bool) {
        let found = if product {
            &mut self.products
        } else {
            &mut self.numbers
        };
        if found.len() >= 3 && self.matches.iter().all(|m| *m) {
            return;
        }
        let norm = normalize(field);
        let mut matched = false;
        for (i, w) in words.iter().enumerate() {
            if norm.contains(w) {
                self.matches[i] = true;
                matched = true;
            }
        }
        if matched && found.len() < 3 && !found.iter().any(|f| f == field) {
            found.push(field.into());
        }
    }
}
fn list(
    db: &Connection,
    quotes: bool,
    first: &str,
    last: &str,
    not_bought: bool,
    search: &str,
) -> Checked<Value> {
    let query = normalize(search);
    let words = query.split_whitespace().collect::<Vec<_>>();
    let previous = if quotes { bought(db)? } else { HashSet::new() };
    let sql = if quotes {
        "SELECT partner_key,partner,inn,req_date,item_key,req_id,price,best,chosen,item,req_number
           FROM supplier_quotes WHERE req_date BETWEEN ? AND ?"
    } else {
        "SELECT partner_key,partner,inn,doc_date,item_key,doc,amount,kind,NULL,item,doc
           FROM supplier_lines WHERE currency='руб.' AND doc_date BETWEEN ? AND ?"
    };
    let mut stmt = db.prepare(sql)?;
    let mut cursor = stmt.query([first, last])?;
    let mut order = vec![];
    let mut groups = HashMap::<String, Partner>::new();
    while let Some(row) = cursor.next()? {
        let col = |pos: usize| -> Checked<&str> { Ok(row.get_ref(pos)?.as_str()?) };
        let key = col(0)?;
        if quotes && not_bought && previous.contains(key) {
            continue;
        }
        if !groups.contains_key(key) {
            let mut group = Partner {
                key: key.into(),
                name: col(1)?.into(),
                inn: row.get(2)?,
                ..Partner::default()
            };
            let head = normalize(&format!(
                "{} {}",
                group.name,
                group.inn.as_deref().unwrap_or("")
            ));
            group.matches = words.iter().map(|w| head.contains(w)).collect();
            groups.insert(key.to_owned(), group);
            order.push(key.to_owned());
        }
        let row_group = groups.get_mut(key).ok_or("missing group")?;
        let date = col(3)?;
        if date > row_group.last.as_str() {
            row_group.last = date.to_owned();
        }
        let item = col(4)?;
        if !row_group.items.contains(item) {
            row_group.items.insert(item.to_owned());
        }
        let incoming = quotes || col(7)? == "in";
        if incoming {
            let doc = col(5)?;
            if !row_group.docs.contains(doc) {
                row_group.docs.insert(doc.to_owned());
            }
        }
        if quotes {
            row_group.priced += i64::from(row.get::<_, Option<f64>>(6)?.unwrap_or(0.0) != 0.);
            row_group.best += row.get::<_, i64>(7)?;
            row_group.chosen += row.get::<_, i64>(8)?;
        } else {
            row_group
                .amounts
                .push(row.get::<_, f64>(6)? * if incoming { 1.0 } else { -1.0 });
        }
        if !words.is_empty() {
            row_group.search(&words, col(9)?, true);
            if let Ok(doc) = col(10) {
                row_group.search(&words, doc, false);
            }
        }
    }
    let mut out = vec![];
    for key in order {
        let p = groups.remove(&key).ok_or("missing group")?;
        if p.matches.contains(&false) {
            continue;
        }
        let found = if words.is_empty() {
            Value::Null
        } else {
            let label = if quotes {
                "заявка"
            } else {
                "документ"
            };
            let mut hints: Vec<_> = p
                .products
                .iter()
                .map(|x| format!("номенклатура: {x}"))
                .collect();
            hints.extend(p.numbers.iter().map(|x| format!("{label}: {x}")));
            hints.into()
        };
        let mut entry = json!({"key":p.key,"name":p.name,"inn":p.inn,"last":p.last,"items":p.items.len(),"found":found});
        if quotes {
            entry["requests"] = p.docs.len().into();
            entry["best"] = p.best.into();
            entry["priced"] = p.priced.into();
            entry["chosen"] = p.chosen.into();
            entry["bought"] = previous.contains(&key).into();
        } else {
            entry["docs"] = p.docs.len().into();
            entry["amount"] = round(sum(p.amounts), 2).into();
        }
        out.push(entry);
    }
    if quotes {
        out.sort_by(|a, b| {
            i(&b["requests"])
                .cmp(&i(&a["requests"]))
                .then_with(|| s(&a["name"]).cmp(s(&b["name"])))
        });
    } else {
        out.sort_by(|a, b| n(&b["amount"]).total_cmp(&n(&a["amount"])));
    }
    Ok(out.into())
}

fn group_by<'a, K: std::hash::Hash + Eq + Clone>(
    rows: &[&'a Value],
    f: impl Fn(&'a Value) -> K,
) -> Vec<(K, Vec<&'a Value>)> {
    let mut index: HashMap<K, usize> = HashMap::new();
    let mut groups = vec![];
    for &r in rows {
        let key = f(r);
        let pos = *index.entry(key.clone()).or_insert_with(|| {
            groups.push((key, Vec::new()));
            groups.len() - 1
        });
        groups[pos].1.push(r);
    }
    groups
}
fn net(items: &[&Value]) -> (f64, f64, Option<f64>) {
    let signed = |k: &str| {
        sum(items
            .iter()
            .map(|r| n(&r[k]) * if r["kind"] == "in" { 1.0 } else { -1.0 }))
    };
    let qty = signed("qty");
    let amount = signed("amount");
    (
        qty,
        round(amount, 2),
        (qty > 1e-9).then(|| round(amount / qty, 2)),
    )
}
fn distinct(items: &[&Value], field: &str) -> usize {
    items
        .iter()
        .map(|r| s(&r[field]))
        .collect::<HashSet<_>>()
        .len()
}
fn stats(items: &[&Value], quotes: bool) -> Value {
    let mut priced: Vec<_> = items
        .iter()
        .copied()
        .filter(|r| {
            if quotes {
                yes(&r["price"])
            } else {
                r["kind"] == "in" && n(&r["qty"]) > 0.0
            }
        })
        .collect();
    if quotes {
        priced.sort_by_key(|r| (s(&r["req_date"]), s(&r["req_number"])));
    } else {
        priced.sort_by_key(|r| s(&r["doc_date"]));
    }
    let price = |item: &&Value| {
        if quotes {
            n(&item["price"])
        } else {
            n(&item["amount"]) / n(&item["qty"])
        }
    };
    let first = priced.first().map(price);
    let last = priced.last().map(price);
    let change = first
        .filter(|p| *p != 0.)
        .map(|p| round(last.unwrap() / p - 1., 4));
    if quotes {
        let prices: Vec<_> = priced.iter().map(price).collect();
        let latest = |k: &str| priced.last().map(|r| &r[k]);
        json!({"requests":distinct(items,"req_id"),"priced":prices.len(),"first":first,"last":last,
            "avg":(!prices.is_empty()).then(||round(sum(prices.iter().copied())/prices.len() as f64,2)),
            "min":prices.iter().copied().reduce(f64::min),"change":change,"term":latest("term_days"),
            "last_date":latest("req_date"),"qty":latest("qty"),
            "best":items.iter().map(|r|i(&r["best"])).sum::<i64>(),"chosen":items.iter().map(|r|i(&r["chosen"])).sum::<i64>()})
    } else {
        let (qty, amount, avg) = net(items);
        json!({"docs":distinct(items,"doc"),"qty":qty,"amount":amount,"avg":avg,"first":first.map(|p|round(p,2)),
            "last":last.map(|p|round(p,2)),"last_date":priced.last().map(|r|&r["doc_date"]),"change":change})
    }
}
fn detail(
    db: &Connection,
    quotes: bool,
    partner: &str,
    first: &str,
    last: &str,
    item: &str,
) -> Checked<Value> {
    let (table, date, number, restrict, alt_filter) = if quotes {
        (
            "supplier_quotes",
            "req_date",
            "req_number",
            "",
            "AND price IS NOT NULL",
        )
    } else {
        (
            "supplier_lines",
            "doc_date",
            "doc",
            "AND currency='руб.'",
            "AND currency='руб.'",
        )
    };
    let sql =
        format!("SELECT * FROM {table} WHERE partner_key=? {restrict} AND {date} BETWEEN ? AND ?");
    let data = rows(db, &sql, [partner, first, last])?;
    let records = data.iter().collect::<Vec<_>>();
    let name: String = match records.first() {
        Some(r) => s(&r["partner"]).into(),
        None => db.query_row(
            &format!("SELECT partner FROM {table} WHERE partner_key=? LIMIT 1"),
            [partner],
            |r| r.get(0),
        )?,
    };
    let mut card = json!({"partner":{"key":partner,"name":name}});
    if quotes {
        card["partner"]["bought"] = db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM supplier_lines WHERE partner_key=?)",
                [partner],
                |r| r.get::<_, bool>(0),
            )?
            .into();
    } else {
        card["foreign_lines"]=db.query_row("SELECT count(*) FROM supplier_lines WHERE partner_key=? AND currency<>'руб.' AND doc_date BETWEEN ? AND ?",
            [partner,first,last],|r|r.get::<_,i64>(0))?.into();
    }
    let mut items = vec![];
    let filters=format!("FROM {table} WHERE item_key=? AND unit=? {alt_filter} AND partner_key<>? AND {date} BETWEEN ? AND ?");
    let mut alt = db.prepare(&format!("SELECT count(DISTINCT partner_key) {filters}"))?;
    for ((key, unit), group) in group_by(&records, |r| (s(&r["item_key"]), s(&r["unit"]))) {
        let mut it = stats(&group, quotes);
        it["item"] = group[0]["item"].clone();
        it["key"] = key.into();
        it["unit"] = group[0]["unit"].clone();
        it["alternatives"] = alt
            .query_row(params![key, unit, partner, first, last], |r| {
                r.get::<_, i64>(0)
            })?
            .into();
        items.push(it);
    }
    let total =
        |k: &str| (!records.is_empty()).then(|| records.iter().map(|r| i(&r[k])).sum::<i64>());
    card["tiles"] = if quotes {
        items.sort_by(|a, b| {
            i(&b["requests"])
                .cmp(&i(&a["requests"]))
                .then_with(|| s(&a["item"]).cmp(s(&b["item"])))
        });
        json!({"requests":(!records.is_empty()).then(||distinct(&records,"req_id")),
            "items":(!records.is_empty()).then(||items.iter().filter(|it|yes(&it["priced"])).count()),
            "best":total("best"),"chosen":total("chosen")})
    } else {
        items.sort_by(|a, b| n(&b["amount"]).total_cmp(&n(&a["amount"])));
        json!({"amount":(!records.is_empty()).then(||round(sum(items.iter().map(|r|n(&r["amount"]))),2)),
        "items":(!records.is_empty()).then_some(items.len()),"growth":(!records.is_empty()).then(||items.iter().filter(|it|n(&it["change"])>0.).count()),
        "no_alt":(!records.is_empty()).then(||items.iter().filter(|it|!yes(&it["alternatives"])).count())})
    };
    let mut history: Vec<_> = records
        .iter()
        .copied()
        .filter(|r| item.is_empty() || r["item_key"] == item)
        .collect();
    history.sort_by_key(|r| std::cmp::Reverse((s(&r[date]), s(&r[number]))));
    let mut events = vec![];
    for r in &history {
        let mut event = json!({"date":r[date],"doc":r[number],"item":r["item"],"unit":r["unit"],"qty":r["qty"],"amount":r["amount"]});
        if quotes {
            for key in ["price", "best", "chosen"] {
                event[key] = r[key].clone();
            }
            event["term"] = r["term_days"].clone();
        } else {
            event["kind"] = r["kind"].clone();
            event["item_key"] = r["item_key"].clone();
            event["price"] = round(n(&r["amount"]) / n(&r["qty"]), 2).into();
        }
        events.push(event);
    }
    card["history"] = events.into();
    if !item.is_empty() {
        let cur = items.iter().find(|it| it["key"] == item);
        let unit = cur.map_or("", |r| s(&r["unit"]));
        let filtered: Vec<_> = records
            .iter()
            .copied()
            .filter(|r| {
                r["item_key"] == item
                    && if quotes {
                        yes(&r["price"])
                    } else {
                        r["kind"] == "in"
                    }
            })
            .collect();
        let mut months = group_by(&filtered, |r| s(&r[date]).get(..7).unwrap_or_default());
        months.sort_by_key(|m| m.0);
        let trend = months
            .into_iter()
            .map(|(month, group)| {
                let price = if quotes {
                    round(
                        sum(group.iter().map(|r| n(&r["price"]))) / group.len() as f64,
                        2,
                    )
                } else {
                    net(&group)
                        .2
                        .filter(|x| *x != 0.)
                        .unwrap_or_else(|| round(n(&group[0]["amount"]) / n(&group[0]["qty"]), 2))
                };
                json!({"month":month,"price":price})
            })
            .collect::<Vec<_>>();
        let others = rows(
            db,
            &format!("SELECT * {filters}"),
            [item, unit, partner, first, last],
        )?;
        let mut prices = vec![];
        for (k, group) in group_by(&others.iter().collect::<Vec<_>>(), |r| s(&r["partner_key"])) {
            let mut val = stats(&group, quotes);
            val["key"] = k.into();
            val["name"] = group[0]["partner"].clone();
            val["inn"] = group[0]["inn"].clone();
            prices.push(val);
        }
        prices.sort_by(|a, b| {
            a["last"]
                .is_null()
                .cmp(&b["last"].is_null())
                .then_with(|| n(&a["last"]).total_cmp(&n(&b["last"])))
        });
        card["alternatives"] = prices.into();
        card["dynamics"] = trend.into();
        card["item"] = cur.cloned().unwrap_or_default();
    }
    card["items"] = items.into();
    Ok(card)
}

pub fn suppliers(v: &View<'_>) -> Checked<Value> {
    let quotes = q(v, "mode") == "requests";
    let today = v.now.date();
    let first = date(q(v, "date_from"), today.with_ordinal(1).unwrap())?;
    let last = date(q(v, "date_to"), today)?;
    let table = if quotes {
        "supplier_quotes"
    } else {
        "supplier_lines"
    };
    let mut out = json!({"period":[&first,&last],"meta":meta(v.db,"")?,"refreshing":false});
    if quotes {
        out["mode"] = "requests".into();
    }
    let key = q(v, "partner");
    let inn = q(v, "inn");
    if !key.is_empty() || !inn.is_empty() {
        let (column, value) = if !key.is_empty() {
            ("partner_key", key)
        } else {
            ("inn", inn.trim())
        };
        let ref_key: Option<String> =
            v.db.query_row(
                &format!("SELECT partner_key FROM {table} WHERE {column}=? LIMIT 1"),
                [value],
                |r| r.get(0),
            )
            .optional()?;
        if let Some(partner) = ref_key {
            let report = detail(v.db, quotes, &partner, &first, &last, q(v, "item"))?;
            out.as_object_mut()
                .unwrap()
                .extend(report.as_object().unwrap().clone());
            return Ok(out);
        }
        out["not_found"] = true.into();
    }
    out["list"] = list(
        v.db,
        quotes,
        &first,
        &last,
        q(v, "not_bought") == "1",
        q(v, "search"),
    )?;
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn russian_names_and_region_aliases() {
        assert_eq!(company_name("ПАО «ТД Камский»"), "Камский, ТД ПАО");
        assert_eq!(
            company_name(" Общество с ограниченной ответственностью «Эхо» "),
            "Эхо, ООО"
        );
        assert_eq!(
            region("59; Пермь; 66"),
            "59-Пермский край; 66-Свердловская область"
        );
        assert_eq!(region("59; Неизвестный регион"), "");
    }
    #[test]
    fn receipts_returns_and_comparable_units() {
        let db = fixture();
        db.execute_batch("INSERT INTO supplier_lines VALUES ('1','in','20','2026-02-01','A','Завод','1','X','Болт','шт',4,100,'руб.'),
         ('2','ret','25','2026-03-01','A','Завод','1','X','Болт','шт',1,25,'руб.'),
         ('3','in','30','2026-02-12','B','Второй','2','X','Болт','т',1,100,'руб.'),
         ('4','in','40','2026-03-11','A','Завод','1','X','Болт','шт',1,75,'USD');").unwrap();
        let card = detail(&db, false, "A", "2026-01-01", "2026-12-31", "X").unwrap();
        assert_eq!(card["items"][0]["amount"].as_f64(), Some(75.0));
        assert_eq!(card["items"][0]["avg"].as_f64(), Some(25.0));
        assert_eq!(card["items"][0]["alternatives"], 0);
        assert_eq!(card["foreign_lines"], 1);
        assert_eq!(card["history"][0]["kind"], "ret");
        let filtered = list(&db, false, "2026-01-01", "2026-12-31", false, "зАв 25 БолТ").unwrap();
        assert_eq!(filtered.as_array().unwrap().len(), 1);
        assert_eq!(
            filtered[0]["found"],
            json!(["номенклатура: Болт", "документ: 25"])
        );
    }
    #[test]
    fn quote_without_price_still_counts_as_request() {
        let db = fixture();
        db.execute_batch("INSERT INTO supplier_quotes VALUES('1','r','100','2026-12-01','P','Пример',NULL,'Y','Фланец','шт',2,NULL,NULL,NULL,0,0)").unwrap();
        let values = list(&db, true, "2026-01-01", "2026-12-31", true, "").unwrap();
        assert_eq!(values[0]["requests"], 1);
        assert_eq!(values[0]["priced"], 0);
        let card = detail(&db, true, "P", "2026-01-01", "2026-12-31", "Y").unwrap();
        assert_eq!(card["items"][0]["last"], Value::Null);
        assert_eq!(card["tiles"]["items"], 0);
    }
    fn fixture() -> Connection {
        unsafe {
            rusqlite::ffi::sqlite3_initialize();
        }
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch("CREATE TABLE supplier_lines (id TEXT PRIMARY KEY,kind TEXT,doc TEXT,doc_date TEXT,partner_key TEXT,partner TEXT,inn TEXT,item_key TEXT,item TEXT,unit TEXT,qty REAL,amount REAL,currency TEXT);
        CREATE TABLE supplier_quotes (id TEXT PRIMARY KEY,req_id TEXT,req_number TEXT,req_date TEXT,partner_key TEXT,partner TEXT,inn TEXT,item_key TEXT,item TEXT,unit TEXT,qty REAL,price REAL,amount REAL,term_days INTEGER,best INTEGER,chosen INTEGER);").unwrap();
        db
    }
}

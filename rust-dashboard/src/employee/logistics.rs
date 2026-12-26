use super::*;
use crate::kpi::sources::logistics::{
    cents, decimal, local_time, round_fraction, timing, within_budget, Timing,
};
use chrono::{NaiveDateTime, TimeDelta};

pub(super) fn detail(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    match code {
        "logistics_documents" => documents(card, p),
        "logistics_cargo_safety" => {
            let (avg, weeks, reviews) =
                card.week(code, "cargo_safety", "Сохранность груза и рекламации")?;
            let component = at_least(
                "Средняя оценка руководителя за месяц",
                avg,
                100,
                "балл",
                MANUAL,
            );
            let graded = extra(
                "Оценено недель",
                reviews.iter().map(|r| r["label"].clone()).collect(),
            );
            let all = extra(
                "Недель в месяце",
                slice(&card.ctx["weeks"])
                    .iter()
                    .map(|w| json!(format!("Неделя с {}", s(w))))
                    .collect(),
            );
            Some(
                json!({"components":[component],"review_rows":reviews,"extra":[graded,all],
                        "manual":{"criteria":["cargo_safety"],"weeks":{"cargo_safety":weeks}}}),
            )
        }
        "logistics_delivery" | "logistics_budget" => orders(card, code, p),
        "logistics_request_speed" => requests(card, p),
        _ => None,
    }
}

fn documents(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let known = card.covered("forwarder_contracts")?;
    let mut rev = card.review("logistics_documents", "forwarder_order")?;
    let mut good = Vec::new();
    let mut rows = Vec::new();
    for row in card.range(
        "SELECT * FROM forwarder_contracts WHERE emp=? AND dt BETWEEN ? AND ? ORDER BY dt,doc,id",
    )? {
        let id = s(&row["id"]);
        if rev.removed.contains(id) {
            continue;
        }
        let auto = known.then(|| yes(&row["has_contract"]));
        if rev.apply(id, s(&row["doc"]), auto) == Some(true) {
            good.push(json!(first_of(&row, &["doc", "id"])));
        }
        let files = if known {
            let paths: Vec<String> = serde_json::from_str(
                row["files"]
                    .as_str()
                    .filter(|v| !v.is_empty())
                    .unwrap_or("[]"),
            )
            .ok()?;
            if paths.is_empty() {
                "—".to_owned()
            } else {
                paths.join(", ")
            }
        } else {
            "Ожидается загрузка".to_owned()
        };
        let result = rev.result(
            id,
            match auto {
                Some(true) => "Да",
                Some(false) => "Нет",
                None => "Не проверено",
            },
        );
        rows.push(json!([
            row["doc"],
            row["dt"],
            row["carrier"],
            files,
            result
        ]));
    }
    let fact = if known {
        share(good.len(), rev.rows.len())
    } else {
        Value::Null
    };
    let c = at_least(
        "Поручения с файлом договора",
        fact,
        p["target"].clone(),
        "%",
        ONE,
    );
    let matched = if known {
        extra("Засчитано поручений", good)
    } else {
        json!({"label":"Засчитано поручений","value":null})
    };
    Some(json!({"components":[c],"review_rows":rev.rows,
        "extra":[extra("Поручений в расчёте за месяц",rev.labels()),matched,
                 {"label":"Данные файлов","value":if known{"Загружены за период"}else{"Ожидается загрузка из 1С"}}],
        "details":{"columns":["Поручение экспедитору","Дата","Перевозчик","Файлы договора","Зачтён"],"rows":rows}}))
}

fn source(row: &Value) -> &'static str {
    if row["source_kind"] == "forwarder" {
        "Поручение"
    } else {
        "Заявка ТР"
    }
}

fn orders(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    let budget = code == "logistics_budget";
    let mut groups = Map::new();
    let mut unlinked = Map::new();
    let mut review = card.review(code, "customer_order")?;
    let known = card.covered("logistics_deliveries")?;
    for row in card.range("SELECT * FROM logistics_deliveries WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,source_doc,id")? {
        if budget && row["order_status"]!="ТТК_ВЗакуп" {continue;}
        let key=s(&row["order_key"]).to_owned();
        if key.is_empty(){
            let id=format!("{}:{}",s(&row["source_kind"]),s(&row["source_key"]));
            unlinked.insert(id,json!(format!("{} {} от {}",source(&row),first_of(&row,&["source_doc","source_key"]),s(&row["dt"]))));
        }else{
            groups.entry(key).or_insert_with(||json!([])).as_array_mut()?.push(row);
        }
    }
    if budget {
        return expenses(card, p, groups, review, known);
    }
    let (mut good, mut late, mut missing, mut waiting, mut rows) =
        (vec![], vec![], vec![], vec![], vec![]);
    let asof = day(&card.ctx["asof"])?;
    for (key, children) in groups {
        if review.removed.contains(&key) {
            continue;
        }
        let r = slice(&children).last()?;
        let actual = day(&r["actual_date"]);
        let planned = day(&r["planned_date"]);
        let delta = planned.and_then(|plan| {
            actual
                .or_else(|| (plan < asof).then_some(asof))
                .map(|d| (plan - d).num_days())
        });
        let auto = planned.map(|_| delta.is_none_or(|d| d >= 0));
        let label = json!(first_of(r, &["order_doc", "order_key"]));
        let status = match review.apply(&key, s(&r["order_doc"]), auto) {
            None => {
                missing.push(label);
                "Не задана конечная дата поставки"
            }
            Some(false) => {
                late.push(label);
                "Просрочен"
            }
            Some(true) => {
                if auto == Some(true) && actual.is_none() {
                    waiting.push(label.clone());
                }
                good.push(label);
                if actual.is_some() {
                    "Без просрочки"
                } else {
                    "Ожидает поставки, срок не прошёл"
                }
            }
        };
        let mut sources = Vec::new();
        for row in slice(&children) {
            let title = format!("{} {}", source(row), s(&row["source_doc"]));
            if !sources.contains(&title) {
                sources.push(title);
            }
        }
        let client = if yes(&r["client"]) {
            s(&r["client"])
        } else {
            "—"
        };
        rows.push(json!([
            r["order_doc"],
            client,
            sources.join(", "),
            r["planned_date"],
            r["actual_date"],
            delta.map_or_else(|| "—".into(), |d| format!("{d:+} дн.")),
            review.result(&key, status)
        ]));
    }
    let fact = if known && missing.is_empty() {
        share(good.len(), review.rows.len())
    } else {
        Value::Null
    };
    let mut component = at_least(
        "Заказы клиентов без просрочки",
        fact,
        p["target"].clone(),
        "%",
        ONE,
    );
    component["pct"] = json!(score::ratio(code, &component));
    Some(json!({"components":[component],"review_rows":review.rows,
        "extra":[extra("Заказов клиента в расчёте",review.labels()),extra("Без просрочки",good),
            extra("Просрочены",late),extra("Ожидают поставки в пределах срока",waiting),
            extra("Без конечной даты поставки",missing),
            extra("Документов без связанного заказа клиента",unlinked.into_iter().map(|(_,x)|x).collect())],
        "details":{"columns":["Заказ клиента","Клиент","Связанные документы логиста","Плановая дата поставки",
            "Фактическая дата поставки","План минус факт","Результат"],"rows":rows}}))
}

fn expenses(
    card: &Card<'_, '_>,
    p: &Value,
    groups: Map<String, Value>,
    mut review: Review,
    known: bool,
) -> Option<Value> {
    let (vat, scale) = decimal(&p["vat_rate"])?;
    let net = |amount: &Value| {
        round_fraction(cents(amount)?.checked_mul(scale)?, scale.checked_add(vat)?)
    };
    let money = |amount: i128| amount as f64 / 100.0;
    let mut checks = vec![];
    let mut rows = vec![];
    let mut all = vec![];
    let (mut good, mut bad, mut missing, mut partial, mut excluded) =
        (vec![], vec![], vec![], vec![], vec![]);
    let inc = card.rows(
        "SELECT ref,included FROM logistics_budget_inclusions WHERE emp=? AND month=?",
        [card.login, card.month],
    )?;
    for (id, children) in groups {
        if review.removed.contains(&id) {
            continue;
        }
        let row = slice(&children).last()?;
        let label = json!(first_of(row, &["order_doc", "order_key"]));
        all.push(label.clone());
        let included = inc
            .iter()
            .find(|r| r["ref"] == id)
            .is_none_or(|r| yes(&r["included"]));
        checks.push(json!({"ref":id,"value":i32::from(included)}));
        let expected = cents(&row["expected_delivery_novat"]);
        let actual =
            cents(&row["actual_delivery_novat"]).or_else(|| net(&row["actual_delivery_vat"]));
        let difference = expected.zip(actual).map(|(x, y)| x - y);
        let shipment = row["shipment_pct"]
            .as_f64()
            .filter(|n| (0.0..=100.0).contains(n));
        let auto = within_budget(
            &json!([
                null,
                null,
                null,
                null,
                row["expected_delivery_novat"],
                row["actual_delivery_novat"],
                row["actual_delivery_vat"],
                row["shipment_pct"]
            ]),
            p,
        );
        let mut outcome = if !included {
            "Исключён из расчёта".to_owned()
        } else if shipment.is_none() {
            "Ожидает данных — % отгрузки".into()
        } else if shipment? < 100.0 {
            format!(
                "Не засчитан — отгрузка {}%, требуется 100%",
                shipment? as i64
            )
        } else if difference.is_none() {
            let mut fields = Vec::new();
            if expected.is_none() {
                fields.push("«Ожидаемая МП»");
            }
            if actual.is_none() {
                fields.push("«Фактическая МП»");
            }
            let mut value = format!(
                "Ожидает данных — сумма доставки без НДС из {}",
                fields.join(" и ")
            );
            if yes(&row["delivery_cost_issue"]) {
                value += &format!(". {}", s(&row["delivery_cost_issue"]));
            }
            value
        } else if auto == Some(true) {
            "Засчитан".into()
        } else {
            "Не засчитан".into()
        };
        if included {
            match review.apply(&id, s(&row["order_doc"]), auto) {
                None => missing.push(label),
                Some(true) => good.push(label),
                Some(false) => {
                    if shipment.is_some_and(|n| n < 100.0) {
                        partial.push(label.clone());
                    }
                    bad.push(label);
                }
            }
            outcome = review.result(&id, &outcome);
        } else {
            excluded.push(label);
        }
        let explanations = || -> Option<Vec<String>> {
            let sources: Vec<Value> = serde_json::from_str(
                row["delivery_cost_sources"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .unwrap_or("[]"),
            )
            .ok()?;
            let mut texts = vec![];
            for source in sources {
                let why = if yes(&source["included"]) {
                    format!("{} ₽", group_number(money(net(&source["amount"])?), 2))
                } else {
                    source["reason"].as_str()?.to_owned()
                };
                texts.push(format!("{} — {why}", source["doc"].as_str()?));
            }
            Some(texts)
        };
        let text = explanations()
            .unwrap_or_else(|| vec!["Расшифровка недоступна".into()])
            .join(" · ");
        rows.push(json!([
            row["order_doc"],
            if yes(&row["client"]) {
                s(&row["client"])
            } else {
                "—"
            },
            expected.map(money),
            actual.map(money),
            difference.map(money),
            shipment.map(|n| format!("{}%", n as i64)),
            if text.is_empty() { "—" } else { &text },
            outcome,
            if included { "Да" } else { "Нет" }
        ]));
    }
    let fact = if known && missing.is_empty() {
        share(good.len(), review.rows.len())
    } else {
        Value::Null
    };
    let c = at_least(
        "Полностью отгруженные заказы с доставкой в пределах ожидаемой",
        fact,
        p["target"].clone(),
        "%",
        ONE,
    );
    Some(json!({"components":[c],"review_rows":review.rows,
        "extra":[extra("Заказы «В закуп»",all),extra("В расчёте",review.labels()),extra("Исключены",excluded),
            extra("Засчитаны",good),extra("Не засчитаны",bad),extra("Ожидают полной отгрузки",partial),extra("Ожидают данных",missing)],
        "details":{"columns":["Заказ клиента","Клиент","Ожидаемая доставка без НДС, ₽","Фактическая доставка без НДС, ₽",
            "Ожидаемая минус фактическая, ₽","% отгрузки","Состав фактической доставки без НДС","Результат","Учёт"],
            "budget_inclusion":{"column":8,"rows":checks},"money_cols":[2,3,4],"rows":rows}}))
}

fn requests(card: &Card<'_, '_>, p: &Value) -> Option<Value> {
    let known = card.covered("transport_requests")?;
    let mut rev = card.review("logistics_request_speed", "transport_request")?;
    let limit = TimeDelta::try_minutes(p["processing_minutes"].as_i64()?)?;
    let now = card.view.now;
    let (mut good, mut late, mut pending, mut unknown, mut timed, mut rows) =
        (vec![], vec![], vec![], vec![], vec![], vec![]);
    for row in card.range("SELECT * FROM transport_requests WHERE emp=? AND dt>=? AND dt<=? AND NOT COALESCE(deleted,0) ORDER BY dt,doc,id")?{
        let id=s(&row["id"]);
        if rev.removed.contains(id){continue;}
        let label=json!(first_of(&row,&["doc","id"]));
        let category=timing(&json!([id,row["status"],row["history"]]),now,limit);
        let auto=match category {Some(Timing::Known(ok))=>Some(ok),_=>None};
        let decision=rev.apply(id,s(&row["doc"]),auto);
        let bucket=match decision {
            Some(true)=>&mut good,Some(false)=>&mut late,None if matches!(category,Some(Timing::Pending))=>&mut pending,_=>&mut unknown,
        };
        bucket.push(label.clone());
        let history:Vec<Value>=serde_json::from_str(s(&row["history"])).unwrap_or_default();
        let mut invalid=false;
        let (mut start,mut end):(Option<NaiveDateTime>,Option<NaiveDateTime>)=(None,None);
        for event in history {
            if slice(&event).len()!=2 || !event[0].is_string(){invalid=true;continue;}
            if matches!(s(&event[0]),"Поступила"|"Отработана"){
                let Some(at)=local_time(&event[1]) else {invalid=true;continue;};
                if event[0]=="Поступила"{start=Some(start.map_or(at,|d|d.min(at)));}else{end=end.max(Some(at));}
            }
        }
        if auto.is_some()&&end.is_some(){timed.push(label.clone());}
        let duration=match (start,end) {
            (None,None)=>"Нет дат статусов".into(),
            _ if invalid=>"Некорректная история статусов".into(),
            (None,_)=>"Нет даты «Поступила»".into(),
            (Some(d),_) if d>now=>"Дата «Поступила» ещё не наступила".into(),
            (_,None)=>"Нет даты «Отработана»".into(),
            (Some(a),Some(b)) if b<a=>"«Отработана» раньше «Поступила»".into(),
            (_,Some(d)) if d>now=>"Дата «Отработана» ещё не наступила".into(),
            (Some(a),Some(b))=>{let secs=(b-a).num_seconds(); format!("{} ч {:02} мин {:02} с",secs/3600,secs%3600/60,secs%60)}
        };
        let result=match category{
            Some(Timing::Pending)=>"Время ещё есть",Some(Timing::Known(true))=>"В норматив",
            Some(Timing::Known(false)) if end.is_none()=>"Не отработана, срок истёк",
            Some(Timing::Known(false))=>"Просрочена",_=>"Нет данных",
        };
        let status=match s(&row["status"]){"ВРаботе"=>json!("В работе"),"ЗапросИнформации"=>json!("Запрос информации"),_=>row["status"].clone()};
        let stamp=|d:NaiveDateTime|d.format("%Y-%m-%dT%H:%M:%S").to_string();
        rows.push(json!([label,row["dt"],first_of(card.person,&["onec_manager","name"]),status,
                         start.map(stamp),end.map(stamp),duration,rev.result(id,result)]));
    }
    let assessed = good.len() + late.len();
    let share = if known && unknown.is_empty() {
        share(good.len(), assessed)
    } else {
        Value::Null
    };
    let mut c = at_least(
        "Заявки, отработанные не дольше 24 часов",
        share,
        p["target"].clone(),
        "%",
        ONE,
    );
    if !c["pct"].is_null() {
        let (n, d) = decimal(&p["target"])?;
        let tenths = round_fraction(
            (good.len() as i128).checked_mul(d)?.checked_mul(1000)?,
            (assessed as i128).checked_mul(n)?,
        )?
        .min(1000);
        c["pct"] = json!(round_fraction(tenths, 10)? as f64 / 100.0);
    }
    Some(json!({"components":[c],"review_rows":rev.rows,
        "extra":[extra("Заявок в расчёте за месяц",rev.labels()),extra("С рассчитанным временем",timed),
            extra("В норматив",good),extra("Просрочены",late),extra("Время ещё есть",pending),extra("Нет данных для оценки",unknown),
            {"label":"Данные 1С","value":if known{"Загружены за период"}else{"Период загружен не полностью"}}],
        "details":{"columns":["Заявка","Дата заявки","Ответственный логист","Статус","Поступила","Отработана","Время обработки","Результат"],
         "rows":rows}}))
}

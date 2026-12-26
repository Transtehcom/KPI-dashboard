//! Audit drill-downs. Only active components with explicit audit links can
//! return records, and each record carries the same decision as the card.
use super::*;
use crate::{
    kpi::{
        dispatch,
        sources::activity::{paired_letters, timestamp},
    },
    Reply,
};
use chrono::{NaiveDateTime, TimeDelta};

fn error(code: u16, message: &str) -> Option<Reply> {
    Some(Ok((code, json!({"error":message}))))
}

fn fallback<'a>(value: &'a Value, default: &'a str) -> &'a str {
    value.as_str().filter(|s| !s.is_empty()).unwrap_or(default)
}

fn check(
    key: &str,
    label: &str,
    passed: Option<bool>,
    detail: impl Into<String>,
    action: &str,
) -> Value {
    let state = match passed {
        Some(true) => "pass",
        Some(false) => "fail",
        None => "unknown",
    };
    json!({"key":key,"label":label,"state":state,"detail":detail.into(),
          "action":(passed!=Some(true)&&!action.is_empty()).then_some(action)})
}

fn record(
    id: &str,
    when: &Value,
    title: &str,
    client: &str,
    source: &str,
    checks: Vec<Value>,
    counted: Option<bool>,
) -> Value {
    let mut actions = vec![];
    for c in &checks {
        if let Some(action) = c["action"].as_str() {
            if !actions.contains(&action) {
                actions.push(action);
            }
        }
    }
    json!({"id":id,"when":when,"title":if title.is_empty(){"Без названия"}else{title},
        "client":if client.is_empty(){"Клиент не указан"}else{client},"source":source,
        "checks":checks,"counted":counted,"duplicate":false,"actions":actions,"url":null,"client_url":null,"note":null})
}

fn reference(card: &Card<'_, '_>, ref_id: &str) -> Option<String> {
    let origin = access::portal_origin(card.view.cfg)?;
    let (kind, id) = ref_id.split_once(':')?;
    let kind = kind.to_ascii_lowercase();
    if !matches!(kind.as_str(), "contact" | "company" | "lead" | "deal") {
        return None;
    }
    Some(format!(
        "{origin}/crm/{kind}/details/{}/",
        access::bitrix_id(&json!(id))?
    ))
}

type Reviews<'a> = HashMap<&'a str, &'a Value>;

fn meetings(
    card: &Card<'_, '_>,
    same_day: bool,
    reviews: &Reviews<'_>,
    rules: &mut Vec<String>,
) -> Option<Vec<Value>> {
    rules.extend(["Встреча должна быть проведена и завершена в CRM. В период она попадает по дате проведения, а не дате создания дела.","В карточке CRM можно оформить встречу как «Встречу», дело или задачу. Для дела и задачи укажите в теме саму встречу или визит. После проведения отметьте выполнение.","Для зачёта нужны протокол и резюме длиной от 20 символов. Дашборд проверяет дело CRM, связанную задачу и событие календаря."].map(str::to_owned));
    if same_day {
        rules.push("Закройте дело в день встречи. Доступная дата закрытия берётся по последнему изменению дела, поэтому позднее редактирование может выглядеть как позднее закрытие. Отсутствующая дата сейчас не исключает завершённую встречу — это показано как неопределённость.".into());
    }
    let mut records = Vec::new();
    for row in card.rows("SELECT * FROM activities WHERE emp=? AND kind='meeting' AND dt>=? AND dt<=? ORDER BY dt,id",
        [card.login,card.first,&format!("{}T23:59:59",card.last)])? {
        let id=s(&row["id"]);
        let Some(review)=reviews.get(id) else {continue;};
        let close=s(&row["closed_dt"]);
        let protocol=yes(&row["has_protocol"]);
        let summary=yes(&row["has_summary"]);
        let mut checks=vec![
            check("completed","Встреча завершена",Some(row["status"]=="done"),format!("Состояние: {}",fallback(&row["status"],"не указано")),"Проведите встречу, затем отметьте выполнение дела в CRM. Запланированная встреча не считается проведённой."),
            check("protocol","Есть протокол",Some(protocol),if protocol{"Прикреплённый файл найден."}else{"Прикреплённый файл не найден."},"Прикрепите протокол или итоговый файл к делу встречи или связанному событию календаря и обновите данные."),
            check("summary","Есть резюме",Some(summary),if summary{"Описание дела или связанного события содержит не менее 20 символов."}else{"Описание отсутствует или короче 20 символов."},"Добавьте в описание дела или связанного события содержательное резюме встречи не короче 20 символов с итогами и дальнейшими действиями."),
        ];
        if same_day {
            let passed=(!close.is_empty()).then(||prefix(close,10)<=prefix(s(&row["dt"]),10));
            let detail=if close.is_empty(){"Дата закрытия не пришла. Действующее правило не исключает запись, но подтвердить день закрытия нельзя.".into()}else{format!("Последнее изменение/доступный признак закрытия: {close}.")};
            checks.push(check("same_day_close","Нет позднего закрытия",passed,detail,"Проверьте дату выполнения в CRM. Позднее редактирование дела влияет на доступный признак закрытия; спорную дату нужно проверить с руководителем, не изменяя историю фиктивно."));
        }
        let mut item=record(id,&row["dt"],fallback(&row["subject"],"Встреча / ВКС"),s(&row["client"]),
            B24,checks,review["auto"].as_bool());
        item["url"]=json!(crm::url(card,"activities",&row));
        item["client_url"]=json!(reference(card,s(&row["client_ref"])));
        records.push(item);
    }
    Some(records)
}

fn proposals(
    card: &Card<'_, '_>,
    params: &Value,
    tender: bool,
    fact: &Value,
    reviews: &Reviews<'_>,
    rules: &mut Vec<String>,
) -> Option<(Vec<Value>, usize)> {
    let cfg = card.view.cfg;
    let since = s(&card.view.rules["kp_with_letters_from"]);
    let union = !since.is_empty() && card.month >= since;
    let journal = yes(&cfg["letters_sheet"]["url"]);
    let aggregate =
        !union && !tender && params["kp_confirmation"].as_str().unwrap_or("b24") == "b24";
    let kps = card.range("SELECT * FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id")?;
    let letters = card.rows(
        "SELECT * FROM kp_letters WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id",
        [card.login, card.first, &format!("{}T23:59:59", card.last)],
    )?;
    let removed = kps.len() + letters.len() > reviews.len();
    let kps: Vec<_> = kps
        .into_iter()
        .filter(|r| reviews.contains_key(format!("kp:{}", s(&r["id"])).as_str()))
        .collect();
    let letters: Vec<_> = letters
        .into_iter()
        .filter(|r| reviews.contains_key(format!("letter:{}", s(&r["id"])).as_str()))
        .collect();
    let mut unallocated = if aggregate && !letters.is_empty() && letters.len() < kps.len() {
        letters.len()
    } else {
        0
    };
    let days = card.view.rules["kp_letter_match_days"]
        .as_i64()
        .unwrap_or(7);
    rules.push("Показаны выгруженные КП и исходящие письма сотрудника за месяц. Дата и ответственный в исходной системе должны соответствовать фактической работе.".into());
    if union {
        rules.push("Действующее правило: КП в 1С ИЛИ подходящее исходящее письмо. Не требуется наличие обоих источников одновременно; отдельная отметка о скане или «вне тендера» в этой версии отбора не добавляется.".into());
        rules.push(format!("{}{}{}","КП и письмо одной компании с разницей дат не более ",days," дней учитываются как один результат. Компания сравнивается без организационной формы и знаков; совпавшее письмо отдельно не увеличивает факт."));
    } else if aggregate {
        rules.push("Историческое правило: минимум из числа КП в 1С и числа подходящих исходящих писем. В данных нет связи каждого письма с конкретным КП: при частичном подтверждении нельзя определить, какие именно КП вошли в итог. Распределение по отдельным записям не выдумывается.".into());
    } else if tender {
        rules.push(
            if journal {
                "В этой версии учитываются только письма из реестра исходящих."
            } else {
                "В этой версии учитываются КП в 1С с подтверждённым признаком «вне тендера»."
            }
            .into(),
        );
    } else {
        rules.push(
            "В этой версии нужно КП в 1С с зафиксированным подтверждением отправки/сканом письма."
                .into(),
        );
    }
    if journal {
        let mut message="В реестре заполните реальную дату письма в формате ДД.ММ.ГГГГ, ответственного (свою фамилию), получателя и тему КП.".to_owned();
        let topics = slice(&cfg["letters_sheet"]["topics"]);
        if !topics.is_empty() {
            message.push_str(" Тема должна содержать одну из настроенных фраз: ");
            message += &topics.iter().map(identity).collect::<Vec<_>>().join("; ");
            message.push('.');
        }
        rules.push(message);
    } else {
        rules.push("Для исходящего письма CRM проверьте связь со сделкой, ответственного, дату отправки, тему коммерческого предложения и прикреплённый файл; затем обновите данные.".into());
    }
    let pairs = if union {
        paired_letters(&json!({
            "kp":kps.iter().map(|r|json!([r["id"],r["dt"],r["client"]])).collect::<Vec<_>>(),
            "letters":letters.iter().map(|r|json!([r["id"],r["dt"],r["deal"]])).collect::<Vec<_>>(),
            "days":days
        }))
    } else {
        HashMap::new()
    };
    let by_letter: HashMap<_, _> = pairs
        .iter()
        .map(|(offer, mail)| (mail.as_str(), offer.as_str()))
        .collect();
    let mut records = Vec::new();
    for row in &kps {
        let id = s(&row["id"]);
        let mut counted = Some(true);
        let mut note = None;
        let mut checks = vec![check(
            "source",
            "КП в 1С",
            Some(true),
            "Документ присутствует в выгрузке КП сотрудника за период.",
            "",
        )];
        if union {
            let pair = pairs
                .get(id)
                .and_then(|key| letters.iter().find(|r| r["id"] == *key));
            let detail = pair
                .map(|l| {
                    format!(
                        "Совпало с письмом от {}: {}. Письмо отдельно не добавляется.",
                        prefix(s(&l["dt"]), 10),
                        fallback(&l["subject"], "КП")
                    )
                })
                .unwrap_or_else(|| "Отдельный документ 1С; письмо не обязательно.".into());
            checks.push(check("unique", "Учтено один раз", Some(true), detail, ""));
        } else if aggregate {
            counted = (unallocated == 0).then_some(letters.len() >= kps.len());
            checks.push(check("confirmation","Подтверждение письмами (суммарно)",counted,
                format!("КП: {}, писем: {}. Индивидуальная связь документов не передана.",kps.len(),letters.len()),"Зафиксируйте реальные отправленные письма/вложения и ответственного в исходной системе. Индивидуальное сопоставление по этим историческим данным недоступно."));
            note = Some(if unallocated > 0 {
                "Индивидуальное участие не определено: применяется суммарное правило."
            } else {
                "Участие по суммарному правилу; конкретная связь с письмом не подтверждалась."
            });
        } else if tender && journal {
            counted = Some(false);
            checks.push(check("journal","Входит в правило месяца",Some(false),"По правилу этого месяца сам КП в 1С не увеличивает факт; результат считается по записям реестра.","Проверьте исходящее письмо в реестре: вклад считается у письма, а не у этой строки КП. Если реальное письмо уже зарегистрировано, создавать повторную запись не нужно."));
        } else {
            let flag = &row[if tender { "out_of_tender" } else { "confirmed" }];
            counted = (!fact.is_null() || !flag.is_null()).then(|| yes(flag));
            checks.push(check(if tender{"outside_tender"}else{"confirmed"},if tender{"Вне тендера"}else{"Есть подтверждение отправки"},
                (!flag.is_null()).then(||yes(flag)),format!("Признак в источнике: {}",if flag.is_null(){"нет данных"}else if yes(flag){"да"}else{"нет"}),
                if tender{"Проверьте корректный признак «вне тендера» и его выгрузку из 1С."}else{"Зафиксируйте подтверждение отправки/скан исходящего письма в 1С и обновите данные."}));
        }
        let mut out = record(
            &format!("kp:{id}"),
            &row["dt"],
            fallback(&row["doc"], "КП в 1С"),
            s(&row["client"]),
            ONE,
            checks,
            counted,
        );
        out["note"] = json!(note);
        records.push(out);
    }
    for row in &letters {
        let id = s(&row["id"]);
        let paired = by_letter.get(id);
        let duplicate = union && paired.is_some();
        let counted = if union {
            Some(!duplicate)
        } else if tender && journal {
            Some(true)
        } else if aggregate {
            None
        } else {
            Some(false)
        };
        let mut checks = vec![check(
            "source",
            "Подходящее исходящее письмо",
            Some(true),
            "Письмо присутствует в выгрузке сотрудника за период.",
            "",
        )];
        let mut note = None;
        if union {
            let detail = if let Some(partner) = paired {
                let doc = kps
                    .iter()
                    .find(|r| r["id"] == **partner)
                    .map(|row| fallback(&row["doc"], partner))
                    .unwrap_or(partner);
                note=Some("Уже учтено вместе с КП в 1С. Повторно в факт не добавляется; исправлять эту запись не нужно.");
                format!("Учтено вместе с КП {doc}")
            } else {
                "Совпадающее КП в 1С не найдено; письмо считается отдельно.".to_owned()
            };
            checks.push(check(
                "unique",
                "Отдельный результат",
                Some(!duplicate),
                detail,
                "",
            ));
        } else if aggregate {
            note = Some(
                "Это подтверждение для суммарного правила. Индивидуальная связь с КП не передана.",
            );
        } else if !(tender && journal) {
            note=Some("В этом месяце само письмо не увеличивает факт; учитывается признак подтверждения у КП в 1С.");
        }
        let mut item = record(
            &format!("letter:{id}"),
            &row["dt"],
            fallback(&row["subject"], "Исходящее письмо"),
            s(&row["deal"]),
            if journal {
                "Реестр исходящих"
            } else {
                B24
            },
            checks,
            counted,
        );
        item["duplicate"] = json!(duplicate);
        item["url"] = json!(crm::url(card, "kp_letters", row));
        item["note"] = json!(note);
        if id.starts_with("mail") {
            item["client_url"] = json!(reference(card, &format!("DEAL:{}", s(&row["deal"]))));
        }
        records.push(item);
    }
    records.sort_by(|x, y| (s(&x["when"]), s(&x["id"])).cmp(&(s(&y["when"]), s(&y["id"]))));
    let reviewed = removed || reviews.values().any(|r| !r["value"].is_null());
    if aggregate && reviewed {
        let fixed = reviews.values().filter(|r| r["value"] == 1).count();
        let untouched = reviews
            .values()
            .filter(|r| s(&r["ref"]).starts_with("kp:") && r["value"].is_null())
            .count();
        let left = fact.as_i64()? - fixed as i64;
        for row in &mut records {
            let id = s(&row["id"]);
            if id.starts_with("kp:") && reviews.get(id)?["value"].is_null() {
                row["counted"] = if left > 0 && left < (untouched as i64) {
                    Value::Null
                } else {
                    json!(left != 0)
                };
            }
        }
    }
    if reviewed {
        let counted = records
            .iter()
            .filter(|row| {
                reviews
                    .get(s(&row["id"]))
                    .and_then(|r| r.get("value"))
                    .filter(|v| !v.is_null())
                    .map(yes)
                    .unwrap_or(row["counted"] == true)
            })
            .count();
        unallocated = (fact.as_u64().unwrap_or(0) as usize).saturating_sub(counted);
    }
    Some((records, unallocated))
}

pub fn records(view: &View<'_>) -> Option<Reply> {
    if view.method != "GET" || view.path != "/api/kpi-records" {
        return None;
    }
    if let Some(denied) = access::authorize(view) {
        return Some(Ok(denied));
    }
    let q = |key: &str| {
        view.q
            .get(key)
            .map(String::as_str)
            .filter(|s| !s.is_empty())
    };
    let login = q("login").unwrap_or(s(&view.me["login"]));
    let Some(employee) = slice(&view.cfg["employees"])
        .iter()
        .find(|e| e["login"] == login && yes(&e["position"]))
    else {
        return error(404, "Сотрудник не найден");
    };
    let code = q("code").unwrap_or_default();
    let kind = q("kind").unwrap_or_default();
    let current = view.now.format("%Y-%m").to_string();
    let month = q("month").unwrap_or(&current);
    let pos = &view.rules["positions"][s(&employee["position"])];
    let items = dispatch(&json!({"op":"rules","month":month,"items":pos["items"]}))?;
    let selected = slice(&items)
        .iter()
        .filter_map(|row| slice(&pos["items"]).get(row["index"].as_u64()? as usize))
        .find(|it| it["code"] == code);
    if yes(&pos["draft"])
        || selected.is_none()
        || !matches!(code, "base_development" | "operational_activity")
    {
        return error(400, "Расшифровка этого показателя недоступна");
    }
    let absences = slice(&employee["absences"])
        .iter()
        .filter(|r| r["kind"] != "truancy" && !yes(&r["informational"]))
        .map(|r| json!([r["from"], r["to"]]))
        .collect::<Vec<_>>();
    let ctx = dispatch(
        &json!({"op":"calendar","month":month,"today":view.now.date(),"absences":absences,
        "holidays":view.cfg["holidays"],"workdays":view.cfg["workdays"]}),
    )?;
    if yes(&ctx["wd"]) && ctx["days"] == ctx["wd"] {
        return error(
            400,
            "В этом месяце сотрудник не работал, KPI не рассчитывается",
        );
    }
    let params = &selected?["params"];
    if params.get("active_clients").is_some() || !matches!(kind, "calls" | "meetings" | "kp") {
        return error(400, "Расшифровка этой части KPI недоступна");
    }
    let card = context(view, employee, &ctx)?;
    let result = activity::detail(&card, code, params)?;
    let component = slice(&result["components"])
        .iter()
        .find(|c| c["audit"] == kind)?;
    let reviews: Reviews<'_> = slice(&result["review_rows"])
        .iter()
        .filter(|r| r["kind"] == kind)
        .map(|r| (s(&r["ref"]), r))
        .collect();
    let mut rules = Vec::new();
    let (mut records, unallocated) = match kind {
        "calls" => (
            calls(
                &card,
                params,
                code == "base_development",
                &reviews,
                &mut rules,
            )?,
            0,
        ),
        "meetings" => (
            meetings(
                &card,
                code == "operational_activity" && yes(&params["meeting_same_day_close"]),
                &reviews,
                &mut rules,
            )?,
            0,
        ),
        "kp" => proposals(
            &card,
            params,
            code == "base_development",
            &component["fact"],
            &reviews,
            &mut rules,
        )?,
        _ => return None,
    };
    for row in &mut records {
        let review = reviews.get(s(&row["id"]))?;
        row["review"] = (*review).clone();
        if !review["value"].is_null() {
            row["counted"] = json!(yes(&review["value"]));
        }
    }
    rules.push("Здесь показаны загруженные записи сотрудника за выбранный месяц без удалённых из KPI. Изменения в CRM, 1С и реестре появятся после обновления данных; при отсутствии записи проверьте дату, ответственного и условия выгрузки.".into());
    let mut response = json!({"kind":kind,"title":component["name"],"fact":component["fact"],"target":component["target"],
        "rules":rules,"summary":{"total":records.len(),"counted":records.iter().filter(|r|r["counted"]==true).count(),
            "duplicates":records.iter().filter(|r|r["duplicate"]==true).count(),"unallocated":unallocated}});
    response["records"] = Value::Array(records);
    Some(Ok((200, response)))
}

fn full_stamp(date: NaiveDateTime) -> String {
    if date.and_utc().timestamp_subsec_micros() == 0 {
        date.format("%Y-%m-%dT%H:%M:%S").to_string()
    } else {
        date.format("%Y-%m-%dT%H:%M:%S%.6f").to_string()
    }
}

struct Followups {
    coverage: Value,
    companies: HashMap<String, Vec<(NaiveDateTime, Value)>>,
}

impl Followups {
    fn load(card: &Card<'_, '_>, rows: &[Value], coverage: Value) -> Option<Self> {
        let mut companies: HashMap<String, Vec<(NaiveDateTime, Value)>> = HashMap::new();
        if !rows.is_empty() {
            let mut first = NaiveDateTime::MAX;
            let mut last = NaiveDateTime::MIN;
            for row in rows {
                let t = timestamp(&row["call_started_at"]).or_else(|| timestamp(&row["dt"]))?;
                first = first.min(t);
                last = last.max(t);
            }
            let end = last.checked_add_signed(TimeDelta::days(1))?;
            for mut event in card.rows(
                "SELECT * FROM crm_followups WHERE present=1 AND created>=? AND created<=?",
                [full_stamp(first), full_stamp(end)],
            )? {
                let mut moves = event["moves"].as_i64()?;
                if let Some(value) = event["override_moves"].as_i64() {
                    moves = moves
                        .checked_add(value)?
                        .checked_sub(event["override_baseline"].as_i64()?)?;
                }
                event["total_moves"] = json!(moves);
                event["state"] = json!(if moves > 5 {
                    "excluded"
                } else if yes(&event["completed"]) {
                    "completed"
                } else if let Some(end) = timestamp(&event["deadline"]) {
                    if end >= card.view.now {
                        "open"
                    } else {
                        "overdue"
                    }
                } else {
                    "undated"
                });
                let start = timestamp(&event["created"])?;
                let keys: Vec<Value> = serde_json::from_str(s(&event["companies"])).ok()?;
                for key in keys.iter().filter_map(Value::as_str) {
                    companies
                        .entry(key.to_owned())
                        .or_default()
                        .push((start, event.clone()));
                }
            }
        }
        Some(Self {
            coverage,
            companies,
        })
    }

    fn for_call(
        &self,
        card: &Card<'_, '_>,
        row: &Value,
    ) -> Option<(Option<bool>, &'static str, Vec<Value>)> {
        let start = timestamp(&row["call_started_at"]).or_else(|| timestamp(&row["dt"]))?;
        let end = start.checked_add_signed(TimeDelta::days(1))?;
        let date = start.date().to_string();
        let company = s(&row["company_id"]);
        let own = s(&row["crm_activity_id"]);
        let mut matched = Vec::new();
        let mut states = HashSet::new();
        for (created, event) in self.companies.get(company).into_iter().flatten() {
            if *created < start || *created > end || event["id"] == own {
                continue;
            }
            states.insert(s(&event["state"]));
            let mut linked = event.clone();
            linked["url"] = json!(crm::url(
                card,
                "activities",
                &json!({
                "contact":format!("COMPANY:{company}"),"crm_activity_id":event["id"]})
            ));
            matched.push(linked);
        }
        let covered = !row["company_id"].is_null()
            && s(&self.coverage["date_from"]) <= date.as_str()
            && date.as_str() <= s(&self.coverage["date_to"]);
        let (ok, text) = if !covered {
            (None, "Для этого звонка требуется обновление данных дел.")
        } else if states.contains("completed") {
            (Some(true), "Назначено выполнено.")
        } else if states.contains("open") {
            (Some(true), "Назначено дело не выполнено, срок актуален.")
        } else if states.contains("overdue") || states.contains("excluded") {
            (
                Some(false),
                "Назначено просрочено или число переносов больше пяти.",
            )
        } else {
            (
                Some(false),
                "Подходящего назначенного дела в течение 24 часов после звонка нет.",
            )
        };
        Some((ok, text, matched))
    }
}

fn calls(
    card: &Card<'_, '_>,
    params: &Value,
    tender: bool,
    reviews: &Reviews<'_>,
    rules: &mut Vec<String>,
) -> Option<Vec<Value>> {
    let lpr = params["require_lpr"] != false;
    let step = params["require_next_step"] != false;
    let unique = tender && yes(&params["one_call_per_contact_day"]);
    let through = format!("{}T23:59:59", card.last);
    let args = [card.login, card.first, &through];
    let rows=card.rows("SELECT a.*,CASE WHEN c.result IS NOT NULL THEN c.secretary END analysis_flag,
                m.secretary manual_flag FROM activities a LEFT JOIN call_analysis c ON c.id=a.id LEFT JOIN call_marks m ON m.id=a.id
                WHERE a.emp=? AND a.kind='call' AND a.dt>=? AND a.dt<=? ORDER BY a.dt,a.id",args)?;
    let followups = if step && matches!(s(&card.person["position"]), "pm" | "tender") {
        if let Some(span) = card
            .rows(
                "SELECT date_from,date_to FROM dataset_state WHERE dataset='crm_followups'",
                [],
            )?
            .into_iter()
            .next()
        {
            Some(Followups::load(card, &rows, span)?)
        } else {
            None
        }
    } else {
        None
    };
    let recordings:HashMap<_,_>=card.rows("SELECT id,phone,crm_activity_id,client_ref FROM call_records WHERE emp=? AND dt>=? AND dt<=?",args)?.into_iter().map(|r|(identity(&r["id"]),r)).collect();
    let b24 = &card.view.cfg["bitrix24"];
    let minimum = params["min_call_seconds"]
        .as_i64()
        .or_else(|| b24["min_call_seconds"].as_i64())
        .unwrap_or(120);
    let duration = if minimum % 60 == 0 {
        format!("От {} мин", minimum / 60)
    } else {
        format!("От {minimum} с")
    };
    let since = s(&card.view.rules["secretary_by_call_analysis_from"]);
    let extended = !since.is_empty() && card.month >= since;
    let company_lpr = yes(&b24["fields"]["company_lpr"]);
    rules.push(format!(
        "Засчитывается входящий или исходящий звонок продолжительностью не менее {minimum} секунд."
    ));
    rules.push(if extended{"Звонок не засчитывается, если должность контакта в Битрикс24 указывает на секретаря или по расшифровке Codex определил, что разговор был только с секретарём. Ручная отметка руководителя важнее обоих источников."}else{"В этом месяце признак секретаря определяется по должности контакта в CRM. Отметки руководителя и автоматического разбора к этому историческому месяцу не применяются."}.into());
    if lpr {
        rules.push("Для этого KPI нужна информация об ЛПР: подтверждённые сведения о лице, принимающем решение, в CRM клиента/контакта по действующей настройке.".into());
        if company_lpr {
            rules.push("Сведения об ЛПР берутся именно из карточки компании, в том числе для звонка её контакту или лиду. Заполните поле ЛПР компании подтверждёнными данными.".into());
        }
    }
    if followups.is_some() {
        rules.extend(["Следующий шаг — назначенное дело компании, связанной со звонком, созданное от момента звонка до истечения 24 часов включительно. Универсальное дело «Связаться с клиентом» подходит. Телефонные записи исключаются.","Зачёт дают выполненное дело или открытое дело с указанным непросроченным сроком. Выполненное дело учитывается и после его срока. При числе переносов больше пяти дело исключается из зачёта.","Из нескольких дел достаточно одного подходящего. Один звонок учитывается один раз. В расшифровке выполненное подходящее дело имеет приоритет над открытым.","Счётчик переносов начинается с первого загруженного среза и растёт при замеченном изменении срока. Несколько изменений между обновлениями различить невозможно. Администратор может указать точное число вручную. Последующие замеченные переносы прибавляются к этой корректировке."].map(str::to_owned));
    } else if step {
        rules.push("Следующий шаг: открытое дело, кроме повторного звонка, в карточке компании, связанной со звонком. Срок дела должен быть указан и не просрочен на текущий момент. Дата создания и ответственный не ограничены; закрытые дела не учитываются.".into());
    }
    if step {
        rules.push(
            "Задача, привязанная к карточке компании, учитывается как дело по тем же условиям."
                .into(),
        );
    }
    if unique {
        rules.push("Не более одного подходящего звонка в день одному CRM-контакту/карточке (без карточки — номеру телефона). Сначала проверяются все условия, затем исключаются повторы; неудачный ранний звонок не блокирует более поздний подходящий.".into());
    }
    let mut records = Vec::new();
    for row in rows {
        let id = s(&row["id"]);
        let Some(review) = reviews.get(id) else {
            continue;
        };
        let seconds = row["duration"].as_i64().unwrap_or_default();
        let incoming = matches!(s(&row["direction"]), "out" | "in");
        let direction = if row["direction"] == "out" {
            "исходящий"
        } else {
            "входящий/другое"
        };
        let (secretary, source) = if extended && !row["manual_flag"].is_null() {
            (yes(&row["manual_flag"]), "руководитель")
        } else if extended && yes(&row["secretary"]) {
            (true, "должность в Битрикс24")
        } else if extended && yes(&row["analysis_flag"]) {
            (true, "разбор Codex")
        } else {
            (yes(&row["secretary"]), "данные CRM/телефонии")
        };
        let mut checks=vec![
            check("outgoing","Входящий или исходящий",Some(incoming),format!("Направление: {direction}"),"Для этого показателя нужен входящий или исходящий разговор с клиентом."),
            check("duration",&duration,Some(seconds>=minimum),format!("Длительность {seconds} с; порог {minimum} с."),"Этот разговор короче нормы. Следующий содержательный разговор должен соответствовать порогу; длительность берётся из телефонии."),
            check("not_secretary","Не секретарь",Some(!secretary),format!("Источник признака: {source}"),if extended{"Если говорили только с секретарём, выйдите на нужного сотрудника. При ошибочной классификации попросите руководителя проверить отметку собеседника в разделе «Звонки»."}else{"Если разговор был с секретарём, выйдите на нужного сотрудника. Для этого исторического месяца проверьте корректность должности контакта в CRM и обновите данные."}),
        ];
        if lpr {
            let passed = yes(&row["is_lpr"]);
            let action = if !passed && s(&row["contact"]).starts_with("DEAL:") {
                "Звонок привязан к сделке: текущий источник не определяет ЛПР по этой привязке. Для этого звонка попросите проверить CRM-привязку; для следующих звонков используйте связанную карточку контакта, компании или лида с подтверждёнными сведениями об ЛПР."
            } else if company_lpr {
                "Уточните ЛПР и заполните подтверждённые сведения в карточке компании, к которой относится звонок, контакт или лид. В этом KPI используется поле ЛПР компании; после исправления обновите данные."
            } else {
                "Уточните, кто принимает решение, внесите подтверждённые сведения об ЛПР в CRM клиента/контакта и обновите данные. Если собеседник не ЛПР, организуйте контакт с ЛПР."
            };
            checks.push(check(
                "lpr",
                "Есть информация об ЛПР",
                Some(passed),
                if passed {
                    "Информация об ЛПР подтверждена в выгрузке."
                } else {
                    "Подтверждения ЛПР в выгрузке нет."
                },
                action,
            ));
        }
        let mut matched = vec![];
        if let Some(steps) = &followups {
            let (ok, info, activities) = steps.for_call(card, &row)?;
            matched = activities;
            checks.push(check("next_step","Зафиксирован следующий шаг",ok,info,"Назначьте дело связанной компании в течение 24 часов после звонка и выполните его или сохраните актуальный срок. Проверьте число переносов. Для этого звонка дело, созданное позже окна, зачёт не даст."));
        } else if step {
            let next = if yes(&row["next_step_deadline"]) {
                Some(s(&row["next_step_deadline"]) >= full_stamp(card.view.now).as_str())
            } else {
                (!row["next_step"].is_null()).then(|| yes(&row["next_step"]))
            };
            checks.push(check("next_step","Зафиксирован следующий шаг",next,if next==Some(true){"Открытое непросроченное дело в связанной компании найдено."}else{"Открытое непросроченное дело в связанной компании не найдено."},"Создайте в карточке связанной компании открытое дело с непросроченным сроком, кроме повторного звонка, либо актуализируйте срок существующего дела. Затем обновите данные."));
        }
        let eligible = checks
            .iter()
            .all(|c| c["state"] == "pass" || c["state"] == "na");
        let selected = review["auto"] == true;
        let duplicate = unique && eligible && !selected;
        if unique {
            let mut check=check("unique","Один контакт в день",Some(!duplicate),if duplicate{"Другой подходящий звонок этой карточке уже учтён за день."}else{"Повторы исключаются после проверки основных условий."},"Дополнительный звонок этому же контакту за тот же день не увеличит факт. Для дальнейшей работы используйте следующий день или другие контакты.");
            if !eligible {
                check["state"] = json!("na");
            }
            checks.push(check);
        }
        let unknown = followups.is_some() && checks.iter().any(|c| c["state"] == "unknown");
        let title = format!(
            "{} · {}:{:02}",
            fallback(&row["subject"], "Звонок"),
            seconds / 60,
            seconds % 60
        );
        let recording = recordings.get(id).unwrap_or(&Value::Null);
        let name = fallback(
            &row["client"],
            fallback(&recording["phone"], s(&row["contact"])),
        );
        let mut out = record(
            id,
            &row["dt"],
            &title,
            name,
            B24,
            checks,
            (!unknown).then_some(selected),
        );
        out["duplicate"] = json!(duplicate);
        let mut linked = pick(&row, &["id", "contact", "crm_entity", "crm_activity_id"]);
        if yes(&recording["crm_activity_id"]) {
            linked["crm_activity_id"] = recording["crm_activity_id"].clone();
        }
        out["url"] = json!(crm::url(card, "activities", &linked));
        out["client_url"] = json!(reference(card, s(&row["client_ref"]))
            .or_else(|| reference(card, s(&recording["client_ref"]))));
        if followups.is_some() {
            out["followups"] = Value::Array(matched);
        }
        records.push(out);
    }
    Some(records)
}

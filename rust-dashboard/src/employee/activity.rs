//! Detailed projections of the same call and proposal selection used by the matrix.
use super::crm::member;
use super::*;
use crate::kpi::{
    activity_data,
    sources::activity::{offers, paired_letters, select_calls},
    steps_for_call_period,
};

fn label(parts: &[&str]) -> String {
    parts
        .iter()
        .copied()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" · ")
}

fn mask(review: &Review) -> Value {
    json!({"decisions":review.saved,"excluded":review.removed})
}

fn elapsed(card: &Card<'_, '_>) -> Option<i64> {
    let cal = Calendar::new(card.view.cfg);
    let mut date = day(&card.ctx["first"])?;
    let end = day(&card.ctx["asof"])?;
    let mut days = 0;
    while date <= end {
        let away = slice(&card.person["absences"]).iter().any(|a| {
            !yes(&a["informational"])
                && a["kind"] != "truancy"
                && day(&a["from"]).is_some_and(|f| f <= date)
                && day(&a["to"]).is_none_or(|t| t >= date)
        });
        if cal.working(date) && !away {
            days += 1;
        }
        date = date.succ_opt()?;
    }
    Some(days)
}

fn meetings(
    card: &Card<'_, '_>,
    code: &str,
    p: &Value,
    review: &mut Review,
    extras: &mut Vec<Value>,
    details: &mut Vec<Value>,
) -> Option<Value> {
    let tender = code == "base_development";
    let same_day = !tender && yes(&p["meeting_same_day_close"]);
    let mut count = 0usize;
    for row in card.rows("SELECT * FROM activities WHERE emp=? AND kind='meeting' AND dt>=? AND dt<=? ORDER BY dt,id",
                          [card.login,card.first,&format!("{}T23:59:59",card.last)])? {
        let done=row["status"]=="done"&&yes(&row["has_protocol"])&&yes(&row["has_summary"]);
        let late=prefix(s(&row["closed_dt"]),10)>prefix(s(&row["dt"]),10);
        let note=label(&[s(&row["dt"]),s(&row["client"]),first_of(&row,&["subject","id"])]);
        count+=usize::from(review.apply(s(&row["id"]),note,Some(done&&!(same_day&&late)))==Some(true));
    }
    if !tender {
        // The API keeps natural order for exceptions, unlike the dated review list.
        let mut missing = Vec::new();
        let mut after = Vec::new();
        let mut late_rows = Vec::new();
        for row in card.rows("SELECT * FROM activities WHERE emp=? AND kind='meeting' AND status='done' AND dt>=? AND dt<=?",
                            [card.login,card.first,&format!("{}T23:59:59",card.last)])? {
            if review.removed.contains(s(&row["id"])){continue;}
            let date=prefix(s(&row["dt"]),10);
            let close=prefix(s(&row["closed_dt"]),10);
            if !(yes(&row["has_protocol"])&&yes(&row["has_summary"])) {
                missing.push(member(card,"activities",&row));
                details.push(json!([date,row["client"],"Встреча","нет протокола или резюме"]));
            }else if close>date {
                after.push(member(card,"activities",&row));
                late_rows.push(json!([date,row["client"],"Встреча",format!("закрыта {close}, не в день проведения")]));
            }
        }
        extras.push(extra("Встречи без протокола/резюме", missing));
        let mut closed = extra("Встречи закрыты не в день проведения", after);
        closed["hint"] = json!(if same_day {
            "не засчитываются"
        } else {
            "справочно"
        });
        extras.push(closed);
        details.extend(late_rows);
    }
    let name = if tender {
        "Встречи / ВКС"
    } else {
        "Встречи с протоколом и резюме"
    };
    let mut result = at_least(name, count, p["meetings_min"].clone(), "шт", B24);
    result["audit"] = json!("meetings");
    result["pace"] = card.pace(p["meetings_min"].as_f64()?);
    Some(result)
}

fn proposals(
    card: &Card<'_, '_>,
    code: &str,
    p: &Value,
    wd: i64,
    review: &mut Review,
    extras: &mut Vec<Value>,
    details: &mut Vec<Value>,
) -> Option<Value> {
    let tender = code == "base_development";
    let field = if tender { "out_of_tender" } else { "confirmed" };
    let kps = card.range("SELECT * FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id")?;
    let letters = card.rows(
        "SELECT * FROM kp_letters WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id",
        [card.login, card.first, &format!("{}T23:59:59", card.last)],
    )?;
    let since = s(&card.view.rules["kp_with_letters_from"]);
    let union = !since.is_empty() && card.month >= since;
    let journal = yes(&card.view.cfg["letters_sheet"]["url"]);
    let aggregate = !union && !tender && p["kp_confirmation"].as_str().unwrap_or("b24") == "b24";
    let limit = card.view.rules["kp_letter_match_days"]
        .as_i64()
        .unwrap_or(7);
    let known = union
        || journal
        || !tender
        || !card
            .rows(
                "SELECT 1 FROM kp WHERE out_of_tender IS NOT NULL LIMIT 1",
                [],
            )?
            .is_empty();
    let data = json!({"kp_review":mask(review),"days":limit,"union":union,"journal":journal,"known_outside":known,
        "kp":kps.iter().map(|r|json!([r["id"],r["dt"],r["client"],r[field]])).collect::<Vec<_>>(),
        "letters":letters.iter().map(|r|json!([r["id"],r["dt"],r["deal"]])).collect::<Vec<_>>()});
    let fact = offers(&data, p, tender)?;
    let pairs = if union {
        paired_letters(&data)
    } else {
        HashMap::new()
    };
    let paired: HashSet<_> = pairs.values().map(String::as_str).collect();
    let (mut docs, mut mails) = (Vec::new(), Vec::new());
    for (kind, rows) in [("kp", &kps), ("letter", &letters)] {
        let offer = kind == "kp";
        for row in rows {
            let id = s(&row["id"]);
            let key = format!("{kind}:{id}");
            if review.removed.contains(&key) {
                continue;
            }
            let auto = if union {
                Some(offer || !paired.contains(id))
            } else if aggregate {
                (offer && (letters.is_empty() || letters.len() >= kps.len()))
                    .then_some(!letters.is_empty())
            } else if tender && journal {
                Some(!offer)
            } else if offer {
                (known || !row[field].is_null()).then(|| yes(&row[field]))
            } else {
                Some(false)
            };
            let title = first_of(row, &["doc", "subject"]);
            let text = label(&[
                s(&row["dt"]),
                if title.is_empty() { &key } else { title },
                first_of(row, &["client", "deal"]),
            ]);
            review.apply(&key, text, auto);
            if offer {
                docs.push(row);
            } else {
                mails.push(row);
            }
        }
    }
    let target = if tender {
        p["kp_out_of_tender"].clone()
    } else {
        json!(p["kp_per_day"].as_i64()? * wd)
    };
    let basis = format!("{} в день × {wd} раб. дн.", p["kp_per_day"]);
    let (title, source) = if union {
        let mut matched = Vec::new();
        let mut events = Vec::new();
        let mut members = Vec::new();
        let lookup: HashMap<_, _> = mails.iter().map(|r| (s(&r["id"]), *r)).collect();
        for doc in docs {
            let info = member(card, "kp", doc);
            let mut note = String::new();
            if let Some(key) = pairs.get(s(&doc["id"])) {
                let mail = *lookup.get(key.as_str())?;
                let linked = member(card, "kp_letters", mail);
                matched.push(json!({"label":format!("КП {} ↔ письмо {}",s(&info["label"]),s(&linked["label"])),"url":linked["url"]}));
                note = format!("то же, что письмо от {}", prefix(s(&mail["dt"]), 10));
            }
            members.push(info);
            events.push((
                s(&doc["dt"]),
                format!("КП в 1С {}", s(&doc["doc"])),
                if yes(&doc["client"]) {
                    s(&doc["client"])
                } else {
                    "—"
                },
                note,
            ));
        }
        extras.push(extra("КП в 1С", members));
        extras.push(extra(
            "Писем в реестре исходящих",
            mails
                .iter()
                .map(|row| member(card, "kp_letters", row))
                .collect(),
        ));
        let mut duplicates = extra("Совпали — учтены один раз", matched);
        duplicates["hint"] = json!(format!("та же компания, даты не дальше {limit} дн."));
        extras.push(duplicates);
        for mail in mails {
            let note = if paired.contains(s(&mail["id"])) {
                "совпало с КП в 1С — не считается второй раз"
            } else {
                ""
            };
            events.push((
                prefix(s(&mail["dt"]), 10),
                format!("Письмо: {}", s(&mail["subject"])),
                if yes(&mail["deal"]) {
                    s(&mail["deal"])
                } else {
                    "—"
                },
                note.to_owned(),
            ));
        }
        events.sort_by_key(|r| r.0);
        for (date, kind, client, note) in events {
            details.push(if tender {
                json!([
                    date,
                    client,
                    "",
                    if note.is_empty() {
                        kind
                    } else {
                        format!("{kind} — {note}")
                    }
                ])
            } else {
                json!([date, client, kind, note])
            });
        }
        (
            if tender {
                "КП вне тендера: 1С + реестр исходящих".into()
            } else {
                format!("КП: 1С + реестр исходящих ({basis})")
            },
            "1С + журнал исходящих писем".to_owned(),
        )
    } else if tender {
        (
            "КП вне тендера".to_owned(),
            if journal {
                "журнал исходящих писем"
            } else {
                ONE
            }
            .to_owned(),
        )
    } else if aggregate {
        let title = if journal {
            "Исходящих писем в журнале"
        } else {
            "Исходящих писем с КП и вложением в сделках Б24"
        };
        extras.push(extra(
            "КП загружено в 1С",
            docs.iter().map(|row| member(card, "kp", row)).collect(),
        ));
        let mut mail = extra(
            title,
            mails
                .iter()
                .map(|row| member(card, "kp_letters", row))
                .collect(),
        );
        mail["hint"] = json!("засчитывается меньшее из двух чисел");
        extras.push(mail);
        let location = if journal {
            "в журнале исходящих"
        } else {
            "в сделке Б24"
        };
        (
            format!("КП в 1С, подтверждённые письмом {location} ({basis})"),
            format!(
                "1С + {}",
                if journal {
                    "журнал исходящих писем"
                } else {
                    B24
                }
            ),
        )
    } else {
        extras.push(extra(
            "КП без подтверждения отправки",
            docs.iter()
                .filter(|r| !yes(&r["confirmed"]))
                .map(|r| member(card, "kp", r))
                .collect(),
        ));
        (
            format!("КП в 1С со сканом письма ({basis})"),
            ONE.to_owned(),
        )
    };
    let mut c = at_least(title, fact, target.clone(), "шт", &source);
    c["audit"] = json!("kp");
    c["pace"] = card.pace(target.as_f64()?);
    Some(c)
}

pub(super) fn detail(card: &Card<'_, '_>, code: &str, p: &Value) -> Option<Value> {
    if p.get("touches").is_some() || yes(&p["calls_plain"]) {
        return None;
    }
    let tender = code == "base_development";
    let mut calls = card.review(code, "calls")?;
    let mut data = activity_data(
        card.view,
        card.login,
        day(&card.ctx["first"])?,
        day(&card.ctx["last"])?,
        p,
    )?;
    data["call_review"] = mask(&calls);
    let result = select_calls(&data, p, true)?;
    let steps = steps_for_call_period(result.counts, p, data["minimum"].as_i64()?);
    let mut rows = Vec::new();
    for row in card.rows("SELECT id,dt,client,subject,duration FROM activities WHERE emp=? AND kind='call' AND dt>=? AND dt<=? ORDER BY dt,id",
                       [card.login,card.first,&format!("{}T23:59:59",card.last)])? {
        let id=s(&row["id"]);
        let selected=result.selected.contains(id);
        let note=label(&[s(&row["dt"]),s(&row["client"]),first_of(&row,&["subject","id"])]);
        calls.apply(id,note,(!result.pending.contains(id)).then_some(selected));
        if tender&&selected&&rows.len()<200 {
            let duration=row["duration"].as_f64().unwrap_or_default()/60.0;
            rows.push(json!([prefix(s(&row["dt"]),16).replace('T'," "),row["client"],format!("{duration:.1}").parse::<f64>().ok()?,row["subject"]]));
        }
    }
    let away = card.ctx["days"].as_i64()?;
    let wd = card.ctx["wd"].as_i64()? - away;
    let daily = p["result_calls_per_day"].as_i64()?;
    let norm = daily * wd;
    let basis = if tender && away > 0 {
        format!(", без {away} дн. отсутствия")
    } else {
        String::new()
    };
    let mut call = at_least(
        format!("Результативные звонки ({daily} в день × {wd} раб. дн.{basis})"),
        result.reviewed,
        norm,
        "шт",
        B24,
    );
    call["audit"] = json!("calls");
    call["pace"] = if tender {
        if yes(&card.ctx["in_progress"]) {
            json!(daily * elapsed(card)?)
        } else {
            Value::Null
        }
    } else {
        card.pace(norm as f64)
    };
    let mut offers = card.review(code, "kp")?;
    let mut meetings_review = card.review(code, "meetings")?;
    let mut extras = Vec::new();
    let kp = proposals(card, code, p, wd, &mut offers, &mut extras, &mut rows)?;
    let meeting = meetings(card, code, p, &mut meetings_review, &mut extras, &mut rows)?;
    let columns = if tender {
        calls.rows.extend(meetings_review.rows);
        calls.rows.extend(offers.rows);
        ["Дата", "Клиент", "Длительность, мин", "Тема"]
    } else {
        calls.rows.extend(offers.rows);
        calls.rows.extend(meetings_review.rows);
        ["Дата", "Клиент", "Тип", "Комментарий"]
    };
    let mut out = json!({"funnel":{"title":"Как отбираются результативные звонки","steps":steps},
        "followup_summary":result.summary,"details":{"columns":columns}});
    if !tender {
        out["aggregation"] = json!("equal_mean");
    }
    out["components"] = if tender {
        json!([call, meeting, kp])
    } else {
        json!([call, kp, meeting])
    };
    out["review_rows"] = Value::Array(calls.rows);
    out["extra"] = Value::Array(extras);
    out["details"]["rows"] = Value::Array(rows);
    Some(out)
}

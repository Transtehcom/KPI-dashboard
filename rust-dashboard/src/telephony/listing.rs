//! Native call list and the filters consumed by web/index.html.
use super::*;
use chrono::{Datelike, Months};
use rusqlite::params_from_iter;

fn numeric(v: &Value) -> Option<i64> {
    v.as_i64().or_else(|| v.as_str()?.parse().ok())
}

fn keep_from(v: &View<'_>) -> Option<String> {
    let settings = &v.cfg["call_records"];
    let today = v.now.date();
    if let Some(months) = numeric(&settings["keep_months"]) {
        let purge = numeric(&settings["purge_day"]).unwrap_or(1);
        let back = months + if i64::from(today.day()) < purge { 1 } else { 0 };
        return today
            .with_day(1)?
            .checked_sub_months(Months::new(back.try_into().ok()?))
            .map(|d| d.to_string());
    }
    let days = numeric(&settings["keep_days"]).filter(|n| *n != 0)?;
    today
        .checked_sub_signed(TimeDelta::try_days(days)?)
        .map(|d| d.to_string())
}

struct Filter<'a> {
    login: Option<&'a str>,
    deal: Option<u64>,
    first: Option<String>,
    last: Option<String>,
    keep: Option<String>,
    allowed: Vec<&'a str>,
}

fn filters<'a>(v: &'a View<'_>) -> Result<Filter<'a>, Response> {
    let (mut first, mut last) = dates(v)?;
    if first.is_none() && last.is_none() && query(v, "all").is_none() {
        let start = match query(v, "month") {
            Some(m) => date(&format!("{m}-01")),
            None => v.now.date().with_day(1),
        }
        .ok_or_else(|| message(400, "Месяц указывается в формате ГГГГ-ММ"))?;
        first = Some(start);
        last = start
            .checked_add_months(Months::new(1))
            .and_then(|d| d.pred_opt());
    }
    if first.zip(last).is_some_and(|(a, b)| a > b) {
        return Err(message(400, "Начало периода позже его конца"));
    }
    let allowed: Vec<_> = access::roster(v.cfg)
        .iter()
        .filter_map(|e| e["login"].as_str())
        .filter(|&login| v.me["login"] == login || can_listen(v, Some(login)))
        .collect();
    let login = query(v, "login");
    if login.is_some_and(|id| !allowed.contains(&id)) {
        return Err(message(400, "Сотрудник не найден"));
    }
    let deal = if let Some(raw) = query(v, "deal") {
        let failure = || message(400, "Номер сделки — число (ID сделки в Битрикс24)");
        let raw = raw.trim();
        if !raw.bytes().all(|b| b.is_ascii_digit()) {
            return Err(failure());
        }
        first = None;
        last = None;
        Some(raw.parse().map_err(|_| failure())?)
    } else {
        None
    };
    Ok(Filter {
        login,
        deal,
        first: first.map(|d| d.to_string()),
        last: last.map(|d| d.to_string()),
        keep: keep_from(v),
        allowed,
    })
}

fn audio_status(row: &rusqlite::Row<'_>, keep: Option<&str>) -> Checked<&'static str> {
    if row.get::<_, bool>("present")? {
        return Ok("ready");
    }
    let when = row.get_ref("dt")?.as_str_or_null()?.unwrap_or_default();
    if row.get::<_, bool>("purged")? || keep.is_some_and(|limit| when < limit) {
        return Ok("purged");
    }
    if row.get::<_, Option<i64>>("attempts")?.unwrap_or_default() >= 5 {
        return Ok("error");
    }
    Ok("pending")
}

fn analysis(row: &rusqlite::Row<'_>) -> Checked<Value> {
    if !row.get::<_, bool>("analyzed")? {
        return Ok(Value::Null);
    }
    let mut summary: Value =
        serde_json::from_str(row.get_ref("summary")?.as_str_or_null()?.unwrap_or("null"))?;
    transcript::restore(&mut summary, row.get_ref("pii")?.as_str_or_null()?)?;
    let manual: Option<i64> = row.get("manual")?;
    let ai: Option<i64> = row.get("ai")?;
    let mut result = json!({
        "call_type":value(row,"call_type")?,
        "offer":row.get::<_,Option<bool>>("offer")?.unwrap_or_default(),
        "agreement":row.get::<_,Option<bool>>("agreement")?.unwrap_or_default(),
        "summary":summary
    });
    if let Some(mark) = manual.or(ai) {
        result["secretary"] = mark.into();
        result["secretary_manual"] = manual.is_some().into();
    }
    Ok(result)
}

fn records(v: &View<'_>, filter: &Filter<'_>) -> Checked<Vec<Value>> {
    let manager = admin(v);
    let mut args = Vec::<String>::new();
    let mut sql=String::from(
        "SELECT c.id,c.emp,c.dt,c.direction,c.duration,c.phone,c.client,c.crm_entity,c.crm_activity_id,c.client_ref,
                c.bindings,c.attempts,coalesce(c.file,'')<>'' AS present,coalesce(c.purged,'')<>'' AS purged,
                CASE WHEN t.segments IS NOT NULL THEN 'ready' WHEN t.attempts>=3 THEN 'error'
                     WHEN t.id IS NOT NULL THEN 'pending' END AS transcript,
                a.id IS NOT NULL AS analyzed,a.call_type,a.offer,a.agreement,a.result -> '$.summary' AS summary,
                a.pii,a.secretary AS ai,m.secretary AS manual"
    );
    if manager {
        sql.push_str(",coalesce(l.listens,0) AS listens");
    }
    // Keep the source LIMIT and sort independent of enrichment joins. SQLite
    // otherwise reverses the order of tied timestamps for department filters.
    sql.push_str(" FROM (SELECT * FROM call_records c WHERE 1=1");
    if let Some(login) = filter.login {
        sql.push_str(" AND c.emp=?");
        args.push(login.to_owned());
    } else if !manager {
        if filter.allowed.is_empty() {
            return Ok(vec![]);
        }
        let placeholders = std::iter::repeat_n("?", filter.allowed.len())
            .collect::<Vec<_>>()
            .join(",");
        sql.push_str(&format!(" AND c.emp IN ({placeholders})"));
        args.extend(filter.allowed.iter().map(|s| s.to_string()));
    }
    if let Some(deal) = filter.deal {
        sql.push_str(" AND ','||c.bindings||',' LIKE ?");
        args.push(format!("%,DEAL:{deal},%"));
    }
    if let Some(first) = &filter.first {
        sql.push_str(" AND c.dt>=?");
        args.push(first.to_owned());
    }
    if let Some(last) = &filter.last {
        sql.push_str(" AND c.dt<=?");
        args.push(format!("{last}T23:59:59"));
    }
    if manager && query(v, "feedback") == Some("pending") {
        sql.push_str(" AND EXISTS(SELECT 1 FROM call_feedback f WHERE f.record=c.id AND f.rating<5 AND f.resolved_at IS NULL)");
    }
    sql.push_str(
        " ORDER BY c.dt DESC LIMIT 5000) c LEFT JOIN call_transcripts t ON t.id=c.id
         LEFT JOIN call_analysis a ON a.id=c.id AND a.result IS NOT NULL",
    );
    if !manager && v.cfg["call_records"]["listen_own"] == false {
        sql.push_str(" AND c.emp<>?");
        args.push(v.me["login"].as_str().ok_or("missing login")?.to_owned());
    }
    sql.push_str(" LEFT JOIN call_marks m ON m.id=c.id");
    if manager {
        sql.push_str(
            " LEFT JOIN (SELECT record,count(*) AS listens FROM listen_log
                      WHERE result='ok' GROUP BY record) l ON l.record=c.id",
        );
    }
    let mut statement = v.db.prepare(&sql)?;
    let mut rows = statement.query(params_from_iter(args))?;
    let mut result = Vec::new();
    while let Some(row) = rows.next()? {
        let mut item = fields(
            row,
            &[
                "id",
                "emp",
                "dt",
                "direction",
                "duration",
                "phone",
                "client",
            ],
        )?;
        let status = audio_status(row, filter.keep.as_deref())?;
        item["audio"] = status.into();
        let bindings = row
            .get_ref("bindings")?
            .as_str_or_null()?
            .unwrap_or_default();
        item["deals"] = bindings
            .split(',')
            .filter_map(|s| s.strip_prefix("DEAL:"))
            .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
            .filter_map(|s| s.parse::<u64>().ok())
            .map(Value::from)
            .collect();
        let owner = row.get_ref("emp")?.as_str_or_null()?;
        urls(v.cfg, row, row.get_ref("id")?.as_str_or_null()?, &mut item)?;
        item["emp_url"] = owner
            .and_then(|id| access::employee(v.cfg, id))
            .and_then(|e| access::profile(v.cfg, &e["b24_user_id"]))
            .into();
        item["transcript"] = row
            .get_ref("transcript")?
            .as_str_or_null()?
            .or((status == "ready").then_some("pending"))
            .into();
        let audible = can_listen(v, owner);
        item["analysis"] = if audible { analysis(row)? } else { Value::Null };
        if manager {
            item["listens"] = value(row, "listens")?;
        }
        item["emp_name"] = person_name(v.cfg, &item["emp"]);
        item["can_listen"] = audible.into();
        item["can_rate"] =
            (!manager && audible && v.me["login"] == item["emp"] && item["analysis"].is_object())
                .into();
        item["feedback"] = json!([]);
        result.push(item);
    }
    Ok(result)
}

pub(super) fn build(v: &View<'_>) -> Checked<Response> {
    let filter = match filters(v) {
        Ok(filter) => filter,
        Err(error) => return Ok(error),
    };
    let mut calls = records(v, &filter)?;
    feedback::attach(v, &mut calls)?;
    let manager = admin(v);
    let employees: Vec<Value> = access::roster(v.cfg)
        .iter()
        .filter(|person| {
            if manager {
                access::bitrix_id(&person["b24_user_id"]).is_some()
            } else {
                person["login"]
                    .as_str()
                    .is_some_and(|id| filter.allowed.contains(&id))
            }
        })
        .map(|e| json!({"login":e["login"],"name":e["name"]}))
        .collect();
    let mut response = json!({
        "calls":[],"login":filter.login,"deal":filter.deal,"date_from":filter.first,"date_to":filter.last,
        "employees":employees,"keep_from":filter.keep,"portal":access::portal_origin(v.cfg),
        "model_options":options::models(manager),"feedback_criteria":options::criteria(),
        "download":if manager {json!({"started":null,"finished":null,"message":"","running":false})}else{Value::Null}
    });
    response["calls"] = Value::Array(calls);
    Ok((200, response))
}

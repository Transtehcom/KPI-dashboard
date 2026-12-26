//! A single conditional INSERT deduplicates seeks and repeated reads, including
//! when multiple tabs request the recording at the same time.
use super::*;

pub(super) fn record(v: &View<'_>, record: &Recording, ip: &str, result: &str) -> Checked<()> {
    if !access::writable_snapshot(v.db, v.cfg)? {
        return Err("unmarked database".into());
    }
    let login = v.me["login"].as_str().ok_or("missing login")?;
    let timestamp = |time: chrono::NaiveDateTime| time.format("%Y-%m-%dT%H:%M:%S").to_string();
    v.db.execute(
        "INSERT INTO listen_log(ts,login,record,emp,ip,result)
         SELECT ?1,?2,?3,?4,?5,?6
         WHERE ?6='denied' OR NOT EXISTS(
             SELECT 1 FROM listen_log WHERE login=?2 AND record=?3 AND result=?6 AND ts>=?7)",
        params![
            timestamp(v.now),
            login,
            record.id,
            record.owner,
            ip,
            result,
            timestamp(v.now - TimeDelta::minutes(10))
        ],
    )?;
    Ok(())
}

pub(super) fn listing(v: &View<'_>) -> Checked<Response> {
    let (from, to) = match dates(v) {
        Ok(pair) => pair,
        Err(error) => return Ok(error),
    };
    let from = from
        .unwrap_or(v.now.date() - TimeDelta::days(30))
        .to_string();
    let to = to.unwrap_or(v.now.date()).to_string();
    let mut statement=v.db.prepare(
        "SELECT l.ts,l.login,l.record,l.emp,l.ip,l.result,c.dt AS call_dt,c.client,c.direction,c.duration,
                c.crm_entity,c.crm_activity_id,c.client_ref
         FROM listen_log l LEFT JOIN call_records c ON c.id=l.record
         WHERE l.ts>=?1 AND l.ts<=?2 AND (?3 IS NULL OR l.login=?3)
         ORDER BY l.ts DESC LIMIT 2000"
    )?;
    let mut rows = statement.query(params![from, format!("{to}T23:59:59"), query(v, "login")])?;
    let mut records = Vec::new();
    while let Some(row) = rows.next()? {
        let mut item = fields(
            row,
            &[
                "ts",
                "login",
                "record",
                "emp",
                "ip",
                "result",
                "call_dt",
                "client",
                "direction",
                "duration",
                "crm_entity",
                "crm_activity_id",
                "client_ref",
            ],
        )?;
        urls(v.cfg, row, None, &mut item)?;
        item["name"] = person_name(v.cfg, &item["login"]);
        item["emp_name"] = person_name(v.cfg, &item["emp"]);
        records.push(item);
    }
    Ok((200, json!({"date_from":from,"date_to":to,"rows":records})))
}

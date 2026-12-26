//! 1C workload records. The closure rules differ by document source.
use super::{
    dates::{local_time, stamp},
    rows,
    team::Person,
    text, truth, Result,
};
use rusqlite::Connection;
use serde_json::{json, Map, Value};
use std::collections::HashMap;

const TENDER: &str = "Document_ТТК_Тендер";
const QUOTE: &str = "Document_КоммерческоеПредложениеКлиенту";
const ORDER: &str = "Document_ЗаказПоставщику";
const SUPPLY: &str = "Document_ТТК_ЗаявкаВОтделСнабжения";
const FORWARDER: &str = "Document_ПоручениеЭкспедитору";
const TRANSPORT: &str = "Document_ТТК_ЗаявкаНаРасчетТранспортныхРасходов";
const PAYMENT: &str = "Document_ЗаявкаНаРасходованиеДенежныхСредств";
const IMMEDIATE: [&str; 7] = [
    "Document_ПриобретениеТоваровУслуг",
    "Document_ПоступлениеБезналичныхДенежныхСредств",
    "Document_РеализацияТоваровУслуг",
    "Document_ОжидаемоеПоступлениеДенежныхСредств",
    "Document_СписаниеБезналичныхДенежныхСредств",
    "Document_СчетНаОплатуКлиенту",
    "Document_ДоверенностьВыданная",
];

fn closed(row: &Value) -> bool {
    let status = text(&row["status"]);
    let completed = truth(&row["closed_at"]);
    match text(&row["entity"]) {
        ORDER => {
            row["payment_pct"].as_f64() == Some(100.) && row["receipt_pct"].as_f64() == Some(100.)
        }
        TENDER => !matches!(status, "Черновик" | "Подготавливается"),
        QUOTE => matches!(status, "Действует" | "Отменено"),
        SUPPLY if status.is_empty() => completed,
        SUPPLY => matches!(status, "Отработана" | "Отменена"),
        FORWARDER => completed,
        TRANSPORT => status == "Отработана",
        PAYMENT => status == "Отклонена" || completed,
        entity => IMMEDIATE.contains(&entity) || truth(&row["posted"]),
    }
}

#[derive(Default)]
struct Closures {
    quotes: HashMap<String, String>,
    tenders: HashMap<String, (String, Value)>,
}

impl Closures {
    fn read(db: &Connection) -> Result<Self> {
        let mut history = Self::default();
        // Only parse payloads for these two document types. The correlated lookup
        // still checks all versions, including any moved to a different document.
        let mut stmt=db.prepare(
            "SELECT e.payload FROM operations_events e
             WHERE e.source='onec'
               AND (instr(e.entity_id,':kp:')>0 OR instr(e.entity_id,':tender:')>0 OR e.entity_id IS NULL)
               AND e.id=(SELECT id FROM operations_events latest
                  WHERE latest.source='onec' AND latest.event_id IS e.event_id
                  ORDER BY latest.observed_at DESC,latest.id DESC LIMIT 1)")?;
        let mut cursor = stmt.query([])?;
        while let Some(row) = cursor.next()? {
            let event: Value = serde_json::from_slice(row.get_ref(0)?.as_bytes()?)?;
            if event["time_verified"] != true {
                continue;
            }
            let Some(moment) = local_time(text(&event["at"])).map(stamp) else {
                continue;
            };
            let entity = text(&event["entity_id"]);
            if entity.contains(":tender:")
                && matches!(
                    text(&event["source_register"]),
                    "InformationRegister_ТТКСостоянияДокументов"
                        | "InformationRegister_ТТК_СостоянияДокументов"
                )
            {
                let key = entity.replacen(":tender:", &format!(":{TENDER}:"), 1);
                let current = history.tenders.entry(key).or_default();
                if moment > current.0 {
                    *current = (moment, event["status"].clone());
                } else if moment == current.0 && current.1 != event["status"] {
                    current.1 = Value::Null;
                }
            } else if entity.contains(":kp:") && event["status"] == "Действует" {
                let key = entity.replacen(":kp:", &format!(":{QUOTE}:"), 1);
                let current = history.quotes.entry(key).or_default();
                if *current < moment {
                    *current = moment;
                }
            }
        }
        Ok(history)
    }

    fn enrich(&self, row: &mut Value, uid: i64, home: bool) {
        let entity = text(&row["entity"]);
        let timing = !IMMEDIATE.contains(&entity);
        let done = closed(row);
        let id = text(&row["id"]);
        let key = id
            .strip_suffix(&format!(":{}", text(&row["emp"])))
            .unwrap_or(id);
        if !timing {
            row["closed_at"] = row["date"].clone();
            row["deadline"] = Value::Null;
            row["deadline_source"] = Value::Null;
        } else if entity == TENDER {
            let found = self
                .tenders
                .get(key)
                .filter(|(_, status)| done && truth(status) && status == &row["status"]);
            row["closed_at"] = json!(found.map(|(at, _)| at));
            row["closed_at_source"] = json!(
                found.map(|(_, status)| format!("ТТК состояния документов · {}", text(status)))
            );
        } else if entity == QUOTE {
            row["closed_at"] = json!(self.quotes.get(key).filter(|_| done));
        } else if entity == ORDER && !done {
            row["closed_at"] = Value::Null;
            row["closed_at_source"] = Value::Null;
        }
        if home {
            *row = json!({"uid":uid,"entity":row["entity"],"number":row["number"],"is_closed":done,
                "deadline":row["deadline"],"closed_at":row["closed_at"],"timing_applicable":timing});
        } else {
            row["uid"] = uid.into();
            row["posted"] = truth(&row["posted"]).into();
            row["is_closed"] = done.into();
            row["open"] = (!done).into();
            row["timing_applicable"] = timing.into();
        }
    }
}

fn metadata(db: &Connection, home: bool) -> Result<Value> {
    let states = rows(db, "SELECT * FROM workload_onec_state ORDER BY entity", [])?;
    let updated = states
        .iter()
        .filter(|r| truth(&r["updated"]))
        .map(|r| text(&r["updated"]))
        .min();
    if home {
        return Ok(json!({"loaded":updated.is_some()}));
    }
    let since = states
        .iter()
        .filter(|r| truth(&r["updated"]) && truth(&r["since"]))
        .map(|r| text(&r["since"]))
        .max();
    let errors: Map<String, Value> = states
        .iter()
        .filter(|r| truth(&r["error"]))
        .map(|r| (text(&r["entity"]).to_owned(), r["error"].clone()))
        .collect();
    Ok(json!({"loaded":updated.is_some(),"updated":updated,"since":since,"errors":errors}))
}

pub(super) fn load(
    db: &Connection,
    people: &[&Person<'_>],
    home: bool,
) -> Result<(Vec<Value>, Value)> {
    let meta = metadata(db, home)?;
    if people.is_empty() {
        return Ok((Vec::new(), meta));
    }
    let logins: HashMap<_, _> = people.iter().map(|p| (p.login, p.uid)).collect();
    let columns = if home {
        "id,emp,entity,number,date,posted,deadline,closed_at,status,payment_pct,receipt_pct"
    } else {
        "*"
    };
    let mut docs = rows(
        db,
        &format!(
            "SELECT {columns} FROM workload_onec_documents
        WHERE emp IN (SELECT key FROM json_each(?1)) ORDER BY date DESC,id"
        ),
        [serde_json::to_string(&logins)?],
    )?;
    let history = if docs
        .iter()
        .any(|d| matches!(text(&d["entity"]), TENDER | QUOTE))
    {
        Closures::read(db)?
    } else {
        Closures::default()
    };
    for row in &mut docs {
        let uid = *logins
            .get(text(&row["emp"]))
            .ok_or("missing workload owner")?;
        history.enrich(row, uid, home);
    }
    Ok((docs, meta))
}

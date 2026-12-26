use super::respond;
use crate::View;
use rusqlite::Connection;
use serde_json::{json, Value};

fn response(db: &Connection, cfg: &Value, user: usize, query: &[(&str, &str)]) -> (u16, Value) {
    let q = query
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_string()))
        .collect();
    let v = View {
        db,
        cfg,
        rules: &Value::Null,
        me: &cfg["employees"][user],
        q: &q,
        body: &Value::Null,
        now: "2026-10-22T12:00:00".parse().unwrap(),
        method: "GET",
        path: "/api/metrics",
    };
    respond(&v).expect("native metrics response").unwrap()
}

fn fixture() -> (Connection, Value) {
    // The Windows build shares Python's SQLite DLL. Initialization must
    // precede the first concurrent in-memory connection on this platform.
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(r#"
        CREATE TABLE department_section_access(department TEXT PRIMARY KEY, sections TEXT);
        INSERT INTO department_section_access VALUES ('ОП','["metrics"]'),('ОЛ','["metrics"]'),('ОС','["metrics"]');
        CREATE TABLE employees(login TEXT, name TEXT, department TEXT, sort INTEGER, onec_manager TEXT);
        INSERT INTO employees VALUES ('sales','Sales','ОП',1,'S'),('team','Team','ОП',2,'T'),
                                     ('log','Log','ОЛ',3,'L'),('other','Other','ОС',4,'O');
        CREATE TABLE transport_requests(id TEXT,emp TEXT,dt TEXT,created_at TEXT,doc TEXT,status TEXT,
            posted INTEGER,deleted INTEGER,sales_manager TEXT,address TEXT,history TEXT,route TEXT,carrier TEXT,
            cost REAL,due_at TEXT);
        CREATE TABLE forwarder_orders(id TEXT,emp TEXT,dt TEXT,created_at TEXT,doc TEXT,status TEXT,
            posted INTEGER,deleted INTEGER,ship_date TEXT,delivery_date TEXT,plan_sum REAL,carrier TEXT,route TEXT,
            fact_sum REAL,dop TEXT,dof TEXT,dpp TEXT,dfp TEXT);
        CREATE TABLE supply_funnel(id TEXT, emp TEXT, dt TEXT, customer_order TEXT, client TEXT, stage TEXT, doc TEXT,
            status TEXT, created_at TEXT, closed_at TEXT, due_at TEXT, order_dt TEXT, suppliers INTEGER);
        CREATE TABLE supplier_orders(id TEXT, emp TEXT, doc TEXT, dt TEXT, supplier TEXT, amount_novat REAL,
            planned_date TEXT,actual_date TEXT, customer_order TEXT);
    "#).unwrap();
    let cfg = json!({"employees":[
        {"login":"mgr","name":"Admin","role":"manager","department":"ОП"},
        {"login":"sales","name":"Sales","role":"employee","department":"ОП"},
        {"login":"log","name":"Log","role":"employee","department":"Отдел логистики"},
        {"login":"other","name":"Other","role":"employee","department":"ОС"},
        {"login":"closed","name":"Closed","role":"employee","department":"IT"}
    ]});
    (db, cfg)
}

#[test]
fn permissions_precede_direction_and_date_validation() {
    let (db, cfg) = fixture();
    assert_eq!(
        response(&db, &cfg, 4, &[("kind", "supply")]),
        (403, json!({"error":"Раздел закрыт для вашего отдела"}))
    );
    for (who, kind) in [(1, "supply"), (1, "logistics"), (2, "sales"), (3, "supply")] {
        assert_eq!(
            response(&db, &cfg, who, &[("kind", kind)]),
            (
                403,
                json!({"error":"Направление метрик закрыто для вашего отдела"})
            )
        );
    }
    assert_eq!(
        response(&db, &cfg, 0, &[]),
        (400, json!({"error":"Неизвестный раздел метрик"}))
    );
    assert_eq!(
        response(
            &db,
            &cfg,
            0,
            &[("kind", "sales"), ("date_to", "2026-02-29")]
        ),
        (
            400,
            json!({"error":"Дата указывается в формате ГГГГ-ММ-ДД"})
        )
    );
    assert_eq!(
        response(
            &db,
            &cfg,
            0,
            &[("kind", "logistics"), ("date_from", "2026-10-24")]
        ),
        (400, json!({"error":"Начало периода позже его конца"}))
    );
}

#[test]
fn supply_tracks_handover_approval_and_order_without_double_counting() {
    let (db, cfg) = fixture();
    db.execute_batch(r#"
        INSERT INTO supply_funnel(id,emp,doc,dt,status,closed_at,customer_order,order_dt,due_at) VALUES
            ('a','other','a','2026-10-01','Отработана','2026-10-03','X, Y','2026-10-05',NULL),
            ('b','other','b','2026-10-20','Поступила',NULL,NULL,NULL,'2026-10-21T11:00:00'),
            ('c','other','c','2026-09-10','Отработана','2026-09-11',NULL,NULL,NULL);
        INSERT INTO supplier_orders(id,emp,doc,dt,customer_order,planned_date) VALUES
            ('d','other','d','2026-10-06','Y','2026-10-20');
    "#).unwrap();
    let (status, result) = response(&db, &cfg, 0, &[("kind", "supply")]);
    assert_eq!(status, 200);
    assert_eq!(
        result["tiles"],
        json!({"in_work":2,"received":2,"done_calc":1,"done_orders":0,"overdue":2})
    );
    assert_eq!(
        result["people"][0]["stages"],
        json!({"calc":1,"handed":0,"approve":0,"placed":0,"shipping":1})
    );
    assert_eq!(result["requests"][0]["late_days"], 1);
    assert_eq!(result["orders"][0]["late_days"], 2);
    assert_eq!(result["stages"][2]["left"], 1);
}

#[test]
fn logistics_restricts_rows_by_login_or_exact_manager_alias_and_keeps_deleted_totals() {
    let (db, cfg) = fixture();
    db.execute_batch(r#"
        INSERT INTO transport_requests(id,emp,doc,dt,status,deleted,sales_manager,history) VALUES
            ('a','log','a','2026-10-15','ВРаботе',0,NULL,'[["Поступила","2026-09-01"],["ВРаботе","2026-10-20"]]'),
            ('b','other','b','2026-10-18','Поступила',1,'L',NULL),
            ('c','other','c','2026-10-18','ВРаботе',0,'LL',NULL);
        INSERT INTO forwarder_orders(id,emp,doc,dt,status,deleted,ship_date) VALUES
            ('d','log','d','2026-10-16','ПоискТС',0,'2026-10-21'),
            ('e','other','e','2026-10-16','ВПути',0,NULL),
            ('f','log','f','2026-10-16','Завершено',0,NULL);
    "#).unwrap();
    let (status, result) = response(&db, &cfg, 2, &[("kind", "logistics")]);
    assert_eq!(status, 200);
    assert_eq!(
        result["tiles"],
        json!({"total":2,"deleted":1,"in_work":2,"overdue":1,"ship_today":0,"deliver_today":0})
    );
    assert_eq!(result["stages"][0]["max_days"], 7);
    assert_eq!(result["people"][0]["total"], 2);
    assert_eq!(result["people"][0]["stages"]["closed"], 1);
    assert_eq!(result["forwarder_orders"].as_array().unwrap().len(), 2);
    assert_eq!(result["registry"].as_array().unwrap().len(), 1);
}

#[test]
fn sales_filters_before_enriching_and_preserves_layered_action_priority() {
    let (db, mut cfg) = fixture();
    cfg["portal_origin"] = json!("https://example.test");
    db.execute_batch(r#"
        CREATE TABLE sales_objects(id TEXT, emp TEXT, type TEXT, client TEXT, stage TEXT, channel TEXT, order_1c TEXT, due TEXT,
            f_req TEXT, f_plant TEXT, f_log TEXT, f_extra TEXT, f_price TEXT, ready TEXT, proof TEXT, handover TEXT,
            docs TEXT, debt REAL, pay_due TEXT, url TEXT);
        CREATE TABLE sales_actions(id TEXT,obj_id TEXT,what TEXT,dept TEXT,executor TEXT,due TEXT,kind TEXT,status TEXT,
            needs_id TEXT,question TEXT,link TEXT,ord INTEGER);
        CREATE TABLE crm_deals(id TEXT,emp TEXT,client TEXT,client_ref TEXT);
        CREATE TABLE receivables(id TEXT,emp TEXT,doc TEXT,amount REAL,due_date TEXT,paid_date TEXT);
        CREATE TABLE sales(id TEXT,emp TEXT,doc TEXT,signed INTEGER);
        INSERT INTO sales_objects(id,emp,type,client,stage,channel,order_1c,due) VALUES
          ('Б24-С-001','sales','Сделка','К','Расчёт','Прямые','X-1','2026-10-19T13:00'),
          ('other','team','Исполнение','В','Исполнение','Прямые',NULL,NULL);
        INSERT INTO sales_actions(id,obj_id,what,dept,executor,due,kind,status,needs_id,ord) VALUES
          ('1','Б24-С-001','Обычное','Продажи','П','2026-10-20T11:00','Расчёт','Открыто','Нет',1),
          ('2','Б24-С-001','Срочное','Финансы','С','2026-10-24T11:59','Подача','Ожидание','Да',2),
          ('3','other','Скрыто','Финансы','С','2026-10-22T09:00','Подача','Ожидание','Да',3);
        INSERT INTO crm_deals VALUES ('deal001','sales','К','COMPANY:321');
        INSERT INTO receivables VALUES ('1','sales','X-1',1900,'2026-10-19',NULL),('2','team','X-1',800,'2026-10-13',NULL);
        INSERT INTO sales VALUES ('1','sales','X-10',1),('2','team','X-1',1);
        INSERT INTO supply_funnel(id,emp,customer_order,stage,doc) VALUES('r','team','X-1','ordered','r');
    "#).unwrap();
    let (status, result) = response(&db, &cfg, 1, &[("kind", "sales")]);
    assert_eq!(status, 200);
    assert_eq!(result["objects"].as_array().unwrap().len(), 1);
    assert_eq!(result["actions"].as_array().unwrap().len(), 2);
    let obj = &result["objects"][0];
    assert_eq!(obj["debt_late"], 1900.0);
    assert_eq!(obj["auto"], json!(["url"]));
    assert_eq!(obj["url"], "https://example.test/crm/deal/details/1/");
    assert_eq!(
        obj["client_url"],
        "https://example.test/crm/company/details/321/"
    );
    assert_eq!(result["panel"]["critical"][0]["what"], "Срочное");
    assert_eq!(result["panel"]["critical"][1]["tag"], "Просрочка продаж");
    assert_eq!(
        result["panel"]["tiles"],
        json!({"today":0,"hard":1,"sales_late":1,"waiting":1})
    );
    cfg["employees"][1]["view_dept_kpi"] = json!(true);
    cfg["employees"]
        .as_array_mut()
        .unwrap()
        .push(json!({"login":"team","department":"ОП","name":"Team"}));
    let (_, team) = response(&db, &cfg, 1, &[("kind", "sales")]);
    assert_eq!(team["objects"].as_array().unwrap().len(), 2);
    assert_eq!(
        team["objects"][0]["auto"],
        json!(["url", "handover", "proof", "docs"])
    );
    assert_eq!(team["objects"][0]["debt"], 2700.0);
}

#[test]
fn accepts_iso_week_dates_but_rejects_malformed_or_impossible_calendar_values() {
    for s in ["2026-10-22", "20261022", "2026-W43-4", "2026W434"] {
        assert_eq!(super::parse_date(s).unwrap().to_string(), "2026-10-22");
    }
    for s in ["2026-W43", "2026W43"] {
        assert_eq!(super::parse_date(s).unwrap().to_string(), "2026-10-19");
    }
    for s in [
        "2026-02-29",
        "2026-3-1",
        "2026-W+1",
        "2026W+14",
        "2026-W00",
        "0000-01-01",
        "2026-13-01",
        "2026-11-31",
    ] {
        assert!(super::parse_date(s).is_none(), "malformed date {s}");
    }
}

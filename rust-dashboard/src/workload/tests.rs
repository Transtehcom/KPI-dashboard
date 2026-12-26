use super::respond;
use crate::View;
use rusqlite::Connection;
use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

const SCHEMA: &str = include_str!("fixture.sql");
const NOW: &str = "2026-04-04T12:15:40";
const WORK: &str = "/api/workload";
const MEMBERS: &str = "/api/workload-members";
mod decisions;
mod operations;

fn cfg() -> Value {
    json!({
        "portal_origin":"https://portal.example.test:8443",
        "workload":{"author_only":["helper"]},
        "employees":[
            {"login":"admin","name":"Admin","title":"Исполнительный директор","role":"manager","b24_user_id":1},
            {"login":"first","name":"First","role":"employee","department":"ОП","b24_user_id":2},
            {"login":"lead","name":"Lead","department":"ОП","view_dept_kpi":true,"b24_user_id":"3"},
            {"login":"peer","name":"Peer","department":"ОП","title":"ИТ-специалист","b24_user_id":4},
            {"login":"other","name":"Other","department":"ОС","b24_user_id":4},
            {"login":"helper","name":"Assistant","department":"ОС","b24_user_id":5},
            {"login":"empty","name":"Nobody","department":"ОП","b24_user_id":"n/a"},
            {"login":"none","name":"None","b24_user_id":6,"view_dept_kpi":true},
            {"login":"title","name":"Title","title":"Юрист","b24_user_id":8},
            {"login":"loglead","department":"ОЛ","view_dept_kpi":true,"b24_user_id":9},
            {"login":"logpeer","name":"Transit","department":"Отдел логистики (ОЛ)","b24_user_id":10}
        ]
    })
}

fn rules() -> Value {
    json!({"departments":{"ОП":"Продажи","ОС":"Снабжение"}})
}

fn db(sql: &str) -> Connection {
    // The Windows GNU test runtime needs SQLite initialized before its first open.
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let c = Connection::open_in_memory().unwrap();
    c.execute_batch(SCHEMA).unwrap();
    c.execute_batch(sql).unwrap();
    c
}

fn request(c: &Connection, cfg: &Value, case: &Value) -> (u16, Value) {
    let me = cfg["employees"]
        .as_array()
        .unwrap()
        .iter()
        .find(|row| row["login"] == case["login"])
        .unwrap();
    let q = if case["q"].is_null() {
        Default::default()
    } else {
        serde_json::from_value(case["q"].clone()).unwrap()
    };
    let view = View {
        db: c,
        cfg,
        rules: &rules(),
        me,
        q: &q,
        body: &case["body"],
        now: NOW.parse().unwrap(),
        method: case["method"].as_str().unwrap_or("GET"),
        path: case["path"].as_str().unwrap(),
    };
    respond(&view)
        .unwrap_or_else(|| panic!("Unhandled native route {case}"))
        .unwrap()
}

fn get(c: &Connection, user: &str, home: bool) -> Value {
    let query = if home {
        json!({"view":"home"})
    } else {
        json!({})
    };
    let (status, payload) = request(c, &cfg(), &json!({"login":user,"path":WORK,"q":query}));
    assert_eq!(status, 200, "{payload}");
    payload
}

/// Compare complete responses with the Python handler using exactly the same synthetic SQL.
fn parity(cfg: &Value, sql: &str, cases: Vec<Value>) {
    let mut child = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .args(["-B", "-X", "utf8", "tests/rust_workload_oracle.py"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("Python test runtime");
    let input =
        json!({"now":NOW,"schema":SCHEMA,"cfg":cfg,"rules":rules(),"sql":sql,"cases":cases});
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(input.to_string().as_bytes()).unwrap();
    drop(stdin);
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success(), "Python fixture failed");
    let expected: Vec<Value> = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(expected.len(), cases.len());
    let c = db(sql);
    for (case, want) in cases.iter().zip(expected) {
        assert_ne!(want[0], 500, "Invalid baseline for {case}");
        let got = serde_json::to_value(request(&c, cfg, case)).unwrap();
        compare(&got, &want, &case.to_string());
    }
}

fn compare(got: &Value, want: &Value, path: &str) {
    match (got, want) {
        (Value::Object(a), Value::Object(b)) => {
            for (key, value) in b {
                let v = a.get(key).unwrap_or_else(|| panic!("missing {path}.{key}"));
                compare(v, value, &format!("{path}.{key}"));
            }
            for key in a.keys() {
                assert!(b.contains_key(key), "extra {path}.{key}");
            }
        }
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path} count");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                compare(x, y, &format!("{path}[{i}]"));
            }
        }
        _ => assert_eq!(got, want, "{path}"),
    }
}

#[test]
fn employee_never_gets_unrelated_people_or_configuration() {
    let c = db("");
    let own = get(&c, "first", false);
    assert_eq!(
        own["people"],
        json!([{"uid":2,"login":"first","name":"First","position":null,"group":"ОП","included":true,
        "url":"https://portal.example.test:8443/company/personal/user/2/","dept":"Продажи"}])
    );
    assert_eq!(own["has_data"], false);
    assert!(own.get("configuration").is_none());
    let department = get(&c, "lead", false);
    assert_eq!(department["people"].as_array().unwrap().len(), 3);
    assert_eq!(department["people"][2]["group"], "IT");
    assert!(department.get("configuration").is_none());
    assert_eq!(
        get(&c, "none", false)["people"].as_array().unwrap().len(),
        1
    );
    assert_eq!(
        get(&c, "loglead", true)["people"].as_array().unwrap().len(),
        2
    );
    assert_eq!(get(&c, "empty", false)["people"], json!([]));
}

#[test]
fn home_omits_admin_configuration_and_full_source_metadata() {
    let c =
        db("INSERT INTO workload_member_settings VALUES ('first',0,'ЮО','admin','2026-01-01');");
    let home = get(&c, "admin", true);
    let full = get(&c, "admin", false);
    assert_eq!(home["onec"], json!({"loaded":false}));
    assert_eq!(home["people"][1]["group"], "Помощники руководителя");
    assert_eq!(home["people"][2]["included"], false);
    assert_eq!(home["people"][2]["group"], "ЮО");
    assert!(home.get("configuration").is_none());
    assert!(home.get("portal").is_none());
    assert_eq!(full["configuration"]["members"][2]["default_group"], "ОП");
    assert_eq!(full["director"], 1);
    assert_eq!(full["portal"], "portal.example.test:8443");
    assert_eq!(full["generated"], NOW);
}

#[test]
fn membership_is_manager_only_atomic_and_persistent() {
    let c = db("");
    let batch = json!([{"login":"first","direction":"ФО","included":true},{"login":"lead","included":false}]);
    let save = |user: &str, members: Value| {
        request(
            &c,
            &cfg(),
            &json!({"login":user,"method":"POST","path":MEMBERS,"body":{"members":members}}),
        )
    };
    assert_eq!(save("lead", batch.clone()).0, 403);
    assert_eq!(
        save("admin", json!([batch[0],{"login":"none","included":true}])).0,
        400
    );
    assert_eq!(get(&c, "first", true)["people"][0]["group"], "ОП");
    assert_eq!(save("admin", batch), (200, json!({"ok":true})));
    assert_eq!(get(&c, "first", true)["people"][0]["group"], "ФО");
    assert_eq!(get(&c, "lead", true)["people"][1]["included"], false);
    let audit: String = c
        .query_row(
            "SELECT updated_by FROM workload_member_settings WHERE login='lead'",
            [],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(audit, "admin");
    assert_eq!(
        save(
            "admin",
            json!([{"login":"first","included":true,"direction":""}])
        )
        .0,
        200
    );
    assert_eq!(get(&c, "first", true)["people"][0]["group"], "ОП");
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_roster_and_member_validation() {
    let mut cases = Vec::new();
    for user in ["admin", "first", "lead", "loglead", "none", "empty", "peer"] {
        cases.push(json!({"login":user,"path":WORK}));
        cases.push(json!({"login":user,"path":WORK,"q":{"view":"home"}}));
    }
    cases.push(json!({"login":"admin","path":WORK,"q":{"month":"2026-13"}}));
    cases.push(json!({"login":"first","path":MEMBERS,"method":"POST","body":{"members":[]}}));
    for batch in [
        json!(null),
        json!([1]),
        json!([{}]),
        json!([{"login":"empty","included":true}]),
        json!([{"login":"first","included":1}]),
        json!([{"login":"first","included":true,"direction":"bad"}]),
        json!([{"login":"first","included":true},{"login":"first","included":false}]),
        json!([{"login":"none","included":true}]),
        json!([{"login":"first","included":false,"direction":"ЮО"}]),
        json!([{"login":"none","included":true,"direction":"ОП"}]),
    ] {
        cases
            .push(json!({"login":"admin","path":MEMBERS,"method":"POST","body":{"members":batch}}));
    }
    cases.push(json!({"login":"admin","path":WORK}));
    parity(&cfg(), "", cases);
}

const TASKS: &str = r#"
INSERT INTO task_people VALUES(17,'Guest'),(2,'Old entry');
INSERT INTO task_ledger (id,uid,title,status,priority,project,tags,creator,control,created,deadline,closed,parent,history,project_id) VALUES
 ('10',2,'return','3','2','Task group','["Помощь"," блокировка "]',17,1,'2026-03-20T08:00:00','2026-04-04T15:00:00',null,null,
 '[["2026-03-21T08:00:00","RESPONSIBLE_ID","5","2",17],
   ["2026-04-01T08:00:00","STATUS","3","4",2],
   ["2026-04-01T11:00:00","STATUS","4","3",17],
   ["2026-04-02T11:00:00","DEADLINE","2026-04-02T12:00:00","2026-04-04T15:00:00",2],
   ["2026-04-03T11:00:00","RESULT","","ok",2]]','003'),
 ('11',2,'accepted','5','0',null,null,3,1,'2026-03-20T08:00:00','2026-04-03T16:00:00','2026-04-03T17:00:00',null,
 '[["2026-04-01T11:00:00","DEADLINE","2026-04-01T10:00:00","2026-04-02T10:00:00",3],
   ["2026-04-01T14:00:00","DEADLINE","2026-04-02T10:00:00","2026-04-03T16:00:00",3],
   ["2026-04-03T15:30:00","STATUS","3","4",2],
   ["2026-04-03T17:00:00","STATUS","4","5",3]]',null),
 ('12',2,'wait review','4',null,null,null,3,1,'2026-03-21T00:00:00','2026-04-02T12:15:40',null,null,
 '[["2026-04-01T14:00:00","STATUS","2","4",2]]',null),
 ('13',2,'self','6',null,null,null,2,1,'2026-03-19T00:00:00',null,null,null,
 '[["2026-03-19T14:00:00","DEADLINE","2026-03-19T16:00:00",null,2]]',null),
 ('20',3,'peer','1',null,null,null,2,0,'2026-03-18T00:00:00',null,null,null,null,null),
 ('30',2,'parent','1',null,null,null,2,0,'2026-03-18T00:00:00',null,null,null,null,null),
 ('31',7,'rejected child','7',null,null,null,2,0,'2026-03-18T00:00:00',null,null,'30',null,null),
 ('32',2,'rejected','7',null,null,null,2,0,'2026-03-18T00:00:00',null,null,null,null,null),
 ('33',4,'shared uid','2',null,null,null,2,0,'2026-03-18T00:00:00',null,null,null,null,null),
 ('34',5,'different department','3',null,null,null,42,0,'2026-03-18T00:00:00',null,null,null,null,null);
"#;

#[test]
fn shared_uid_and_foreign_subtasks_do_not_leak_or_resurrect_a_parent() {
    let c = db(TASKS);
    let own = get(&c, "first", false);
    let ids = |v: &Value| {
        v["tasks"]
            .as_array()
            .unwrap()
            .iter()
            .map(|t| t["id"].clone())
            .collect::<Vec<_>>()
    };
    assert_eq!(json!(ids(&own)), json!(["12", "10", "11", "13"]));
    assert_eq!(
        json!(ids(&get(&c, "lead", true))),
        json!(["12", "10", "11", "13", "20"])
    );
    assert!(ids(&get(&c, "other", false)).is_empty());
    assert_eq!(
        get(&c, "admin", false)["tasks"].as_array().unwrap().len(),
        7
    );
    assert_eq!(get(&c, "empty", false)["has_data"], false);
}

#[test]
fn review_returns_and_unapproved_extension_keep_separate_time_intervals() {
    let c = db(TASKS);
    let report = get(&c, "first", false);
    let tasks = &report["tasks"];
    assert_eq!(tasks[0]["review_delay_days"], 2);
    assert_eq!(tasks[0]["overdue_days"], 0);
    assert_eq!(tasks[1]["on_rework"], true);
    assert_eq!(tasks[1]["creator_name"], "Guest");
    assert_eq!(
        tasks[1]["project_url"],
        "https://portal.example.test:8443/workgroups/group/3/"
    );
    assert_eq!(tasks[1]["deadline"], "2026-04-02T12:00:00");
    assert_eq!(tasks[1]["remarks"][1]["review"], true);
    assert_eq!(tasks[1]["overdue_days"], 3);
    assert_eq!(
        tasks[2]["late_intervals"],
        json!([{"start":"2026-04-01T10:00:00","end":"2026-04-01T11:00:00"}])
    );
    assert_eq!(tasks[2]["exec_at"], "2026-04-03T15:30:00");
    assert_eq!(tasks[2]["on_time"], true);
    assert_eq!(tasks[2]["quality"], "remarks");
    assert_eq!(tasks[3]["mode"], "simple");
    assert_eq!(tasks[3]["blocked"], true);
    let home = get(&c, "first", true);
    assert_eq!(
        home["tasks"][2],
        json!({"uid":2,"id":"11","title":"accepted","open":false,
        "on_review":false,"deadline":"2026-04-03T16:00:00","exec_at":"2026-04-03T15:30:00","closed":"2026-04-03T17:00:00"})
    );
}

fn workload_cases() -> Vec<Value> {
    ["first", "lead", "peer", "other", "empty", "admin"]
        .into_iter()
        .flat_map(|user| {
            [
                json!({"login":user,"path":WORK}),
                json!({"login":user,"path":WORK,"q":{"view":"home"}}),
            ]
        })
        .collect()
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_complete_tasks_and_home() {
    parity(&cfg(), TASKS, workload_cases());
    let mut config = cfg();
    config["portal_origin"] = Value::Null;
    config["workload"]["block_tags"] = json!(["новая метка"]);
    config["workload"]["director_b24_id"] = json!("17");
    let mut sql = TASKS.to_string();
    for (i, status) in ["1", "2", "3", "4", "5", "6", "9"].iter().enumerate() {
        for variant in 0..8 {
            let history = match variant {
                0 => r#"[]"#,
                1 => {
                    r#"[["2026-04-01T11:00:00","STATUS","3","4",2],["2026-04-01T11:30:00","STATUS","4","5",3]]"#
                }
                2 => {
                    r#"[["2026-04-01T09:00:00","STATUS","3","4",2],["2026-04-01T09:30:00","STATUS","4","3",3],["2026-04-01T12:00:01","STATUS","3","4",2]]"#
                }
                3 => {
                    r#"[["2026-04-01T09:00:00","DEADLINE","2026-04-01T09:00:00","2026-04-03T12:00:00",3],["2026-04-02T22:33:44","UF_TASK_WEBDAV_FILES",null,null,2]]"#
                }
                4 => r#"[["2026-04-01T11:00:00","DEADLINE",null,"2026-04-04T12:15:40",3]]"#,
                5 => {
                    r#"[["2026-04-01T11:00:00","DEADLINE","2026-04-01T09:00:00","2026-04-02T15:30:00",2],["2026-04-03T14:00:00","DEADLINE","2026-04-02T15:30:00","2026-04-03T16:00:00",3]]"#
                }
                6 => {
                    r#"[["2026-04-01T11:00:00","STATUS","3","4",2],["2026-04-01T15:00:00","STATUS","4","1",3],["2026-04-02T15:40:00","STATUS","1","5",3]]"#
                }
                _ => {
                    r#"[["2026-04-01T11:00:00","STATUS","3","4",2],["2026-04-01T15:00:00","STATUS","4","5",3],["2026-04-02T13:00:00","STATUS","5","3",3],["2026-04-02T15:40:00","STATUS","3","4",2],["2026-04-03T15:40:00","STATUS","4","5",3]]"#
                }
            };
            let id = 100 + i * 10 + variant;
            let control = variant % 2;
            sql.push_str(&format!(r#"INSERT INTO task_ledger(id,uid,title,status,tags,creator,control,created,deadline,closed,history)
                VALUES ('{id}',2,'State {variant}','{status}','["Новая Метка"]',3,{control},'2026-03-20T08:00:00','2026-04-02T12:15:40','2026-04-03T15:40:00','{history}');"#));
        }
    }
    parity(&config, &sql, workload_cases());
}

const DOCS: &str = r#"
INSERT INTO workload_onec_state VALUES ('type1','2026-03-31','2026-01-10',null),('type2','2026-03-27','2026-01-09','warning'),('future',null,'2026-03-29','error');
INSERT INTO workload_onec_documents (id,emp,entity,number,date,posted,deadline,closed_at,status) VALUES
 ('onec:b:Document_ТТК_Тендер:a:first','first','Document_ТТК_Тендер','T-1','2026-04-04',0,null,'2026-04-02','Выиграно'),
 ('onec:b:Document_ТТК_Тендер:b:first','first','Document_ТТК_Тендер','T-2','2026-04-03',1,null,'2026-04-01','Выиграно'),
 ('onec:b:Document_КоммерческоеПредложениеКлиенту:a:first','first','Document_КоммерческоеПредложениеКлиенту','KP-1','2026-04-02',0,null,'2026-04-01','Действует'),
 ('entry','first','Document_ПриобретениеТоваровУслуг','R-1','2026-04-01',0,'2026-04-07','2026-04-06',null),
 ('order1','first','Document_ЗаказПоставщику','01','2026-03-31',1,'2026-04-03','2026-04-02',null),
 ('order2','first','Document_ЗаказПоставщику','02','2026-03-31',0,null,'2026-04-01',null),
 ('only','peer','Document_ТТК_ЗаявкаВОтделСнабжения','03','2026-03-31',1,null,null,'Отменена'),
 ('foreign','other','Document_ТТК_ЗаявкаВОтделСнабжения','04','2026-03-31',1,null,null,'Черновик');
UPDATE workload_onec_documents SET payment_pct=100, receipt_pct=98.6, closed_at_source='old' WHERE id='order1';
UPDATE workload_onec_documents SET payment_pct=100, receipt_pct=100 WHERE id='order2';
INSERT INTO operations_events(source,event_id,entity_id,observed_at,payload) VALUES
 ('onec','1','onec:b:tender:a','2026-04-02T18:00:00','{"entity_id":"onec:b:tender:a","time_verified":true,"at":"2026-04-02T09:10:11Z","status":"Выиграно","source_register":"InformationRegister_ТТКСостоянияДокументов"}'),
 ('onec','2','onec:b:tender:b','2026-04-02T18:00:00','{"entity_id":"onec:b:tender:b","time_verified":true,"at":"2026-04-02T09:10:11","status":"Выиграно","source_register":"InformationRegister_ТТКСостоянияДокументов"}'),
 ('onec','3','onec:b:tender:b','2026-04-02T19:00:00','{"entity_id":"onec:b:tender:b","time_verified":true,"at":"2026-04-02T09:10:11","status":"Черновик","source_register":"InformationRegister_ТТК_СостоянияДокументов"}'),
 ('onec','4','onec:b:kp:a','2026-04-02T18:00:00','{"entity_id":"onec:b:kp:a","time_verified":true,"at":"2026-04-02T16:10:11","status":"Действует"}'),
 ('onec','4','onec:b:kp:a','2026-04-02T19:00:00','{"entity_id":"onec:b:kp:a","time_verified":true,"at":"2026-04-02T09:10:11+03:00","status":"Действует"}'),
 ('onec','5','onec:b:kp:a','2026-04-03T19:00:00','{"entity_id":"onec:b:kp:a","time_verified":false,"at":"2026-04-03T18:15:40","status":"Действует"}'),
 ('bitrix','6','onec:b:kp:a','2026-04-03T19:00:00','{"entity_id":"onec:b:kp:a","time_verified":true,"at":"2026-04-03T18:15:40","status":"Действует"}');
"#;

#[test]
fn verified_document_history_distinguishes_ambiguous_closure_and_instant_items() {
    let c = db(DOCS);
    let response = get(&c, "first", false);
    let docs = &response["documents"];
    assert_eq!(docs.as_array().unwrap().len(), 6);
    assert_eq!(docs[0]["closed_at"], "2026-04-02T14:10:11");
    assert_eq!(docs[1]["closed_at"], Value::Null);
    assert_eq!(docs[2]["closed_at"], "2026-04-02T11:10:11");
    assert_eq!(docs[3]["closed_at"], "2026-04-01");
    assert_eq!(docs[3]["timing_applicable"], false);
    assert_eq!(docs[4]["open"], true);
    assert_eq!(docs[4]["closed_at_source"], Value::Null);
    assert_eq!(docs[5]["is_closed"], true);
    assert_eq!(
        get(&c, "lead", false)["documents"]
            .as_array()
            .unwrap()
            .len(),
        7
    );
    assert_eq!(get(&c, "other", true)["documents"][0]["number"], "04");
    assert_eq!(get(&c, "peer", true)["documents"][0]["number"], "03");
    assert_eq!(response["has_data"], true);
    assert_eq!(get(&c, "admin", false)["has_data"], false);
    assert_eq!(
        response["onec"],
        json!({"loaded":true,"updated":"2026-03-27","since":"2026-01-10","errors":{"type2":"warning","future":"error"}})
    );
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_document_types_and_scope() {
    let mut sql = format!("{TASKS}{DOCS}");
    let entities = [
        "Document_ТТК_Тендер",
        "Document_КоммерческоеПредложениеКлиенту",
        "Document_ЗаказПоставщику",
        "Document_ТТК_ЗаявкаВОтделСнабжения",
        "Document_ПоручениеЭкспедитору",
        "Document_ТТК_ЗаявкаНаРасчетТранспортныхРасходов",
        "Document_ЗаявкаНаРасходованиеДенежныхСредств",
        "Document_ПриобретениеТоваровУслуг",
        "Document_ПоступлениеБезналичныхДенежныхСредств",
        "Document_РеализацияТоваровУслуг",
        "Document_ОжидаемоеПоступлениеДенежныхСредств",
        "Document_СписаниеБезналичныхДенежныхСредств",
        "Document_СчетНаОплатуКлиенту",
        "Document_ДоверенностьВыданная",
        "Other",
    ];
    for (i, entity) in entities.iter().enumerate() {
        for (j, status) in [
            "Черновик",
            "Подготавливается",
            "Отменена",
            "Отработана",
            "Отклонена",
            "Действует",
            "Отменено",
            "",
        ]
        .iter()
        .enumerate()
        {
            let posted = j % 2;
            let closed = if j % 3 == 0 || status.is_empty() {
                "'2026-04-01'"
            } else {
                "NULL"
            };
            sql.push_str(&format!("INSERT INTO workload_onec_documents(id,emp,entity,number,date,posted,closed_at,status) VALUES('doc-{i}-{j}','first','{entity}','{i}-{j}','2026-03-15',{posted},{closed},'{status}');"));
        }
    }
    parity(&cfg(), &sql, workload_cases());
}

#[test]
fn revoked_grants_block_cached_rosters_and_direct_documents() {
    let c = db(&format!(
        "{TASKS}{}",
        include_str!("operations_fixture.sql")
    ));
    let workload = json!({"login":"first","path":WORK,"q":{"view":"home"}});
    let direct = json!({"login":"first","path":"/api/operations/document","q":{"id":"moved"}});
    assert_eq!(request(&c, &cfg(), &workload).0, 200);
    assert_eq!(request(&c, &cfg(), &direct).0, 200);
    c.execute(
        "UPDATE department_section_access SET sections='[]' WHERE department='ОП'",
        [],
    )
    .unwrap();
    for case in [workload, direct] {
        assert_eq!(
            request(&c, &cfg(), &case),
            (403, json!({"error":"Раздел закрыт для вашего отдела"}))
        );
    }
}

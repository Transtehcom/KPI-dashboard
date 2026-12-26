use super::respond;
use crate::{metrics, View};
use rusqlite::{types::ValueRef, Connection};
use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

const SQL: &str = include_str!("fixture.sql");
const NOW: &str = "2026-04-04T12:15:40";
const OBJECT: &str = "/api/sales-object";
const ACTION: &str = "/api/sales-action";
const METRICS: &str = "/api/metrics";

fn fixture() -> Connection {
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(SQL).unwrap();
    db
}

fn cfg() -> Value {
    json!({"captured_at":NOW,"test_snapshot":1,"portal_origin":"https://crm.example.test",
    "bitrix24":{"webhook":"https://crm.example.test/"},
    "employees":[
        {"login":"admin","name":"Admin","role":"manager"},
        {"login":"seller","name":"Seller","role":"employee","department":"ОП"},
        {"login":"peer","name":"Peer","role":"employee","department":"ОП","view_dept_kpi":true},
        {"login":"supply","name":"Supply","role":"employee","department":"ОС"},
        {"login":"full","name":"Full department","role":"employee","department":"Отдел продаж"}
    ]})
}

fn post(path: &str, body: Value) -> Value {
    json!({"path":path,"method":"POST","role":0,"body":body})
}
fn panel(role: usize, emp: &str, channel: &str) -> Value {
    json!({"path":METRICS,"method":"GET","role":role,"q":{"kind":"sales","emp":emp,"channel":channel}})
}
fn call(db: &Connection, case: &Value) -> (u16, Value) {
    let config = cfg();
    let query = if case["q"].is_null() {
        Default::default()
    } else {
        serde_json::from_value(case["q"].clone()).unwrap()
    };
    let view = View {
        db,
        cfg: &config,
        rules: &Value::Null,
        me: &config["employees"][case["role"].as_u64().unwrap() as usize],
        q: &query,
        body: &case["body"],
        now: NOW.parse().unwrap(),
        path: case["path"].as_str().unwrap(),
        method: case["method"].as_str().unwrap(),
    };
    let reply = if view.path == METRICS {
        metrics::respond(&view)
    } else {
        respond(&view)
    };
    reply
        .unwrap_or_else(|| panic!("missing route {case}"))
        .unwrap()
}

fn rows(db: &Connection, table: &str) -> Value {
    let mut statement = db
        .prepare(&format!("SELECT * FROM {table} ORDER BY rowid"))
        .unwrap();
    let keys: Vec<_> = statement
        .column_names()
        .into_iter()
        .map(str::to_owned)
        .collect();
    let mut cursor = statement.query([]).unwrap();
    let mut result = Vec::new();
    while let Some(row) = cursor.next().unwrap() {
        let mut item = json!({});
        for (i, key) in keys.iter().enumerate() {
            item[key] = match row.get_ref(i).unwrap() {
                ValueRef::Null => Value::Null,
                ValueRef::Integer(i) => json!(i),
                ValueRef::Real(n) => json!(n),
                ValueRef::Text(s) => json!(std::str::from_utf8(s).unwrap()),
                _ => panic!("unexpected blob"),
            };
        }
        result.push(item);
    }
    Value::Array(result)
}

#[test]
fn patch_does_not_store_derived_debt_or_receipt_flags() {
    let db = fixture();
    let report = call(&db, &panel(0, "Все", "Все")).1;
    assert_eq!(report["objects"][0]["debt"], 0.);
    assert_eq!(report["objects"][0]["docs"], "Принято");
    let edit = post(
        OBJECT,
        json!({"action":"patch","id":"Б24-С-77","client":" Updated "}),
    );
    assert_eq!(call(&db, &edit), (200, json!({"ok":true})));
    let stored = rows(&db, "sales_objects");
    assert_eq!(stored[0]["client"], "Updated");
    assert_eq!(stored[0]["debt"], 125.);
    assert_eq!(stored[0]["stage_auto"], 1);
    assert_eq!(stored[0]["updated_by"], "admin");
    assert_eq!(stored[0]["updated_at"], NOW);
    for field in ["url", "proof", "handover", "docs"] {
        assert!(stored[0][field].is_null())
    }
    assert_eq!(
        call(
            &db,
            &post(
                OBJECT,
                json!({"action":"patch","id":"Б24-С-77","stage":"КП"})
            )
        )
        .0,
        200
    );
    assert_eq!(rows(&db, "sales_objects")[0]["stage_auto"], 1);
    assert_eq!(
        call(
            &db,
            &post(
                OBJECT,
                json!({"action":"patch","id":"Б24-С-77","stage":"Договор"})
            )
        )
        .0,
        200
    );
    assert_eq!(rows(&db, "sales_objects")[0]["stage_auto"], 0);
}

#[test]
fn edits_require_a_manager_and_a_matching_detached_copy() {
    let db = fixture();
    for path in [OBJECT, ACTION] {
        let mut case = post(
            path,
            json!({"action":"delete","id":if path==OBJECT{"legacy"}else{"A1"}}),
        );
        for role in [1, 2, 3] {
            case["role"] = json!(role);
            assert_eq!(call(&db, &case).0, 403);
        }
    }
    db.execute("UPDATE ttk_rust_snapshot SET captured_at='different'", [])
        .unwrap();
    assert_eq!(
        call(&db, &post(OBJECT, json!({"action":"delete","id":"legacy"}))).0,
        403
    );
    assert_eq!(
        call(&db, &post(ACTION, json!({"action":"delete","id":"A1"}))).0,
        403
    );
    assert_eq!(rows(&db, "sales_objects").as_array().unwrap().len(), 3);
    assert_eq!(rows(&db, "sales_actions").as_array().unwrap().len(), 1);
}

#[test]
fn sales_action_order_filters_and_unlinked_rows_survive_edits() {
    let db = fixture();
    let add = post(
        OBJECT,
        json!({"id":"new","type":"Сделка","stage":"Расчёт","emp":"peer","channel":"Тендеры","debt":"1 202,985"}),
    );
    assert_eq!(call(&db, &add).0, 200);
    let action = post(
        ACTION,
        json!({"id":"A2","obj_id":"new","what":" Review ","kind":"Подача","status":"Открыто",
        "dept":"Продажи","due":"2026-04-04T13:00","needs_id":"Да"}),
    );
    assert_eq!(call(&db, &action).0, 200);
    let edit = post(
        ACTION,
        json!({"id":"A1","obj_id":"Б24-С-77","what":"Reassign","dept":"Снабжение","status":"Ожидание"}),
    );
    assert_eq!(call(&db, &edit).0, 200);
    let report = call(&db, &panel(0, "peer", "Тендеры")).1;
    assert_eq!(report["objects"][3]["debt"], 1202.985);
    assert_eq!(report["actions"][0]["ord"], 11);
    assert_eq!(report["actions"][1]["ord"], 12);
    assert_eq!(report["actions"][0]["selected"], false);
    assert_eq!(report["actions"][1]["selected"], true);
    assert_eq!(report["panel"]["tiles"]["hard"], 1);
    assert_eq!(
        call(&db, &panel(0, "seller", "Прямые")).1["panel"]["tiles"]["waiting"],
        1
    );
    assert_eq!(
        call(&db, &panel(1, "Все", "Все")).1["actions"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    assert_eq!(
        call(&db, &post(OBJECT, json!({"action":"delete","id":"new"}))).0,
        200
    );
    let after = call(&db, &panel(0, "Все", "Все")).1;
    assert_eq!(after["actions"][1]["manager"], "Нет связи");
    assert_eq!(after["actions"][1]["active"], false);
    assert_eq!(
        call(
            &db,
            &post(OBJECT, json!({"action":"patch","id":"new","client":"typo"}))
        )
        .0,
        400
    );
}

const ORACLE: &str = r#"
import datetime as dt, json, sqlite3, sys, threading
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
from app.server import App, Handler
request=json.load(sys.stdin)
cfg=request['cfg']
class Clock(dt.datetime):
    @classmethod
    def now(cls,tz=None):
        return cls.fromisoformat(cfg['captured_at']).replace(tzinfo=tz)
class Today(dt.date):
    @classmethod
    def today(cls):
        return cls.fromisoformat(cfg['captured_at'][:10])
dt.datetime,dt.date=Clock,Today
db=sqlite3.connect(':memory:')
db.row_factory=sqlite3.Row
db.executescript(request['sql'])
app=App.__new__(App)
app.con,app.config,app.rules,app.lock=db,cfg,{},threading.RLock()
handler=Handler.__new__(Handler)
handler.app,handler.token=app,lambda:'fixture'
replies=[]
for case in request['cases']:
    app.session_user=lambda _:cfg['employees'][case['role']]
    handler.body=lambda:case.get('body',{})
    response=handler.api_response(case['method'],case['path'],case.get('q',{}))
    replies.append([response.code,response.data])
state={name:[dict(row) for row in db.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in ('sales_objects','sales_actions')}
db.close()
json.dump(dict(replies=replies,state=state),sys.stdout,ensure_ascii=False,allow_nan=False)
"#;

fn parity(cases: &[Value]) {
    let mut child = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .args(["-B", "-X", "utf8", "-c", ORACLE])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("Python test runtime");
    let input = json!({"cfg":cfg(),"sql":SQL,"cases":cases});
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(input.to_string().as_bytes()).unwrap();
    drop(stdin);
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success());
    let expected: Value = serde_json::from_slice(&output.stdout).unwrap();
    let db = fixture();
    let replies = expected["replies"].as_array().unwrap();
    assert_eq!(replies.len(), cases.len());
    for (case, answer) in cases.iter().zip(replies) {
        assert_ne!(answer[0], 500);
        let got = call(&db, case);
        assert_eq!(&json!(got), answer, "{case}");
        assert!(db.is_autocommit());
    }
    for table in ["sales_objects", "sales_actions"] {
        assert_eq!(rows(&db, table), expected["state"][table]);
    }
}

#[test]
#[ignore = "uses the original Python handler with an in-memory test database"]
fn python_complete_sales_edit_and_filter_sequence() {
    let mut cases = Vec::new();
    for path in [OBJECT, ACTION] {
        for role in 1..=3 {
            let mut denied = post(path, json!({"action":"delete","id":"A1"}));
            denied["role"] = json!(role);
            cases.push(denied);
        }
    }
    for body in [
        json!({}),
        json!({"id":" "}),
        json!({"id":"new","type":"Сделка"}),
        json!({"id":"new","type":"Факт","stage":"Лиды"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","emp":"supply"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","emp":"full"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","channel":"bad"}),
        json!({"id":"new","type":"Сделка","stage":"bad"}),
        json!({"id":"new","type":"Сделка","stage":"КП","entered":"2026-02-29"}),
        json!({"id":"new","type":"Исполнение","stage":"КП","due":"2026-03-12T8:00"}),
        json!({"id":"new","type":"Лид","stage":"КП","pay_due":"n/a"}),
        json!({"id":"new","type":"Лид","stage":"КП","debt":"None"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","f_req":"bad"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","ready":"Не требуется"}),
        json!({"id":"new","type":"Сделка","stage":"Лиды","docs":"bad"}),
        json!({"id":"new","type":"Сделка","source":"1С"}),
        json!({"id":" new ","type":"Сделка","stage":"Расчёт","channel":"Тендеры","emp":"peer","debt":"15 500,255",
            "due":"2026-04-03T22:44:55+05:00","f_req":"Готово","f_log":"Нет","docs":"Не требуется","entered":"2026-04-01"}),
        json!({"id":"unknown","action":"patch","due":"2026-01-01"}),
        json!({"id":"new","action":"patch"}),
        json!({"id":"new","action":"patch","source":"1С"}),
        json!({"id":"new","action":"patch","client":"double","due":"2026-03-01"}),
        json!({"id":"new","action":"patch","stage":""}),
        json!({"id":"legacy","action":"patch","client":" Import "}),
        json!({"id":"Б24-С-77","action":"patch","stage":"КП"}),
        json!({"id":"Б24-С-77","action":"patch","proof":"ok"}),
        json!({"id":"Б24-С-77","action":"patch","due":"2026-04-06T09:10"}),
        json!({"id":"Б24-С-77","action":"patch","stage":"Переговоры"}),
        json!({"id":"legacy","type":"Исполнение","emp":"peer","amount":98765,"source":"not imported","client":"Raw"}),
    ] {
        cases.push(post(OBJECT, body));
    }
    for body in [
        json!({}),
        json!({"id":"A2"}),
        json!({"id":"A2","obj_id":"new","dept":"bad"}),
        json!({"id":"A2","obj_id":"new","kind":"bad"}),
        json!({"id":"A2","obj_id":"new","status":"bad"}),
        json!({"id":"A2","obj_id":"new","needs_id":true}),
        json!({"id":"A2","obj_id":"new","due":"2026-02-30"}),
        json!({"id":"A2","obj_id":"new","what":" Check ","executor":" P ","kind":"Подача","dept":"Продажи","status":"Открыто","needs_id":"Да","due":"2026-04-04T14:00"}),
        json!({"id":"A1","obj_id":"Б24-С-77","kind":"Контакт","status":"Ожидание","dept":"Снабжение","due":"2026-04-03 14:50"}),
        json!({"id":"A3","obj_id":"unknown","what":"Unlinked","status":"Открыто"}),
    ] {
        cases.push(post(ACTION, body));
    }
    for role in 0..=3 {
        for (emp, channel) in [
            ("Все", "Все"),
            ("seller", "Прямые"),
            ("peer", "Тендеры"),
            ("absent", "bad"),
        ] {
            cases.push(panel(role, emp, channel));
        }
    }
    cases.extend([
        post(OBJECT, json!({"action":"delete","id":"new"})),
        panel(0, "Все", "Все"),
        post(ACTION, json!({"action":"delete","id":"A2"})),
        post(ACTION, json!({"action":"delete","id":"missing"})),
        post(
            OBJECT,
            json!({"action":"patch","id":"new","client":"Attempt"}),
        ),
        panel(0, "Все", "Все"),
    ]);
    parity(&cases);
}

use super::respond;
use crate::View;
use rusqlite::{types::ValueRef, Connection};
use serde_json::{json, Value};
use std::io::Write;
use std::process::{Command, Stdio};

const SCHEMA: &str = include_str!("fixture.sql");
const SAMPLE: &str = include_str!("sample.sql");
const NOW: &str = "2026-04-04T12:15:40";

fn database(extra: &str) -> Connection {
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(SCHEMA).unwrap();
    db.execute_batch(extra).unwrap();
    db
}

fn read(q: Value) -> Value {
    json!({"me":{"login":"boss","role":"manager"},"method":"GET","q":q})
}
fn save(body: Value) -> Value {
    json!({"me":{"login":"boss","role":"manager"},"method":"POST","body":body})
}
fn with_role(mut request: Value, dept: &str) -> Value {
    request["me"] = json!({"login":"worker","role":"employee","department":dept});
    request
}
fn response(db: &Connection, case: &Value) -> Option<(u16, Value)> {
    let q = if case["q"].is_null() {
        Default::default()
    } else {
        serde_json::from_value(case["q"].clone()).unwrap()
    };
    let view = View {
        db,
        cfg: &json!({"test_snapshot":1,"captured_at":NOW}),
        rules: &Value::Null,
        me: &case["me"],
        q: &q,
        body: &case["body"],
        now: NOW.parse().unwrap(),
        method: case["method"].as_str().unwrap(),
        path: "/api/money",
    };
    respond(&view).map(|result| result.unwrap())
}
fn fetch(db: &Connection) -> Value {
    let (status, result) = response(db, &read(json!({}))).expect("native GET");
    assert_eq!(status, 200, "{result}");
    result
}

#[test]
fn settlement_calendar_separates_actuals_debt_and_unapproved_lines() {
    let db = database(SAMPLE);
    let out = fetch(&db);
    assert_eq!(out["tiles"]["start"], 900.3);
    assert_eq!(out["tiles"]["in"], 23.55);
    assert_eq!(out["tiles"]["out"], 17.14);
    assert_eq!(out["tiles"]["plan_out"], 1812.32);
    assert_eq!(out["tiles"]["shortfall"], 688.82);
    assert_eq!(out["tiles"]["low_date"], "2026-04-01");
    assert_eq!(out["owe_total"], 2120.15);
    assert_eq!(out["owe_late"], 2050.10);
    assert_eq!(out["owe"].as_array().unwrap().len(), 2);
    assert_eq!(out["owe"][0]["promised"], true);
    assert_eq!(out["calendar"][0]["in"], 0);
    assert_eq!(out["calendar"][1]["in"], 1000.51);
    assert_eq!(out["calendar"][2]["in"], 100.05);
    assert_eq!(out["pay_other_total"], 305.0);
    assert_eq!(out["pay_beyond"], 320.8);
    assert_eq!(
        out["foreign"][0],
        json!({"currency":"USD","cash":357.0,"in":210.7,"out":180.0})
    );
    assert_eq!(out["refreshing"], false);
    assert_eq!(out["sync"]["last_move"], "2026-03-30");
}

#[test]
fn visibility_changes_do_not_grant_permission_to_write() {
    let db = database(SAMPLE);
    let get = read(json!({}));
    let post = save(json!({"action":"delete","id":1}));
    assert_eq!(response(&db, &with_role(get.clone(), "ОП")).unwrap().0, 200);
    assert_eq!(
        response(&db, &with_role(post.clone(), "ОП")).unwrap().0,
        403
    );
    assert_eq!(response(&db, &with_role(get, "ОС")).unwrap().0, 403);
    assert_eq!(
        response(&db, &with_role(post.clone(), "ОС")).unwrap().0,
        403
    );
    assert!(response(&db, &save(json!({"action":"refresh"}))).is_none());
    db.execute("UPDATE ttk_rust_snapshot SET captured_at='different'", [])
        .unwrap();
    assert_eq!(response(&db, &post).unwrap().0, 403);
    assert_eq!(
        db.query_row("SELECT COUNT(*) FROM money_items", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        2
    );
}

#[test]
fn manual_payment_dates_and_promises_are_reversible_without_editing_source_rows() {
    let db = database(SAMPLE);
    for body in [
        json!({"action":"override","id":"req","plan":"2026-04-03"}),
        json!({"action":"expect","id":"pre","expected":"2026-04-04"}),
        json!({"action":"item","kind":"in","party":" Test ","amount":"1 000,53","plan":"2026-04-02"}),
    ] {
        assert_eq!(response(&db, &save(body)), Some((200, json!({"ok":true}))));
    }
    let report = fetch(&db);
    assert_eq!(report["calendar"][0]["out"], 0);
    assert_eq!(report["calendar"][2]["out"], 1812.32);
    assert_eq!(report["calendar"][1]["in"], 1000.53);
    assert_eq!(report["calendar"][3]["in"], 1000.51);
    assert_eq!(
        db.query_row("SELECT plan FROM money_plan WHERE id='req'", [], |r| r
            .get::<_, String>(
            0
        ))
        .unwrap(),
        "2026-04-01"
    );
    assert_eq!(
        db.query_row("SELECT updated_by FROM money_items WHERE id=3", [], |r| {
            r.get::<_, String>(0)
        })
        .unwrap(),
        "boss"
    );
    for body in [
        json!({"action":"delete","id":3}),
        json!({"action":"override","id":"req"}),
        json!({"action":"expect","id":"pre"}),
    ] {
        assert_eq!(response(&db, &save(body)), Some((200, json!({"ok":true}))));
    }
    assert_eq!(fetch(&db), fetch(&database(SAMPLE)));
}

fn state(db: &Connection) -> Value {
    let mut result = json!({});
    for table in [
        "money_items",
        "money_settings",
        "money_expect",
        "money_override",
    ] {
        let mut stmt = db
            .prepare(&format!("SELECT * FROM {table} ORDER BY rowid"))
            .unwrap();
        let keys: Vec<String> = stmt.column_names().into_iter().map(str::to_owned).collect();
        let mut values = Vec::new();
        let mut cursor = stmt.query([]).unwrap();
        while let Some(row) = cursor.next().unwrap() {
            let mut item = json!({});
            for (i, key) in keys.iter().enumerate() {
                item[key] = match row.get_ref(i).unwrap() {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(value) => json!(value),
                    ValueRef::Real(value) => json!(value),
                    ValueRef::Text(s) => json!(std::str::from_utf8(s).unwrap()),
                    _ => panic!("unexpected blob"),
                };
            }
            values.push(item);
        }
        result[table] = Value::Array(values);
    }
    result
}

fn check(got: &Value, want: &Value, path: &str) {
    match (got, want) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                check(x, y, &format!("{path}[{i}]"))
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            for (k, y) in b {
                check(
                    a.get(k).unwrap_or_else(|| panic!("missing {path}.{k}")),
                    y,
                    &format!("{path}.{k}"),
                )
            }
            assert_eq!(a.len(), b.len(), "{path} keys");
        }
        _ => assert_eq!(got, want, "{path}"),
    }
}

fn parity(extra: &str, cases: Vec<Value>) {
    let mut child = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .args(["-B", "-X", "utf8", "tests/rust_money_oracle.py"])
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("Python test runtime");
    let input = json!({"now":NOW,"sql":format!("{SCHEMA}{extra}"),"cases":cases});
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(input.to_string().as_bytes()).unwrap();
    drop(stdin);
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success());
    let expected: Value = serde_json::from_slice(&output.stdout).unwrap();
    let db = database(extra);
    let answers = expected["replies"].as_array().unwrap();
    assert_eq!(answers.len(), cases.len());
    for (case, answer) in cases.iter().zip(answers) {
        let got = response(&db, case).unwrap_or_else(|| panic!("native route {case}"));
        check(&json!(got), answer, &case.to_string());
        assert!(db.is_autocommit());
    }
    check(&state(&db), &expected["state"], "audited SQL state");
}
#[test]
#[ignore = "uses the Python handler on an isolated in-memory test database"]
fn python_calendar_period_access_and_precision() {
    let mut cases = Vec::new();
    for q in [
        json!({}),
        json!({"date_from":"2026-04-02","date_to":"2026-04-02"}),
        json!({"date_from":"2026-04-09","date_to":"2026-04-01"}),
        json!({"date_from":"2026-02-29"}),
        json!({"date_from":"20260403"}),
        json!({"date_from":"2025-01-01","date_to":"2026-01-02"}),
        json!({"date_from":"2025-01-01","date_to":"2026-01-03"}),
        json!({"month":"bad"}),
        json!({"date_from":"2026-03-31","date_to":"2026-04-13"}),
    ] {
        cases.push(read(q));
    }
    for dept in ["ОП", "ОС"] {
        cases.push(with_role(read(json!({})), dept));
        cases.push(with_role(save(json!({"action":"delete","id":1})), dept));
    }
    parity(SAMPLE, cases);
    parity("", vec![read(json!({}))]);
    parity("INSERT INTO money_cash VALUES ('a','руб.',0.125,'2026-03-01'),('b','руб.',0.5,'2026-03-02');
        INSERT INTO money_actual VALUES ('x','in','X','2026-04-04',2.675,'руб.');
        INSERT INTO money_items(kind,party,amount,owed,plan) VALUES('in','Customer',9.995,9.995,'2026-04-04');",
        vec![read(json!({}))]);
}

#[test]
#[ignore = "uses the Python handler on an isolated in-memory test database"]
fn python_payment_edits_and_rejected_batches() {
    let mut cases = Vec::new();
    for body in [
        json!({"action":"settings","adjust":"200,03","asof":"2026-04-03"}),
        json!({"action":"settings","adjust":"bad","asof":"2026-04-10"}),
        json!({"action":"settings","asof":"2026-04-31"}),
        json!({"action":"settings"}),
        json!({"action":"item","kind":"in","party":"  Buyer  ","basis":" Manual ","amount":"1 000,04","owed":"500,31","type":"Аванс","plan":"2026-04-04"}),
        json!({"action":"item","kind":"out","party":"Vendor","amount":"25,85","type":"Пошлина"}),
        json!({"action":"item","kind":"out","party":"Vendor","amount":"25,85","approval":"Не согласовано","priority":"Обязательный"}),
        json!({"action":"item","id":"4","kind":"out","party":"Vendor","amount":7.44,"approval":"Согласовано","plan":"2026-04-04T13:00:00"}),
        json!({"action":"item","id":3,"kind":"in","party":" Buyer ","amount":"40,55","contract":"2026-04-02","owed":"50","plan":"2026-04-05"}),
        json!({"action":"item","kind":"out","party":"  "}),
        json!({"action":"item","kind":"in","party":"Company","amount":""}),
        json!({"action":"item","kind":"out","party":"Vendor","amount":"10","priority":"bad"}),
        json!({"action":"item","kind":"out","party":"Vendor","amount":"10","approval":"bad"}),
        json!({"action":"item","kind":"bad"}),
        json!({"action":"item","kind":"in","party":"Company","amount":"ten"}),
        json!({"action":"override","id":"req","plan":"2026-04-05","approval":"Согласовано"}),
        json!({"action":"override","id":"req","approval":"unknown"}),
        json!({"action":"override","id":"req"}),
        json!({"action":"expect","id":"visible-0","expected":"2026-04-02"}),
        json!({"action":"expect","id":"pre","expected":"2026-04-04"}),
        json!({"action":"expect","id":"pre","expected":""}),
        json!({"action":"expect","id":"visible-0","expected":"bad"}),
        json!({"action":"delete","id":"bad"}),
        json!({"action":"delete","id":4}),
        json!({"action":"unknown"}),
    ] {
        cases.push(save(body));
        cases.push(read(json!({})));
    }
    parity(SAMPLE, cases);
}

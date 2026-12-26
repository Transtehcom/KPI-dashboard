//! Differential test on synthetic data. Python serves as a reference only in
//! this test, writing a complete trace to a pipe. Neither side starts an HTTP server.
use chrono::NaiveDateTime;
use rusqlite::Connection;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};
use ttk_dashboard::{
    access::{self, Access},
    View,
};

type Labels = HashMap<String, String>;

fn clock() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64
}

fn trace() -> Value {
    let python = if cfg!(windows) { "python" } else { "python3" };
    let trace = Command::new(python)
        .args(["-I", "-B", "-X", "utf8", "tests/rust_access_reference.py"])
        .output()
        .expect("Python 3 is required for the differential test");
    assert!(
        trace.status.success(),
        "{}",
        String::from_utf8_lossy(&trace.stderr)
    );
    serde_json::from_slice(&trace.stdout).unwrap()
}

fn state(db: &Connection, tokens: &Labels) -> Value {
    let mut sessions = Map::new();
    let mut stmt = db
        .prepare("SELECT token,login,expires FROM sessions")
        .unwrap();
    let mut rows = stmt.query([]).unwrap();
    while let Some(row) = rows.next().unwrap() {
        let token: String = row.get(0).unwrap();
        let label = tokens
            .iter()
            .find(|(_, value)| **value == token)
            .map(|(key, _)| key.clone())
            .unwrap_or(token);
        let info = json!([
            row.get::<_, String>(1).unwrap(),
            row.get::<_, String>(2).unwrap()
        ]);
        assert!(sessions.insert(label, info).is_none());
    }
    let mut stmt = db
        .prepare("SELECT login,last_login,last_seen FROM employee_presence ORDER BY login")
        .unwrap();
    let activity:Vec<_>=stmt.query_map([],|r|Ok(json!({
        "login":r.get::<_,String>(0)?,"last_login":r.get::<_,Option<i64>>(1)?,"last_seen":r.get::<_,i64>(2)?
    }))).unwrap().collect::<rusqlite::Result<_>>().unwrap();
    json!({"sessions":sessions,"activity":activity})
}

fn canonicalize(v: &mut Value, ids: &mut Labels, first: i64, last: i64) {
    match v {
        Value::Array(values) => {
            for item in values {
                canonicalize(item, ids, first, last);
            }
        }
        Value::Object(object) => {
            // Require a stable one-to-one mapping between directory and heartbeat IDs.
            if object.contains_key("online") && object.contains_key("last_login") {
                let id = object["id"].as_str().unwrap();
                assert_eq!(id.len(), 16);
                let next = ids.len();
                let label = ids
                    .entry(id.to_owned())
                    .or_insert_with(|| format!("ref-{next}"))
                    .clone();
                object["id"] = Value::from(label);
            }
            if let Some(Value::Object(map)) = object.get_mut("presence") {
                if !map.contains_key("id") {
                    let before = std::mem::take(map);
                    for (id, record) in before {
                        assert_eq!(record["id"], id);
                        let label = ids.get(&id).expect("heartbeat must reuse staff ID");
                        assert!(map.insert(label.clone(), record).is_none());
                    }
                }
            }
            for (key, value) in object.iter_mut() {
                if matches!(key.as_str(), "last_seen" | "last_login")
                    && value.as_i64().is_some_and(|s| (first..=last).contains(&s))
                {
                    *value = json!("current");
                } else {
                    canonicalize(value, ids, first, last);
                }
            }
        }
        _ => {}
    }
}

fn compare(expected: &Value, actual: &Value, path: &str) {
    match (expected, actual) {
        (Value::Object(a), Value::Object(b)) => {
            assert_eq!(a.len(), b.len(), "{path}: field count");
            if path.ends_with(".positions") || path.ends_with(".section_labels") {
                assert!(a.keys().eq(b.keys()), "{path}: field order");
            }
            for (key, value) in a {
                let child = format!("{path}.{key}");
                compare(
                    value,
                    b.get(key).unwrap_or_else(|| panic!("{child}: missing")),
                    &child,
                );
            }
        }
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "{path}: array length");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                compare(x, y, &format!("{path}[{i}]"));
            }
        }
        _ => assert!(expected == actual, "{path}: value mismatch"),
    }
}

#[test]
fn http_and_sql_effects_match_python_on_synthetic_staff() {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let reference = trace();
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(reference["sql"].as_str().unwrap())
        .unwrap();
    let mut active_cfg = reference["cfg"].clone();
    let rules = &reference["rules"];
    let now: NaiveDateTime = reference["now"].as_str().unwrap().parse().unwrap();
    let stamp = reference["stamp"].as_i64().unwrap();
    let mut access = Access::default();
    let mut tokens = Labels::new();
    let mut source_ids = Labels::new();
    let mut target_ids = Labels::new();
    let mut count = 0;
    let start = clock();
    for step in reference["steps"].as_array().unwrap() {
        if let Some(sql) = step["sql"].as_str() {
            db.execute_batch(sql).unwrap();
            active_cfg = step["cfg"].clone();
            continue;
        }
        let cfg = &active_cfg;
        count += 1;
        let method = step["method"].as_str().unwrap();
        let path = step["path"].as_str().unwrap();
        let label = step["token"].as_str().unwrap();
        let token = tokens.get(label).map(String::as_str).unwrap_or(label);
        let body = &step["body"];
        let q = serde_json::from_value(step["query"].clone()).unwrap();
        let context = format!("step {count} {method} {path}");
        let (status, result) = match path {
            "/api/login" => {
                let (status, data, issued) =
                    access.login(&db, cfg, body, "127.0.0.1", now).unwrap();
                assert_eq!(
                    issued.is_some(),
                    step["issued"].is_string(),
                    "{context}: token issued"
                );
                if let Some(key) = issued {
                    assert_eq!(key.len(), 43);
                    assert!(tokens.values().all(|previous| *previous != key));
                    tokens.insert(step["issued"].as_str().unwrap().to_owned(), key);
                }
                (status, data)
            }
            "/api/logout" => access.logout(&db, token).unwrap(),
            _ => match access::session_user(&db, cfg, token, now).unwrap() {
                None => (401, json!({"error":"Требуется вход"})),
                Some(me) => {
                    let view = View {
                        db: &db,
                        cfg,
                        rules,
                        me: &me,
                        q: &q,
                        body,
                        now,
                        method,
                        path,
                    };
                    access::authorize(&view).unwrap_or_else(|| {
                        access
                            .respond(&view, token)
                            .unwrap_or_else(|| panic!("{context}: expected native response"))
                            .unwrap()
                    })
                }
            },
        };
        assert_eq!(step["status"], status, "{context}: status");
        if let Some(expected) = step.get("staff_state") {
            assert!(db.is_autocommit(), "{context}: open transaction");
            let refreshed = access::refresh_roster(&db, cfg).unwrap();
            let mut bindings = Map::new();
            let mut credentials = db
                .prepare("SELECT login,length(pwd_hash),length(salt) FROM users")
                .unwrap();
            let mut users = credentials.query([]).unwrap();
            while let Some(row) = users.next().unwrap() {
                bindings.insert(
                    row.get(0).unwrap(),
                    json!([row.get::<_, i64>(1).unwrap(), row.get::<_, i64>(2).unwrap()]),
                );
            }
            let strings = |sql: &str| {
                db.prepare(sql)
                    .unwrap()
                    .query_map([], |r| r.get::<_, String>(0))
                    .unwrap()
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .unwrap()
            };
            let mut departments = Map::new();
            let mut query = db
                .prepare("SELECT department,sections FROM department_section_access")
                .unwrap();
            let mut rows = query.query([]).unwrap();
            while let Some(row) = rows.next().unwrap() {
                departments.insert(
                    row.get(0).unwrap(),
                    serde_json::from_str(&row.get::<_, String>(1).unwrap()).unwrap(),
                );
            }
            let actual = json!({"employees":refreshed["employees"],"revision":refreshed["staff_rev"],
                "bindings":bindings,"departments":departments,"retired":strings("SELECT login FROM retired_logins ORDER BY login"),
                "helpers":strings("SELECT login FROM help_recipient")});
            compare(expected, &actual, &format!("{context} staff SQL"));
            active_cfg = refreshed;
        }
        let mut expected = json!({"response":step["result"],"db":step["state"]});
        let mut actual = json!({"response":result,"db":state(&db,&tokens)});
        canonicalize(&mut expected, &mut source_ids, stamp, stamp);
        canonicalize(&mut actual, &mut target_ids, start, clock());
        compare(&expected, &actual, &context);
    }
    assert!(count >= 130 && !target_ids.is_empty());
    assert_eq!(source_ids.len(), target_ids.len());
    eprintln!("{count} HTTP responses and SQLite states matched");
}

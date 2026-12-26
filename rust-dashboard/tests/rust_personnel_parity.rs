use chrono::NaiveDateTime;
use rusqlite::Connection;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::process::Command;
use std::sync::LazyLock;
use ttk_dashboard::{personnel, View};

static TRACE: LazyLock<Value> = LazyLock::new(|| {
    let python = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python)
        .args([
            "-I",
            "-B",
            "-X",
            "utf8",
            "tests/rust_personnel_reference.py",
        ])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    serde_json::from_slice(&output.stdout).unwrap()
});

fn stored(db: &Connection) -> Value {
    db.prepare("SELECT id,title,created,row_count,payload,base_id,is_previous FROM personnel_reports ORDER BY id")
        .unwrap().query_map([],|r|{
            let payload:Value=serde_json::from_str(&r.get::<_,String>(4)?).unwrap();
            Ok(json!({"id":r.get::<_,i64>(0)?,"title":r.get::<_,String>(1)?,"created":r.get::<_,String>(2)?,
                "row_count":r.get::<_,i64>(3)?,"payload":payload,"base_id":r.get::<_,Option<i64>>(5)?,
                "is_previous":r.get::<_,i64>(6)?}))
        }).unwrap().collect::<rusqlite::Result<_>>().unwrap()
}

fn run(name: &str) {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let suite = &TRACE[name];
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(suite["sql"].as_str().unwrap()).unwrap();
    let mut cfg = &suite["cfg"];
    let now: NaiveDateTime = suite["now"].as_str().unwrap().parse().unwrap();
    let mut count = 0;
    for step in suite["steps"].as_array().unwrap() {
        if let Some(sql) = step["sql"].as_str() {
            db.execute_batch(sql).unwrap();
            cfg = &step["cfg"];
            continue;
        }
        count += 1;
        let me = cfg["employees"]
            .as_array()
            .unwrap()
            .iter()
            .find(|e| e["login"] == step["who"])
            .unwrap();
        let q: HashMap<String, String> = serde_json::from_value(step["query"].clone()).unwrap();
        let view = View {
            db: &db,
            cfg,
            me,
            rules: &suite["rules"],
            now,
            q: &q,
            body: &step["body"],
            path: step["path"].as_str().unwrap(),
            method: step["method"].as_str().unwrap(),
        };
        let (code, data) = personnel::respond(&view).expect("native route").unwrap();
        assert_eq!(step["status"], code, "{name} #{count} status");
        let expected = step["response"].as_object().unwrap();
        let actual = data.as_object().unwrap();
        assert_eq!(expected.len(), actual.len(), "{name} #{count} field count");
        for (key, value) in expected {
            assert_eq!(
                Some(value),
                actual.get(key),
                "{name} #{count} response.{key}"
            );
        }
        if let Some(expected) = step.get("stored") {
            assert_eq!(*expected, stored(&db), "{name} #{count} persisted data");
        }
        if let Some(expected) = step.get("facts") {
            let facts = personnel::hr_facts(&view).unwrap();
            assert!(*expected == facts, "{name} #{count} internal task facts");
        }
        if let Some(edits) = step.get("edits") {
            let employee = &cfg["employees"][1];
            let controls = personnel::hr_controls(
                &View {
                    me: &cfg["employees"][0],
                    ..view
                },
                employee,
                "2026-12",
            )
            .expect("HR controls");
            let calculation =
                personnel::hr_for_calculation(&view, employee, "2026-12").expect("HR calculation");
            for (panel, expected) in step["calculation"].as_object().unwrap() {
                assert_eq!(
                    &calculation[panel], expected,
                    "{name} #{count}: calculation {panel}"
                );
            }
            for (panel, expected) in step["controls"].as_object().unwrap() {
                assert_eq!(&controls[panel], expected, "{name} #{count}: {panel}");
            }
            assert!(personnel::hr_controls(
                &View {
                    me: &cfg["employees"][4],
                    ..view
                },
                employee,
                "2026-12"
            )
            .is_none());
            for table in ["hr_hire_links", "hr_adaptations", "hr_task_approvals"] {
                let mut statement = db
                    .prepare(&format!("SELECT * FROM {table} ORDER BY rowid"))
                    .unwrap();
                let keys = statement
                    .column_names()
                    .into_iter()
                    .map(str::to_owned)
                    .collect::<Vec<_>>();
                let mut rows = statement.query([]).unwrap();
                let mut actual = Vec::new();
                while let Some(row) = rows.next().unwrap() {
                    let mut record = json!({});
                    for key in &keys {
                        record[key] = match key.as_str() {
                            "uid" => row.get::<_, i64>(key.as_str()).unwrap().into(),
                            "dates" => {
                                serde_json::from_str(&row.get::<_, String>("dates").unwrap())
                                    .unwrap()
                            }
                            _ => row.get::<_, Option<String>>(key.as_str()).unwrap().into(),
                        };
                    }
                    actual.push(record);
                }
                assert_eq!(
                    edits[table],
                    Value::Array(actual),
                    "{name} #{count}: {table}"
                );
            }
        }
        assert!(db.is_autocommit());
    }
    assert!(count >= 15);
    eprintln!("{count} matched {name} responses");
}

#[test]
fn manual_upload_validation_conflicts_and_sql_match_python() {
    run("listing");
}
#[test]
fn vacancy_calendar_scopes_and_comparisons_match_python() {
    run("calendar");
}
#[test]
fn hr_summary_and_delegated_task_history_match_python() {
    run("trial");
}
#[test]
fn hr_card_edits_and_rejected_batches_match_python() {
    run("edits");
}

#[test]
fn hr_control_projection_matches_python_for_owner_and_manager_only() {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let suite = &TRACE["edits"];
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(suite["sql"].as_str().unwrap()).unwrap();
    let cfg = &suite["cfg"];
    let q = HashMap::new();
    let view = View {
        db: &db,
        cfg,
        me: &cfg["employees"][0],
        rules: &suite["rules"],
        now: suite["now"].as_str().unwrap().parse().unwrap(),
        q: &q,
        body: &Value::Null,
        path: "/api/employee",
        method: "GET",
    };
    let hr = &cfg["employees"][1];
    let expected = &suite["steps"][0]["controls"];
    assert_eq!(
        personnel::hr_for_calculation(&view, hr, "2026-12").as_ref(),
        Some(&suite["steps"][0]["calculation"])
    );
    assert_eq!(
        personnel::hr_controls(&view, hr, "2026-12").as_ref(),
        Some(expected)
    );
    assert_eq!(
        personnel::hr_controls(&View { me: hr, ..view }, hr, "2026-12").as_ref(),
        Some(expected)
    );
    assert!(personnel::hr_controls(
        &View {
            me: &cfg["employees"][4],
            ..view
        },
        hr,
        "2026-12"
    )
    .is_none());
    let mut teammate = cfg["employees"][3].clone();
    teammate["view_dept_kpi"] = true.into();
    teammate["view_personnel"] = true.into();
    assert!(personnel::hr_controls(
        &View {
            me: &teammate,
            ..view
        },
        hr,
        "2026-12"
    )
    .is_none());
    db.execute(
        "UPDATE department_section_access SET sections='[]' WHERE department='ОК'",
        [],
    )
    .unwrap();
    assert!(personnel::hr_controls(&View { me: hr, ..view }, hr, "2026-12").is_none());
    assert_eq!(
        personnel::hr_controls(&view, hr, "2026-12").as_ref(),
        Some(expected)
    );
}
#[test]
fn protected_personnel_script_matches_python_byte_for_byte() {
    let bytes = personnel::app_script().unwrap();
    assert_eq!(
        TRACE["script_digest"],
        format!("{:x}", Sha256::digest(bytes))
    );
}

#[test]
fn revoked_grants_block_a_stale_upload_before_validation_or_writes() {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let suite = &TRACE["listing"];
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(suite["sql"].as_str().unwrap()).unwrap();
    let cfg = &suite["cfg"];
    let me = &cfg["employees"][1];
    let now = suite["now"].as_str().unwrap().parse().unwrap();
    assert_eq!(me["view_personnel"], true);
    db.execute(
        "UPDATE employees SET view_personnel=0 WHERE login='editor'",
        [],
    )
    .unwrap();
    for body in [
        json!({"title":"Тест","revision":0,"slot":"current","rows":[{"name":"Тест","views":4}]}),
        json!({}),
    ] {
        let view = View {
            db: &db,
            cfg,
            me,
            rules: &Value::Null,
            now,
            q: &HashMap::new(),
            body: &body,
            path: "/api/personnel",
            method: "POST",
        };
        assert_eq!(personnel::respond(&view).unwrap().unwrap().0, 403);
        assert_eq!(stored(&db), json!([]));
        assert!(db.is_autocommit());
    }
}

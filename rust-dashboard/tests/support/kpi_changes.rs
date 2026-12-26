//! Exercise the real binary router and the Python API on separate in-memory
//! databases. No listener, user's config, active sessions or external calls.
use rusqlite::{types::ValueRef, Connection};
use serde_json::{json, Value};
use std::process::Command;
use ttk_dashboard::{access, View};

const TOKEN: &str = "temporary-test";

fn same(a: &Value, b: &Value) -> bool {
    a == b
        || match (a, b) {
            (Value::Object(a), Value::Object(b)) => {
                a.len() == b.len() && a.iter().all(|(k, x)| b.get(k).is_some_and(|y| same(x, y)))
            }
            (Value::Array(a), Value::Array(b)) => {
                a.len() == b.len() && a.iter().zip(b).all(|(x, y)| same(x, y))
            }
            (Value::Number(a), Value::Number(b)) => a.as_f64() == b.as_f64(),
            _ => false,
        }
}

fn table(db: &Connection, name: &str, columns: &str) -> Value {
    let mut statement = db
        .prepare(&format!("SELECT {columns} FROM {name} ORDER BY 1,2,3"))
        .unwrap();
    let n = statement.column_count();
    let rows = statement
        .query_map([], |row| {
            let mut cells = Vec::with_capacity(n);
            for i in 0..n {
                cells.push(match row.get_ref(i)? {
                    ValueRef::Null => Value::Null,
                    ValueRef::Integer(number) => json!(number),
                    ValueRef::Real(number) => json!(number),
                    ValueRef::Text(s) => json!(std::str::from_utf8(s).unwrap()),
                    ValueRef::Blob(_) => panic!("unexpected blob in fixture"),
                });
            }
            Ok(Value::Array(cells))
        })
        .unwrap()
        .collect::<rusqlite::Result<_>>()
        .unwrap();
    Value::Array(rows)
}

#[test]
fn review_undo_reentry_matches_125_reference_steps() {
    let root = env!("CARGO_MANIFEST_DIR");
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(root)
        .args(["-B", "-X", "utf8", "tests/rust_kpi_changes_reference.py"])
        .output()
        .expect("Python test runtime");
    assert!(
        output.status.success(),
        "synthetic reference handler failed"
    );
    let data: Value = serde_json::from_slice(&output.stdout).expect("reference JSON");
    drop(output);
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(data["sql"].as_str().unwrap()).unwrap();
    let now = "2026-12-16T12:15:00".parse().unwrap();
    let cfg = &data["cfg"];
    let me = access::session_user(&db, cfg, TOKEN, now)
        .unwrap()
        .expect("fixture manager");
    let cases = data["cases"].as_array().unwrap();
    assert_eq!(cases.len(), 125);
    let mut invalid_score_checked = false;
    for (index, case) in cases.iter().enumerate() {
        let q = serde_json::from_value(case["q"].clone()).unwrap();
        let mut body = case["body"].clone();
        if body["revision"] == "current" {
            // Generated revision timestamps differ. Replay the actual current
            // revision on this connection, and keep stale requests unchanged.
            let field = |key: &str| body[key].as_str().unwrap();
            let revision = db
                .query_row(
                    "SELECT updated FROM kpi_exclusions
                WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?",
                    [
                        field("emp"),
                        field("month"),
                        field("code"),
                        field("kind"),
                        field("ref"),
                    ],
                    |r| r.get::<_, String>(0),
                )
                .unwrap();
            body["revision"] = json!(revision);
        }
        let v = View {
            db: &db,
            cfg,
            me: &me,
            rules: &data["rules"],
            q: &q,
            now,
            body: &body,
            path: case["path"].as_str().unwrap(),
            method: case["method"].as_str().unwrap(),
        };
        let (status, mut result) = crate::reports::respond(&v, TOKEN)
            .unwrap_or_else(|| panic!("unexpected delegation at step {index}, {}", v.path))
            .unwrap_or_else(|_| panic!("native error at step {index}, {}", v.path));
        assert!(db.is_autocommit(), "transaction left open at step {index}");
        if v.path == "/api/kpi-deleted" && status == 200 {
            for row in result["records"].as_array_mut().unwrap() {
                let record = row.as_object_mut().unwrap();
                assert!(record.remove("revision").is_some_and(|v| v.is_string()));
                assert!(record.remove("removed_at").is_some_and(|v| v.is_string()));
            }
        }
        let expected = &case["expected"];
        assert_eq!(
            u64::from(status),
            expected[0].as_u64().unwrap(),
            "HTTP status at step {index}"
        );
        if v.path == "/api/month-score" && body["score"] == "invalid" {
            // The public Rust response deliberately avoids echoing invalid input.
            assert_eq!(status, 400);
            assert_eq!(
                expected[1],
                json!({"error":"could not convert string to float: 'invalid'"})
            );
            assert_eq!(result, json!({"error":"Оценка должна быть от 0 до 100"}));
            invalid_score_checked = true;
        } else {
            assert!(
                same(&result, &expected[1]),
                "response mismatch at step {index}, {}",
                v.path
            );
        }
        for (name, columns) in [
            ("kpi_exclusions", "emp,month,kind,ref,label"),
            ("kpi_decisions", "emp,month,kind,ref,approved"),
            ("monthly_scores", "emp,month,criterion,score,comment"),
            ("manual_fields", "tbl,ref,field,value"),
            ("lead_approvals", "emp,month,ref,approved"),
            ("manual_scores", "emp,week,criterion,score"),
        ] {
            assert!(
                same(&table(&db, name, columns), &case["tables"][name]),
                "{name} mismatch at step {index}"
            );
        }
    }
    assert!(invalid_score_checked);
}

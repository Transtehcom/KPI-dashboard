//! Differential tests. Keep responses in the child process pipe and only
//! report structural paths, never names, document labels or source URLs.
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::{path::Path, process::Command, time::Instant};
use ttk_dashboard::{employee, View};

fn compare(actual: &Value, reference: &Value, at: &str) {
    match (actual, reference) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "row count at {at}");
            for (index, (x, y)) in a.iter().zip(b).enumerate() {
                if x != y {
                    compare(x, y, &format!("{at}[{index}]"));
                }
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            for (index, (key, y)) in b.iter().enumerate() {
                let key_name = if key.bytes().all(|c| c.is_ascii_lowercase() || c == b'_') {
                    key.clone()
                } else {
                    format!("field_{index}")
                };
                let next = format!("{at}.{key_name}");
                let x = a
                    .get(key)
                    .unwrap_or_else(|| panic!("missing field at {next}"));
                if x != y {
                    compare(x, y, &next);
                }
            }
            assert_eq!(a.len(), b.len(), "field count at {at}");
        }
        (Value::Number(a), Value::Number(b)) => {
            assert!(a.as_f64() == b.as_f64(), "different number at {at}")
        }
        _ => assert!(actual == reference, "value mismatch at {at}"),
    }
}

fn verify(scenario: &str, positions: &[&str]) {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(dir)
        .args([
            "-B",
            "-X",
            "utf8",
            "tests/rust_kpi_employee_reference.py",
            scenario,
        ])
        .args(positions)
        .output()
        .expect("Python test runtime");
    assert!(output.status.success(), "employee reference handler failed");
    let payload: Value = serde_json::from_slice(&output.stdout)
        .ok()
        .expect("invalid reference JSON");
    drop(output);
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = if scenario == "snapshot" || scenario == "records" {
        let path = dir
            .parent()
            .unwrap()
            .join("data/private-rust/dashboard.sqlite");
        Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap()
    } else {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(payload["sql"].as_str().unwrap()).unwrap();
        c
    };
    db.pragma_update(None, "query_only", true).unwrap();
    let before = db.total_changes();
    let cfg = &payload["cfg"];
    let stamp = payload["now"].as_str().unwrap().parse().unwrap();
    let cases = payload["cases"].as_array().unwrap();
    let mut elapsed = 0;
    for (index, case) in cases.iter().enumerate() {
        let q = serde_json::from_value(case["q"].clone()).unwrap();
        let me = &cfg["employees"][case["actor"].as_u64().unwrap() as usize];
        let mut view = View {
            db: &db,
            cfg,
            me,
            rules: &payload["rules"],
            body: &Value::Null,
            q: &q,
            now: stamp,
            path: "/api/employee",
            method: "GET",
        };
        let started = Instant::now();
        if scenario.starts_with("records") {
            view.path = "/api/kpi-records";
            let (status, result) = employee::records(&view)
                .unwrap_or_else(|| panic!("missing record response, case {index}"))
                .ok()
                .unwrap();
            elapsed += started.elapsed().as_micros();
            assert_eq!(
                u64::from(status),
                case["status"].as_u64().unwrap(),
                "case {index}"
            );
            compare(&result, &case["expected"], &format!("case {index}"));
            continue;
        }
        let employee = &cfg["employees"][case["target"].as_u64().unwrap() as usize];
        let result = employee::build(
            &view,
            employee,
            case["report"].clone(),
            &case["ctx"],
            case["items"].as_array().unwrap(),
            case["expected"]["trend"].clone(),
        )
        .unwrap_or_else(|| panic!("missing native employee response, case {index}"));
        elapsed += started.elapsed().as_micros();
        compare(&result, &case["expected"], &format!("case {index}"));
        if let Some(removed) = case["removed"].as_array() {
            if me["role"] == "manager" && removed.is_empty() {
                continue;
            }
            let internal = employee::review_card(
                &view,
                employee,
                case["report"].clone(),
                &case["ctx"],
                case["items"].as_array().unwrap(),
            );
            if me["role"] != "manager" {
                assert!(internal.is_none(), "non-manager received hidden rows");
                continue;
            }
            let review = internal.expect("manager review card");
            let mut hidden = 0;
            for item in review["items"].as_array().unwrap() {
                for row in item["review_rows"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|row| row["excluded"] == true)
                {
                    hidden += 1;
                    assert!(
                        removed.iter().any(|entry| entry["code"] == item["code"]
                            && entry["ref"] == row["ref"]
                            && entry["label"] == row["label"]
                            && entry["kind"] == row["kind"]),
                        "unexpected hidden record, case {index}"
                    );
                }
            }
            assert_eq!(hidden, removed.len(), "hidden reviews, case {index}");
        }
    }
    assert_eq!(db.total_changes(), before);
    eprintln!(
        "{scenario}: {} full cards, native details {} microseconds",
        cases.len(),
        elapsed
    );
}

#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_employee_logistics() {
    verify("snapshot", &["logistics"]);
}

#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_employee_tender_lead() {
    verify("snapshot", &["tender_lead"]);
}
#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_employee_tender() {
    verify("snapshot", &["tender"]);
}
#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_employee_pm() {
    verify("snapshot", &["pm"]);
}
#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_employee_supply() {
    verify("snapshot", &["supply"]);
}
#[test]
fn employee_synthetic() {
    verify("demo", &[]);
}

#[test]
fn employee_manual_reviews_and_limited_access() {
    verify("edge", &[]);
}

#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_kpi_records_pm() {
    verify("records", &["pm"]);
}
#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_kpi_records_tender() {
    verify("records", &["tender"]);
}
#[test]
fn kpi_records_synthetic() {
    verify("records-edge", &[]);
}

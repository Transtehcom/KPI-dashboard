//! Compare the entire JSON of each native response with the existing handler.
//! Production-like inputs and reference responses stay in a private pipe.
use chrono::NaiveDateTime;
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::{path::Path, process::Command, time::Instant};
use ttk_dashboard::{metrics, View};

fn compare(actual: &Value, reference: &Value, at: &str) {
    match (actual, reference) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "row count at {at}");
            for (index, (x, y)) in a.iter().zip(b).enumerate() {
                compare(x, y, &format!("{at}[{index}]"));
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            for (index, (key, y)) in b.iter().enumerate() {
                // Dynamic keys can be employee identities. Never print them.
                let next = if at.ends_with(".team")
                    || !key.bytes().all(|c| c.is_ascii_lowercase() || c == b'_')
                {
                    format!("{at}.field_{index}")
                } else {
                    format!("{at}.{key}")
                };
                let x = a
                    .get(key)
                    .unwrap_or_else(|| panic!("missing field at {next}"));
                compare(x, y, &next);
            }
            assert_eq!(a.len(), b.len(), "field count at {at}");
        }
        _ => assert!(actual == reference, "value mismatch at {at}"),
    }
}

fn verify(scenario: &str) {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(dir)
        .args([
            "-B",
            "-X",
            "utf8",
            "tests/rust_metrics_reference.py",
            scenario,
        ])
        .output()
        .expect("Python oracle runtime");
    assert!(output.status.success(), "reference metrics handler failed");
    let payload: Value = serde_json::from_slice(&output.stdout)
        .ok()
        .expect("invalid reference JSON");
    drop(output);
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = if scenario == "demo" {
        let c = Connection::open_in_memory().unwrap();
        c.execute_batch(payload["sql"].as_str().unwrap()).unwrap();
        c
    } else {
        let source = dir
            .parent()
            .unwrap()
            .join("data/private-rust/dashboard.sqlite");
        assert!(source.is_file(), "requires a detached test snapshot");
        Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap()
    };
    db.pragma_update(None, "query_only", true).unwrap();
    let revision = db.total_changes();
    let now = payload["now"]
        .as_str()
        .unwrap()
        .parse::<NaiveDateTime>()
        .unwrap();
    let cfg = &payload["cfg"];
    let mut native_ms = 0;
    let mut reference_ms = 0;
    let cases = payload["cases"].as_array().unwrap();
    for (index, case) in cases.iter().enumerate() {
        let query = serde_json::from_value(case["query"].clone()).unwrap();
        let me = &cfg["employees"][case["actor"].as_u64().unwrap() as usize];
        let v = View {
            db: &db,
            cfg,
            me,
            rules: &Value::Null,
            body: &Value::Null,
            q: &query,
            path: "/api/metrics",
            method: case["method"].as_str().unwrap(),
            now,
        };
        let started = Instant::now();
        let (status, result) = metrics::respond(&v)
            .unwrap_or_else(|| panic!("missing native response, case {index}"))
            .ok()
            .expect("native request failed");
        native_ms += started.elapsed().as_millis();
        reference_ms += case["elapsed"].as_u64().unwrap();
        assert_eq!(
            status as u64,
            case["status"].as_u64().unwrap(),
            "case {index}"
        );
        compare(&result, &case["data"], &format!("case {index}"));
    }
    assert_eq!(db.total_changes(), revision);
    eprintln!(
        "{scenario}: {} responses, Python {reference_ms} ms, Rust {native_ms} ms",
        cases.len()
    );
}

#[test]
fn synthetic_sales_supply_logistics_acl_and_errors() {
    verify("demo");
}

#[test]
#[ignore = "optional comparison on the detached, read-only snapshot"]
fn detached_metrics_manager_and_scope() {
    verify("manager");
    verify("scope");
}

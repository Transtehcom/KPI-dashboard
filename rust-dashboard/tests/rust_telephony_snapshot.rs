//! Opt-in verification on the local, detached snapshot. The source remains
//! read-only. Transcript journal entries are directed to an in-memory table.
use chrono::NaiveDateTime;
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{collections::HashMap, fs, path::Path, process::Command};
use ttk_dashboard::{telephony, View};

fn digest(data: &Value) -> String {
    format!("{:x}", Sha256::digest(serde_json::to_vec(data).unwrap()))
}

#[test]
#[ignore = "requires the detached dashboard snapshot"]
fn call_projections_match_python_without_exposing_private_content() {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let root = Path::new("../data/private-rust");
    let cfg: Value = serde_json::from_slice(&fs::read(root.join("roster.json")).unwrap()).unwrap();
    assert_eq!(cfg["test_snapshot"], 1);
    assert_eq!(cfg["sellbird_drafts_only"], true);
    let db = Connection::open_with_flags(
        root.join("dashboard.sqlite"),
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .unwrap();
    db.execute_batch("PRAGMA query_only=ON; BEGIN;").unwrap();
    let (created, revision): (String, i64) = db
        .query_row(
            "SELECT captured_at,staff_rev FROM ttk_rust_snapshot WHERE id=1",
            [],
            |r| Ok((r.get(0)?, r.get(1)?)),
        )
        .unwrap();
    assert!(created == cfg["captured_at"] && revision == cfg["staff_rev"]);
    let now: NaiveDateTime = created.parse().unwrap();
    let private = Connection::open_in_memory_with_flags(
        OpenFlags::SQLITE_OPEN_CREATE
            | OpenFlags::SQLITE_OPEN_READ_WRITE
            | OpenFlags::SQLITE_OPEN_URI,
    )
    .unwrap();
    private.execute_batch(
        "PRAGMA temp_store=MEMORY;
         CREATE TABLE main.listen_log(ts TEXT, login TEXT, record TEXT, emp TEXT, ip TEXT, result TEXT);
         ATTACH DATABASE 'file:../data/private-rust/dashboard.sqlite?mode=ro' AS detached;"
    ).unwrap();
    assert!(private.is_readonly("detached").unwrap());
    let python = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python)
        .args(["-I", "-B", "-X", "utf8", "tests/rust_telephony_snapshot.py"])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "Python read-only projection failed"
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(reference["revision"], revision);
    let cases = reference["cases"].as_array().unwrap();
    let mut compared = 0;
    let mut transcripts = 0;
    for (number, case) in cases.iter().enumerate() {
        let index = case["index"].as_u64().unwrap() as usize;
        let path = case["path"].as_str().unwrap();
        let mut q: HashMap<String, String> = serde_json::from_value(case["query"].clone()).unwrap();
        let active = if let Some(slot) = case["slot"].as_i64() {
            let id:String=db.query_row(
                "SELECT c.id FROM call_records c JOIN call_transcripts t ON t.id=c.id
                 WHERE t.engine IS NOT NULL AND t.engine<>'' ORDER BY c.dt DESC,c.id LIMIT 1 OFFSET ?",
                [slot],|r|r.get(0)).unwrap();
            q.insert("id".into(), id);
            transcripts += 1;
            &private
        } else {
            &db
        };
        let view = View {
            db: active,
            cfg: &cfg,
            rules: &Value::Null,
            me: &cfg["employees"][index],
            q: &q,
            body: &Value::Null,
            now,
            method: "GET",
            path,
        };
        let (status, mut data) = telephony::respond(&view, "127.0.0.1").unwrap().unwrap();
        if case["denied"] == true {
            assert_eq!(status, 403, "case #{number} scope");
            continue;
        }
        assert_eq!(status, 200, "case #{number} {path}");
        data.sort_all_objects();
        let fields = case["fields"].as_object().unwrap();
        assert_eq!(
            fields.len(),
            data.as_object().unwrap().len(),
            "case #{number} {path}: field count"
        );
        for (field, expected) in fields {
            if field == "calls" {
                let rows = data[field].as_array().unwrap();
                let oracle = case["rows"].as_array().unwrap();
                assert_eq!(rows.len(), oracle.len(), "case #{number} {path}: row count");
                for (idx, (row, hash)) in rows.iter().zip(oracle).enumerate() {
                    if digest(row) != *hash {
                        let actual = digest(row);
                        let alt = oracle.iter().position(|expected| *expected == actual);
                        panic!("case #{number} row #{idx} differs (matching row {alt:?})");
                    }
                }
                compared += rows.len();
            }
            assert!(
                digest(&data[field]) == *expected,
                "case #{number} {path}: {field} differs"
            );
        }
    }
    assert!(compared > 0);
    assert_eq!(db.total_changes(), 0);
    assert_eq!(private.total_changes(), transcripts);
    eprintln!("Matched {} projections, {compared} call rows, {transcripts} transcripts. No file-backed writes.",cases.len());
}

use rusqlite::Connection;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::process::Command;
use ttk_dashboard::{telephony, View};

struct Scratch(std::path::PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_file(self.0.join("demo.mp3"));
        let _ = fs::remove_dir(&self.0);
    }
}

fn ledger(db: &Connection) -> Value {
    db.prepare("SELECT id,ts,login,record,emp,ip,result FROM listen_log ORDER BY id")
        .unwrap()
        .query_map([], |row| {
            let text = |i: usize| row.get::<_, Option<String>>(i);
            Ok(
                json!({"id":row.get::<_,i64>(0)?,"ts":text(1)?,"login":text(2)?,
            "record":text(3)?,"emp":text(4)?,"ip":text(5)?,"result":text(6)?}),
            )
        })
        .unwrap()
        .collect::<rusqlite::Result<_>>()
        .unwrap()
}

#[test]
fn synthetic_audio_replies_calls_and_listen_journal_match_python() {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let temp = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("target")
        .join(format!("telephony-parity-{}", std::process::id()));
    fs::create_dir(&temp).unwrap();
    let _scratch = Scratch(temp.clone());
    let path = temp.join("demo.mp3");
    fs::write(&path, b"0123456789").unwrap();
    let python = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python)
        .args([
            "-I",
            "-B",
            "-X",
            "utf8",
            "tests/rust_telephony_reference.py",
        ])
        .arg(&temp)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(reference["sql"].as_str().unwrap())
        .unwrap();
    let cfg = &reference["cfg"];
    let steps = reference["steps"].as_array().unwrap();
    let now = reference["now"].as_str().unwrap().parse().unwrap();
    for (index, step) in steps.iter().enumerate() {
        let path = step["path"].as_str().unwrap();
        let q: HashMap<String, String> = serde_json::from_value(step["query"].clone()).unwrap();
        let me = cfg["employees"]
            .as_array()
            .unwrap()
            .iter()
            .find(|p| p["login"] == step["who"])
            .unwrap();
        let view = View {
            db: &db,
            cfg,
            me,
            rules: &Value::Null,
            q: &q,
            now,
            body: &step["body"],
            path,
            method: if step["body"].is_null() {
                "GET"
            } else {
                "POST"
            },
        };
        let ip = "127.0.0.1";
        let result = if path == "/api/call-audio" {
            let (status, headers, bytes) = telephony::audio(&view, ip, step["byte_range"].as_str())
                .unwrap()
                .unwrap();
            let headers: HashMap<String, String> = headers.into_iter().collect();
            if headers
                .get("Content-Type")
                .is_some_and(|s| s.starts_with("application/json"))
            {
                json!({"status":status,"data":serde_json::from_slice::<Value>(&bytes).unwrap()})
            } else {
                json!({"status":status,"headers":headers,"bytes":bytes})
            }
        } else {
            let (status, data) = telephony::respond(&view, ip).unwrap().unwrap();
            json!({"status":status,"data":data})
        };
        assert_eq!(step["expected"], result, "step {index}: {path}");
        assert_eq!(step["ledger"], ledger(&db), "step {index}: journal");
        assert!(db.is_autocommit());
    }
    assert!(steps.len() >= 90);
    eprintln!(
        "Matched {} synthetic requests, including playback bytes, headers and journal state.",
        steps.len()
    );
}

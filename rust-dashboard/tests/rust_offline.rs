use rusqlite::Connection;
use serde_json::{json, Value};
use std::{collections::HashMap, process::Command, sync::LazyLock};
use ttk_dashboard::{offline, View};

static TRACE: LazyLock<Value> = LazyLock::new(|| {
    let python = if cfg!(windows) { "python" } else { "python3" };
    let result = Command::new(python)
        .args(["-I", "-B", "-X", "utf8", "tests/rust_offline_reference.py"])
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    serde_json::from_slice(&result.stdout).unwrap()
});

fn database() -> Connection {
    // Safety: sqlite3_initialize has no arguments and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(TRACE["sql"].as_str().unwrap()).unwrap();
    db
}

fn request(
    db: &Connection,
    cfg: &Value,
    index: usize,
    path: &str,
    query: Value,
    body: Value,
) -> (u16, Value) {
    let q = serde_json::from_value(query).unwrap();
    let v = View {
        db,
        cfg,
        me: &cfg["employees"][index],
        rules: &Value::Null,
        q: &q,
        now: "2026-03-07T10:00:00.123000".parse().unwrap(),
        method: if body.is_null() { "GET" } else { "POST" },
        path,
        body: &body,
    };
    offline::respond(&v)
        .expect("native offline response")
        .unwrap()
}

#[test]
fn empty_mail_and_calendar_do_not_claim_live_data() {
    let db = database();
    let mut cfg = TRACE["cfg"].clone();
    let get = |cfg: &Value, index, path, q| request(&db, cfg, index, path, q, Value::Null);
    assert_eq!(
        get(&cfg, 0, "/api/mail", json!({})),
        (200, TRACE["mail"].clone())
    );
    assert_eq!(get(&cfg, 1, "/api/mail", json!({})).0, 403);
    assert_eq!(get(&cfg, 0, "/api/mail", json!({"login":"staff"})).0, 403);
    assert_eq!(get(&cfg, 0, "/api/mail", json!({"thread":"a"})).0, 400);
    let (_, calendar) = get(&cfg, 1, "/api/calendar", json!({}));
    assert_eq!(calendar["date"], "2026-03-07");
    assert!(calendar["unavailable"].is_string());
    assert_eq!(
        get(&cfg, 1, "/api/calendar", json!({"date":"2026-01-02"})).1["date"],
        "2026-01-02"
    );
    db.execute(
        "INSERT INTO workmail_accounts VALUES('staff','test@example.invalid','pilot')",
        [],
    )
    .unwrap();
    assert_eq!(get(&cfg, 0, "/api/mail", json!({})).0, 409);
    cfg["mode"] = "demo".into();
    assert_eq!(get(&cfg, 0, "/api/mail", json!({})).0, 403);
}

fn substitute(value: &mut Value, ids: &HashMap<String, String>) {
    match value {
        Value::String(s) => {
            if let Some(local) = ids.get(s) {
                s.clone_from(local);
            }
        }
        Value::Object(o) => {
            for child in o.values_mut() {
                substitute(child, ids);
            }
        }
        Value::Array(a) => {
            for child in a {
                substitute(child, ids);
            }
        }
        _ => {}
    }
}

#[test]
fn empty_chat_metadata_matches_python_for_every_owner_and_operation() {
    let db = database();
    let cfg = &TRACE["cfg"];
    let mut ids = HashMap::new();
    for step in TRACE["steps"].as_array().unwrap() {
        let index = step["index"].as_u64().unwrap() as usize;
        let op = step["op"].as_str().unwrap();
        let mut query = step["query"].clone();
        let mut body = if matches!(op, "new" | "manage") {
            step["body"].clone()
        } else {
            Value::Null
        };
        substitute(&mut query, &ids);
        substitute(&mut body, &ids);
        let (status, result) = request(&db, cfg, index, &format!("/api/gpt-{op}"), query, body);
        assert_eq!(step["code"], status, "{op}");
        let mut expected = step["data"].clone();
        let key = if op == "chats" {
            "shared_chat_id"
        } else {
            "id"
        };
        if let Some(new_id) = expected[key].as_str().filter(|id| !ids.contains_key(*id)) {
            let actual = result[key].as_str().unwrap();
            assert_eq!(actual.len(), 32);
            assert!(actual.bytes().all(|c| c.is_ascii_hexdigit()));
            assert!(!ids.values().any(|id| id == actual));
            ids.insert(new_id.to_owned(), actual.to_owned());
            let signature: String = db
                .query_row(
                    "SELECT scope FROM gpt_chat_scopes WHERE chat_id=?",
                    [actual],
                    |r| r.get(0),
                )
                .unwrap();
            assert!(signature == step["scope"]);
        }
        substitute(&mut expected, &ids);
        assert_eq!(expected, result);
        assert!(db.is_autocommit());
    }
    assert_eq!(
        db.query_row("SELECT count(*) FROM gpt_messages", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        0
    );
    eprintln!(
        "Matched {} local chat operations",
        TRACE["steps"].as_array().unwrap().len()
    );
}

#[test]
fn identity_changes_and_any_stored_content_fail_closed() {
    let db = database();
    let mut cfg = TRACE["cfg"].clone();
    let list = |cfg: &Value| request(&db, cfg, 1, "/api/gpt-chats", json!({}), Value::Null);
    let first = list(&cfg).1["shared_chat_id"].clone();
    cfg["employees"][1]["position"] = "supply".into();
    assert_eq!(
        request(
            &db,
            &cfg,
            1,
            "/api/gpt-chat",
            json!({"id":first}),
            Value::Null
        )
        .0,
        400
    );
    let next = list(&cfg).1;
    assert_ne!(next["shared_chat_id"], first);
    assert_eq!(next["chats"].as_array().unwrap().len(), 1);
    db.execute(
        "INSERT INTO department_section_access VALUES('ОП','[]')",
        [],
    )
    .unwrap();
    assert_eq!(list(&cfg).0, 403);
    db.execute("DELETE FROM department_section_access", [])
        .unwrap();
    let id = next["shared_chat_id"].as_str().unwrap();
    db.execute(
        "INSERT INTO gpt_messages(chat_id,role,status,content) VALUES(?,'user','done','test-only')",
        [id],
    )
    .unwrap();
    assert_eq!(list(&cfg).0, 409);
    let denied = request(
        &db,
        &cfg,
        1,
        "/api/gpt-manage",
        json!({}),
        json!({"id":id,"action":"delete"}),
    );
    assert_eq!(denied.0, 409);
    assert_eq!(
        db.query_row("SELECT count(*) FROM gpt_messages", [], |r| r
            .get::<_, i64>(0))
            .unwrap(),
        1
    );
}

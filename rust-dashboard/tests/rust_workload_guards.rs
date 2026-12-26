//! Manager rights may be revoked after a request has read its roster.
use rusqlite::Connection;
use serde_json::{json, Value};
use ttk_dashboard::{money, sales_edits, workload, View};

#[test]
fn revoked_manager_cannot_write_against_an_old_staff_revision() {
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(include_str!("../src/workload/fixture.sql"))
        .unwrap();
    db.execute_batch(include_str!("../src/workload/operations_fixture.sql"))
        .unwrap();
    db.execute_batch(
        "CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY,captured_at TEXT,staff_rev INTEGER);
        INSERT INTO ttk_rust_snapshot VALUES (1,'2026-04-04T12:15:40',2);
        CREATE TABLE money_items(id INTEGER PRIMARY KEY);
        INSERT INTO money_items VALUES(1);
        CREATE TABLE sales_objects(id TEXT PRIMARY KEY);
        INSERT INTO sales_objects VALUES('o1');
        CREATE TABLE sales_actions(id TEXT PRIMARY KEY);
        INSERT INTO sales_actions VALUES('a1');",
    )
    .unwrap();
    let cfg = json!({"captured_at":"2026-04-04T12:15:40","test_snapshot":1,"staff_rev":1,"workload":{"author_only":[]},
        "employees":[{"login":"admin","role":"manager","b24_user_id":1,"department":"ОП"}]});
    let before = db.total_changes();
    for (path, body) in [
        (
            "/api/workload-members",
            json!({"members":[{"login":"admin","included":false}]}),
        ),
        (
            "/api/operations/item-scope",
            json!({"request_id":"onec:b:supply:r3","item_id":"a","included":true}),
        ),
        (
            "/api/operations/deadline-approval",
            json!({"request_id":"SO","due":"2026-05-01","reason":"date"}),
        ),
        (
            "/api/operations/price-approval",
            json!({"request_id":"onec:b:supply:r3","item_id":"a","supplier_id":"s1"}),
        ),
        ("/api/sales-object", json!({"action":"delete","id":"o1"})),
        ("/api/sales-action", json!({"action":"delete","id":"a1"})),
        ("/api/money", json!({"action":"delete","id":1})),
    ] {
        let v = View {
            db: &db,
            cfg: &cfg,
            rules: &Value::Null,
            me: &cfg["employees"][0],
            q: &Default::default(),
            body: &body,
            now: "2026-04-04T12:15:40".parse().unwrap(),
            path,
            method: "POST",
        };
        let (status, _) = workload::respond(&v)
            .or_else(|| money::respond(&v))
            .or_else(|| sales_edits::respond(&v))
            .unwrap()
            .unwrap();
        assert_eq!(status, 403, "{path}");
        assert_eq!(db.total_changes(), before, "{path}");
        assert!(db.is_autocommit());
    }
}

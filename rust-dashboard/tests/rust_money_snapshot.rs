//! Manual, read-only comparison. Only periods and timings leave the test.
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};
use std::{path::Path, process::Command, time::Instant};
use ttk_dashboard::{money, View};

const ORACLE: &str = r#"
import datetime as dt, json, sqlite3, sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
from app import money
directory=Path.cwd().parent/'data'/'private-rust'
config=json.loads((directory/'snapshot.json').read_text(encoding='utf-8'))
assert config['test_snapshot']==1
con=sqlite3.connect((directory/'dashboard.sqlite').as_uri()+'?mode=ro',uri=True)
con.row_factory=sqlite3.Row
con.execute('PRAGMA query_only=ON')
stamp=con.execute("SELECT captured_at FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
assert stamp==config['captured_at']
today=dt.datetime.fromisoformat(stamp).date()
result=[]
for index,span in enumerate((0,1,7,31)):
    query={} if not span else dict(date_from=(today-dt.timedelta(days=span-1)).isoformat(),date_to=today.isoformat())
    data=money.build(con,today=today,**query)
    data['refreshing']=False
    result.append(dict(query=query,data=data))
assert con.total_changes==0
con.close()
json.dump(dict(now=stamp,cases=result),sys.stdout,ensure_ascii=False,allow_nan=False)
"#;

fn compare(got: &Value, want: &Value, path: &str) {
    match (got, want) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "rows in {path}");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                compare(x, y, &format!("{path}[{i}]"))
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            assert_eq!(a.len(), b.len(), "field count in {path}");
            for (i, (k, y)) in b.iter().enumerate() {
                let x = a
                    .get(k)
                    .unwrap_or_else(|| panic!("missing field {i} of {path}"));
                compare(x, y, &format!("{path}.{i}"))
            }
        }
        _ => assert!(got == want, "value differs at {path}"),
    }
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_calendar_matches_python() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let file = root
        .parent()
        .unwrap()
        .join("data/private-rust/dashboard.sqlite");
    assert!(file.is_file(), "requires a detached test snapshot");
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(root)
        .args(["-B", "-X", "utf8", "-c", ORACLE])
        .output()
        .expect("Python test runtime");
    assert!(
        output.status.success(),
        "read-only reference calculation failed"
    );
    let fixture: Value = serde_json::from_slice(&output.stdout)
        .ok()
        .expect("invalid reference data");
    drop(output);
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_with_flags(file, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
    db.pragma_update(None, "query_only", true).unwrap();
    let now = fixture["now"].as_str().unwrap().parse().unwrap();
    let cfg = json!({"test_snapshot":1,"captured_at":fixture["now"]});
    let me = json!({"login":"fixture","role":"manager"});
    for (index, case) in fixture["cases"].as_array().unwrap().iter().enumerate() {
        let q = serde_json::from_value(case["query"].clone()).unwrap();
        let v = View {
            db: &db,
            cfg: &cfg,
            me: &me,
            rules: &Value::Null,
            q: &q,
            body: &Value::Null,
            now,
            path: "/api/money",
            method: "GET",
        };
        let start = Instant::now();
        let (status, result) = money::respond(&v)
            .expect("native route")
            .ok()
            .expect("native read");
        eprintln!(
            "calendar {} in {} ms",
            index + 1,
            start.elapsed().as_millis()
        );
        assert_eq!(status, 200);
        assert_eq!(db.total_changes(), 0);
        compare(&result, &case["data"], "$");
    }
}

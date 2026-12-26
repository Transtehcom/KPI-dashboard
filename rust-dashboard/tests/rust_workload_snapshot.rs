//! Opt-in parity check on the detached copy made by snapshot.py.
//! No network, server, sessions or fixture files are created. Python's response
//! stays in a private pipe, and all diagnostics use field positions only.
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::{path::Path, process::Command, time::Instant};
use ttk_dashboard::{workload, View};

const ORACLE: &str = r#"
import datetime as dt, json, sqlite3, sys, time
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0,str(Path.cwd().parent))
from app import common, employees, workload, operations, operations_views

directory=Path.cwd().parent/'data'/'private-rust'
config=json.loads((directory/'snapshot.json').read_text(encoding='utf-8'))
assert config['test_snapshot']==1
con=sqlite3.connect((directory/'dashboard.sqlite').as_uri()+'?mode=ro',uri=True)
con.row_factory=sqlite3.Row
con.execute('PRAGMA query_only=ON')
assert con.execute("SELECT captured_at FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]==config["captured_at"]
rules=common.load_rules()
employees.apply(con,config,rules)
now=dt.datetime.fromisoformat(config["captured_at"])
date=now.date().isoformat()
query={}
what=sys.argv[1]
start=time.perf_counter()
if what in ('workload','home'):
    if what=='home':
        query['view']='home'
    data=workload.build(con,config,now=now,portal=urlsplit(config.get('portal_origin') or '').netloc or None,
                        dept_titles=rules.get('departments'),home=what=='home')
    path='/api/workload'
elif what in ('crm-detail','price-comparison','prices'):
    source='bitrix' if what=='crm-detail' else 'onec'
    candidates=con.execute("""SELECT payload FROM operations_snapshots WHERE deleted=0
      AND id IN (SELECT id FROM (SELECT id,ROW_NUMBER() OVER(
        PARTITION BY entity_id ORDER BY observed_at DESC,id DESC) AS position
        FROM operations_snapshots WHERE source=? AND observed_at<=?) WHERE position=1)
      AND json_extract(COALESCE(summary,payload),'$.kind')=? ORDER BY id""",
      (source,now.isoformat(),'crm_deal' if source=='bitrix' else 'supply'))
    record=next(e for raw, in candidates if (e:=operations.load_snapshot(raw)) and
        (source=='bitrix' or e.get('status')=='Отработана' and e.get('closed_at') and
            any(x.get('id') and x.get('item_id') and x.get('unit_id') and x.get('offers') for x in e.get('items') or [])))
    candidates.close()
    identity=record['id']
    query=dict(request_id=identity,date_to=date)
    if source=='bitrix':
        path='/api/operations/document'
        document=operations_views.document_detail(con,config,identity,now)
        history=[dict(observed_at=r['_observed_at'],status=r.get('status'),due=r.get('due'),owner=r.get('owner'))
                 for r in operations.versions(con,source,now) if r['id']==identity]
        data=dict(document=document,history=history,events=document['events'])
    elif what=='price-comparison':
        path='/api/operations/price-comparison'
        operations_views.attach_supply_comparison(con,record,now)
        columns=('name','title','unit','selected_price','currency','previous_price','comparison_note')
        data=dict(items=[{k:i.get(k) for k in columns} for i in record['items']])
    else:
        path='/api/operations/prices'
        item=next(x for x in record['items'] if x.get('id') and x.get('item_id') and x.get('unit_id') and x.get('offers'))
        query['item_id']=item['id']
        # Feed the Python price algorithm the same chronological history without
        # keeping the entire 1C ledger in memory at once.
        def versions():
            for key,observed in con.execute("""SELECT id,observed_at FROM operations_snapshots
                WHERE source='onec' AND deleted=0 AND observed_at<=? ORDER BY observed_at,id""",(now.isoformat(),)):
                raw=con.execute("SELECT payload FROM operations_snapshots WHERE id=?",(key,)).fetchone()[0]
                yield dict(operations.load_snapshot(raw),_observed_at=observed,_source='onec')
        approvals=operations_views._audit_rows(con,'operations_price_approval',now)
        data=dict(history=operations_views._price_history(dict(item,request_id=identity),now,None,versions(),approvals))
else:
    path='/api/operations'
    kind,_,period=what.partition('-')
    first=(now.date()-dt.timedelta(days=14 if period else 0)).isoformat()
    last=(now.date()-dt.timedelta(days=2 if period else 0)).isoformat()
    query=dict(kind=kind,date_from=first,date_to=last)
    data=operations_views.build(con,config,kind,first,last,now=now)
elapsed=int((time.perf_counter()-start)*1000)
assert con.total_changes==0
con.close()
cfg={k:config.get(k) for k in ('portal_origin','workload')}
fields={'login','name','role','department','title','b24_user_id','view_dept_kpi','onec_manager'}
cfg['employees']=[{key:value for key,value in e.items() if key in fields} for e in config['employees']]
json.dump(dict(cfg=cfg,rules=dict(departments=rules.get('departments')),now=config["captured_at"],
               query=query,path=path,data=data,elapsed=elapsed),sys.stdout,ensure_ascii=False,allow_nan=False)
"#;

fn compare(got: &Value, want: &Value, path: &str) {
    match (got, want) {
        (Value::Array(a), Value::Array(b)) => {
            assert_eq!(a.len(), b.len(), "row count at {path}");
            for (i, (x, y)) in a.iter().zip(b).enumerate() {
                compare(x, y, &format!("{path}[{i}]"))
            }
        }
        (Value::Object(a), Value::Object(b)) => {
            for (i, (key, y)) in b.iter().enumerate() {
                let label = if key.bytes().all(|c| c.is_ascii_lowercase() || c == b'_')
                    && !matches!(path, "$.onec.errors")
                {
                    key.to_string()
                } else {
                    format!("field_{i}")
                };
                let x = a
                    .get(key)
                    .unwrap_or_else(|| panic!("missing field at {path}.{label}"));
                compare(x, y, &format!("{path}.{label}"));
            }
            assert_eq!(a.len(), b.len(), "field count at {path}");
        }
        _ => assert!(got == want, "value differs at {path}"),
    }
}

fn verify(what: &str) {
    let directory = Path::new(env!("CARGO_MANIFEST_DIR"));
    let source = directory
        .parent()
        .unwrap()
        .join("data/private-rust/dashboard.sqlite");
    assert!(source.is_file(), "requires a detached test snapshot");
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(directory)
        .args(["-B", "-X", "utf8", "-c", ORACLE, what])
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
    let cfg = &fixture["cfg"];
    let me = cfg["employees"]
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["role"] == "manager")
        .expect("manager");
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent and thread-safe.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
    db.pragma_update(None, "query_only", true).unwrap();
    // Use the same connection-local read options as the native server.
    db.execute_batch(
        "PRAGMA cache_size=-32768;PRAGMA temp_store=MEMORY;PRAGMA mmap_size=2147483648;",
    )
    .unwrap();
    assert!(db
        .query_row("SELECT 1 FROM ttk_rust_snapshot WHERE id=1", [], |row| row
            .get::<_, bool>(
            0
        ))
        .unwrap());
    let query = serde_json::from_value(fixture["query"].clone()).unwrap();
    let v = View {
        db: &db,
        cfg,
        me,
        rules: &fixture["rules"],
        q: &query,
        body: &Value::Null,
        now: fixture["now"].as_str().unwrap().parse().unwrap(),
        path: fixture["path"].as_str().unwrap(),
        method: "GET",
    };
    let start = Instant::now();
    let (status, result) = workload::respond(&v)
        .expect("native route")
        .ok()
        .expect("native read");
    let elapsed = start.elapsed().as_millis();
    assert_eq!(status, 200);
    assert_eq!(db.total_changes(), 0);
    eprintln!(
        "{what}: Python {} ms, Rust {elapsed} ms",
        fixture["elapsed"]
    );
    compare(&result, &fixture["data"], "$");
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_workload() {
    verify("home");
    verify("workload");
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_sales() {
    verify("sales");
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_supply() {
    verify("supply");
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_historical_period() {
    verify("sales-period");
    verify("supply-period");
}

#[test]
#[ignore = "manual, read-only comparison with a detached snapshot"]
fn detached_documents_and_prices() {
    verify("crm-detail");
    verify("price-comparison");
    verify("prices");
}

//! Optional verification against a detached local snapshot. All connections are
//! read-only. No sessions are created and diagnostics contain only field names,
//! record indices and counts. Only field digests and indexed grants cross the pipe.
use chrono::NaiveDateTime;
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{collections::HashMap, fs, path::Path, process::Command};
use ttk_dashboard::{
    access::{self, Access},
    View,
};

const REFERENCE: &str = r#"
import hashlib, json, sqlite3, sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
root=Path.cwd().parent/'data'/'private-rust'
config=json.loads((root/'snapshot.json').read_text(encoding='utf-8'))
assert config.get('test_snapshot') == 1 and config.get('sellbird_drafts_only') is True
uri=(root/'dashboard.sqlite').as_uri()+'?mode=ro'

def offline(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.bind'):
        raise AssertionError('offline comparison')
    if event == 'sqlite3.connect' and args[0] != uri:
        raise AssertionError('unexpected database')
sys.addaudithook(offline)
from app import common,employees,server,section_access,personnel,help_requests
db=sqlite3.connect(uri,uri=True)
db.row_factory=sqlite3.Row
db.execute('PRAGMA query_only=ON')
db.execute('BEGIN')
captured,revision=db.execute('SELECT captured_at, staff_rev FROM ttk_rust_snapshot WHERE id=1').fetchone()
assert captured == config['captured_at']
server.current_month=lambda: captured[:7]
app=server.App(config=config,con=db)
rules=app.rules
def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def projection(data):
    if data is None:
        return None
    fields={key:digest(value) for key,value in data.items()}
    order={key:digest(list(value)) for key,value in data.items() if key in ('positions','section_labels') and isinstance(value,dict)}
    return dict(fields=fields,order=order)

subjects=[]
for me in config['employees']:
    admin=me['role']=='manager'
    visible=section_access.visible(db,me.get('department'))
    checks=[]
    for endpoint in [*section_access.ENDPOINTS,'gpt-chat','operations/detail','personnel','personnel/app.js']:
        if endpoint in ('hr-adaptation','hr-project','hr-hire-link'):
            continue
        path='/api/'+endpoint
        section=section_access.section_for(path)
        granted=admin or section in visible
        if endpoint.startswith('personnel'):
            granted=personnel.allowed(me)
        if endpoint=='kpi-deleted':
            granted=admin
        if endpoint in ('employee','employee-trend','kpi-records'):
            for position,candidate in enumerate(config['employees']):
                allowed=admin or candidate['login']==me['login'] or employees.can_view_colleague_kpi(me,candidate)
                checks.append((path,{'slot':str(position)},granted and allowed))
        elif section=='metrics':
            for key in ('','sales','supply','logistics'):
                direction=key if endpoint=='metrics' else (key or 'sales') if endpoint=='operations' else 'sales'
                allowed=admin or direction in section_access.metric_kinds(me)
                checks.append((path,{'kind':key} if key else {},granted and allowed))
        else:
            checks.append((path,{},granted))

    # Use the same non-mutating projections as the Python staff handler.
    staff=None
    if admin or 'staff' in visible:
        assigned=help_requests.recipient(db)
        setup=(config.get('mode')!='demo' or config.get('sellbird_external_mail') is True)
        setup=setup and assigned and assigned['login']==me['login']
        if admin:
            staff=employees.listing(db,rules,config)
            staff['section_labels']=section_access.SECTIONS
            staff['department_sections']={key:section_access.visible(db,key) for key in
                {'',*(section_access.department_key(d['key']) for d in staff['departments'])}}
            staff['help_recipient']=assigned['login'] if assigned else ''
            for person in staff['employees']:
                person['url']=server.employee_url(config,person['login'])
        else:
            staff=employees.directory(db,rules,config,include_login=True)
        app.presence.annotate(app,me,staff,expose_login=admin or setup)
        for person in staff['employees']:
            if 'presence' in person:
                person['presence'].pop('id')
        if setup:
            staff['mail_setup']=[dict(r) for r in db.execute("""
                SELECT e.login,e.name,a.mailbox,a.revision,a.revision='pilot' AS pilot,
                    EXISTS(SELECT 1 FROM workmail_purge_queue p WHERE p.login=e.login) AS purging
                FROM employees e LEFT JOIN workmail_accounts a ON a.login=e.login ORDER BY e.name,e.login""")]
    subjects.append({'bootstrap':projection(app.bootstrap(me)),'checks':checks,'staff':projection(staff)})
db.close()
print(json.dumps({'revision':revision,'subjects':subjects,'roster':digest(config['employees'])},ensure_ascii=False))
"#;

fn compare_projection(label: &str, idx: usize, expected: &Value, actual: &Value) {
    let source = expected["fields"].as_object().unwrap();
    let target = actual.as_object().unwrap();
    assert_eq!(
        source.len(),
        target.len(),
        "{label} subject #{idx}: field count"
    );
    for (name, value) in source {
        let other = target
            .get(name)
            .unwrap_or_else(|| panic!("{label} subject #{idx}: missing {name}"));
        if let Some(order) = expected["order"].get(name) {
            let keys = other.as_object().unwrap().keys().collect::<Vec<_>>();
            let hash = format!("{:x}", Sha256::digest(serde_json::to_vec(&keys).unwrap()));
            assert!(hash == *order, "{label} subject #{idx}: {name} ordering");
        }
        let mut canonical = other.clone();
        canonical.sort_all_objects();
        let hash = format!(
            "{:x}",
            Sha256::digest(serde_json::to_vec(&canonical).unwrap())
        );
        assert!(hash == *value, "{label} subject #{idx}: {name} differs");
    }
}

#[test]
#[ignore = "requires the detached dashboard snapshot"]
fn every_local_role_matches_python_with_no_session_or_write() {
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
    assert!(
        created == cfg["captured_at"] && revision == cfg["staff_rev"],
        "snapshot roster revision mismatch"
    );
    let now: NaiveDateTime = created.parse().unwrap();
    let rules: Value = serde_json::from_slice(&fs::read("../kpi_rules.json").unwrap()).unwrap();
    let python = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python)
        .args(["-I", "-B", "-X", "utf8", "-c", REFERENCE])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "read-only Python snapshot projection failed"
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(reference["revision"], revision);
    let mut refreshed = access::refresh_roster(&db, &cfg).unwrap();
    assert_eq!(refreshed["staff_rev"], revision);
    refreshed["employees"].sort_all_objects();
    let hash = format!(
        "{:x}",
        Sha256::digest(serde_json::to_vec(&refreshed["employees"]).unwrap())
    );
    assert!(hash == reference["roster"], "effective roster differs");
    let subjects = reference["subjects"].as_array().unwrap();
    let roster = cfg["employees"].as_array().unwrap();
    assert_eq!(subjects.len(), roster.len());
    assert!(!subjects.is_empty());
    let mut access = Access::default();
    let mut checks = 0;
    let mut staff_count = 0;
    let empty = HashMap::new();
    for (idx, (me, expected)) in roster.iter().zip(subjects).enumerate() {
        let view = View {
            db: &db,
            cfg: &cfg,
            rules: &rules,
            me,
            q: &empty,
            body: &Value::Null,
            now,
            method: "GET",
            path: "/api/bootstrap",
        };
        assert!(access::authorize(&view).is_none());
        let (code, actual) = access.respond(&view, "").unwrap().unwrap();
        assert_eq!(code, 200);
        compare_projection("bootstrap", idx, &expected["bootstrap"], &actual);
        for case in expected["checks"].as_array().unwrap() {
            let path = case[0].as_str().unwrap();
            let mut q: HashMap<String, String> = serde_json::from_value(case[1].clone()).unwrap();
            if let Some(slot) = q.remove("slot") {
                q.insert(
                    "login".into(),
                    roster[slot.parse::<usize>().unwrap()]["login"]
                        .as_str()
                        .unwrap()
                        .to_owned(),
                );
            }
            let check = View {
                path,
                q: &q,
                ..view
            };
            let denied = access::authorize(&check);
            if let Some((status, _)) = &denied {
                assert_eq!(*status, 403, "subject #{idx}: {path}");
            }
            assert_eq!(case[2], denied.is_none(), "subject #{idx}: {path}");
            checks += 1;
        }
        if expected["staff"].is_object() {
            let staff = View {
                path: "/api/staff",
                ..view
            };
            assert!(access::authorize(&staff).is_none());
            let (code, mut actual) = access.respond(&staff, "").expect("native staff").unwrap();
            assert_eq!(code, 200);
            for person in actual["employees"].as_array_mut().unwrap() {
                if let Some(presence) = person.get_mut("presence") {
                    let id = presence.as_object_mut().unwrap().remove("id").unwrap();
                    assert_eq!(id.as_str().unwrap().len(), 16);
                }
            }
            compare_projection("staff", idx, &expected["staff"], &actual);
            staff_count += 1;
        }
    }
    assert_eq!(db.total_changes(), 0);
    eprintln!(
        "Matched {} bootstrap, {staff_count} staff and {checks} route checks. No database changes.",
        subjects.len()
    );
}

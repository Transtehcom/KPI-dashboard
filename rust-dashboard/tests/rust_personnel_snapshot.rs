//! Optional checks for the isolated HR and recruitment snapshot. Only digests
//! cross the reference pipe. Neither service nor connector is started.
use chrono::NaiveDateTime;
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::process::Command;
use ttk_dashboard::{personnel, View};

const REFERENCE: &str = r#"
import hashlib,json,sqlite3,sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
folder=Path.cwd().parent/'data'/'private-rust'
config=json.loads((folder/'snapshot.json').read_text(encoding='utf-8'))
assert config.get('test_snapshot') == 1 and config.get('sellbird_drafts_only') is True
uri=(folder/'dashboard.sqlite').as_uri()+'?mode=ro'

def offline(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.bind'):
        raise AssertionError('offline comparison')
    if event == 'sqlite3.connect' and args[0] != uri:
        raise AssertionError('unexpected database')
sys.addaudithook(offline)
from app import common,employees,personnel,hr_trial,hr_kpi,hr_projects,hr_quality,hr_hiring,hr_adaptation
from app.engine import Engine
db=sqlite3.connect(uri,uri=True)
db.row_factory=sqlite3.Row
db.execute('PRAGMA query_only=ON')
db.execute('BEGIN')
captured,revision=db.execute('SELECT captured_at, staff_rev FROM ttk_rust_snapshot WHERE id=1').fetchone()
assert captured == config['captured_at']
employees.apply(db,config,common.load_rules())

def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

cases=[]
def check(subject,path,params,status,result):
    cases.append(dict(subject=subject,path=path,params=params,status=status,
                      fields={k:digest(value) for k,value in result.items()}))

admin=next(i for i,me in enumerate(config['employees']) if me['role']=='manager')
listing=personnel.listing(db)
hr=hr_trial.report(db,config)
for index,me in enumerate(config['employees']):
    allowed=personnel.allowed(me)
    denial={'error':'Нет доступа к разделу «Персонал».'}
    check(index,'/api/personnel',{},200 if allowed else 403,listing if allowed else denial)
    for query in ({},{'calendar':'1'}):
        versions=dict(revision=personnel.version(db))
        if query:
            versions['archive_revision']=personnel.archive_version(db)
        check(index,'/api/personnel/version',query,200 if allowed else 403,versions if allowed else denial)
    for path in ('/api/hr-summary','/api/hr-trial'):
        if me['role']=='manager':
            check(index,path,{},200,hr)
        else:
            check(index,path,{},403,{'error':'Сводка HR доступна администраторам'})
for row in listing['reports']:
    check(admin,'/api/personnel',{'report':str(row['id'])},200,personnel.report(db,row['id']))
calendar=personnel.MonthlyReports()
for scope in ('all','active','manual'):
    params={'calendar':'1','scope':scope}
    view=calendar.view(db,params)
    check(admin,'/api/personnel',params,200,view)
    for point in view['months']:
        query=dict(params,month=point['month'],compare='none')
        check(admin,'/api/personnel',query,200,calendar.view(db,query))
checks=[]
owner=hr_kpi.owner(config)
if owner:
    key=config['employees'].index(owner)
    rules=common.load_rules()
    engine=Engine(db,rules,config)
    months={r['month'] for r in hr.get('months',[])}
    months.update(m[0] for m in db.execute('SELECT month FROM hr_kpi_months'))
    for month in sorted(months):
        if month>captured[:7]:
            continue
        data=hr_kpi.facts(db,config,owner,engine._ctx(month))['data']
        projected=hr_kpi.controls(engine,owner,month,manager=True)
        calculation=dict(
            hiring=hr_hiring.report(db,owner,month,data.get('hired'),config=config,
                                    params=hr_projects.definition(rules,'hr_vacancy_time')),
            quality=hr_quality.report(db,owner,month),
            adaptation=hr_adaptation.report(db,owner,month),
            automation=hr_projects.automation(db,config,owner,month,hr_projects.definition(rules,'hr_automation')))
        for variant,panels in [('controls',projected),('calculation',calculation)]:
            results={}
            for panel,values in panels.items():
                results[panel]=({k:digest(x) for k,x in values.items()} if isinstance(values,dict)
                                else digest(values))
            checks.append(dict(subject=key,month=month,variant=variant,panels=results))
assert db.total_changes==0
print(json.dumps(dict(cases=cases,revision=revision,reports=len(listing['reports']),checks=checks)))
db.close()
"#;

#[test]
#[ignore = "requires the detached dashboard snapshot"]
fn every_saved_report_and_all_role_grants_match_the_read_only_python_snapshot() {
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
    let python = if cfg!(windows) { "python" } else { "python3" };
    let output = Command::new(python)
        .args(["-I", "-B", "-X", "utf8", "-c", REFERENCE])
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "Python read-only projection failed"
    );
    let reference: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(reference["revision"], revision);
    let cases = reference["cases"].as_array().unwrap();
    for (number, case) in cases.iter().enumerate() {
        let subject = case["subject"].as_u64().unwrap() as usize;
        let path = case["path"].as_str().unwrap();
        let q: HashMap<String, String> = serde_json::from_value(case["params"].clone()).unwrap();
        let view = View {
            db: &db,
            cfg: &cfg,
            rules: &Value::Null,
            me: &cfg["employees"][subject],
            q: &q,
            body: &Value::Null,
            now,
            method: "GET",
            path,
        };
        let (status, mut data) = personnel::respond(&view).unwrap().unwrap();
        assert_eq!(case["status"], status, "case #{number} {path}");
        data.sort_all_objects();
        let fields = case["fields"].as_object().unwrap();
        assert_eq!(
            fields.len(),
            data.as_object().unwrap().len(),
            "case #{number} {path}: field count"
        );
        for (field, expected) in fields {
            let hash = format!(
                "{:x}",
                Sha256::digest(serde_json::to_vec(&data[field]).unwrap())
            );
            assert!(*expected == hash, "case #{number} {path}: {field} differs");
        }
    }
    let rules: Value = serde_json::from_slice(&fs::read("../kpi_rules.json").unwrap()).unwrap();
    let checks = reference["checks"].as_array().unwrap();
    let mut roles = 0;
    for case in checks {
        let subject = case["subject"].as_u64().unwrap() as usize;
        let me = &cfg["employees"][subject];
        let month = case["month"].as_str().unwrap();
        let view = View {
            db: &db,
            cfg: &cfg,
            rules: &rules,
            me,
            q: &HashMap::new(),
            body: &Value::Null,
            now,
            method: "GET",
            path: "/api/employee",
        };
        let action = case["variant"].as_str().unwrap();
        let mut data = if action == "controls" {
            personnel::hr_controls(&view, me, month)
        } else {
            personnel::hr_for_calculation(&view, me, month)
        }
        .expect("required HR projection");
        data.sort_all_objects();
        if action == "controls" {
            let query = HashMap::from([
                ("login".to_owned(), me["login"].as_str().unwrap().to_owned()),
                ("month".to_owned(), month.to_owned()),
            ]);
            for viewer in cfg["employees"].as_array().unwrap() {
                let context = View {
                    me: viewer,
                    q: &query,
                    ..view
                };
                let allowed = (viewer["role"] == "manager" || viewer["login"] == me["login"])
                    && ttk_dashboard::access::authorize(&context).is_none();
                let mut visible = personnel::hr_controls(&context, me, month);
                assert_eq!(visible.is_some(), allowed, "{month}: controls visibility");
                if let Some(record) = visible.as_mut() {
                    record.sort_all_objects();
                    assert!(*record == data, "{month}: control fields");
                }
                roles += 1;
            }
        } else {
            assert!(data.get("pending_months").is_none());
            for value in data.as_object().unwrap().values().filter(|v| v.is_object()) {
                for key in ["rows", "tasks", "offers", "previous", "open_searches"] {
                    assert!(value.get(key).is_none(), "{month}: internal {key}");
                }
                for r in value["review_rows"].as_array().unwrap() {
                    assert!(r.get("name").is_none() && r.get("title").is_none());
                    assert!(r["excluded"].is_boolean());
                }
            }
        }
        let digest = |v: &Value| format!("{:x}", Sha256::digest(serde_json::to_vec(v).unwrap()));
        for (panel, expected) in case["panels"].as_object().unwrap() {
            let actual = &data[panel];
            if let Some(fields) = expected.as_object() {
                for (field, hash) in fields {
                    assert!(
                        *hash == digest(&actual[field]),
                        "{month} {action}.{panel}.{field}"
                    );
                }
                assert_eq!(
                    fields.len(),
                    actual.as_object().unwrap().len(),
                    "{month} {action}.{panel} count"
                );
            } else {
                assert!(*expected == digest(actual), "{month} {action}.{panel}");
            }
        }
    }
    eprintln!(
        "Matched {} HR control and calculation projections and {roles} viewer checks",
        checks.len()
    );
    assert_eq!(db.total_changes(), 0);
    eprintln!(
        "Matched {} projections including all {} saved personnel reports. No database changes.",
        cases.len(),
        reference["reports"]
    );
}

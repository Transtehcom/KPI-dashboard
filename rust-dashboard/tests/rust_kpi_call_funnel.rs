//! Optional comparison of the native call funnel against the existing API.
//! Inputs and expected responses are never saved or printed.
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::{path::Path, process::Command, time::Instant};
use ttk_dashboard::{kpi, View};

const REFERENCE: &str = r#"
import datetime as dt,json,sqlite3,sys,threading,time
from pathlib import Path
sys.path.insert(0,str(Path.cwd().parent))
from app import common,employees,server,funnel
from app.engine import Engine

root=Path.cwd().parent/'data'/'private-rust'
cfg=json.loads((root/'snapshot.json').read_text('utf-8-sig'))
assert cfg.get('test_snapshot')==1
db=sqlite3.connect((root/'dashboard.sqlite').as_uri()+'?mode=ro&immutable=1',uri=True)
db.row_factory=sqlite3.Row
db.execute('PRAGMA query_only=ON')
stamp=db.execute('SELECT captured_at FROM ttk_rust_snapshot WHERE id=1').fetchone()[0]
assert cfg['captured_at']==stamp
now=dt.datetime.fromisoformat(stamp)
rules=common.load_rules()
staff=employees.apply(db,cfg,rules)
team=[r['login'] for r in funnel.sales_staff(db)]
assert team
class Clock(dt.datetime):
    @classmethod
    def now(cls,tz=None):
        value=cls.fromisoformat(now.isoformat())
        return value if tz is None else value.replace(tzinfo=dt.timezone(dt.timedelta(hours=5))).astimezone(tz)
class Date(dt.date):
    @classmethod
    def today(cls):return cls(now.year,now.month,now.day)
dt.datetime,dt.date=Clock,Date
app=server.App.__new__(server.App)
app.con,app.config,app.rules,app.lock=db,cfg,rules,threading.RLock()
app.engine=Engine(db,rules,cfg)
handler=server.Handler.__new__(server.Handler)
handler.app,handler.token,handler.body=app,lambda:"fixture",lambda:{}
cases=[]
def run(index,q,method='GET'):
    app.session_user=lambda _: staff[index]
    result=handler.api_response(method,'/api/call-funnel',q)
    assert result.code in (200,400,403,405)
    cases.append([index,q,method,result.code,result.data])
admin=next(i for i,p in enumerate(staff) if p['role']=='manager')
start=time.perf_counter()
logins=','.join(team)
for month in ['2025-12']+[f'2026-{n:02d}' for n in range(1,13)]:
    first,last=common.month_bounds(month)
    run(admin,dict(login=logins,date_from=first.isoformat(),date_to=last.isoformat()))
for q in [{},dict(login=logins),dict(login=logins,date_to='2026-10-27'),
          dict(login=logins,date_from='2026-10-27'),dict(login=logins,date_from='2026-11-29',date_to='2026-12-03'),
          dict(login=logins,date_to='2026-11-01',date_from='2026-12-01'),dict(login=logins,date_to='invalid'),
          dict(login=','.join(['unknown']*19+team+team)),dict(login=team[0]+','+team[0])]:
    run(admin,q)
run(admin,dict(login=logins),'POST')
for index,p in enumerate(staff):
    if p['role']!='manager':
        run(index,dict(login=logins,date_from='2026-09-10',date_to='2026-12-15'))
elapsed=round((time.perf_counter()-start)*1000)
assert db.total_changes==0
db.close()
config={'bitrix24':{'min_call_seconds':cfg.get('bitrix24',{}).get('min_call_seconds',120)},
        'employees':[{k:p.get(k) for k in ('login','name','department','position','view_dept_kpi','role')} for p in staff]}
json.dump(dict(cfg=config,rules=rules,now=stamp,cases=cases,elapsed=elapsed),sys.stdout,ensure_ascii=False,allow_nan=False)
"#;

#[test]
#[ignore = "optional detached read-only comparison"]
fn detached_kpi_call_funnel() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let source = dir
        .parent()
        .unwrap()
        .join("data/private-rust/dashboard.sqlite");
    assert!(source.is_file(), "requires a detached test snapshot");
    let output = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(dir)
        .args(["-B", "-X", "utf8", "-c", REFERENCE])
        .output()
        .expect("Python oracle runtime");
    assert!(output.status.success(), "existing call funnel failed");
    let payload: Value = serde_json::from_slice(&output.stdout)
        .ok()
        .expect("invalid reference JSON");
    drop(output);
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = Connection::open_with_flags(source, OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
    db.pragma_update(None, "query_only", true).unwrap();
    let cfg = &payload["cfg"];
    let stamp = payload["now"].as_str().unwrap().parse().unwrap();
    let cases = payload["cases"].as_array().unwrap();
    let start = Instant::now();
    for (index, case) in cases.iter().enumerate() {
        let q = serde_json::from_value(case[1].clone()).ok().expect("query");
        let actor = case[0].as_u64().unwrap() as usize;
        let view = View {
            db: &db,
            cfg,
            me: &cfg["employees"][actor],
            rules: &payload["rules"],
            body: &Value::Null,
            q: &q,
            now: stamp,
            path: "/api/call-funnel",
            method: case[2].as_str().unwrap(),
        };
        let (status, result) = kpi::call_funnel(&view)
            .unwrap_or_else(|| panic!("missing native response, case {index}"))
            .ok()
            .expect("native call funnel unavailable");
        assert_eq!(
            u64::from(status),
            case[3].as_u64().unwrap(),
            "HTTP status at {index}"
        );
        if result != case[4] {
            for (p, (x, y)) in result["people"]
                .as_array()
                .into_iter()
                .flatten()
                .zip(case[4]["people"].as_array().into_iter().flatten())
                .enumerate()
            {
                for key in [
                    "name",
                    "steps",
                    "result",
                    "followup_summary",
                    "kpi",
                    "one_per_contact_day",
                    "min_call",
                    "require_lpr",
                ] {
                    assert!(x[key] == y[key], "case {index}, row {p}, field {key}");
                }
            }
            panic!("call funnel mismatch, case {index}");
        }
    }
    assert_eq!(db.total_changes(), 0);
    eprintln!(
        "call funnel: {} responses, Python {} ms, Rust {} ms",
        cases.len(),
        payload["elapsed"],
        start.elapsed().as_millis()
    );
}

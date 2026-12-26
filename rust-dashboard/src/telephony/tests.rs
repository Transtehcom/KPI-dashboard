use super::*;
use chrono::NaiveDateTime;
use rusqlite::Connection;
use serde_json::json;
use std::collections::HashMap;

struct Fixture {
    db: Connection,
    cfg: Value,
    now: NaiveDateTime,
}

impl Fixture {
    fn new() -> Self {
        // Safety: sqlite3_initialize has no arguments and is idempotent.
        assert_eq!(
            unsafe { rusqlite::ffi::sqlite3_initialize() },
            rusqlite::ffi::SQLITE_OK
        );
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(r#"
            CREATE TABLE department_section_access(department TEXT PRIMARY KEY, sections TEXT NOT NULL);
            CREATE TABLE call_records(id TEXT PRIMARY KEY, call_id TEXT,emp TEXT,dt TEXT,direction TEXT,duration INTEGER,
                phone TEXT,crm_entity TEXT,client TEXT,crm_activity_id TEXT,client_ref TEXT,
                bindings TEXT,file TEXT, attempts INTEGER DEFAULT 0,purged TEXT);
            CREATE TABLE call_transcripts(id TEXT PRIMARY KEY,segments TEXT,duration REAL,engine TEXT,error TEXT,attempts INTEGER);
            CREATE TABLE call_analysis(id TEXT PRIMARY KEY, version INTEGER, call_type TEXT,offer INTEGER,agreement INTEGER,
                result TEXT, roles TEXT, pii TEXT,model TEXT,secretary INTEGER);
            CREATE TABLE call_marks(id TEXT PRIMARY KEY,secretary INTEGER,author TEXT,updated TEXT);
            CREATE TABLE listen_log(id INTEGER PRIMARY KEY AUTOINCREMENT,ts TEXT,login TEXT,record TEXT,emp TEXT,ip TEXT,result TEXT);
            CREATE TABLE call_feedback(record TEXT,author TEXT,rating INTEGER,comment TEXT,criteria TEXT,updated TEXT,
                revision INTEGER,resolved_by TEXT,resolved_at TEXT,resolution TEXT,PRIMARY KEY(record,author));
            CREATE TABLE call_feedback_rechecks(id TEXT PRIMARY KEY,record TEXT,author TEXT,revision INTEGER,
                requested_by TEXT,created TEXT,finished TEXT,status TEXT,feedback TEXT,before_result TEXT,
                blind_result TEXT,final_result TEXT,review TEXT,pii TEXT,error TEXT);
            CREATE TABLE call_processing_jobs(id TEXT PRIMARY KEY,ids TEXT NOT NULL,force INTEGER NOT NULL DEFAULT 0,
                model TEXT NOT NULL,effort TEXT NOT NULL,author TEXT,created TEXT NOT NULL,run_at TEXT NOT NULL,
                started TEXT,finished TEXT,status TEXT NOT NULL,total INTEGER NOT NULL,done INTEGER NOT NULL DEFAULT 0,
                failed INTEGER NOT NULL DEFAULT 0,skipped INTEGER NOT NULL DEFAULT 0,current TEXT,message TEXT,
                errors TEXT,fast INTEGER NOT NULL DEFAULT 0,skip_processed INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE call_auto_settings(id INTEGER PRIMARY KEY,enabled INTEGER NOT NULL,model TEXT NOT NULL,
                effort TEXT NOT NULL, fast INTEGER NOT NULL,period TEXT NOT NULL,revision INTEGER NOT NULL,author TEXT,updated TEXT);
            INSERT INTO call_records(id,emp,dt,direction,duration,crm_entity,crm_activity_id,client_ref,bindings,file) VALUES
                ('call-a','basic','2026-03-04T10:00:00','in',120,'DEAL:0123','077','COMPANY:1','CONTACT:7,DEAL:123,DEAL:13','2026-03/get.mp3'),
                ('call-b','lead','2026-03-03T08:30:00','out',60,NULL,NULL,NULL,'DEAL:1234',NULL),
                ('call-c','other','2026-03-02T18:00:00','in',60,NULL,'78',NULL,NULL,'other.mp3'),
                ('act120','basic','2026-01-20T08:00:00','out',15,NULL,NULL,NULL,'DEAL:123',NULL);
            INSERT INTO call_transcripts VALUES
                ('call-a','[[1.25,3,"Привет!  Ещё…  Да?"],[5.5,9,"Цена 2.5 за шт."],[9,10," "]]',10.25,'test',NULL,0),
                ('call-b',NULL,NULL,NULL,'not ready',3);
            INSERT INTO call_analysis VALUES ('call-a',8,'sales',1,0,
                '{"summary":"[КОМПАНИЯ_1] и [NAME_2]","detail":[{"text":"[NAME_2] / [MISSING_4]"}]}','МК-А',
                '{"[КОМПАНИЯ_1]":"Тест","[NAME_2]":"А","[UNUSED_5]":"скрыто"}','sample',1);
            INSERT INTO call_marks VALUES('call-a',0,'admin','2026-03-04');
        "#).unwrap();
        let cfg = json!({"mode":"demo","portal_origin":"https://crm.example.invalid",
        "employees":[
            {"login":"admin","name":"Начальник","role":"manager","b24_user_id":1},
            {"login":"lead","name":"Руководитель","role":"employee","department":"ОЛ","listen_dept":true,"b24_user_id":2},
            {"login":"basic","name":"Сотрудник","role":"employee","department":"ОЛ","b24_user_id":3},
            {"login":"other","name":"Другой","role":"employee","department":"Отдел логистики","b24_user_id":4},
            {"login":"extra","name":"Без привязки","role":"employee","department":"ОК"}
        ]});
        Self {
            db,
            cfg,
            now: "2026-03-07T10:00:00.500000".parse().unwrap(),
        }
    }

    fn view<'a>(&'a self, who: usize, path: &'a str, q: &'a HashMap<String, String>) -> View<'a> {
        View {
            db: &self.db,
            cfg: &self.cfg,
            rules: &Value::Null,
            me: &self.cfg["employees"][who],
            method: "GET",
            path,
            q,
            now: self.now,
            body: &Value::Null,
        }
    }

    fn request(&self, who: usize, path: &str, pairs: &[(&str, &str)]) -> (u16, Value) {
        let q = pairs
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect();
        respond(&self.view(who, path, &q), "127.0.0.1")
            .expect("expected native route")
            .unwrap()
    }

    fn transcript(&self, who: usize, id: &str) -> (u16, Value) {
        self.request(who, "/api/call-transcript", &[("id", id)])
    }

    fn count(&self, result: &str) -> i64 {
        self.db
            .query_row(
                "SELECT COUNT(*) FROM listen_log WHERE result=?",
                [result],
                |r| r.get(0),
            )
            .unwrap()
    }
}

#[test]
fn transcript_reconstructs_segments_and_roles_but_never_returns_the_mapping() {
    let f = Fixture::new();
    let (code, data) = f.transcript(2, "call-a");
    assert_eq!(code, 200);
    assert_eq!(data["id"], "call-a");
    assert_eq!(data["duration"], 10.25);
    assert_eq!(data["segments"].as_array().unwrap().len(), 3);
    assert_eq!(
        data["sentences"],
        json!([
            [1.25, "М", "Привет!"],
            [1.25, "К", "Ещё…"],
            [1.25, "", "Да?"],
            [5.5, "А", "Цена 2.5 за шт."]
        ])
    );
    assert_eq!(
        data["analysis"],
        json!({
            "summary":"Тест и А","detail":[{"text":"А / [MISSING_4]"}],
            "version":8,"model":"sample","secretary_ai":1,"secretary_manual":0
        })
    );
    f.db.execute("UPDATE call_analysis SET roles='МК'", [])
        .unwrap();
    let mismatch = f.transcript(2, "call-a").1;
    assert!(mismatch["sentences"]
        .as_array()
        .unwrap()
        .iter()
        .all(|s| s[1] == ""));
}

#[test]
fn transcript_access_rejections_and_journal_follow_listener_scope() {
    let mut f = Fixture::new();
    assert_eq!(
        f.transcript(2, "missing"),
        (404, json!({"error":"Запись не найдена"}))
    );
    assert_eq!(
        f.transcript(1, "call-b"),
        (404, json!({"error":"Расшифровки ещё нет"}))
    );
    for _ in 0..2 {
        assert_eq!(
            f.transcript(3, "call-a"),
            (403, json!({"error":"Нет прав на эту расшифровку"}))
        );
    }
    assert_eq!(f.count("denied"), 2);
    assert_eq!(f.transcript(1, "call-a").0, 200);
    assert_eq!(f.transcript(1, "call-c").0, 403);
    assert_eq!(f.transcript(0, "call-a").0, 200);
    f.cfg["call_records"] = json!({"listen_own":false});
    assert_eq!(f.transcript(2, "call-a").0, 403);
    assert_eq!(f.count("read"), 2);
    assert_eq!(f.count("denied"), 4);
    f.db.execute(
        "INSERT INTO department_section_access VALUES('ОЛ','[]')",
        [],
    )
    .unwrap();
    assert_eq!(f.transcript(1, "call-a").0, 403);
    assert_eq!(f.count("denied"), 4);
}

#[test]
fn transcript_reads_deduplicate_for_ten_minutes_and_journal_is_admin_only() {
    let mut f = Fixture::new();
    assert_eq!(f.transcript(2, "call-a").0, 200);
    f.now += chrono::TimeDelta::minutes(10);
    assert_eq!(f.transcript(2, "call-a").0, 200);
    assert_eq!(f.count("read"), 1);
    f.now += chrono::TimeDelta::seconds(1);
    assert_eq!(f.transcript(2, "call-a").0, 200);
    assert_eq!(f.count("read"), 2);
    assert_eq!(f.transcript(1, "call-a").0, 200);
    assert_eq!(f.request(1, "/api/listen-log", &[]).0, 403);
    let (code, log) = f.request(0, "/api/listen-log", &[("login", "basic")]);
    assert_eq!(code, 200);
    assert_eq!(log["date_from"], "2026-02-05");
    assert_eq!(log["date_to"], "2026-03-07");
    assert_eq!(log["rows"].as_array().unwrap().len(), 2);
    let first = &log["rows"][0];
    assert_eq!(first["ts"], "2026-03-07T10:10:01");
    assert_eq!(first["name"], "Сотрудник");
    assert_eq!(first["emp_name"], "Сотрудник");
    assert_eq!(
        first["url"],
        "https://crm.example.invalid/crm/deal/details/123/?activity_id=77"
    );
    assert_eq!(
        first["client_url"],
        "https://crm.example.invalid/crm/company/details/1/"
    );
    assert_eq!(first["ip"], "127.0.0.1");
    assert_eq!(
        f.request(0, "/api/listen-log", &[("date_from", "2026-02-30")])
            .0,
        400
    );
}

struct AudioFixture {
    demo: Fixture,
    temp: std::path::PathBuf,
}

impl AudioFixture {
    fn new() -> Self {
        let mut demo = Fixture::new();
        // Windows can return the same timestamp to tests running in parallel.
        let mut bytes = [0u8; 16];
        getrandom::getrandom(&mut bytes).unwrap();
        let nonce = u128::from_le_bytes(bytes);
        let temp = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("target")
            .join(format!("telephony-{nonce}"));
        std::fs::create_dir_all(temp.parent().unwrap()).unwrap();
        std::fs::create_dir(&temp).unwrap();
        let root = temp.join("records");
        std::fs::create_dir_all(root.join("2026-03")).unwrap();
        std::fs::write(root.join("2026-03/get.mp3"), b"0123456789").unwrap();
        std::fs::write(temp.join("outside.mp3"), b"must stay outside").unwrap();
        demo.cfg["call_records"] = json!({"dir":root.to_str().unwrap()});
        Self { demo, temp }
    }

    fn fetch(&self, who: usize, id: &str, range: Option<&str>) -> AudioResponse {
        let q = HashMap::from([("id".to_owned(), id.to_owned())]);
        audio(
            &self.demo.view(who, "/api/call-audio", &q),
            "127.0.0.1",
            range,
        )
        .expect("native audio")
        .unwrap()
    }
}

impl Drop for AudioFixture {
    fn drop(&mut self) {
        for name in ["records/2026-03/get.mp3", "outside.mp3"] {
            let _ = std::fs::remove_file(self.temp.join(name));
        }
        for name in ["records/2026-03", "records", ""] {
            let _ = std::fs::remove_dir(self.temp.join(name));
        }
    }
}

fn header<'a>(headers: &'a [(String, String)], key: &str) -> Option<&'a str> {
    headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case(key))
        .map(|(_, value)| value.as_str())
}

#[test]
fn playback_handles_suffix_open_clamped_and_unsatisfiable_ranges() {
    let f = AudioFixture::new();
    for (range, content, expected) in [
        ("bytes=4-6", "456", "bytes 4-6/10"),
        ("bytes=7-", "789", "bytes 7-9/10"),
        ("bytes=-4", "6789", "bytes 6-9/10"),
        ("bytes=8-99", "89", "bytes 8-9/10"),
        (" bytes=5-5 ", "5", "bytes 5-5/10"),
        ("bytes=-99", "0123456789", "bytes 0-9/10"),
    ] {
        let (status, headers, bytes) = f.fetch(2, "call-a", Some(range));
        assert_eq!(status, 206);
        assert_eq!(bytes, content.as_bytes());
        assert_eq!(header(&headers, "Content-Type"), Some("audio/mpeg"));
        assert_eq!(
            header(&headers, "Content-Length").unwrap(),
            content.len().to_string()
        );
        assert_eq!(header(&headers, "Content-Range"), Some(expected));
        assert_eq!(header(&headers, "Cache-Control"), Some("no-store"));
        assert_eq!(header(&headers, "X-Content-Type-Options"), Some("nosniff"));
    }
    for range in [
        "bytes=10-",
        "bytes=5-3",
        "bytes=-0",
        "bytes=-",
        "bytes=1-2,3-4",
        "bits=1-2",
        "bytes=2- 5",
    ] {
        let (status, headers, body) = f.fetch(2, "call-a", Some(range));
        assert_eq!(status, 416, "{range}");
        assert!(body.is_empty());
        assert_eq!(header(&headers, "Content-Range"), Some("bytes */10"));
        assert_eq!(header(&headers, "Content-Length"), Some("0"));
    }
    assert_eq!(f.demo.count("ok"), 0);
    let (status, headers, body) = f.fetch(2, "call-a", None);
    assert_eq!(status, 200);
    assert_eq!(body, b"0123456789");
    assert_eq!(header(&headers, "Accept-Ranges"), Some("bytes"));
    assert_eq!(header(&headers, "Content-Range"), None);
    assert_eq!(f.fetch(2, "call-a", Some("bytes=0-")).0, 206);
    assert_eq!(f.demo.count("ok"), 1);
    assert_eq!(f.fetch(1, "call-a", Some("bytes=0-1")).0, 206);
    assert_eq!(f.demo.count("ok"), 2);
}

#[test]
fn playback_checks_access_before_file_existence_and_logs_each_denial() {
    let mut f = AudioFixture::new();
    for _ in 0..2 {
        let (status, headers, body) = f.fetch(3, "call-a", None);
        assert_eq!(status, 403);
        assert_eq!(
            header(&headers, "Content-Type"),
            Some("application/json; charset=utf-8")
        );
        assert_eq!(
            serde_json::from_slice::<Value>(&body).unwrap(),
            json!({"error":"Нет прав на прослушивание этой записи"})
        );
    }
    assert_eq!(f.fetch(2, "call-b", None).0, 403);
    assert_eq!(f.fetch(0, "call-b", None).0, 404);
    assert_eq!(f.fetch(2, "missing", None).0, 404);
    f.demo.cfg["call_records"]["listen_own"] = json!(false);
    assert_eq!(f.fetch(2, "call-a", None).0, 403);
    assert_eq!(f.demo.count("denied"), 4);
    assert_eq!(f.demo.count("ok"), 0);
    f.demo
        .db
        .execute(
            "INSERT INTO department_section_access VALUES('ОЛ','[]')",
            [],
        )
        .unwrap();
    assert_eq!(f.fetch(1, "call-a", None).0, 403);
    assert_eq!(f.demo.count("denied"), 4);
}

#[test]
fn playback_never_opens_paths_outside_the_recordings_directory() {
    let f = AudioFixture::new();
    let outside = f.temp.join("outside.mp3");
    for path in [
        "../outside.mp3",
        r"..\outside.mp3",
        "2026-03/../../outside.mp3",
        "/outside.mp3",
        r"\\invalid\outside.mp3",
        r"C:\outside.mp3",
        "2026-03/get.mp3:alt",
        "2026-03",
        outside.to_str().unwrap(),
    ] {
        f.demo
            .db
            .execute("UPDATE call_records SET file=? WHERE id='call-a'", [path])
            .unwrap();
        let (status, _, body) = f.fetch(0, "call-a", None);
        assert_eq!(status, 404);
        assert_eq!(
            serde_json::from_slice::<Value>(&body).unwrap(),
            json!({"error":"Запись ещё не скачана или удалена по сроку хранения"})
        );
    }
    assert_eq!(f.demo.count("ok"), 0);
    assert_eq!(std::fs::read(outside).unwrap(), b"must stay outside");
}

#[test]
fn management_endpoints_keep_settings_private_and_report_saved_values() {
    let f = Fixture::new();
    for path in ["/api/calls-auto", "/api/calls-job"] {
        assert_eq!(f.request(2, path, &[]).0, 403);
    }
    let (status, settings) = f.request(0, "/api/calls-auto", &[]);
    assert_eq!(status, 200);
    assert_eq!(
        settings,
        json!({
            "model":"gpt-6.1-sol","effort":"high","fast":true,"period":"today",
            "enabled":false,"revision":0,"author":null,"updated":null,"time":"17:30","timezone":"UTC+05:00"
        })
    );
    f.db.execute(
        "INSERT INTO call_auto_settings VALUES(1,1,'sample','low',0,'yesterday',3,'admin','saved')",
        [],
    )
    .unwrap();
    let saved = f.request(0, "/api/calls-auto", &[]).1;
    assert_eq!(saved["enabled"], true);
    assert_eq!(saved["fast"], false);
    assert_eq!(saved["period"], "yesterday");
    assert_eq!(saved["revision"], 3);
    assert!(saved.get("id").is_none());
    let q = HashMap::new();
    let mut view = f.view(0, "/api/calls-auto", &q);
    view.method = "POST";
    assert_eq!(respond(&view, "127.0.0.1").unwrap().unwrap().0, 400);
}

#[test]
fn job_history_retains_active_jobs_and_latest_hundred_without_record_id_lists() {
    let mut f = Fixture::new();
    f.cfg["call_records"] = json!({"analysis_workers":99});
    f.db.execute_batch(r#"
        WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<101)
        INSERT INTO call_processing_jobs(id,ids,model,effort,created,run_at,status,total,errors)
        SELECT 'job'||i,'["secret"]','sample','low','2026-03-07','now','completed',1,'[]' FROM seq;
        INSERT INTO call_processing_jobs(id,ids,model,effort,created,run_at,status,total,errors) VALUES
            ('run','[]','sample','high','2026-03-01','now','running',1,NULL),
            ('wait','[]','sample','high','2026-03-02','now','queued',1,NULL);
        INSERT INTO call_feedback_rechecks(id,record,author,revision) VALUES('job101','call-a','basic',1);
    "#).unwrap();
    let (status, data) = f.request(0, "/api/calls-job", &[]);
    assert_eq!(status, 200);
    assert_eq!(data["workers"], 8);
    assert_eq!(data["busy"], false);
    assert_eq!(data["pending"], true);
    assert_eq!(data["running"], true);
    assert_eq!(data["timezone"].as_str().unwrap().len(), 8);
    assert_eq!(data["auto"], f.request(0, "/api/calls-auto", &[]).1);
    let jobs = data["jobs"].as_array().unwrap();
    assert_eq!(jobs.len(), 102);
    assert_eq!(jobs[0]["id"], "job101");
    assert_eq!(jobs[0]["feedback_recheck"], true);
    assert!(jobs.iter().all(|job| job.get("ids").is_none()));
    assert_eq!(jobs[101]["id"], "run");
    assert_eq!(jobs[101]["errors"], json!([]));
}

#[test]
fn call_list_filters_dates_and_deal_without_exposing_foreign_rows() {
    let mut f = Fixture::new();
    f.cfg["call_records"] = json!({"keep_months":1,"purge_day":10});
    let (status, data) = f.request(2, "/api/calls", &[]);
    assert_eq!(status, 200);
    assert_eq!(data["date_from"], "2026-03-01");
    assert_eq!(data["date_to"], "2026-03-31");
    assert_eq!(data["keep_from"], "2026-01-01");
    assert_eq!(data["calls"].as_array().unwrap().len(), 1);
    assert_eq!(data["employees"].as_array().unwrap().len(), 1);
    assert!(data["download"].is_null());
    let row = &data["calls"][0];
    assert_eq!(row["can_rate"], true);
    assert_eq!(row["can_listen"], true);
    assert!(row.get("listens").is_none());
    assert_eq!(row["deals"], json!([123, 13]));
    assert_eq!(row["audio"], "ready");
    assert_eq!(row["transcript"], "ready");
    assert_eq!(row["emp_name"], "Сотрудник");
    assert_eq!(
        row["emp_url"],
        "https://crm.example.invalid/company/personal/user/3/"
    );
    assert_eq!(
        row["analysis"],
        json!({"call_type":"sales","offer":true,"agreement":false,
        "summary":"Тест и А","secretary":0,"secretary_manual":true})
    );
    let (_, team) = f.request(1, "/api/calls", &[("all", "1")]);
    assert_eq!(team["calls"].as_array().unwrap().len(), 3);
    assert_eq!(team["calls"][1]["transcript"], "error");
    assert_eq!(team["calls"][1]["audio"], "pending");
    assert_eq!(
        team["calls"][2]["url"],
        "https://crm.example.invalid/crm/activity/?id=120"
    );
    assert_eq!(team["employees"].as_array().unwrap().len(), 2);
    assert_eq!(
        f.request(1, "/api/calls", &[("login", "other")]),
        (400, json!({"error":"Сотрудник не найден"}))
    );
    let (_, deal) = f.request(
        0,
        "/api/calls",
        &[("deal", " 0123 "), ("date_from", "2026-03-20")],
    );
    assert!(deal["date_from"].is_null() && deal["date_to"].is_null());
    assert_eq!(deal["deal"], 123);
    assert_eq!(deal["calls"].as_array().unwrap().len(), 2);
    assert_eq!(deal["employees"].as_array().unwrap().len(), 4);
    assert_eq!(deal["calls"][0]["can_rate"], false);
    assert_eq!(deal["calls"][0]["listens"], 0);
    assert_eq!(deal["download"]["running"], false);
    assert_eq!(f.request(0, "/api/calls", &[("deal", "a")]).0, 400);
    assert_eq!(
        f.request(
            0,
            "/api/calls",
            &[("date_from", "2026-04-01"), ("date_to", "2026-03-01")]
        )
        .0,
        400
    );
    assert_eq!(
        f.request(0, "/api/calls", &[("date_from", "20260304")]).1["calls"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}

#[test]
fn call_feedback_rechecks_and_listens_follow_each_permission_independently() {
    let mut f = Fixture::new();
    f.db.execute_batch(r#"
        INSERT INTO call_feedback VALUES
           ('call-a','basic',3,'notes','["tone"]','2026-03-01',2,NULL,NULL,NULL),
           ('call-a','admin',5,'other','[]','2026-03-02',1,NULL,NULL,NULL);
        INSERT INTO call_feedback_rechecks(id,record,author,revision,created,status,feedback,review,pii)
           VALUES('r1','call-a','basic',2,'2026-03-03','completed','{"comment":"notes"}',
              '{"findings":["[TEXT_1]"],"changed_fields":["tone"]}','{"[TEXT_1]":"corrected"}');
        INSERT INTO listen_log(result,record) VALUES('ok','call-a'),('read','call-a'),('ok','call-a');
    "#).unwrap();
    let manager = f.request(0, "/api/calls", &[("feedback", "pending")]).1;
    assert_eq!(manager["calls"].as_array().unwrap().len(), 1);
    let row = &manager["calls"][0];
    assert_eq!(row["listens"], 2);
    assert_eq!(row["feedback"].as_array().unwrap().len(), 2);
    assert_eq!(row["feedback"][0]["status"], "accepted");
    assert_eq!(row["feedback"][1]["status"], "pending");
    let employee = f.request(2, "/api/calls", &[]).1;
    let feedback = &employee["calls"][0]["feedback"];
    assert_eq!(feedback.as_array().unwrap().len(), 1);
    assert_eq!(feedback[0]["author_name"], "Сотрудник");
    assert_eq!(feedback[0]["rechecks"][0]["source_comment"], "notes");
    assert_eq!(feedback[0]["rechecks"][0]["findings"], json!(["corrected"]));
    assert_eq!(
        f.request(1, "/api/calls", &[]).1["calls"][0]["feedback"],
        json!([])
    );
    f.cfg["call_records"] = json!({"listen_own":false});
    let own = f.request(2, "/api/calls", &[]).1;
    assert_eq!(own["calls"].as_array().unwrap().len(), 1);
    let restricted = &own["calls"][0];
    assert_eq!(restricted["can_rate"], false);
    assert_eq!(restricted["can_listen"], false);
    assert_eq!(restricted["feedback"], json!([]));
    assert!(restricted["analysis"].is_null());
    f.db.execute(
        "UPDATE call_feedback SET resolved_at='2026-03-04' WHERE author='basic'",
        [],
    )
    .unwrap();
    assert_eq!(
        f.request(0, "/api/calls", &[("feedback", "pending")]).1["calls"],
        json!([])
    );
}

#[test]
fn same_timestamp_team_calls_keep_the_reference_query_order() {
    let f = Fixture::new();
    f.db.execute_batch(
        "CREATE INDEX ix_call_records ON call_records(emp,dt);
                        UPDATE call_records SET dt='2026-03-04T10:00:00' WHERE id='call-b';",
    )
    .unwrap();
    // The unjoined source query determines which equal-time rows appear first.
    let mut baseline =
        f.db.prepare(
            "SELECT * FROM call_records WHERE emp IN ('lead','basic')
                    AND dt>='2026-03-01' AND dt<='2026-03-31T23:59:59' ORDER BY dt DESC LIMIT 5000",
        )
        .unwrap();
    let expected: Vec<String> = baseline
        .query_map([], |r| r.get("id"))
        .unwrap()
        .collect::<rusqlite::Result<_>>()
        .unwrap();
    let (_, response) = f.request(1, "/api/calls", &[]);
    let returned: Vec<_> = response["calls"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| r["id"].as_str().unwrap())
        .collect();
    assert_eq!(returned, expected);
}

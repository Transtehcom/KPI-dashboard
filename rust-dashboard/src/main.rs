//! Standalone loopback entry point for the Rust migration.
mod bridge;
mod cache;
mod exports;
mod http;
#[cfg(test)]
#[path = "../tests/support/kpi_changes.rs"]
mod kpi_changes_test;
mod reports;

use crate::bridge::{lock, Pool, Settings};
use crate::cache::{Cache, Key};
use crate::http::{Assets, Input, Output};
use chrono::{DateTime, NaiveDateTime, Utc};
use rusqlite::{Connection, OpenFlags};
use serde_json::Value;
use std::collections::hash_map::DefaultHasher;
use std::env;
use std::fs;
use std::hash::{Hash, Hasher};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime};
use tiny_http::{Request, Server};
use ttk_dashboard::{access, metrics, money, personnel, telephony, workload, View};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
type Response = (Arc<Output>, &'static str);
fn plain(out: Output) -> Response {
    (Arc::new(out), "bypass")
}
fn reject(status: u16, reason: &str) -> Response {
    plain(Output::error(status, reason))
}
fn now() -> NaiveDateTime {
    DateTime::<Utc>::from(SystemTime::now()).naive_utc() + chrono::Duration::hours(5)
}
fn connect(path: &Path) -> Result<Connection> {
    let db = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_WRITE | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )?;
    db.busy_timeout(Duration::from_secs(12))?;
    // Map the local reporting snapshot on 64-bit hosts. SQLite faults pages in on demand.
    db.execute_batch(
        "PRAGMA cache_size=-32768;PRAGMA temp_store=MEMORY;PRAGMA mmap_size=2147483648;",
    )?;
    Ok(db)
}
fn revision(db: &Connection) -> Result<(i64, i64)> {
    Ok(db.query_row(
        "SELECT content_rev,staff_rev FROM ttk_rust_snapshot WHERE id=1",
        [],
        |r| Ok((r.get(0)?, r.get(1)?)),
    )?)
}

struct Runtime {
    port: u16,
    assets: Assets,
    personnel_script: Arc<Output>,
    rules: Value,
    cfg: Mutex<Arc<Value>>,
    access: Mutex<access::Access>,
    pool: Pool,
    responses: Mutex<Cache>,
    flights: Vec<Mutex<()>>,
}
impl Runtime {
    fn roster(&self, db: &Connection, revision: i64) -> Result<Arc<Value>> {
        let mut cfg = lock(&self.cfg);
        if cfg["staff_rev"].as_i64() != Some(revision) {
            *cfg = Arc::new(access::refresh_roster(db, &cfg)?);
        }
        Ok(cfg.clone())
    }
    fn process(&self, db: &Connection, r: &Input) -> Result<Response> {
        let (version, staff_rev) = revision(db)?;
        let cfg = self.roster(db, staff_rev)?;
        let stamp = now();
        let method = r.method.as_str();
        let path = r.path.as_str();
        if path == "/api/login" && method == "POST" {
            let (code, data, session) =
                lock(&self.access).login(db, &cfg, &r.body, &r.peer, stamp)?;
            let mut out = Output::json(code, data);
            if let Some(token) = session {
                out.header(
                    "Set-Cookie",
                    format!(
                        "{}={token}; HttpOnly; SameSite=Lax; Path=/",
                        http::cookie_name(self.port)
                    ),
                );
            }
            return Ok(plain(out));
        }
        if path == "/api/logout" && method == "POST" {
            let (code, data) = lock(&self.access).logout(db, &r.token)?;
            lock(&self.responses).clear();
            let mut out = Output::json(code, data);
            out.header(
                "Set-Cookie",
                format!("{}=; Max-Age=0; Path=/", http::cookie_name(self.port)),
            );
            return Ok(plain(out));
        }
        let Some(me) = access::session_user(db, &cfg, &r.token, stamp)? else {
            if method == "GET" && http::panel_page(path) {
                let mut out = Output::data(303, "text/plain", vec![]);
                out.header("Location", "/#sellbird".into());
                return Ok(plain(out));
            }
            return Ok(reject(401, "Требуется вход"));
        };
        let v = View {
            db,
            cfg: &cfg,
            rules: &self.rules,
            me: &me,
            q: &r.q,
            body: &r.body,
            now: stamp,
            method,
            path,
        };
        if let Some((code, data)) = access::authorize(&v) {
            return Ok(plain(Output::json(code, data)));
        }
        if method == "POST"
            && (path.starts_with("/api/personnel/hh/")
                || path == "/api/money" && r.body["action"] == "refresh"
                || include_str!("../offline-posts.txt")
                    .lines()
                    .any(|blocked| blocked == path))
        {
            return Ok(reject(
                409,
                "На локальном стенде внешние действия отключены. Рабочие данные не меняются.",
            ));
        }
        let reply = self.dispatch(&v, r, (version, staff_rev))?;
        // A second tab may revoke the grant while a report, file or audio chunk is being prepared.
        if method == "GET"
            && (revision(db)?.1 != staff_rev
                || access::session_user(db, &cfg, &r.token, now())?.as_ref() != Some(&me))
        {
            return Ok(reject(403, "Доступ изменился. Обновите страницу."));
        }
        Ok(reply)
    }
    fn dispatch(
        &self,
        v: &View<'_>,
        r: &Input,
        (version, staff_rev): (i64, i64),
    ) -> Result<Response> {
        let View {
            method,
            path,
            db,
            me,
            now: stamp,
            ..
        } = *v;
        if let Some(reply) = lock(&self.access).respond(v, &r.token) {
            let (code, data) = reply?;
            return Ok(plain(Output::json(code, data)));
        }
        // This bundle is common to authorized viewers, but is never a public asset.
        if path == "/api/personnel/app.js" && method == "GET" {
            return Ok((self.personnel_script.clone(), "static"));
        }
        let keep =
            cache::cacheable(method, path) && !v.q.contains_key("refresh") && r.url.len() < 4096;
        let key = Key::new(
            me["login"].as_str().ok_or("no user")?,
            &r.url,
            version,
            stamp.and_utc().timestamp() / 30,
        );
        let _flight = if keep {
            let mut hash = DefaultHasher::new();
            key.hash(&mut hash);
            let held = lock(&self.flights[hash.finish() as usize % self.flights.len()]);
            if let Some(hit) = lock(&self.responses).get(&key) {
                if revision(db)? == (version, staff_rev) {
                    return Ok((hit, "hit"));
                }
            }
            Some(held)
        } else {
            None
        };
        if let Some(result) =
            telephony::audio(v, &r.peer, r.headers.get("Range").map(String::as_str))
        {
            let (code, headers, bytes) = result?;
            let mut out = Output::data(code, "application/octet-stream", bytes);
            for (name, value) in headers {
                if !matches!(
                    name.to_ascii_lowercase().as_str(),
                    "content-length" | "x-content-type-options"
                ) {
                    out.header(&name, value);
                }
            }
            return Ok(plain(out));
        }
        if method == "GET" && matches!(path, "/api/supplier-directory.xlsx" | "/api/carriers.xlsx")
        {
            return Ok(plain(reports::export(v)?));
        }
        let native = workload::respond(v)
            .or_else(|| metrics::respond(v))
            .or_else(|| money::respond(v))
            .or_else(|| personnel::respond(v))
            .or_else(|| telephony::respond(v, &r.peer))
            .or_else(|| ttk_dashboard::sales_edits::respond(v))
            .or_else(|| ttk_dashboard::employee::records(v))
            .or_else(|| ttk_dashboard::offline::respond(v))
            .or_else(|| reports::respond(v, &r.token));
        let out = match native {
            Some(result) => {
                let (status, body) = result?;
                Output::json(status, body)
            }
            None => self.pool.respond(r)?,
        };
        if !db.is_autocommit() {
            db.execute_batch("ROLLBACK")?;
            return Err("unexpected open transaction".into());
        }
        let after = revision(db)?;
        let out = Arc::new(out);
        if keep && after == (version, staff_rev) {
            // Serialize publication with cache clearing on logout, including long reads.
            let mut responses = lock(&self.responses);
            if access::session_user(db, v.cfg, &r.token, now())?.as_ref() == Some(me) {
                responses.put(key, out.clone());
            }
        }
        if method != "GET" && after.0 != version {
            lock(&self.responses).clear();
        }
        Ok((out, if keep { "miss" } else { "bypass" }))
    }
    fn serve(&self, db: &Connection, mut r: Request) {
        let response = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            if !http::validate(&r, self.port) {
                return reject(403, "Недопустимый источник запроса");
            }
            let path = r.url().split('?').next().unwrap_or("");
            if r.method().as_str() == "GET" {
                if let Some(asset) = self.assets.get(path) {
                    return (asset.clone(), "static");
                }
            }
            if !(path.starts_with("/api/") || path == "/sellbird" || path.starts_with("/sellbird/"))
            {
                return reject(404, "Не найдено");
            }
            if !matches!(r.method().as_str(), "GET" | "POST")
                && !(path.starts_with("/sellbird/") && r.method().as_str() == "DELETE")
            {
                return reject(405, "Метод недоступен");
            }
            let input = match Input::read(&mut r, self.port) {
                Ok(i) => i,
                Err(out) => return plain(out),
            };
            match self.process(db, &input) {
                Ok(result) => result,
                Err(_) => {
                    if !db.is_autocommit() {
                        let _ = db.execute_batch("ROLLBACK");
                    }
                    eprintln!("Request failed in local handler, no automatic replay");
                    reject(500, "Ошибка сервера")
                }
            }
        }));
        let (out, cache) = response.unwrap_or_else(|_| {
            if !db.is_autocommit() {
                let _ = db.execute_batch("ROLLBACK");
            }
            reject(500, "Ошибка сервера")
        });
        let _ = out.send(r, cache);
    }
}

fn run() -> Result<()> {
    // Windows SQLite must be initialized before rusqlite checks thread safety.
    if unsafe { rusqlite::ffi::sqlite3_initialize() } != rusqlite::ffi::SQLITE_OK {
        return Err("SQLite initialization".into());
    }
    let mut args = env::args_os().skip(1);
    let mut root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .to_path_buf();
    let mut python = PathBuf::from("python");
    let mut data = None;
    let mut port = 18786u16;
    let mut native_only = false;
    let mut use_dll = true;
    while let Some(k) = args.next() {
        match k.to_str(){
            Some("--data")=>data=Some(PathBuf::from(args.next().ok_or("--data requires a path")?)),
            Some("--root")=>root=PathBuf::from(args.next().ok_or("missing root")?),
            Some("--python")=>python=PathBuf::from(args.next().ok_or("missing interpreter")?),
            Some("--port")=>port=args.next().ok_or("missing port")?.to_string_lossy().parse()?,
            Some("--native-only")=>native_only=true,
            Some("--reference-kpi")=>use_dll=false,
            _=>return Err("Usage: ttk-dashboard --data SNAPSHOT [--root PROJECT] [--port 18786] [--python PATH] [--native-only]".into())
        }
    }
    let root = root.canonicalize()?;
    let data = data
        .ok_or("Specify an isolated --data directory")?
        .canonicalize()?;
    let db_path = data.join("dashboard.sqlite").canonicalize()?;
    if db_path.parent() != Some(&data) || data.starts_with(root.join("web")) {
        return Err("unsafe snapshot".into());
    }
    let cfg: Value = serde_json::from_slice(&fs::read(data.join("roster.json"))?)?;
    let db = connect(&db_path)?;
    let captured: String = db.query_row(
        "SELECT captured_at FROM ttk_rust_snapshot WHERE id=1",
        [],
        |r| r.get(0),
    )?;
    if cfg["test_snapshot"] != 1
        || cfg["captured_at"] != captured
        || cfg["sellbird_drafts_only"] != true
    {
        return Err("Snapshot and roster do not match".into());
    }
    let rules = serde_json::from_slice(&fs::read(root.join("kpi_rules.json"))?)?;
    let assets = Assets::load(&root.join("web"))?;
    let mut personnel_script = Output::data(
        200,
        "text/javascript; charset=utf-8",
        personnel::app_script()?,
    );
    personnel_script.header("Cross-Origin-Resource-Policy", "same-origin".into());
    let server = Arc::new(Server::http(("127.0.0.1", port))?);
    port = server.server_addr().to_ip().ok_or("address")?.port();
    let dll = if use_dll && !native_only {
        let path = env::current_exe()?.with_file_name(format!(
            "{}ttk_dashboard{}",
            env::consts::DLL_PREFIX,
            env::consts::DLL_SUFFIX
        ));
        if !path.is_file() {
            return Err("Build both the executable and the KPI library".into());
        }
        Some(path)
    } else {
        None
    };
    let pool = Pool::new(Settings {
        python,
        root,
        data,
        port,
        native_only,
        dll,
    });
    // Resolve employees and absences at startup. Legacy workers start on first use only.
    let cfg = access::refresh_roster(&db, &cfg)?;
    let runtime = Arc::new(Runtime {
        port,
        assets,
        personnel_script: Arc::new(personnel_script),
        rules,
        cfg: Mutex::new(Arc::new(cfg)),
        access: Mutex::default(),
        pool,
        responses: Mutex::new(Cache::new(128 * 1024 * 1024)),
        flights: (0..97).map(|_| Mutex::new(())).collect(),
    });
    let mut threads = Vec::new();
    for _ in 0..8 {
        let (state, http, conn) = (runtime.clone(), server.clone(), connect(&db_path)?);
        threads.push(std::thread::spawn(move || {
            for request in http.incoming_requests() {
                state.serve(&conn, request);
            }
        }));
    }
    println!("READY http://127.0.0.1:{port}");
    std::io::stdout().flush()?;
    for t in threads {
        let _ = t.join();
    }
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("TTK: {e}");
        std::process::exit(1)
    }
}

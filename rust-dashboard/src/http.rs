//! Local HTTP contract. All UI files come verbatim from the application's web/ tree.
use flate2::{write::GzEncoder, Compression};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::io::{self, Cursor, Write};
use std::path::Path;
use std::sync::Arc;
use tiny_http::{Header, Request, Response, StatusCode};

const PAGE_HEAD: &str = concat!(
    r#"<!doctype html><html lang="ru"><head><meta charset="utf-8">"#,
    r#"<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">"#,
    r#"<link rel="icon" type="image/png" href="/assets/favicon.png"><link rel="icon" href="/assets/favicon.ico" sizes="any">"#,
    r#"<link rel="apple-touch-icon" href="/assets/icon-180.png"></head><body>"#
);
pub const JSON: &str = "application/json; charset=utf-8";

pub struct Output {
    pub status: u16,
    pub headers: Vec<(String, String)>,
    pub plain: Arc<[u8]>,
    pub compressed: Option<Arc<[u8]>>,
    pub origin: &'static str,
}

impl Output {
    pub fn data(status: u16, mime: &str, data: Vec<u8>) -> Self {
        let mut compressed = None;
        if data.len() >= 1024
            && (mime.starts_with("text/")
                || mime.starts_with("application/json")
                || mime == "image/svg+xml")
        {
            let mut gzip = GzEncoder::new(Vec::new(), Compression::fast());
            if gzip.write_all(&data).is_ok() {
                if let Ok(bytes) = gzip.finish() {
                    if bytes.len() < data.len() {
                        compressed = Some(bytes.into());
                    }
                }
            }
        }
        Self {
            status,
            headers: vec![
                ("Content-Type".into(), mime.into()),
                ("Cache-Control".into(), "no-store".into()),
            ],
            plain: data.into(),
            compressed,
            origin: "rust",
        }
    }
    pub fn json(status: u16, data: Value) -> Self {
        Self::data(
            status,
            JSON,
            serde_json::to_vec(&data).expect("serializable JSON"),
        )
    }
    pub fn error(status: u16, message: &str) -> Self {
        Self::json(status, json!({"error":message}))
    }
    pub fn header(&mut self, key: &str, value: String) {
        self.headers.retain(|(k, _)| !k.eq_ignore_ascii_case(key));
        self.headers.push((key.into(), value));
    }
    pub fn size(&self) -> usize {
        self.plain.len() + self.compressed.as_ref().map_or(0, |x| x.len())
    }
    pub fn send(&self, r: Request, cache: &str) -> io::Result<()> {
        let header = |key| header(&r, key).unwrap_or_default();
        let gzip = gzip_accepted(header("Accept-Encoding")) && self.compressed.is_some();
        let body = if gzip {
            self.compressed.as_ref().unwrap().clone()
        } else {
            self.plain.clone()
        };
        let none_match = header("If-None-Match");
        let not_modified = self.headers.iter().any(|(k, v)| {
            k == "ETag"
                && none_match
                    .split(',')
                    .map(str::trim)
                    .any(|s| s == "*" || s == v)
        });
        let code = if not_modified { 304 } else { self.status };
        let body = if not_modified {
            Arc::<[u8]>::from([])
        } else {
            body
        };
        let length = body.len();
        let mut response = Response::new(
            StatusCode(code),
            vec![],
            Cursor::new(body),
            Some(length),
            None,
        );
        let mut add = |key: &str, val: &str| {
            if !val.contains(['\r', '\n']) {
                if let Ok(h) = Header::from_bytes(key.as_bytes(), val.as_bytes()) {
                    response.add_header(h);
                }
            }
        };
        for (k, v) in &self.headers {
            add(k, v);
        }
        add("Vary", "Accept-Encoding");
        add("X-Content-Type-Options", "nosniff");
        add("Referrer-Policy", "no-referrer");
        add("X-Frame-Options", "SAMEORIGIN");
        add("X-TTK-Engine", self.origin);
        add("X-TTK-Cache", cache);
        if gzip && !not_modified {
            add("Content-Encoding", "gzip");
        }
        r.respond(response)
    }
}

fn gzip_accepted(header: &str) -> bool {
    let (mut explicit, mut any) = (None, false);
    for part in header.split(',') {
        let mut parts = part.trim().split(';');
        let name = parts.next().unwrap_or("").trim();
        let allowed = parts
            .filter_map(|v| v.trim().split_once('='))
            .find(|(k, _)| k.eq_ignore_ascii_case("q"))
            .map_or(true, |(_, v)| v.trim().parse::<f64>().unwrap_or(0.0) > 0.0);
        if name.eq_ignore_ascii_case("gzip") {
            explicit = Some(allowed);
        }
        if name == "*" {
            any = allowed;
        }
    }
    explicit.unwrap_or(any)
}

pub fn header<'a>(r: &'a Request, k: &'static str) -> Option<&'a str> {
    r.headers()
        .iter()
        .find(|h| h.field.equiv(k))
        .map(|h| h.value.as_str())
}

fn same_site(host: &str, origin: Option<&str>, port: u16) -> bool {
    (host == format!("127.0.0.1:{port}") || host == format!("localhost:{port}"))
        && origin.is_none_or(|o| o == format!("http://{host}"))
}

pub fn panel_page(path: &str) -> bool {
    let path = path.strip_suffix('/').unwrap_or(path);
    path == "/sellbird"
        || path.strip_prefix("/sellbird/").is_some_and(|id| {
            id.len() == 32
                && id
                    .bytes()
                    .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        })
}
fn parse_length(value: &str, limit: usize) -> Result<usize, u16> {
    let value = value.trim();
    if value.is_empty() || !value.bytes().all(|c| c.is_ascii_digit()) {
        return Err(400);
    }
    let n = value.parse::<usize>().map_err(|_| 413u16)?;
    if n > limit {
        return Err(413);
    }
    Ok(n)
}

pub fn validate(r: &Request, port: u16) -> bool {
    let host = header(r, "Host").unwrap_or("");
    if r.headers().iter().filter(|h| h.field.equiv("Host")).count() != 1
        || r.headers()
            .iter()
            .filter(|h| h.field.equiv("Origin"))
            .count()
            > 1
        || !same_site(host, header(r, "Origin"), port)
    {
        return false;
    }
    let target = r.url().split('?').next().unwrap_or_default();
    let panel = target == "/sellbird" || target.starts_with("/sellbird/");
    if panel && r.method().as_str() != "GET" && header(r, "Origin").is_none() {
        return false;
    }
    if panel || target.starts_with("/api/") || r.method().as_str() != "GET" {
        if let Some(site) = header(r, "Sec-Fetch-Site") {
            if !matches!(site, "none" | "same-origin") {
                return false;
            }
        }
    }
    true
}

pub struct Assets(HashMap<String, Arc<Output>>);
impl Assets {
    fn resource(mime: &str, data: Vec<u8>, html: bool) -> Arc<Output> {
        let etag = format!("W/\"{:x}\"", Sha256::digest(&data));
        let mut value = Output::data(200, mime, data);
        value.header("ETag", etag);
        value.header(
            "Cache-Control",
            if html {
                "no-cache"
            } else {
                "public, max-age=86400"
            }
            .into(),
        );
        Arc::new(value)
    }
    pub fn load(web: &Path) -> io::Result<Self> {
        let mut files = HashMap::new();
        let mut html = PAGE_HEAD.as_bytes().to_vec();
        html.extend(fs::read(web.join("index.html"))?);
        html.extend_from_slice(b"</body></html>");
        let index = Self::resource("text/html; charset=utf-8", html, true);
        files.insert("/".to_string(), index.clone());
        files.insert("/index.html".to_string(), index);
        for f in fs::read_dir(web.join("assets"))? {
            let e = f?;
            if !e.file_type()?.is_file() {
                continue;
            }
            let path = e.path();
            let mime = match path.extension().and_then(|x| x.to_str()) {
                Some("png") => "image/png",
                Some("ico") => "image/x-icon",
                Some("woff2") => "font/woff2",
                Some("svg") => "image/svg+xml",
                Some("js") => "text/javascript; charset=utf-8",
                Some("css") => "text/css; charset=utf-8",
                _ => continue,
            };
            files.insert(
                format!("/assets/{}", e.file_name().to_string_lossy()),
                Self::resource(mime, fs::read(path)?, false),
            );
        }
        Ok(Self(files))
    }
    pub fn get(&self, path: &str) -> Option<&Arc<Output>> {
        self.0.get(path)
    }
}

pub struct Input {
    pub url: String,
    pub path: String,
    pub method: String,
    pub peer: String,
    pub token: String,
    pub q: HashMap<String, String>,
    pub body: Value,
    pub raw: Vec<u8>,
    pub headers: HashMap<String, String>,
}

fn limit(path: &str) -> (usize, &'static str) {
    match path {
        "/api/personnel" => (8 * 1024 * 1024, "Размер набора статистики превышает 8 МБ."),
        "/api/staff/workmail" => (4096, "Неверный размер запроса подключения почты."),
        "/api/help" => (14_000_000, "Общий размер скриншотов — до 10 МБ."),
        "/api/gpt-voice" => (14_000_000, "Размер аудиозаписи превышает 10 МБ"),
        "/api/gpt-upload" => (
            14_000_000,
            "Размер запроса загрузки превышает лимит 10 МБ для изображения",
        ),
        _ if path.starts_with("/api/personnel/hh/") => (8192, "Слишком длинный запрос hh.ru."),
        _ if path.starts_with("/sellbird/") => (8 * 1024 * 1024, "Размер запроса превышает 8 МБ"),
        _ => (1024 * 1024, "Размер запроса превышает 1 МБ"),
    }
}

pub fn cookie_name(port: u16) -> String {
    format!("kpi_rust_{port}")
}

impl Input {
    pub fn read(r: &mut Request, port: u16) -> Result<Self, Output> {
        use std::io::Read;
        let method = r.method().as_str().to_string();
        let url = r.url().to_string();
        let (path, query) = url.split_once('?').unwrap_or((&url, ""));
        if url.len() > 64 * 1024 {
            return Err(Output::error(414, "Слишком длинный адрес"));
        }
        let mut q = HashMap::new();
        for (k, v) in form_urlencoded::parse(query.as_bytes()) {
            if !v.is_empty() {
                q.entry(k.into_owned()).or_insert_with(|| v.into_owned());
            }
        }
        let headers: HashMap<_, _> = [
            "Content-Type",
            "Range",
            "Sec-Fetch-Site",
            "Accept",
            "Origin",
        ]
        .iter()
        .filter_map(|&k| header(r, k).map(|v| (k.to_owned(), v.to_owned())))
        .collect();
        let name = cookie_name(port);
        let token = header(r, "Cookie")
            .unwrap_or("")
            .split(';')
            .filter_map(|kv| kv.trim().split_once('='))
            .find_map(|(k, v)| {
                (k == name
                    && v.len() <= 128
                    && v.bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c)))
                .then_some(v)
            })
            .unwrap_or("")
            .to_owned();
        let mut raw = Vec::new();
        let mut body = json!({});
        if matches!(method.as_str(), "POST" | "DELETE") {
            let count = |key| r.headers().iter().filter(|h| h.field.equiv(key)).count();
            if count("Content-Length") > 1 || count("Transfer-Encoding") > 0 {
                return Err(Output::error(400, "Некорректный размер запроса"));
            }
            let (max, msg) = limit(path);
            let n = match header(r, "Content-Length") {
                None if method == "POST" => {
                    return Err(Output::error(411, "Укажите Content-Length"))
                }
                None => 0,
                Some(length) => parse_length(length, max).map_err(|code| {
                    Output::error(
                        code,
                        if code == 413 {
                            msg
                        } else {
                            "Некорректный размер запроса"
                        },
                    )
                })?,
            };
            if n != r.body_length().unwrap_or_default() {
                return Err(Output::error(400, "Некорректный размер запроса"));
            }
            if n > 0 {
                let json_type = count("Content-Type") == 1
                    && headers.get("Content-Type").is_some_and(|s| {
                        s.split(';')
                            .next()
                            .unwrap_or("")
                            .trim()
                            .eq_ignore_ascii_case("application/json")
                    });
                if !json_type && !path.starts_with("/sellbird/") {
                    return Err(Output::error(415, "Ожидается JSON"));
                }
                r.as_reader()
                    .take(n as u64)
                    .read_to_end(&mut raw)
                    .map_err(|_| Output::error(400, "Тело запроса получено не полностью"))?;
                if raw.len() != n {
                    return Err(Output::error(400, "Тело запроса получено не полностью"));
                }
                if !path.starts_with("/sellbird/") {
                    body = serde_json::from_slice::<Value>(&raw)
                        .ok()
                        .filter(|v| v.is_object())
                        .ok_or_else(|| Output::error(400, "Некорректный JSON"))?;
                }
            } else if method == "POST" && max != 1024 * 1024 && !path.starts_with("/sellbird/") {
                return Err(Output::error(400, "Пустой запрос"));
            }
        }
        let peer = r
            .remote_addr()
            .map(|x| x.ip().to_string())
            .unwrap_or_default();
        Ok(Self {
            path: path.to_string(),
            method,
            url,
            peer,
            token,
            headers,
            q,
            body,
            raw,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn length_checks_reject_malformed_or_oversize_values() {
        for input in ["", "+1", "-1", "x", "0 1"] {
            assert_eq!(parse_length(input, 100), Err(400));
        }
        assert_eq!(parse_length("000000000000100", 100), Ok(100));
        assert_eq!(parse_length("0", 100), Ok(0));
        assert_eq!(parse_length("101", 100), Err(413));
        assert_eq!(parse_length(&"9".repeat(90), 100), Err(413));
    }

    #[test]
    fn exact_current_markup_and_no_private_files() {
        let web = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .unwrap()
            .join("web");
        let assets = Assets::load(&web).unwrap();
        let html = &assets.get("/").unwrap().plain;
        assert!(html.starts_with(b"<!doctype html><html lang=\"ru\">"));
        assert!(html.ends_with(b"</body></html>"));
        assert_eq!(
            &html[PAGE_HEAD.len()..html.len() - 14],
            fs::read(web.join("index.html")).unwrap()
        );
        for path in [
            "/preview.html",
            "/assets/../config.json",
            "/assets/favicon.png/secret",
            "/data/snapshot.json",
            "/routecheck/",
        ] {
            assert!(assets.get(path).is_none());
        }
        let font = assets
            .get("/assets/oswald-cyrillic-600-normal.woff2")
            .unwrap();
        assert_eq!(
            font.plain.as_ref(),
            fs::read(web.join("assets/oswald-cyrillic-600-normal.woff2")).unwrap()
        );
    }

    #[test]
    fn encoding_negotiation_and_explicit_rejection() {
        assert!(gzip_accepted("br, gzip, deflate"));
        assert!(gzip_accepted("Gzip;q=0.1"));
        assert!(!gzip_accepted("gzip;q=0, *"));
        assert!(!gzip_accepted("gzip;q=N/A"));
        assert!(!gzip_accepted("br"));
        let doc = Output::json(200, json!({"report":"проверка".repeat(1500)}));
        assert!(doc.compressed.as_ref().unwrap().len() < doc.plain.len());
    }

    #[test]
    fn user_host_and_origin_must_be_local() {
        assert!(same_site("127.0.0.1:18786", None, 18786));
        assert!(same_site(
            "localhost:18786",
            Some("http://localhost:18786"),
            18786
        ));
        assert!(!same_site("example.test:18786", None, 18786));
        assert!(!same_site(
            "127.0.0.1:18786",
            Some("http://localhost:18786"),
            18786
        ));
        assert!(!same_site(
            "127.0.0.1:18786",
            Some("http://127.0.0.1:8081"),
            18786
        ));
    }
}

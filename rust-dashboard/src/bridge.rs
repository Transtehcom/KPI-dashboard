//! Ownership of the compatibility processes is tied to this server.
//! There is no second network port. A request is never replayed after an I/O failure.
use crate::http::{Input, Output, JSON};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::{Mutex, MutexGuard};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
#[derive(Deserialize)]
struct Header {
    size: usize,
    status: u16,
    headers: HashMap<String, String>,
}

#[derive(Clone)]
pub struct Settings {
    pub python: PathBuf,
    pub root: PathBuf,
    pub data: PathBuf,
    pub port: u16,
    pub native_only: bool,
    pub dll: Option<PathBuf>,
}

struct Channel {
    child: Child,
    source: BufReader<ChildStdout>,
    sink: ChildStdin,
}

impl Channel {
    fn spawn(settings: &Settings) -> Result<Self> {
        if settings.native_only {
            return Err("native-only server".into());
        }
        let mut cmd = Command::new(&settings.python);
        cmd.arg("-I")
            .arg("-B")
            .arg("-u")
            .arg(settings.root.join("rust-dashboard/compat.py"))
            .arg("--root")
            .arg(&settings.data)
            .current_dir(settings.root.join("rust-dashboard"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        if let Some(dll) = &settings.dll {
            cmd.arg("--dll").arg(dll);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = cmd.spawn()?;
        let source = BufReader::new(child.stdout.take().ok_or("missing output pipe")?);
        let sink = child.stdin.take().ok_or("missing input pipe")?;
        Ok(Self {
            child,
            source,
            sink,
        })
    }
    fn exchange(&mut self, mut data: Value, body: &[u8]) -> Result<(Header, Vec<u8>)> {
        data["size"] = body.len().into();
        let meta = serde_json::to_vec(&data)?;
        if meta.len() >= (1 << 18) - 1 {
            return Err("frame too long".into());
        }
        self.sink.write_all(&meta)?;
        self.sink.write_all(b"\n")?;
        self.sink.write_all(body)?;
        self.sink.flush()?;
        let mut frame = Vec::new();
        (&mut self.source)
            .take(131072)
            .read_until(b'\n', &mut frame)?;
        if frame.last() != Some(&b'\n') {
            return Err("incomplete frame".into());
        }
        let info: Header = serde_json::from_slice(&frame)?;
        if info.size > 128 * 1024 * 1024 || !(100..=599).contains(&info.status) {
            return Err("invalid compatibility response".into());
        }
        let mut content = vec![0; info.size];
        self.source.read_exact(&mut content)?;
        Ok((info, content))
    }
}
impl Drop for Channel {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

pub struct Pool {
    settings: Settings,
    workers: Vec<Mutex<Option<Channel>>>,
}
pub fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}
impl Pool {
    pub fn new(settings: Settings) -> Self {
        Self {
            settings,
            workers: (0..3).map(|_| Mutex::new(None)).collect(),
        }
    }
    pub fn native_only(&self) -> bool {
        self.settings.native_only
    }
    fn call(&self, lane: usize, meta: Value, body: &[u8]) -> Result<(Header, Vec<u8>)> {
        let mut current = lock(&self.workers[lane]);
        if current.is_none() {
            *current = Some(Channel::spawn(&self.settings)?);
        }
        let reply = current
            .as_mut()
            .expect("started worker")
            .exchange(meta, body);
        if reply.is_err() {
            *current = None;
        }
        reply
    }
    pub fn respond(&self, input: &Input) -> Result<Output> {
        if self.native_only() {
            return Ok(Output::error(
                501,
                "Обработчик пока доступен только в режиме совместимости.",
            ));
        }
        let path = input.path.as_str();
        let personal = path == "/sellbird" || path.starts_with("/sellbird/");
        let kpi = matches!(
            path,
            "/api/employee" | "/api/employee-trend" | "/api/overview" | "/api/kpi-records"
        );
        let lane = if kpi {
            1
        } else if personal || path.starts_with("/api/gpt-") || path.starts_with("/api/operations") {
            2
        } else {
            0
        };
        let meta = json!({"method":input.method,"path":if personal{&input.url}else{&input.path},
            "query":input.q,"port":self.settings.port,"token":input.token,"headers":input.headers});
        let (header, buf) = self.call(lane, meta, &input.raw)?;
        let mime = header
            .headers
            .get("Content-Type")
            .map(String::as_str)
            .unwrap_or(JSON);
        let mut out = Output::data(header.status, mime, buf);
        out.origin = if kpi
            && self.settings.dll.is_some()
            && self
                .settings
                .dll
                .as_ref()
                .is_some_and(|p| Path::new(p).exists())
        {
            "rust-kpi+python"
        } else {
            "python"
        };
        for (k, v) in header.headers {
            if matches!(
                k.to_ascii_lowercase().as_str(),
                "content-type"
                    | "content-range"
                    | "accept-ranges"
                    | "cross-origin-resource-policy"
                    | "cross-origin-opener-policy"
                    | "content-security-policy"
                    | "content-disposition"
                    | "location"
                    | "etag"
            ) {
                out.header(&k, v);
            }
        }
        Ok(out)
    }
}

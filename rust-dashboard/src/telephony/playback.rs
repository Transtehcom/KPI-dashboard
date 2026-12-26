//! Byte serving from the configured recording directory only. This module
//! never downloads a missing file and opens existing files read-only.
use super::*;
use std::fs::{File, Metadata, OpenOptions};
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

fn mime(path: &Path) -> Option<&'static str> {
    Some(
        match path.extension()?.to_str()?.to_ascii_lowercase().as_str() {
            "mp3" | "mpga" | "amr" | "gsm" | "dat" => "audio/mpeg",
            "wav" => "audio/wav",
            "ogg" | "oga" | "opus" => "audio/ogg",
            "m4a" => "audio/mp4",
            "mp4" => "video/mp4",
            "webm" => "video/webm",
            "aac" => "audio/vnd.dlna.adts",
            "aiff" | "aif" => "audio/aiff",
            "flac" => "audio/x-flac",
            "wma" => "audio/x-ms-wma",
            "mka" => "audio/x-matroska",
            "mpeg" => "video/mpeg",
            _ => return None,
        },
    )
}

fn redirected(metadata: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x400;
        if metadata.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return true;
        }
    }
    metadata.file_type().is_symlink()
}

fn component_ok(part: &str) -> bool {
    if part.is_empty() || part.ends_with(['.', ' ']) || part.contains([':', '\0']) {
        return false;
    }
    let base = part
        .split('.')
        .next()
        .unwrap_or_default()
        .trim_end()
        .to_ascii_uppercase();
    !matches!(
        base.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) && !["COM", "LPT"].iter().any(|prefix| {
        base.strip_prefix(prefix)
            .is_some_and(|suffix| suffix.len() == 1 && suffix.as_bytes()[0].is_ascii_digit())
    })
}

fn open(cfg: &Value, relative: &str) -> Option<(File, &'static str)> {
    let source = Path::new(cfg["call_records"]["dir"].as_str()?);
    if !source.is_absolute() || !relative.split(['/', '\\']).all(component_ok) {
        return None;
    }
    let root = source.canonicalize().ok()?;
    if !root.is_dir() {
        return None;
    }
    let mut path = root.clone();
    for part in relative.split(['/', '\\']) {
        path.push(part);
        if redirected(&path.symlink_metadata().ok()?) {
            return None;
        }
    }
    let path = path.canonicalize().ok()?;
    if !path.starts_with(&root) || !path.is_file() {
        return None;
    }
    let mime = mime(&path)?;
    let mut options = OpenOptions::new();
    options.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_OPEN_REPARSE_POINT: u32 = 0x0020_0000;
        options.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    let file = options.open(path).ok()?;
    let metadata = file.metadata().ok()?;
    if redirected(&metadata) || !metadata.is_file() {
        return None;
    }
    Some((file, mime))
}

fn number(text: &str) -> Option<u64> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    Some(text.parse().unwrap_or(u64::MAX))
}

/// Return the start offset and length of a single satisfiable range.
fn interval(range: &str, size: u64) -> Option<(u64, u64)> {
    if range.is_empty() {
        return Some((0, size));
    }
    let (begin, end) = range.trim().strip_prefix("bytes=")?.split_once('-')?;
    let last = size.checked_sub(1)?;
    let (begin, end) = if begin.is_empty() {
        (size.saturating_sub(number(end)?), last)
    } else {
        (
            number(begin)?,
            if end.is_empty() {
                last
            } else {
                number(end)?.min(last)
            },
        )
    };
    (begin <= end).then(|| (begin, end - begin + 1))
}

fn error((status, body): Response) -> Checked<AudioResponse> {
    let bytes = serde_json::to_vec(&body)?;
    Ok((
        status,
        vec![
            (
                "Content-Type".into(),
                "application/json; charset=utf-8".into(),
            ),
            ("Content-Length".into(), bytes.len().to_string()),
            ("Cache-Control".into(), "no-store".into()),
            ("X-Content-Type-Options".into(), "nosniff".into()),
        ],
        bytes,
    ))
}

pub(super) fn read(v: &View<'_>, ip: &str, range: Option<&str>) -> Checked<AudioResponse> {
    if let Some(denied) = access::authorize(v) {
        return error(denied);
    }
    let Some(call) = recording(v)? else {
        return error(message(404, "Запись не найдена"));
    };
    if !can_listen(v, call.owner.as_deref()) {
        journal::record(v, &call, ip, "denied")?;
        return error(message(403, "Нет прав на прослушивание этой записи"));
    }
    let Some((mut file, mime)) = call.file.as_deref().and_then(|path| open(v.cfg, path)) else {
        return error(message(
            404,
            "Запись ещё не скачана или удалена по сроку хранения",
        ));
    };
    let range = range.unwrap_or_default();
    if range.is_empty() || range.replace(' ', "").starts_with("bytes=0-") {
        journal::record(v, &call, ip, "ok")?;
    }
    let size = file.metadata()?.len();
    let Some((start, length)) = interval(range, size) else {
        return Ok((
            416,
            vec![
                ("Content-Range".into(), format!("bytes */{size}")),
                ("Content-Length".into(), "0".into()),
            ],
            vec![],
        ));
    };
    let mut headers = vec![
        ("Content-Type".into(), mime.to_owned()),
        ("Accept-Ranges".into(), "bytes".into()),
        ("Content-Length".into(), length.to_string()),
    ];
    if !range.is_empty() {
        headers.push((
            "Content-Range".into(),
            format!("bytes {start}-{}/{size}", start + length - 1),
        ));
    }
    headers.push(("Cache-Control".into(), "no-store".into()));
    headers.push(("X-Content-Type-Options".into(), "nosniff".into()));
    file.seek(SeekFrom::Start(start))?;
    let mut bytes = Vec::new();
    let length = usize::try_from(length)?;
    bytes.try_reserve_exact(length)?;
    bytes.resize(length, 0);
    file.read_exact(&mut bytes)?;
    Ok((if range.is_empty() { 200 } else { 206 }, headers, bytes))
}

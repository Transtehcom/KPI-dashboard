//! Bundle the existing local frontend. The caller must enforce the same
//! authorization as for /api/personnel before returning these bytes.
use serde::Serialize;
use serde_json::{ser::Formatter, Value};
use std::io::{self, Write};
use std::sync::LazyLock;

struct PythonJson;
impl Formatter for PythonJson {
    fn begin_array_value<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        if first {
            Ok(())
        } else {
            writer.write_all(b", ")
        }
    }
    fn begin_object_key<W: ?Sized + Write>(
        &mut self,
        writer: &mut W,
        first: bool,
    ) -> io::Result<()> {
        self.begin_array_value(writer, first)
    }
    fn begin_object_value<W: ?Sized + Write>(&mut self, writer: &mut W) -> io::Result<()> {
        writer.write_all(b": ")
    }
}

fn read(value: &str) -> String {
    value
        .trim_start_matches('\u{feff}')
        .replace("\r\n", "\n")
        .replace('\r', "\n")
}

fn assemble() -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let mut constants = serde_json::Map::new();
    for (name, raw) in [
        (
            "catalog",
            include_str!("../../../web/personnel/catalog.json"),
        ),
        (
            "sources",
            include_str!("../../../web/personnel/sources.json"),
        ),
        (
            "example",
            include_str!("../../../web/personnel/example.json"),
        ),
    ] {
        constants.insert(name.to_owned(), serde_json::from_str::<Value>(&read(raw))?);
    }
    constants.insert(
        "css".into(),
        read(include_str!("../../../web/personnel/personnel.css")).into(),
    );
    let mut encoded = Vec::new();
    constants.serialize(&mut serde_json::Serializer::with_formatter(
        &mut encoded,
        PythonJson,
    ))?;
    let code = read(include_str!("../../../web/personnel/app.js"))
        .replace(
            "/* HH_READER */",
            &read(include_str!("../../../web/personnel/reader.js")),
        )
        .replace(
            "/* HH_IMPORT */",
            &read(include_str!("../../../web/personnel/importer.js")),
        )
        .replace("/* HH_RESOURCES */", std::str::from_utf8(&encoded)?);
    Ok(code.into_bytes())
}

pub fn app_script() -> Result<Vec<u8>, String> {
    static SCRIPT: LazyLock<Result<Vec<u8>, String>> =
        LazyLock::new(|| assemble().map_err(|_| "Ошибка сервера".to_owned()));
    SCRIPT.clone()
}

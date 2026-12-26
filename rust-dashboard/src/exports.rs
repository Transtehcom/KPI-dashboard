//! Single-sheet XLSX exports. The caller supplies only the rows visible to the
//! current user. This writer never opens a database or resolves external links.
use serde_json::Value;
use std::borrow::Cow;
use std::collections::HashMap;
use std::fmt::Write as _;
use std::io::{BufWriter, Cursor, Write};
use std::sync::LazyLock;
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

const DIRECTORY: &str = "/api/supplier-directory.xlsx";
const CARRIERS: &str = "/api/carriers.xlsx";
const DISPLAY: [&str; 8] = [
    "Название",
    "Реквизит: ИНН",
    "Рабочий телефон",
    "Мобильный телефон",
    "Рабочий e-mail",
    "Корпоративный сайт",
    "Регион",
    "Теги отдела снабжения",
];
const CARRIER_HEADERS: [&str; 11] = [
    "Перевозчик",
    "Поручений",
    "Последнее поручение",
    "Дата поручения",
    "Маршрут последнего поручения",
    "ИНН",
    "Регион",
    "Рабочий телефон",
    "Мобильный телефон",
    "Рабочий e-mail",
    "Корпоративный сайт",
];
const CARRIER_WIDTHS: [usize; 11] = [42, 15, 25, 20, 65, 18, 32, 30, 30, 40, 38];

const CONTENT_TYPES: &str = r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"#;
const PACKAGE_LINKS: &str = r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"#;
const SHEET_LINKS: &str = r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"#;
const STYLES: &str = r#"<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><name val="Calibri"/><family val="2"/><color theme="1"/><sz val="11"/><scheme val="minor"/></font>
    <font><b val="1"/><color rgb="00FFFFFF"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="003F438D"/></patternFill></fill>
  </fills>
  <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="3">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1">
      <alignment vertical="top" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">
      <alignment vertical="top" wrapText="1"/>
    </xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"#;

type Export<T> = Result<T, Box<dyn std::error::Error>>;

fn truth(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(v) => v.as_f64() != Some(0.),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}

fn display(value: &Value) -> Cow<'_, str> {
    match value {
        Value::Null => "None".into(),
        Value::String(s) => s.as_str().into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        _ => value.to_string().into(),
    }
}

fn fold(value: &str, replace_yo: bool) -> String {
    static SPECIAL: LazyLock<HashMap<char, String>> = LazyLock::new(|| {
        serde_json::from_str(include_str!("workload/operations/casefold.json"))
            .expect("Unicode folding table")
    });
    let mut result = String::with_capacity(value.len());
    for c in value.chars() {
        if replace_yo && matches!(c, 'Ё' | 'ё') {
            result.push('е');
        } else if let Some(s) = SPECIAL.get(&c) {
            result.push_str(s);
        } else {
            result.extend(c.to_lowercase());
        }
    }
    result
}

fn column(mut index: usize) -> String {
    let mut output = String::new();
    while index > 0 {
        index -= 1;
        output.insert(0, (b'A' + (index % 26) as u8) as char);
        index /= 26;
    }
    output
}

struct Table<'a> {
    directory: bool,
    name: &'static str,
    headers: Vec<&'static str>,
    rows: Vec<&'a Value>,
}
impl<'a> Table<'a> {
    fn select(path: &str, data: &'a Value, search: &str) -> Export<Self> {
        let directory = match path {
            DIRECTORY => true,
            CARRIERS => false,
            _ => return Err("unknown export".into()),
        };
        let (name, headers) = if directory {
            // DISPLAY is only the on-screen subset. Keep all import columns,
            // including the trailing space in the original "Источник " label.
            let columns: Vec<&'static str> =
                serde_json::from_str(include_str!("../../app/supplier_directory_columns.json"))?;
            if columns.len() != 81 {
                return Err("unexpected directory schema".into());
            }
            ("Лист 1", columns)
        } else {
            ("Перевозчики", CARRIER_HEADERS.to_vec())
        };
        let mut rows = Vec::new();
        let needle = fold(search.trim(), directory);
        let terms: Vec<_> = needle.split_whitespace().collect();
        let input = data[if directory { "list" } else { "rows" }]
            .as_array()
            .ok_or("missing rows")?;
        for entry in input {
            let record = if directory {
                let fields = entry["fields"]
                    .as_object()
                    .ok_or("missing supplier fields")?;
                if !terms.is_empty() {
                    let contents = fields.values().map(display).collect::<Vec<_>>().join(" ");
                    let haystack = fold(&contents, true);
                    if !terms.iter().all(|word| haystack.contains(word)) {
                        continue;
                    }
                }
                &entry["fields"]
            } else {
                let cells = entry
                    .as_array()
                    .filter(|a| a.len() == headers.len())
                    .ok_or("invalid carrier row")?;
                if !needle.is_empty() {
                    let contents = cells
                        .iter()
                        .map(|v| if truth(v) { display(v) } else { "".into() })
                        .collect::<Vec<_>>()
                        .join(" ");
                    if !fold(&contents, false).contains(&needle) {
                        continue;
                    }
                }
                entry
            };
            // Row 1 is reserved for column names.
            if rows.len() == 1_048_575 {
                return Err("sheet row limit".into());
            }
            rows.push(record);
        }
        Ok(Self {
            directory,
            name,
            headers,
            rows,
        })
    }

    fn emit(&self, mut output: impl Write, columns: &[String]) -> Export<()> {
        let (frozen, split) = if self.directory { ("D2", 3) } else { ("B2", 1) };
        let end = columns.last().ok_or("missing headers")?;
        let limit = self.rows.len() + 1;
        write!(
            output,
            r#"<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <dimension ref="A1:{end}{limit}"/>
          <sheetViews><sheetView workbookViewId="0">
            <pane xSplit="{split}" ySplit="1" topLeftCell="{frozen}" activePane="bottomRight" state="frozen"/>
            <selection pane="topRight"/><selection pane="bottomLeft"/>
            <selection pane="bottomRight" activeCell="A1" sqref="A1"/>
          </sheetView></sheetViews><sheetFormatPr baseColWidth="8" defaultRowHeight="15"/><cols>"#
        )?;
        for (i, key) in self.headers.iter().enumerate() {
            let width = if self.directory {
                if DISPLAY.contains(key) {
                    38
                } else {
                    20
                }
            } else {
                CARRIER_WIDTHS[i]
            };
            let n = i + 1;
            write!(
                output,
                r#"<col width="{width}" customWidth="1" min="{n}" max="{n}"/>"#
            )?;
        }
        let height = if self.directory {
            r#" ht="45" customHeight="1""#
        } else {
            ""
        };
        write!(output, r#"</cols><sheetData><row r="1"{height}>"#)?;
        let mut buffer = String::new();
        for (col, label) in columns.iter().zip(&self.headers) {
            text_cell(
                &mut buffer,
                col,
                1,
                label,
                if self.directory { 1 } else { 0 },
            )?;
        }
        buffer.push_str("</row>");
        output.write_all(buffer.as_bytes())?;
        // Never build a second, uncompressed copy of a large directory.
        for (i, record) in self.rows.iter().enumerate() {
            let n = i + 2;
            buffer.clear();
            write!(buffer, r#"<row r="{n}">"#)?;
            for (j, col) in columns.iter().enumerate() {
                if self.directory {
                    let value = &record[self.headers[j]];
                    if truth(value) {
                        text_cell(&mut buffer, col, n, &display(value), 2)?;
                    }
                } else {
                    match &record[j] {
                        Value::Null => {}
                        Value::Number(x) => {
                            write!(buffer, r#"<c r="{col}{n}" t="n"><v>{x}</v></c>"#)?
                        }
                        Value::Bool(x) => write!(
                            buffer,
                            r#"<c r="{col}{n}" t="b"><v>{}</v></c>"#,
                            u8::from(*x)
                        )?,
                        Value::String(s) => text_cell(&mut buffer, col, n, s, 0)?,
                        _ => return Err("invalid cell".into()),
                    }
                }
            }
            buffer.push_str("</row>");
            output.write_all(buffer.as_bytes())?;
        }
        write!(
            output,
            r#"</sheetData><autoFilter ref="A1:{end}{limit}"/>
            <pageMargins left="0.75" right="0.75" top="1" bottom="1" header="0.5" footer="0.5"/></worksheet>"#
        )?;
        output.flush()?;
        Ok(())
    }
}

/// All source text is typed as inlineStr, even if it starts with '=', '+',
/// '-' or '@'. No cell value can create a formula or an OOXML relationship.
fn text_cell(buffer: &mut String, col: &str, n: usize, value: &str, style: u8) -> Export<()> {
    write!(buffer, r#"<c r="{col}{n}" s="{style}" t="inlineStr">"#)?;
    if !value.is_empty() {
        buffer.push_str(r#"<is><t xml:space="preserve">"#);
        for c in value.chars().take(32_767) {
            match c {
                '&' => buffer.push_str("&amp;"),
                '<' => buffer.push_str("&lt;"),
                '>' => buffer.push_str("&gt;"),
                '\r' => buffer.push_str("&#13;"),
                '\n'
                | '\t'
                | '\u{20}'..='\u{d7ff}'
                | '\u{e000}'..='\u{fffd}'
                | '\u{10000}'..='\u{10ffff}' => buffer.push(c),
                _ => return Err("illegal XML character".into()),
            }
        }
        buffer.push_str("</t></is>");
    }
    buffer.push_str("</c>");
    Ok(())
}

fn write_xlsx(table: &Table<'_>) -> Export<Vec<u8>> {
    let columns: Vec<_> = (1..=table.headers.len()).map(column).collect();
    let name = table.name;
    let end = columns.last().ok_or("missing columns")?;
    let limit = table.rows.len() + 1;
    let book = format!(
        r#"<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <bookViews><workbookView activeTab="0"/></bookViews>
      <sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets>
      <definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">'{name}'!$A$1:${end}${limit}</definedName></definedNames>
    </workbook>"#
    );
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default()
        .compression_method(CompressionMethod::Deflated)
        .compression_level(Some(4));
    for (name, xml) in [
        ("[Content_Types].xml", CONTENT_TYPES),
        ("_rels/.rels", PACKAGE_LINKS),
        ("xl/workbook.xml", book.as_str()),
        ("xl/_rels/workbook.xml.rels", SHEET_LINKS),
        ("xl/styles.xml", STYLES),
    ] {
        zip.start_file(name, options)?;
        zip.write_all(xml.as_bytes())?;
    }
    zip.start_file("xl/worksheets/sheet1.xml", options)?;
    table.emit(BufWriter::with_capacity(65_536, &mut zip), &columns)?;
    Ok(zip.finish()?.into_inner())
}

pub fn workbook(path: &str, data: &Value, search: &str) -> Result<Vec<u8>, String> {
    Table::select(path, data, search)
        .and_then(|table| write_xlsx(&table))
        .map_err(|_| "Не удалось сформировать книгу Excel".to_owned())
}

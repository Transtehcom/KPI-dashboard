//! Exercise the pure writer directly so no dashboard server or database is needed.
#[path = "../src/exports.rs"]
mod exports;

use base64::{engine::general_purpose::STANDARD, Engine};
use serde_json::{json, Value};
use std::io::{Cursor, Read, Write};
use std::process::{Command, Stdio};

const SUPPLY: &str = "/api/supplier-directory.xlsx";
const CARRIERS: &str = "/api/carriers.xlsx";

fn directory() -> Value {
    json!({"mode":"directory","list":[
        {"id":"private-id","fields":{"Название":"=1+1","Тип компании":"Поставщик","Реквизит: ИНН":"0012345678",
         "Теги отдела снабжения":"Ёлка, металл","Комментарий":" <tag> & 'quotes' \"XML\"\r\nnext ",
         "Рабочий телефон":"+7 (000) 000-00-00","Корпоративный сайт":"https://example.test/",
         "Кол-во сотрудников":123,"Номер факса":0,"Источник ":"@SUM(A1:A2)"}},
        {"id":"other","fields":{"Название":"Завод","Реквизит: ИНН":"000000000001","Регион":"Пермский край",
         "Теги отдела снабжения":"Лист","Дата изменения":"-123","Телефон для рассылок":"\t=1+1"}},
        {"id":"hidden","fields":{"Название":"Straße","Комментарий":"A\rB\nC","Теги отдела снабжения":"Другое"}}
    ]})
}
fn carriers() -> Value {
    json!({"columns":["Перевозчик","Поручений","Последнее поручение","Дата поручения","Маршрут последнего поручения",
    "ИНН","Регион","Рабочий телефон","Мобильный телефон","Рабочий e-mail","Корпоративный сайт"],
    "rows":[
        ["=1+1",15,"00029","2026-03-26","А & Б <В>","0000000001","Орёл","@user","+7 000",null,"https://example.test/"],
        ["Линия",2,"=4+4","2026-03-20","Орёл → Пермь",null,"","-2",null,"=name@example.test",null],
        ["Straße",3,null,null,null,null,null,null,null,null,null]
    ]})
}

fn ws(path: &str, data: &Value, search: &str) -> String {
    let out = exports::workbook(path, data, search).expect("native workbook");
    let mut archive = zip::ZipArchive::new(Cursor::new(out)).unwrap();
    let mut sheet = String::new();
    archive
        .by_name("xl/worksheets/sheet1.xml")
        .unwrap()
        .read_to_string(&mut sheet)
        .unwrap();
    sheet
}

#[test]
fn supplier_headers_filter_and_untrusted_text() {
    let xml = ws(SUPPLY, &directory(), "МЕТАЛЛ елка");
    assert!(xml.contains(r#"autoFilter ref="A1:CC2""#));
    assert!(xml.contains(r#"topLeftCell="D2""#));
    assert!(xml.contains(r#"r="CC2""#));
    assert!(xml.contains("0012345678"));
    assert!(xml.contains("=1+1"));
    assert!(xml.contains("@SUM(A1:A2)"));
    assert!(!xml.contains("private-id"));
    assert!(!xml.contains("Завод"));
    assert!(!xml.contains("<f>"));
    assert!(!xml.contains("<hyperlink"));
    assert!(ws(SUPPLY, &directory(), "no matches").contains("A1:CC1"));
}

#[test]
fn carrier_search_is_a_phrase_and_count_remains_numeric() {
    let xml = ws(CARRIERS, &carriers(), " орЁл → пермь ");
    assert!(xml.contains(r#"autoFilter ref="A1:K2""#));
    assert!(xml.contains(r#"topLeftCell="B2""#));
    assert!(xml.contains("<v>2</v>"));
    assert!(!xml.contains("<v>15</v>"));
    assert!(xml.contains("=4+4"));
    assert!(!xml.contains("<f>"));
    assert!(ws(CARRIERS, &carriers(), "орел").contains("A1:K1"));
    assert!(ws(CARRIERS, &carriers(), "STRASSE").contains("A1:K2"));
}

#[test]
fn rejects_unknown_paths_invalid_records_and_illegal_xml() {
    assert!(exports::workbook("/api/unknown.xlsx", &directory(), "").is_err());
    assert!(exports::workbook(CARRIERS, &json!({"rows":[["incomplete"]]}), "").is_err());
    assert!(exports::workbook(SUPPLY, &json!({"list":[{}]}), "").is_err());
    let mut data = directory();
    data["list"][0]["fields"]["Название"] = json!("unsafe\u{0000}text");
    assert!(exports::workbook(SUPPLY, &data, "").is_err());
}

#[test]
#[ignore = "uses the original Python openpyxl writer on synthetic data"]
fn python_workbook_parity() {
    let mut long = directory();
    long["list"][0]["fields"]["Комментарий"] = json!("Ю".repeat(33000));
    let mut cases = Vec::new();
    for (path, data, search) in [
        (SUPPLY, directory(), ""),
        (SUPPLY, directory(), "елка МЕТАЛЛ"),
        (SUPPLY, directory(), "STRASSE"),
        (SUPPLY, directory(), "нет данных"),
        (SUPPLY, json!({"list":[]}), ""),
        (SUPPLY, long, ""),
        (CARRIERS, carriers(), ""),
        (CARRIERS, carriers(), "ОРЁЛ"),
        (CARRIERS, carriers(), "STRASSE"),
        (CARRIERS, carriers(), "missing"),
        (CARRIERS, json!({"rows":[]}), ""),
    ] {
        let body = exports::workbook(path, &data, search).unwrap();
        cases.push(json!({"path":path,"data":data,"search":search,"xlsx":STANDARD.encode(body)}));
    }
    let mut child = Command::new(if cfg!(windows) { "python" } else { "python3" })
        .current_dir(env!("CARGO_MANIFEST_DIR"))
        .args(["-B", "-X", "utf8", "tests/rust_exports_check.py"])
        .stdin(Stdio::piped())
        .spawn()
        .expect("Python test runtime");
    let mut stdin = child.stdin.take().unwrap();
    stdin
        .write_all(serde_json::to_string(&cases).unwrap().as_bytes())
        .unwrap();
    drop(stdin);
    assert!(child.wait().unwrap().success());
}

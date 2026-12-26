//! Native components of the current TTK dashboard. The browser assets remain in ../web.
use chrono::NaiveDateTime;
use rusqlite::Connection;
use serde_json::Value;
use std::collections::HashMap;

pub type Reply = Result<(u16, Value), String>;

pub struct View<'a> {
    pub db: &'a Connection,
    pub cfg: &'a Value,
    pub rules: &'a Value,
    pub me: &'a Value,
    pub q: &'a HashMap<String, String>,
    pub body: &'a Value,
    pub now: NaiveDateTime,
    pub method: &'a str,
    pub path: &'a str,
}

pub mod access;
pub mod employee;
pub mod kpi;
pub mod metrics;
pub mod money;
pub mod offline;
pub mod personnel;
pub mod sales_edits;
pub mod telephony;
pub mod workload;

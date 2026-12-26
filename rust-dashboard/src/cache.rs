//! Only deterministic report payloads. Validate the session and section before *every* lookup.
use crate::http::Output;
use std::collections::{HashMap, VecDeque};
use std::sync::Arc;

#[derive(Clone, Hash, Eq, PartialEq)]
pub struct Key {
    login: String,
    url: String,
    version: i64,
    tick: i64,
}

impl Key {
    pub fn new(login: &str, url: &str, version: i64, tick: i64) -> Self {
        Self {
            login: login.into(),
            url: url.into(),
            version,
            tick,
        }
    }
}

pub fn cacheable(method: &str, path: &str) -> bool {
    method == "GET"
        && matches!(
            path,
            "/api/overview"
                | "/api/employee"
                | "/api/employee-trend"
                | "/api/funnel"
                | "/api/call-funnel"
                | "/api/workload"
                | "/api/metrics"
                | "/api/operations"
                | "/api/operations/document"
                | "/api/operations/price-comparison"
                | "/api/operations/prices"
                | "/api/suppliers"
                | "/api/supplier-directory"
                | "/api/carriers"
                | "/api/money"
                | "/api/calls"
                | "/api/hr-summary"
                | "/api/hr-trial"
                | "/api/personnel"
                | "/api/personnel/app.js"
                | "/api/personnel/version"
        )
}

pub struct Cache {
    items: HashMap<Key, Arc<Output>>,
    order: VecDeque<Key>,
    size: usize,
    limit: usize,
}
impl Cache {
    pub fn new(limit: usize) -> Self {
        Self {
            items: HashMap::new(),
            order: VecDeque::new(),
            size: 0,
            limit,
        }
    }
    pub fn get(&mut self, key: &Key) -> Option<Arc<Output>> {
        let found = self.items.get(key)?.clone();
        self.order.retain(|k| k != key);
        self.order.push_back(key.clone());
        Some(found)
    }
    pub fn put(&mut self, key: Key, output: Arc<Output>) {
        if output.status != 200
            || output.size() > self.limit
            || output
                .headers
                .iter()
                .any(|(k, _)| k.eq_ignore_ascii_case("set-cookie"))
        {
            return;
        }
        if let Some(old) = self.items.remove(&key) {
            self.size -= old.size();
            self.order.retain(|k| k != &key);
        }
        while self.size + output.size() > self.limit || self.items.len() >= 160 {
            let Some(k) = self.order.pop_front() else {
                break;
            };
            if let Some(old) = self.items.remove(&k) {
                self.size -= old.size();
            }
        }
        self.size += output.size();
        self.order.push_back(key.clone());
        self.items.insert(key, output);
    }
    pub fn clear(&mut self) {
        self.items.clear();
        self.order.clear();
        self.size = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn snapshots_principal_separation_eviction_and_logout() {
        let mut c = Cache::new(8);
        let a = Key::new("one", "/api/workload", 1, 1);
        let b = Key::new("two", "/api/workload", 1, 1);
        c.put(
            a.clone(),
            Arc::new(Output::data(200, "application/json", b"[11]".to_vec())),
        );
        assert!(c.get(&a).is_some());
        assert!(c.get(&b).is_none());
        assert!(c.get(&Key::new("one", "/api/workload", 2, 1)).is_none());
        assert!(c.get(&Key::new("one", "/api/workload", 1, 2)).is_none());
        c.put(
            b.clone(),
            Arc::new(Output::data(200, "application/json", b"[222]".to_vec())),
        );
        assert!(c.get(&a).is_none());
        assert!(c.get(&b).is_some());
        c.clear();
        assert!(c.get(&b).is_none());
        assert!(!cacheable("GET", "/api/staff"));
        assert!(!cacheable("GET", "/api/call-transcript"));
        assert!(!cacheable("POST", "/api/employee"));
        assert!(cacheable("GET", "/api/overview"));
    }
}

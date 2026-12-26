//! Only the latest timestamps are persisted. Online status is scoped to valid
//! sessions seen in this process and opaque per-employee IDs stay local to it.
use super::*;
use rusqlite::params;
use serde_json::Map;
use std::collections::hash_map::Entry;

const WRITE_INTERVAL: i64 = 20;

impl Access {
    pub(super) fn heartbeat(&mut self, view: &View<'_>, token: &str) -> Checked<(u16, Value)> {
        if view.method != "POST" {
            return Ok((405, json!({"error":"Метод недоступен."})));
        }
        let valid = view
            .body
            .as_object()
            .is_some_and(|obj| obj.iter().all(|(k, v)| k == "staff" && v.is_boolean()));
        if !valid {
            return Ok((400, json!({"error":"Некорректный запрос статуса"})));
        }
        let Some(current) = session_user(view.db, view.cfg, token, view.now)? else {
            return Ok((401, json!({"error":"Требуется вход"})));
        };
        let stamp = epoch_seconds()?;
        view.db.execute(
            "INSERT INTO employee_presence(login,last_seen) VALUES (?,?)
             ON CONFLICT(login) DO UPDATE SET last_seen=excluded.last_seen
             WHERE employee_presence.last_seen<=?",
            params![current["login"].as_str(), stamp, stamp - WRITE_INTERVAL],
        )?;
        self.mark_seen(token, stamp);
        let mut result = json!({"ok":true});
        if view.body["staff"] == true {
            let records = self.snapshot(view, &current, stamp)?;
            if !records.is_empty() {
                let mut by_id = Map::new();
                for (_, record) in records {
                    let id = record["id"].as_str().ok_or("missing presence id")?;
                    by_id.insert(id.to_owned(), record);
                }
                result["presence"] = Value::Object(by_id);
            }
        }
        Ok((200, result))
    }

    fn live_sessions(&self, view: &View<'_>, stamp: i64) -> Checked<HashMap<String, i64>> {
        let mut live = HashMap::<String, i64>::new();
        let mut stmt = view
            .db
            .prepare("SELECT token,login FROM sessions WHERE expires>?")?;
        let mut rows = stmt.query([iso(view.now)])?;
        while let Some(row) = rows.next()? {
            let token = row.get_ref(0)?.as_str()?;
            if let Some(&seen) = self.active.get(token) {
                if (0..ONLINE_SECONDS).contains(&stamp.saturating_sub(seen)) {
                    live.entry(row.get(1)?)
                        .and_modify(|previous| *previous = (*previous).max(seen))
                        .or_insert(seen);
                }
            }
        }
        Ok(live)
    }

    pub(super) fn snapshot(
        &mut self,
        view: &View<'_>,
        viewer: &Value,
        stamp: i64,
    ) -> Checked<Map<String, Value>> {
        let mut result = Map::new();
        let admin = policy::manager(viewer);
        let department = viewer["department"].as_str().unwrap_or_default();
        if !admin
            && (viewer["listen_dept"] != true
                || department.trim().is_empty()
                || !policy::visible(view.db, department)?
                    .iter()
                    .any(|key| key == "staff"))
        {
            return Ok(result);
        }
        let own = view.cfg["call_records"]["listen_own"] != false;
        let live = self.live_sessions(view, stamp)?;
        let mut stmt = view.db.prepare(
            "SELECT e.login,e.department,p.last_login,p.last_seen
              FROM employees e LEFT JOIN employee_presence p ON p.login=e.login",
        )?;
        let mut rows = stmt.query([])?;
        while let Some(row) = rows.next()? {
            let login = row.get_ref(0)?.as_str()?;
            // Call listeners use the exact department string (unlike KPI reports).
            if !admin {
                if login == viewer["login"] {
                    if !own {
                        continue;
                    }
                } else if row.get_ref(1)?.as_str_or_null()? != Some(department) {
                    continue;
                }
            }
            let id = match self.refs.entry(login.to_owned()) {
                Entry::Occupied(entry) => entry.into_mut(),
                Entry::Vacant(entry) => entry.insert(random_token::<12>()?),
            };
            let last_login: Option<i64> = row.get(2)?;
            let previous: Option<i64> = row.get(3)?;
            let last_seen = previous
                .unwrap_or_default()
                .max(live.get(login).copied().unwrap_or_default());
            result.insert(
                login.to_owned(),
                json!({
                    "id":id,"online":live.contains_key(login),"last_login":last_login,
                    "last_seen":(last_seen!=0).then_some(last_seen)
                }),
            );
        }
        Ok(result)
    }
}

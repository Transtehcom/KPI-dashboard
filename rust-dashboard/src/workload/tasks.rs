//! Leaf tasks, approved deadlines and accepted work. The original task deadline
//! may differ from the deadline the assigner actually agreed to.
use super::{
    integer, rows,
    team::{self, Person},
    text, truth, Result, Value, View,
};
use crate::access::bitrix_id as id;
use chrono::NaiveDateTime;
use rusqlite::Connection;
use serde_json::json;
use std::collections::{HashMap, HashSet};

pub(super) struct Snapshot {
    tasks: Vec<Value>,
    names: HashMap<i64, String>,
    pub(super) has_data: bool,
}

impl Snapshot {
    pub(super) fn read(
        db: &Connection,
        roster: &[Person<'_>],
        visible: &[&Person<'_>],
        manager: bool,
        home: bool,
    ) -> Result<Self> {
        let mut shown: HashSet<_> = visible.iter().map(|p| p.uid).collect();
        if !manager {
            // Shared Bitrix IDs cannot establish ownership across the visibility boundary.
            let logins: HashSet<_> = visible.iter().map(|p| p.login).collect();
            for p in roster.iter().filter(|p| !logins.contains(p.login)) {
                shown.remove(&p.uid);
            }
        }
        let fields = if home {
            "id,uid,title,status,control,creator,created,deadline,closed,history"
        } else {
            "*"
        };
        let mut tasks = if shown.is_empty() {
            vec![]
        } else {
            // Search parents in the entire ledger, including rejected or hidden children.
            rows(
                db,
                &format!(
                    "SELECT {fields} FROM task_ledger
                WHERE uid IN (SELECT value FROM json_each(?1)) AND status IS NOT '7'
                AND (id IS NULL OR id NOT IN (
                    SELECT parent FROM task_ledger WHERE parent IS NOT NULL AND parent <> ''
                )) ORDER BY rowid"
                ),
                [serde_json::to_string(&shown)?],
            )?
        };
        tasks.sort_by(|a, b| text(&b["created"]).cmp(text(&a["created"])));
        let mut names = HashMap::new();
        if !home {
            for row in rows(db, "SELECT uid,name FROM task_people", [])? {
                if let Some(uid) = integer(&row["uid"]) {
                    names.insert(uid, text(&row["name"]).to_string());
                }
            }
            names.extend(roster.iter().map(|p| (p.uid, p.name.to_string())));
        }
        let has_data = !tasks.is_empty()
            || (manager
                && !home
                && db.query_row("SELECT EXISTS(SELECT 1 FROM task_ledger)", [], |r| r.get(0))?);
        Ok(Self {
            tasks,
            names,
            has_data,
        })
    }

    pub(super) fn build(self, v: &View<'_>, now: &str, home: bool) -> Result<Vec<Value>> {
        let ctx = Context {
            now,
            home,
            origin: team::origin(v.cfg),
            names: &self.names,
            block: tags(
                &v.cfg["workload"]["block_tags"],
                &["блокировка", "заблокирована"],
            ),
            help: tags(
                &v.cfg["workload"]["help_tags"],
                &["помощь", "нужна помощь", "помощь ИД", "вопрос ИД"],
            ),
        };
        self.tasks.iter().map(|row| analyze(row, &ctx)).collect()
    }
}

struct Context<'a> {
    home: bool,
    now: &'a str,
    origin: &'a str,
    names: &'a HashMap<i64, String>,
    block: HashSet<String>,
    help: HashSet<String>,
}

fn tags(value: &Value, defaults: &[&str]) -> HashSet<String> {
    if let Some(rows) = value.as_array().filter(|a| !a.is_empty()) {
        rows.iter().map(|v| text(v).trim().to_lowercase()).collect()
    } else {
        defaults.iter().map(|s| s.to_lowercase()).collect()
    }
}

fn days(start: &str, end: &str) -> Result<i64> {
    let delta = end.parse::<NaiveDateTime>()? - start.parse::<NaiveDateTime>()?;
    let whole = delta.num_days();
    Ok((whole + i64::from(delta > chrono::Duration::days(whole))).max(1))
}

fn analyze(t: &Value, ctx: &Context<'_>) -> Result<Value> {
    let now = ctx.now;
    let history: Vec<[Value; 5]> = if truth(&t["history"]) {
        serde_json::from_str(text(&t["history"]))?
    } else {
        vec![]
    };
    let status = text(&t["status"]);
    let checked_mode = truth(&t["control"]) && t["creator"] != t["uid"];
    let mut submissions = Vec::new();
    let mut returns = Vec::new();
    let mut accepted_from = None;
    let mut transferred = None;
    let mut has_result = false;
    let mut asked = Vec::new();
    let mut ok = Vec::new();
    let mut late = Vec::new();
    let original = history
        .iter()
        .find(|e| e[1] == "DEADLINE")
        .map(|e| &e[2])
        .unwrap_or(&t["deadline"]);
    let mut chain = vec![(text(&t["created"]), original)];
    for [at, field, from, to, actor] in &history {
        let at = at.as_str().ok_or("missing history timestamp")?;
        match text(field) {
            "STATUS" => {
                let to = text(to);
                if to == "4" {
                    submissions.push(at);
                }
                if to == "5" {
                    accepted_from = Some(text(from));
                }
                if from == "4" && matches!(to, "1" | "2" | "3") {
                    returns.push(at);
                }
            }
            "DEADLINE" => {
                if actor == &t["uid"] && t["creator"] != t["uid"] {
                    asked.push(at);
                    continue;
                }
                let previous = chain.last().unwrap().1;
                if truth(previous) {
                    if at > text(previous) {
                        late.push(at)
                    } else {
                        ok.push(at)
                    }
                }
                chain.push((at, to));
            }
            "RESULT" | "UF_TASK_WEBDAV_FILES" => has_result = true,
            "RESPONSIBLE_ID" if to == &t["uid"] || text(to) == t["uid"].to_string() => {
                transferred = Some(at)
            }
            _ => {}
        }
    }
    let working = matches!(status, "1" | "2" | "3");
    let done = status == "5";
    let checked = checked_mode && done && accepted_from == Some("4");
    let closed = if done { t["closed"].as_str() } else { None };
    let executed = if done {
        if checked {
            let end = closed.ok_or("accepted task without completion")?;
            submissions
                .iter()
                .copied()
                .filter(|s| *s <= end)
                .max()
                .or(closed)
        } else {
            closed
        }
    } else if status == "4" {
        submissions.last().copied()
    } else {
        None
    };
    let agreed = chain.last().unwrap().1;
    let mut result = json!({
        "uid":t["uid"],"id":t["id"],"title":t["title"],"open":working||matches!(status,"4"|"6"),
        "on_review":status=="4","deadline":agreed,"exec_at":executed,"closed":closed
    });
    if ctx.home {
        return Ok(result);
    }

    let mut remarks: Vec<_> = returns
        .iter()
        .map(|at| {
            json!({
                "type":"качество","at":at,"reason":"Возврат на доработку","review":false
            })
        })
        .collect();
    let mut intervals = Vec::new();
    let mut seen = HashSet::new();
    for (index, &(since, deadline)) in chain.iter().enumerate() {
        let d = text(deadline);
        if d.is_empty() {
            continue;
        }
        let next = chain.get(index + 1).map(|p| p.0).filter(|s| !s.is_empty());
        let start = since.max(d);
        let end = next
            .unwrap_or(now)
            .min(now)
            .min(executed.filter(|x| !x.is_empty()).unwrap_or(now));
        if start < end {
            intervals.push(json!({"start":start,"end":end}));
        }
        if d >= now || since > d || end <= d || !seen.insert(d) {
            continue;
        }
        let review = asked.iter().any(|at| since <= *at && *at <= d);
        let reason = if review {
            "Запрос подан вовремя, решение не получено"
        } else {
            "Нарушение срока без предварительного согласования. Исполнитель не запросил перенос"
        };
        remarks.push(json!({"type":"срок","at":d,"review":review,"reason":reason}));
    }
    remarks.sort_by(|a, b| text(&a["at"]).cmp(text(&b["at"])));
    let confirmed = remarks.iter().any(|r| r["review"] == false);
    let quality = if checked_mode && done && !checked {
        "not_rated"
    } else if confirmed {
        "remarks"
    } else if checked {
        "clean"
    } else {
        "none"
    };
    let on_rework = working && returns.last() > submissions.last();
    let label = if on_rework {
        Value::from("На доработке")
    } else {
        match status {
            "1" => Value::from("Новая"),
            "2" => Value::from("Ждёт выполнения"),
            "3" => Value::from("Выполняется"),
            "4" => Value::from("На проверке"),
            "5" => Value::from("Завершена"),
            "6" => Value::from("Отложена"),
            "7" => Value::from("Отклонена"),
            _ => t["status"].clone(),
        }
    };
    let tags: Vec<String> = if truth(&t["tags"]) {
        serde_json::from_str(text(&t["tags"]))?
    } else {
        Vec::new()
    };
    let matches = |set: &HashSet<String>| {
        tags.iter()
            .any(|tag| set.contains(&tag.trim().to_lowercase()))
    };
    let due = text(agreed);
    let overdue = !due.is_empty() && due < now;
    let on_time = executed
        .filter(|s| !s.is_empty() && !due.is_empty() && (done || status == "4"))
        .map(|s| s <= due);
    let creator = integer(&t["creator"]);
    let creator_name = creator
        .and_then(|id| ctx.names.get(&id))
        .filter(|s| !s.is_empty())
        .cloned()
        .or_else(|| creator.filter(|n| *n != 0).map(|n| format!("ID {n}")));
    let origin = ctx.origin;
    let task_url = id(&t["id"])
        .zip(integer(&t["uid"]))
        .filter(|(_, owner)| *owner >= 0 && !origin.is_empty())
        .map(|(id, uid)| format!("{origin}/company/personal/user/{uid}/tasks/task/view/{id}/"));
    let project_url = id(&t["project_id"])
        .filter(|_| !origin.is_empty())
        .map(|id| format!("{origin}/workgroups/group/{id}/"));
    let fields = json!({
        "status":t["status"],"status_label":label,"priority":t["priority"],"project":t["project"],"project_id":t["project_id"],
        "creator":t["creator"],"tags":tags,"created":t["created"],"transferred":transferred,
        "mode":if checked_mode{"check"}else{"simple"},"deadline_orig":original,"deadline_b24":t["deadline"],
        "accepted":if checked{closed}else{None},"checked":checked,"on_time":on_time,
        "on_rework":on_rework,"returns":returns,"remarks":remarks,"quality":quality,
        "moves_ok":ok,"moves_late":late,"self_moves":asked,"late_intervals":intervals,
        "overdue_days":if overdue&&(working||status=="6"){days(due,now)?}else{0},
        "review_delay_days":if overdue && status=="4" && on_time==Some(true){days(due,now)?}else{0},
        "blocked":status=="6"||matches(&ctx.block),"help":matches(&ctx.help),"has_result":has_result,
        "creator_name":creator_name,"creator_url":creator.and_then(|uid|team::user_url(origin,uid)),
        "url":task_url,"project_url":project_url,
    });
    if let Value::Object(map) = fields {
        result.as_object_mut().unwrap().extend(map);
    }
    Ok(result)
}

//! Empty mailbox and local chat metadata on the isolated dashboard.
//! This adapter has no mailbox, document, model or messaging client.
use crate::{access, telephony, Reply, View};
use rusqlite::{params, OptionalExtension, Transaction, TransactionBehavior};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const UNAVAILABLE: &str =
    "На локальном стенде внешние действия отключены. Рабочие данные не меняются.";
type Response = (u16, Value);
type Checked<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;

fn error(code: u16, message: &str) -> Response {
    (code, json!({"error":message}))
}

fn mail(v: &View<'_>) -> Checked<Response> {
    if v.cfg["mode"] == "demo" {
        return Ok(error(403, "Почта доступна в рабочем дашборде"));
    }
    let configured = v.db.query_row(
        "SELECT EXISTS(SELECT 1 FROM workmail_accounts)
          OR EXISTS(SELECT 1 FROM workmail_purge_queue)
          OR EXISTS(SELECT 1 FROM workmail_migrations)",
        [],
        |r| r.get::<_, bool>(0),
    )?;
    if configured {
        return Ok(error(409, UNAVAILABLE));
    }
    if v.me["role"] != "manager" || v.q.get("login").is_some_and(|s| !s.is_empty()) {
        return Ok(error(403, "Нет доступа к ящику"));
    }
    if v.q.get("thread").is_some_and(|s| !s.is_empty()) {
        return Ok(error(400, "Выберите ящик сотрудника."));
    }
    Ok((
        200,
        json!({
            "inbound":0,"outbound":0,"answered":0,"rows":[],
            "fields":{"summary":"Суть обращения и результат","answered":"На какие вопросы дан ответ",
                "open_questions":"Что осталось открытым","promises":"Обещания, сроки и подтверждение выполнения",
                "next_step":"Следующее действие"},
            "states":[],"median_seconds":null,"employees":[]
        }),
    ))
}

fn scope(v: &View<'_>) -> String {
    let me = v.me;
    let mut fields = if me["role"] == "manager" {
        json!({"login":me["login"],"role":"manager"})
    } else {
        json!({"login":me["login"],"role":me["role"],"position":me["position"],"name":me["name"],
            "b24_user_id":me["b24_user_id"],"onec_manager":me["onec_manager"],
            "listen_own":v.cfg["call_records"].get("listen_own").cloned().unwrap_or(json!(true)),
            "onec_domains_version":2})
    };
    fields.sort_all_objects();
    // gpt_access.Access signs this flat JSON object with Python's spaced separators.
    let pairs = fields
        .as_object()
        .unwrap()
        .iter()
        .map(|(key, value)| format!("\"{key}\": {value}"))
        .collect::<Vec<_>>()
        .join(", ");
    format!("v1:{:x}", Sha256::digest(format!("{{{pairs}}}").as_bytes()))
}

fn public(me: &Value) -> Value {
    let admin = me["role"] == "manager";
    let (domain, label) = match me["position"].as_str().unwrap_or_default() {
        "pm" => ("sales", "Продажи"),
        "tender" | "tender_lead" => ("tender", "Тендеры"),
        "supply" => ("supply", "Снабжение"),
        "logistics" => ("logistics", "Логистика"),
        _ => ("", "Должность не назначена"),
    };
    json!({"admin":admin,"domain":domain,"label":if admin{"Все рабочие данные"}else{label},
        "description":if admin{"Администратор — все сотрудники и направления"}
            else{"Внутренние данные по вашей должности. Открытые рабочие источники и документы доступны независимо от направления."}})
}

fn create(v: &View<'_>, owner: &str, scope: &str) -> Checked<Value> {
    let mut bytes = [0u8; 16];
    getrandom::getrandom(&mut bytes).map_err(|_| "random bytes unavailable")?;
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    let id = bytes.iter().map(|b| format!("{b:02x}")).collect::<String>();
    let title = "Новый чат";
    let now = v.now.format("%Y-%m-%dT%H:%M:%S%.6f").to_string();
    v.db.execute(
        "INSERT INTO gpt_chats(id,owner,title,created,updated,privacy) VALUES(?,?,?, ?,?,'{}')",
        params![id, owner, title, now, now],
    )?;
    v.db.execute(
        "INSERT INTO gpt_chat_scopes(chat_id,scope) VALUES(?,?)",
        [&id, scope],
    )?;
    v.db.execute(
        "INSERT OR REPLACE INTO gpt_shared_chats(owner,chat_id) VALUES(?,?)",
        [owner, &id],
    )?;
    Ok(json!({"id":id,"title":title,"updated":now}))
}

fn chats(v: &View<'_>, owner: &str, scope: &str) -> Checked<Value> {
    let admin = v.me["role"] == "manager";
    let shared=v.db.query_row(
        "SELECT c.id,p.chat_id FROM gpt_chats c JOIN gpt_chat_scopes s ON c.id=s.chat_id
         LEFT JOIN gpt_shared_chats p ON p.owner=c.owner AND p.chat_id=c.id
         WHERE c.owner=? AND s.scope=? ORDER BY (p.chat_id IS NOT NULL) DESC,c.updated DESC,c.rowid DESC LIMIT 1",
        [owner,scope],|r|Ok((r.get::<_,String>(0)?,r.get::<_,Option<String>>(1)?))).optional()?;
    let selected = match shared {
        Some((id, pinned)) => {
            if pinned.is_none() {
                v.db.execute(
                    "INSERT OR REPLACE INTO gpt_shared_chats(owner,chat_id) VALUES(?,?)",
                    [owner, &id],
                )?;
            }
            Value::from(id)
        }
        None => create(v, owner, scope)?["id"].take(),
    };
    let mut statement = v.db.prepare(
        "SELECT c.id,c.title,c.updated,coalesce(g.name,'') FROM gpt_chats c
         JOIN gpt_chat_scopes s ON c.id=s.chat_id LEFT JOIN gpt_chat_groups g ON g.chat_id=c.id
         WHERE c.owner=? AND s.scope=? ORDER BY c.updated DESC,c.rowid DESC",
    )?;
    let list = statement
        .query_map([owner, scope], |row| {
            Ok(json!({
                "id":row.get::<_,String>(0)?,"title":row.get::<_,String>(1)?,
                "updated":row.get::<_,String>(2)?,"group_name":row.get::<_,String>(3)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let latest=v.db.query_row("SELECT finished,status FROM sync_log ORDER BY id DESC LIMIT 1",[],|row|
        Ok(json!({"finished":row.get::<_,Option<String>>(0)?,"status":row.get::<_,Option<String>>(1)?})))
        .optional()?.unwrap_or_else(||json!({}));
    let mut data = telephony::model_options(admin);
    data["chats"] = Value::Array(list);
    data["access"] = public(v.me);
    data["default_model"] = if admin { "gpt-6-luna" } else { "gpt-6.1-terra" }.into();
    data["default_effort"] = "medium".into();
    data["last_sync"] = latest;
    data["fast_allowed"] = admin.into();
    data["shared_chat_id"] = selected;
    Ok(data)
}

fn manage(v: &View<'_>, owner: &str, id: &str) -> Checked<Response> {
    let action = v.body["action"].as_str().unwrap_or_default();
    let value = &v.body["value"];
    match action {
        "rename" | "group" => {
            let limit = if action == "rename" { 120 } else { 80 };
            let Some(title) = value
                .as_str()
                .map(str::trim)
                .filter(|s| s.chars().count() <= limit && (action == "group" || !s.is_empty()))
            else {
                return Ok(error(
                    400,
                    &format!("Введите название длиной до {limit} символов"),
                ));
            };
            if action == "rename" {
                v.db.execute(
                    "UPDATE gpt_chats SET title=? WHERE id=? AND owner=?",
                    [title, id, owner],
                )?;
            } else {
                v.db.execute(
                    "INSERT OR REPLACE INTO gpt_chat_groups(chat_id,name) VALUES(?,?)",
                    [id, title],
                )?;
            }
        }
        "delete" => {
            v.db.execute(
                "DELETE FROM gpt_shared_chats WHERE owner=? AND chat_id=?",
                [owner, id],
            )?;
            v.db.execute("DELETE FROM gpt_chat_scopes WHERE chat_id=?", [id])?;
            v.db.execute("DELETE FROM gpt_chat_groups WHERE chat_id=?", [id])?;
            v.db.execute("DELETE FROM gpt_chats WHERE id=? AND owner=?", [id, owner])?;
        }
        "clear_documents" => {
            let valid = value.as_array().is_some_and(|values| {
                (1..=30).contains(&values.len()) && values.iter().all(Value::is_string)
            });
            return Ok(error(
                400,
                if valid {
                    "Документ не найден в этом чате"
                } else {
                    "Выберите от 1 до 30 вложений"
                },
            ));
        }
        "rollback" => {
            return Ok(error(
                400,
                if value.is_i64() {
                    "Запрос не найден в этом чате"
                } else {
                    "Выберите запрос для отката"
                },
            ))
        }
        _ => return Ok(error(400, "Неизвестное действие")),
    }
    Ok((200, json!({"ok":true})))
}

fn conversation(v: &View<'_>, owner: &str, scope: &str) -> Checked<Response> {
    let id = if v.method == "POST" {
        v.body["id"].as_str()
    } else {
        v.q.get("id").map(String::as_str)
    }
    .unwrap_or_default();
    let row=v.db.query_row(
        "SELECT c.title,c.updated,s.scope FROM gpt_chats c LEFT JOIN gpt_chat_scopes s ON s.chat_id=c.id
         WHERE c.owner=? AND c.id=?",
        [owner,id],|row|Ok((row.get::<_,String>(0)?,row.get::<_,String>(1)?,row.get::<_,Option<String>>(2)?))).optional()?;
    let Some((title, updated, stored)) = row else {
        return Ok(error(400, "Чат не найден"));
    };
    if stored.as_deref() != Some(scope) {
        return Ok(error(
            400,
            "Права или должность изменились. Создайте новый чат для текущего доступа",
        ));
    }
    match v.path {
        "/api/gpt-manage" => return manage(v, owner, id),
        "/api/gpt-preview" => return Ok(error(400, "Сообщение не найдено")),
        _ => {}
    }
    if let Some(after) = v.q.get("after") {
        let shared =
            v.db.query_row(
                "SELECT chat_id FROM gpt_shared_chats WHERE owner=?",
                [owner],
                |r| r.get::<_, String>(0),
            )
            .optional()?;
        if after == "0" || shared.as_deref() != Some(id) {
            return Ok((200, json!({"unchanged":true,"shared_chat_id":shared})));
        }
    }
    Ok((
        200,
        json!({"id":id,"title":title,"updated":updated,"messages":[],"documents":[],"document_history":[]}),
    ))
}

fn run(v: &View<'_>) -> Checked<Response> {
    if v.cfg["test_snapshot"] != 1 || !access::writable_snapshot(v.db, v.cfg)? {
        return Ok(error(409, UNAVAILABLE));
    }
    if v.path == "/api/calendar" {
        let date =
            v.q.get("date")
                .filter(|s| !s.is_empty())
                .cloned()
                .unwrap_or_else(|| v.now.date().to_string());
        return Ok((200, json!({"date":date,"unavailable":UNAVAILABLE})));
    }
    if v.path == "/api/mail" {
        return mail(v);
    }
    let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
    if !access::same_staff_revision(&tx, v.cfg)? {
        return Ok(error(403, "Доступ изменился. Обновите страницу."));
    }
    // Never open, preview or delete chat content. Only metadata of empty chats
    // created on this detached copy can be managed.
    let blocked=tx.query_row(
        "SELECT EXISTS(SELECT 1 FROM gpt_messages) OR EXISTS(SELECT 1 FROM gpt_documents)
          OR EXISTS(SELECT 1 FROM gpt_document_deletions) OR EXISTS(SELECT 1 FROM gpt_codex_sessions)
          OR EXISTS(SELECT 1 FROM gpt_image_metadata) OR EXISTS(SELECT 1 FROM gpt_document_protection)
          OR EXISTS(SELECT 1 FROM gpt_document_outputs)
          OR EXISTS(SELECT 1 FROM gpt_chats WHERE coalesce(privacy,'{}')<>'{}' OR created<?)",
        [v.cfg["captured_at"].as_str().unwrap_or_default()],|row|row.get::<_,bool>(0))?;
    if blocked {
        return Ok(error(409, UNAVAILABLE));
    }
    let owner = v.me["login"].as_str().ok_or("missing login")?;
    let scope = scope(v);
    let response = match v.path {
        "/api/gpt-new" => (200, create(v, owner, &scope)?),
        "/api/gpt-chats" => (200, chats(v, owner, &scope)?),
        _ => conversation(v, owner, &scope)?,
    };
    if response.0 == 200 {
        tx.commit()?;
    }
    Ok(response)
}

pub fn respond(v: &View<'_>) -> Option<Reply> {
    if !matches!(
        (v.method, v.path),
        (
            "GET",
            "/api/mail" | "/api/calendar" | "/api/gpt-chats" | "/api/gpt-chat" | "/api/gpt-preview"
        ) | ("POST", "/api/gpt-new" | "/api/gpt-manage")
    ) {
        return None;
    }
    if let Some(denied) = access::authorize(v) {
        return Some(Ok(denied));
    }
    Some(run(v).map_err(|_| "Ошибка сервера".to_owned()))
}

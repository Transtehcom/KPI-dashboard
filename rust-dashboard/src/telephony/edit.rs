//! Only local annotations, reviews and saved preferences. Analysis jobs and
//! connector calls remain disabled by the test server.
use super::*;
use rusqlite::{Transaction, TransactionBehavior};

pub(super) fn save(v: &View<'_>) -> Checked<Response> {
    if !access::writable_snapshot(v.db, v.cfg)? {
        return Err("unmarked database".into());
    }
    let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
    if !access::same_staff_revision(&tx, v.cfg)? {
        return Ok(message(403, "Доступ изменился. Обновите страницу."));
    }
    let login = v.me["login"].as_str().ok_or("missing login")?;
    let id = v.body["id"].as_str().unwrap_or_default();
    let result = match v.path {
        "/api/call-feedback" => rate(v, id, login)?,
        "/api/call-feedback-review" => review(v, id, login)?,
        "/api/call-secretary" => secretary(v, id, login)?,
        "/api/calls-auto" => preferences(v, login)?,
        _ => return Err("unsupported call edit".into()),
    };
    if result.0 == 200 {
        tx.commit()?;
    }
    Ok(result)
}

fn note<'a>(body: &'a Value, key: &str) -> Option<&'a str> {
    match body.get(key) {
        None => Some(""),
        Some(Value::String(s)) if s.chars().count() <= 2000 => Some(s.trim()),
        _ => None,
    }
}

fn saved(v: &View<'_>, record: &str, author: &str) -> Checked<Response> {
    Ok((200, json!({"feedback":feedback::get(v,record,author)?})))
}

fn rate(v: &View<'_>, id: &str, login: &str) -> Checked<Response> {
    let Some(owner) =
        v.db.query_row("SELECT emp FROM call_records WHERE id=?", [id], |r| {
            r.get::<_, Option<String>>(0)
        })
        .optional()?
    else {
        return Ok(message(404, "Запись не найдена"));
    };
    if admin(v) || owner.as_deref() != Some(login) || !can_listen(v, Some(login)) {
        return Ok(message(
            403,
            "Оценивать можно только разбор своих звонков с доступом к прослушиванию",
        ));
    }
    if !v.db.query_row(
        "SELECT EXISTS(SELECT 1 FROM call_analysis WHERE id=? AND result IS NOT NULL)",
        [id],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(message(400, "Дождитесь разбора звонка перед оценкой"));
    }
    let Some(rating) = v.body["rating"].as_i64().filter(|n| (1..=5).contains(n)) else {
        return Ok(message(400, "Выберите целую оценку от 1 до 5"));
    };
    let Some(comment) = note(v.body, "comment") else {
        return Ok(message(
            400,
            "Комментарий должен быть текстом длиной до 2 000 символов",
        ));
    };
    let mut keys = Vec::new();
    if let Some(input) = v.body.get("criteria") {
        let Some(items) = input.as_array() else {
            return Ok(message(400, "Выберите критерии из списка"));
        };
        for item in items {
            let key = item.as_str().unwrap_or_default();
            if !options::CRITERIA.iter().any(|(k, _)| *k == key) {
                return Ok(message(400, "Выберите критерии из списка"));
            }
            if rating < 5 && !keys.contains(&key) {
                keys.push(key);
            }
        }
    }
    if rating < 5 && comment.is_empty() {
        return Ok(message(400, "Для оценки от 1 до 4 нужен комментарий"));
    }
    let prior = feedback::get(v, id, login)?;
    if prior["rating"] == rating && prior["comment"] == comment && prior["criteria"] == json!(keys)
    {
        return Ok((200, json!({"feedback":prior})));
    }
    v.db.execute(
        "INSERT INTO call_feedback(record,author,rating,comment,criteria,updated,revision)
         VALUES(?,?,?,?,?,?,1) ON CONFLICT(record,author) DO UPDATE SET
         rating=excluded.rating,comment=excluded.comment,criteria=excluded.criteria,updated=excluded.updated,
         revision=call_feedback.revision+1,resolved_by=NULL,resolved_at=NULL,resolution=NULL",
        params![id,login,rating,comment,serde_json::to_string(&keys)?,access::iso(v.now)])?;
    saved(v, id, login)
}

fn review(v: &View<'_>, id: &str, login: &str) -> Checked<Response> {
    let Some(revision) = v.body["revision"].as_i64() else {
        return Ok(message(400, "Обновите замечание перед проверкой"));
    };
    let Some(answer) = note(v.body, "note") else {
        return Ok(message(
            400,
            "Ответ администратора должен быть текстом длиной до 2 000 символов",
        ));
    };
    let author = v.body["author"].as_str().unwrap_or_default();
    let prior = feedback::get(v, id, author)?;
    if prior["revision"] != revision {
        return Ok(message(
            409,
            "Сотрудник изменил оценку. Обновите список звонков и проверьте новое замечание",
        ));
    }
    if prior["rating"] == 5 {
        return Ok(message(400, "В этой оценке нет замечаний для проверки"));
    }
    v.db.execute("UPDATE call_feedback SET resolved_by=?,resolved_at=?,resolution=? WHERE record=? AND author=?",
        params![login,access::iso(v.now),answer,id,author])?;
    saved(v, id, author)
}

fn secretary(v: &View<'_>, id: &str, login: &str) -> Checked<Response> {
    if !v.db.query_row(
        "SELECT EXISTS(SELECT 1 FROM call_records WHERE id=?)",
        [id],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(message(404, "Звонок не найден"));
    }
    let value = &v.body["value"];
    if value.is_null() {
        v.db.execute("DELETE FROM call_marks WHERE id=?", [id])?;
    } else {
        let mark = match value {
            Value::Bool(v) => *v,
            n if n.as_f64() == Some(1.0) => true,
            n if n.as_f64() == Some(0.0) => false,
            _ => return Ok(message(400, "Ожидается 1, 0 или null")),
        };
        v.db.execute(
            "INSERT OR REPLACE INTO call_marks(id,secretary,author,updated) VALUES(?,?,?,?)",
            params![
                id,
                mark,
                login,
                v.now.format("%Y-%m-%dT%H:%M:%S").to_string()
            ],
        )?;
    }
    Ok((200, json!({"ok":true})))
}

fn preferences(v: &View<'_>, login: &str) -> Checked<Response> {
    let data = v.body;
    let Some(enabled) = data["enabled"].as_bool() else {
        return Ok(message(400, "Укажите, включён ли авторазбор"));
    };
    let Some(revision) = data["revision"].as_i64().filter(|&n| n >= 0) else {
        return Ok(message(
            400,
            "Обновите состояние авторазбора перед изменением",
        ));
    };
    if enabled {
        if ["model", "effort", "fast", "period"]
            .iter()
            .any(|key| data.get(*key).is_none())
        {
            return Ok(message(400,"При каждом включении выберите модель, уровень мышления, режим Fast и день обработки"));
        }
        let Some((model, level)) = data["model"].as_str().zip(data["effort"].as_str()) else {
            return Ok(message(400, "Выберите модель и уровень мышления"));
        };
        if options::models(true)["model_efforts"][model]
            .get(level)
            .is_none()
        {
            return Ok(message(
                400,
                "Эта модель или уровень мышления недоступны для вашего доступа",
            ));
        }
        if !data["fast"].is_boolean() {
            return Ok(message(400, "Режим Fast доступен только администратору"));
        }
        if data["period"] != "today" && data["period"] != "yesterday" {
            return Ok(message(400, "Выберите текущий или предыдущий день"));
        }
    }
    let prior = jobs::settings(v)?;
    if prior["revision"] != revision {
        return Ok(message(
            409,
            "Настройки авторазбора изменились. Обновите их и повторите действие",
        ));
    }
    let selected = if enabled { data } else { &prior };
    v.db.execute(
        "INSERT OR REPLACE INTO call_auto_settings
        (id,enabled,model,effort,fast,period,revision,author,updated) VALUES(1,?,?,?,?,?,?,?,?)",
        params![
            enabled,
            selected["model"].as_str(),
            selected["effort"].as_str(),
            selected["fast"].as_bool(),
            selected["period"].as_str(),
            revision + 1,
            login,
            v.now.format("%Y-%m-%dT%H:%M:%S+05:00").to_string()
        ],
    )?;
    Ok((200, jobs::settings(v)?))
}

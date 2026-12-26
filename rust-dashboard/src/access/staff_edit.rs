//! Native POST /api/staff. Apply each local action under a single write
//! transaction after rechecking the caller's session and current administrator role.
use super::session::credential_text as text;
use super::*;
use regex::Regex;
use rusqlite::{params, Transaction, TransactionBehavior};
use std::sync::LazyLock;

enum Failure {
    Invalid(String),
    Internal,
}

impl From<rusqlite::Error> for Failure {
    fn from(_: rusqlite::Error) -> Self {
        Self::Internal
    }
}
impl From<serde_json::Error> for Failure {
    fn from(_: serde_json::Error) -> Self {
        Self::Internal
    }
}

type Edit<T> = Result<T, Failure>;

fn invalid<T>(message: impl Into<String>) -> Edit<T> {
    Err(Failure::Invalid(message.into()))
}

fn compact(value: &Value, limit: usize) -> Option<String> {
    let s = text(value).split_whitespace().collect::<Vec<_>>().join(" ");
    (!s.is_empty()).then(|| s.chars().take(limit).collect())
}

fn bitrix_user(value: &Value) -> Edit<Option<i64>> {
    static PROFILE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"/user/([0-9]+)").unwrap());
    let raw = text(value);
    let s = raw.trim();
    if s.is_empty() {
        return Ok(None);
    }
    let id = PROFILE
        .captures(s)
        .and_then(|c| c.get(1))
        .map(|m| m.as_str())
        .unwrap_or(s);
    if id.bytes().all(|b| b.is_ascii_digit()) {
        if let Ok(value) = id.parse::<i64>() {
            return Ok(Some(value));
        }
    }
    invalid("ID в Битрикс24: укажите число или ссылку на карточку сотрудника (…/company/personal/user/56/)")
}

fn absence_list(value: &Value) -> Edit<String> {
    let Some(rows) = value.as_array().filter(|a| a.len() <= 200) else {
        return invalid("Некорректный список отсутствий");
    };
    let mut result = Vec::with_capacity(rows.len());
    for (index, row) in rows.iter().enumerate() {
        if !row.is_object() {
            return invalid("Некорректный список отсутствий");
        }
        let n = index + 1;
        let start = text(&row["from"]);
        let finish = if truthy(&row["to"]) {
            text(&row["to"])
        } else {
            start.clone()
        };
        let Some((first, last)) = parse_date(&start).zip(parse_date(&finish)) else {
            return invalid(format!("Отсутствие {n}: укажите даты «с» и «по»"));
        };
        if last < first {
            return invalid(format!("Отсутствие {n}: дата «по» раньше даты «с»"));
        }
        if !staff::ABSENCES.iter().any(|(key, _)| row["kind"] == *key) {
            return invalid(format!("Отсутствие {n}: выберите категорию"));
        }
        let mut period = json!({"from":first.to_string(),"to":last.to_string(),"kind":row["kind"]});
        if let Some(reason) = compact(&row["reason"], 200) {
            period["reason"] = reason.into();
        }
        result.push(period);
    }
    result.sort_by(|x, y| {
        x["from"]
            .as_str()
            .cmp(&y["from"].as_str())
            .then_with(|| x["to"].as_str().cmp(&y["to"].as_str()))
    });
    Ok(serde_json::to_string(&result)?)
}

/// Old logins can survive in optional bot, call, and accounting tables even
/// when no employee row remains. Quote every identifier with SQLite's %w.
fn reserved(db: &Connection, login: &str) -> Edit<bool> {
    if db.query_row(
        "SELECT EXISTS(SELECT 1 FROM retired_logins WHERE login=?)",
        [login],
        |r| r.get::<_, bool>(0),
    )? {
        return Ok(true);
    }
    let mut query=db.prepare(r#"
        SELECT printf('"%w"',t.name),printf('"%w"',c.name)
        FROM main.sqlite_master t JOIN pragma_table_info(t.name) c
        WHERE t.type='table' AND (c.name IN ('emp','login')
            OR (c.name='owner' AND t.name IN ('gpt_chats','gpt_shared_chats','tg_binding',
               'tg_ticket','bitrix_bot_chats','bitrix_bot_jobs','bot_model_preferences'))
            OR (c.name IN ('author','requested_by') AND t.name IN ('call_feedback','call_feedback_rechecks'))
            OR (t.name='help_deliveries' AND c.name='sender'))"#)?;
    let mut columns = query.query([])?;
    while let Some(row) = columns.next()? {
        let table: String = row.get(0)?;
        let column: String = row.get(1)?;
        let sql =
            format!("SELECT EXISTS(SELECT 1 FROM main.{table} WHERE {column}=? COLLATE NOCASE)");
        if db.query_row(&sql, [login], |r| r.get::<_, bool>(0))? {
            return Ok(true);
        }
    }
    Ok(false)
}

fn protect_last_manager(db: &Connection) -> Edit<()> {
    let count: i64 = db.query_row("SELECT count(*) FROM employees WHERE admin=1", [], |row| {
        row.get(0)
    })?;
    if count <= 1 {
        return invalid("Должен остаться хотя бы один администратор");
    }
    Ok(())
}

fn mailbox_grant(db: &Connection, data: &Value, login: &str) -> Edit<Option<String>> {
    if !truthy(&data["sellbird_mail"]) {
        return Ok(None);
    }
    let binding = db
        .query_row(
            "SELECT revision FROM workmail_accounts WHERE login=?",
            [login],
            |r| r.get::<_, String>(0),
        )
        .optional()?;
    if binding
        .as_deref()
        .is_none_or(|value| data["workmail_revision"] != value)
    {
        return invalid("Ящик изменился. Откройте карточку сотрудника заново.");
    }
    Ok(binding)
}

fn save(db: &Connection, rules: &Value, data: &Value, actor: &str, new: bool) -> Edit<()> {
    static LOGIN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[a-z0-9][a-z0-9._-]{1,31}$").unwrap());
    let login = text(&data["login"]).trim().to_lowercase();
    if !LOGIN.is_match(&login) {
        return invalid(
            "Логин: 2–32 символа — латинские буквы, цифры, точка, дефис или подчёркивание",
        );
    }
    let Some(name) = compact(&data["name"], 101).filter(|s| s.chars().count() <= 100) else {
        return invalid("Укажите имя и фамилию");
    };
    let department = compact(&data["department"], 60);
    let title = compact(&data["title"], 100);
    let position = data["position"].as_str().filter(|s| !s.is_empty());
    if truthy(&data["position"]) && position.is_none_or(|k| rules["positions"].get(k).is_none()) {
        return invalid("Неизвестный KPI");
    }
    let visible = truthy(&data["visible"]);
    let admin = truthy(&data["admin"]);
    let listen = truthy(&data["listen_dept"]);
    if login == actor && !admin {
        return invalid("Нельзя снять права администратора с самого себя");
    }
    let b24 = bitrix_user(&data["b24_user_id"])?;
    let onec = compact(&data["onec_manager"], 150);
    let password = text(&data["password"]);
    if (new || !password.is_empty()) && password.chars().count() < 6 {
        return invalid("Пароль должен быть не короче 6 символов");
    }
    let absences = data.get("absences").map(absence_list).transpose()?;
    let prior = db
        .query_row(
            "SELECT admin,view_dept_kpi,view_personnel FROM employees WHERE login=?",
            [&login],
            |r| {
                Ok((
                    r.get::<_, Option<bool>>(0)?.unwrap_or_default(),
                    r.get::<_, bool>(1)?,
                    r.get::<_, bool>(2)?,
                ))
            },
        )
        .optional()?;
    let view_dept = data
        .get("view_dept_kpi")
        .map(truthy)
        .unwrap_or_else(|| prior.is_some_and(|p| p.1));
    let view_personnel = match data.get("view_personnel") {
        Some(Value::Bool(v)) => *v,
        Some(_) => return invalid("Укажите видимость раздела «Персонал»."),
        None => prior.is_some_and(|p| p.2),
    };
    let grant = mailbox_grant(db, data, &login)?;
    if new && prior.is_some() {
        return invalid(format!("Логин {login} уже занят"));
    }
    if new && reserved(db, &login)? {
        return invalid("Этот логин уже использовался. Выберите другой логин.");
    }
    if !new && prior.is_none() {
        return invalid("Сотрудник не найден");
    }
    if b24.is_some_and(|id| id != 0)
        && db.query_row(
            "SELECT EXISTS(SELECT 1 FROM employees WHERE b24_user_id=? AND login<>?)",
            params![b24, login],
            |r| r.get::<_, bool>(0),
        )?
    {
        return invalid("Этот пользователь Битрикс24 уже привязан к другому сотруднику");
    }
    if !admin && prior.is_some_and(|p| p.0) {
        protect_last_manager(db)?;
    }
    if new {
        db.execute(
            "INSERT INTO employees(login,name,department,title,position,b24_user_id,onec_manager,visible,
               admin,absences,sort,listen_dept,view_dept_kpi,view_personnel)
             VALUES(?,?,?,?,?,?,?,?,?,?,(SELECT coalesce(max(sort),0)+1 FROM employees),?,?,?)",
            params![login,name,department,title,position,b24,onec,visible,admin,
                absences.as_deref().unwrap_or("[]"),listen,view_dept,view_personnel])?;
    } else {
        db.execute(
            "UPDATE employees SET name=?,department=?,title=?,position=?,b24_user_id=?,onec_manager=?,
               visible=?,admin=?,absences=coalesce(?,absences),listen_dept=?,view_dept_kpi=?,view_personnel=?
             WHERE login=?",
            params![name,department,title,position,b24,onec,visible,admin,absences,listen,view_dept,view_personnel,login])?;
    }
    if data.get("sellbird_mail").is_some() {
        db.execute(
            "UPDATE employees SET sellbird_mail_revision=? WHERE login=?",
            params![grant, login],
        )?;
    }
    if !password.is_empty() {
        let (hash, salt) = session::new_password(&password).map_err(|_| Failure::Internal)?;
        db.execute(
            "INSERT OR REPLACE INTO users(login,pwd_hash,salt) VALUES(?,?,?)",
            params![login, hash, salt],
        )?;
        if !new {
            db.execute("DELETE FROM sessions WHERE login=?", [&login])?;
        }
    }
    Ok(())
}

fn delete(db: &Connection, login: &str, actor: &str) -> Edit<()> {
    let admin = db
        .query_row(
            "SELECT coalesce(admin,0) FROM employees WHERE login=?",
            [login],
            |r| r.get::<_, bool>(0),
        )
        .optional()?;
    let Some(admin) = admin else {
        return invalid("Сотрудник не найден");
    };
    if login == actor {
        return invalid("Нельзя удалить самого себя");
    }
    if admin {
        protect_last_manager(db)?;
    }
    if db.query_row(
        "SELECT EXISTS(SELECT 1 FROM workmail_accounts WHERE login=?)",
        [login],
        |r| r.get::<_, bool>(0),
    )? {
        return invalid(
            "Перед удалением сотрудника попросите отладчика ttkGPT отключить его почту.",
        );
    }
    db.execute("INSERT INTO retired_logins(login) VALUES(?)", [login])?;
    for table in [
        "zup_absence_profiles",
        "employee_presence",
        "employees",
        "help_recipient",
        "users",
        "sessions",
    ] {
        db.execute(&format!("DELETE FROM {table} WHERE login=?"), [login])?;
    }
    Ok(())
}

fn change_sections(db: &Connection, rules: &Value, data: &Value) -> Edit<()> {
    let raw = &data["department"];
    let key = policy::department_key(raw.as_str().unwrap_or_default());
    let listed = rules["positions"]
        .as_object()
        .into_iter()
        .flat_map(|o| o.values())
        .any(|p| p["department"] == key);
    let known = (key.is_empty() && !truthy(raw))
        || listed
        || db.query_row(
            "SELECT EXISTS(SELECT 1 FROM employees WHERE department=? AND department<>'')",
            [key],
            |r| r.get::<_, bool>(0),
        )?;
    let Some(sections) = data["sections"].as_array().filter(|a| {
        known
            && a.iter()
                .all(|s| policy::SECTIONS.iter().any(|(id, _)| s == *id))
    }) else {
        return invalid("Неизвестный отдел или раздел.");
    };
    let ordered: Vec<_> = policy::SECTIONS
        .iter()
        .filter_map(|&(id, _)| sections.iter().any(|s| s == id).then_some(id))
        .collect();
    db.execute(
        "INSERT OR REPLACE INTO department_section_access(department,sections) VALUES(?,?)",
        params![key, serde_json::to_string(&ordered)?],
    )?;
    if key == policy::LOGISTICS[0] {
        for alias in &policy::LOGISTICS[1..] {
            db.execute(
                "DELETE FROM department_section_access WHERE department=?",
                [alias],
            )?;
        }
    }
    Ok(())
}

fn help_recipient(db: &Connection, login: &str) -> Edit<()> {
    if login.is_empty() {
        db.execute("DELETE FROM help_recipient", [])?;
    } else {
        if !db.query_row(
            "SELECT EXISTS(SELECT 1 FROM employees WHERE login=? AND b24_user_id>0)",
            [login],
            |r| r.get::<_, bool>(0),
        )? {
            return invalid("Выберите сотрудника с ID Битрикс24.");
        }
        db.execute(
            "INSERT OR REPLACE INTO help_recipient(id,login) VALUES(1,?)",
            [login],
        )?;
    }
    Ok(())
}

impl Access {
    pub(super) fn edit_staff(&mut self, v: &View<'_>, token: &str) -> Checked<(u16, Value)> {
        let forbidden = || (403, json!({"error":"Доступно только администратору"}));
        if !policy::manager(v.me) {
            return Ok(forbidden());
        }
        if !writable_snapshot(v.db, v.cfg)? {
            return Err("unmarked database".into());
        }
        let tx = Transaction::new_unchecked(v.db, TransactionBehavior::Immediate)?;
        let Some(viewer) = session_user(&tx, v.cfg, token, v.now)? else {
            return Ok((401, json!({"error":"Требуется вход"})));
        };
        if !policy::manager(&viewer) || viewer["login"] != v.me["login"] {
            return Ok(forbidden());
        }
        let actor = viewer["login"].as_str().ok_or("missing login")?;
        let data = v.body;
        let action = data["action"].as_str().unwrap_or_default();
        let change = match action {
            "department-sections" => change_sections(&tx, v.rules, data),
            "help-recipient" => help_recipient(&tx, &text(&data["login"])),
            "delete" => delete(&tx, &text(&data["login"]), actor),
            "create" | "update" => save(&tx, v.rules, data, actor, action == "create"),
            _ => invalid("Неизвестное действие"),
        };
        match change {
            Err(Failure::Invalid(message)) => return Ok((400, json!({"error":message}))),
            Err(Failure::Internal) => return Err("staff update failed".into()),
            Ok(()) => {}
        }
        let reply = self.staff(&View {
            db: &tx,
            me: &viewer,
            ..*v
        })?;
        tx.commit()?;
        Ok((200, reply))
    }
}

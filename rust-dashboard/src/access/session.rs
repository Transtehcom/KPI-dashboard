use super::*;
use chrono::TimeDelta;
use pbkdf2::pbkdf2_hmac_array;
use rusqlite::params;
use sha2::Sha256;
use std::time::Duration;
use subtle::ConstantTimeEq;

const WINDOW: Duration = Duration::from_secs(900);
const MAX_FAILURES: usize = 10;
type LoginResponse = (u16, Value, Option<String>);

pub(super) fn credential_text(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Number(n) if n.as_f64() != Some(0.0) => n.to_string(),
        Value::Bool(true) => "True".to_owned(),
        _ => String::new(),
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn password_digest(password: &str, salt: &str) -> String {
    // The historical server treats the hexadecimal salt as literal UTF-8.
    hex(&pbkdf2_hmac_array::<Sha256, 32>(
        password.as_bytes(),
        salt.as_bytes(),
        200_000,
    ))
}

pub(super) fn new_password(password: &str) -> Checked<(String, String)> {
    let mut random = [0u8; 16];
    getrandom::getrandom(&mut random).map_err(|_| "random bytes unavailable")?;
    let salt = hex(&random);
    Ok((password_digest(password, &salt), salt))
}

fn password_matches(db: &Connection, login: &str, password: &str) -> Checked<bool> {
    let Some((hash,salt)) = db.query_row(
        "SELECT u.pwd_hash,u.salt FROM users u JOIN employees e ON e.login=u.login WHERE u.login=?",
        [login], |r| Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?))
    ).optional()? else {
        return Ok(false);
    };
    if salt.is_empty() {
        return Ok(false);
    }
    let actual = password_digest(password, &salt);
    Ok(bool::from(actual.as_bytes().ct_eq(hash.as_bytes())))
}

/// Validate a session against the live database. Preserve config-only fields from
/// employees.apply, but reload rights even when a staff write occurred elsewhere.
pub fn session_user(
    db: &Connection,
    cfg: &Value,
    token: &str,
    now: NaiveDateTime,
) -> Result<Option<Value>, String> {
    if token.is_empty() {
        return Ok(None);
    }
    let row = db.query_row(
        "SELECT e.login,e.admin,e.department,e.listen_dept,e.view_dept_kpi,e.view_personnel,e.visible,e.position
         FROM sessions s JOIN employees e ON e.login=s.login WHERE s.token=? AND s.expires>=?",
        params![token, iso(now)], |row| {
            let login:String = row.get(0)?;
            let Some(mut me) = employee(cfg, &login).cloned() else { return Ok(None); };
            let flag = |n:usize| row.get::<_,Option<bool>>(n).map(Option::unwrap_or_default);
            me["role"] = json!(if flag(1)? {"manager"} else {"employee"});
            me["department"] = row.get::<_,Option<String>>(2)?.into();
            for (index,key) in [(3,"listen_dept"),(4,"view_dept_kpi"),(5,"view_personnel"),(6,"visible")] {
                me[key] = flag(index)?.into();
            }
            if let Some(position) = row.get::<_,Option<String>>(7)?.filter(|s| !s.is_empty()) {
                me["position"] = position.into();
            } else if let Some(map) = me.as_object_mut() {
                map.remove("position");
            }
            Ok(Some(me))
        }
    ).optional().map_err(internal_error)?;
    Ok(row.flatten())
}

impl Access {
    fn blocked(&mut self, key: &(String, String), now: Instant) -> bool {
        if self.next_cleanup.is_none_or(|next| now >= next) {
            self.failures.retain(|_, attempts| {
                attempts
                    .last()
                    .is_some_and(|last| now.duration_since(*last) < WINDOW)
            });
            self.next_cleanup = Some(now + WINDOW);
        }
        let Some(failures) = self.failures.get_mut(key) else {
            return false;
        };
        failures.retain(|t| now.duration_since(*t) < WINDOW);
        failures.len() >= MAX_FAILURES
    }

    pub fn login(
        &mut self,
        db: &Connection,
        cfg: &Value,
        body: &Value,
        ip: &str,
        now: NaiveDateTime,
    ) -> Result<LoginResponse, String> {
        self.try_login(db, cfg, body, ip, now)
            .map_err(internal_error)
    }

    fn try_login(
        &mut self,
        db: &Connection,
        cfg: &Value,
        body: &Value,
        ip: &str,
        now: NaiveDateTime,
    ) -> Checked<LoginResponse> {
        let login = credential_text(&body["login"]).trim().to_lowercase();
        let key = (ip.to_owned(), login.clone());
        if self.blocked(&key, Instant::now()) {
            return Ok((
                429,
                json!({"error":"Слишком много неудачных попыток входа. Попробуйте через 15 минут"}),
                None,
            ));
        }
        let tx = db.unchecked_transaction()?;
        if employee(cfg, &login).is_none()
            || !password_matches(&tx, &login, &credential_text(&body["password"]))?
        {
            self.failures.entry(key).or_default().push(Instant::now());
            return Ok((401, json!({"error":"Неверный логин или пароль"}), None));
        }
        let token = random_token::<32>()?;
        let hours = cfg["server"]["session_hours"].as_f64().unwrap_or(12.0);
        let duration = TimeDelta::microseconds((hours * 3_600_000_000.0).round_ties_even() as i64);
        let expiry = now
            .checked_add_signed(duration)
            .ok_or("session duration out of range")?;
        let stamp = epoch_seconds()?;
        tx.execute(
            "INSERT INTO sessions(token,login,expires) VALUES (?,?,?)",
            params![token, login, iso(expiry)],
        )?;
        tx.execute("INSERT INTO employee_presence(login,last_login,last_seen) VALUES (?,?,?)
                    ON CONFLICT(login) DO UPDATE SET last_login=excluded.last_login,last_seen=excluded.last_seen",
                   params![login,stamp,stamp])?;
        tx.execute("DELETE FROM sessions WHERE expires<?", [iso(now)])?;
        tx.commit()?;
        self.failures.remove(&key);
        self.mark_seen(&token, stamp);
        Ok((200, json!({"ok":true}), Some(token)))
    }

    pub fn logout(&mut self, db: &Connection, token: &str) -> Reply {
        self.revoke(db, token).map_err(internal_error)?;
        self.active.remove(token);
        Ok((200, json!({"ok":true})))
    }

    fn revoke(&self, db: &Connection, token: &str) -> Checked<()> {
        if token.is_empty() {
            return Ok(());
        }
        let tx = db.unchecked_transaction()?;
        tx.execute("UPDATE employee_presence SET last_seen=? WHERE login=(
                      SELECT s.login FROM sessions s JOIN employees e ON s.login=e.login
                      WHERE s.token=? AND s.expires>=strftime('%Y-%m-%dT%H:%M:%f','now','localtime'))",
                    params![epoch_seconds()?, token])?;
        tx.execute("DELETE FROM sessions WHERE token=?", [token])?;
        tx.commit()?;
        Ok(())
    }
}

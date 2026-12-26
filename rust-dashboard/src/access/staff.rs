//! Directory rows and administrator records have separate field allowlists.
//! Both GET and the result of a successful edit use this projection.
use super::*;
use serde_json::Map;
use std::collections::BTreeSet;

pub(super) const ABSENCES: &[(&str, &str)] = &[
    ("vacation", "Отпуск"),
    ("sick", "Больничный"),
    ("maternity", "Декрет"),
    ("leave", "Отпросился(-лась)"),
    ("travel", "Командировка"),
    ("truancy", "Прогул"),
];

pub(super) fn available(view: &View<'_>) -> bool {
    !policy::manager(view.me)
        || !absences::enabled(view.cfg)
        || view.cfg["zup_absence_source"].is_string()
}

fn recipient(db: &Connection) -> Checked<Option<String>> {
    Ok(db.query_row(
        "SELECT e.login FROM help_recipient h JOIN employees e ON e.login=h.login WHERE e.b24_user_id>0",
        [],|r|r.get(0)
    ).optional()?)
}

fn mail_setup(db: &Connection) -> Checked<Value> {
    let mut statement = db.prepare(
        "SELECT e.login,e.name,a.mailbox,a.revision,a.revision='pilot',
                EXISTS(SELECT 1 FROM workmail_purge_queue p WHERE p.login=e.login)
         FROM employees e LEFT JOIN workmail_accounts a ON a.login=e.login ORDER BY e.name,e.login",
    )?;
    let rows = statement.query_map([], |row| {
        Ok(json!({
            "login":row.get::<_,String>(0)?,"name":row.get::<_,Option<String>>(1)?,
            "mailbox":row.get::<_,Option<String>>(2)?,"revision":row.get::<_,Option<String>>(3)?,
            "pilot":row.get::<_,Option<i64>>(4)?,"purging":row.get::<_,i64>(5)?
        }))
    })?;
    Ok(Value::Array(rows.collect::<rusqlite::Result<Vec<_>>>()?))
}

fn department_title<'a>(rules: &'a Value, key: &'a str) -> &'a str {
    rules["departments"][key].as_str().unwrap_or(key)
}

fn directory(
    view: &View<'_>,
    expose_login: bool,
    mut statuses: Map<String, Value>,
) -> Checked<Value> {
    let mut statement = view.db.prepare(
        "SELECT login,name,department,title,b24_user_id FROM employees ORDER BY sort,name",
    )?;
    let mut rows = statement.query([])?;
    let mut people = Vec::new();
    while let Some(row) = rows.next()? {
        let login = row.get_ref(0)?.as_str()?;
        let department = row
            .get_ref(2)?
            .as_str_or_null()?
            .map(|d| department_title(view.rules, d));
        let id = row.get::<_, Option<i64>>(4)?;
        let mut person = json!({
            "name":row.get::<_,Option<String>>(1)?,"department":department,
            "title":row.get::<_,Option<String>>(3)?,"url":bootstrap::profile(view.cfg,&id.into())
        });
        if expose_login {
            person["login"] = login.into();
        }
        if let Some(record) = statuses.remove(login) {
            person["presence"] = record;
        }
        people.push(person);
    }
    Ok(json!({"employees":people}))
}

fn admin_rows(db: &Connection) -> Checked<Vec<Value>> {
    let mut statement=db.prepare(
        "SELECT e.login,e.name,e.department,e.title,e.position,e.b24_user_id,e.onec_manager,e.visible,
                e.admin,e.absences,e.listen_dept,e.view_dept_kpi,e.view_personnel,a.revision,
                e.sellbird_mail_revision,EXISTS(SELECT 1 FROM users u WHERE u.login=e.login)
         FROM employees e LEFT JOIN workmail_accounts a ON a.login=e.login ORDER BY e.sort,e.name"
    )?;
    let mut rows = statement.query([])?;
    let mut result = Vec::new();
    while let Some(row) = rows.next()? {
        let text = |n: usize| {
            row.get_ref(n)?
                .as_str_or_null()
                .map_err(rusqlite::Error::from)
        };
        let flag = |n: usize| row.get::<_, Option<bool>>(n).map(Option::unwrap_or_default);
        let revision = text(13)?;
        let grant = text(14)?;
        let absences: Value =
            serde_json::from_str(text(9)?.filter(|s| !s.is_empty()).unwrap_or("[]"))?;
        result.push(json!({
            "login":text(0)?,"name":text(1)?,"department":text(2)?,"title":text(3)?,"position":text(4)?,
            "b24_user_id":row.get::<_,Option<i64>>(5)?,"onec_manager":text(6)?,
            "visible":flag(7)?,"admin":flag(8)?,"absences":absences,"listen_dept":flag(10)?,
            "view_dept_kpi":flag(11)?,"view_personnel":flag(12)?,
            "sellbird_mail":revision.is_some_and(|s|!s.is_empty()) && revision==grant,
            "workmail_revision":revision,"has_password":flag(15)?
        }));
    }
    Ok(result)
}

fn admin_listing(
    view: &View<'_>,
    recipient: &str,
    mut statuses: Map<String, Value>,
) -> Checked<Value> {
    let mut people = admin_rows(view.db)?;
    let sync = absences::apply(view.db, view.cfg, &mut people, true)?;
    let mut department_keys = BTreeSet::new();
    let mut positions = Vec::new();
    for (key, rule) in view.rules["positions"].as_object().into_iter().flatten() {
        let department = rule["department"].as_str().ok_or("missing department")?;
        department_keys.insert(department.to_owned());
        positions.push(json!({
            "key":key,"title":rule["title"],"department":department,
            "doc":rule["doc"],"draft":rule["draft"]==true
        }));
    }
    for person in &mut people {
        if let Some(key) = person["department"].as_str().filter(|s| !s.is_empty()) {
            department_keys.insert(key.to_owned());
        }
        person["url"] = bootstrap::profile(view.cfg, &person["b24_user_id"]).into();
        if let Some(status) = person["login"]
            .as_str()
            .and_then(|login| statuses.remove(login))
        {
            person["presence"] = status;
        }
    }
    let departments: Vec<_> = department_keys
        .iter()
        .map(|k| {
            json!({
                "key":k,"title":department_title(view.rules,k)
            })
        })
        .collect();
    let kinds: Vec<_> = ABSENCES
        .iter()
        .map(|(key, title)| json!({"key":key,"title":title}))
        .collect();
    let mut listing = json!({"employees":people,"departments":departments,"positions":positions,"absence_kinds":kinds});
    if let Some(meta) = sync {
        listing["zup_absence_sync"] = meta;
        listing["zup_absence_labels"] = absences::labels();
    }
    listing["section_labels"] = policy::SECTIONS
        .iter()
        .map(|&(key, title)| (key.to_owned(), Value::from(title)))
        .collect();
    let mut permissions = Map::new();
    for key in std::iter::once("").chain(
        department_keys
            .iter()
            .map(|name| policy::department_key(name)),
    ) {
        if !permissions.contains_key(key) {
            permissions.insert(key.to_owned(), json!(policy::visible(view.db, key)?));
        }
    }
    listing["department_sections"] = Value::Object(permissions);
    listing["help_recipient"] = recipient.into();
    Ok(listing)
}

impl Access {
    pub(super) fn staff(&mut self, view: &View<'_>) -> Checked<Value> {
        let assigned = recipient(view.db)?;
        let can_setup = (view.cfg["mode"] != "demo" || view.cfg["sellbird_external_mail"] == true)
            && assigned
                .as_deref()
                .is_some_and(|login| view.me["login"] == login);
        let statuses = self.snapshot(view, view.me, epoch_seconds()?)?;
        let mut response = if policy::manager(view.me) {
            admin_listing(view, assigned.as_deref().unwrap_or_default(), statuses)?
        } else {
            directory(view, can_setup, statuses)?
        };
        if can_setup {
            response["mail_setup"] = mail_setup(view.db)?;
        }
        Ok(response)
    }
}

/// Equivalent to employees._to_config. SQL-only administration and mailbox
/// fields must stay out of the config that is passed to report handlers.
pub(super) fn refresh(db: &Connection, cfg: &Value) -> Checked<Value> {
    let tx = if db.is_autocommit() {
        Some(db.unchecked_transaction()?)
    } else {
        None
    };
    let mut people = Vec::new();
    let revision: i64 = db.query_row(
        "SELECT staff_rev FROM main.ttk_rust_snapshot WHERE id=1",
        [],
        |row| row.get(0),
    )?;
    {
        let mut statement=db.prepare(
            "SELECT login,name,department,title,position,b24_user_id,onec_manager,visible,admin,absences,
                    listen_dept,view_dept_kpi,view_personnel FROM employees ORDER BY sort,name"
        )?;
        let mut rows = statement.query([])?;
        while let Some(row) = rows.next()? {
            let text = |key: &str| row.get::<_, Option<String>>(key);
            let flag = |key: &str| {
                row.get::<_, Option<bool>>(key)
                    .map(Option::unwrap_or_default)
            };
            let mut person = json!({
                "login":row.get::<_,String>("login")?,"name":text("name")?,
                "role":if flag("admin")?{"manager"}else{"employee"},
                "department":text("department")?,"title":text("title")?,"visible":flag("visible")?,
                "listen_dept":flag("listen_dept")?,"view_dept_kpi":flag("view_dept_kpi")?,
                "view_personnel":flag("view_personnel")?
            });
            if let Some(position) = text("position")?.filter(|s| !s.is_empty()) {
                person["position"] = position.into();
            }
            if let Some(id) = row
                .get::<_, Option<i64>>("b24_user_id")?
                .filter(|&n| n != 0)
            {
                person["b24_user_id"] = id.into();
            }
            if let Some(manager) = text("onec_manager")?.filter(|s| !s.is_empty()) {
                person["onec_manager"] = manager.into();
            }
            if let Some(raw) = text("absences")?.filter(|s| !s.is_empty()) {
                let list: Vec<Value> = serde_json::from_str(&raw)?;
                if !list.is_empty() {
                    person["absences"] = Value::Array(list);
                }
            }
            people.push(person);
        }
    }
    absences::apply(db, cfg, &mut people, false)?;
    if let Some(tx) = tx {
        tx.commit()?;
    }
    let mut result = cfg.clone();
    result["employees"] = Value::Array(people);
    result["staff_rev"] = revision.into();
    Ok(result)
}

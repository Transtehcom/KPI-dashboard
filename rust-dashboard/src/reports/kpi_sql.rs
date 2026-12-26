//! Direct SQLite projections for a month. Detailed card decoration stays isolated
//! in the compatibility layer. No browser responses are baked into the snapshot.
use super::*;
use chrono::Months;
use rusqlite::{params, OptionalExtension};
use ttk_dashboard::{kpi, personnel};

mod hr;
mod marketing;
fn array(x: &Value) -> &[Value] {
    x.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn id(x: &Value) -> String {
    match x {
        Value::String(x) => x.clone(),
        Value::Number(x) => x.to_string(),
        _ => String::new(),
    }
}
fn project(value: &Value, keys: &[&str]) -> Value {
    Value::Object(
        keys.iter()
            .filter_map(|&k| value.get(k).map(|v| (k.to_owned(), v.clone())))
            .collect(),
    )
}
fn tuples(db: &Connection, sql: &str, params: impl Params) -> Checked<Vec<Value>> {
    let mut statement = db.prepare(sql)?;
    let len = statement.column_count();
    let mut cursor = statement.query(params)?;
    let mut results = Vec::new();
    while let Some(row) = cursor.next()? {
        let mut cols = Vec::with_capacity(len);
        for col in 0..len {
            cols.push(match row.get_ref(col)? {
                ValueRef::Null => Value::Null,
                ValueRef::Integer(n) => Value::from(n),
                ValueRef::Real(n) => Value::from(n),
                ValueRef::Text(st) => Value::from(std::str::from_utf8(st)?),
                _ => return Err("unexpected binary column".into()),
            });
        }
        results.push(Value::Array(cols));
    }
    Ok(results)
}
fn column(rows: Vec<Value>) -> Value {
    Value::Array(rows.into_iter().map(|mut r| r[0].take()).collect())
}
fn mapping(rows: Vec<Value>) -> Value {
    Value::Object(
        rows.into_iter()
            .map(|mut r| (id(&r[0]), r[1].take()))
            .collect(),
    )
}
fn read_json(db: &Connection, sql: &str, params: impl Params) -> Checked<Value> {
    let s: Option<String> = db
        .query_row(sql, params, |r| r.get(0))
        .optional()?
        .flatten();
    Ok(match s {
        Some(x) => serde_json::from_str(&x)?,
        None => Value::Null,
    })
}
fn reviewed(db: &Connection, emp: &str, month: &str, code: &str, kind: &str) -> Checked<Value> {
    let decisions = match (code, kind) {
        ("base_development", "clients") => tuples(
            db,
            "SELECT ref,approved FROM client_approvals WHERE emp=? AND month=?",
            [emp, month],
        )?,
        ("qualified_leads", "leads") => tuples(
            db,
            "SELECT ref,approved FROM lead_approvals WHERE emp=? AND month=?",
            [emp, month],
        )?,
        _ => tuples(
            db,
            "SELECT ref,approved FROM kpi_decisions WHERE emp=? AND month=? AND code=? AND kind=?",
            [emp, month, code, kind],
        )?,
    };
    let excluded = tuples(
        db,
        "SELECT ref FROM kpi_exclusions WHERE emp=? AND month=? AND code=? AND kind=?",
        [emp, month, code, kind],
    )?;
    Ok(json!({"decisions":mapping(decisions),"excluded":column(excluded)}))
}
fn excluded(review: &Value, key: &str) -> bool {
    array(&review["excluded"]).iter().any(|x| x == key)
}
fn approved(review: &Value, key: &str, default: bool) -> bool {
    !excluded(review, key) && review["decisions"].get(key).map(yes).unwrap_or(default)
}
fn decision(r: &Value, kind: &str, key: &str, label: &str, auto: Option<bool>) -> Value {
    json!({"kind":kind,"ref":key,"label":if label.is_empty(){key}else{label},"auto":auto,
        "value":r["decisions"][key],"excluded":excluded(r,key)})
}
fn lead_identity(code: &str, key: &str, record: &Value) -> String {
    if code == "marketing_companies" && yes(&record["company"]) {
        id(&record["company"])
    } else {
        format!("lead:{key}")
    }
}
fn month_before(month: &str, delta: u32) -> Checked<String> {
    Ok(format!("{month}-01")
        .parse::<NaiveDate>()?
        .checked_sub_months(Months::new(delta))
        .ok_or("period")?
        .format("%Y-%m")
        .to_string())
}
fn apply(input: &Value) -> Checked<Value> {
    kpi::dispatch(input).ok_or_else(|| "unsupported KPI input".into())
}
fn items(pos: &Value, month: &str) -> Checked<Vec<Value>> {
    let mut result = vec![];
    for chosen in array(&apply(
        &json!({"op":"rules","month":month,"items":pos["items"]}),
    )?) {
        let mut item = pos["items"][i(&chosen["index"]) as usize].clone();
        item["weight"] = chosen["weight"].clone();
        item["n"] = chosen["n"].clone();
        result.push(item);
    }
    Ok(result)
}
fn visible(p: &Value) -> bool {
    yes(&p["position"]) && p.get("visible").map(yes).unwrap_or(p["role"] != "manager")
}
fn periods(v: &View<'_>, e: &Value, month: &str) -> Checked<Value> {
    let absences = array(&e["absences"])
        .iter()
        .filter(|x| {
            !yes(&x["informational"])
                && x["kind"] != "truancy"
                && s(&x["from"]).get(..7).is_some_and(|t| t <= month)
                && s(&x["to"]).get(..7).is_none_or(|t| t >= month)
        })
        .map(|d| json!([d["from"], d["to"]]))
        .collect::<Vec<_>>();
    apply(
        &json!({"op":"calendar","month":month,"today":v.now.date(),"absences":absences,
        "workdays":v.cfg["workdays"],"holidays":v.cfg["holidays"]}),
    )
}

struct Projection<'a, 'b> {
    v: &'a View<'b>,
    coverage: Value,
    hr: Option<Value>,
    calendar: HashMap<(String, String), Value>,
}
impl<'a, 'b> Projection<'a, 'b> {
    fn new(v: &'a View<'b>) -> Checked<Self> {
        let range = tuples(
            v.db,
            "SELECT dataset,date_from,date_to FROM dataset_state",
            [],
        )?;
        let coverage = Value::Object(
            range
                .iter()
                .map(|r| (id(&r[0]), json!([r[1], r[2]])))
                .collect(),
        );
        Ok(Self {
            v,
            coverage,
            hr: None,
            calendar: HashMap::new(),
        })
    }
    fn with_coverage(&self, ctx: &Value, names: &[&str]) -> Value {
        json!({"first":ctx["first"],"asof":ctx["asof"],"coverage":project(&self.coverage,names)})
    }
    fn facts(&self, emp: &Value, ctx: &Value, spec: &Value) -> Checked<Value> {
        let v = self.v;
        let db = v.db;
        let login = s(&emp["login"]);
        let month = s(&ctx["month"]);
        let code = s(&spec["code"]);
        let param = &spec["params"];
        let first = s(&ctx["first"]);
        let last = s(&ctx["last"]);
        let through = format!("{last}T23:59:59");
        let review = |kind: &str| reviewed(db, login, month, code, kind);
        let range = [login, first, last];
        let mut data = json!({});
        match code {
            "gross_profit"
            | "conversion_sales"
            | "conversion_kp_tenders"
            | "conversion_tender"
            | "supply_funnel" => {
                let supply = code == "supply_funnel";
                if code == "gross_profit" && param["metric"] != "revenue" {
                    return Err("legacy profit".into());
                }
                let names = &["conversion_orders", "kp", "tenders_1c", "supply_funnel"];
                data = self.with_coverage(ctx, names);
                data["orders"]=tuples(db,"SELECT id,order_key,status,amount FROM conversion_orders WHERE emp=? AND role=? AND dt>=? AND dt<=? ORDER BY dt,doc,id",
                    [login,if supply{"supply"}else{"sales"},first,last])?.into();
                data["order_review"] = review("order")?;
                if code == "gross_profit" {
                    let plan: Option<f64> = db
                        .query_row(
                            "SELECT value FROM plans WHERE emp=? AND month=? AND metric='revenue'",
                            [login, month],
                            |r| r.get(0),
                        )
                        .optional()?;
                    let team = &v.rules["sales_team_plan"];
                    if let Some(value) = plan {
                        data["plan"] = value.into();
                    } else if yes(&param["team_plan"]) && yes(team) {
                        let count = array(&v.cfg["employees"])
                            .iter()
                            .filter(|e| {
                                visible(e) && array(&team["positions"]).contains(&e["position"])
                            })
                            .count();
                        data["team"] = json!({"count":count,"total":team["monthly_total"]});
                    }
                } else {
                    let docs: &[(&str, &str)] = if supply {
                        &[("supply_request", "supply_funnel")]
                    } else {
                        &[("kp", "kp"), ("tender", "tenders_1c")]
                    };
                    data["documents"] = json!({});
                    data["reviews"] = json!({});
                    for &(kind, table) in docs {
                        let ids = column(tuples(
                            db,
                            &format!("SELECT id FROM {table} WHERE emp=? AND dt>=? AND dt<=?"),
                            range,
                        )?);
                        if yes(&ids) {
                            data["reviews"][kind] = review(kind)?;
                        }
                        data["documents"][kind] = ids;
                    }
                    if param.get("growth_vs_last_year").is_some() {
                        data["baseline"]=db.query_row("SELECT value FROM baselines WHERE emp=? AND metric='conversion_last_year'",[login],
                            |r|r.get::<_,Option<f64>>(0)).optional()?.flatten().into();
                    }
                }
            }
            "receivables_pm" | "receivables_overdue" | "tender_receivables" => {
                data = self.with_coverage(ctx, &["penalties"]);
                data["last"] = last.into();
                data["holidays"] = v.cfg["holidays"].clone();
                data["workdays"] = v.cfg["workdays"].clone();
                if code == "tender_receivables" || yes(&param["penalties_zero"]) {
                    data["fines"]=column(tuples(db,"SELECT '1c:'||id FROM penalties WHERE emp=? AND dt>=? AND dt<=?
                        UNION ALL SELECT 'manual:'||id FROM manual_penalties WHERE emp=? AND dt>=? AND dt<=?",
                        [login,first,last,login,first,last])?);
                    data["fine_review"] = review("penalty")?;
                    data["checked"] = db
                        .query_row(
                            "SELECT EXISTS(SELECT 1 FROM penalty_checks WHERE emp=? AND month=?)",
                            [login, month],
                            |r| r.get::<_, bool>(0),
                        )?
                        .into();
                }
                if code == "tender_receivables" {
                    data["guarantees"]=tuples(db,"SELECT id,kind,acts_date,unblock_date,return_date FROM guarantees WHERE emp=?",[login])?.into();
                    data["returns"] = review("contract_return")?;
                    data["applications"] = review("application_return")?;
                    data["any_penalty"] = db
                        .query_row("SELECT EXISTS(SELECT 1 FROM penalties)", [], |r| {
                            r.get::<_, bool>(0)
                        })?
                        .into();
                } else {
                    let onec = code == "receivables_overdue"
                        && db.query_row("SELECT EXISTS(SELECT 1 FROM receivables)", [], |r| {
                            r.get::<_, bool>(0)
                        })?;
                    data["onec"] = onec.into();
                    if onec {
                        data["rows"]=tuples(db,"SELECT id,ship_date,due_date,paid_date,amount,order_date,planned_amount,history FROM receivables WHERE emp=?",[login])?.into();
                        data["overrides"] = json!({});
                        for row in tuples(db,"SELECT m.ref,m.field,m.value FROM manual_fields m JOIN receivables r ON r.id=m.ref
                            WHERE m.tbl='receivables' AND m.field IN ('due_date','paid_date') AND r.emp=?",[login])?{
                            data["overrides"][s(&row[0])][s(&row[1])]=row[2].clone();
                        }
                    } else {
                        data["rows"]=tuples(db,"SELECT id,dt,due_date,paid_date,revenue FROM sales WHERE emp=? AND due_date IS NOT NULL",[login])?.into();
                    }
                    data["review"] = review(if onec { "receivable" } else { "sale_due" })?;
                    if code == "receivables_pm" {
                        data["payments"] = review("payment_on_time")?;
                    }
                }
            }
            "logistics_cargo_safety" | "logistics_documents" | "exec_discipline" => {
                if code == "logistics_cargo_safety"
                    || (code == "exec_discipline" && param["assessment_period"] != "month")
                {
                    let weeks = array(&ctx["weeks"]);
                    let mut values=tuples(db,"SELECT criterion,week,score FROM manual_scores WHERE emp=? AND score IS NOT NULL ORDER BY week",[login])?;
                    values.retain(|r| weeks.contains(&r[1]));
                    data["scores"] = values.into();
                    data["reviews"] = json!({});
                    let criteria = if code == "logistics_cargo_safety" {
                        vec!["cargo_safety"]
                    } else if let Some(values) = param["criteria"].as_array() {
                        values.iter().map(s).collect()
                    } else {
                        vec!["docs", "tasks"]
                    };
                    for c in criteria {
                        data["reviews"][c] = review(&format!("{c}_week"))?;
                    }
                } else {
                    let logistics = code == "logistics_documents";
                    let table = if logistics {
                        "forwarder_contracts"
                    } else {
                        "supply_contracts"
                    };
                    data = self.with_coverage(ctx, &[table]);
                    if logistics || param["docs_source"] == "contract_files" {
                        data["documents"]=tuples(db,&format!("SELECT id,has_contract FROM {table} WHERE emp=? AND dt BETWEEN ? AND ?"),range)?.into();
                        data["doc_review"] = review(if logistics {
                            "forwarder_order"
                        } else {
                            "supply_contracts"
                        })?;
                    } else {
                        data["score"]=db.query_row("SELECT score FROM monthly_scores WHERE emp=? AND month=? AND criterion='docs'",[login,month],|r|r.get::<_,Option<f64>>(0)).optional()?.flatten().into();
                        data["doc_review"] = review("docs_score")?;
                    }
                    if !logistics && yes(&emp["b24_user_id"]) {
                        let uid = i(&emp["b24_user_id"]);
                        let span = &self.coverage[format!("task_efficiency:{uid}")];
                        if !span.is_null() && s(&span[0]) <= first && first <= s(&span[1]) {
                            data["uid"] = uid.into();
                            data["task_coverage"] = span.clone();
                            data["now"] = v.now.format("%Y-%m-%dT%H:%M:%S").to_string().into();
                            data["task_review"] = review("tasks")?;
                            data["tasks"]=tuples(db,"SELECT id,responsible_id,creator_id,created,deadline,closed,status,accomplices,history FROM task_efficiency_tasks
                                WHERE responsible_id=? OR accomplices LIKE ?",params![uid,format!("%{uid}%")])?.into();
                        }
                    }
                }
            }
            "on_time_delivery" => {
                data = project(ctx, &["first", "last", "asof"]);
                data["today"] = v.now.date().to_string().into();
                data["rows"]=tuples(db,"SELECT id,customer_order_key,customer_order,customer_order_date,planned_date,customer_actual_date,complete,defect,defect_fixed_date
                    FROM supplier_orders WHERE emp=? ORDER BY dt,doc,id",[login])?.into();
                data["overrides"] = mapping(tuples(
                    db,
                    "SELECT substr(ref,10),value FROM manual_fields WHERE tbl='supplier_orders'
                    AND field='customer_actual_date' AND ref LIKE 'delivery:%'",
                    [],
                )?);
                data["review"] = review("customer_order")?;
            }
            "deferred_payment" => {
                data["rows"]=tuples(db,"SELECT id,doc,amount_novat,deferred_share,deferral_days,lot,customer_order,supplier
                  FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=?",range)?.into();
                data["review"] = review("supplier_order")?;
            }
            "competitive_purchases" => {
                let mut values = tuples(
                    db,
                    "SELECT id,lot,amount_novat,kp_count,single_source,emergency,justified
                     FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc",
                    range,
                )?;
                for r in &mut values {
                    r[1] = s(&r[1]).trim().to_lowercase().into();
                }
                data["rows"] = values.into();
                data["review"] = review("purchase")?;
            }
            "logistics_request_speed" => {
                data = self.with_coverage(ctx, &["transport_requests"]);
                data["rows"]=tuples(db,"SELECT id,status,history FROM transport_requests WHERE emp=? AND dt>=? AND dt<=? AND NOT coalesce(deleted,0)",range)?.into();
                data["review"] = review("transport_request")?;
                data["now"] = v.now.to_string().replace(' ', "T").into();
            }
            "logistics_budget" | "logistics_delivery" => {
                data = self.with_coverage(ctx, &["logistics_deliveries"]);
                data["rows"]=tuples(db,"SELECT order_key,order_status,planned_date,actual_date,expected_delivery_novat,actual_delivery_novat,actual_delivery_vat,shipment_pct
                    FROM logistics_deliveries WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,source_doc,id",range)?.into();
                data["review"] = review("customer_order")?;
                if code == "logistics_budget" {
                    data["inclusions"]=mapping(tuples(db,"SELECT ref,included FROM logistics_budget_inclusions WHERE emp=? AND month=?",[login,month])?);
                }
            }
            "base_development"
                if param.get("active_clients").is_some()
                    && param
                        .as_object()
                        .is_some_and(|p| p.keys().filter(|k| !k.starts_with('_')).count() == 1) =>
            {
                let previous = month_before(month, 1)?;
                data["candidates"] = if !yes(&ctx["in_progress"])
                    && db.query_row(
                        "SELECT EXISTS(SELECT 1 FROM clients_monthly WHERE month=?)",
                        [month],
                        |r| r.get::<_, bool>(0),
                    )? {
                    tuples(
                        db,
                        "SELECT id,need,strategy FROM clients_monthly WHERE emp=? AND month=?",
                        [login, month],
                    )?
                } else {
                    tuples(
                        db,
                        "SELECT id,need,strategy FROM clients WHERE emp=?",
                        [login],
                    )?
                }
                .into();
                data["previous"]=column(tuples(db,"SELECT id FROM clients_monthly WHERE emp=? AND month=? AND need=1 AND strategy=1",[login,&previous])?);
                data["review"] = review("clients")?;
                data["prior"] = reviewed(db, login, &previous, code, "clients")?;
            }
            "operational_activity" | "base_development" => {
                if yes(&param["calls_plain"])
                    || param.get("touches").is_some()
                    || param.get("active_clients").is_some()
                    || !yes(&param["result_calls_per_day"])
                {
                    return Err("legacy activity".into());
                }
                data = kpi::activity_data(v, login, first.parse()?, last.parse()?, param)
                    .ok_or("call filters")?;
                data["meetings"] = tuples(
                    db,
                    "SELECT id,dt,status,has_protocol,has_summary,closed_dt FROM activities
                    WHERE emp=? AND kind='meeting' AND dt>=? AND dt<=?",
                    [login, first, &through],
                )?
                .into();
                let tender = code == "base_development";
                let col = if tender { "out_of_tender" } else { "confirmed" };
                data["kp"]=tuples(db,&format!("SELECT id,dt,client,{col} FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id"),range)?.into();
                data["letters"]=tuples(db,"SELECT id,dt,deal FROM kp_letters WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id",[login,first,&through])?.into();
                data["kp_review"] = review("kp")?;
                data["call_review"] = review("calls")?;
                data["meeting_review"] = review("meetings")?;
                let since = s(&v.rules["kp_with_letters_from"]);
                let union = !since.is_empty() && month >= since;
                let journal = yes(&v.cfg["letters_sheet"]["url"]);
                data["union"] = union.into();
                data["journal"] = journal.into();
                data["days"] = v
                    .rules
                    .get("kp_letter_match_days")
                    .cloned()
                    .unwrap_or(7.into());
                if tender && !union && !journal {
                    data["known_outside"] = db
                        .query_row(
                            "SELECT EXISTS(SELECT 1 FROM kp WHERE out_of_tender IS NOT NULL)",
                            [],
                            |r| r.get::<_, bool>(0),
                        )?
                        .into();
                }
            }
            "qualified_leads" => {
                data["candidates"] = tuples(
                    db,
                    "SELECT id,qualified_date,need,budget,lpr,solvency,next_step FROM leads
                    WHERE emp=? AND (qualified_date BETWEEN ? AND ? OR first_contact BETWEEN ? AND ?
                    OR id IN (SELECT ref FROM lead_approvals WHERE emp=? AND month=?))",
                    [login, first, &through, first, &through, login, month],
                )?
                .into();
                data["review"] = review("leads")?;
            }
            "tender_operations" => {
                data["candidates"] = tuples(
                    db,
                    "SELECT id,status FROM tenders_1c WHERE emp=? AND dt>=? AND dt<=?",
                    range,
                )?
                .into();
                data["review"] = review("tenders")?;
            }
            _ => return Err("Unported facts".into()),
        }
        Ok(data)
    }

    fn month(&mut self, emp: &Value, month: &str) -> Checked<Value> {
        let v = self.v;
        let role = s(&emp["position"]);
        let pos = &v.rules["positions"][role];
        if pos.is_null() {
            return Err("unknown role".into());
        }
        let key = (s(&emp["login"]).to_owned(), month.to_owned());
        if let Some(result) = self.calendar.get(&key) {
            return Ok(result.clone());
        }
        let mut ctx = periods(v, emp, month)?;
        let draft = month < s(&pos["active_from"]) || yes(&pos["draft"]);
        let absent = i(&ctx["wd"]) > 0 && i(&ctx["days"]) >= i(&ctx["wd"]);
        let current = items(pos, month)?;
        let mut input = Vec::with_capacity(current.len());
        let mut hr_items = vec![];
        let mut evidence = Value::Null;
        if !draft && !absent && role == "marketing" {
            if !funnels::marketing_author(v.cfg).is_some_and(|who| who["login"] == emp["login"]) {
                return Err("unassigned marketing".into());
            }
            evidence = read_json(
                v.db,
                "SELECT trial FROM marketing_months WHERE login=? AND author=? AND month=?",
                [s(&emp["login"]), &id(&emp["b24_user_id"]), month],
            )?;
            if !evidence.is_null() && evidence["month"] != month {
                return Err("invalid month".into());
            }
        }
        let mut hr = Value::Null;
        if !draft && !absent && role == "hr" {
            if emp["b24_user_id"] != v.cfg["zup"]["hr_trial"]["hr_user_id"]
                || !yes(&emp["b24_user_id"])
            {
                return Err("unassigned HR".into());
            }
            if self.hr.is_none() {
                self.hr = Some(personnel::hr_facts(v)?);
            }
            hr = hr::facts(v, emp, &ctx, self.hr.as_ref().ok_or("missing HR facts")?)?;
        }
        for item in current {
            let mut fact = project(&item, &["code", "title", "weight", "n", "draft", "params"]);
            if draft || yes(&item["draft"]) || absent {
                fact["components"] = json!([]);
            } else if role == "marketing" {
                fact["components"] = json!([marketing_component(v, emp, &ctx, &item, &evidence)?]);
            } else if role == "hr" {
                let detail = hr::detail(v, emp, month, &item, &hr)?;
                for key in ["components", "hr_state", "hr_note"] {
                    if let Some(value) = detail.get(key) {
                        fact[key] = value.clone();
                    }
                }
                hr_items.push(detail);
            } else {
                fact["data"] = self.facts(emp, &ctx, &item)?;
            }
            input.push(fact);
        }
        ctx["op"] = "compute".into();
        ctx["employee"] = project(emp, &["login", "name", "position"]);
        ctx["position"] = project(
            pos,
            &[
                "title",
                "department",
                "salary",
                "kpi_bonus",
                "draft",
                "active_from",
                "fund_from",
                "setup_issues",
            ],
        );
        ctx["payout"] = v.rules["payout"].clone();
        ctx["items"] = input.into();
        let mut result = apply(&ctx)?;
        if !hr.is_null() {
            result["hr_summary"] = hr["summary"].take();
            let items = result["items"].as_array_mut().ok_or("HR items")?;
            for (item, detail) in items
                .iter_mut()
                .filter(|x| x["status"] != "draft")
                .zip(hr_items)
            {
                if let Value::Object(fields) = detail {
                    item.as_object_mut().ok_or("HR criterion")?.extend(fields);
                }
            }
        }
        self.calendar.insert(key, result.clone());
        Ok(result)
    }

    fn overview(&mut self, month: &str) -> Checked<Value> {
        let mut people = vec![];
        for employee in array(&self.v.cfg["employees"])
            .iter()
            .filter(|e| visible(e))
        {
            let current = self.month(employee, month)?;
            let mut earlier = vec![];
            for k in (1..=5).rev() {
                earlier.push(project(
                    &self.month(employee, &month_before(month, k)?)?,
                    &["month", "share", "payout"],
                ));
            }
            people.push(json!({"row":current,"previous":earlier}));
        }
        let mut positions = vec![];
        for (role, pos) in self.v.rules["positions"].as_object().ok_or("positions")? {
            let columns = items(pos, month)?
                .iter()
                .map(|item| project(item, &["n", "title", "weight"]))
                .collect::<Vec<_>>();
            positions.push(json!({"position":role,"title":pos["title"],"department":pos["department"],"columns":columns}));
        }
        let mut result = apply(
            &json!({"op":"overview","month":month,"employees":people,"positions":positions}),
        )?;
        let Some(author) = funnels::marketing_author(self.v.cfg) else {
            return Ok(result);
        };
        let groups = result["groups"].as_array_mut().ok_or("groups")?;
        for group in groups.iter_mut().filter(|g| g["position"] == "marketing") {
            let employees = group["employees"].as_array_mut().ok_or("employees")?;
            if let Some(person) = employees
                .iter_mut()
                .find(|e| e["login"] == author["login"] && yes(&e["draft"]))
            {
                let trial = read_json(
                    self.v.db,
                    "SELECT trial FROM marketing_months WHERE login=? AND author=? AND month=?",
                    [s(&author["login"]), &id(&author["b24_user_id"]), month],
                )?;
                if trial["month"] == month && trial["items"].is_object() {
                    person["trial_scores"] = trial_scores(&trial["items"]);
                    group["trial"] = true.into();
                }
            }
        }
        Ok(result)
    }
    fn card(&mut self, emp: &Value, month: &str, reviewing: bool) -> Option<Value> {
        use ttk_dashboard::employee;
        let v = self.v;
        let role = s(&emp["position"]);
        if !employee::supports(role) && !matches!(role, "marketing" | "hr") {
            return None;
        }
        let pos = &v.rules["positions"][role];
        let report = self.month(emp, month).ok()?;
        let trend = if reviewing {
            Value::Null
        } else {
            self.trend(emp, month, month.get(..4)?).ok()?
        };
        let ctx = periods(v, emp, month).ok()?;
        let rules = items(pos, month).ok()?;
        if matches!(role, "marketing" | "hr") {
            let mut detail = employee::build_base(v, emp, report, &ctx, &rules, trend)?;
            if role == "marketing" {
                marketing::detail(v, emp, &ctx, &mut detail, &rules).ok()?;
            } else if !reviewing {
                hr::authorize(v, emp, month, &mut detail)?;
            }
            if !reviewing {
                for item in detail["items"].as_array_mut()? {
                    if let Some(list) = item.get_mut("review_rows").and_then(Value::as_array_mut) {
                        list.retain(|row| !yes(&row["excluded"]));
                    }
                }
            }
            Some(detail)
        } else if reviewing {
            employee::review_card(v, emp, report, &ctx, &rules)
        } else {
            employee::build(v, emp, report, &ctx, &rules, trend)
        }
    }
    fn trend(&mut self, emp: &Value, month: &str, year: &str) -> Checked<Value> {
        let mut list = vec![];
        if year.is_empty() {
            for offset in (0..6).rev() {
                list.push(self.month(emp, &month_before(month, offset)?)?);
            }
            return apply(&json!({"op":"trend","rows":list}));
        }
        let today = self.v.now.format("%Y-%m").to_string();
        for m in 1..=12 {
            let key = format!("{year}-{m:02}");
            if key <= today {
                list.push(self.month(emp, &key)?);
            }
        }
        apply(&json!({"op":"year_trend","year":year,"current":today,"rows":list}))
    }
}

// Pre-launch reports display saved indicators without later manual overrides.
fn trial_scores(data: &Value) -> Value {
    let ratio = |entry: &Value, num: &str, den: &str, factor: f64| -> Option<f64> {
        let target = entry[den].as_f64()?;
        if target == 0. {
            return None;
        }
        Some((entry[num].as_f64()? / target / factor).min(1.))
    };
    let queue = &data["marketing_inbound"];
    let overdue = queue["overdue"].as_array().and_then(|list| {
        if list.is_empty() {
            verified_zero(queue, queue["recent"].as_i64()?, queue["total"].as_i64())
        } else {
            Some(list.len())
        }
    });
    json!({
        "marketing_companies":ratio(&data["marketing_companies"],"candidates","goal",1.),
        "marketing_investments":ratio(&data["marketing_investments"],"candidates","goal",1.),
        "marketing_inbound":overdue.map(|c| if c==0{1.0}else{0.0}),
        "marketing_crm":null,"marketing_materials":null,
        "marketing_discipline":ratio(&data["marketing_discipline"],"ontime","due",0.95)
    })
}
fn inbound(data: &Value, review: &Value) -> Option<usize> {
    let overdue = data["overdue"].as_array()?;
    if data.get("rows").is_some() && !data["rows"].is_array() {
        return None;
    }
    let full = data["rows"].is_array();
    let mut recent = if full { 0 } else { data["recent"].as_i64()? };
    let mut total = data["total"].as_i64();
    let mut count = 0;
    for row in data["rows"].as_array().unwrap_or(overdue) {
        let key = id(&row["id"]);
        if key.is_empty() {
            count += 1;
        } else if excluded(review, &key) {
            total = total.map(|n| n - 1);
        } else if approved(
            review,
            &key,
            full && row["days"].as_i64().is_some_and(|x| x <= 2),
        ) {
            recent += 1;
        } else {
            count += 1;
        }
    }
    if count > 0 {
        return Some(count);
    }
    verified_zero(data, recent, total)
}
fn verified_zero(data: &Value, recent: i64, total: Option<i64>) -> Option<usize> {
    if data["unknown"] != 0 || recent < 0 {
        return None;
    }
    if let (Some(t), Some(sales)) = (total, data["sales"].as_i64()) {
        if t != recent + sales {
            return None;
        }
    }
    Some(0)
}

fn marketing_component(
    v: &View<'_>,
    emp: &Value,
    ctx: &Value,
    item: &Value,
    snapshot: &Value,
) -> Checked<Value> {
    let code = s(&item["code"]);
    let data = &snapshot["items"][code];
    let month = s(&ctx["month"]);
    let login = s(&emp["login"]);
    let review = |kind: &str| reviewed(v.db, login, month, code, kind);
    let mut component =
        json!({"source":"Битрикс24","target":item["params"]["target"],"op":">=","fact":null});
    match code {
        "marketing_companies" | "marketing_investments" => {
            if let Some(entries) = data["rows"].as_array() {
                let r = review("leads")?;
                let mut unique = HashSet::new();
                for record in entries {
                    let key = id(&record["id"]);
                    if approved(&r, &key, record["strict"] == "review") {
                        unique.insert(lead_identity(code, &key, record));
                    }
                }
                component["fact"] = unique.len().into();
            }
        }
        "marketing_inbound" => {
            component["op"] = "<=".into();
            component["fact"] = inbound(data, &review("incoming")?).into();
        }
        "marketing_crm" | "marketing_materials" => {
            if !yes(&ctx["future"]) {
                component["source"] = "Оценка руководителя".into();
                let score =
                    v.db.query_row(
                        "SELECT score FROM monthly_scores WHERE emp=? AND month=? AND criterion=?",
                        [login, month, code],
                        |r| r.get::<_, Option<f64>>(0),
                    )
                    .optional()?
                    .flatten();
                component["fact"] = score.map(|s| s / 100.).into();
            }
        }
        "marketing_discipline" => {
            let mut due = i(&data["due"]);
            let mut ok = i(&data["ontime"]);
            if yes(&data["rows"]) {
                let r = review("discipline")?;
                due = 0;
                ok = 0;
                for task in array(&data["rows"]) {
                    let key = id(&task["id"]);
                    if task["status"] == "future" || excluded(&r, &key) {
                        continue;
                    }
                    due += 1;
                    ok += i64::from(approved(&r, &key, task["status"] == "ok"));
                }
            }
            if due > 0 {
                component["fact"] = (ok as f64 / due as f64).into();
            }
        }
        _ => return Err("marketing criterion".into()),
    }
    Ok(component)
}

/// The same card drives the table, validation of a correction and the recycle bin.
pub(super) fn for_review(v: &View<'_>, emp: &Value, month: &str) -> Option<Value> {
    if v.me["role"] != "manager" {
        return None;
    }
    let query = HashMap::from([
        ("login".into(), s(&emp["login"]).to_owned()),
        ("month".into(), month.to_owned()),
    ]);
    let card = View {
        path: "/api/employee",
        method: "GET",
        q: &query,
        ..*v
    };
    Projection::new(&card).ok()?.card(emp, month, true)
}

/// Unknown rule combinations are left to the unmodified calculation engine.
pub fn respond(v: &View<'_>) -> Option<Reply> {
    let current = v.now.format("%Y-%m").to_string();
    let month = if q(v, "month").is_empty() {
        &current
    } else {
        q(v, "month")
    };
    let tx = v.db.unchecked_transaction().ok()?;
    let mut reader = Projection::new(v).ok()?;
    let result = if v.path == "/api/overview" {
        if v.me["role"] != "manager" {
            return Some(Ok((403, json!({"error":"Доступно только руководителю"}))));
        }
        reader.overview(month).ok()?
    } else {
        let login = if q(v, "login").is_empty() {
            s(&v.me["login"])
        } else {
            q(v, "login")
        };
        let Some(emp) = roster(v).find(|e| e["login"] == login && yes(&e["position"])) else {
            return Some(Ok((404, json!({"error":"Сотрудник не найден"}))));
        };
        if v.path == "/api/employee" {
            reader.card(emp, month, false)?
        } else {
            let year = q(v, "year");
            if v.q.contains_key("year")
                && (year.len() != 4 || !year.bytes().all(|c| c.is_ascii_digit()) || year == "0000")
            {
                return Some(Ok((
                    400,
                    json!({"error":"Укажите год четырьмя цифрами от 0001 до 9999"}),
                )));
            }
            json!({"trend":reader.trend(emp,month,year).ok()?})
        }
    };
    tx.commit().ok()?;
    Some(Ok((200, result)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn historical_marketing_only_reads_available_evidence() {
        let mut history = json!({"marketing_companies":{"candidates":2,"goal":1},
            "marketing_inbound":{"overdue":[],"recent":0,"unknown":0,"total":3,"sales":3},
            "marketing_discipline":{"ontime":95,"due":100}});
        let scores = trial_scores(&history);
        assert_eq!(scores["marketing_companies"], 1.);
        assert_eq!(scores["marketing_discipline"], 1.);
        assert_eq!(scores["marketing_inbound"], 1.);
        assert!(scores["marketing_crm"].is_null() && scores["marketing_investments"].is_null());
        history["marketing_inbound"]["total"] = 4.into();
        assert!(trial_scores(&history)["marketing_inbound"].is_null());
    }
    #[test]
    fn marketing_never_scores_partial_import_as_zero_overdue() {
        let clear = json!({"overdue":[],"recent":0,"unknown":0,"total":12,"sales":12});
        let empty = json!({"excluded":[],"decisions":{}});
        assert_eq!(inbound(&clear, &empty), Some(0));
        assert_eq!(inbound(&Value::Null, &empty), None);
        let mut partial = clear.clone();
        partial["rows"] = Value::Null;
        assert_eq!(inbound(&partial, &empty), None);
        partial = clear.clone();
        partial["total"] = 13.into();
        assert_eq!(inbound(&partial, &empty), None);
        partial["rows"] = json!([{"id":"a","days":3}]);
        assert_eq!(inbound(&partial, &empty), Some(1));
        assert_eq!(inbound(&partial, &json!({"excluded":["a"]})), Some(0));
    }
}

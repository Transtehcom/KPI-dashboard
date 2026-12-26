use super::*;
const SQL: &str = include_str!("../operations_fixture.sql");
const DETAIL: &str = "/api/operations/document";
const HISTORY: &str = "/api/operations/prices";
const COMPARE: &str = "/api/operations/price-comparison";
const SCOPE: &str = "/api/operations/item-scope";
const PRICE: &str = "/api/operations/price-approval";
const DEADLINE: &str = "/api/operations/deadline-approval";
const R1: &str = "onec:b:supply:r1";
const R2: &str = "onec:b:supply:r2";
const R3: &str = "onec:b:supply:r3";
fn read(user: &str, path: &str, id: &str) -> Value {
    json!({"login":user,"path":path,"q":{"id":id,"item_id":"a"}})
}
fn post(user: &str, path: &str, body: Value) -> Value {
    json!({"login":user,"path":path,"method":"POST","body":body})
}
fn call(db: &Connection, case: Value) -> (u16, Value) {
    request(db, &cfg(), &case)
}

#[test]
fn historical_detail_never_reveals_other_owners_or_later_versions() {
    let c = db(SQL);
    assert_eq!(call(&c, read("first", DETAIL, "switched")).0, 404);
    assert_eq!(call(&c, read("first", DETAIL, R3)).0, 404);
    assert_eq!(call(&c, read("lead", DETAIL, R3)).0, 200);
    assert_eq!(call(&c, read("lead", DETAIL, "task")).0, 404);
    assert_eq!(call(&c, read("first", DETAIL, "call")).0, 404);
    assert_eq!(call(&c, read("other", DETAIL, R3)).0, 403);
    let mut before = read("first", DETAIL, "switched");
    before["q"]["date_to"] = json!("2026-04-02");
    let (status, past) = call(&c, before);
    assert_eq!(status, 200);
    assert_eq!(past["document"]["title"], "owner first");
    assert_eq!(past["history"].as_array().unwrap().len(), 1);
    let (_, current) = call(&c, read("first", DETAIL, "moved"));
    assert_eq!(current["history"].as_array().unwrap().len(), 1);
    assert_eq!(current["document"]["due"], "2026-04-06T23:59:59");
}

#[test]
fn supply_comparison_returns_only_the_requested_item_fields() {
    let c = db(SQL);
    let (status, reply) = call(&c, read("admin", COMPARE, R2));
    assert_eq!(status, 200);
    assert_eq!(reply["items"][0]["previous_price"]["price"], 110.0);
    assert_eq!(reply["items"][0]["previous_price"]["delta"], 10.0);
    assert!(reply["items"][0].get("offers").is_none());
    assert_eq!(call(&c, read("admin", COMPARE, R3)).0, 400);
    let (_, history) = call(&c, read("admin", HISTORY, R3));
    assert_eq!(history["history"]["supplier_count"], 1);
    assert_eq!(history["history"]["median"], 120.0);
    assert_eq!(history["history"]["estimate"], 240.0);
    assert_eq!(
        history["history"]["offers"][0]["exclusion_reasons"],
        json!(["quantity_mismatch"])
    );
    assert_eq!(
        call(&c, read("lead", HISTORY, R3)).1["history"]["offers"],
        json!([])
    );
}

#[test]
fn manager_approvals_are_append_only_and_visible_only_in_later_snapshots() {
    let c = db(SQL);
    let approval = json!({"request_id":R3,"item_id":"a","supplier_id":"s1"});
    assert_eq!(call(&c, post("lead", PRICE, approval.clone())).0, 403);
    assert_eq!(call(&c, post("admin", PRICE, approval)).0, 200);
    let (_, history) = call(&c, read("admin", HISTORY, R3));
    assert_eq!(history["history"]["supplier_count"], 2);
    assert_eq!(history["history"]["median"], 115.0);
    assert_eq!(history["history"]["offers"][0]["quantity_approved"], true);
    let (_, detail) = call(&c, read("admin", DETAIL, R3));
    assert_eq!(detail["document"]["estimate_total"], 230.0);
    let decision = json!({"request_id":R3,"item_id":"a","included":false,"reason":"  duplicate  "});
    assert_eq!(call(&c, post("admin", SCOPE, decision)).0, 200);
    assert_eq!(
        call(
            &c,
            post(
                "admin",
                DEADLINE,
                json!({"request_id":R3,"due":"2026-04-05","reason":"ok"})
            )
        )
        .0,
        200
    );
    let (_, after) = call(&c, read("admin", DETAIL, R3));
    assert_eq!(after["document"]["required_count"], 0);
    assert_eq!(
        after["document"]["items"][0]["scope"]["reason"],
        "duplicate"
    );
    assert_eq!(after["document"]["due_change_pending"], false);
    assert_eq!(after["document"]["due"], "2026-04-05T23:59:59");
    let mut old = read("admin", DETAIL, R3);
    old["q"]["date_to"] = json!("2026-04-03");
    let (_, before) = call(&c, old);
    assert_eq!(before["document"]["required_count"], 1);
    assert_eq!(before["document"]["due"], "2026-04-03T23:59:59");
    assert_eq!(
        before["document"]["items"][0]["history"]["supplier_count"],
        1
    );
    assert_eq!(
        call(
            &c,
            post(
                "admin",
                SCOPE,
                json!({"request_id":R3,"item_id":"a","included":true})
            )
        )
        .0,
        200
    );
    let audits: i64 = c
        .query_row(
            "SELECT COUNT(*) FROM operations_item_scope WHERE request_id=?1",
            [R3],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(audits, 2);
    let writes: i64 = c
        .query_row(
            "SELECT COUNT(*) FROM operations_snapshots WHERE entity_id=?1",
            [R3],
            |r| r.get(0),
        )
        .unwrap();
    assert_eq!(writes, 2);
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_details_access_and_approvals() {
    let mut cases = Vec::new();
    for user in ["admin", "lead", "first", "other"] {
        for id in [
            "T",
            "SO",
            "KP",
            "call",
            "task",
            "transport",
            "deal",
            "act",
            "standalone",
            "switched",
            "old",
            "moved",
            R1,
            R2,
            R3,
            "missing",
        ] {
            cases.push(read(user, DETAIL, id));
        }
        for id in [R1, R2, R3, "T", "missing"] {
            cases.push(read(user, HISTORY, id));
            cases.push(read(user, COMPARE, id));
        }
        for d in ["2026-03-20", "2026-04-01", "2026-04-03", "bad"] {
            cases.push(
                json!({"login":user,"path":DETAIL,"q":{"request_id":"switched","date_to":d}}),
            );
        }
        for route in [SCOPE, PRICE, DEADLINE] {
            cases.push(post(user, route, json!({"request_id":"missing"})));
        }
        if user != "admin" {
            cases.push(post(
                user,
                SCOPE,
                json!({"request_id":R3,"item_id":"a","included":true}),
            ));
            cases.push(post(
                user,
                DEADLINE,
                json!({"request_id":R3,"due":"2026-06-01","reason":"x"}),
            ));
        }
    }
    for body in [
        json!({"request_id":R3,"item_id":"unknown","included":true}),
        json!({"request_id":R3,"item_id":"a","included":1}),
        json!({"request_id":R3,"item_id":"a","included":false,"reason":"  "}),
        json!({"request_id":R3,"item_id":"a","included":false,"reason":" exclude "}),
        json!({"request_id":R3,"item_id":"a","included":true}),
    ] {
        cases.push(post("admin", SCOPE, body));
        cases.push(read("admin", DETAIL, R3));
    }
    for due in ["", "bad", "2026-04-05", "2026-04-05T07:35:10+03:00"] {
        cases.push(post(
            "admin",
            DEADLINE,
            json!({"request_id":R3,"reason":" date ","due":due}),
        ));
        cases.push(read("admin", DETAIL, R3));
    }
    for supplier in ["not-found", "s1", "s2"] {
        cases.push(post(
            "admin",
            PRICE,
            json!({"request_id":R3,"item_id":"a","supplier_id":supplier}),
        ));
        cases.push(read("admin", HISTORY, R3));
        cases.push(read("admin", DETAIL, R3));
    }
    cases.push(json!({"login":"admin","path":"/api/operations","q":{"kind":"supply","date_from":"2026-04-01"}}));
    parity(&cfg(), SQL, cases);
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_price_conditions_and_ambiguous_prior_quotes() {
    let sql = format!(
        "{SQL}{}",
        r#"
    INSERT INTO operations_snapshots(source,entity_id,observed_at,payload) VALUES
      ('onec','onec:b:supply:twin','2026-04-01T10:00:00',
       '{"id":"onec:b:supply:twin","kind":"supply","date":"2026-04-01","number":"twin","owner":"other","status":"Отработана","closed_at":"2026-04-01T11:30:00","items":[{"id":"b","item_id":"p","unit_id":"u","unit":"шт","quantity":1,"selected_supplier_id":"s3","selected_price":110}]}'),
      ('onec','old','2026-04-01T10:00:00',
       '{"id":"old","kind":"supply","owner":"other","items":[{"id":"line","nomenclature":"Сталь","lot":"L1","offers":[
        {"id":"1","supplier_id":"vendor","price":"25","unit":"шт","currency":"RUB","vat_included":false,"quantity":1,"delivery":"Самовывоз","quote_date":"2026-04-02"},
        {"id":"2","supplier_id":"range","price":23,"unit":"шт","currency":"RUB","vat_included":false,"quantity_min":0,"quantity_max":10,"delivery":"Самовывоз","first_seen_at":"2026-04-03T11:00:00","is_initial":false},
        {"id":"3","supplier_id":"range","price":18,"unit":"шт","currency":"RUB","vat_included":false,"quantity_min":0,"quantity_max":10,"delivery":"Самовывоз","first_seen_at":"2026-04-01","is_initial":false},
        {"id":"4","supplier_id":"expired","price":16,"unit":"т","currency":"USD","vat_included":true,"quantity":1,"valid_until":"2026-04-02","offered_at":"2026-03-01"},
        {"id":"5","supplier_id":"unknown","price":27.5,"unit":"шт","currency":"RUB","delivery":"Самовывоз","offered_at":"2026-04-02"},
        {"id":"6","price":0,"quote_date":"2026-05-01"},
        {"id":"7","price":12,"first_seen_at":"2026-03-01","is_initial":true}
        ]}]}'),
      ('onec','target','2026-04-04T10:00:00',
       '{"id":"target","kind":"supply","owner":"other","items":[{"id":"a","nomenclature":"Сталь","lot":"L1","unit":"шт","currency":"RUB","vat_included":false,"delivery":"Самовывоз","drawing":"  Straße   Ст3  ","revision":"A","quantity":0.000002,"selected_price":500,"offers":[{"supplier_id":"own","price":500}]}]}');
    "#
    );
    let mut cases = vec![read("admin", COMPARE, R2), read("admin", HISTORY, "target")];
    for supplier in ["vendor", "unknown"] {
        cases.push(post(
            "admin",
            PRICE,
            json!({"request_id":"target","item_id":"a","supplier_id":supplier}),
        ));
        cases.push(read("admin", HISTORY, "target"));
        cases.push(read("admin", DETAIL, "target"));
    }
    parity(&cfg(), &sql, cases);
}

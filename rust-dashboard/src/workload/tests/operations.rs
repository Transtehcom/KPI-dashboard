use super::*;
const OPS: &str = "/api/operations";
const SQL: &str = include_str!("../operations_fixture.sql");
fn panel(c: &Connection, user: &str, kind: &str) -> Value {
    let (status, result) = request(
        c,
        &cfg(),
        &json!({"login":user,"path":OPS,"q":{"kind":kind,"date_from":"2026-04-01","date_to":"2026-04-04"}}),
    );
    assert_eq!(status, 200, "{result}");
    result
}
fn find<'a>(result: &'a Value, id: &str) -> &'a Value {
    result["records"]
        .as_array()
        .unwrap()
        .iter()
        .find(|r| r["id"] == id)
        .unwrap()
}

#[test]
fn supply_reference_keeps_unknown_completion_and_uses_last_success() {
    let c = db(SQL);
    let response = panel(&c, "admin", "supply");
    assert_eq!(
        response["coverage"]["queue_asof"]["onec"],
        "2026-04-04T11:00:00"
    );
    assert_eq!(response["results"]["closed_without_fact"], 1);
    assert_eq!(response["results"]["closed_without_plan"], 1);
    let r2 = find(&response, "onec:b:supply:r2");
    assert_eq!(r2["has_price_pair"], true);
    assert_eq!(r2["required_count"], 1);
    assert_eq!(r2["selected_total"], 240.0);
    assert_eq!(r2["timeliness"], "review");
    assert_eq!(r2["items"], json!([]));
    let r3 = find(&response, "onec:b:supply:r3");
    assert_eq!(r3["due_change_pending"], true);
    assert_eq!(r3["due"], "2026-04-03T23:59:59");
    assert_eq!(r3["timeliness"], "overdue");
    assert_eq!(find(&response, "onec:b:supply:r4")["timeliness"], "open");
}

#[test]
fn sales_links_do_not_merge_unrelated_orders_or_expose_changed_owners() {
    let c = db(SQL);
    let all = panel(&c, "admin", "sales");
    assert_eq!(find(&all, "T")["active_obligation_id"], "onec:b:supply:r3");
    assert_eq!(find(&all, "SO2")["active_obligation_id"], "SO2");
    assert_eq!(find(&all, "moved")["due_change_pending"], true);
    let lead = panel(&c, "lead", "sales");
    assert_eq!(find(&lead, "moved")["due"], "2026-04-06T23:59:59");
    assert!(!lead["records"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r["id"] == "switched" || r["id"] == "old"));
    assert!(lead["employees"]
        .as_array()
        .unwrap()
        .iter()
        .all(|e| e["login"] != "other"));
    let own = panel(&c, "first", "sales");
    assert!(own["records"]
        .as_array()
        .unwrap()
        .iter()
        .all(|r| r["owner"] == "first"));
    assert_eq!(
        request(
            &c,
            &cfg(),
            &json!({"login":"first","path":OPS,"q":{"kind":"supply"}})
        )
        .0,
        403
    );
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_operations_matrix() {
    let mut cases = Vec::new();
    for (user, kind) in [
        ("admin", "sales"),
        ("admin", "supply"),
        ("first", "sales"),
        ("lead", "sales"),
    ] {
        for (start, end) in [
            ("2026-03-01", "2026-03-27"),
            ("2026-03-01", "2026-04-01"),
            ("2026-04-02", "2026-04-03"),
            ("2026-04-01", "2026-04-04"),
            ("2026-04-04", "2026-04-07"),
        ] {
            cases.push(
                json!({"login":user,"path":OPS,"q":{"kind":kind,"date_from":start,"date_to":end}}),
            );
        }
        for emp in ["first", "other", "lead", "Все"] {
            for channel in ["Все", "Прямые", "Тендеры"] {
                cases.push(json!({"login":user,"path":OPS,"q":{"kind":kind,"emp":emp,"channel":channel,"date_from":"2026-04-01"}}));
            }
        }
        cases.push(json!({"login":user,"path":OPS,"q":{"kind":kind}}));
    }
    for q in [
        json!({"kind":"wrong"}),
        json!({"date_to":"bad"}),
        json!({"date_from":"2026-05-01"}),
        json!({"channel":"bad"}),
        json!({"emp":"bad"}),
        json!({"month":"bad"}),
    ] {
        cases.push(json!({"login":"admin","path":OPS,"q":q}));
    }
    for user in ["first", "lead", "loglead", "other"] {
        cases.push(json!({"login":user,"path":OPS,"q":{"kind":"supply"}}));
        cases.push(json!({"login":user,"path":OPS,"q":{"kind":"sales"}}));
    }
    parity(&cfg(), SQL, cases);
}

const SUMMARIES: &str = r#"
INSERT INTO operations_snapshots(source,entity_id,observed_at,payload,summary) VALUES
 ('onec','onec:b:supply:r7','2026-04-04T10:00:00','{"id":"onec:b:supply:r7","kind":"supply","owner":"first","items":[]}',
  '{"id":"onec:b:supply:r7","kind":"supply","owner":"first","items":[
   {"id":"a","quantity":2.5,"selected_price":12,"selected_supplier_id":"s","has_price":true},
   {"id":"b","quantity":null,"selected_price":null,"has_price":true},
   {"id":"c","quantity":null,"selected_price":2,"has_price":false},
   {"id":"d","quantity":1,"selected_price":11,"selected_supplier_id":"s","has_price":false}]}'),
 ('onec','onec:b:supply:r8','2026-04-04T10:00:00','{"id":"onec:b:supply:r8","kind":"supply","owner":"first","items":[]}',
  '{"id":"onec:b:supply:r8","kind":"supply","owner":"first","items":[
   {"id":"a","currency":"RUB","quantity":2,"selected_price":5,"selected_supplier_id":"s","has_price":true},
   {"id":"b","currency":"EUR","quantity":4,"selected_price":"5.0","selected_supplier_id":"s","has_price":true}]}'),
 ('onec','K','2026-04-04T09:00:00','{"id":"K","kind":"kp","owner":"first","items":[]}',
  '{"id":"K","kind":"kp","owner":"first","items":[{"quantity":1},{"quantity":0.0}],"links":["T"]}');
INSERT INTO operations_item_scope(request_id,item_id,included,reason,author,created_at)
 VALUES('onec:b:supply:r7','c',0,'outside','admin','2026-04-04T10:20:00');
"#;

#[test]
fn historical_filter_supports_iso_week_without_accepting_non_dates() {
    let c = db(SQL);
    let query = |date: &str| {
        request(
            &c,
            &cfg(),
            &json!({"login":"admin","path":OPS,"q":{"date_from":date}}),
        )
    };
    let (status, result) = query("2026-W14-1");
    assert_eq!(status, 200);
    assert_eq!(result["date_from"], "2026-03-30");
    assert_eq!(query("2026W141").1, result);
    assert_eq!(query("2026-W14").1, result);
    assert_eq!(query("2026-W54").0, 400);
}

#[test]
fn compact_items_never_sum_mixed_currencies_or_count_exclusions() {
    let c = db(&format!("{SQL}{SUMMARIES}"));
    let data = panel(&c, "admin", "supply");
    let r7 = find(&data, "onec:b:supply:r7");
    assert_eq!(r7["required_count"], 3);
    assert_eq!(r7["filled_count"], 3);
    assert_eq!(r7["selected_total"], 41.);
    assert!(find(&data, "onec:b:supply:r8")
        .get("selected_total")
        .is_none());
    let sales = panel(&c, "admin", "sales");
    let chain = find(&sales, "T");
    assert!(chain["documents"]
        .as_array()
        .unwrap()
        .iter()
        .any(|d| d["id"] == "K" && d["item_count"] == 2));
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_compact_and_preimport_snapshots() {
    let sql = format!("{SQL}{SUMMARIES}");
    let mut cases = Vec::new();
    for kind in ["sales", "supply"] {
        for date in [
            "2026-W14-1",
            "2026W141",
            "2026-W14",
            "2026-04-04",
            "2026-03-20",
            "2026-02-29",
        ] {
            cases.push(json!({"login":"admin","path":OPS,"q":{"date_from":date,"kind":kind}}));
        }
    }
    parity(&cfg(), &sql, cases);
    parity(&cfg(), "", vec![json!({"login":"admin","path":OPS})]);
}

#[test]
#[ignore = "runs the original Python handler against in-memory SQLite"]
fn python_older_transitions_and_cross_source_duplicate_ids() {
    let sql = format!(
        "{SQL}{}",
        r#"
    INSERT INTO operations_events(source,event_id,entity_id,event_at,observed_at,payload) VALUES
      ('onec','reopened','SO','2026-04-02T09:00:00','2026-04-02T10:00:00',
          '{"id":"reopened","entity_id":"SO","kind":"reopened","at":"2026-04-02T09:00:00"}'),
      ('onec','reopened','SO','2026-04-02T09:00:00','2026-04-02T10:00:00',
          '{"id":"reopened","entity_id":"SO","kind":"closed","at":"2026-04-02T09:00:00"}'),
      ('onec','unverified','SO','2026-04-02T10:00:00','2026-04-02T10:10:00',
          '{"id":"unverified","entity_id":"SO","status":"открыта","time_verified":false,"at":"2026-04-02T10:00:00"}'),
      ('onec','move','SO2','2026-04-02T10:30:00','2026-04-02T11:00:00',
          '{"id":"move","entity_id":"SO2","kind":"closed","at":"2026-04-02T10:30:00","observed_only":true}'),
      ('onec','duplicate','T','2026-04-04T08:30:00','2026-04-04T09:00:00',
          '{"id":"duplicate","entity_id":"T","kind":"submitted","author":"first","at":"2026-04-04T08:30:00"}'),
      ('bitrix','duplicate','call','2026-04-02T08:30:00','2026-04-02T10:00:00',
          '{"id":"duplicate","entity_id":"call","kind":"call","author":"first","at":"2026-04-02T08:30:00"}');
    "#
    );
    let mut cases = Vec::new();
    for kind in ["sales", "supply"] {
        for first in ["2026-04-01", "2026-04-02", "2026-04-03", "2026-04-04"] {
            cases.push(json!({"login":"admin","path":OPS,"q":{"date_from":first,"kind":kind}}));
        }
    }
    parity(&cfg(), &sql, cases);
}

#[test]
fn numeric_source_status_closes_the_document_and_survives_history_compaction() {
    let sql = format!(
        "{SQL}{}",
        r#"
        INSERT INTO operations_snapshots(source,entity_id,observed_at,payload)
        VALUES('onec','numeric','2026-04-02T10:00:00',
          '{"id":"numeric","kind":"supply","date":"2026-04-01","owner":"first","due":"2026-04-01","status":5}');
        INSERT INTO operations_events(source,event_id,entity_id,event_at,observed_at,payload)
        VALUES('onec','numeric-event','numeric','2026-04-02T09:00:00','2026-04-02T09:30:00',
          '{"id":"numeric-event","entity_id":"numeric","status":5,"at":"2026-04-02T09:00:00"}');
    "#
    );
    let c = db(&sql);
    let all = panel(&c, "admin", "supply");
    let row = find(&all, "numeric");
    assert_eq!(row["timeliness"], "late");
    assert_eq!(row["closed_at"], "2026-04-02T09:00:00");
    let (_, today) = request(
        &c,
        &cfg(),
        &json!({"login":"admin","path":OPS,"q":{"kind":"supply"}}),
    );
    assert!(!today["records"]
        .as_array()
        .unwrap()
        .iter()
        .any(|r| r["id"] == "numeric"));
}

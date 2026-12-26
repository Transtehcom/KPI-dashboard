use serde_json::{json, Value};

fn request(payload: Value) -> Value {
    let bytes = serde_json::to_vec(&payload).unwrap();
    let ptr = unsafe { super::ttk_kpi_json(bytes.as_ptr(), bytes.len()) };
    assert!(!ptr.is_null(), "valid request returned no payload");
    unsafe {
        let out = serde_json::from_slice(std::ffi::CStr::from_ptr(ptr).to_bytes()).unwrap();
        super::ttk_kpi_release(ptr);
        out
    }
}

#[test]
fn effective_rules_use_inclusive_bounds_and_renumber_only_enabled_items() {
    let rules = json!({"op":"rules","month":"2026-10","items":[
        {"code":"expired","until":"2026-09","weight":0.1},
        {"code":"last","until":"2026-10","weight":0.15,"n":6},
        {"code":"off","enabled":false,"weight":0.9},
        {"code":"new","from":"2026-10","weight":0.1,"weights":{
            "2026-10":0.85,"2026-08":0.3,"2027-01":0.5}},
        {"code":"next","from":"2026-11","weight":0.1}
    ]});
    assert_eq!(
        request(rules),
        json!([
            {"index":1,"n":1,"weight":0.15},{"index":3,"n":2,"weight":0.85}
        ])
    );
}

#[test]
fn invalid_input_fails_without_exposing_pointers_or_crashing() {
    unsafe {
        assert!(super::ttk_kpi_json(std::ptr::null(), 3).is_null());
        assert!(super::ttk_kpi_json(b"bad".as_ptr(), 3).is_null());
        assert!(super::ttk_kpi_json(b"{}".as_ptr(), 2).is_null());
        super::ttk_kpi_release(std::ptr::null_mut());
    }
}

fn month(items: Value) -> Value {
    json!({
        "op":"compute","month":"2026-11","employee":{"login":"test","name":"Тест","position":"p"},
        "position":{"title":"Отдел","department":"ОП","salary":30000,"kpi_bonus":1000},
        "payout":{"mode":"proportional"},"wd":21,"wd_elapsed":11,"days":0,
        "in_progress":true,"items":items
    })
}

#[test]
fn proportional_pays_displayed_percentage_but_keeps_full_precision_for_status() {
    let response = request(month(json!([
        {"code":"a","n":1,"weight":0.25,"title":"A","components":[{"fact":0.9949,"target":1}]},
        {"code":"b","n":2,"weight":0.25,"title":"B","components":[{"fact":0.999,"target":1}]},
        {"code":"c","n":3,"weight":0.25,"title":"C","components":[{"fact":2,"target":1,"op":"<="}]},
        {"code":"d","n":4,"weight":0.25,"title":"D","components":[{"fact":1,"target":0,"op":"<="}]}
    ])));
    let items = &response["items"];
    assert_eq!(items[0]["payout"], 248); // 250*0.99=247.5, ties to even.
    assert_eq!(items[1]["payout"], 250);
    assert_eq!(items[1]["status"], "partial");
    assert_eq!(items[1]["pct"], 0.999);
    assert_eq!(items[2]["pct"], 0.5);
    assert_eq!(items[3]["status"], "progress_fail");
    assert_eq!(response["payout"], 623);
    assert_eq!(response["share"], 0.623);
    assert_eq!(response["met_count"], 0);
    assert_eq!(response["item_count"], 4);
}

#[test]
fn equal_mean_caps_each_component_and_rounds_twice_before_scoring() {
    let response = request(month(json!([
        {"code":"a","n":1,"weight":0.5,"title":"A","aggregation":"equal_mean",
         "components":[{"fact":2,"target":1},{"fact":0.449,"target":1},
                       {"fact":null,"target":5,"informative":true}]},
        {"code":"b","n":2,"weight":0.25,"title":"B","aggregation":"equal_mean",
         "pay_known_components":true,"components":[{"fact":0.8,"target":1},{"fact":null,"target":1}]},
        {"code":"c","n":3,"weight":0.25,"title":"C","aggregation":"equal_mean",
         "components":[{"fact":0.7,"target":1},{"fact":null,"target":1,"source":"Ввод руководителя"}]}
    ])));
    let items = &response["items"];
    assert_eq!(items[0]["pct"], 0.73);
    assert_eq!(items[1]["pct"], 0.4);
    assert_eq!(items[2]["pct"], 0.7);
    assert_eq!(items[2]["status"], "awaiting");
    assert_eq!(response["payout"], 465);
}

#[test]
fn blocked_and_observed_items_preserve_estimates_and_month_zero_keeps_audit_total() {
    let row = request(month(json!([
        {"code":"a","n":1,"weight":0.25,"title":"A","hr_state":"hr_observing",
         "components":[{"fact":1,"target":1}]},
        {"code":"b","n":2,"weight":0.25,"title":"B","penalty_zero":"штраф","payout_pending":true,
         "components":[{"fact":1,"target":1}]},
        {"code":"c","n":3,"weight":0.25,"title":"C","zero_all":"обнулено","warnings":["детали"],
         "components":[{"fact":1,"target":1}]},
        {"code":"d","n":4,"weight":0.25,"title":"D","payout_pending":true,
         "components":[{"fact":1,"target":1}]}
    ])));
    assert_eq!(row["items"][0]["estimated_payout"], 250);
    assert_eq!(row["items"][0]["status"], "hr_observing");
    assert_eq!(row["items"][1]["status"], "penalty_zero");
    assert_eq!(row["items"][3]["status"], "awaiting");
    assert_eq!(row["payout_before_zero"], 250);
    assert_eq!(row["payout"], 0);
    assert_eq!(row["warnings"], json!(["детали"]));
    assert_eq!(row["zero_all"], json!(["обнулено"]));
}

#[test]
fn launch_fund_and_absence_are_distinct() {
    let mut q = month(json!([{"code":"x","n":1,"weight":1.0,"title":"X","components":[]}]));
    q["position"]["active_from"] = json!("2026-12");
    q["position"]["fund_from"] = json!("2027-01");
    q["days"] = json!(21);
    let before = request(q.clone());
    assert_eq!(before["items"][0]["status"], "draft");
    assert_eq!(before["salary"], 0);
    assert_eq!(before["kpi_bonus"], 0);
    assert!(before.get("outside_fund").is_none());
    q["month"] = json!("2026-12");
    let first = request(q);
    assert_eq!(first["outside_fund"], true);
    assert_eq!(first["absent"], true);
    assert_eq!(first["items"][0]["amount"], 1000);
    assert_eq!(first["items"][0]["status"], "absent");
}

#[test]
fn manual_and_fractional_target_and_legacy_binary_modes_remain_distinct() {
    let mut q = month(json!([
        {"code":"a","n":1,"weight":0.25,"title":"A","components":[{"fact":null,"target":1}]},
        {"code":"b","n":2,"weight":0.25,"title":"B","components":[{"fact":null,"target":1,"source":"Оценка руководителя"}]},
        {"code":"c","n":3,"weight":0.25,"title":"C","components":[{"fact":1,"target":0.5}],"payout_share":0.25},
        {"code":"on_time_delivery","n":4,"weight":0.25,"title":"D","components":[{"fact":0.5,"target":0.2,"op":"<="}]}
    ]));
    let standard = request(q.clone());
    assert_eq!(standard["items"][0]["status"], "progress_nodata");
    assert_eq!(standard["items"][1]["status"], "awaiting");
    assert_eq!(standard["items"][2]["pct"], 1.0);
    assert_eq!(standard["items"][3]["pct"], 0.625);
    q["payout"] = json!({"mode":"binary","pay_when_no_data":true});
    let binary = request(q);
    assert_eq!(binary["items"][2]["status"], "partial");
    assert_eq!(binary["items"][2]["payout"], 62);
    assert_eq!(binary["payout"], 562);
}

#[test]
fn annual_trend_has_exactly_twelve_months_and_never_leaks_source_records() {
    let member = json!({"n":1,"pct":1.0,"status":"met","payout":700});
    let mut january = json!({"month":"2026-01","payout":700,"share":0.7,"items":[member]});
    let expected = january.clone();
    january["name"] = json!("Недоступно");
    january["items"][0]["review_rows"] = json!(["скрыто"]);
    let february = json!({"month":"2026-02","payout":0,"share":0.0,"items":[]});
    let future = json!({"month":"2026-03","payout":null,"share":null,"future":true});
    let result = request(json!({"op":"year_trend","current":"2026-02","year":"2026",
        "rows":[february,january]}));
    assert_eq!(result.as_array().unwrap().len(), 12);
    assert_eq!(result[0], expected);
    assert_eq!(result[1], february);
    assert_eq!(result[2], future);
    assert_eq!(result[11]["month"], "2026-12");
    let six = request(json!({"op":"trend","rows":[january,february]}));
    assert_eq!(six, json!([expected, february]));
}

#[test]
fn overview_keeps_rule_order_alert_order_and_only_counts_payable_staff() {
    let mut one = request(month(json!([
        {"code":"hr_vacancy_time","n":1,"weight":1.0,"title":"Приём","hr_state":"awaiting","hr_note":"Проверить дату",
            "components":[{"fact":1,"target":1}]}
    ])));
    one["items"][0]["details"] = json!({"rows":["служебное"]});
    let mut two = one.clone();
    two["position"] = json!("q");
    two["login"] = json!("second");
    two["outside_fund"] = json!(true);
    let mut three = one.clone();
    three["login"] = json!("third");
    three["draft"] = json!(true);
    three["warnings"] = json!(["Предупреждение"]);
    three["items"] = json!([]);
    let previous = json!({"month":"2026-10","payout":400,"share":0.4,"items":[{"extra":true}]});
    let result = request(json!({
        "op":"overview","month":"2026-11",
        "positions":[{"position":"q","title":"Q","department":"А","columns":[]},
                     {"position":"p","title":"P","department":"Б","columns":[]}],
        "employees":[{"row":one,"previous":[previous]},{"row":two,"previous":[]},{"row":three,"previous":[]}]
    }));
    assert_eq!(
        result["totals"],
        json!({"fund":1000,"payout":0,"items":1,"items_met":0,"full":0,"employees":1})
    );
    assert_eq!(result["groups"][0]["position"], "q");
    let member = &result["groups"][1]["employees"][0];
    assert_eq!(
        member["trend"],
        json!([
            {"month":"2026-10","payout":400,"share":0.4},
            {"month":"2026-11","payout":0,"share":0.0}
        ])
    );
    assert!(member["items"][0].get("details").is_none());
    assert_eq!(result["alerts"].as_array().unwrap().len(), 2);
    assert_eq!(result["alerts"][0]["text"], "KPI 1 «Приём»: Проверить дату");
    assert_eq!(result["alerts"][1]["level"], "warning");
}

#[test]
fn active_clients_compare_last_snapshot_and_apply_two_months_of_decisions() {
    let report = request(month(json!([{
        "code":"base_development","n":1,"title":"Клиенты","weight":1.0,
        "params":{"active_clients":4},
        "data":{"candidates":[["prior",1,1],["repeat",1,1],["new",1,1],["was_removed",1,1],
            ["approved",0,0],["excluded",1,1]],"previous":["prior","repeat","was_removed"],
            "prior":{"decisions":{"repeat":0,"new":1},"excluded":["was_removed"]},
            "review":{"decisions":{"approved":1},"excluded":["excluded"]}}
    }])));
    // repeat, was_removed and the manually approved record count.
    assert_eq!(report["items"][0]["pct"], 0.75);
    assert_eq!(report["payout"], 750);
}

#[test]
fn rejected_tenders_and_leads_follow_decisions_and_exclusions() {
    let report = request(month(json!([
        {"code":"tender_operations","n":1,"weight":0.5,"title":"Тендеры","params":{"failures_max":0},
          "data":{"candidates":[["x","Отклонён"],["y","Отклонён"],["z",null]],
                  "review":{"decisions":{"x":1},"excluded":["y"]}}},
        {"code":"qualified_leads","n":2,"weight":0.5,"title":"Лиды","params":{"min_leads":4},
          "data":{"candidates":[["a","2026-11-27",1,1,1,1,1],["b","2026-11-08",1,1,1,0,1],
                               ["c","2026-10-10",1,1,1,1,1],["d",null,0,0,0,0,0]],
                  "review":{"decisions":{"d":1}}}}
    ])));
    assert_eq!(report["items"][0]["status"], "met");
    assert_eq!(report["items"][1]["pct"], 0.5);
    assert_eq!(report["payout"], 750);
}

fn activity_month(data: Value, params: Value) -> Value {
    let mut m = month(
        json!([{"code":"base_development","n":1,"title":"Развитие","weight":1.0,
                            "params":params,"data":data}]),
    );
    m["wd"] = json!(2);
    m
}

#[test]
fn calls_have_per_day_dedup_after_exclusions_and_secretary_review() {
    let rows = json!({
        "minimum":60,"secretary_from":"2026-10","now":"2026-11-15T12:00:00",
        "calls":[
          ["bad","2026-11-01T10:00:00","out",100,1,0,1,"u",null,null,null,null,0,1],
          ["drop","2026-11-01T10:01:00","out",100,1,0,1,"u"],
          ["kept","2026-11-01T10:02:00","in",60,0,1,0,"u",null,null,null,null,1,0],
          ["dup","2026-11-01T10:03:00","out",90,1,0,1,"u"],
          ["other","2026-11-02T10:00:00","in",59,1,0,1,"u"]
        ],
        "call_review":{"excluded":["drop"]},"meetings":[],"kp":[],"letters":[],"union":true
    });
    let config = json!({"require_lpr":false,"require_next_step":false,"one_call_per_contact_day":true,
        "result_calls_per_day":1,"meetings_min":0,"kp_out_of_tender":0});
    let report = request(activity_month(rows.clone(), config.clone()));
    assert_eq!(report["items"][0]["pct"], 0.5);
    let mut changed = rows;
    changed["call_review"]["decisions"] = json!({"other":1,"kept":0});
    let updated = request(activity_month(changed, config));
    // Rejected single representative is not replaced unless excluded.
    assert_eq!(updated["items"][0]["pct"], 0.5);
}

#[test]
fn calls_follow_company_next_step_window_deadlines_and_unknown_coverage() {
    let mut data = json!({
        "minimum":120,"now":"2026-11-15T12:00:00",
        "coverage":["2026-11-01","2026-11-30"],
        "calls":[
          ["a","2026-11-05T10:00:00","out",120,1,0,0,"a",null,null,"11","a"],
          ["b","2026-11-05T10:00:00","out",120,1,0,0,"b",null,null,"12","b"],
          ["c","2026-11-06T10:00:00","out",120,1,0,0,"c",null,null,"13","c"]
        ],
        "followups":[
            ["1","2026-11-06T10:00:00","2026-11-16T00:00:00",0,5,null,null,"[\"11\"]"],
            ["2","2026-11-06T10:00:01",null,1,0,null,null,"[\"12\"]"],
            ["3","2026-11-06T11:00:00",null,1,6,null,null,"[\"13\"]"],
            ["c","2026-11-06T11:00:00",null,1,0,null,null,"[\"13\"]"]
        ],
        "meetings":[],"kp":[],"letters":[],"union":true
    });
    let params = json!({"result_calls_per_day":1,"meetings_min":0,"kp_out_of_tender":0});
    assert_eq!(
        request(activity_month(data.clone(), params.clone()))["payout"],
        500
    );
    data["followups"][2][5] = json!(2);
    data["followups"][2][6] = json!(6);
    assert_eq!(
        request(activity_month(data.clone(), params.clone()))["payout"],
        1000
    );
    data["coverage"] = json!(["2026-11-01", "2026-11-05"]);
    let unknown = request(activity_month(data.clone(), params.clone()));
    assert_eq!(unknown["items"][0]["status"], "progress_nodata");
    assert_eq!(unknown["payout"], 0);
    data["call_review"] = json!({"decisions":{"c":1}});
    assert_eq!(request(activity_month(data, params))["payout"], 1000);
}

#[test]
fn proposals_match_a_letter_once_using_whole_words_and_respect_its_exclusion() {
    let mut data = json!({
        "calls":[],"meetings":[],"union":true,"days":7,
        "kp":[["1","2026-11-03","ООО «Маяк»"],["2","2026-11-04","АО МАЯК"]],
        "letters":[["a","2026-11-02","Маяк договор"],["b","2026-11-04","Маяки"],
                   ["c","2026-11-13","Маяк"]]
    });
    let params = json!({"result_calls_per_day":0,"meetings_min":0,"kp_out_of_tender":5});
    assert_eq!(
        request(activity_month(data.clone(), params.clone()))["payout"],
        800
    );
    data["kp_review"] = json!({"excluded":["kp:1","kp:2"]});
    assert_eq!(request(activity_month(data, params))["payout"], 600);
}

#[test]
fn pm_legacy_proposals_use_minimum_and_meetings_require_protocol_and_summary() {
    let report = request(month(json!([{
        "code":"operational_activity","n":1,"weight":1.0,"title":"Активность",
        "params":{"result_calls_per_day":0,"kp_per_day":1,"meeting_same_day_close":true,"meetings_min":2},
        "data":{"calls":[],"kp":[["1","2026-11-03","a"],["2","2026-11-09","b"]],
            "letters":[["l","2026-11-08","x"]],"meetings":[
                ["a","2026-11-02","done",1,1,null],["b","2026-11-02","done",1,1,"2026-11-03"],
                ["c","2026-11-02","done",0,1,"2026-11-02"]
            ]}
    }])));
    // (100% + 1/21 + 50%) / 3 -> 51.6% -> 52%.
    assert_eq!(report["items"][0]["pct"], 0.52);
    assert_eq!(report["payout"], 520);
}

#[test]
fn conversion_and_sales_plan_share_raw_orders_but_keep_their_own_decisions() {
    let source = json!({
        "first":"2026-11-01","asof":"2026-11-15",
        "coverage":{"conversion_orders":["2026-09-01","2026-11-15"],"kp":["2026-09-01","2026-11-16"],
                    "tenders_1c":["2026-09-01","2026-11-30"]},
        "orders":[["a","key",null,999.0],["b","key","ТТК_ВЗакуп",111.0],["c","key","ТТК_ВЗакуп",250.0],
                  ["d","second","ТТК_ВЗакуп",300.0],["manual",null,"other",150.0]],
        "order_review":{"decisions":{"manual":1},"excluded":["second"]},
        "documents":{"kp":["k1","k2","k3","k4"],"tender":["t1","t2"]},
        "reviews":{"kp":{"decisions":{"k1":0}},"tender":{"excluded":["t2"]}},
        "baseline":0.5
    });
    let mut plan = source.clone();
    plan["order_review"] = json!({"excluded":["second"]});
    plan["team"] = json!({"total":2000,"count":2});
    let report = request(month(json!([
        {"code":"conversion_sales","weight":0.5,"n":1,"title":"Конверсия",
           "params":{"target":0.2,"growth_vs_last_year":0.25},"data":source},
        {"code":"gross_profit","weight":0.5,"n":2,"title":"План",
            "params":{"metric":"revenue","team_plan":true},"data":plan}
    ])));
    // Two accepted orders / four documents, divided by the revised target 62.5%.
    assert_eq!(report["items"][0]["pct"], 0.8);
    assert_eq!(report["items"][1]["pct"], 0.25);
    assert_eq!(report["payout"], 525);
    assert_eq!(report["warnings"], json!([]));
}

#[test]
fn incomplete_period_coverage_and_missing_amounts_block_payment_with_distinct_warnings() {
    let source = json!({
        "first":"2026-11-01","asof":"2026-11-15",
        "coverage":{"conversion_orders":["2026-09-01","2026-11-15"],
                    "supply_funnel":["2026-11-02","2026-11-30"]},
        "orders":[["a","one","ТТК_ВЗакуп",null]], "documents":{"supply_request":["one"]},"plan":500
    });
    let report = request(month(json!([
        {"code":"supply_funnel","n":1,"title":"Снабжение","weight":0.5,"params":{"target":0.1},"data":source},
        {"code":"gross_profit","n":2,"title":"План","weight":0.5,"params":{"metric":"revenue"},"data":source}
    ])));
    assert_eq!(report["items"][0]["status"], "progress_nodata");
    assert_eq!(report["items"][1]["status"], "progress_nodata");
    assert_eq!(
        report["warnings"],
        json!([
        "Для конверсии нет полной выгрузки за выбранный период: заявки в ОС. Обновите данные.",
        "У 1 заказов отсутствует поле «Сумма». Обновите данные из 1С; факт плана пока не определён."
    ])
    );
    assert_eq!(report["payout"], 0);
}

#[test]
fn monthly_calendar_handles_overlapping_excused_leave_transfer_and_thursday_weeks() {
    let report = request(
        json!({"op":"calendar","month":"2026-11","today":"2026-11-07",
        "holidays":["2026-11-04","2026-11-07"],"workdays":["2026-11-07"],
        "absences":[["2026-10-28","2026-11-03"],["2026-11-02","2026-11-04"],
                    ["2026-11-07","2026-11-08"]]}),
    );
    assert_eq!(report["wd"], 21);
    assert_eq!(report["wd_elapsed"], 5);
    assert_eq!(report["days"], 3);
    assert_eq!(report["asof"], "2026-11-07");
    assert_eq!(
        report["weeks"],
        json!(["2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"])
    );
}

#[test]
fn receivables_replay_history_apply_manual_dates_and_hold_awaiting_penalty_review() {
    let mut data = json!({
        "first":"2026-11-01","asof":"2026-11-16","onec":true,
        "rows":[
            ["one","2026-10-26","2026-11-02","2026-11-25",0,"2026-10-12",100,
             "[{\"at\":\"2026-10-26\",\"amount\":100,\"paid_date\":null},{\"at\":\"2026-11-25\",\"amount\":0,\"paid_date\":\"2026-11-25\"}]"],
            ["future","2026-11-17","2026-10-01",null,200,"2026-11-17",200,null]
        ],
        "holidays":["2026-11-04"],"workdays":["2026-11-07"],"fines":[],
        "coverage":{"penalties":["2026-11-01","2026-11-16"]}
    });
    let payment = |d: Value| {
        request(month(json!([{"code":"receivables_overdue","weight":1.0,
        "n":1,"title":"Долг","params":{"scale":[[7,1.0],[14,0.5]],"penalties_zero":true},"data":d}])))
    };
    assert_eq!(payment(data.clone())["payout"], 700);
    data["overrides"] = json!({"one":{"paid_date":"2026-11-10"}});
    assert_eq!(payment(data.clone())["payout"], 1000);
    data["coverage"] = json!({});
    assert_eq!(payment(data.clone())["items"][0]["status"], "awaiting");
    data["fines"] = json!(["manual:1"]);
    assert_eq!(payment(data.clone())["items"][0]["status"], "penalty_zero");
    data["fine_review"] = json!({"excluded":["manual:1"]});
    assert_eq!(payment(data)["payout"], 1000);
}

#[test]
fn historical_receivables_apply_separate_manual_sources_and_guarantee_clock() {
    let report = request(month(json!([
        {"code":"tender_receivables","n":1,"title":"Обеспечение","weight":0.5,
          "params":{"contract_return_days_max":4,"unblock_share_min":1,"penalties_max":0},
          "data":{"first":"2026-11-01","last":"2026-11-30","checked":true,"fines":[],
             "guarantees":[["c","contract","2026-10-31",null,"2026-11-08"],
                            ["a","application",null,"2026-11-06","2026-11-09"]]}},
        {"code":"receivables_pm","n":2,"title":"Дебиторка","weight":0.5,
            "params":{"overdue_days_max":14,"zero_all_if_overdue":true},
            "data":{"first":"2026-11-01","asof":"2026-11-16","rows":[
                ["a","2026-10-08","2026-10-20",null,100],
                ["b","2026-11-01","2026-11-05","2026-11-05",100]
            ]}}
    ])));
    assert_eq!(report["items"][0]["payout"], 250);
    assert_eq!(report["items"][1]["payout"], 260);
    assert_eq!(report["payout_before_zero"], 510);
    assert_eq!(report["payout"], 0);
    assert_eq!(report["zero_all"].as_array().unwrap().len(), 1);
}

#[test]
fn weekly_scores_keep_rejected_weeks_at_zero_and_drop_excluded_ones() {
    let report = request(month(json!([
        {"code":"exec_discipline","n":1,"weight":0.5,"title":"Дисциплина",
         "params":{"criteria":["docs","tasks"]},
         "data":{"weeks":["2026-11-02","2026-11-09","2026-11-16"],
            "scores":[["docs","2026-11-02",100],["docs","2026-11-09",83],["docs","2026-11-16",96],
                      ["tasks","2026-11-02",65]],
            "reviews":{"docs":{"decisions":{"2026-11-02":0},"excluded":["2026-11-16"]}}}},
        {"code":"logistics_cargo_safety","n":2,"weight":0.5,"title":"Груз",
          "params":{},"data":{"weeks":["2026-11-02"],"scores":[]}}
    ])));
    assert_eq!(report["items"][0]["pct"], 0.415);
    assert_eq!(report["items"][0]["payout"], 210);
    assert_eq!(report["items"][1]["status"], "awaiting");
}

#[test]
fn monthly_task_score_counts_deadline_history_and_applies_record_decisions() {
    let mut data = json!({
        "first":"2026-11-01","asof":"2026-11-30","now":"2026-11-30T12:00:00",
        "uid":9,"task_coverage":["2026-11-01","2026-11-16"],
        "coverage":{"supply_contracts":["2026-11-01","2026-11-30"]},
        "documents":[["a",1],["b",0]],"tasks":[
           ["1",9,2,"2026-11-03","2026-11-08",null,"2","[]",
            "[[\"2026-11-07\",\"DEADLINE\",\"2026-11-04\",\"2026-11-08\"]]"],
           ["2",9,2,"2026-11-01","2026-12-01",null,"2","[]","[]"],
           ["3",6,2,"2026-11-01","2026-12-01","2026-11-05","5","[9]","[]"],
           ["4",9,9,"2026-11-01","2026-11-02",null,"2","[]","[]"]
        ]
    });
    let payment = |d: Value| {
        request(month(json!([{"code":"exec_discipline","weight":1.0,
        "n":1,"title":"Дисциплина","params":{"assessment_period":"month","docs_source":"contract_files"},"data":d}])))
    };
    // Two distinct missed deadlines in three tasks. The self-assigned task is ignored.
    assert_eq!(payment(data.clone())["payout"], 420);
    data["task_review"] = json!({"decisions":{"1":1}});
    data["doc_review"] = json!({"excluded":["b"]});
    assert_eq!(payment(data.clone())["payout"], 1000);
    data["coverage"] = json!({});
    assert_eq!(payment(data.clone())["payout"], 500);
    data["doc_review"]["decisions"] = json!({"a":1});
    let manual = payment(data);
    assert_eq!(manual["payout"], 1000);
    assert_eq!(manual["warnings"].as_array().unwrap().len(), 1);
}

#[test]
fn logistics_contracts_require_loaded_sources_even_with_manual_approvals() {
    let result = request(month(
        json!([{"code":"logistics_documents","weight":1.0,"n":1,"title":"Договоры",
            "params":{"target":0.98},
            "data":{"documents":[["d",1]],"doc_review":{"decisions":{"d":1}}}
        }]),
    ));
    assert_eq!(result["items"][0]["status"], "progress_nodata");
}

#[test]
fn supplier_delivery_uses_customer_order_and_does_not_count_pending_as_late() {
    let report = request(month(
        json!([{"code":"on_time_delivery","n":1,"weight":1.0,"title":"Поставка",
            "params":{"late_share_max":0.1},
            "data":{"first":"2026-11-01","last":"2026-11-30","today":"2026-11-20","asof":"2026-11-20",
                "rows":[
                    ["a","group",null,null,"2026-11-05","2026-11-01",1,0,null],
                    ["b","group",null,null,"2026-11-07","2026-11-06",1,0,null],
                    ["c",null,"C1","2026-11-02","2026-11-08",null,1,1,"2026-11-08"],
                    ["d",null,null,null,"2026-11-25",null,0,0,null],
                    ["e",null,null,null,"2026-10-25",null,0,0,null]
                ],"overrides":{"number:C1:2026":"2026-11-08"}}
        }]),
    ));
    // Three customer orders, one late. Score is the timely share divided by 90%.
    assert_eq!(report["payout"], 740);
}

#[test]
fn deferred_payment_waits_for_missing_terms_and_detects_split_orders_in_input_order() {
    let mut data = json!({"rows":[
        ["a","A",500000,0.3,14,null,null,null],["b","B",1000000,null,null,null,null,null],
        ["z","Z",270000,null,null,null,"O","Vendor"],["f","F",260000,null,null,null,"O","Vendor"]
    ]});
    let pay = |d: Value| {
        request(month(
            json!([{"code":"deferred_payment","n":1,"weight":1.0,"title":"Отсрочка",
        "params":{"threshold":500000,"deferred_share_min":0.3,"deferral_days_min":14,"basis":"amount","target":0.5},
        "data":d}]),
        ))
    };
    let waiting = pay(data.clone());
    assert_eq!(waiting["items"][0]["status"], "awaiting");
    assert_eq!(
        waiting["warnings"],
        json!(["KPI 2: возможное дробление заказа — Z, F на 530 000 ₽ без НДС"])
    );
    data["review"] = json!({"decisions":{"b":0}});
    assert_eq!(pay(data)["payout"], 670);
}

#[test]
fn competition_merges_explicit_lots_only_and_ignores_monopoly_and_emergency() {
    let mut data = json!({"rows":[
        ["a","lot1",300,1,0,0,0],["b","lot1",250,3,0,0,0],["c","",500,null,0,0,1],
        ["d","",1000,1,1,0,0],["e","",1000,2,0,1,0],["f","",490,1,0,0,0]
    ]});
    let pay = |d: Value| {
        request(month(
            json!([{"code":"competitive_purchases","n":1,"weight":1.0,"title":"Закупка",
        "params":{"threshold":500,"supplier_min":3,"target":1.0},"data":d}]),
        ))
    };
    assert_eq!(pay(data.clone())["items"][0]["status"], "progress_nodata");
    data["review"] = json!({"decisions":{"order:c":0}});
    assert_eq!(pay(data)["payout"], 500);
}

#[test]
fn logistics_folds_duplicate_links_and_rounds_net_cost_before_budget_comparison() {
    let source = json!({
        "first":"2026-11-01","asof":"2026-11-12","coverage":{"logistics_deliveries":["2026-11-01","2026-11-15"]},
        "rows":[
            ["one","ТТК_ВЗакуп","2026-11-02",null,100,200,null,100],
            ["one","ТТК_ВЗакуп","2026-11-13",null,100.005,100.01,null,100],
            ["two","ТТК_ВЗакуп","2026-11-04","2026-11-03",100,null,122,99],
            ["three","ТТК_ВЗакуп","2026-11-02","2026-11-05",100,null,122,100],
            ["four","ТТК_ВЗакуп","2026-11-02","2026-11-03",null,null,null,null]
        ],
        "inclusions":{"four":0}
    });
    let result = request(month(json!([
        {"code":"logistics_delivery","weight":0.5,"n":1,"title":"Доставка","params":{"target":0.98},"data":source},
        {"code":"logistics_budget","weight":0.5,"n":2,"title":"Бюджет","params":{"target":1,"vat_rate":0.22},"data":source}
    ])));
    // Both the third and the fourth orders arrived late. Budget inclusion
    // applies only to the second KPI, so the first denominator stays four.
    assert_eq!(result["items"][0]["payout"], 255);
    assert_eq!(result["items"][1]["payout"], 335);
    assert_eq!(result["warnings"], json!([]));
}

#[test]
fn request_speed_respects_utc_offset_exact_deadline_pending_and_unknown_history() {
    let mut data = json!({
        "first":"2026-11-01","asof":"2026-11-12","now":"2026-11-12T10:00:00",
        "coverage":{"transport_requests":["2026-11-01","2026-11-15"]},
        "rows":[
            ["one","Отработана","[[\"Поступила\",\"2026-11-04T04:00:00Z\"],[\"Отработана\",\"2026-11-05T09:00:00+05:00\"]]"],
            ["two","ВРаботе","[[\"Поступила\",\"2026-11-10T09:00:00\"]]"],
            ["three","Поступила","[[\"Поступила\",\"2026-11-11T10:00:00\"]]"],
            ["bad","Отработана","not-json"]
        ]
    });
    let check = |d: Value| {
        request(month(
            json!([{"code":"logistics_request_speed","weight":1.0,
        "n":1,"title":"Заявки","params":{"target":0.95,"processing_minutes":1440},"data":d}]),
        ))
    };
    let invalid = check(data.clone());
    assert_eq!(invalid["items"][0]["status"], "progress_nodata");
    assert_eq!(invalid["warnings"].as_array().unwrap().len(), 1);
    data["review"] = json!({"excluded":["bad"]});
    let measured = check(data.clone());
    assert_eq!(measured["items"][0]["pct"], 0.53);
    data["review"] = json!({"decisions":{"bad":1}});
    assert_eq!(check(data)["payout"], 700);
}

#[test]
fn call_funnel_scope_history_cutover_and_deduplication() {
    // SAFETY: sqlite3_initialize takes no pointers and is idempotent.
    assert_eq!(
        unsafe { rusqlite::ffi::sqlite3_initialize() },
        rusqlite::ffi::SQLITE_OK
    );
    let db = rusqlite::Connection::open_in_memory().unwrap();
    db.execute_batch(r#"
        CREATE TABLE department_section_access(department TEXT PRIMARY KEY, sections TEXT);
        CREATE TABLE employees(login TEXT, title TEXT);
        INSERT INTO employees VALUES ('a','  ТЕНДЕРНЫЙ   специалист '),('b','Менеджер ОП'),('c','Директор');
        CREATE TABLE activities(id TEXT,dt TEXT,emp TEXT,kind TEXT,direction TEXT,duration INTEGER,is_lpr INTEGER,
            secretary INTEGER,next_step INTEGER,contact TEXT,next_step_deadline TEXT,call_started_at TEXT,company_id TEXT,crm_activity_id TEXT);
        CREATE TABLE call_analysis(id TEXT,secretary INTEGER,result TEXT);
        CREATE TABLE call_marks(id TEXT,secretary INTEGER);
        CREATE TABLE dataset_state(dataset TEXT,date_from TEXT,date_to TEXT);
        CREATE TABLE crm_followups(id TEXT,created TEXT,deadline TEXT,completed INTEGER,moves INTEGER,override_moves INTEGER,
            override_baseline INTEGER,companies TEXT,present INTEGER);
        INSERT INTO dataset_state VALUES('crm_followups','2026-11-01','2026-12-31');
        INSERT INTO activities(id,dt,emp,kind,direction,duration,is_lpr,secretary,next_step,contact,company_id) VALUES
            ('1','2026-11-03T11:00:00','a','call','out',120,1,0,0,'X','11'),
            ('2','2026-11-03T11:20:00','a','call','in',120,1,0,1,'X','11'),
            ('3','2026-11-03T11:30:00','a','call','out',121,1,0,1,'Y','12'),
            ('4','2026-11-03T11:40:00','a','call','out',130,0,0,1,'Z','14'),
            ('5','2026-12-01T10:00:00','a','call','out',60,0,0,0,'Z','14'),
            ('6','2026-12-01T11:00:00','a','call','in',59,1,0,0,'T','11');
        INSERT INTO crm_followups VALUES
            ('f1','2026-11-03T15:00:00',NULL,1,1,NULL,NULL,'["11"]',1),
            ('f2','2026-11-03T16:00:00','2026-11-05T00:00:00',0,1,NULL,NULL,'["12"]',1);
    "#).unwrap();
    let cfg = json!({"employees":[
        {"login":"a","name":"A","role":"employee","position":"tender","department":"ОП"},
        {"login":"b","name":"B","role":"employee","position":"pm","department":"ОП"},
        {"login":"c","name":"C","role":"manager","department":"IT"}
    ],"bitrix24":{"min_call_seconds":120}});
    let rules = json!({"secretary_by_call_analysis_from":"2026-10","positions":{"tender":{"items":[
        {"code":"tender_operations","weight":0.2},
        {"code":"base_development","title":"До","until":"2026-11","weight":0.8,
          "params":{"result_calls_per_day":3,"one_call_per_contact_day":true}},
        {"code":"base_development","title":"После","from":"2026-12","weight":0.8,
          "params":{"result_calls_per_day":3,"one_call_per_contact_day":true,"min_call_seconds":60,
                    "require_lpr":false,"require_next_step":false}}
    ]}}});
    let run = |viewer: usize, from: &str, to: &str| {
        let q = std::collections::HashMap::from([
            ("login".into(), "missing,a,c,b".into()),
            ("date_from".into(), from.into()),
            ("date_to".into(), to.into()),
        ]);
        let v = crate::View {
            db: &db,
            cfg: &cfg,
            rules: &rules,
            me: &cfg["employees"][viewer],
            q: &q,
            body: &Value::Null,
            now: "2026-12-05T10:30:00".parse().unwrap(),
            method: "GET",
            path: "/api/call-funnel",
        };
        super::call_funnel(&v).expect("native call funnel").unwrap()
    };
    let (status, one) = run(0, "2026-11-01", "2026-11-30");
    assert_eq!(status, 200);
    assert_eq!(one["people"].as_array().unwrap().len(), 2);
    assert_eq!(
        one["people"][1],
        json!({"login":"b","error":"Нет доступа к воронке звонков сотрудника"})
    );
    assert_eq!(
        one["people"][0]["steps"],
        json!([
            ["Входящие и исходящие звонки", 3],
            ["От 2 мин", 3],
            ["Не секретарь", 3],
            ["Есть информация о ЛПР", 2],
            ["Зафиксирован след. шаг", 1]
        ])
    );
    assert_eq!(one["people"][0]["followup_summary"]["rows"][1][1], 1);
    assert_eq!(one["people"][0]["followup_summary"]["rows"][2][1], 1);
    assert_eq!(one["min_call"], 120);
    let (_, mixed) = run(2, "2026-11-01", "2026-12-02");
    assert_eq!(mixed["people"][0]["kpi"], "KPI 2. После");
    assert_eq!(
        mixed["people"][0]["steps"],
        json!([
            ["Входящие и исходящие звонки", 5],
            ["Длительность по норме месяца", 4],
            ["Не секретарь", 4],
            ["Зачтено по правилам месяца", 2]
        ])
    );
    assert_eq!(mixed["people"][0]["followup_summary"], Value::Null);
    assert_eq!(mixed["min_call"], Value::Null);
    assert_eq!(run(2, "2026-12-03", "2026-11-01").0, 400);
}

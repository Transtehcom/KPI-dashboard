"""Read the reference employee API under a fixed clock for a private comparison."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from app import common, demo, employees, server
from app.engine import Engine


def pick(row, *fields):
    return {k: row[k] for k in fields if k in row}


def edge_data(db, cfg):
    """Local-only boundary fixtures, including excluded rows and non-admin views."""
    staff = [{"login": "manager", "role": "manager", "name": "Admin"},
             {"login": "viewer", "role": "employee", "name": "Peer", "department": "Test", "view_dept_kpi": True}]
    for n, role in enumerate(("pm", "tender", "tender_lead", "supply", "logistics"), 100):
        staff.append({"login": role, "name": "Test " + role, "position": role, "visible": True,
                      "b24_user_id": n, "role": "employee", "department": "Test", "absences": [
                          {"from": "2026-12-01", "to": "2026-12-03", "kind": "vacation", "reason": "Private"},
                          {"from": "2026-12-02", "to": "2026-12-04", "kind": "sick", "source": "zup", "estimated": True},
                          {"from": "2026-12-11", "to": "2026-12-11", "kind": "truancy"},
                          {"from": "2026-12-12", "to": "2026-12-12", "kind": "travel", "informational": True},
                          {"from": "2026-10-01", "to": "2026-10-31", "kind": "sick"}]})
    cfg["employees"] = staff
    cfg["letters_sheet"] = {"url": "offline:registry"}
    db.executescript("""
        INSERT INTO manual_scores(emp,week,criterion,score,comment) VALUES
            ('logistics','2026-11-30','cargo_safety',81,'Week'),
            ('pm','2026-09-07','docs',84,'Test'),
            ('tender','2026-09-21','tasks',91,NULL);
        INSERT INTO kpi_exclusions VALUES
            ('logistics','2026-12','logistics_cargo_safety','cargo_safety_week','2026-11-30','mgr','2026-12-03','x'),
            ('pm','2026-09','receivables_pm','sale_due','bill','mgr','2026-09-24','x'),
            ('pm','2026-09','receivables_pm','payment_on_time','bill','mgr','2026-09-24','x'),
            ('supply','2026-12','competitive_purchases','purchase','order:order3','mgr','2026-12-03','x'),
            ('pm','2026-12','receivables_overdue','penalty','manual:1','mgr','2026-12-04','x');
        INSERT INTO sales(id,doc,emp,dt,due_date,paid_date,revenue) VALUES
            ('bill','D','pm','2026-09-01','2026-09-05',NULL,1000),
            ('bill2','E','pm','2026-08-02','2026-09-01','2026-09-20',3000);
        INSERT INTO guarantees(id,emp,kind,ref,amount,acts_date,unblock_date,return_date) VALUES
            ('g1','tender_lead','contract','C',120,'2026-08-30',NULL,'2026-09-09'),
            ('g2','tender_lead','application','C',500,NULL,'2026-09-04','2026-09-07');
        INSERT INTO penalties VALUES ('P','tender','2026-12-01',24.5,'Issue');
        INSERT INTO manual_penalties(emp,dt,amount,reason) VALUES ('pm','2026-12-01',10,'Removed');
        INSERT INTO receivables(id,emp,doc,ship_date,due_date,paid_date,amount,order_date,planned_amount,history)
            VALUES('debt','tender','D','2026-11-06','2026-11-01','2026-11-14',0,'2026-11-01',200,
                   '[{"at":"2026-11-06","ship_date":"2026-11-06","paid_date":"2026-11-14","amount":0}]');
        INSERT INTO manual_fields(tbl,ref,field,value) VALUES ('receivables','debt','paid_date','unpaid'),
            ('supplier_orders','delivery:abc','customer_actual_date','2026-12-11'),
            ('supplier_orders','order1','deferred_share','0.3');
        INSERT INTO task_efficiency_tasks VALUES
            ('15','Work',103,104,'2026-11-21','2026-12-07','2026-12-08','5','[]',
               '[["2026-12-06","DEADLINE","2026-12-02","2026-12-07"]]'),
            ('16','Another',104,101,'2026-12-01',NULL,NULL,'2','[103]','[]');
        INSERT INTO supply_contracts(id,emp,doc,dt,files,has_contract) VALUES
            ('s1','supply','S1','2026-12-02','["one.pdf"]',1),('s2','supply','S2','2026-12-04','[]',0);
        INSERT INTO forwarder_contracts(id,emp,doc,dt,files,has_contract) VALUES
            ('f1','logistics','F1','2026-12-03','["contract.pdf"]',1);
        INSERT INTO supplier_orders(id,emp,doc,dt,supplier,amount_novat,customer_order_key,planned_date,customer_actual_date,
            complete,defect,defect_fixed_date,lot,kp_count,deferred_share,deferral_days,customer_order) VALUES
          ('order1','supply','S1','2026-12-03','A',530000,'abc','2026-12-10',NULL,1,1,'2026-12-11','',1,0.3,14,'X'),
          ('order2','supply','S2','2026-12-01','A',260000,'abc','2026-12-10',NULL,0,0,NULL,'Batch',2,NULL,NULL,'X'),
          ('order3','supply','S3','2026-12-05','B',900000,'xyz','2026-12-25',NULL,1,0,NULL,NULL,3,NULL,NULL,'X'),
          ('order4','supply','S4','2026-12-04','A',270000,'xyz','2026-12-25',NULL,1,0,NULL,'batch',3,NULL,NULL,'X'),
          ('order5','supply','S5','2026-12-06','B',260000,'zzz','2026-12-14',NULL,1,0,NULL,NULL,0,NULL,NULL,'Z'),
          ('order6','supply','S6','2026-10-08','A',510000,'000','2026-10-18',NULL,1,0,NULL,NULL,3,0.5,35,'D');
        INSERT INTO logistics_deliveries(id,emp,dt,order_key,order_doc,source_kind,source_key,source_doc,order_status,
            expected_delivery_novat,actual_delivery_vat,shipment_pct,planned_date,actual_date,delivery_cost_sources) VALUES
            ('l1','logistics','2026-12-01','a','Order1','forwarder','k1','F1','ТТК_ВЗакуп',100,122,100,'2026-12-11',NULL,
                '[{"included":true,"amount":122,"doc":"D"}]'),
            ('l2','logistics','2026-12-05','b','Order2','forwarder','k2','F2','ТТК_ВЗакуп',NULL,NULL,86,NULL,NULL,NULL),
            ('l3','logistics','2026-12-10',NULL,NULL,'transport','k3','T','',NULL,NULL,NULL,NULL,NULL,NULL);
        INSERT INTO transport_requests(id,emp,doc,dt,status,history) VALUES
            ('t1','logistics','T','2026-12-08','Отработана',
                '[["Поступила","2026-12-08T03:00:00Z"],["Отработана","2026-12-09T08:00:00+05:00"]]'),
            ('t2','logistics','U','2026-12-02','Поступила','[["Поступила","2026-12-02T00:00:00"]]'),
            ('t3','logistics','V','2026-12-02','Поступила','[]');
        INSERT INTO conversion_orders(id,emp,dt,doc,client,status,role,order_key,amount) VALUES
            ('o1','pm','2026-12-01','Z','A','ТТК_ВЗакуп','sales','same',1500.13),
            ('o2','pm','2026-12-02','ZZ','A','Other','sales','same',1700),
            ('o3','pm','2026-12-03','ZZZ','C','Other','sales','o3',NULL);
        INSERT INTO kp(id,emp,dt,client,doc,out_of_tender) VALUES
            ('kp1','pm','2026-12-01','ООО Маяк','K1',1),('kp2','tender','2026-12-02','Маяк','K2',1);
        INSERT INTO kp_letters(id,emp,dt,deal,subject) VALUES
            ('mail1','pm','2026-12-03','Маяк','Offer'),('mail2','tender','2026-12-02','Маяк','Offer');
        INSERT INTO activities(id,emp,dt,kind,direction,duration,contact,status,has_protocol,has_summary,closed_dt) VALUES
            ('act10','pm','2026-12-10T10:00:00','meeting',NULL,NULL,'CONTACT:1','done',0,1,'2026-12-11'),
            ('act11','pm','2026-12-10T10:00:00','call','out',60,'CONTACT:1','done',0,1,NULL),
            ('act12','tender','2026-12-10T10:00:00','call','out',91,'CONTACT:1','done',0,1,NULL);
        INSERT INTO kpi_decisions VALUES
            ('pm','2026-12','gross_profit','order','same',0,'mgr','2026-12-15'),
            ('supply','2026-12','exec_discipline','tasks','16',0,'mgr','2026-12-15'),
            ('tender','2026-12','receivables_overdue','penalty','1c:P',0,'mgr','2026-12-15');
    """)
    db.executemany("INSERT INTO dataset_state VALUES(?,'2026-01-01','2026-12-31','2026-12-12')", [
        (name,) for name in ("logistics_deliveries", "transport_requests", "task_efficiency:103", "conversion_orders",
                             "supply_contracts", "forwarder_contracts", "penalties", "tenders_1c", "kp", "supply_funnel")])
    db.commit()
    return staff


def main():
    if len(sys.argv) < 2 or sys.stdout.isatty():
        raise SystemExit("Run the Rust comparison test")
    records = sys.argv[1] in ("records", "records-edge")
    detached = sys.argv[1] in ("snapshot", "records")
    edge = sys.argv[1] in ("edge", "records-edge")
    rules = common.load_rules()
    if detached:
        root = ROOT / "data" / "private-rust"
        cfg = json.loads((root / "snapshot.json").read_text(encoding="utf-8-sig"))
        assert cfg.get("test_snapshot") == 1
        db = sqlite3.connect((root / "dashboard.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        captured = db.execute("SELECT captured_at FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
        assert captured == cfg["captured_at"]
        staff = employees.apply(db, cfg, rules)
    else:
        db = common.connect(":memory:")
        captured = "2026-12-16T12:15:00"
        cfg = common.load_json("config.example.json")
        cfg["portal_origin"] = "https://crm.example.test"
        cfg["bitrix24"]["webhook"] = cfg["portal_origin"] + "/"
        staff = cfg["employees"]
    now = dt.datetime.fromisoformat(captured)

    class Date(dt.date):
        @classmethod
        def today(cls):
            return cls(now.year, now.month, now.day)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls.fromisoformat(now.isoformat())
            return value if tz is None else value.replace(tzinfo=dt.timezone(dt.timedelta(hours=5))).astimezone(tz)

    dt.date, dt.datetime = Date, Clock
    if edge:
        staff = edge_data(db, cfg)
    elif not detached:
        demo.generate(db, cfg)
    app = server.App.__new__(server.App)
    app.con, app.rules, app.config, app.engine, app.lock = db, rules, cfg, Engine(db, rules, cfg), threading.RLock()
    handler = server.Handler.__new__(server.Handler)
    handler.app, handler.token = app, lambda: "fixture"
    admin = next(i for i, p in enumerate(staff) if p.get("role") == "manager")
    roles = set(sys.argv[2:]) or {"tender", "tender_lead", "pm", "supply", "logistics"}
    cases = []
    elapsed = 0.0
    if records:
        def append(actor, query):
            app.session_user = lambda _: staff[actor]
            response = handler.api_response("GET", "/api/kpi-records", query)
            assert response.code in (200, 400, 403, 404)
            cases.append({"actor": actor, "q": query, "status": response.code, "expected": response.data})
        for target, person in enumerate(staff):
            if person.get("position") not in roles or person.get("position") not in ("pm", "tender"):
                continue
            code = "operational_activity" if person["position"] == "pm" else "base_development"
            for offset in (0, 1, 2, 3):
                month = common.month_add(captured[:7], -offset)
                for kind in ("calls", "meetings", "kp"):
                    append(admin, {"login": person["login"], "month": month, "code": code, "kind": kind})
            query = {"month": captured[:7], "code": code, "kind": "meetings"}
            append(target, query)
            append(admin, {**query, "login": person["login"], "kind": "missing"})
            append(admin, {**query, "login": person["login"], "code": "gross_profit"})
            if edge:
                append(1, {**query, "login": person["login"]})
                append(target, {**query, "login": "another"})
        append(admin, {"login": "missing"})
        roles = set()
    for target, person in enumerate(staff):
        role = person.get("position")
        if role not in roles or not person.get("visible", person.get("role") != "manager"):
            continue
        for offset in (range(-1, 13) if detached else (0, 2, 3)):
            month = common.month_add(captured[:7], -offset)
            query = {"login": person["login"], "month": month}
            app.session_user = lambda _: staff[admin]
            started = time.perf_counter()
            result = handler.api_response("GET", "/api/employee", query)
            elapsed += time.perf_counter() - started
            assert result.code == 200
            card = result.data
            # Reuse the independently verified monthly calculation as the
            # input to the detailed renderer. No detail fields are supplied.
            report = pick(card, "login", "name", "position", "position_title", "department", "salary",
                          "kpi_bonus", "month", "draft", "setup_issues", "outside_fund", "working_days",
                          "working_days_elapsed", "in_progress", "payout_mode", "zero_all", "warnings",
                          "payout", "payout_before_zero", "share", "met_count", "item_count", "absent")
            report["items"] = [pick(i, "code", "n", "title", "weight", "amount", "pct", "status", "payout")
                               for i in card["items"]]
            ctx = app.engine._ctx(month)
            ctx.update(weeks=common.weeks_of_month(month), days=app.engine._absence(person, ctx)["days"])
            cases.append({"target": target, "actor": admin, "q": query, "report": report, "ctx": ctx,
                          "items": app.engine.items_for(rules["positions"][role], month), "expected": card})
            if edge or detached:
                # Excluded source rows are needed for validation and undo, never in the browser response.
                raw = app.engine.compute(person["login"], month)
                cases[-1]["removed"] = [{"code": item["code"], **pick(row, "kind", "ref", "label")}
                                        for item in raw["items"] for row in item.get("review_rows", [])
                                        if row.get("excluded")]
            if edge and offset == 0:
                for actor in (target, 1):
                    app.session_user = lambda _: staff[actor]
                    scoped = handler.api_response("GET", "/api/employee", query)
                    assert scoped.code == 200
                    cases.append({**cases[-1], "actor": actor, "expected": scoped.data})
    assert cases
    sql = None if detached else "\n".join(db.iterdump())
    if detached:
        assert db.total_changes == 0
    db.close()
    public = pick(cfg, "portal_origin", "holidays", "workdays")
    public["letters_sheet"] = {"url": bool(cfg.get("letters_sheet", {}).get("url")),
                               "topics": cfg.get("letters_sheet", {}).get("topics", [])}
    public["bitrix24"] = pick(cfg.get("bitrix24", {}), "min_call_seconds")
    public["bitrix24"]["fields"] = {"company_lpr": bool(cfg.get("bitrix24", {}).get("fields", {}).get("company_lpr"))}
    public["employees"] = [pick(p, "login", "name", "position", "b24_user_id", "department", "onec_manager",
                                "absences", "role", "view_dept_kpi", "visible") for p in staff]
    json.dump(dict(cfg=public, rules=rules, now=captured, cases=cases, sql=sql, elapsed=round(elapsed * 1000)),
              sys.stdout, ensure_ascii=False, default=str, allow_nan=False)


if __name__ == "__main__":
    main()

"""Reference responses and database state for the 125-step KPI correction test."""
import datetime as dt
import json
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import common, engine, kpi_deleted, server
from rust_kpi_employee_reference import edge_data


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 12, 16, 12, 15)
        return value if tz is None else value.replace(tzinfo=dt.timezone(dt.timedelta(hours=5))).astimezone(tz)


class Date(dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 16)


TABLES = {
    "kpi_exclusions": "emp,month,kind,ref,label",
    "kpi_decisions": "emp,month,kind,ref,approved",
    "monthly_scores": "emp,month,criterion,score,comment",
    "manual_fields": "tbl,ref,field,value",
    "lead_approvals": "emp,month,ref,approved",
    "manual_scores": "emp,week,criterion,score",
}


def initialize(db, cfg):
    people = edge_data(db, cfg)
    people.append({"login": "mk", "name": "MK", "position": "marketing", "b24_user_id": 888,
                   "role": "employee", "visible": True, "department": "Test"})
    db.executescript("""
        CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY,content_rev INTEGER,staff_rev INTEGER);
        INSERT INTO ttk_rust_snapshot VALUES (1,1,1);
        INSERT INTO employees(login,name,department,admin,visible) VALUES('manager','Admin','Test',1,1);
        INSERT INTO sessions(token,login,expires) VALUES ('temporary-test','manager','2030-01-01');
        INSERT INTO leads(id,emp,title,qualified_date,need,budget,lpr,solvency,next_step)
            VALUES ('l1','pm','L1','2026-12-11',1,1,1,1,1);
        INSERT INTO sales(id,doc,emp,dt,due_date,paid_date,revenue)
            VALUES('b3','D3','pm','2026-09-11','2026-09-19',NULL,100);
    """)
    trial = {
        "month": "2026-12",
        "items": {
            "marketing_companies": {"goal": 2, "rows": [
                {"id": "a", "strict": "review", "company": "co1"},
                {"id": "b", "strict": "review", "company": "co1"},
            ]},
            "marketing_investments": {"goal": 2, "rows": [{"id": "c", "strict": "review", "company": "co1"}]},
            "marketing_inbound": {"total": 3, "sales": 1, "unknown": 0, "overdue": [],
                                  "rows": [{"id": "1", "days": 10}, {"id": "2", "days": 0}]},
            "marketing_discipline": {"rows": [
                {"id": "w1", "status": "late"}, {"id": "w2", "status": "ok"}, {"id": "w3", "status": "future"},
            ]},
            "marketing_materials": {"rows": [{"id": "m1", "status": "ok"}]},
            "marketing_crm": {"audit": {"total": 2}, "client_ids": ["11", "12"],
                              "issues": [{"id": "11", "missing": ["inn"]}]},
        },
    }
    db.execute("INSERT INTO marketing_months VALUES(?,?,?,?,?,?)",
               ("mk", "888", "2026-12", "updated", "{}", json.dumps(trial)))
    db.commit()
    return people


def main():
    dt.date, dt.datetime = Date, Clock
    cfg = {
        "test_snapshot": 1, "staff_rev": 1, "review_kinds": kpi_deleted.KINDS,
        "criteria_titles": engine.CRITERIA_TITLES, "portal_origin": "https://test.invalid",
        "bitrix24": {"webhook": "https://test.invalid/"}, "marketing": {"author_id": 888},
    }
    db = common.connect(":memory:")
    people = initialize(db, cfg)
    sql = "\n".join(db.iterdump())
    rules = common.load_rules()
    app = server.App.__new__(server.App)
    app.con, app.rules, app.config = db, rules, cfg
    app.engine, app.lock = engine.Engine(db, rules, cfg), threading.RLock()
    handler = server.Handler.__new__(server.Handler)
    handler.app, handler.token = app, lambda: "temporary-test"
    app.session_user = lambda _: people[0]
    cases = []

    def run(path, body=None, **query):
        method = "POST" if body is not None else "GET"
        submitted = body
        current = body and body.get("revision") == "current"
        if current:
            key = tuple(body[field] for field in ("emp", "month", "code", "kind", "ref"))
            stamp = db.execute(
                "SELECT updated FROM kpi_exclusions WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?",
                key).fetchone()[0]
            submitted = dict(body, revision=stamp)
        handler.body = lambda: submitted
        response = handler.api_response(method, "/api/" + path, query)
        if current:
            assert response.code == 200
        if path == "kpi-deleted" and response.code == 200:
            for record in response.data["records"]:
                revision = record.pop("revision")
                removed_at = record.pop("removed_at")
                assert revision and removed_at
        tables = {name: [list(row) for row in db.execute(f"SELECT {columns} FROM {name} ORDER BY 1,2,3")]
                  for name, columns in TABLES.items()}
        cases.append(dict(path="/api/" + path, body=body, method=method, q=query,
                          expected=[response.code, response.data], tables=tables))

    def review(login, month, code, kind, ref):
        row = dict(emp=login, month=month, code=code, kind=kind, ref=ref)

        def action(name, value, **extra):
            run("kpi-" + name, dict(row, value=value, **extra))

        action("decision", 0)
        action("exclusion", True)
        action("decision", 1)
        action("exclusion", True)
        run("kpi-deleted", login=login, month=month)
        run("employee", login=login, month=month)
        action("exclusion", False, revision="stale")
        action("exclusion", False, revision="current")
        action("exclusion", False, revision="stale")
        action("decision", None)
        run("employee", login=login, month=month)

    for row in [
        ("pm", "2026-12", "qualified_leads", "leads", "l1"),
        ("pm", "2026-09", "receivables_pm", "sale_due", "b3"),
        ("pm", "2026-12", "operational_activity", "calls", "act11"),
        ("supply", "2026-12", "deferred_payment", "supplier_order", "order1"),
        ("supply", "2026-12", "competitive_purchases", "purchase", "lot:batch"),
        ("mk", "2026-12", "marketing_companies", "leads", "a"),
        ("mk", "2026-12", "marketing_discipline", "discipline", "w1"),
        ("mk", "2026-12", "marketing_inbound", "incoming", "1"),
        ("mk", "2026-12", "marketing_crm", "company", "11"),
    ]:
        review(*row)
    for field, value in [("paid_date", "unpaid"), ("paid_date", "2026-12-14"), ("paid_date", None),
                         ("due_date", "2026-12-16"), ("due_date", None)]:
        run("manual", dict(table="receivables", ref="debt", field=field, value=value))
        run("employee", login="tender", month="2026-12")
    for value in [91, None, 0, False, 125, "invalid"]:
        run("month-score", dict(emp="mk", month="2026-12", criterion="marketing_materials", score=value))
        run("employee", login="mk", month="2026-12")
    for value in ["2026-1-5", "20260105", "2026-W02-1"]:
        run("score", dict(emp="pm", week=value, criterion="docs", score=80))
    run("plan", dict(emp="pm", month="2026-+1", metric="revenue", value=100))
    db.close()
    json.dump(dict(cfg=cfg, rules=rules, sql=sql, cases=cases), sys.stdout, ensure_ascii=False, default=str)


if __name__ == "__main__":
    main()

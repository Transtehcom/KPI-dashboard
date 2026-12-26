"""Reference responses for rust_metrics_parity.rs, sent only over its private pipe."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app import common, employees, section_access
from app.server import App, Handler


def demo():
    db = common.connect(":memory:")
    db.executescript("""
        INSERT INTO department_section_access VALUES
            ('ОП','["metrics"]'),('Отдел логистики (ОЛ)','["metrics"]'),('ОС','["metrics"]');
        INSERT INTO employees(login,name,department,sort,onec_manager,admin,visible,view_dept_kpi) VALUES
          ('admin','Admin','IT',0,'A',1,1,0),('lead','Lead','ОП',1,'S',0,1,1),
          ('sale','Member','ОП',2,'T',0,1,0),('log','Log','ОЛ',3,'L',0,1,1),
          ('carrier','Transport','Отдел логистики',4,'C',0,1,0),('other','Supply','ОС',5,'O',0,1,0),
          ('none','None','IT',6,'Z',0,1,0);
        INSERT INTO supply_funnel(id,emp,doc,dt,status,closed_at,customer_order,order_dt,due_at,stage) VALUES
          ('f1','lead','R1','2026-10-01',NULL,'2026-10-03','X-1','2026-10-05',NULL,'ordered'),
          ('f2','other','R2','2026-10-20','Поступила',NULL,NULL,NULL,'2026-10-21T11:00:00','open'),
          ('f3','other','R3','2026-09-10','Отработана','2026-09-11',NULL,NULL,NULL,'done'),
          ('f4','1c:','R4','2026-10-17','Отработана',NULL,NULL,NULL,NULL,'ordered'),
          ('f5','1c:External','R5','2026-10-09',NULL,NULL,NULL,NULL,NULL,'cancelled'),
          ('f6',NULL,'R6','2026-10-11',NULL,NULL,NULL,NULL,NULL,'open');
        INSERT INTO supplier_orders(id,emp,doc,dt,supplier,customer_order,planned_date,actual_date,amount_novat) VALUES
          ('o1','other','O1','2026-10-06','Vendor','X-1','2026-10-20',NULL,123.45),
          ('o2','other','O2','2026-10-10','Vendor','Y','2026-10-12','2026-10-14',110),
          ('o3','1c:External','O3','2026-08-03','Vendor',NULL,NULL,NULL,NULL),
          ('o4','other','O4','2026-10-28','Vendor',NULL,'2026-11-03',NULL,NULL);
        INSERT INTO transport_requests(id,emp,doc,dt,created_at,status,deleted,sales_manager,history,due_at) VALUES
          ('t1','log','T1','2026-10-15','2026-10-15T08:00:00','ВРаботе',0,NULL,
              '[["Поступила","2026-09-01"],["ЗапросИнформации","2026-10-17"],["ВРаботе","2026-10-20"]]',NULL),
          ('t2','other','T2','2026-10-18','2026-10-18T10:00:00','Поступила',1,'L',NULL,NULL),
          ('t3','other','T3','2026-10-18','2026-10-18T11:00:00','ВРаботе',0,'LL',NULL,NULL),
          ('t4','carrier','T4','2026-10-20',NULL,'Отработана',0,'S',
              '[["Поступила","2026-10-19"],["Отработана","2026-10-22T11:11:12"]]', '2026-10-21T15:00:00'),
          ('t5','other','T5','2026-10-20',NULL,'Иное',0,'C',NULL,NULL);
        INSERT INTO forwarder_orders(id,emp,doc,dt,status,deleted,ship_date,delivery_date,dop,dof) VALUES
          ('d','log','d','2026-10-16','ПоискТС',0,'2026-10-21',NULL,NULL,NULL),
          ('e','other','e','2026-10-16','ВПути',0,NULL,'2026-10-21',NULL,NULL),
          ('f','carrier','f','2026-10-16','Завершено',0,NULL,NULL,'2026-10-14','2026-10-16'),
          ('g','log','g','2025-08-16','ВПути',0,NULL,NULL,NULL,NULL),
          ('h','log','h','2026-10-17','ГотовКВыдачи',0,NULL,NULL,NULL,NULL),
          ('i','log','i','2026-10-16','ПоискТС',1,'2026-10-21',NULL,NULL,NULL);
        INSERT INTO sales_objects(id,emp,type,client,stage,channel,order_1c,due) VALUES
          ('Б24-С-001','lead','Сделка','K','Расчёт','Прямые','X-1','2026-10-19T13:00'),
          ('Б24-Л-8','sale','Лид','C','Лиды','Прямые',NULL,NULL),
          ('closed','sale','Лид','Q','Закрыто успешно','Тендеры',NULL,NULL),
          ('unknown','sale','Сделка','Q','Нет этапа','Тендеры',NULL,'2026-10-11'),
          ('unassigned','other','Исполнение','B','Исполнение','Прямые',NULL,NULL),
          ('handover','sale','Исполнение','C','Передача в исполнение','Прямые','X-1',NULL),
          ('debt','sale','Исполнение','C','Приёмка и оплата','Прямые','X-1',NULL);
        INSERT INTO sales_actions(id,obj_id,what,dept,executor,due,kind,status,needs_id,ord) VALUES
          ('1','Б24-С-001','Normal','Продажи','A','2026-10-20T11:00','Расчёт','Открыто','Нет',1),
          ('2','Б24-С-001','Urgent','Финансы','B','2026-10-24T11:59','Подача','Ожидание','Да',2),
          ('3','unassigned','Hidden','Финансы','C','2026-10-22T09:00','Подача','Ожидание','Да',3),
          ('4','missing','Lost','Продажи','D',NULL,'Расчёт','Открыто','Да',4),
          ('5','Б24-Л-8','Ask','Продажи','D',NULL,'Расчёт','Открыто','Да',5),
          ('6','closed','Inactive','Продажи','D','2026-10-22T12:00','Контакт','Открыто','Да',6),
          ('7','Б24-Л-8',NULL,'Юрист',NULL,'2026-10-22T14:00','Согласование','Ожидание','Нет',7);
        INSERT INTO crm_deals(id,emp,client,client_ref) VALUES ('deal001','lead','K','COMPANY:321'),('lead8','sale',NULL,'CONTACT:90');
        INSERT INTO receivables(id,emp,doc,amount,due_date,paid_date) VALUES
           ('1','lead','X-1',1900,'2026-10-19',NULL),('2','sale','X-1',800,'2026-10-13',NULL),
           ('3','other','X-1',400,'2026-10-15',NULL);
        INSERT INTO sales(id,emp,doc,signed) VALUES ('1','lead','X-10',1),('2','sale','X-1',1);
    """)
    db.commit()
    cfg = {"mode": "demo", "portal_origin": "https://crm.example.test:8443",
           "bitrix24": {"webhook": "https://crm.example.test:8443/"},
           "sync": {"months_back": 6}, "metrics": {"supply": {"handed_days": 9, "ship_soon_days": 4}}}
    return db, cfg, "2026-10-22T12:00:31"


def detached():
    root = ROOT / "data" / "private-rust"
    cfg = json.loads((root / "snapshot.json").read_text(encoding="utf-8-sig"))
    assert cfg.get("test_snapshot") == 1
    db = sqlite3.connect((root / "dashboard.sqlite").as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    captured = db.execute("SELECT captured_at FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
    assert captured == cfg["captured_at"]
    return db, cfg, captured


def scoped_memory(source):
    # The reference department reader builds TEMP views. Keep even those
    # temporary structures away from the detached file and its connection.
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA temp_store=MEMORY")
    for table in ("employees", "department_section_access", "forwarder_orders", "supply_funnel",
                  "supplier_orders", "sales", "receivables", "crm_deals", "sales_objects",
                  "transport_requests", "sales_actions"):
        create = source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        db.execute(create)
        columns = [row[1] for row in source.execute("PRAGMA table_info(" + table + ")")]
        columns = ["rowid"] + columns
        db.executemany("INSERT INTO " + table + "(" + ",".join(columns) + ") VALUES(" + ",".join("?" * len(columns)) + ")",
                       source.execute("SELECT rowid,* FROM " + table))
    db.commit()
    db.execute("PRAGMA query_only=ON")
    return db


def main():
    if len(sys.argv) != 2 or sys.stdout.isatty():
        raise SystemExit("Run from the Rust integration test")
    scenario = sys.argv[1]
    memory = scenario == "demo"
    db, cfg, captured = demo() if memory else detached()
    rules = common.load_rules()
    staff = employees.apply(db, cfg, rules)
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
    app = App.__new__(App)
    app.con = scoped_memory(db) if scenario == "scope" else db
    app.config, app.rules, app.lock = cfg, rules, threading.RLock()
    handler = Handler.__new__(Handler)
    handler.app, handler.token, handler.body = app, lambda: "fixture", lambda: {}
    cases = []
    manager = next(i for i, person in enumerate(staff) if person["role"] == "manager")

    def add(index, kind, method="GET", **params):
        query = {"kind": kind, **params}
        app.session_user = lambda _: staff[index]
        start = time.perf_counter()
        response = handler.api_response(method, "/api/metrics", query)
        assert response.code in (200, 400, 403, 405)
        cases.append({"actor": index, "query": query, "status": response.code, "data": response.data,
                      "method": method, "elapsed": int((time.perf_counter() - start) * 1000)})

    if memory or scenario == "manager":
        for kind in ("sales", "supply", "logistics"):
            add(manager, kind)
            if kind == "sales":
                selected = next((p["login"] for p in staff if p["department"] == "ОП"), "Все")
                add(manager, kind, emp=selected, channel="Тендеры")
            else:
                add(manager, kind, date_from=common.month_add(captured[:7], -2) + "-01", date_to=captured[:10])
        for kind, params in (("bad", {}), ("sales", {"date_from": "2026-02-29"}),
                             ("logistics", {"date_to": "20260101", "date_from": "20260201"}),
                             ("supply", {"month": "not-a-month"})):
            add(manager, kind, **params)
        add(manager, "sales", "POST")
    if memory or scenario == "scope":
        groups = set()
        for index, person in enumerate(staff):
            if person["role"] == "manager":
                continue
            kinds = section_access.metric_kinds(person)
            allowed = "metrics" in section_access.visible(db, person.get("department"))
            group = kinds, allowed, bool(person.get("view_dept_kpi"))
            if group in groups:
                continue
            groups.add(group)
            for kind in ("sales", "supply", "logistics"):
                add(index, kind)
    assert cases
    sql = "\n".join(db.iterdump()) if memory else None
    if not memory:
        assert db.total_changes == 0
    if app.con is not db:
        app.con.close()
    db.close()
    public = {key: cfg.get(key) for key in ("metrics", "portal_origin", "sync")}
    public["employees"] = [{k: p[k] for k in ("login", "name", "department", "role", "view_dept_kpi") if k in p}
                           for p in staff]
    json.dump({"cfg": public, "now": captured, "cases": cases, "sql": sql},
              sys.stdout, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()

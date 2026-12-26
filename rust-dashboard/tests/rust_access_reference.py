"""Build a synthetic, in-memory HTTP trace for rust_access_parity.rs.

No dashboard processes, private configs, real accounts, files, or connectors.
The Rust test receives only the generated fixture and reference replies via pipe.
"""
import copy
import datetime as dt
import json
from http.client import HTTPMessage
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.bind"):
        raise AssertionError("access parity must stay offline")
    if event == "sqlite3.connect" and args[0] != ":memory:":
        raise AssertionError("access parity must use an in-memory database")


sys.addaudithook(offline)
from app import common, employees, presence, server, zup_absences

NOW = dt.datetime.now().replace(microsecond=125000)
STAMP = 1800000000
MONTH = NOW.strftime("%Y-%m")


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        assert tz is None
        return NOW


def role(title, department, *, draft=False):
    return dict(title=title, department=department, salary=1000, kpi_bonus=100,
                draft=draft, items=[
                    dict(title="Старый", code="old", weight=10, until=common.month_add(MONTH, -1)),
                    dict(title="Показатель", code="first", weight=10, period="месяц",
                         weights={MONTH: 50, common.month_add(MONTH, -2): 5},
                         draft_notes=["Уточнить"], target_text="Тест"),
                    dict(title="Будущий", code="future", weight=20, **{"from": common.month_add(MONTH, 1)}),
                    dict(title="Второй", code="second", weight=50, until=MONTH)
                ])


RULES = dict(
    payout={"mode": "linear"}, departments={"ОП": "Продажи", "ОЛ": "Логистика", "ОК": "Кадры"},
    positions={
        "rep": role("Специалист", "ОП"),
        "marketing": role("Маркетинг", "ОП"),
        "hr": role("Кадры", "ОК", draft=True),
        "log": role("Логистика", "ОЛ"),
    },
)


def person(login, department=None, position=None, **extra):
    return dict(login=login, name="Тест " + login, department=department, position=position, **extra)


def config():
    return dict(
        mode="live", server={"session_hours": 1.75}, operations={"enabled": True},
        portal_origin="https://crm.example.invalid:8443",
        bitrix24={"webhook": "https://crm.example.invalid:8443/no-export/"},
        marketing={"author_id": "30"},
        zup={"base_url": "https://example.invalid/", "absences": {"enabled": True},
             "hr_trial": {"hr_user_id": 40}},
        employees=[
            person("admin", role="manager"),
            person("lead", "ОП", "rep", b24_user_id=10),
            person("basic", "ОП", "rep", b24_user_id=20, onec_manager='Тест "А", Б',
                   absences=[{"from": "2026-03-03", "to": "2026-03-05", "kind": "leave"}]),
            person("author", "ОП", "marketing", b24_user_id=30),
            person("hr", "ОК", "hr", b24_user_id=40),
            person("hidden", "ОП", "marketing", b24_user_id=50, visible=False),
            person("log1", "Отдел логистики", "log"),
            person("log2", "ОЛ", "log"),
            person("empty", None, None, visible=True),
        ])


def public(app):
    cfg = copy.deepcopy(app.config)
    cfg.pop("bitrix24")
    cfg["zup_absence_source"] = zup_absences._source(cfg)
    cfg["zup"].pop("base_url")
    cfg["criteria_titles"] = server.CRITERIA_TITLES
    cfg["sync_running"] = False
    return cfg


def seed(db):
    server.dt = types.SimpleNamespace(**vars(dt))
    server.dt.datetime = Clock
    presence.dt = server.dt
    presence.now = lambda: STAMP
    server.current_month = lambda: MONTH
    server.load_rules = lambda: RULES
    app = server.App(config=config(), con=db)
    db.executescript("""
        UPDATE employees SET listen_dept=1,view_dept_kpi=1 WHERE login IN ('lead','log1');
        UPDATE employees SET view_personnel=1 WHERE login='hr';
        UPDATE employees SET sellbird_mail_revision='pilot',sellbird_workspace='internal' WHERE login='basic';
        INSERT INTO department_section_access VALUES
          ('ОП','["workload","kpi","staff","metrics","funnel","personnel"]'),
          ('Отдел логистики (ОЛ)','["staff","metrics","workload","kpi"]'),
          ('ОК','["metrics","kpi","staff"]'),
          ('','[]');
        INSERT INTO workmail_accounts VALUES('basic','test@example.invalid','pilot');
        INSERT INTO workmail_purge_queue VALUES('author','old@example.invalid');
        INSERT INTO help_recipient VALUES(1,'lead');
        INSERT INTO sync_log VALUES(2,'s','end','ok','only admins');
        INSERT INTO sessions SELECT 'session-'||login,login,'2999-01-01' FROM employees;
        INSERT INTO sessions VALUES('expired','lead','2001-01-01');
        INSERT INTO employee_presence VALUES('author',100,200);
        CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY,staff_rev INTEGER NOT NULL);
        INSERT INTO ttk_rust_snapshot VALUES(1,0);
        INSERT INTO gpt_chats(id,owner,title) VALUES('chat-id','FormerUser','Test');
        INSERT INTO call_records(id,emp) VALUES('archived','past-record');
        INSERT INTO help_deliveries(sender,request_id,digest,recipient) VALUES('past-help','x','test',1);
    """)
    for table in ('employees','users','department_section_access','help_recipient','retired_logins'):
        for action in ('INSERT','UPDATE','DELETE'):
            db.execute(f"""CREATE TRIGGER revision_{table}_{action} AFTER {action} ON {table}
                          BEGIN UPDATE ttk_rust_snapshot SET staff_rev=staff_rev+1; END""")
    password_hash, salt = server.hash_password("пароль ", "0123456789abcdef0123456789abcdef")
    db.execute("INSERT INTO users VALUES('basic',?,?)", (password_hash, salt))
    db.execute("INSERT INTO zup_absence_sync VALUES(1,?,'checked','updated',NULL,'{}')",
               (zup_absences._source(app.config),))
    db.execute("INSERT INTO zup_absence_profiles VALUES('basic',?,?)", (
        zup_absences._profile(app.user("basic")),
        json.dumps(dict(status="ok", warnings=0, periods=[
            {"from": "2026-03-01", "to": "2026-03-04", "kind": "sick"},
        ]))))
    db.commit()
    employees.apply(db, app.config, app.rules)
    return app


def trace(db):
    app = seed(db)
    tokens = {}
    steps = []
    output = dict(sql="\n".join(db.iterdump()), cfg=public(app), rules=RULES,
                  now=NOW.isoformat(), stamp=STAMP, steps=steps)

    def state():
        labels = {value: key for key, value in tokens.items()}
        return dict(
            sessions={labels.get(token, token): [login, expiry]
                      for token, login, expiry in db.execute("SELECT token,login,expires FROM sessions")},
            activity=[dict(row) for row in db.execute("SELECT * FROM employee_presence ORDER BY login")],
        )

    def request(who, path, body=None, query=None, issued=None):
        method = "POST" if body is not None else "GET"
        token = "" if not who else who if who in tokens or who == "expired" else "session-" + who
        handler = server.Handler.__new__(server.Handler)
        handler.app, handler.path = app, path
        handler.client_address = ("127.0.0.1", 1)
        handler.headers = HTTPMessage()
        if token:
            handler.headers["Cookie"] = "kpi_session=" + tokens.get(token, token)
        handler.body = lambda: copy.deepcopy(body)
        reply = handler.api_response(method, path, query or {})
        assert reply.code < 500, (method, path, reply.code)
        if issued:
            assert reply.code == 200 and reply.cookie.startswith("kpi_session=")
            tokens[issued] = reply.cookie.split(";", 1)[0].split("=", 1)[1]
        steps.append(dict(method=method, path=path, token=token, body=body, query=query or {},
                          issued=issued, status=reply.code, result=copy.deepcopy(reply.data), state=state()))
        if path=="/api/staff" and method=="POST":
            steps[-1]["staff_state"]=dict(
                employees=copy.deepcopy(app.config["employees"]),
                revision=db.execute("SELECT staff_rev FROM ttk_rust_snapshot").fetchone()[0],
                bindings={login:[len(pwd),len(salt)] for login,pwd,salt in db.execute("SELECT * FROM users")},
                retired=[r[0] for r in db.execute("SELECT login FROM retired_logins ORDER BY login")],
                departments={d:json.loads(raw) for d,raw in db.execute("SELECT * FROM department_section_access")},
                helpers=[r[0] for r in db.execute("SELECT login FROM help_recipient")])

    def change(sql):
        db.executescript(sql)
        employees.apply(db, app.config, app.rules)
        steps.append(dict(sql=sql, cfg=public(app)))

    request("", "/api/bootstrap")
    request("expired", "/api/bootstrap")
    request("admin", "/api/staff")
    request("admin", "/api/sync")
    request("basic", "/api/sync")
    for who in ("admin", "lead", "basic", "log1", "hr", "empty"):
        request(who, "/api/bootstrap")
        request(who, "/api/staff")
        request(who, "/api/presence", {"staff": True})
    request("lead", "/api/presence")
    request("lead", "/api/presence", {"staff": 0})
    request("lead", "/api/presence", {"login": "admin"})
    request("lead", "/api/presence", {})
    request("lead", "/api/staff")
    request("lead", "/api/staff", {"action": "delete", "login": "basic"})
    for path in ("/api/money", "/api/suppliers", "/api/supplier-directory.xlsx",
                 "/api/carriers.xlsx", "/api/gpt-chat", "/api/call-transcript",
                 "/api/overview", "/api/personnel/app.js", "/api/hr-trial"):
        request("basic", path)
    for path in ("/api/employee", "/api/employee-trend", "/api/kpi-records"):
        request("lead", path, query={"login": "hidden"})
    request("lead", "/api/metrics", query={"kind": "supply"})
    request("lead", "/api/metrics", {})
    request("lead", "/api/operations", query={"kind": "logistics"})
    request("log1", "/api/operations/detail")
    request("lead", "/api/bootstrap", query={"month": "2026-13"})
    request("basic", "/api/workload-members", {})
    request("basic", "/api/funnel", {})
    request("basic", "/api/sync", {})
    request("", "/api/login", {"login": "basic", "password": "пароль"})
    for _ in range(11):
        request("", "/api/login", {"login": "unused", "password": "wrong"})
    for label in ("first", "second"):
        request("", "/api/login", {"login": "  BASIC ", "password": "пароль "}, issued=label)
        request(label, "/api/bootstrap")
    request("first", "/api/logout", {})
    request("first", "/api/bootstrap")
    request("second", "/api/presence", {})
    request("second", "/api/logout", {})
    request("second", "/api/logout", {})
    request("admin", "/api/staff")

    def edit(action, **fields):
        request("admin", "/api/staff", dict(action=action, **fields))

    edit("unsupported")
    edit("help-recipient",login="empty")
    edit("help-recipient",login="absent")
    edit("help-recipient",login="admin")
    edit("help-recipient",login="basic")
    edit("help-recipient",login="")
    edit("help-recipient",login="lead")
    edit("department-sections",department="bad",sections=["kpi"])
    edit("department-sections",department="ОП",sections=["mail"])
    edit("department-sections",department="ОП",sections=["personnel"])
    edit("department-sections",department="ОП",sections="calls")
    edit("department-sections",department="Отдел логистики",sections=["staff","kpi","kpi","calls"])
    request("log1","/api/bootstrap")
    edit("department-sections",department="",sections=["staff","funnel"])
    request("empty","/api/bootstrap")
    edit("delete",login="basic")
    edit("delete",login="admin")
    edit("delete",login="absent")
    edit("update",login="admin",name="Администратор",admin=False)
    edit("update",login="absent",name="Временный")
    clean=dict(login="  NeW-Test  ",name=" Новый   сотрудник ",password="пример1",
               position="log",department=" ОЛ ",title=" Специалист  ",onec_manager="  Тест  ",
               b24_user_id="https://example.invalid/company/personal/user/77/",
               view_personnel=True,view_dept_kpi=True,listen_dept=True,visible=True,
               absences=[{"from":"2026-03-15","kind":"leave","reason":"  Кратко   "},
                         {"from":"20260301","to":"20260302","kind":"travel"}])
    for fields in [
        {"login":"?"},{"login":"aa."*11},{"name":""},{"name":"я"*101},{"position":"unknown"},
        {"b24_user_id":"not a link"},{"password":"短"},{"absences":"bad"},{"absences":[None]},
        {"absences":[{"from":"2026-02-31"}]},{"absences":[{"from":"2026-03-11","to":"2026-03-10"}]},
        {"absences":[{"from":"2026-01-01","kind":"unknown"}]},
        {"view_personnel":1},{"sellbird_mail":True,"workmail_revision":"bad"},
        {"login":"basic"},{"b24_user_id":30},{"login":"formeruser"},{"login":"past-record"},{"login":"past-help"}
    ]:
        edit("create",**{**clean,**fields})
    edit("create",**clean)
    request("", "/api/login",{"login":"new-test","password":"пример1"},issued="new-first")
    request("new-first","/api/bootstrap")
    edit("help-recipient",login="new-test")
    edit("update",login="new-test",name="Обновлён",password="",position="log",department="ОЛ",
         title="а"*110,b24_user_id=77,onec_manager="б"*155,visible=True)
    request("new-first","/api/bootstrap")
    edit("update",login="new-test",name="Обновлён",password="пример2",position="rep",department="ОП",
         b24_user_id=77,absences=[],view_personnel=False,view_dept_kpi=False,visible=True)
    request("new-first","/api/bootstrap")
    request("", "/api/login",{"login":"new-test","password":"пример1"})
    request("", "/api/login",{"login":"new-test","password":"пример2"},issued="new-second")
    request("new-second","/api/bootstrap")
    edit("delete",login="new-test")
    request("new-second","/api/bootstrap")
    edit("create",**clean)
    edit("help-recipient",login="lead")
    update=dict(login="basic",name="Тест basic",visible=True,position="rep",department="ОП",b24_user_id=20)
    edit("update",**update,sellbird_mail=True,workmail_revision="changed")
    edit("update",**update,sellbird_mail=False)
    edit("update",**update,sellbird_mail=True,workmail_revision="pilot")

    app.config["call_records"] = {"listen_own": False}
    app.config["marketing"] = {}
    change("UPDATE employees SET view_dept_kpi=0 WHERE login='lead';")
    request("lead", "/api/bootstrap")
    request("lead", "/api/staff")
    request("lead", "/api/presence", {"staff": True})
    request("lead", "/api/employee", query={"login": "basic"})
    change("UPDATE employees SET listen_dept=0 WHERE login='lead'; DELETE FROM help_recipient;")
    request("lead", "/api/staff")
    request("lead", "/api/presence", {"staff": True})
    app.config["mode"] = "demo"
    change("UPDATE department_section_access SET sections='[]' WHERE department='ОП';")
    request("admin", "/api/staff")
    request("admin", "/api/bootstrap")
    request("basic", "/api/bootstrap")
    request("basic", "/api/staff")
    request("basic", "/api/funnel")
    return output


if __name__ == "__main__":
    with common.connect(":memory:") as connection:
        print(json.dumps(trace(connection), ensure_ascii=False))

"""Exercise the Python Personnel and HR handlers offline against synthetic data."""
from copy import deepcopy
import datetime as dt
import hashlib
from http.client import HTTPMessage
import json
from pathlib import Path
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.bind"):
        raise AssertionError("personnel parity must stay offline")
    if event == "sqlite3.connect" and args[0] != ":memory:":
        raise AssertionError("only SQLite in memory is permitted")


sys.addaudithook(offline)
from app import common, employees, personnel, server, hr_trial, hr_projects, hr_hiring, hr_adaptation, hr_kpi, hr_quality, engine

NOW = dt.datetime.fromisoformat("2027-01-10T12:15:07")
RULES = {"positions":{
    "hr":{"title":"Подбор","department":"ОК","active_from":"2026-11","salary":1000,"kpi_bonus":100,
          "items":[{"code":"hr_vacancy_time","enabled":False,"params":{
              "project_id":77,"project_title":"Подбор","levels":{"entry":{"max":30}}}},
              {"code":"hr_automation","enabled":False,"params":{"project_id":78,"project_title":"ИТ"}}]},
    "other":{"title":"Тест","department":"ОК","salary":1000,"kpi_bonus":100,"items":[]}}}


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return NOW
        return NOW.replace(tzinfo=dt.timezone(dt.timedelta(hours=5))).astimezone(tz)


def execute(suite):
    db = common.connect(":memory:")
    personnel.dt = types.SimpleNamespace(**vars(dt))
    personnel.dt.datetime = Clock
    hr_hiring.dt = personnel.dt
    hr_adaptation.datetime = Clock
    engine.today = lambda:NOW.date()
    server.load_rules = lambda: RULES
    cfg = dict(mode="live", hh={"enabled": False},
               zup={"hr_trial": dict(enabled=True, hr_user_id=10, supervisor_ids=[2, 3],
                                     months=["2026-11", "2026-12", "2027-01"])},
               employees=[dict(login="admin", role="manager", name="Администратор"),
                          dict(login="editor", name="Редактор", department="ОК", position="hr", b24_user_id=10),
                          dict(login="inactive", name="Другой", department="ОК", position="hr", b24_user_id=11),
                          dict(login="assistant", name="Тест", department="ОК", position="other", b24_user_id=12),
                          dict(login="staff", name="Сотрудник", department="ОК")])
    app = server.App(config=cfg, con=db)
    db.executescript("""
        UPDATE employees SET view_personnel=1 WHERE login='editor';
        INSERT INTO department_section_access VALUES('ОК','["personnel","kpi"]');
        INSERT INTO sessions SELECT 'test-'||login,login,'2999-01-01' FROM employees;
    """)
    employees.apply(db, cfg, app.rules)
    steps = []
    output = dict(sql="\n".join(db.iterdump()), cfg=deepcopy(cfg), rules=RULES, now=NOW.isoformat(), steps=steps)

    def call(who="editor", path="/api/personnel", body=None, **query):
        method = "POST" if body is not None else "GET"
        handler = server.Handler.__new__(server.Handler)
        handler.app, handler.path = app, path
        handler.headers = HTTPMessage()
        handler.client_address = ("127.0.0.1", 1)
        handler.headers["Cookie"] = "kpi_session=test-" + who
        handler.body = lambda: deepcopy(body)
        result = handler.api_response(method, path, query)
        assert result.code < 500, (path, result.code)
        step = dict(who=who, path=path, method=method, body=deepcopy(body), query=query,
                    status=result.code, response=deepcopy(result.data))
        if path=="/api/hr-summary" and result.code==200:
            step["facts"]=hr_trial.report(db,cfg,details=True)
        if path in ("/api/hr-project","/api/hr-hire-link","/api/hr-adaptation"):
            step["controls"]=hr_kpi.controls(app.engine,app.user("editor"),"2026-12",manager=True)
            hr=app.user("editor")
            month="2026-12"
            row=hr_kpi.facts(db,cfg,hr,app.engine._ctx(month))["data"]
            step["calculation"]=dict(
                hiring=hr_hiring.report(db,hr,month,row.get("hired"),config=cfg,
                                       params=hr_projects.definition(RULES,"hr_vacancy_time")),
                quality=hr_quality.report(db,hr,month),
                adaptation=hr_adaptation.report(db,hr,month),
                automation=hr_projects.automation(db,cfg,hr,month,hr_projects.definition(RULES,"hr_automation")))
            step["edits"]={name:[dict(r) for r in db.execute("SELECT * FROM "+name+" ORDER BY rowid")]
                           for name in ("hr_hire_links","hr_adaptations","hr_task_approvals")}
            for entry in step["edits"]["hr_task_approvals"]:
                entry["dates"]=json.loads(entry["dates"])
        if body is not None:
            rows = []
            for row in db.execute("SELECT * FROM personnel_reports ORDER BY id"):
                data = dict(row)
                data["payload"] = json.loads(data["payload"])
                rows.append(data)
            step["stored"] = rows
        steps.append(step)

    def change(sql):
        db.executescript(sql)
        employees.apply(db, cfg, app.rules)
        steps.append(dict(sql=sql, cfg=deepcopy(cfg)))

    suite(call, change, cfg)
    db.close()
    return output


def listing(call, change, cfg):
    call()
    call("staff")
    call("admin", "/api/personnel/version", calendar="1")
    call("editor", "/api/personnel/version", body={})
    call("staff", "/api/personnel/version")
    for report in ("0", "012", "bad", "999", "1234567890123456789"):
        call(report=report)
    clean = dict(title=" Декабрь  2026 ", summary={"expenses": 125.35, "opened": 50.1, "unread": None},
                 rows=[{"id": "Т-1", "name": "  Оператор   склада", "views": 10.0, "calls": None,
                        "city": "  Тест  "}, {"name": "Стажёр", "responses": 0}],
                 slot="current", revision=0)
    call("staff", body=clean)
    for bad in [
        {"extra": 1}, {"title": ""}, {"title": "a@invalid"}, {"title": "https://example.invalid"},
        {"title": "8 000 000-00-00"}, {"summary": {"unknown": 1}}, {"summary": {"answered": 100.1}},
        {"summary": {"unread": 1.5}}, {"rows": []}, {"rows": "text"}, {"rows": [{"extra": 1}]},
        {"rows": [{"name": "Тест"}]}, {"rows": [{"views": 3}]},
        {"rows": [{"name": "А", "views": True}]}, {"rows": [{"name": "А", "calls": -1}]},
        {"rows": [{"name": "А", "calls": 2, "city": "<>"}]},
        {"rows": [{"name": "А", "views": 0, "id": "bad id"}]},
        {"rows": [{"name": "А", "id": "я", "views": 0}, {"name": "Б", "id": "Я", "views": 0}]},
        {"slot": "previous"}, {"slot": "previous", "base_id": []}, {"slot": "previous", "base_id": {}},
        {"slot": "bad"}, {"revision": 0.0}, {"revision": 4},
    ]:
        call(body={**clean, **bad})
    call(body=clean)
    call(body=clean)
    call("admin", body={**clean, "revision": 1, "slot": "previous", "base_id": 1, "title": "ДЕКАБРЬ 2026"})
    call("admin", body={**clean, "revision": 1, "slot": "previous", "base_id": 9})
    call("admin", body={**clean, "revision": 1, "slot": "previous", "base_id": 1, "title": "Ноябрь 2026"})
    call(report="1")
    call(report="2", calendar="1")
    call(path="/api/personnel/version")
    call(body={**clean, "revision": 2, "base_id": 1, "title": "Январь 2027"})
    call("admin")
    change("UPDATE employees SET view_personnel=0 WHERE login='editor';")
    call()
    call(body=clean)


def calendar(call, change, cfg):
    def report(title, created, rows, key=None):
        data = {"rows": rows, "summary": {"active": len(rows), "unread": 2}}
        if key:
            data.update(source=key, quality30={"received": 4}, summary={"active": len(rows)})
        payload = json.dumps(data, ensure_ascii=False)
        change(f"INSERT INTO personnel_reports(title,created,row_count,payload,is_previous) "
               f"VALUES('{title}','{created}',{len(rows)},'{payload}',0);")

    def read(**kw):
        call(calendar="1", **kw)

    def vacancy(key, views, responses=1):
        return dict(id=key, name="Тест " + key, views=views, responses=responses)

    read()
    read(month="2026-12")
    read(scope="mismatch")
    report("Ноябрь 2026", "2026-12-01T10:00:00", [vacancy("1", 55)])
    read()
    report("Декабрь 2026 г.", "2026-12-02T08:00:00", [vacancy("4", 8), vacancy("5", 12),
           {"name": "Анонимная", "calls": 2}])
    read()
    report("12-2026", "2026-12-04T08:00:00", [vacancy("6", 22), vacancy("3", 3)])
    report("Первый", "2026-12-05T08:00:00", [vacancy("5", 20), vacancy("9", 5)], "hh")
    report("Последний", "2026-12-15T08:00:00", [dict(vacancy("5", 30), calls=4)], "hh")
    report("Демо", "2026-12-28T08:00:00", [vacancy("5", 800)], "hh-demo")
    change("""
        INSERT INTO personnel_archived(vacancy,published,closed,payload) VALUES
          ('3','2026-10-01','2026-11-20','{"id":"3"}'),
          ('5','2026-10-01','2026-12-10','{"id":"5","name":"Старый","views":15,"offers":2}'),
          ('9','2026-10-01','2026-12-11','{"id":"9","name":"Закрыто","views":21}'),
          ('10','2026-10-01','2026-12-31','{"id":"10","name":"Архив","views":11,"responses":2}');
    """)
    for scope in ("all", "active", "manual"):
        read(scope=scope)
    call(report="4")
    call(path="/api/personnel/version", calendar="1")
    report("01.2027", "2027-01-01T12:00:00", [vacancy("a_1", 40), vacancy("4", 2)])
    report("Сводка", "2027-01-04T12:00:00", [vacancy("A_1", 45)], "hh")
    for query in ({}, {"compare": "none"}, {"month": "2026-12", "compare": "2027-01"},
                  {"month": "2026-12", "compare": "2026-12"}, {"month": "2026-13"},
                  {"compare": "2027-04"}, {"scope": "active"}, {"scope": "manual"}):
        read(**query)
    change("""INSERT INTO personnel_archived(vacancy,published,closed,payload) VALUES
          ('33','2027-02-01','2027-02-21','{"id":"33","name":"Архив"}');""")
    read()
    read(scope="active")
    report("2027-03", "2027-03-04T10:00:00", [{"name": "Нет показателей", "views": 0}])
    read()
    call()


def trial(call, change, cfg):
    def get(**params):
        call("admin", "/api/hr-summary", **params)
        call("admin", "/api/hr-trial", **params)

    call("editor", "/api/hr-trial")
    call("staff", "/api/hr-summary")
    call("admin", "/api/hr-summary", body={})
    get()
    change("INSERT INTO hr_trial_report VALUES(1,'checked',NULL,'error',NULL);")
    get()
    change("""UPDATE hr_trial_report SET payload='{"months":[{"month":"2026-10"}]}';""")
    get()
    change("""UPDATE hr_trial_report SET payload='{"months":[{"month":"2026-11"},{"month":"2027-01"}]}';""")
    get()
    change("""UPDATE hr_trial_report SET payload='{"months":[{"month":"2026-11","hired":3},
              {"month":"2026-12","hired":4},{"month":"2027-01","hired":7}],"context":[],"asof":"2026-12-27"}',
              updated='saved',error=NULL;""")
    get()
    change("""
        INSERT INTO sync_log(started,status,message) VALUES
          ('2026-12-18T12:00:00.123456','ok','task_ledger: 12'),('bad','failed','task_ledger: 0');
        INSERT INTO task_ledger(id,uid,creator,status,created,deadline,closed,history) VALUES
          ('a',10,2,'5','2026-11-01','2026-11-03','2026-11-04','[]'),
          ('b',10,3,'5','2026-11-03','2026-11-06','2026-11-05','[["2026-11-05","STATUS","2","5","3"]]'),
          ('c',10,10,'2','2026-11-03','2026-11-06',NULL,'[]'),
          ('d',10,8,'2','2026-11-03','2026-11-06',NULL,'[]'),
          ('e',10,2,'4','2026-11-10','2026-11-09',NULL,'[]'),
          ('f',10,3,'2','2026-11-11','2026-11-16',NULL,'[["2026-11-15","DEADLINE","2026-11-13","2026-11-16","2"]]'),
          ('g',10,3,'2','2026-12-01','2026-12-08',NULL,'[["2026-12-12","RESPONSIBLE_ID","55","10",3]]'),
          ('h',10,2,'5','2026-11-16','2026-11-18','2026-11-17','[["2026-11-16","CREATED_BY","10","2",3]]'),
          ('i',10,2,'2','2026-12-26','2026-12-27',NULL,NULL);
    """)
    get()
    change("UPDATE task_ledger SET history='bad' WHERE id='a';")
    get()
    cfg["zup"]["hr_trial"]["enabled"] = False
    change("SELECT 1;")
    get()


def edits(call,change,cfg):
    month = "2026-12"
    base = dict(emp="editor",month=month)
    rev = Clock.now(dt.timezone.utc).isoformat(timespec="microseconds")

    def apply(path, author="editor", **fields):
        call(author, "/api/hr-"+path, body={**base, **fields})

    for path in ("project","hire-link","adaptation"):
        call("admin","/api/hr-"+path)
        apply(path,"staff")
        apply(path,"admin",emp="unknown")
        apply(path,"admin",emp="assistant")
        apply(path,"admin",month="2026-13")
        apply(path,"inactive",emp="inactive")
        apply(path,month="2026-10")
        apply(path,month="2027-02")
    apply("project","admin")
    apply("adaptation",changes=[])
    people=[dict(event="a",name="A",position="Мастер",hire="2026-12-01",end="2027-03-01",left=None,no_trial=False),
            dict(event="b",name="Б",position="Специалист",hire="2026-12-04",end="2027-03-04",left="2026-12-12",no_trial=False),
            dict(event="inactive",name="Г",position="Специалист",hire="2026-12-04",end=None,left=None,no_trial=True),
            dict(event="excluded",name="Д",position="Тест",hire="2026-12-04",end="2027-03-04",left=None,no_trial=False)]
    for i,person in enumerate(people):
        person.update(outcome=[True,False,None,None][i],active=not bool(person["left"]))
    data=json.dumps(dict(rows=people,adaptation_only=[],at="2026-12-30",observed="2026-12-31"),ensure_ascii=False)
    change(f"""INSERT INTO hr_probation_months VALUES('2026-12','now','{data}');
            INSERT INTO kpi_exclusions(emp,month,code,kind,ref,author,updated)
            VALUES('editor','2026-12','hr_productivity','productivity','excluded','admin','now');""")
    first=dict(event="a",passed_on="2026-12-03",revision="")
    second=dict(event="b",passed_on="2026-12-13",revision="")
    for updates in ([],[None],[{}],[dict(first,event="excluded")],[dict(first,revision="old")],
                    [dict(first,passed_on="2026-11-30")],[first,second],[first,first],[first],
                    [dict(first,passed_on=None)],[dict(first,passed_on=None,revision=rev)]):
        apply("adaptation",changes=updates)
    apply("adaptation","admin",changes=[dict(second,passed_on="2026-12-12")])
    change("""UPDATE hr_adaptations SET passed_on='2027-01-02' WHERE event='a';""")
    apply("adaptation",changes=[dict(first,passed_on=None,revision=rev)])

    tasks=[dict(id="t1",title="Поиск",started="2026-11-01",created="2026-10-28",closed="2026-12-01",status="5",uid=10),
           dict(id="t2",title="Новая",created="2026-12-01",status="2",uid=10),
           dict(id="future",title="Поздняя",created="2026-12-20",status="2",uid=10),
           dict(id="gone",title="Отмена",created="2026-11-01",status="7",uid=10)]
    payload=json.dumps(tasks,ensure_ascii=False)
    automation=json.dumps([
        dict(id="1",title="Задача",created="2026-12-04",creator="10",uid=34,status="5",deadline="2026-12-06",closed="2026-12-06T15:00:00"),
        dict(id="2",title="Другая",created="2026-12-05",creator="10",uid=35,status="2",deadline="2026-12-07"),
        dict(id="3",title="Отмена",created="2026-12-06",creator="10",uid=35,status="7"),
        dict(id="4",title="Позже",created="2026-12-07",creator="10",uid=35,status="2"),
        dict(id="5",title="Раньше",created="2026-11-07",creator="10",uid=35,status="2")],ensure_ascii=False)
    change(f"""INSERT INTO hr_project_feeds VALUES('77','2026-12-27T09:00:00','{payload}');
        INSERT INTO hr_project_feeds VALUES('78','2026-12-27T09:00:00','{automation}');
        INSERT INTO hr_hires VALUES('prior','2026-11-19','Мастер');
        INSERT INTO kpi_decisions VALUES('editor','2026-12','hr_automation','it_task','2',1,'admin','saved');
        INSERT INTO hr_hires VALUES('a','2026-12-01','Мастер'),('b','2026-12-04','Специалист'),
                                   ('excluded','2026-12-04','Исключение');
        INSERT INTO hr_publications VALUES('v1','2026-11-15',NULL,'Мастер','Тест','2026-12-20');
        INSERT INTO kpi_exclusions(emp,month,code,kind,ref,author,updated)
           VALUES('editor','2026-12','hr_vacancy_time','hire','excluded','admin','now');""")
    link=dict(event="a",revision="",level="entry")
    apply("hire-link",**link)
    change("""INSERT INTO hr_trial_report VALUES(1,'checked','done',NULL,'{"months":[{"month":"2026-12","hired":3}]}');""")
    version=hr_projects._version(77,"t2","Новая","2026-12-01",None,False)
    closed=hr_projects._version(77,"t1","Поиск","2026-11-01","2026-12-01",True)
    for bad in (dict(event="a",revision=""),dict(link,level="bad"),dict(link,event="excluded"),dict(link,revision="stale"),
                dict(link,choice="bad"),dict(link,approved_on="2026-12-02"),dict(link,approved_on="20261201"),
                dict(link,task_id=[]),dict(link,task_id="t2",confirm=1),dict(link,task_id="gone"),
                dict(link,task_id="future"),dict(link,task_id="t2",task_version="stale"),
                dict(links=[link,link]),dict(links=[link,dict(link,event="bad")])):
        apply("hire-link",**bad)
    pending=dict(task_id="t2",task_version=version,revision="",dates=["2026-12-03","2026-12-02"])
    for changes in (None,[{}],[dict(pending,revision="old")],[dict(pending,task_version="stale")],
                    [dict(pending,task_id="t1",task_version=closed)],[dict(pending,dates=["2027-01-01"])],
                    [pending,pending],[pending]):
        apply("hire-link",task_approvals=changes)
    take=dict(task_id="t2",revision=rev)
    second_link=dict(link,event="b",task_id="t2",task_version=version,confirm=True,approved_on="2026-12-03")
    apply("hire-link",**second_link,take_approval=dict(take,revision="old"))
    apply("hire-link",links=[dict(link,choice="v1:2026-11-15"),dict(second_link,take_approval=take)])
    apply("hire-link","admin",**dict(link,event="b",revision=rev,choice="external",approved_on=None))
    apply("hire-link","admin",**dict(link,event="b",revision=rev,task_id="review"))
    change("""UPDATE employees SET absences='[{"from":"2026-12-01","to":"2026-12-31","kind":"leave"}]' WHERE login='editor';""")
    apply("hire-link",**link)
    apply("adaptation",changes=[first])
    change("""UPDATE department_section_access SET sections='[]' WHERE department='ОК';""")
    apply("hire-link",**link)


if __name__ == "__main__":
    data = {suite.__name__: execute(suite) for suite in (listing, calendar, trial, edits)}
    data["script_digest"] = hashlib.sha256(personnel.app_script()).hexdigest()
    print(json.dumps(data, ensure_ascii=False))

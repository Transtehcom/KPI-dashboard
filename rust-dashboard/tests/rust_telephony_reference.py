"""Build a test-only API trace using synthetic records, fake bytes, and SQLite RAM."""
from http.client import HTTPMessage
import datetime as dt
import io
import json
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.bind"):
        raise AssertionError("telephony test must stay offline")
    if event == "sqlite3.connect" and args[0] != ":memory:":
        raise AssertionError("telephony test must use an in-memory database")


sys.addaudithook(offline)
from app import call_jobs, call_records, common, employees, server, call_analysis, call_feedback, daily_calls

NOW = dt.datetime.fromisoformat("2026-03-07T10:00:00")


class Clock(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.replace(tzinfo=tz)


class Calendar(dt.date):
    @classmethod
    def today(cls):
        return NOW.date()


def generate(db, root):
    server.dt = types.SimpleNamespace(**vars(dt))
    server.dt.datetime, server.dt.date = Clock, Calendar
    call_records.dt = call_jobs.dt = server.dt
    call_feedback.dt = call_analysis.dt = daily_calls.dt = server.dt
    server.current_month = lambda: "2026-03"
    server.load_rules = lambda: {"positions": {}}
    cfg = dict(
        mode="demo", portal_origin="https://example.invalid", bitrix24={"webhook": "https://example.invalid/"},
        call_records={"dir": str(root), "keep_months": 1, "purge_day": 10, "analysis_workers": 2},
        employees=[
            dict(login="admin", role="manager", name="Администратор"),
            dict(login="lead", name="Руководитель", department="ОП", b24_user_id=15),
            dict(login="staff", name="Сотрудник", department="ОП", b24_user_id=18),
            dict(login="other", name="Другой", department="ОК", b24_user_id=23)
        ])
    app = server.App(config=cfg, con=db)
    db.executescript("""
        UPDATE employees SET listen_dept=1 WHERE login='lead';
        INSERT INTO sessions SELECT 'test-'||login,login,'2999-01-01' FROM employees;
        INSERT INTO call_records(id,emp,dt,direction,duration,crm_entity,crm_activity_id,client_ref,bindings,file) VALUES
          ('record','staff','2026-03-04T10:00:00','in',120,'DEAL:15','077','COMPANY:1','CONTACT:7,DEAL:15','demo.mp3'),
          ('other','lead','2026-03-04T10:00:00','out',60,NULL,NULL,NULL,'DEAL:151',NULL),
          ('hidden','other','2026-03-02T18:00:00','in',60,NULL,'78',NULL,NULL,'missing.mp3'),
          ('act120','staff','2025-11-20T08:00:00','out',15,NULL,NULL,NULL,'DEAL:15',NULL);
        INSERT INTO call_transcripts(id,segments,duration,engine) VALUES
          ('record','[[1.25,4.0,"Раз!  Два? Три…"],[5.5,9,"Цена 3.5."]]',10.25,'test');
        INSERT INTO call_analysis(id,version,call_type,offer,agreement,result,roles,pii,model,secretary)
          VALUES('record',8,'sales',1,0,'{"summary":"[КОМПАНИЯ_1]","detail":[{"text":"[КТО_2]"}]}','МК-А',
                 '{"[КОМПАНИЯ_1]":"Тест","[КТО_2]":"А"}','test',1);
        INSERT INTO call_marks VALUES('record',0,'admin','2026-03-04');
        INSERT INTO call_feedback VALUES
          ('record','staff',3,'notes','["tone"]','2026-03-01',2,NULL,NULL,NULL),
          ('record','admin',5,'other','[]','2026-03-02',1,NULL,NULL,NULL);
        INSERT INTO call_feedback_rechecks(id,record,author,revision,created,status,feedback,review,pii)
          VALUES('r1','record','staff',2,'2026-03-03','completed','{"comment":"notes"}',
                 '{"findings":["[TEXT_1]"],"changed_fields":["tone"]}','{"[TEXT_1]":"corrected"}');
        INSERT INTO call_processing_jobs(id,ids,model,effort,created,run_at,status,total,errors) VALUES
          ('r1','["record"]','test','high','2026-03-01','now','completed',1,NULL),
          ('planned','[]','test','high','2026-03-02','now','queued',1,NULL);
    """)
    employees.apply(db, cfg, app.rules)
    app._call_jobs = call_jobs.JobQueue(db, cfg, recover=False)
    steps = []
    output = dict(sql="\n".join(db.iterdump()), cfg=cfg, now=NOW.isoformat(), steps=steps)

    def get(who, path, byte_range=None, body=None, **query):
        handler = server.Handler.__new__(server.Handler)
        handler.app, handler.path = app, path
        handler.headers = HTTPMessage()
        handler.client_address = ("127.0.0.1", 1)
        handler.headers["Cookie"] = "kpi_session=test-" + who
        if byte_range is not None:
            handler.headers["Range"] = byte_range
        sent = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: sent.update(status=status)
        handler.send_header = lambda key, value: sent.setdefault("headers", {}).update({key: value})
        handler.end_headers = lambda: None
        handler.body = lambda: body
        reply = handler.api_response("POST" if body is not None else "GET", path, query)
        if reply is not None:
            sent.update(status=reply.code, data=reply.data)
        else:
            sent.update(bytes=list(handler.wfile.getvalue()))
        assert sent["status"] < 500
        steps.append(dict(who=who, path=path, query=query, byte_range=byte_range, expected=sent, body=body,
                          ledger=[dict(r) for r in db.execute("SELECT * FROM listen_log ORDER BY id")]))

    for who in ("admin", "lead", "staff", "other"):
        get(who, "/api/calls")
        get(who, "/api/calls", all="1")
        get(who, "/api/calls", deal="15")
        get(who, "/api/calls", feedback="pending")
        get(who, "/api/call-transcript", id="record")
        get(who, "/api/calls-auto")
        get(who, "/api/calls-job")
    for dates in ({"date_from": "20260304"}, {"date_to": "2026-W10-2"}, {"date_from": "2026-02-31"},
                  {"date_from": "2026-03-05", "date_to": "2026-03-01"}):
        get("admin", "/api/calls", **dates)
    for code in ("hidden", "other", "absent", "record"):
        get("staff", "/api/call-transcript", id=code)
        get("staff", "/api/call-audio", id=code)
    for header in (None, "bytes=0-", "bytes=-3", "bytes=3-5", "bytes=10-", "bytes=0-4,6-7", "bytes=-0"):
        get("lead", "/api/call-audio", header, id="record")
    get("admin", "/api/listen-log")
    get("admin", "/api/listen-log", login="staff")
    get("admin", "/api/calls")

    def edit(who, path, **body):
        get(who, "/api/"+path, body=body)

    for who in ("admin","lead","other"):
        edit(who, "call-feedback", id="record", rating=5)
    edit("staff", "call-feedback", id="absent", rating=5)
    edit("staff", "call-feedback", id="act120", rating=5)
    for fields in ({"rating": True}, {"rating": 6}, {"rating": 1.5}, {"rating": 1},
                   {"rating": 4, "comment": 3}, {"rating": 3, "comment": "x"*2001},
                   {"rating": 4, "criteria": ["unknown"]}, {"rating": 5, "criteria": None},
                   {"rating": 3, "comment": "notes", "criteria": ["tone"]},
                   {"rating": 4, "comment": " Обновлено ", "criteria": ["roles","tone","roles"]}):
        edit("staff", "call-feedback", id="record", **fields)
    for who, rev, note in (("staff",3,""),("admin",2,""),("admin",None,""),
                           ("admin",3,None),("admin",3," Принято ")):
        edit(who,"call-feedback-review",id="record",author="staff",revision=rev,note=note)
    edit("staff","call-feedback",id="record",rating=4,comment="Обновлено",criteria=["roles","tone"])
    get("admin","/api/calls",feedback="pending")
    edit("staff","call-feedback",id="record",rating=5,criteria=["summary"])
    edit("admin","call-feedback-review",id="record",author="staff",revision=4)
    edit("staff","call-secretary",id="record",value=1)
    edit("admin","call-secretary",id="none",value=0)
    for value in (2, "1", True, 0, None):
        edit("admin","call-secretary",id="record",value=value)
        get("admin","/api/calls")
    select=dict(enabled=True,revision=0,model="gpt-6.1-sol",effort="high",fast=True,period="yesterday")
    edit("staff","calls-auto",**select)
    for request in ({},{"enabled":True},{"enabled":True,"revision":0},{**select,"model":3},
                    {**select,"model":"bad"},{**select,"model":"gpt-6-luna","effort":"ultra"},
                    {**select,"fast":1},{**select,"period":"other"},select,select,
                    {"enabled":False,"revision":1}):
        edit("admin","calls-auto",**request)
    get("admin","/api/calls-auto")
    get("admin","/api/calls-job")
    return output


if __name__ == "__main__":
    with common.connect(":memory:") as connection:
        print(json.dumps(generate(connection, Path(sys.argv[1])), ensure_ascii=False))

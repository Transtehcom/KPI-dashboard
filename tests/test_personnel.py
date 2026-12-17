"""Shared recruitment statistics, accessed via normal dashboard sessions."""
from contextlib import closing
import io
import json
import sqlite3
import tempfile
import unittest
from http.client import HTTPMessage
from pathlib import Path

from app import employees, section_access
from app.common import connect, db_lock, load_rules
from app.server import App, Handler, FileResponse


class PersonnelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "old.sqlite")
        with closing(sqlite3.connect(self.path)) as old, old:
            old.execute("""CREATE TABLE employees(login TEXT PRIMARY KEY, name TEXT,department TEXT,title TEXT,
                position TEXT,b24_user_id INTEGER,onec_manager TEXT,visible INTEGER,admin INTEGER,absences TEXT,sort INTEGER)""")
            old.execute("INSERT INTO employees(login,name,admin,department) VALUES('boss','Boss',1,'ОП'),('one','One',0,'ОМ'),('two','Two',0,'ОМ')")
        app = self.app = App.__new__(App)
        app.con, app.lock, app.login_fails = connect(self.path), db_lock(), {}
        self.addCleanup(app.con.close)
        app.config = {"mode":"demo", "employees":[]}
        app.rules = load_rules()
        employees.apply(app.con, app.config, app.rules)
        self.sessions = {key: app.new_session(key) for key in ("boss","one","two")}

    def call(self, login, path="/api/personnel", data=None, query=None, expect=200):
        h = Handler.__new__(Handler)
        h.app, h.path, h.client_address = self.app, path, ("127.0.0.1",1)
        h.headers = HTTPMessage()
        if login:
            h.headers["Cookie"] = "kpi_session="+self.sessions[login]
        content = json.dumps(data).encode() if data is not None else b''
        h.headers["Content-Type"]="application/json"
        h.headers["Content-Length"]=str(len(content))
        h.rfile=io.BytesIO(content)
        res = h.api_response("POST" if content else "GET", path, query or {})
        if isinstance(res, FileResponse):
            self.assertEqual(expect,200)
            return res.body
        self.assertEqual(res.code,expect,res.data.get('error'))
        return res.data

    def grant(self, login="one", enabled=True):
        return self.call("boss","/api/staff",dict(action="update",login=login,name=login,
                        department="ОМ", visible=True,view_personnel=enabled))

    def test_permission_is_individual_and_revocable(self):
        self.assertIn("personnel",self.call("boss","/api/bootstrap")["visible_sections"])
        self.assertNotIn("personnel",self.call("one","/api/bootstrap")["visible_sections"])
        self.assertNotIn("personnel", section_access.SECTIONS)
        for route in ("/api/personnel", "/api/personnel/app.js","/api/personnel/version"):
            self.call(None,route,expect=401)
            self.call("one",route,expect=403)
        self.call("one","/api/staff",dict(action="update",login="one",view_personnel=True),expect=403)
        result=self.grant()
        self.assertTrue(next(e for e in result["employees"] if e["login"]=="one")["view_personnel"])
        self.assertIn("personnel",self.call("one","/api/bootstrap")["visible_sections"])
        self.assertIn(b"mount",self.call("one","/api/personnel/app.js"))
        self.call("two",expect=403)
        self.grant(enabled=False)
        self.call("one",expect=403)
        self.call("one",data={"title":"Test"},expect=403)
        self.call("one","/api/personnel/app.js",expect=403)

    def test_shared_snapshots_and_period_order(self):
        row={"id":"13","name":"Начальник отдела","city":"Пермь","views":80,"responses":0,"lost":None}
        self.grant()
        self.assertEqual(self.call("one")["reports"],[])
        new=self.call("one",data=dict(title="Декабрь", rows=[row], summary={"active":4}, revision=0, slot="current"))
        self.assertEqual(self.call("boss")["current"]["rows"][0],{k:v for k,v in row.items() if v is not None})
        self.call("boss",data=dict(title="Ноябрь",rows=[row],revision=0,slot="current"),expect=409)
        past=self.call("boss",data=dict(title="Ноябрь",rows=[dict(row,responses=5)],revision=new['revision'],
                       slot="previous",base_id=new['current']['id']))
        self.assertEqual(past["current"]["title"],"Декабрь")
        self.assertEqual(past["previous"]["title"],"Ноябрь")
        self.assertEqual(self.call("one")["current"]["summary"],{"active":4})
        self.assertEqual(self.call("one")["previous"]["rows"][0]["responses"],5)
        self.assertEqual(len(self.call("one")['reports']),2)
        self.call("two",query={"report":str(past["previous"]["id"])},expect=403)
        self.grant("two")
        self.assertEqual(self.call("two",query={"report":str(past["previous"]["id"])})['rows'][0]['responses'],5)
        self.assertEqual(self.call("one","/api/personnel/version")["revision"],past["revision"])

    def test_reject_raw_uploads_and_bad_counters(self):
        row={"name":"Работник", "id":"a","responses":1}
        base=dict(title="Основной",rows=[row],slot="current",revision=0)
        for invalid in [dict(base,file="Excel"),dict(base,rows=[row,row]),dict(base,rows=[]),
                        dict(base,summary={"email":"candidate@example.invalid"}),dict(base,summary={"politeness":110}),
                        dict(base,rows=[{"name":"Есть только название"}]),dict(base,title=" ")]:
            self.call("boss",data=invalid,expect=400)
        for field,value in [("responses",-1),("views",True),("calls",1.3),("email","mail"),("resume",{}),
                            ("name","https://hh.ru/resume/test"),("city","candidate@example.invalid")]:
            self.call("boss",data=dict(base,rows=[{**row,field:value}]),expect=400)
        self.assertEqual(self.call("boss")["reports"],[])

    def test_create_and_update_permissions_independently_of_department(self):
        login = "recruiter"
        fields = dict(login=login, name="Демо HR", department="ОМ", visible=True)
        self.call("boss", "/api/staff", {**fields, "action":"create", "password":"demo-password",
                                         "view_personnel":True})
        self.sessions[login] = self.app.new_session(login)
        self.call(login)
        self.call("two", expect=403)
        self.call("boss", "/api/staff", {**fields, "action":"update", "view_dept_kpi":True})
        self.call(login)
        self.call("boss", "/api/staff", {**fields, "action":"update", "view_personnel":"false"}, expect=400)
        self.grant(login, False)
        self.assertTrue(self.app.user(login)["view_dept_kpi"])
        self.call(login, expect=403)

    def test_reports_survive_reopening_and_never_contain_attachments(self):
        from app import personnel
        record = {"name":"Работник", "id":"a", "responses":0, "views":10}
        form = dict(title="Декабрь", rows=[record], slot="current", revision=0,
                    summary={"opened":0, "expenses":43.72})
        self.call("boss", data=dict(form, rows=[{**record, "id":"79012345678"}]), expect=400)
        self.call("boss", data=dict(form, rows=[{**record, "name":"www.example.invalid/cv"}]), expect=400)
        self.call("boss", data=dict(form, rows=[{**record, "id":"E1"}, {**record, "id":"e1"}]), expect=400)
        self.call("boss", data=dict(form, base_id=10), expect=400)
        self.call("boss", data=dict(form, summary={"opened":float("nan")}), expect=400)
        result = self.call("boss", data=form)
        self.call("boss", data=dict(form, revision=1, base_id=result["revision"], slot="previous"), expect=400)
        with closing(connect(self.path)) as second:
            self.assertEqual(personnel.listing(second), result)
            raw = second.execute("SELECT payload FROM personnel_reports").fetchone()[0]
            self.assertEqual(json.loads(raw), {"rows":[record], "summary":form["summary"]})

    def test_report_reader_and_local_only_mapping(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("Node required for the browser reader test")
        result = subprocess.run([node, str(Path(__file__).with_name("test_personnel_import.js"))],
                                text=True, capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_denied_upload_does_not_read_request(self):
        for login, status in [(None, 401), ("two", 403)]:
            h = Handler.__new__(Handler)
            h.app, h.path = self.app, "/api/personnel"
            h.headers = HTTPMessage()
            if login:
                h.headers["Cookie"] = "kpi_session="+self.sessions[login]
            h.headers["Content-Type"] = "application/json"
            h.headers["Content-Length"] = "4"
            h.rfile = io.BytesIO(b"null")
            result = h.api_response("POST", h.path, {})
            self.assertEqual(result.code, status)
            self.assertEqual(h.rfile.tell(), 0)

    def test_change_during_upload_prevents_commit(self):
        self.grant()
        h = Handler.__new__(Handler)
        h.app, h.path = self.app, "/api/personnel"
        h.headers = HTTPMessage()
        h.headers["Cookie"] = "kpi_session="+self.sessions["one"]

        def receive():
            self.grant(enabled=False)
            return dict(title="Декабрь", rows=[{"name":"Инженер","views":10}], slot="current", revision=0)

        h.body = receive
        self.assertEqual(h.api_response("POST", h.path, {}).code, 403)
        self.assertEqual(self.call("boss")["reports"], [])

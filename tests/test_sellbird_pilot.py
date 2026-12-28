from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
import json
import sqlite3
import tempfile
import threading
import unittest

from app import common,server,sellbird_pilot as pilot,sellbird_profiles
from app.sellbird_directory import Snapshot


def fixture(path):
    prod=path/"synthetic.sqlite"
    with closing(common.connect(prod)) as db:
        with db:
            db.execute("INSERT INTO department_section_access VALUES('sales','[\"sellbird\"]')")
            for user,uid,admin in [('admin',11,1),('sales',22,0),('denied',33,0)]:
                db.execute("INSERT INTO employees(login,name,department,b24_user_id,admin,visible) VALUES(?,?,?,?,?,1)",
                           (user,user,'other' if uid==33 else 'sales',uid,admin))
                server.set_password(db,user,"sample-test-secret")
    app=pilot.Pilot(prod,path/"pilot.sqlite")
    snap=Snapshot({"11","22"})
    snap.company("5","11",dict(name="Альфа <img>",emails=["test@alpha.example"]))
    snap.company("7","22",dict(name="Бета",emails=["beta@beta.example"]))
    snap.contact("8","11",dict(name="Наталья",phones=["+7 999 111-22-33"],emails=["n@example.org"]),["5","7"])
    snap.contact("9","22",dict(name="Мария",emails=[]),["5"])
    app.directory.publish(snap)
    return app


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.app=fixture(self.path)
        self.addCleanup(self.app.con.close)
        self.pilot=pilot.http_server(self.app,0)
        self.port=self.pilot.server_address[1]
        self.addCleanup(self.pilot.server_close)
        self.addCleanup(self.pilot.shutdown)
        threading.Thread(target=self.pilot.serve_forever,args=(0.02,),daemon=True).start()

    def request(self,path,cookie="",data=None,origin=None):
        headers={"Cookie":cookie}
        if data is not None:
            headers.update({"Origin":origin or f"http://127.0.0.1:{self.port}","Content-Type":"application/json"})
        with closing(HTTPConnection("127.0.0.1",self.port,timeout=4)) as c:
            c.request("POST" if data is not None else "GET",path,json.dumps(data) if data is not None else None,headers)
            res=c.getresponse()
            body=res.read()
            return res.status,res.getheader("Set-Cookie","").split(";")[0],body

    def sign_in(self,user):
        status,cookie,_=self.request("/api/login",data={"login":user,"password":"sample-test-secret"})
        self.assertEqual(status,200)
        return cookie,"/sellbird/"+sellbird_profiles.workspace_key(self.app.con,user)+"/api/"

    def test_strict_scope_for_admin_employee_and_draft_recipients(self):
        a,ka=self.sign_in("admin")
        b,kb=self.sign_in("sales")
        self.assertNotEqual(ka,kb)
        self.assertEqual(self.request(ka+"directory/page",b,{"kind":"companies"})[0],403)
        self.assertEqual(self.request(kb+"directory/page",a,{"kind":"contacts"})[0],403)
        self.assertEqual(self.request(kb+"directory/page",b,{"kind":"companies","uid":11})[0],400)
        for key,cookie,own,other in [(ka,a,"Альфа","Бета"),(kb,b,"Бета","Альфа")]:
            for path,body in [("directory/page",{"kind":"companies"}),("kpi-letters/crm-companies",{})]:
                code,_,data=self.request(key+path,cookie,body)
                self.assertEqual(code,200)
                self.assertIn(own,str(json.loads(data)))
                self.assertNotIn(other,str(json.loads(data)))
        self.assertNotIn("Мария",str(json.loads(self.request(ka+"directory/page",a,{"kind":"companies"})[2])))
        self.assertIn("Мария",str(json.loads(self.request(kb+"directory/page",b,{"kind":"contacts"})[2])))

    def test_no_external_writes_or_transports_and_cookie_separation(self):
        cookie,path=self.sign_in("admin")
        self.assertNotIn("kpi_session=",cookie)
        self.assertEqual(self.request(path+"directory/page","",{"kind":"contacts"})[0],401)
        self.assertEqual(self.request(path+"directory/page",cookie,{"kind":"contacts"},origin="http://localhost:9999")[0],403)
        with patch("app.sellbird_profiles.PersonalPanel.connect") as conn:
            for endpoint in ("personal/dispatch","outbox/abc/approve","outbox/approve-all","start",
                             "kpi-letters/confirm","kpi-letters/compare","discover/run","personal/letterbook"):
                self.assertEqual(self.request(path+endpoint,cookie,{})[0],403,endpoint)
            conn.assert_not_called()
        self.assertNotEqual(self.request("/api/sync",cookie,{})[0],200)

    def test_no_default_access_and_reassignment_revokes_session(self):
        for login,pwd in (("denied","sample-test-secret"),("sales","demo")):
            self.assertNotEqual(self.request("/api/login",data={"login":login,"password":pwd})[0],200)
        cookie,s=self.sign_in("sales")
        with closing(sqlite3.connect(self.path/"synthetic.sqlite")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(sellbird_workspace) FROM employees").fetchone()[0],0)
            db.execute("UPDATE employees SET b24_user_id=777 WHERE login='sales'")
            db.commit()
        self.assertEqual(self.request(s+"directory/page",cookie,{"kind":"contacts"})[0],401)

    def test_pilot_does_not_request_a_production_writer_or_show_a_false_connection_error(self):
        body=(b'<button type="button" class="agentchip not-connected" id="agent-chip">Codex</button>'
              b'<section id="kpi-codex-box" hidden><div>Codex</div></section>')
        mounted=pilot.mount_directory("/",body)
        self.assertIn(b'id="pilot-owner"',mounted)
        self.assertNotIn(b'id="kpi-codex-box"',mounted)
        self.assertNotIn(b'id="agent-chip"',mounted)

"""Live integration contract. Runs without access to WSL, Bitrix, production accounts or mail."""
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
import json
import sqlite3
import tempfile
import threading
import unittest

from app import common,server,sellbird_clients as clients,sellbird_panel,sellbird_profiles
from app.sellbird_directory import Snapshot
from app.sellbird_sources import source


def fixture(path):
    db=common.connect(path/"synthetic.sqlite")
    with db:
        db.execute("INSERT INTO department_section_access VALUES('sales','[\"sellbird\"]')")
        for user,uid,admin in [('admin',11,1),('sales',22,0),('denied',33,0)]:
            db.execute("INSERT INTO employees(login,name,department,b24_user_id,admin,visible,absences,position) VALUES(?,?,?,?,?,1,'[]','')",
                       (user,user,'other' if uid==33 else 'sales',uid,admin))
            server.set_password(db,user,"sample-test-secret")
    app=server.App(config={"mode":"live","employees":[],"sellbird_drafts_only":True,
                           "bitrix24":{"webhook":"https://example.test/"}},con=db)
    app.sellbird_clients=clients.LiveDirectory(app)
    snap=Snapshot({"11","22"})
    snap.company("5","11",dict(name="Альфа <img>",emails=["test@alpha.example"]))
    snap.company("7","22",dict(name="Бета",emails=["beta@beta.example"]))
    snap.contact("8","11",dict(name="Наталья",phones=["+7 999 111-22-33"],emails=["n@example.org"]),["5","7"])
    snap.contact("9","22",dict(name="Мария",emails=[]),["5"])
    app.sellbird_clients.directory.publish(snap)
    return app


def http_server(app):
    class Bound(server.Handler):
        pass
    Bound.app=app
    return server.DashboardHTTPServer(("127.0.0.1",0),Bound)


class LiveTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.app=fixture(self.root)
        self.addCleanup(self.app.con.close)
        self.addCleanup(self.app.sellbird_clients.stop)
        self.http=http_server(self.app)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        threading.Thread(target=self.http.serve_forever,args=(.01,),daemon=True).start()

    def request(self,path,cookie="",data=None):
        headers={"Cookie":cookie,"Host":"kpi.transtehcom.ru","Sec-Fetch-Site":"same-origin"}
        if data is not None:
            headers.update({"Origin":"https://kpi.transtehcom.ru","Content-Type":"application/json"})
        with closing(HTTPConnection("127.0.0.1",self.http.server_port,timeout=6)) as c:
            c.request("POST" if data is not None else "GET",path,json.dumps(data) if data is not None else None,headers)
            res=c.getresponse()
            body=res.read()
            return res.status,res.getheader("Set-Cookie","").split(";")[0],body

    def sign_in(self,user):
        status,token,_=self.request("/api/login",data={"login":user,"password":"sample-test-secret"})
        self.assertEqual(status,200)
        self.assertTrue(token.startswith("kpi_session="))
        return token,"/sellbird/"+sellbird_profiles.workspace_key(self.app.con,user)+"/api/"

    def test_existing_kpi_session_access_scopes_and_sender_off(self):
        a,ka=self.sign_in("admin")
        b,kb=self.sign_in("sales")
        denied,_=self.sign_in("denied")
        self.assertEqual(self.request("/sellbird/",denied)[0],403)
        self.assertEqual(self.request(kb+"directory/page",a,{"kind":"companies"})[0],403)
        self.assertEqual(self.request(ka+"directory/page",b,{"kind":"contacts"})[0],403)
        self.assertEqual(self.request(kb+"directory/page",b,{"kind":"companies","uid":11})[0],400)
        with patch("app.sellbird_profiles.PersonalPanel.connect") as conn:
            for key,token,own,other in [(ka,a,"Альфа","Бета"),(kb,b,"Бета","Альфа")]:
                for endpoint,body in [("directory/page",{"kind":"companies"}),("kpi-letters/crm-companies",{})]:
                    code,_,data=self.request(key+endpoint,token,body)
                    self.assertEqual(code,200)
                    self.assertIn(own,str(json.loads(data)))
                    self.assertNotIn(other,str(json.loads(data)))
                for endpoint in ("personal/dispatch","outbox/abc/approve","outbox/approve-all","start",
                                 "discover/run","personal/letterbook"):
                    self.assertEqual(self.request(key+endpoint,token,{})[0],403)
            conn.assert_not_called()
        self.assertIn("Мария",str(json.loads(self.request(kb+"directory/page",b,{"kind":"contacts"})[2])))
        self.assertNotIn("Мария",str(json.loads(self.request(ka+"directory/page",a,{"kind":"companies"})[2])))

    def test_search_new_companies_filters_off_topic_and_keeps_owner(self):
        token,path=self.sign_in("sales")
        admin,other=self.sign_in("admin")
        finder=self.app.sellbird_clients.search
        finder.peers=lambda:set()
        def fake(action,data):
            if action=="search":
                return {"status":"ok","hits":[{"web":["kartaslov.ru"]},{"web":["a.test"]},{"web":["b.test"]}]}
            self.assertEqual(data["hosts"],["a.test","b.test"])
            return [{"web":["a.test"],"name":"Завод","industry_match":True,"city_match":True,
                     "emails":["info@a.test"]},{"web":["b.test"],"city_match":True,"industry_match":False}]
        finder.provider=fake
        status,_,raw=self.request(path+"directory/find",token,{"phrase":"Металл","city":"Екатеринбург"})
        self.assertEqual(status,200)
        result=json.loads(raw)
        self.assertEqual((result["added"],result["unrelated"]),(1,1))
        page=json.loads(self.request(path+"directory/page",token,{"kind":"new"})[2])
        self.assertEqual(page["total"],1)
        self.assertEqual(page["items"][0]["web"],["a.test"])
        self.assertEqual(json.loads(self.request(other+"directory/page",admin,{"kind":"new"})[2])["total"],0)
        self.assertEqual(self.request(path+"personal/dispatch",token,{})[0],403)

    def test_zero_added_report_is_visible_only_in_own_search_and_survives_reload(self):
        token,path=self.sign_in("sales")
        boss,boss_path=self.sign_in("admin")
        finder=self.app.sellbird_clients.search
        finder.peers=lambda:set()
        finder.codex=lambda sector,city:{"status":"ok","sites":[
            {"url":"https://alpha.example/private?info=secret","name":"Первая"},
            {"url":"https://another.test","name":"Вторая"}]}
        def inspect(action,data):
            self.assertEqual((action,data["hosts"]),("inspect",["another.test"]))
            return [dict(web=["another.test"],name="Вторая",industry_match=True,city_match=False,
                         emails=["redacted@another.test"],phones=["+79990001000"])]
        finder.provider=inspect
        args={"city":"Пермь","phrase":"Силикатные панели","engine":"codex"}
        code,_,body=self.request(path+"directory/find",token,args)
        self.assertEqual(code,200)
        result=json.loads(body)
        self.assertEqual((result["checked"],result["added"],result["duplicates"],result["unrelated"]),(2,0,1,1))
        self.assertEqual(result["details"],[
            {"name":"Первая","host":"alpha.example","status":"known"},
            {"name":"Вторая","host":"another.test","status":"city"}])
        for value in ("secret","redacted","79990001000","Альфа","test@alpha.example"):
            self.assertNotIn(value,str(result))
        page=json.loads(self.request(path+"directory/page",token,{"kind":"new"})[2])
        self.assertEqual(page["total"],0)
        self.assertEqual(page["last_search"]["details"],result["details"])
        self.assertFalse(json.loads(self.request(boss_path+"directory/page",boss,{"kind":"new"})[2]).get("last_search"))
        self.assertNotIn("last_search",json.loads(self.request(path+"kpi-letters/crm-new",token,{})[2]))
        self.assertNotIn("last_search",json.loads(self.request(path+"directory/page",token,{"kind":"contacts"})[2]))
        self.assertEqual(self.request(path+"directory/page",boss,{"kind":"new"})[0],403)
        self.app.sellbird_clients.directory.failed()
        self.assertNotIn("last_search",json.loads(self.request(path+"directory/page",token,{"kind":"new"})[2]))

    def test_codex_search_is_explicit_scoped_and_requests_cannot_change_worker_settings(self):
        token,path=self.sign_in("sales")
        denied,_=self.sign_in("denied")
        finder=self.app.sellbird_clients.search
        finder.peers=lambda:set()
        calls=[]
        finder.codex=lambda sector,city:calls.append((sector,city)) or {"status":"ok","sites":[{"name":"Сладости","url":"https://cakes.test"}]}
        finder.provider=lambda action,data:[dict(name="Сладости",web=["cakes.test"],industry_match=True,city_match=True)]
        args={"city":"Пермь","phrase":"Кондитерские изделия","engine":"codex"}
        self.assertEqual(self.request(path+"directory/find",denied,args)[0],403)
        self.assertEqual(self.request(path+"directory/find",token,dict(args,model="unknown"))[0],400)
        self.assertEqual(self.request(path+"directory/find",token,dict(args,engine="other"))[0],400)
        self.assertEqual(calls,[])
        code,_,data=self.request(path+"directory/find",token,args)
        self.assertEqual(code,200)
        self.assertEqual(json.loads(data)["engine"],"codex")
        self.assertEqual(calls,[("Кондитерские изделия","Пермь")])

    def test_live_preserves_codex_and_exchange_and_existing_key(self):
        body=(b'<button id="agent-chip">Codex</button><section id="kpi-codex-box" hidden></section>'
              b'<button type="button" data-source="manual"></button>')
        live=clients.mount_directory("/",body,pilot=False)
        self.assertIn(b'id="agent-chip"',live)
        self.assertIn(b'id="kpi-codex-box"',live)
        self.assertIn(b'crm-contacts',live)
        token,path=self.sign_in("admin")
        self.assertEqual(self.request("/sellbird/",token)[0],303)
        code,_,raw=self.request(path+"kpi-letters/library",token,{})
        self.assertEqual(code,200)
        self.assertTrue(json.loads(raw)["crm"])
        self.assertEqual(self.sign_in("admin")[1],path)

    def test_revocation_or_id_collision_blocks_private_data(self):
        token,path=self.sign_in("sales")
        with self.app.lock:
            self.app.config["employees"].append(dict(login="copy",b24_user_id=22))
        self.assertEqual(self.request(path+"directory/page",token,{"kind":"companies"})[0],403)
        with self.app.lock,self.app.con:
            self.app.config["employees"].pop()
            self.app.con.execute("UPDATE department_section_access SET sections='[]'")
        self.assertEqual(self.request(path+"directory/page",token,{"kind":"companies"})[0],403)

    def test_directory_failure_never_falls_back_to_unrestricted_contact_list(self):
        token,path=self.sign_in("sales")
        self.app.sellbird_clients.directory.failed()
        with patch('app.sellbird_bitrix.for_employee') as legacy:
            self.assertEqual(self.request(path+"kpi-letters/crm-companies",token,{})[0],409)
            page=json.loads(self.request(path+"directory/page",token,{"kind":"contacts"})[2])
            self.assertEqual(page["items"],[])
            self.assertFalse(page["ready"])
            legacy.assert_not_called()

    def test_only_sellbird_uses_the_direct_office_connection(self):
        stored={}
        def capture(b24,onec,*args):
            stored.update(bitrix=b24,onec=onec)
            return Snapshot({"11"})
        cfg={"bitrix24":{"webhook":"https://crm.transtehcom.ru/rest/test/"},
             "onec":{"base_url":"http://192.168.10.20/UT/"}}
        with patch("app.sellbird_sources.build",side_effect=capture),patch("urllib.request.install_opener") as install:
            source(cfg,{"11"})
            install.assert_not_called()
        self.assertIsNotNone(stored['bitrix'].opener)
        self.assertIs(stored['bitrix'].opener,stored['onec'].opener)
        with patch.object(stored['bitrix'].opener,"open") as direct,patch("urllib.request.urlopen") as normal:
            direct.return_value.__enter__.return_value.read.return_value=b'{"result":[],"value":[]}'
            stored['bitrix'].call("crm.contact.list",{})
            stored['onec'].odata_snapshot("Catalog_Партнеры",{},1024)
            normal.assert_not_called()
            self.assertEqual(direct.call_count,2)

    def test_hourly_start_and_stop_do_not_run_a_dashboard_refresh_or_delivery(self):
        self.app.sellbird_clients.stop()
        published=threading.Event()
        with patch("app.sellbird_clients.source",return_value=Snapshot({"11","22"})) as src:
            service=clients.install(self.app)
            self.assertIs(self.app.sellbird_clients,service)
            try:
                for _ in range(50):
                    if service.sync.next_at:
                        break
                    published.wait(.02)
                self.assertTrue(service.directory._active())
                self.assertEqual(src.call_count,1)
                self.assertEqual(src.call_args.args[1],{"11","22","33"})
            finally:
                service.stop()
            self.assertFalse(service.thread.is_alive())
        self.assertIsNone(clients.install(type("Fake",(),{"config":{"mode":"demo"}})()))

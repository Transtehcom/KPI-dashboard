"""Black-box checks with synthetic credentials; no live app or real customer account."""
from pathlib import Path
import tempfile,unittest,sys,sqlite3,json,http.client,socket,os,subprocess,threading,urllib.parse,time,gzip
from contextlib import closing
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT.parent)]
from app import common,server
import snapshot


def binary():
    folder=os.environ.get("TTK_PROFILE","debug")
    return ROOT/"target"/folder/("ttk-dashboard.exe" if os.name=="nt" else "ttk-dashboard")


def send(port,path,data=None,cookie="",headers=None,method=None):
    raw=None if data is None else (json.dumps(data,ensure_ascii=False).encode() if not isinstance(data,bytes) else data)
    with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=100)) as client:
        extra={"Accept-Encoding":"gzip","Cookie":cookie,**(headers or {})}
        if raw is not None:
            extra.setdefault("Content-Type","application/json")
            extra.setdefault("Origin","http://127.0.0.1:"+str(port))
        client.request(method or ("GET" if raw is None else "POST"),path,raw,extra)
        r=client.getresponse();body=r.read()
        if r.getheader("Content-Encoding")=="gzip":
            body=gzip.decompress(body)
        return r.status,dict((k.lower(),v) for k,v in r.getheaders()),body


def launch(data,port=0,mode=None):
    exe=binary()
    assert exe.is_file(),f"Build {exe.name} first"
    proc=subprocess.Popen([str(exe),"--data",str(data),"--port",str(port),"--python",sys.executable,
                          *(mode or [])],cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    line=proc.stdout.readline().decode().strip()
    if not line.startswith('READY http://127.0.0.1:'):
        proc.terminate()
        _,reason=proc.communicate(timeout=10)
        raise RuntimeError("Server startup failed "+line[:80]+" "+reason[:180].decode(errors="ignore"))
    return proc,int(line.rsplit(":",1)[1])


def shutdown(proc):
    proc.terminate()
    proc.wait(timeout=12)
    proc.stdout.close();proc.stderr.close()


def cleanup(tmp):
    # Windows releases the last compatibility process's open SQLite handle after EOF.
    for attempt in range(50):
        try:return tmp.cleanup()
        except PermissionError:
            if attempt==49:raise
            time.sleep(.1)


class LocalServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(cleanup,tmp)
        src=Path(tmp.name)
        cls.root=src/"preview"
        (src/"config.json").write_text(json.dumps({"mode":"live","database_path":"input.sqlite"}))
        cls.original=common.connect(str(src/"input.sqlite"))
        cls.addClassCleanup(cls.original.close)
        with cls.original as db:
            for login,admin in [('boss',1),('peer',0)]:
                db.execute("INSERT INTO employees(login,name,position,admin,visible,sort,absences) VALUES (?,?,'pm',?,1,1,'[]')",
                           (login,login,admin))
                server.set_password(db,login,"test-only")
        snapshot.make(src,cls.root)
        cls.proc,cls.port=launch(cls.root)
        cls.addClassCleanup(shutdown,cls.proc)

    def invoke(self,path,data=None,cookie="",expected=200,**opts):
        code,h,b=send(self.port,path,data,cookie,**opts)
        self.assertEqual(code,expected,(path,b[:130]))
        return h,json.loads(b) if b and h.get("content-type","").startswith("application/json") else b

    def sign_in(self,login):
        h,body=self.invoke("/api/login",{"login":login,"password":"test-only"})
        self.assertEqual(body,{"ok":True})
        self.assertIn("HttpOnly",h["set-cookie"])
        return h["set-cookie"].split(";",1)[0]

    def test_ui_bytes_cache_and_restricted_paths(self):
        for path in ["/","/index.html","/assets/oswald-cyrillic-600-normal.woff2","/assets/marketing.js?v=9"]:
            h,buf=self.invoke(path)
            file=ROOT.parent/"web"/("index.html" if path=="/" else path[1:].split("?")[0])
            self.assertEqual(buf,server._read_public_file(str(file),None)[0])
            self.assertEqual(h["x-ttk-engine"],"rust")
            self.invoke(path,expected=304,headers={"If-None-Match":h["etag"]})
        for url in ("/preview.html","/data/dashboard.sqlite","/assets/../config.json","/config.json","/routecheck/"):
            self.invoke(url,expected=404)

    def test_role_separation_cache_and_invalidation(self):
        self.invoke("/api/overview",expected=401)
        self.invoke("/api/login",{"login":"boss","password":"wrong"},expected=401)
        admin=self.sign_in("boss")
        user=self.sign_in("peer")
        team="/api/overview?month=2026-12"
        h,data=self.invoke(team,cookie=admin)
        self.assertEqual(data["month"],"2026-12")
        self.assertEqual(self.invoke(team,cookie=admin)[0]["x-ttk-cache"],"hit")
        self.invoke(team,cookie=user,expected=403)
        self.invoke("/api/employee?login=boss",cookie=user,expected=403)
        self.invoke("/api/plan",{"emp":"peer","month":"2026-12","value":100},user,expected=403)
        self.invoke("/api/plan",{"emp":"peer","month":"2026-12","value":100},admin)
        self.assertEqual(self.invoke(team,cookie=admin)[0]["x-ttk-cache"],"miss")
        self.invoke("/api/logout",{},admin)
        self.invoke(team,cookie=admin,expected=401)
        self.assertEqual(self.original.execute("SELECT COUNT(*) FROM plans").fetchone()[0],0)

    def test_does_not_require_python_for_dashboard_requests(self):
        # Even compatibility-enabled builds must serve normal KPI pages without a worker.
        proc,port=launch(self.root,mode=["--python",str(self.root/"missing-python")])
        self.addCleanup(shutdown,proc)
        code,headers,_=send(port,"/api/login",{"login":"boss","password":"test-only"})
        self.assertEqual(code,200)
        cookie=headers["set-cookie"].split(";",1)[0]
        for path in ("/api/bootstrap","/api/staff","/api/overview?month=2026-12","/api/employee?login=peer&month=2026-12"):
            code,headers,_=send(port,path,cookie=cookie)
            self.assertEqual((code,headers["x-ttk-engine"]),(200,"rust"),path)

    def test_personnel_bundle_is_reused_only_after_authorization(self):
        path="/api/personnel/app.js"
        manager=self.sign_in("boss")
        user=self.sign_in("peer")
        self.invoke(path,expected=401)
        for _ in range(2):
            headers,body=self.invoke(path,cookie=manager)
            self.assertEqual(body,server.personnel.app_script())
            self.assertEqual(headers["x-ttk-cache"],"static")
            self.assertEqual(headers["cache-control"],"no-store")
            self.assertEqual(headers["cross-origin-resource-policy"],"same-origin")
            self.invoke(path,cookie=user,expected=403)
        self.invoke("/api/logout",{},manager)
        self.invoke(path,cookie=manager,expected=401)

    def test_journal_is_private_read_only_and_bounded(self):
        admin=self.sign_in("boss")
        user=self.sign_in("peer")
        path="/api/sync?journal=1"
        self.invoke(path,expected=401)
        self.invoke(path,cookie=user,expected=403)
        with closing(sqlite3.connect(self.root/"dashboard.sqlite")) as db,db:
            db.executemany("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",[
                (str(n),str(n+1),"ok" if n==21 else "error",
                 "Ошибка https://example.test/rest/12/private-link key token=private-key") for n in range(22)])
        headers,body=self.invoke(path,cookie=admin)
        self.assertEqual(headers["x-ttk-engine"],"rust")
        self.assertEqual(len(body["history"]),20)
        self.assertEqual(body["current_log"],"")
        self.assertEqual(body["history"][0]["started"],"21")
        self.assertEqual(body["history"][0],body["last_sync"])
        self.assertNotIn("private-",str(body))
        for actor in (admin,user):
            data=self.invoke("/api/sync",cookie=actor)[1]
            self.assertNotIn("history",data)
            self.assertNotIn("private-",str(data))
        self.invoke("/api/sync",{},admin,expected=409)

    def test_native_reports_and_exports(self):
        admin=self.sign_in("boss")
        user=self.sign_in("peer")
        for path,code in (("/api/overview?month=2026-12",200),
                          ("/api/employee-trend?login=peer&year=2026",200),
                          ("/api/employee-trend?login=peer&year=abc",400),
                          ("/api/employee?login=missing",404),
                          ("/api/funnel?kind=tenders",400),
                          ("/api/supplier-directory.xlsx",409),
                          ("/api/carriers.xlsx?search=xyz",200)):
            with self.subTest(path=path):
                h,body=self.invoke(path,cookie=admin,expected=code)
                self.assertEqual(h["x-ttk-engine"],"rust")
                if path.startswith("/api/carriers"):
                    self.assertTrue(body.startswith(b"PK"))
                    self.assertIn("carriers.xlsx",h["content-disposition"])
        for path in ("/api/supplier-directory.xlsx","/api/carriers.xlsx"):
            self.invoke(path,expected=401)
            self.invoke(path,cookie=user,expected=403)
        self.invoke("/api/employee-trend?login=boss&year=2026",cookie=user,expected=403)

    def test_panel_redirects_and_isolated_compatibility(self):
        for path in ("/sellbird","/sellbird/?v=1","/sellbird/"+"0"*32+"/"):
            h,_=self.invoke(path,expected=303)
            self.assertEqual(h["location"],"/#sellbird")
        a=self.sign_in("boss")
        self.invoke("/api/money",{"action":"refresh"},a,expected=409)
        first,_=self.invoke("/sellbird?test=1",cookie=a,expected=303)
        second,_=self.invoke("/sellbird/",cookie=a,expected=303)
        self.assertRegex(first["location"],r"^/sellbird/[a-f0-9]{32}/$")
        self.assertEqual(first["location"],second["location"])

    def test_sellbird_requires_browser_origin(self):
        for method in ("POST","DELETE"):
            status,_,_=send(self.port,"/sellbird/",method=method)
            self.assertEqual(status,403)
            status,_,_=send(self.port,"/sellbird/",method=method,headers={"Origin":f"http://127.0.0.1:{self.port}"})
            self.assertEqual(status,401)

    def test_native_entry_and_offline_guard(self):
        a=self.sign_in("boss")
        h,boot=self.invoke("/api/bootstrap",cookie=a)
        self.assertEqual(boot["me"]["role"],"manager")
        self.assertEqual(h["x-ttk-engine"],"rust")
        self.assertEqual(self.invoke("/api/presence",{},a)[0]["x-ttk-engine"],"rust")
        self.invoke("/api/plan",{},a,expected=403,headers={"Origin":"http://example.test"})
        self.invoke("/api/sync",{},a,expected=409)
        self.invoke("/api/login",b"[]",expected=400)
        self.invoke("/api/login",b"{}",headers={"Content-Type":"text/plain"},expected=415)
        self.invoke("/api/gpt-send",{"text":"local"},a,expected=409)
        self.invoke("/api/calls-process",{},a,expected=409)

if __name__=="__main__":
    unittest.main()

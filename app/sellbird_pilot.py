"""Loopback-only Sellbird pilot. Never start the production dashboard's schedulers here."""
import argparse
import json
import re
import secrets
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing,contextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

from . import common,section_access,sellbird_panel,sellbird_profiles,server
from .sellbird_directory import Directory, NotReady
from .sellbird_search import Prospecting
from .sellbird_sources import Hourly,source


HERE=Path(__file__).resolve().parent
PORT=18157
COOKIE="ttk_sellbird_pilot"
ASSETS={"sellbird-letters.css","sellbird-letters.js","sellbird-mark.svg"}


class Pilot:
    # Private, local accounts, reusing only the KPI password verifier and section permissions.
    login_blocked=server.App.login_blocked
    login_failed=server.App.login_failed

    def __init__(self,accounts_file,local_file):
        self.accounts=Path(accounts_file).resolve(strict=True)
        if self.accounts==Path(local_file).resolve() or (Path(local_file).exists() and self.accounts.samefile(local_file)):
            raise ValueError("Для теста требуется отдельная база.")
        self.config={"mode":"demo","sellbird_drafts_only":True,"sellbird_external_mail":False}
        self.con=common.connect(local_file)
        self.lock=threading.RLock()
        self.directory=Directory(self.con,lock=self.lock)
        self.search=Prospecting(self.directory)
        self.sessions={}
        self.login_fails={}
        self.sync=None

    @contextmanager
    def roster(self):
        # A dashboard refresh briefly locks the file. Wait without opening write access.
        with closing(sqlite3.connect(self.accounts.as_uri()+"?mode=ro",uri=True,timeout=24)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db

    def user_ids(self):
        with self.roster() as db:
            return {str(r[0]) for r in db.execute("""SELECT b24_user_id FROM employees WHERE b24_user_id>0
                GROUP BY b24_user_id HAVING COUNT(*)=1""")}

    def _identity(self,db,login):
        row=db.execute("""SELECT e.login,e.name,e.admin,e.department,e.b24_user_id FROM employees e
            JOIN users u ON e.login=u.login WHERE e.login=? AND e.b24_user_id>0 AND
            (SELECT COUNT(*) FROM employees x WHERE x.b24_user_id=e.b24_user_id)=1""",(login,)).fetchone()
        if row is None:
            return None
        if not row["admin"] and "sellbird" not in section_access.visible(db,row["department"]):
            return None
        return dict(login=row["login"],name=row["name"],department=row["department"],
                    b24_user_id=row["b24_user_id"],role="manager" if row["admin"] else "employee")

    def login(self,login,password):
        login=login.strip().lower()
        with self.lock:
            if self.login_blocked(login):
                return None
            with self.roster() as db:
                me=self._identity(db,login)
                if (not me or not password or password=="demo" or
                        not server.App.check_password(SimpleNamespace(con=db,user=lambda _:me),login,password)):
                    self.login_failed(login)
                    return None
            self.login_fails.pop(login,None)
            # Workspace identifiers are generated in this pilot only. Never copy a live key.
            with self.con:
                self.con.execute("""INSERT INTO employees(login,name,department,b24_user_id,admin) VALUES(?,?,?,?,?)
                    ON CONFLICT(login) DO UPDATE SET
                    sellbird_workspace=CASE WHEN employees.b24_user_id=excluded.b24_user_id
                        THEN employees.sellbird_workspace END,
                    name=excluded.name,department=excluded.department,b24_user_id=excluded.b24_user_id,admin=excluded.admin""",
                    (login,me["name"],me["department"],me["b24_user_id"],int(me["role"]=="manager")))
                self.con.execute("INSERT OR REPLACE INTO department_section_access(department,sections) VALUES(?,?)",
                                 (section_access.department_key(me["department"]),'["sellbird"]'))
            sellbird_profiles.workspace_key(self.con,login)
            now=time.monotonic()
            self.sessions={k:v for k,v in self.sessions.items() if v[0]>now}
            token=secrets.token_urlsafe(32)
            self.sessions[token]=(now+8*3600,me)
            return token

    def session_user(self,token):
        with self.lock:
            session=self.sessions.get(token)
            if not session:
                return None
            expiry,bound=session
            with self.roster() as db:
                me=self._identity(db,bound["login"])
            if expiry<=time.monotonic() or me!=bound:
                self.sessions.pop(token,None)
                return None
            return me

    def signed(self,token,me,key):
        with self.lock:
            return self.session_user(token)==me and sellbird_profiles.workspace_key(self.con,me["login"])==key

    def directory_api(self,handler,key,me,route,url):
        def authorized():
            return self.signed(handler.token(),me,key)
        if (handler.command!="POST" or url.query or url.params or url.fragment or
                len(handler.headers.get_all("Content-Length",[]))!=1):
            return handler.send_json({"error":"Неверный формат запроса."},400)
        try:
            if int(handler.headers["Content-Length"])>4096:
                raise ValueError
            body=handler.body()
            if not isinstance(body,dict) or not authorized():
                raise PermissionError
            uid=str(me["b24_user_id"])
            if route=="/api/directory/find":
                if set(body)!={"phrase","city"} or not all(isinstance(v,str) for v in body.values()):
                    raise ValueError
                result=self.search.find(uid,body["phrase"],body["city"],authorized)
            else:
                letters=route.startswith("/api/kpi-letters/")
                if set(body)-({"query","offset"} if letters else {"query","offset","kind"}):
                    raise ValueError
                query,offset=body.get("query",""),body.get("offset",0)
                if not isinstance(query,str) or len(query)>100:
                    raise ValueError
                kind=route.split("crm-")[-1] if letters else body.get("kind")
                result=self.directory.page(uid,kind,query,offset,limit=50 if letters else 25)
                if letters:
                    if not result["ready"]:
                        raise NotReady("Справочники обновляются. Повторите позже.")
                    result={"items":[recipient(item,kind) for item in result["items"]],"total":result["total"]}
                elif self.sync:
                    result["next"]=int(self.sync.next_at)
                    result["updating"]=self.sync.busy.locked()
            if not authorized():
                raise PermissionError
            return handler.send_json(result)
        except PermissionError:
            return handler.send_json({"error":"Войдите заново.","code":"kpi_session_changed"},403)
        except NotReady as e:
            return handler.send_json({"error":str(e)},409)
        except (ValueError,TypeError,server.BadRequest):
            return handler.send_json({"error":"Проверьте запрос. Для автопоиска нужны отрасль и город без контактных данных."},400)
        except Exception:
            return handler.send_json({"error":"Поиск временно недоступен. Повторите позже."},502)


def recipient(row,kind):
    """Preserve contact ownership even for the separate bulk draft picker."""
    firm=kind=="companies"
    emails=[]
    for person in ([row,*row["contacts"]] if firm else [row]):
        for address in person.get("emails",[]):
            entry={field:person.get(field,"") for field in ("first","last","middle","position")}
            entry["email"]=address
            if firm:
                entry["companyId"]=row["id"]
            if kind=="contacts" or person is not row:
                entry["contactId"]=person["id"]
            emails.append(entry)
    return dict(id=row["id"],company=row["name"] if kind!="contacts" else
                ", ".join(x["name"] for x in row.get("companies",[])) or row["name"],
                industry=row.get("industry",""),contacts=emails)


def mount_directory(path,data):
    if path=="/":
        # This isolated worker does not use the company's production writing account.
        data=re.sub(rb'<button [^>]*id="agent-chip"[^>]*>.*?</button>',
                    b'<span id="pilot-owner" translate="no"></span>',data,count=1,flags=re.S)
        data=re.sub(rb'<section id="kpi-codex-box"[^>]*>.*?</section>',b'',data,count=1,flags=re.S)
        return data.replace(b'<button type="button" data-source="manual"',
            ('<button type="button" data-source="crm-contacts" aria-pressed="false">Мои контакты Б24</button>'
             '<button type="button" data-source="crm-new" aria-pressed="false">Новые клиенты</button>'
             '<button type="button" data-source="manual"').encode(),1)
    if path=="/static/app.js":
        return (data.replace(b"return raw || 'outbox';",b"return raw || 'companies';",1)
                .replace(b"function loadCurrentTab() {",b"function loadCurrentTab() { if (directoryView(currentTab)) return;",1)
                .replace(b"if (document.hidden || _locked) return;\n  switch (currentTab)",
                         b"if (document.hidden || _locked || directoryRefresh(currentTab)) return;\n  switch (currentTab)",1)
                .replace(b"discover:      {place: 'outbound', pill: 'Find businesses'},",b"",1)
                .replace(b"prospects:     {place: 'people', pill: 'People'},",b"",1)
                .replace(b"companies:     {place: 'people', pill: 'Companies'},",
                         ("companies: {place:'people',pill:'Мои компании'},"
                          "prospects: {place:'people',pill:'Мои контакты'},"
                          "discover: {place:'people',pill:'Новые клиенты'},").encode(),1)
                .replace(b"people: 'prospects'",b"people: 'companies'",1))
    if path=="/static/auth.js":
        return data+b"\n"+(HERE/"sellbird_directory.js").read_bytes()
    if path=="/static/app.css":
        return data+b"\n"+(HERE/"sellbird_directory.css").read_bytes()
    return data


class PilotHandler(server.Handler):
    def token(self):
        cookies=SimpleCookie(self.headers.get("Cookie",""))
        return cookies[COOKIE].value if COOKIE in cookies else None

    def redirect(self,path):
        self.send_dashboard_response(303)
        self.send_header("Location",path)
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length","0")
        self.end_headers()

    def route(self):
        host=f"127.0.0.1:{self.server.server_port}"
        origin=self.headers.get_all("Origin",[])
        if (self.client_address[0]!="127.0.0.1" or self.headers.get_all("Host")!=[host] or
            (origin and origin!=["http://"+host]) or (self.command=="POST" and not origin) or
            self.headers.get("Sec-Fetch-Site","none") not in ("same-origin","none")):
            return self.send_json({"error":"Откройте локальный адрес стенда."},403)
        if self.command not in ("GET","POST"):
            return self.send_json({"error":"Доступ закрыт."},403)
        url=urlparse(self.path)
        if url.scheme or url.netloc or url.params or url.fragment:
            return self.send_json({"error":"Проверьте адрес."},400)
        path=url.path
        if self.command=="POST" and path in ("/api/login","/api/logout"):
            try:
                if int(self.headers.get("Content-Length","0"))>4096:
                    raise ValueError
                data=self.body()
                if not isinstance(data,dict):
                    raise ValueError
                if path=="/api/logout":
                    with self.app.lock:
                        self.app.sessions.pop(self.token(),None)
                    return self.send_json({"ok":True},cookie=COOKIE+"=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0")
                if not all(isinstance(data.get(k),str) for k in ("login","password")):
                    raise ValueError
                tok=self.app.login(data["login"],data["password"])
                if not tok:
                    return self.send_json({"error":"Проверьте логин, пароль и право доступа к Sellbird."},401)
                with self.app.lock:
                    self.app.sessions.pop(self.token(),None)
                return self.send_json({"ok":True},cookie=f"{COOKIE}={tok}; HttpOnly; SameSite=Strict; Path=/")
            except (server.BadRequest,ValueError,TypeError):
                return self.send_json({"error":"Проверьте поля."},400)
        if self.command=="GET":
            if path=="/":
                if self.app.session_user(self.token()):
                    return self.redirect("/sellbird/")
                html=(HERE/"sellbird_pilot_login.html").read_bytes()
                self.send_dashboard_response(200)
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Type","text/html; charset=utf-8")
                self.send_header("X-Frame-Options","DENY")
                self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
                self.send_header("Content-Length",str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return
            if path=="/health":
                service=self.app.sync
                return self.send_json(dict(ready=self.app.directory._active(),draftsOnly=True,
                    updated=self.app.directory.stamp,updating=bool(service and service.busy.locked()),
                    next=int(service.next_at) if service else None,stage=service.stage if service else "",
                    error=service.error if service else ""))
            if path=="/login.js":
                return self.send_file(str(HERE/"sellbird_pilot_login.js"),"text/javascript; charset=utf-8")
            name=path.removeprefix("/assets/")
            if path.startswith("/assets/") and name in ASSETS:
                return self.send_file(str(HERE.parent/"web"/"assets"/name),server.ASSET_TYPES[Path(name).suffix])
        if path=="/sellbird" or path.startswith("/sellbird/"):
            return sellbird_panel.serve(self,url)
        return self.send_json({"error":"Этот раздел недоступен на стенде."},404)

    def serve_pilot(self):
        try:
            self.route()
        except ConnectionError:
            return
        except (OSError,ValueError,sqlite3.Error,RuntimeError,KeyError):
            try:
                self.send_json({"error":"Не удалось открыть тестовый кабинет."},503)
            except ConnectionError:
                return

    do_GET=do_POST=do_DELETE=serve_pilot


def http_server(app,port=PORT):
    class BoundHandler(PilotHandler):
        pass
    BoundHandler.app=app
    return server.DashboardHTTPServer(("127.0.0.1",port),BoundHandler)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--dashboard",type=Path,required=True,help="Корень рабочего KPI, только чтение")
    parser.add_argument("--data",type=Path,required=True,help="Отдельный каталог стенда")
    parser.add_argument("--port",type=int,default=PORT)
    args=parser.parse_args()
    settings=(args.dashboard/"config.json").resolve(strict=True)
    live=json.loads(settings.read_text(encoding="utf-8-sig"))
    accounts=(settings.parent/live["database_path"]).resolve(strict=True)
    data=args.data.resolve()
    if data.is_relative_to(settings.parent) or data.is_relative_to(accounts.parent):
        raise SystemExit("Храните данные стенда отдельно от рабочей копии.")
    data.mkdir(parents=True,exist_ok=True)
    app=Pilot(accounts,data/"sellbird-pilot.sqlite")
    # Only this pilot process uses a direct connection to the two configured office sources.
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()))
    def load():
        def progress(stage):
            app.sync.stage=stage
        return source(json.loads(settings.read_text(encoding="utf-8-sig")),app.user_ids(),progress)
    app.sync=Hourly(app.directory,load)
    with http_server(app,args.port) as httpd:
        updater=threading.Thread(target=app.sync.run,name="sellbird-directory",daemon=True)
        updater.start()
        try:
            httpd.serve_forever()
        finally:
            app.sync.stop.set()
            updater.join(timeout=5)


if __name__=="__main__":
    main()

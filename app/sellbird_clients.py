"""Sellbird customer lists for the existing dashboard session and the isolated pilot."""
import logging
import re
import sqlite3
import threading
from collections import Counter
from pathlib import Path

from . import section_access, sellbird_profiles
from .sellbird_directory import Directory, NotReady
from .sellbird_search import Prospecting, codex_search
from .sellbird_sources import Hourly, source

HERE=Path(__file__).resolve().parent


class ClientRoutes:
    def directory_api(self,handler,key,me,route,url):
        from .server import BadRequest
        # A session change invalidates a long search even when the same person signs in again.
        actor=dict(me)
        def authorized():
            return self.signed(handler.token(),actor,key)
        if (handler.command!="POST" or url.query or url.params or url.fragment or
                len(handler.headers.get_all("Content-Length",[]))!=1):
            return handler.send_json({"error":"Неверный формат запроса."},400)
        try:
            if int(handler.headers["Content-Length"])>4096:
                raise ValueError
            body=handler.body()
            if not isinstance(body,dict) or not authorized():
                raise PermissionError
            if self.directory is None:
                raise NotReady("Справочник временно недоступен. Повторите позже.")
            uid=str(actor["b24_user_id"])
            if route=="/api/directory/find":
                if set(body) not in ({"phrase","city"},{"phrase","city","engine"}) or not all(isinstance(v,str) for v in body.values()):
                    raise ValueError
                result=self.search.find(uid,body["phrase"],body["city"],authorized,
                                        engine=body.get("engine","web"),workspace=key)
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
                else:
                    if kind=="new" and result["ready"]:
                        result["last_search"]=self.search.last_report(uid,key)
                    if self.sync:
                        result["next"]=int(self.sync.next_at)
                        result["updating"]=self.sync.busy.locked()
            if not authorized():
                raise PermissionError
            return handler.send_json(result)
        except PermissionError:
            return handler.send_json({"error":"Войдите заново.","code":"kpi_session_changed"},403)
        except NotReady as e:
            return handler.send_json({"error":str(e)},409)
        except (ValueError,TypeError,BadRequest):
            return handler.send_json({"error":"Проверьте запрос. Для автопоиска нужны отрасль и город без контактных данных."},400)
        except Exception as exc:
            logging.warning("Sellbird directory request failed (%s)",type(exc).__name__)
            return handler.send_json({"error":"Справочник или поиск временно недоступны. Повторите позже."},502)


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
            if kind=="contacts" and row["companies"]:
                emails.extend(dict(entry,companyId=c["id"],company=c["name"]) for c in row["companies"])
            else:
                emails.append(entry)
    return dict(id=row["id"],company=row["name"] if kind!="contacts" else
                ", ".join(x["name"] for x in row.get("companies",[])) or row["name"],
                industry=row.get("industry",""),contacts=emails)


def mount_directory(path,data,*,pilot=False):
    if path=="/":
        if pilot:
            # This isolated worker does not use the company's production writing account.
            data=re.sub(rb'<button [^>]*id="agent-chip"[^>]*>.*?</button>',
                        b'<span id="pilot-owner" translate="no"></span>',data,count=1,flags=re.S)
            data=re.sub(rb'<section id="kpi-codex-box"[^>]*>.*?</section>',b'',data,count=1,flags=re.S)
        else:
            data=data.replace(b'<div class="brand-tools">',b'<span id="sellbird-owner" translate="no"></span><div class="brand-tools">',1)
        data=data.replace(b'<html lang="ru">', b'<html lang="ru" data-directory-mode="'+(b'pilot' if pilot else b'live')+b'">',1)
        return data.replace(b'<button type="button" data-source="manual"',
            ('<button type="button" data-source="crm-contacts" aria-pressed="false">Мои контакты Б24</button>'
             '<button type="button" data-source="crm-new" aria-pressed="false">Новые клиенты</button>'
             '<button type="button" data-source="manual"').encode(),1)
    if path=="/static/app.js":
        return (data.replace(b"\r\n",b"\n").replace(b"return raw || 'outbox';",b"return raw || 'companies';",1)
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



class LiveDirectory(ClientRoutes):
    """No pilot identities, credentials, personal mail or alternate login route in production."""
    def __init__(self,app):
        self.app=app
        self.con=None
        self.thread=None
        self.directory=None
        self.sync=Hourly(None,self._load)
        self.sync.stage="startup"
        self.path=Path(app.con.execute("PRAGMA database_list").fetchone()[2]).parent/"sellbird-clients.sqlite"
        self._open()

    def _open(self):
        if self.directory is not None:
            return
        try:
            con=sqlite3.connect(self.path,timeout=10,check_same_thread=False)
            try:
                directory=Directory(con)
            except Exception:
                con.close()
                raise
            self.con=con
            self.search=Prospecting(directory,codex=codex_search)
            self.directory=directory
            self.sync.directory=directory
        except (sqlite3.Error,OSError):
            self.sync.error="StorageUnavailable"
            logging.error("Sellbird: недоступно хранилище новых клиентов")

    def _ids(self):
        return Counter(str(p["b24_user_id"]) for p in self.app.config["employees"]
                       if p.get("b24_user_id") and str(p["b24_user_id"]).isdigit())

    def signed(self,token,me,key):
        with self.app.lock:
            current=self.app.session_user(token)
            uid=str(me.get("b24_user_id") or "")
            return bool(current and current.get("login")==me["login"]
                and str(current.get("b24_user_id"))==uid and self._ids()[uid]==1
                and (current.get("role")=="manager" or
                     "sellbird" in section_access.visible(self.app.con,current.get("department")))
                and sellbird_profiles.workspace_key(self.app.con,current["login"])==key)

    def _load(self):
        with self.app.lock:
            ids={k for k,n in self._ids().items() if n==1}
        # Network and WSL operations never hold the KPI database lock.
        return source(self.app.config,ids,lambda stage:setattr(self.sync,"stage",stage))

    def _run(self):
        while self.directory is None:
            if self.sync.stop.wait(300):
                return
            self._open()
        def report(ok):
            if ok:
                stats=self.directory.snapshot.counts
                print("Sellbird directory ready",self.directory.stamp,stats,
                      "next",int(self.sync.next_at),flush=True)
            else:
                print("Sellbird directory unavailable",self.sync.stage,self.sync.error,
                      "retry",int(self.sync.next_at),flush=True)
        self.sync.run(on_refresh=report)

    def start(self):
        self.thread=threading.Thread(target=self._run,name="sellbird-directory",daemon=True)
        self.thread.start()

    def stop(self):
        self.sync.stop.set()
        if self.thread:
            self.thread.join(timeout=3)
        if self.con is not None and not (self.thread and self.thread.is_alive()):
            self.con.close()


def install(app):
    """Start once, only from the dashboard process which acquired the production listener."""
    if app.config.get("mode")!="live" or app.config.get("sellbird_directory_enabled",True) is False:
        return None
    app.sellbird_clients=LiveDirectory(app)
    app.sellbird_clients.start()
    return app.sellbird_clients

"""Session-bound Sellbird editor. Only the dedicated confirmation route may write a CRM draft."""
import http.client
import json
import re
import sqlite3
import threading

from . import section_access, sellbird_bitrix, sellbird_exchange, sellbird_letters as letters, sellbird_profiles
from .sellbird_session import PanelUnavailable

ROUTES = {
    "library": (), "template-save": ("id","revision","scope","name","mode","subject","body","document","intro","updated","generateIntro"),
    "template-remove": ("id","revision"), "preview": ("spec","rows"),
    "directory": ("query","offset"), "pending": ("offset",), "one": ("id",),
    "create": ("rows",), "update": ("row","revision","id"),
    "crm-companies": ("query","offset"), "crm-cards": ("offset",), "crm-forms": (),
    "compare": ("direction","id","letterId"), "confirm": ("ticket","confirmed")
}
ERROR = letters.LetterError
LOCKS = [threading.Lock() for _ in range(64)]


def workspace(panel, request):
    """Call only the workspace selected by KPI. Never forward cookies or transport headers."""
    conn,instance=panel.connect()
    try:
        credential=panel.credential(conn,instance)
        headers={"Origin":f"http://127.0.0.1:{panel.port}", "Content-Type":"application/json",
                 "Authorization":"Bearer "+credential, "X-KPI-Letterbook":"drafts-v1"}
        conn.request("POST","/api/personal/letterbook",json.dumps(request,ensure_ascii=False).encode(),headers)
        response=conn.getresponse()
        data=response.read(4*1024*1024+1)
        if response.status==401:
            panel.invalidate(credential)
        if response.status==404:
            raise ERROR("Кабинет ещё работает в прежней версии. Обратитесь к администратору.",503)
        if response.status==409:
            detail=json.loads(data).get("detail")
            raise ERROR(detail if isinstance(detail,str) else "Проверьте черновик.",409)
        if response.status!=200 or len(data)>4*1024*1024:
            raise PanelUnavailable
        result=json.loads(data)
        if not isinstance(result,dict):
            raise PanelUnavailable
        return result
    finally:
        conn.close()


def handle(handler, url, panel, key, me, action, size):
    app=handler.app
    session=handler.token()
    login,uid,role=me["login"],me.get("b24_user_id"),me.get("role")

    def guard():
        with app.lock:
            current=app.session_user(session)
            if (not current or (current["login"],current.get("b24_user_id"),current.get("role"))!=(login,uid,role)
                    or (role!="manager" and "sellbird" not in section_access.visible(app.con,current.get("department")))
                    or sellbird_profiles.workspace_key(app.con,login)!=key):
                raise ERROR("Доступ к кабинету изменился.",403)

    def work(**req):
        guard()
        return workspace(panel,req)

    def dispatch(data):
        manager=role=="manager"
        if action in ("library","template-save","template-remove"):
            with app.lock:
                guard()
                if action=="template-save":
                    return letters.save(app.con,key,manager,data)
                if action=="template-remove":
                    letters.remove(app.con,key,manager,data.get("id"),data.get("revision"))
                    return {"ok":True}
                return {"templates":letters.library(app.con,key), "manager":manager,"sender":me.get("name",""),
                        "documents":letters.DOCUMENTS,"free":sorted(letters.FREE_TEXT),
                        "variables":letters.VARIABLES,"batchLimit":letters.MAX_BATCH,
                        "personalDirectory":getattr(app,"sellbird_clients",None) is not None,"crm":bool(uid and
                        app.config.get("mode")=="live" and (app.config.get("bitrix24") or {}).get("webhook"))}
        if action=="preview":
            return {"rows":letters.preview(data.get("spec"),data.get("rows"),me.get("name",""))}
        offset=data.get("offset",0)
        if type(offset) is not int or not 0<=offset<=1000000:
            raise ERROR("Неверная страница.")
        query=letters.text(data.get("query",""),100,"Поиск",optional=True,line=True).strip()
        item=letters.text(data.get("id",""),64,"Черновик",optional=True,line=True)
        if item and not re.fullmatch(r"[a-zA-Z0-9_-]+",item):
            raise ERROR("Выберите черновик.")
        if action in ("directory","pending"):
            return work(action=action,query=query,offset=offset)
        if action=="one":
            return work(action=action,id=item)
        if action=="create":
            rows=letters.prepared(data.get("rows"))
            if any(r["letterId"] for r in rows):
                raise ERROR("Создайте связь через сравнение с Б24.")
            return work(action="create",rows=rows)
        if action=="update":
            row=letters.prepared([data.get("row")])[0]
            current=work(action="one",id=item)
            if any(row[k]!=current[k] for k in ("letterId","email","companyId","contactId")):
                raise ERROR("При редактировании нельзя менять адресата или связь с Б24.",409)
            return work(action=action,id=item,revision=data.get("revision"),rows=[row],letterId=current["letterId"])
        crm=sellbird_bitrix.for_employee(app.config,me)
        if action=="crm-forms":
            return {"forms":crm.forms()}
        if action=="crm-companies":
            return crm.companies(query,offset)
        if action=="crm-cards":
            return crm.cards(offset)
        sync=sellbird_exchange.Exchange(app,crm,work,key,session,guard)
        if action=="compare":
            return sync.compare(data.get("direction"),item,data.get("letterId",""))
        if action=="confirm":
            return sync.confirm(data.get("ticket"),data.get("confirmed"))
        raise ERROR("Действие недоступно.",403)

    try:
        h=handler.headers
        if handler.command!="POST":
            raise ERROR("Используйте POST.",405)
        if action not in ROUTES:
            raise ERROR("Действие недоступно.",403)
        if (url.query or not 0<size<=8*1024*1024 or len(h.get_all("Content-Length",[]))!=1
                or h.get("Content-Type","").split(";",1)[0].strip().lower()!="application/json"):
            raise ERROR("Проверьте размер и формат запроса.")
        try:
            data=json.loads(handler.rfile.read(size))
        except (ValueError,RecursionError):
            raise ERROR("Проверьте формат данных.") from None
        if not isinstance(data,dict) or set(data).difference(ROUTES[action]):
            raise ERROR("Неизвестные поля запроса.")
        guard()
        if action in ("create","update","confirm"):
            lock=LOCKS[hash(key)%len(LOCKS)]
            if not lock.acquire(blocking=False):
                raise ERROR("Идёт запись черновиков. Повторите после её завершения.",409)
            try:
                result=dispatch(data)
            finally:
                lock.release()
        else:
            result=dispatch(data)
        guard()
    except ERROR as exc:
        error={"error":str(exc)}
        if str(exc)=="Доступ к кабинету изменился.":
            error["code"]="kpi_session_changed"
        return handler.send_json(error,exc.status)
    except (OSError,ValueError,KeyError,TypeError,AttributeError,sqlite3.Error,PanelUnavailable,http.client.HTTPException):
        return handler.send_json({"error":"Не удалось сверить данные. Обновите список перед повтором."},502)
    return handler.send_json(result)

"""Read-only import for the Sellbird directory. No raw CRM/ERP response is written to disk."""
import json
import re
import subprocess
import threading
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .bitrix24 import Bitrix24
from .onec import OneC
from .sellbird_directory import Snapshot, HOUR


class Incomplete(RuntimeError):
    pass


LISTS={"crm.company.list","crm.contact.list","crm.lead.list","crm.requisite.list"}
BATCH=20


def _batch(api,commands):
    if any(v.partition("?")[0] not in LISTS | {"crm.contact.company.items.get"} for v in commands.values()):
        raise ValueError("Разрешено только чтение данных CRM.")
    answer=api.call("batch",{"halt":1,"cmd":commands})["result"]
    result=answer.get("result")
    if (answer.get("result_error") or not isinstance(result,dict) or result.keys()!=commands.keys()
            or any(not isinstance(page,list) for page in result.values())):
        raise Incomplete("Б24 вернул неполный пакет.")
    return result


def list_rows(api,method,fields,filters=None):
    if method not in LISTS:
        raise ValueError("Неизвестный метод чтения")
    fields=list(dict.fromkeys(["ID",*fields]))
    response=api.call(method,{"select":fields,"filter":filters or {},"order":{"ID":"ASC"}})
    total=int(response["total"])
    rows=list(response["result"])
    step=int(response.get("next") or 0)
    if step:
        if step!=len(rows) or step<=0 or total>500000:
            raise Incomplete()
        base=method+"?"+urlencode({"order[ID]":"ASC",
            **{f"filter[{k}]":v for k,v in (filters or {}).items()},
            **{f"select[{i}]":v for i,v in enumerate(fields)}})+"&start="
        for n in range(step,total,BATCH*step):
            cmd={f"p{i}":base+str(i) for i in range(n,min(n+BATCH*step,total),step)}
            reply=_batch(api,cmd)
            for k in cmd:
                rows.extend(reply[k])
    if len(rows)!=total or len({int(x["ID"]) for x in rows})!=total:
        raise Incomplete("Список Б24 изменился во время чтения.")
    return rows


def contact_links(api,people):
    links=defaultdict(set)
    ids=[]
    for person in people:
        key=str(int(person["ID"]))
        primary=int(person.get("COMPANY_ID") or 0)
        if primary>0:
            links[key].add(str(primary))
        if person.get("COMPANY_IDS"):
            links[key].update(str(int(x)) for x in person["COMPANY_IDS"])
        else:
            ids.append(key)
    for start in range(0,len(ids),BATCH):
        queries={"c"+i:"crm.contact.company.items.get?id="+i for i in ids[start:start+BATCH]}
        for k,bindings in _batch(api,queries).items():
            links[k[1:]].update(str(int(x["COMPANY_ID"])) for x in bindings)
    return links


def catalog(ut,entity,fields):
    total=None
    seen=set()
    while total is None or len(seen)<total:
        result=ut.odata_snapshot(entity,{"$filter":"DeletionMark eq false","$select":"Ref_Key,"+fields,
            "$orderby":"Ref_Key","$skip":len(seen),"$top":350},12*1024*1024)
        n=int(result["odata.count"])
        if (total is not None and total!=n) or (n>len(seen) and not result["value"]):
            raise Incomplete("Справочник 1С изменился во время чтения.")
        total=n
        for row in result["value"]:
            if row["Ref_Key"] in seen or len(seen)>=total:
                raise Incomplete("1С вернула повторную строку.")
            seen.add(row["Ref_Key"])
            yield row


def clean(values):
    return list(dict.fromkeys(str(v).strip() for v in values if str(v or "").strip()))


def crm_channels(x):
    return {name:clean(i.get("VALUE") for i in x.get(source) or [])
            for name,source in (("web","WEB"),("phones","PHONE"),("emails","EMAIL"))}


def ut_channels(x):
    channels={"web":[],"phones":[],"emails":[]}
    for line in x.get("КонтактнаяИнформация") or ():
        kind=line.get("Тип")
        val=line.get("Представление") or ""
        if kind=="АдресЭлектроннойПочты":
            channels["emails"].append(line.get("АдресЭП") or val)
        elif kind=="Телефон":
            channels["phones"].extend([line.get("НомерТелефона") or val,val])
        elif kind in ("ВебСтраница","ВебСайт"):
            channels["web"].append(val)
    return channels


def hints(text):
    return re.findall(r"(?<!\d)(?:\d{9}|\d{10}|\d{12})(?!\d)",str(text or ""))


def build(api,ut,users,other_keys,progress=lambda *args:None):
    snap=Snapshot(users)
    channels=["PHONE","EMAIL","WEB"]
    requisites=defaultdict(list)
    progress("requisites")
    refs=list_rows(api,"crm.requisite.list",["ENTITY_ID","RQ_INN","RQ_KPP"],{"ENTITY_TYPE_ID":4})
    for x in refs:
        requisites[str(x["ENTITY_ID"])].append(x)
        snap.exclude({"inn":[x.get("RQ_INN") or ""]})
    snap.counts["requisites"]=len(refs)
    progress("companies")
    meta=api.call("crm.company.fields")["result"]
    region=next((k for k,d in meta.items() if k.startswith("UF_") and
                 (d.get("formLabel") or d.get("title"))=="Регион"),None)
    labels={str(x["ID"]):x.get("VALUE") for x in (meta.get(region) or {}).get("items",[])}
    industries={x["STATUS_ID"]:x["NAME"] for x in
                api.call("crm.status.list",{"filter":{"ENTITY_ID":"INDUSTRY"}})["result"]}
    companies=list_rows(api,"crm.company.list",["TITLE","ASSIGNED_BY_ID","INDUSTRY","ADDRESS_CITY",
        *channels]+([region] if region else []))
    snap.counts["companies"]=len(companies)
    for x in companies:
        key=str(x["ID"])
        req=requisites[key]
        area=str(x.get(region) or "")
        snap.company(key,x["ASSIGNED_BY_ID"],dict(name=x.get("TITLE") or "Компания № "+key,
            city=labels.get(area) or x.get("ADDRESS_CITY") or "",industry=industries.get(x.get("INDUSTRY"),""),
            inn=clean([r.get("RQ_INN") for r in req]+hints(x.get("TITLE"))),
            kpp=clean(r.get("RQ_KPP") for r in req),**crm_channels(x)))
    progress("contacts")
    people=list_rows(api,"crm.contact.list",["ASSIGNED_BY_ID","COMPANY_ID","COMPANY_IDS","NAME",
                                              "LAST_NAME","SECOND_NAME","POST",*channels])
    snap.counts["contacts"]=len(people)
    progress("links")
    links=contact_links(api,[x for x in people if str(x["ASSIGNED_BY_ID"]) in snap.users])
    for x in people:
        key=str(x["ID"])
        name=" ".join(str(x.get(k) or "").strip() for k in ("LAST_NAME","NAME","SECOND_NAME")).strip()
        snap.contact(key,x["ASSIGNED_BY_ID"],dict(name=name or "Контакт № "+key,
            first=x.get("NAME") or "",last=x.get("LAST_NAME") or "",middle=x.get("SECOND_NAME") or "",
            position=x.get("POST") or "",**crm_channels(x)),sorted(links[key]))
    progress("leads")
    leads=list_rows(api,"crm.lead.list",["COMPANY_TITLE","TITLE",*channels])
    snap.counts["leads"]=len(leads)
    for x in leads:
        title=x.get("TITLE") or ""
        snap.exclude(dict(name=x.get("COMPANY_TITLE") or title,inn=hints(title),**crm_channels(x)))
    for kind,entity,fields in (
        ("partners","Catalog_Партнеры","Description,КонтактнаяИнформация"),
        ("accounts","Catalog_Контрагенты","Description,ИНН,КонтактнаяИнформация"),
        ("people","Catalog_КонтактныеЛицаПартнеров","КонтактнаяИнформация")):
        progress(kind)
        count=0
        for item in catalog(ut,entity,fields):
            count+=1
            snap.exclude(dict(name=item.get("Description",""),inn=[item.get("ИНН") or ""],**ut_channels(item)))
        snap.counts[kind]=count
    progress("workspaces")
    more=other_keys()
    snap.counts["otherKeys"]=len(more)
    snap.include_workspaces(more)
    return snap


def wsl_script(filename,body=b"",timeout=20):
    file=Path(__file__).with_name(filename).resolve()
    if not re.fullmatch(r"[a-zA-Z]:",file.drive):
        raise ValueError("Стенд запускается с локального диска Windows.")
    entry="/mnt/"+file.drive[0].lower()+file.as_posix()[2:]
    proc=subprocess.run(["wsl.exe","-d","Sellbird-Ubuntu","-u","sellbird","--cd","/tmp","--",
        "env","-i","PATH=/usr/local/bin:/usr/bin:/bin","HOME=/tmp","LANG=C.UTF-8",
        "/home/sellbird/app/.venv/bin/python","-I","-B",entry],input=body,capture_output=True,
        timeout=timeout,creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:
        raise Incomplete("Не удалось прочитать данные Sellbird.")
    return json.loads(proc.stdout)


def live_keys():
    result=wsl_script("sellbird_directory.py")
    if not isinstance(result,list) or not all(isinstance(s,str) for s in result):
        raise Incomplete()
    return set(result)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def source(configuration,users,progress=lambda *a:None):
    b=configuration["bitrix24"]
    one=configuration["onec"]
    if (urlsplit(b["webhook"]).scheme!="https" or urlsplit(b["webhook"]).hostname!="crm.transtehcom.ru"
            or one["base_url"].lower().rstrip("/") not in ("http://192.168.10.20/ut","https://192.168.10.20/ut")):
        raise Incomplete("Проверьте адреса Б24 и 1С УТ.")
    # Scope the connection to these two office hosts. Do not change the process-wide opener.
    office=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    api=Bitrix24(dict(b,request_attempts=2,request_timeout_seconds=28,response_limit_bytes=12*1024*1024),opener=office,
                 log=lambda *a:None)
    if not users:
        raise Incomplete("Нет подтверждённых привязок к Б24.")
    snapshot=build(api,OneC(dict(one,verify_ssl=True,request_timeout_seconds=30),opener=office),users,live_keys,progress)
    if any(n==0 for k,n in snapshot.counts.items() if k!="otherKeys"):
        raise Incomplete("Один из заполненных справочников офиса пришёл пустым.")
    return snapshot


class Hourly:
    """One bounded import at a time, independent of browser sessions. A failed refresh never clears the last snapshot."""
    def __init__(self,directory,loader,clock=time.time):
        self.directory,self.loader,self.clock=directory,loader,clock
        self.stop=threading.Event()
        self.next_at=0
        self.busy=threading.Lock()
        self.error=""
        self.stage=""

    def tick(self):
        if not self.busy.acquire(False):
            return False
        try:
            now=self.clock()
            if now<self.next_at:
                return False
            try:
                fresh=self.loader()
                old=self.directory.snapshot
                if old and any(old.counts.get(k) and not fresh.counts.get(k) for k in old.counts if k!="otherKeys"):
                    raise Incomplete()
                self.directory.publish(fresh)
            except Exception as exc:
                self.directory.failed()
                self.error=type(exc).__name__
                self.next_at=self.clock()+300
                return False
            self.next_at=max(now+HOUR,self.clock()+1)
            self.stage=self.error=""
            return True
        finally:
            self.busy.release()

    def run(self,on_refresh=None):
        while not self.stop.is_set():
            if self.clock()>=self.next_at:
                ok=self.tick()
                if on_refresh:
                    on_refresh(ok)
            self.stop.wait(max(1,min(60,self.next_at-self.clock())))

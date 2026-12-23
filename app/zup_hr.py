"""Small, closed list of ZUP projections for the dashboard's HR report."""
from collections import Counter
from contextlib import closing
from datetime import datetime, time, timedelta
import base64
import http.client
import json
import math
import re
from urllib.parse import quote, urlencode

from . import zup
from .hr_trial import Hire, Leave, shift
from .common import month_bounds

HIRE = "Document_ПриемНаРаботу"
LEAVE = "Document_Увольнение"
HISTORY = "InformationRegister_КадроваяИсторияСотрудников_RecordType"
GROUNDS = "Catalog_ОснованияУвольнения"
POSITIONS = "Catalog_Должности"
STAFF = "Catalog_Сотрудники"
PROJECTIONS = {
    HISTORY: "Period,Active,Сотрудник_Key,Организация_Key,ВидСобытия",
    GROUNDS: "Ref_Key,ТекстОснования",
    POSITIONS: "Ref_Key,Description",
    STAFF: "Ref_Key,Description",
}
for document, columns in (
    (HIRE, "Сотрудник_Key,ДатаПриема,ДлительностьИспытательногоСрока,Должность_Key"),
    (LEAVE, "Сотрудник_Key,ДатаУвольнения,СтатьяТКРФ,СтатьяТКРФ_Type"),
):
    header = "Ref_Key,Организация_Key,Posted,DeletionMark"
    PROJECTIONS[document] = header + "," + columns
    PROJECTIONS[document + "Списком"] = header
    PROJECTIONS[document + "Списком_Сотрудники"] = "Ref_Key,LineNumber," + columns

PAGE = 250
LIMIT = 2 * 1024 * 1024


def _guid(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}",value)
            or not value.strip("0-")):
        raise ValueError("Invalid reference")
    return value.lower()


def _date(value):
    if not isinstance(value, str):
        raise ValueError("Invalid event date")
    return datetime.fromisoformat(value).date()


def _range(field, start, stop):
    def dt(day):
        return "datetime'" + datetime.combine(day, time.min).isoformat() + "'"
    return f"{field} ge {dt(start)} and {field} lt {dt(stop)}"


class Reader:
    projections = PROJECTIONS
    orders = {HISTORY: "Period,Сотрудник_Key,LineNumber",
              HIRE+"Списком_Сотрудники": "Ref_Key,LineNumber",
              LEAVE+"Списком_Сотрудники": "Ref_Key,LineNumber"}

    def __init__(self, settings):
        scheme, self.host, self.port, self.path = zup.endpoint(settings.get("base_url"))
        if scheme == "http":
            allowed = (settings.get("hr_trial") or {}).get("allow_http_for")
            if not allowed or zup.endpoint(allowed) != (scheme, self.host, self.port, self.path):
                raise zup.ZupError("Согласуйте адрес ЗУП для чтения по HTTP.")
        self.connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        user, password = settings.get("user"), settings.get("password")
        if (not isinstance(user, str) or not user.strip() or ":" in user
                or not isinstance(password, str) or not password):
            raise zup.ZupError("Проверьте реквизиты подключения ЗУП.")
        auth = base64.b64encode((user.strip() + ":" + password).encode("utf-8")).decode("ascii")
        self.headers = {"Accept":"application/json", "Connection":"close", "Authorization":"Basic " + auth}

    def rows(self, entity, where):
        fields = self.projections[entity]
        order = self.orders.get(entity, "Ref_Key")
        output = []
        last_page = None
        for _ in range(40):
            params = {"$format":"json", "$select":fields, "$filter":where, "$orderby":order,
                      "$top":PAGE, "$skip":len(output)}
            target = self.path + quote(entity) + "?" + urlencode(params, safe="$", quote_via=quote)
            with closing(self.connection(self.host, self.port, timeout=15)) as conn:
                conn.request("GET", target, headers=self.headers)
                response = conn.getresponse()
                if response.status != 200:
                    raise zup.ZupError(f"ЗУП вернула HTTP {response.status}.")
                blob = response.read(LIMIT+1)
            if len(blob)>LIMIT:
                raise ValueError("Oversized response")
            result = json.loads(blob)
            batch = result.get("value")
            if (not isinstance(batch, list) or len(batch)>PAGE or any(not isinstance(r,dict) for r in batch)
                    or (last_page and last_page == batch)):
                raise ValueError("Invalid OData page")
            output.extend(batch)
            if len(batch)<PAGE and not (result.get("odata.nextLink") or result.get("@odata.nextLink")):
                return output
            if not batch:
                raise ValueError("Incomplete OData response")
            # Never follow an externally supplied next link with the dashboard's credentials.
            last_page = batch
        raise ValueError("OData page limit exceeded")


def _refs(reader, entity, ids):
    keys = sorted({_guid(v) for v in ids})
    for start in range(0,len(keys),20):
        selected = keys[start:start+20]
        where = " or ".join(f"Ref_Key eq guid'{key}'" for key in selected)
        for row in reader.rows(entity, where):
            if _guid(row["Ref_Key"]) not in selected:
                raise ValueError("Reference filter ignored")
            yield row


def _posted(row):
    if type(row["Posted"]) is not bool or type(row["DeletionMark"]) is not bool:
        raise ValueError("Missing document flags")
    return row["Posted"] and not row["DeletionMark"]


def _orders(reader, document, date_field, start, stop):
    window = _range(date_field, start, stop)
    singles = reader.rows(document, window+" and Posted eq true and DeletionMark eq false")
    table = document + "Списком"
    lines = reader.rows(table+"_Сотрудники", window)
    headers = {_guid(r["Ref_Key"]):r for r in _refs(reader,table,(t["Ref_Key"] for t in lines))}
    for line in lines:
        parent = headers[_guid(line["Ref_Key"])]
        if _posted(parent):
            singles.append({**line, "Posted":True, "DeletionMark":False, "Организация_Key":parent["Организация_Key"]})
    for row in singles:
        day = _date(row[date_field])
        if not start <= day < stop or not _posted(row):
            raise ValueError("Out of scope document")
        yield (_guid(row["Организация_Key"]), _guid(row["Сотрудник_Key"]), day, row)


def _cause(text):
    value = " ".join((text or "").casefold().replace("ё","е").split())
    if any(v in value for v in ("инициативе работника","инициативе работодателя","собственному желанию")):
        return "included"
    if any(v in value for v in ("соглашению сторон","соглашение сторон","истечение срока","истечением срока")):
        return "excluded"
    return "unknown"


def _verify_history(reader, hires, exits, start, stop):
    """Match posted orders with active events. The register may start the day after termination."""
    records = reader.rows(HISTORY, _range("Period",start,stop+timedelta(days=1))+" and Active eq true")
    expected = Counter((h.org,h.person,h.day,"Прием") for h in set(hires))
    expected.update((e.org,e.person,e.day,"Увольнение") for e in set(exits))
    for record in records:
        kind = record["ВидСобытия"]
        if kind not in ("Прием","Увольнение"):
            continue
        org, person = _guid(record["Организация_Key"]), _guid(record["Сотрудник_Key"])
        day = _date(record["Period"])
        if record["Active"] is not True or not start<=day<=stop:
            raise ValueError("Invalid history filter")
        key = (org,person,day,kind)
        previous = (org,person,day-timedelta(days=1),kind)
        if kind == "Увольнение" and expected[previous]:
            key = previous
        elif day == stop or (day == start and kind == "Увольнение" and not expected[key]):
            continue
        expected[key] -= 1
    if any(expected.values()):
        raise zup.ZupError("Приказы и кадровая история ЗУП расходятся. Нужна сверка.")


def fetch(reader, months, today):
    start = shift(month_bounds(months[0])[0], -3)
    # Observe the final cohort until its full three-month window has elapsed.
    asof = min(today, shift(month_bounds(months[-1])[1],3))
    stop = asof+timedelta(days=1)
    if stop<=start:
        raise ValueError("No period to inspect")
    hires = []
    appointments = list(_orders(reader, HIRE, "ДатаПриема", start, stop))
    position_ids = {row["Должность_Key"] for _,_,day,row in appointments
                    if row.get("Должность_Key")
                    and row["Должность_Key"].strip("0-")}
    positions = {_guid(r["Ref_Key"]): str(r.get("Description") or "").strip()[:200]
                 for r in _refs(reader, POSITIONS, position_ids)}
    names={_guid(r["Ref_Key"]): str(r.get("Description") or "").strip()[:180]
           for r in _refs(reader,STAFF,{person for _,person,_,_ in appointments})}
    for org, person, day, row in appointments:
        raw = row["ДлительностьИспытательногоСрока"]
        duration = float(raw) if raw is not None else None
        if duration is not None and (not math.isfinite(duration) or duration<0):
            raise ValueError("Invalid duration")
        position = positions.get(str(row.get("Должность_Key") or "").lower(), "")
        hires.append(Hire(org, person, day, duration, position,names.get(person,"")))

    orders = list(_orders(reader, LEAVE, "ДатаУвольнения", start, stop))
    # Resolve only the standard directory. Never load a personal statement or a free-text reason.
    codes = {r["СтатьяТКРФ"] for *_,r in orders if r.get("СтатьяТКРФ_Type")=="StandardODATA."+GROUNDS
             and r.get("СтатьяТКРФ") and r["СтатьяТКРФ"].strip("0-")}
    causes = {_guid(r["Ref_Key"]):_cause(r["ТекстОснования"]) for r in _refs(reader,GROUNDS,codes)}
    exits = [Leave(org,person,day,causes.get((row.get("СтатьяТКРФ") or "").lower(),"unknown")
                   if row.get("СтатьяТКРФ_Type")=="StandardODATA."+GROUNDS else "unknown")
             for org,person,day,row in orders]
    _verify_history(reader,hires,exits,start,stop)
    return asof, hires, exits

"""Narrow connector for the employee's own outgoing letters on the TTK portal.

Manual exchanges require confirmation. Newly reviewed letters go through
sellbird_registration on save. Neither path invokes a sender or selects a sending mode.
"""
import hashlib
import json
import re
from urllib.parse import urlsplit

from .bitrix24 import Bitrix24, B24Error
from .sellbird_letters import DOCUMENTS, LetterError, address

ENTITY, CATEGORY, NEW = 1050, 13, "DT1050_13:NEW"
CONTENT = {"ufCrm7Subject":"subject","ufCrm7Mailbody":"body","ufCrm7Intro":"intro"}
FLAGS = ("ufCrm7Kpbuild","ufCrm7Kppublish","ufCrm7Uselink","ufCrm7Useoffer")
PREPARED = ("ufCrm7Outnum","ufCrm7Outdate","ufCrm7Sentat","ufCrm7Letter","ufCrm7Mode",
            "ufCrm7Kpurl","ufCrm7Kpstate","ufCrm7Offerpdf","ufCrm7Kpnumber")
CARD_FIELDS = ["id","xmlId","assignedById","stageId","categoryId","companyId","contactIds",
               "contactId","updatedTime","ufCrm7Template","ufCrm7Email","ufCrm7Rcpt",
               *CONTENT,*FLAGS,*PREPARED]
FORM_MARKERS = {"490":"бпла","491":"металлоконструкц","492":"нпз","493":"терминал","494":"своё письмо"}


def identifier(value, optional=False):
    if optional and value in (None,0,"0",""):
        return ""
    if not re.fullmatch(r"[1-9]\d{0,15}",str(value)):
        raise LetterError("Проверьте привязку к Б24.",409)
    return str(value)


def _mail(record):
    for entry in record.get("EMAIL") or []:
        if isinstance(entry,dict) and str(entry.get("VALUE") or "").strip():
            return str(entry["VALUE"]).strip().lower()
    return ""


def _safe(row):
    return (row.get("stageId")==NEW and str(row.get("categoryId"))==str(CATEGORY)
            and not any(row.get(k) for k in PREPARED)
            and all(row.get(k) in (None,False,"N","0","") for k in FLAGS))


def _digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def content(local):
    fields = {k:local.get(v,"") for k,v in CONTENT.items()}
    fields["ufCrm7Template"] = int(local["document"])
    return fields


def for_employee(config, me):
    cfg = config.get("bitrix24") or {}
    url = urlsplit(cfg.get("webhook") or "")
    uid = me.get("b24_user_id")
    if (config.get("mode") != "live" or url.scheme!="https" or not url.hostname
            or url.username or url.password or url.query or url.fragment):
        raise LetterError("Подключение Б24 не настроено.",409)
    matches = [r for r in config.get("employees",[]) if uid and str(r.get("b24_user_id"))==str(uid)]
    if not uid or len(matches)!=1 or matches[0].get("login")!=me["login"]:
        raise LetterError("Администратору нужно проверить личную привязку к Б24.",403)
    # Never retry a write after an ambiguous response from the portal.
    return Outgoing(Bitrix24(dict(cfg,request_attempts=1,request_timeout_seconds=15,
                                   response_limit_bytes=8*1024*1024),log=lambda *a:None),uid)


class Outgoing:
    def __init__(self, transport, uid):
        self.api = transport
        self.uid = int(identifier(uid))
        self.guard = None

    def _call(self, method, params):
        if method in ("crm.item.add","crm.item.update") and self.guard:
            self.guard()
        try:
            return self.api.call(method,params)
        except (B24Error, OSError, ValueError):
            if method in ("crm.item.add","crm.item.update"):
                raise LetterError("Нет подтверждения записи от Б24. Обновите список и сверьте карточку.",502) from None
            raise LetterError("Б24 не ответил. Проверьте подключение и доступ к исходящим письмам.",502) from None

    def forms(self):
        fields = self._call("crm.item.fields",{"entityTypeId":ENTITY})["result"]["fields"]
        options = fields["ufCrm7Template"]["items"]
        return {str(x["ID"]):str(x["VALUE"]) for x in options if str(x["ID"]) in DOCUMENTS
                and (FORM_MARKERS[str(x["ID"])] in str(x["VALUE"]).lower()
                     or (str(x["ID"])=="494" and "свободн" in str(x["VALUE"]).lower()))}

    def companies(self, query, offset, *, only=None):
        where={"ASSIGNED_BY_ID":self.uid}
        if query:
            where["%TITLE"]=query
        if only:
            where["ID"]=int(identifier(only))
        response=self._call("crm.company.list",dict(filter=where,select=["ID","TITLE","ASSIGNED_BY_ID","EMAIL"],
                                                   order={"ID":"ASC"},start=offset))
        own={}
        for company in response["result"]:
            if str(company.get("ASSIGNED_BY_ID"))!=str(self.uid):
                continue
            key=identifier(company["ID"])
            if only and key!=str(only):
                continue
            mail=_mail(company)
            own[key]={"id":key,"companyId":key,"company":str(company.get("TITLE") or ""),
                      "contacts":[dict(email=mail,companyId=key)] if mail else []}
        if own:
            start=0
            while True:
                result=self._call("crm.contact.list",{
                    "filter":{"@COMPANY_ID":list(own),"ASSIGNED_BY_ID":self.uid}, "order":{"ID":"ASC"}, "start":start,
                    "select":["ID","COMPANY_ID","ASSIGNED_BY_ID","NAME","LAST_NAME","SECOND_NAME","POST","EMAIL"]})
                for c in result["result"]:
                    company_id=str(c.get("COMPANY_ID"))
                    mail=_mail(c)
                    if company_id not in own or not mail or str(c.get("ASSIGNED_BY_ID"))!=str(self.uid):
                        continue
                    own[company_id]["contacts"].append(dict(
                        email=mail,companyId=company_id,contactId=identifier(c["ID"]),first=c.get("NAME") or "",
                        last=c.get("LAST_NAME") or "",middle=c.get("SECOND_NAME") or "",position=c.get("POST") or ""))
                next_start=int(result.get("next") or 0)
                if next_start<=start:
                    break
                if next_start>1500:
                    raise LetterError("Слишком много контактов. Уточните название компании.",409)
                start=next_start
        return dict(items=list(own.values()),next=response.get("next"))

    def _check(self,row):
        if str(row.get("assignedById"))!=str(self.uid):
            raise LetterError("Это не ваш черновик Б24.",403)
        if not _safe(row):
            raise LetterError("Доступен только черновик без номера, готового файла, ссылки и КП.",409)

    def cards(self,offset):
        response=self._call("crm.item.list",{"entityTypeId":ENTITY,"filter":{"assignedById":self.uid,
            "categoryId":CATEGORY,"stageId":NEW},"select":CARD_FIELDS,"order":{"id":"DESC"},"start":offset})
        rows=[]
        for row in response["result"]["items"]:
            if str(row.get("assignedById"))!=str(self.uid) or not _safe(row):
                continue
            rows.append(dict(id=identifier(row["id"]),subject=row.get("ufCrm7Subject") or "",
                             company=row.get("ufCrm7Rcpt") or "",document=str(row.get("ufCrm7Template") or "")))
        return {"items":rows,"next":response.get("next")}

    def read(self, key):
        key=identifier(key)
        row=self._call("crm.item.get",{"entityTypeId":ENTITY,"id":int(key)})["result"]["item"]
        self._check(row)
        if str(row["id"])!=key:
            raise LetterError("Не удалось сверить карточку.",409)
        document=str(row.get("ufCrm7Template") or "")
        contacts=[identifier(n) for n in (row.get("contactIds") or [row.get("contactId")]) if n]
        if len(contacts)>1:
            raise LetterError("В карточке Б24 несколько контактов. Оставьте одного адресата.",409)
        return dict(id=key,revision=_digest({k:row.get(k) for k in CARD_FIELDS}),
                    email=str(row.get("ufCrm7Email") or "").strip().lower(),
                    company=str(row.get("ufCrm7Rcpt") or ""), companyId=identifier(row.get("companyId"),True),
                    contactId=contacts[0] if contacts else "",document=document,
                    subject=row.get("ufCrm7Subject") or "",body=row.get("ufCrm7Mailbody") or "",
                    intro=row.get("ufCrm7Intro") or "")

    def validate(self, local, *, allow_contact_only=False):
        if local.get("document") not in self.forms():
            raise LetterError("Выберите доступный бланк Б24 перед переносом.",409)
        company=identifier(local.get("companyId"),True)
        contact=identifier(local.get("contactId"),True)
        if contact and not company and not allow_contact_only:
            raise LetterError("Нельзя привязать контакт без компании.",409)
        if not company and not contact:
            return
        # A cached directory is not sufficient authority for a manually confirmed CRM write.
        def assigned(kind,key):
            fields=["ID","EMAIL","ASSIGNED_BY_ID"]
            if kind=="contact":
                fields.append("COMPANY_ID")
            rows=self._call("crm."+kind+".list",{"filter":{"ID":int(key),"ASSIGNED_BY_ID":self.uid},
                                                   "select":fields})["result"]
            match=[x for x in rows if str(x.get("ID"))==key and str(x.get("ASSIGNED_BY_ID"))==str(self.uid)]
            if len(match)!=1:
                raise LetterError("Проверьте ответственного в Б24.",409)
            return match[0]
        recipient=assigned("company",company) if company else None
        if contact:
            recipient=assigned("contact",contact)
            if not company and identifier(recipient.get("COMPANY_ID"),True):
                raise LetterError("У контакта есть компания. Выберите её из ваших компаний Б24.",409)
            if company and str(recipient.get("COMPANY_ID"))!=company:
                links=self._call("crm.contact.company.items.get",{"id":int(contact)})["result"]
                if not any(str(r.get("COMPANY_ID"))==company for r in links):
                    raise LetterError("У контакта нет связи с выбранной компанией в Б24.",409)
        emails={str(x.get("VALUE") or "").strip().lower() for x in recipient.get("EMAIL") or [] if isinstance(x,dict)}
        if address(local["email"]) not in emails:
            raise LetterError("Проверьте email получателя в Б24.",409)

    def _existing(self,ref):
        result=self._call("crm.item.list",{"entityTypeId":ENTITY,
                          "filter":{"xmlId":ref,"assignedById":self.uid},"select":["id","xmlId","assignedById"]})
        found=[x for x in result["result"]["items"] if x.get("xmlId")==ref]
        if len(found)>1:
            raise LetterError("Найдено несколько карточек. Сверьте их в Б24.",409)
        return self.read(found[0]["id"]) if found else None

    def create(self, local,ref):
        self.validate(local)
        previous=self._existing(ref)
        if previous:
            return previous
        fields=dict(content(local), title=local["subject"], xmlId=ref, stageId=NEW, categoryId=CATEGORY,
                    assignedById=self.uid,opened="N",ufCrm7Email=address(local["email"]))
        if local.get("companyId"):
            fields["companyId"]=int(identifier(local["companyId"]))
            if local.get("contactId"):
                fields["contactIds"]=[int(identifier(local["contactId"]))]
        elif local.get("company"):
            fields["ufCrm7Rcpt"]=local["company"]
            fields["ufCrm7Clienttxt"]=local["company"]
        saved=self._call("crm.item.add",{"entityTypeId":ENTITY,"fields":fields})["result"]["item"]
        return self.read(saved["id"])

    def update(self, local,expected):
        if not local.get("letterId") or local["letterId"]!=expected["id"]:
            raise LetterError("Обновлять можно только связанную карточку Б24.",409)
        self.validate(local)
        before=self.read(expected["id"])
        if before["revision"]!=expected["revision"] or before["email"]!=local["email"]:
            raise LetterError("Карточка изменилась. Сравните версии ещё раз.",409)
        self._call("crm.item.update",{"entityTypeId":ENTITY,"id":int(before["id"]),"fields":content(local)})
        return self.read(before["id"])

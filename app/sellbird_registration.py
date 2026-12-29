"""Register reviewed Sellbird drafts. No delivery, contact creation or number allocation here."""
import base64
import binascii
import hashlib
import json
import logging
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from . import sellbird_letters as letters
from .sellbird_bitrix import CATEGORY, ENTITY, content, identifier

ERROR = letters.LetterError
STAGE = "DT1050_13:CLIENT"
MAX_UPLOAD = 25 * 1024 * 1024
MAX_REQUEST = 44 * 1024 * 1024
REQUIRED = ("Презентация БПЛА.pdf", "ТрансТехКом — референс-лист объектов.pdf")
EXTENSIONS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "rtf", "odt", "ods",
              "jpg", "jpeg", "png", "txt", "csv", "zip", "rar", "7z", "dwg", "dxf", "step", "stp"}


def prepare(rows, files=None, links=None):
    """Validate the entire request before the first local draft. One upload per shared file."""
    if not isinstance(rows,list) or not 1<=len(rows)<=letters.MAX_BATCH:
        raise ERROR("Проверьте количество писем.")
    normalized=[]
    for row in rows:
        if not isinstance(row,dict) or row.get("letterId"):
            raise ERROR("Для нового письма нельзя задать карточку Б24.")
        if not row.get("document") and not row.get("intro"):
            row=dict(row,document="494",intro=row.get("body"))
        normalized.append(row)
    prepared=letters.prepared(normalized)
    for row in prepared:
        if not row["company"]:
            raise ERROR("Укажите организацию для регистрации письма.")
        if any(row[k].lstrip().startswith(("=","+","@")) for k in ("company","subject")):
            raise ERROR("Проверьте первый символ организации и темы для реестра.")
    if files is None and links is None:
        return prepared,[],[[] for _ in prepared]
    if (not isinstance(files,list) or len(files)>500 or not isinstance(links,list)
            or len(links)!=len(prepared)):
        raise ERROR("Проверьте вложения и получателей.")
    total=0
    names=[]
    for f in files:
        if not isinstance(f,dict) or set(f)!={"name","data"}:
            raise ERROR("Некорректное вложение.")
        name=letters.text(f["name"],180,"Имя файла",line=True)
        if (re.search(r'[\\/:*?"<>|\x00-\x1f]',name) or name in (".","..") or name!=name.strip()
                or Path(name).suffix.lstrip(".").lower() not in EXTENSIONS):
            raise ERROR("Недопустимый формат или имя вложения.")
        names.append(name.casefold())
        try:
            if not isinstance(f["data"],str) or not f["data"]:
                raise ValueError()
            total+=len(base64.b64decode(f["data"],validate=True))
        except (binascii.Error,ValueError):
            raise ERROR("Вложение пустое или повреждено.") from None
        if total>MAX_UPLOAD:
            raise ERROR("Общий размер выбранных файлов превышает 25 МБ. Разделите партию.")
    referenced=set()
    for row,indices in zip(prepared,links):
        if (not isinstance(indices,list) or len(indices)>30 or
                any(type(i) is not int or not 0<=i<len(files) for i in indices)):
            raise ERROR("Проверьте список приложений.")
        seen={n.casefold() for n in REQUIRED} if row["document"]=="490" else set()
        for i in indices:
            if names[i] in seen:
                raise ERROR("Проверьте повторяющиеся имена приложений, включая штатные файлы БПЛА.")
            referenced.add(i)
            seen.add(names[i])
    if len(referenced)!=len(files):
        raise ERROR("У вложения нет выбранного получателя.")
    return prepared,files,links


def external_id(workspace,item,quantity):
    # Bind an outbox item to the same external ID even on a lost HTTP response.
    digest=hashlib.sha256((workspace+":"+item).encode()).hexdigest()[:32]
    return f"sbr1-{digest}-{quantity}"


def enabled(config):
    settings=config.get("sellbird_registration") or {}
    return config.get("mode")=="live" and settings.get("enabled") is True


def install(app):
    """Run only with the listening dashboard. Re-check the saved actor before any write."""
    if not enabled(app.config):
        return None
    from . import sellbird_desk, sellbird_bitrix, sellbird_profiles, section_access
    directory=Path(app.config["sellbird_registration"]["office_dir"]).resolve(strict=True)
    if ((directory/"ttk_sellbird_office.py").read_bytes()!=Path(__file__).with_name("sellbird_office.py").read_bytes()
            or "import ttk_sellbird_office as _sellbird" not in (directory/"letters_autofill.py").read_text(encoding="utf-8-sig")):
        raise ValueError("Check the installed outgoing registration service")
    config=json.loads((directory/"registry_config.json").read_text(encoding="utf-8-sig"))
    if not config.get("enabled") or not config.get("spreadsheet_url"):
        raise ValueError("Outgoing register is disabled")
    path=Path(app.con.execute("PRAGMA database_list").fetchone()[2]).parent/"sellbird-registrations.sqlite"
    def authorize(owner):
        key,login,uid=owner
        with app.lock:
            row=app.con.execute("""SELECT department,admin,b24_user_id,sellbird_workspace FROM employees
                               WHERE login=?""",(login,)).fetchone()
            if (not enabled(app.config) or not row or str(row["b24_user_id"])!=str(uid)
                    or row["sellbird_workspace"]!=key or
                    (not row["admin"] and "sellbird" not in section_access.visible(app.con,row["department"]))):
                raise ERROR("Доступ к регистрации изменился.",403)
            return sellbird_bitrix.for_employee(app.config,dict(login=login,b24_user_id=uid))
    def connect(owner):
        panel=sellbird_profiles.personal_panel("live",owner[0])
        def work(**req):
            authorize(owner)
            return sellbird_desk.workspace(panel,req)
        return work
    job=Queue(path,directory/"letters_state.json",authorize,connect)
    from . import sellbird_delivery
    if sellbird_delivery.enabled(app.config):
        try:
            job.delivery=sellbird_delivery.Delivery(job)
            print("Sellbird confirmed delivery ready",flush=True)
        except Exception as exc:
            print("Sellbird confirmed delivery unavailable",type(exc).__name__,flush=True)
    job.start()
    return job


def card_fields(uid,row,files,ref):
    fields=dict(content(row),title="Исходящие письма · "+row["subject"][:185],
                xmlId=ref,stageId=STAGE,categoryId=CATEGORY,assignedById=uid,opened="N",
                ufCrm7Email=row["email"],ufCrm7Rcpt=row["company"],ufCrm7Clienttxt=row["company"],
                ufCrm7Executor=uid)
    if row["companyId"]:
        fields["companyId"]=int(identifier(row["companyId"]))
    if row["contactId"]:
        fields["contactIds"]=[int(identifier(row["contactId"]))]
    if not row["contactId"]:
        # A company mailbox has no implicit person. Do not select or create one.
        fields.update(ufCrm7Rpost="Руководитель",ufCrm7Addressee="Руководителю\n"+row["company"],
                      ufCrm7Greeting="Уважаемый руководитель!",ufCrm7Mailgreet="Добрый день!")
    if files:
        fields["ufCrm7Attach"]=[[f["name"],f["data"]] for f in files]
    return fields


def _checked_card(item,fields):
    identifier(item.get("id"))
    if item.get("stageId")!=STAGE or any(item.get(k) not in (False,None,"","0",0) for k in
                                          ("ufCrm7Mode","ufCrm7Sendway","ufCrm7Sentat")):
        raise ERROR("Проверьте стадию и способ отправки карточки в Б24.",409)
    for k in ("assignedById","categoryId","companyId","ufCrm7Template","ufCrm7Executor"):
        if str(item.get(k) or 0)!=str(fields.get(k) or 0):
            raise ERROR("Изменилась привязка карточки Б24. Проверьте её вручную.",409)
    contacts=item.get("contactIds") or ([item["contactId"]] if item.get("contactId") else [])
    if [str(i) for i in contacts]!=[str(i) for i in fields.get("contactIds",[])]:
        raise ERROR("Проверьте выбранный контакт в Б24.",409)
    def norm(v):
        return str(v or "").replace("\r\n","\n").strip()
    for k in ("xmlId","ufCrm7Rcpt","ufCrm7Email","ufCrm7Subject","ufCrm7Mailbody","ufCrm7Intro"):
        if norm(item.get(k))!=norm(fields.get(k)):
            raise ERROR("В Б24 отличаются адресат, тема или текст. Перезапись остановлена.",409)
    if len(item.get("ufCrm7Attach") or [])<len(fields.get("ufCrm7Attach") or []):
        raise ERROR("Б24 не подтвердил все приложения. Проверьте карточку.",409)
    return item


def register(crm,row,files,ref,mark,*,lookup_only=False):
    """The only write here is an initial item.add. An ambiguous response is read back only."""
    fields=card_fields(crm.uid,row,files,ref)
    check=crm._call("crm.item.list",{"entityTypeId":ENTITY,"filter":{"xmlId":ref},
                    "select":["id","assignedById","xmlId","categoryId"]})
    found=check["result"]["items"]
    if (len(found)>1 or check.get("next") or any(r.get("xmlId")!=ref
            or str(r.get("assignedById"))!=str(crm.uid) for r in found)):
        raise ERROR("Внешний код письма требует сверки. Дубль не создан.",409)
    if found:
        key=identifier(found[0]["id"])
    else:
        if lookup_only:
            raise ERROR("Ожидаем подтверждение создания Б24. Повторно карточку не создаём.",409)
        crm.validate(row,allow_contact_only=True)
        if crm.guard:
            crm.guard()
        mark()
        response=crm._call("crm.item.add",{"entityTypeId":ENTITY,"fields":fields})
        key=identifier(response["result"]["item"]["id"])
    item=crm._call("crm.item.get",{"entityTypeId":ENTITY,"id":int(key)})["result"]["item"]
    if identifier(item["id"])!=key:
        raise ERROR("Б24 вернул другую карточку.",409)
    return _checked_card(item,fields)


def _signature(row):
    values=[row.get(k,"") for k in ("company","email","companyId","contactId","subject","body","document","intro")]
    return hashlib.sha256(json.dumps(values,ensure_ascii=False).encode()).hexdigest()


class Queue:
    """Local delivery ledger. Only newly saved personal drafts create a registration intent."""
    def __init__(self,path,office_state,authorize,connect):
        self.db=sqlite3.connect(path,timeout=10,check_same_thread=False)
        self.db.row_factory=sqlite3.Row
        self.office_state=Path(office_state)
        self.authorize,self.connect=authorize,connect
        self.lock=threading.RLock()
        self.wake=threading.Event()
        self.shutdown=threading.Event()
        self.thread=None
        self.delivery=None
        self.db.executescript("""
            PRAGMA foreign_keys=ON;
            PRAGMA secure_delete=ON;
            CREATE TABLE IF NOT EXISTS jobs (
                workspace TEXT NOT NULL, login TEXT NOT NULL, uid INTEGER NOT NULL,
                item TEXT NOT NULL, ref TEXT PRIMARY KEY, signature TEXT NOT NULL,
                label TEXT NOT NULL, created INTEGER NOT NULL, state TEXT NOT NULL,
                card TEXT, message TEXT, UNIQUE(workspace,item));
            CREATE INDEX IF NOT EXISTS ix_registration_queue ON jobs(state);
            CREATE TABLE IF NOT EXISTS files (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, content BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS job_files (
                ref TEXT NOT NULL REFERENCES jobs(ref), seq INTEGER NOT NULL,
                file TEXT NOT NULL REFERENCES files(id), PRIMARY KEY(ref,seq));
            CREATE INDEX IF NOT EXISTS ix_registration_files ON job_files(file);
        """)

    def submit(self,owner,work,data):
        rows,files,links=prepare(data.get("rows"),data.get("files"),data.get("links"))
        self.authorize(owner)
        payload=[(uuid.uuid4().hex,f["name"],base64.b64decode(f["data"],validate=True)) for f in files]
        # Reserve private ids before crossing the WSL boundary. Recovery is an exact
        # read of these ids, never an import of old drafts matching a subject or an email.
        ids=[uuid.uuid4().hex[:12] for _ in rows]
        refs=[external_id(owner[0],key,len(indices)) for key,indices in zip(ids,links)]
        with self.lock:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.executemany("INSERT INTO files VALUES (?,?,?)",payload)
                for row,item,ref,indices in zip(rows,ids,refs,links):
                    self.db.execute("""INSERT INTO jobs
                        (workspace,login,uid,item,ref,signature,label,created,state)
                        VALUES(?,?,?,?,?,?,?,?,'saving')""",
                        (*owner,item,ref,_signature(row),row["company"][:250],int(time.time())))
                    self.db.executemany("INSERT INTO job_files VALUES (?,?,?)",
                        [(ref,seq,payload[i][0]) for seq,i in enumerate(indices)])
            try:
                result=work(action="create",rows=rows,registrationIds=ids)
                if len(result["rows"])!=len(rows):
                    raise ERROR("Проверьте список сохранённых писем.",502)
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    self.db.execute("PRAGMA defer_foreign_keys=ON")
                    for receipt,ref,indices in zip(result["rows"],refs,links):
                        if receipt["state"]!="created":
                            self._forget(ref)
                            continue
                        # A worker already open during the upgrade may return its own random id.
                        item=receipt["id"]
                        actual=external_id(owner[0],item,len(indices))
                        self.db.execute("UPDATE jobs SET state='queued',item=?,ref=? WHERE ref=?",(item,actual,ref))
                        if actual!=ref:
                            self.db.execute("UPDATE job_files SET ref=? WHERE ref=?",(actual,ref))
                        receipt["registration"]="queued"
                    self._cleanup()
            finally:
                self.wake.set()
        return result

    def _forget(self,ref):
        self.db.execute("DELETE FROM job_files WHERE ref=?",(ref,))
        self.db.execute("DELETE FROM jobs WHERE ref=? AND state='saving'",(ref,))

    def _cleanup(self):
        self.db.execute("DELETE FROM files WHERE NOT EXISTS (SELECT 1 FROM job_files j WHERE j.file=files.id)")

    def _state(self,ref,state,message="",card=None,clear=False):
        with self.lock,self.db:
            self.db.execute("UPDATE jobs SET state=?,message=?,card=coalesce(?,card) WHERE ref=?",
                            (state,message,card,ref))
            if clear:
                self.db.execute("DELETE FROM job_files WHERE ref=?",(ref,))
                self._cleanup()

    def protected(self,workspace,item):
        with self.lock:
            return bool(self.db.execute("SELECT 1 FROM jobs WHERE workspace=? AND item=?",(workspace,item)).fetchone())

    def listing(self,owner,limit=100,offset=0,*,items=None):
        if items is not None and not items:
            return []
        extra=" AND item IN ("+",".join("?" for _ in items)+")" if items is not None else ""
        with self.lock:
            jobs=self.db.execute("""SELECT ref,item,card,label,state,message,created FROM jobs
                    WHERE workspace=? AND login=? AND uid=?"""+extra+" ORDER BY rowid DESC LIMIT ? OFFSET ?",
                    (*owner,*(items or []),limit,offset)).fetchall()
        if not jobs:
            return []
        try:
            results=json.loads(self.office_state.read_text(encoding="utf-8-sig")).get("sellbird",{})
        except (OSError,ValueError):
            results={}
        records=[]
        for job in jobs:
            record=dict(id=job["item"],letterId=job["card"] or "",company=job["label"],status=job["state"],
                        message=job["message"] or "",created=job["created"])
            info=results.get(job["ref"],{})
            if (job["state"]=="preparing" and job["card"] and str(info.get("item"))==job["card"]
                    and str(info.get("owner"))==str(owner[2])):
                record.update({k:info.get(k) for k in ("status","number","date","files")})
            records.append(record)
        return records

    def retry(self,owner,item):
        self.authorize(owner)
        with self.lock,self.db:
            updated=self.db.execute("""UPDATE jobs SET state=CASE WHEN state='error' THEN 'queued'
                    ELSE 'creating' END,message='' WHERE workspace=? AND login=? AND uid=? AND item=?
                    AND state IN ('uncertain','error')""",(*owner,item))
            if updated.rowcount!=1:
                raise ERROR("Письмо недоступно для повторной проверки.",409)
        self.wake.set()

    def _process(self,job):
        owner=(job["workspace"],job["login"],job["uid"])
        ref,item=job["ref"],job["item"]
        uncertain=job["state"]=="creating"
        def claim():
            nonlocal uncertain
            self._state(ref,"creating")
            uncertain=True
        try:
            crm=self.authorize(owner)
            crm.guard=lambda:self.authorize(owner)
            work=self.connect(owner)
            try:
                actual=work(action="one",id=item)
            except ValueError as exc:
                if job["state"]!="saving" or str(exc)!="Черновик недоступен или уже обработан.":
                    raise
                # The workspace transaction skipped this id (duplicate, blocked or rolled back).
                with self.lock,self.db:
                    self._forget(ref)
                    self._cleanup()
                return
            if actual.get("blocked") or _signature(actual)!=job["signature"]:
                raise ERROR("Содержимое или разрешение изменилось. Нужна проверка.",409)
            if actual["letterId"] and not uncertain:
                raise ERROR("Письмо уже связано с другой карточкой.",409)
            with self.lock:
                files=[dict(name=name,data=base64.b64encode(content).decode("ascii")) for name,content in
                       self.db.execute("""SELECT f.name,f.content FROM job_files j JOIN files f ON f.id=j.file
                                WHERE j.ref=? ORDER BY j.seq""",(ref,))]
            if external_id(owner[0],item,len(files))!=ref:
                raise ERROR("Не удалось подтвердить вложения.",409)
            row=letters.prepared([{k:actual[k] for k in ("company","email","companyId","contactId",
                                                         "subject","body","document","intro")}])[0]
            try:
                card=register(crm,row,files,ref,claim,lookup_only=uncertain)
            except ERROR as exc:
                if job["state"]=="creating" or not uncertain or exc.status!=502:
                    raise
                # The portal can finish a write and lose only its response. One immediate
                # read-back recovers it without asking the employee or adding a second card.
                self.authorize(owner)
                card=register(crm,row,files,ref,claim,lookup_only=True)
            key=identifier(card["id"])
            uncertain=True
            self._state(ref,"creating",card=key)
            if actual["letterId"] and actual["letterId"]!=key:
                raise ERROR("В Sellbird указана другая карточка.",409)
            if not actual["letterId"]:
                self.authorize(owner)
                work(action="update",id=item,revision=actual["revision"],rows=[row],letterId=key)
            self._state(ref,"preparing",card=key,clear=True)
        except Exception as exc:
            # Never include response bodies, attachment contents or access URLs in the log.
            logging.warning("Sellbird registration %s: %s",ref[-12:],type(exc).__name__)
            state="uncertain" if uncertain else "error"
            note=("Сверьте карточку Б24. Повтор проверит только существующую запись." if uncertain
                  else "Не удалось проверить письмо. Повторите позже.")
            if isinstance(exc,ERROR):
                note=str(exc)
            self._state(ref,state,note)

    def drain(self):
        while not self.shutdown.is_set():
            with self.lock:
                job=self.db.execute("SELECT * FROM jobs WHERE state IN ('saving','queued','creating') ORDER BY rowid LIMIT 1").fetchone()
            if job is None:
                return
            self._process(job)

    def start(self):
        def execute():
            while not self.shutdown.is_set():
                self.wake.wait()
                self.wake.clear()
                try:
                    self.drain()
                except Exception as exc:
                    logging.error("Sellbird registration queue: %s",type(exc).__name__)
        self.thread=threading.Thread(target=execute,name="sellbird-registration",daemon=True)
        self.thread.start()
        self.wake.set()

    def close(self):
        self.shutdown.set()
        self.wake.set()
        if self.delivery:
            self.delivery.close()
        if self.thread:
            self.thread.join(timeout=12)
            if self.thread.is_alive():
                return
        self.db.close()

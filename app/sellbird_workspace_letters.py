"""Private draft operations, loaded in the personal WSL worker, never the shared panel."""
import asyncio
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone

PAGE = 50
BLOCKED = {"opted_out", "bounced", "complaint", "unsubscribed", "not_interested"}


class Conflict(ValueError):
    pass


def _blocked(db, email, exclusions):
    domain = email.rpartition("@")[2]
    suffixes = {domain}
    while domain.count(".") > 1:
        domain = domain.partition(".")[2]
        suffixes.add(domain)
    if any(v.strip().lower().lstrip("@") in suffixes | {email} for v in exclusions):
        return True
    args = ",".join("?" for _ in suffixes)
    if db.execute(f"""SELECT 1 FROM suppressions WHERE (kind='address' AND value=?)
            OR (kind='domain' AND value IN ({args})) LIMIT 1""",(email,*suffixes)).fetchone():
        return True
    person = db.execute("SELECT status,email_status FROM prospects WHERE email=?",(email,)).fetchone()
    return bool(person and (person["status"] in BLOCKED or person["email_status"]=="invalid"))


def directory(db, query, offset):
    """Match names in Unicode rather than relying on SQLite's ASCII-only lower()."""
    q = query.strip().casefold()
    groups = {}
    for row in db.execute("SELECT id,name,industry FROM companies"):
        groups[row["id"]] = dict(id=row["id"],company=row["name"] or "", industry=row["industry"] or "",contacts=[])
    for p in db.execute("""SELECT id,company_id,email,company,first_name,last_name,title,industry,status,email_status
                           FROM prospects WHERE email!='' ORDER BY email"""):
        if p["status"] in BLOCKED or p["email_status"] == "invalid":
            continue
        name = (p["company"] or "").strip()
        key = p["company_id"] or ("name:"+name.casefold() if name else "contact:"+p["id"])
        group = groups.setdefault(key,dict(id=key,company=name,industry=p["industry"] or "",contacts=[]))
        group["contacts"].append(dict(first=p["first_name"] or "",last=p["last_name"] or "",
                                      email=p["email"],position=p["title"] or ""))
    def include(row):
        return (not q or q in row["company"].casefold() or
                any(q in val.casefold() for contact in row["contacts"] for val in contact.values()))
    items = sorted((v for v in groups.values() if include(v)),key=lambda g:(g["company"].casefold(),g["id"]))
    return {"items":items[offset:offset+PAGE],"total":len(items)}


def _metadata(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ttk_letter_documents(
        item TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, company TEXT NOT NULL,
        company_id TEXT NOT NULL, contact_id TEXT NOT NULL, document TEXT NOT NULL,
        intro TEXT NOT NULL, letter_id TEXT UNIQUE, updated TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS ttk_letter_fp ON ttk_letter_documents(fingerprint)")


def _record(db, key):
    row = db.execute("""SELECT o.id, o.to_email AS email, o.subject, o.body, o.updated_at,
                    coalesce(m.company,p.company,'') AS company, coalesce(m.company_id,'') AS companyId,
                    coalesce(m.contact_id,'') AS contactId, coalesce(m.letter_id,'') AS letterId,
                    coalesce(m.document,'') AS document, coalesce(m.intro,'') AS intro
               FROM outbox o LEFT JOIN prospects p ON p.id=o.prospect_id
               LEFT JOIN ttk_letter_documents m ON m.item=o.id
               WHERE o.id=? AND o.status='pending_review' AND o.kind='manual'""",(key,)).fetchone()
    if not row:
        raise Conflict("Черновик недоступен или уже обработан.")
    result = dict(row)
    result["revision"] = hashlib.sha256(json.dumps(result,sort_keys=True).encode()).hexdigest()
    return result


def one(db, key):
    _metadata(db)
    return _record(db,key)


def pending(db, offset):
    _metadata(db)
    where = "FROM outbox WHERE status='pending_review' AND kind='manual'"
    total = db.execute("SELECT count(*) "+where).fetchone()[0]
    ids = db.execute("SELECT id "+where+" ORDER BY created_at DESC,rowid DESC LIMIT ? OFFSET ?",(PAGE,offset))
    records = [_record(db,r[0]) for r in ids]
    return {"items":[{k:r[k] for k in ("id","company","subject","document","letterId","email")} for r in records],
            "total":total}


def _write(db, key, row, letter_id):
    db.execute("""INSERT INTO ttk_letter_documents
        (item,fingerprint,company,company_id,contact_id,document,intro,letter_id,updated)
        VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(item) DO UPDATE SET
          fingerprint=excluded.fingerprint, company=excluded.company,company_id=excluded.company_id,
          contact_id=excluded.contact_id,document=excluded.document,intro=excluded.intro,
          letter_id=excluded.letter_id,updated=excluded.updated""",
        (key,row["fingerprint"],row["company"],row["companyId"],row["contactId"],
         row["document"],row["intro"],letter_id or None,datetime.now(timezone.utc).isoformat()))


def create(db, rows, *, letter_id="", exclusions=(), registration_ids=None):
    """Insert native manual drafts and document metadata atomically. No approvals or jobs."""
    result = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        _metadata(db)
        for index,row in enumerate(rows):
            email = row["email"]
            if letter_id:
                existing = db.execute("SELECT item FROM ttk_letter_documents WHERE letter_id=?", (letter_id,)).fetchone()
                if existing:
                    result.append({"state":"linked","id":existing[0]})
                    continue
            if _blocked(db,email,exclusions):
                result.append({"state":"blocked"})
                continue
            existing = db.execute("""SELECT o.id FROM outbox o
                LEFT JOIN ttk_letter_documents m ON m.item=o.id
                WHERE o.to_email=? AND o.status='pending_review' AND o.kind='manual'
                  AND o.subject=? AND o.body=? AND coalesce(m.document,'')=? AND coalesce(m.intro,'')=?
                LIMIT 1""",(email,row["subject"],row["body"],row["document"],row["intro"])).fetchone()
            if existing:
                result.append({"state":"duplicate","id":existing[0]})
                continue
            prospect = db.execute("SELECT id FROM prospects WHERE email=?",(email,)).fetchone()
            if prospect:
                person = prospect[0]
            else:
                person = uuid.uuid4().hex[:12]
                db.execute("""INSERT INTO prospects
                      (id,email,company,first_name,last_name,title,industry,source)
                      VALUES(?,?,?,?,?,?,?,'manual')""",
                    (person,email,row["company"],row["first"],row["last"],row["position"],row["industry"]))
            key = registration_ids[index] if registration_ids else uuid.uuid4().hex[:12]
            now = datetime.now(timezone.utc).isoformat()
            db.execute("""INSERT INTO outbox
                   (id,kind,campaign_id,prospect_id,to_email,subject,body,status,send_at,provider,created_at,updated_at)
                   VALUES(?,'manual',?,?,?,?,?,'pending_review',?,'smtp',?,?)""",
                   (key,"manual-"+uuid.uuid4().hex,person,email,row["subject"],row["body"],now,now,now))
            _write(db,key,row,letter_id)
            result.append({"state":"created","id":key})
    return result


def update(db, key, revision, row, letter_id="", *, exclusions=()):
    """Recipient is immutable. A processed, moved or concurrently edited draft is never replaced."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        _metadata(db)
        before = _record(db,key)
        if before["revision"] != revision or before["email"].lower() != row["email"]:
            raise Conflict("Черновик или адрес изменился. Откройте сравнение заново.")
        if before["letterId"] and before["letterId"] != letter_id:
            raise Conflict("Черновик уже связан с другой карточкой.")
        if _blocked(db,row["email"],exclusions):
            raise Conflict("Для этого адреса действует отказ от писем.")
        if letter_id and db.execute("SELECT 1 FROM ttk_letter_documents WHERE letter_id=? AND item<>?",
                                    (letter_id,key)).fetchone():
            raise Conflict("У этой карточки уже есть связанный черновик.")
        db.execute("""UPDATE outbox SET subject=?,body=?,updated_at=?
                    WHERE id=? AND status='pending_review' AND kind='manual'""",
                   (row["subject"],row["body"],datetime.now(timezone.utc).isoformat(),key))
        _write(db,key,row,letter_id)
        return _record(db,key)


def _receipt(db, request):
    """Mark one manual draft after confirmed SMTP acceptance. No sender runs here."""
    key, letter = request.get("id"), request.get("letterId")
    mid, stamp = request.get("messageId"), request.get("sentAt")
    if (not re.fullmatch(r"[1-9]\d{0,15}",str(letter))
            or not isinstance(mid, str) or not re.fullmatch(r"<[\w.-]+@transtehcom\.ru>",mid)
            or not isinstance(stamp,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d",stamp)):
        raise Conflict("Не удалось проверить подтверждение почтового сервера.")
    sent = datetime.fromisoformat(stamp).astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    with db:
        db.execute("BEGIN IMMEDIATE")
        found = db.execute("""SELECT o.status, o.message_id FROM outbox o JOIN ttk_letter_documents d ON d.item=o.id
                            WHERE o.id=? AND d.letter_id=? AND o.kind='manual'""",(key,str(letter))).fetchone()
        if not found:
            raise Conflict("Нет связанного письма Sellbird.")
        if found["status"]=="sent" and found["message_id"]==mid:
            return {"ok":True}
        if _record(db,key)["revision"]!=request.get("revision"):
            raise Conflict("Черновик изменился после проверки.")
        db.execute("""UPDATE outbox SET status='sent', sent_at=?, updated_at=?, provider='smtp',
                   message_id=?, thread_ref=?, approved_by='human', error=''
                   WHERE id=? AND kind='manual' AND status='pending_review'""",(sent,sent,mid,mid,key))
        db.execute("""UPDATE prospects SET status='contacted' WHERE id=(SELECT prospect_id FROM outbox WHERE id=?)
                      AND status IN ('new','queued')""",(key,))
    return {"ok":True}


def execute(db, request, exclusions=()):
    action=request.get("action")
    offset=request.get("offset",0)
    if type(offset) is not int or not 0 <= offset <= 1000000:
        raise Conflict("Укажите страницу списка.")
    if action == "directory":
        return directory(db,request.get("query",""),offset)
    if action == "pending":
        return pending(db,offset)
    if action == "linked":
        _metadata(db)
        row=db.execute("SELECT item FROM ttk_letter_documents WHERE letter_id=?", (request["letterId"],)).fetchone()
        return {"id":row[0] if row else ""}
    if action=="mail-receipt":
        return _receipt(db,request)
    if action in ("one","mail-check"):
        result=one(db,request["id"])
        result["blocked"]=_blocked(db,result["email"],exclusions)
        if action=="mail-check":
            paused=db.execute("SELECT value FROM settings WHERE key='sending_paused'").fetchone()
            if paused and paused[0]:
                raise Conflict("Отправка приостановлена в Sellbird.")
            if not result["letterId"] or result["blocked"]:
                raise Conflict("Письмо не связано с Б24 или для получателя действует запрет.")
            target=db.execute("""SELECT p.email FROM prospects p JOIN outbox o ON o.prospect_id=p.id
                               WHERE o.id=?""",(request["id"],)).fetchone()
            if not target or target[0].strip().lower()!=result["email"].strip().lower():
                raise Conflict("Почта адресата изменилась в Sellbird.")
        return result
    if action not in ("create","update"):
        raise Conflict("Действие недоступно.")
    rows=request.get("rows")
    letter=request.get("letterId","")
    if (not isinstance(rows,list) or not 1<=len(rows)<=100 or
            ((action=="update" or letter) and len(rows)!=1)
            or (letter and not re.fullmatch(r"[1-9]\d{0,15}",letter))):
        raise Conflict("Проверьте список черновиков.")
    allowed={"company","first","last","middle","industry","position","email","companyId","contactId",
             "letterId","document","intro","subject","body","fingerprint"}
    for row in rows:
        if not isinstance(row,dict) or set(row)!=allowed or not all(isinstance(v,str) for v in row.values()):
            raise Conflict("Проверьте данные письма.")
    if action=="create":
        ids=request.get("registrationIds")
        if ids is not None and (letter or not isinstance(ids,list) or len(ids)!=len(rows) or
                any(not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{12}",key) for key in ids)
                or len(set(ids))!=len(ids)):
            raise Conflict("Не удалось проверить идентификаторы писем.")
        return {"rows":create(db,rows,letter_id=letter,exclusions=exclusions,registration_ids=ids)}
    return update(db,request["id"],request["revision"],rows[0],letter,exclusions=exclusions)


def add_routes(router, dash, root):
    from pathlib import Path
    from fastapi import HTTPException, Request
    from sellbird.config import load_config
    from sellbird.gate import do_not_contact_match, pre_send_check

    def process(path, payload):
        if path != (root/"data"/"sellbird.db").resolve() or root not in path.parents:
            raise Conflict("База личного кабинета недоступна.")
        exclusions=[]
        if payload.get("action") in ("create","update","one","mail-check"):
            entries=load_config(str(root/"sellbird.yaml")).compliance.do_not_contact
            exclusions=list(entries)
            for row in payload.get("rows",[]):
                if do_not_contact_match(row.get("email",""),entries):
                    exclusions.append(row["email"])
        with closing(sqlite3.connect(path.as_uri()+"?mode=rw",uri=True,timeout=10)) as db:
            db.row_factory=sqlite3.Row
            result=execute(db,payload,exclusions)
            if payload.get("action")=="mail-check":
                body=result["body"]+payload.get("tail","")
                if not pre_send_check(result["email"],result["subject"],body,kind="manual",do_not_contact=exclusions):
                    raise Conflict("Правила отправки Sellbird не пропустили письмо. Проверьте адрес, текст и ссылки.")
            return result

    @router.post("/api/personal/letterbook")
    async def letterbook(request: Request):
        if request.headers.get("X-KPI-Letterbook")!="drafts-v1":
            raise HTTPException(403,"Управление через дашборд.")
        try:
            state=dash._state()
            await state.init_db()
            return await asyncio.to_thread(process,Path(state.db_path).resolve(),await request.json())
        except Conflict as exc:
            raise HTTPException(409,str(exc)) from None
        except Exception:
            raise HTTPException(503,"Хранилище черновиков временно недоступно.") from None

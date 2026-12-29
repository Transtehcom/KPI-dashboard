"""User-confirmed, personal delivery of already registered Sellbird letters."""
import concurrent.futures
import datetime as dt
import json
import logging
import re
import secrets
import threading
import time
import uuid

from . import mail_credentials, sellbird_mail as mail, sellbird_registration as registry
from .sellbird_bitrix import CATEGORY, ENTITY, FLAGS
from .sellbird_letters import LetterError, text

CLOSED = "DT1050_13:SUCCESS"
ROUTES = {"mailbox": (), "mail-connect": ("address","password","signature","revision"),
          "mail-disconnect": ("revision",), "mail-review": ("ids",),
          "mail-confirm": ("ticket","confirmed"), "mail-reconcile": ("id",)}


def enabled(config):
    return registry.enabled(config) and config["sellbird_registration"].get("delivery") is True


class PrivateCredentials:
    """Keep SMTP-only credentials outside both workmail import and WSL."""
    @staticmethod
    def key(box):
        return {"login":"sellbird-smtp-"+box["workspace"]+"-"+box["revision"],"mailbox":box["address"]}

    def write(self,box,password):
        mail_credentials.credential(self.key(box),password)

    def read(self,box):
        return mail_credentials.credential(self.key(box))

    def forget(self,box):
        mail_credentials.forget_credential(self.key(box))


def _session_ids(ids):
    if (not isinstance(ids,list) or not 1<=len(ids)<=100 or
            any(not isinstance(i,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",i) for i in ids)
            or len(set(ids))!=len(ids)):
        raise LetterError("Выберите от 1 до 100 разных писем.")
    return ids


def _card(crm,key):
    card=crm._call("crm.item.get",{"entityTypeId":ENTITY,"id":int(key)})["result"]["item"]
    if (str(card.get("id"))!=str(key) or str(card.get("assignedById"))!=str(crm.uid)
            or str(card.get("categoryId"))!=str(CATEGORY)):
        raise LetterError("Карточка письма не принадлежит вашему кабинету.",403)
    return card


def _timestamp(value):
    return int(dt.datetime.fromisoformat(str(value)).timestamp())


class Delivery:
    """Only a successful live confirmation starts a batch. No automatic replay on restart."""
    def __init__(self,queue,*,secrets_store=None,launch=None):
        self.q=queue
        self.db=queue.db
        self.vault=secrets_store or PrivateCredentials()
        self.pool=None if launch else concurrent.futures.ThreadPoolExecutor(max_workers=3,thread_name_prefix="sellbird-mail")
        self.launch=launch or self.pool.submit
        self.stopped=threading.Event()
        self.tickets={}
        self.locks=[threading.RLock() for _ in range(64)]
        self.failures={}
        with queue.lock,self.db:
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS senders(
                    workspace TEXT PRIMARY KEY, login TEXT NOT NULL, uid INTEGER NOT NULL,
                    address TEXT NOT NULL UNIQUE, revision TEXT NOT NULL, signature TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS delivery(
                    ref TEXT PRIMARY KEY REFERENCES jobs(ref), state TEXT NOT NULL,
                    sender TEXT NOT NULL, snapshot TEXT NOT NULL, message_id TEXT,
                    accepted TEXT, note TEXT NOT NULL DEFAULT '');
                UPDATE delivery SET state='uncertain',note='Ответ сервера потерян. Проверьте отправку.'
                    WHERE state='sending';
                UPDATE delivery SET state='failed',note='Работа прервалась до отправки. Проверьте письмо заново.'
                    WHERE state='selected';
            """)

    def close(self):
        self.stopped.set()
        if self.pool:
            self.pool.shutdown(wait=True,cancel_futures=True)

    def _lock(self,owner):
        return self.locks[hash(owner[0])%len(self.locks)]

    def _box(self,owner):
        with self.q.lock:
            row=self.db.execute("SELECT * FROM senders WHERE workspace=? AND login=? AND uid=?",owner).fetchone()
            return dict(row) if row else None

    def _sender(self,owner,crm):
        box=self._box(owner)
        if not box or mail.sender_address(crm)!=box["address"]:
            raise LetterError("Подключите свой действующий адрес Б24 в разделе «Мой ящик».",409)
        return box

    def _mailbox(self,owner,crm,guard,action,data):
        with self._lock(owner):
            old=self._box(owner)
            if action!="mailbox" and (old or {}).get("revision")!=data.get("revision"):
                raise LetterError("Ящик изменился. Откройте настройки заново.",409)
            if action=="mail-disconnect":
                if not old:
                    raise LetterError("Ящик уже отключён.",409)
                guard()
                self.vault.forget(old)
                with self.q.lock,self.db:
                    self.db.execute("DELETE FROM senders WHERE workspace=? AND revision=?",(owner[0],old["revision"]))
                return {"connected":False,"address":old["address"]}
            address=mail.sender_address(crm)
            if action=="mail-connect":
                password=data.get("password")
                if data.get("address")!=address:
                    raise LetterError("Выберите свой текущий адрес из Б24.",403)
                if (not isinstance(password,str) or not 1<=len(password)<=256 or
                        not password.isascii() or not password.isprintable() or not password.strip()):
                    raise LetterError("Введите пароль приложения VK WorkSpace.")
                signature=text(data.get("signature",""),1500,"Подпись",optional=True).strip()
                attempts=[t for t in self.failures.get(owner,[]) if time.monotonic()-t<300]
                if len(attempts)>=5:
                    raise LetterError("Слишком много попыток. Повторите через пять минут.",429)
                self.failures[owner]=attempts+[time.monotonic()]
                with mail.connection(address,password):
                    pass
                self.failures.pop(owner,None)
                guard()
                box=dict(workspace=owner[0],address=address,revision=uuid.uuid4().hex,signature=signature)
                self.vault.write(box,password)
                try:
                    with self.q.lock,self.db:
                        if self.db.execute("SELECT 1 FROM senders WHERE (address=? AND workspace!=?) OR "
                                           "(workspace=? AND (login!=? OR uid!=?))",
                                           (address,owner[0],*owner)).fetchone():
                            raise LetterError("Проверьте привязку ящика с администратором.",409)
                        self.db.execute("""INSERT INTO senders VALUES(?,?,?,?,?,?)
                            ON CONFLICT(workspace) DO UPDATE SET address=excluded.address,
                            revision=excluded.revision,signature=excluded.signature""",
                                        (*owner,address,box["revision"],signature))
                except Exception:
                    self.vault.forget(box)
                    raise
                if old:
                    self.vault.forget(old)
                old=box
            return dict(address=address,connected=bool(old and old["address"]==address),
                        revision=old["revision"] if old else None,signature=old["signature"] if old else "")

    def decorate(self,owner,rows):
        ids=[r["id"] for r in rows]
        if not ids:
            return
        with self.q.lock:
            sql="""SELECT j.item,d.state,d.sender,d.note,d.accepted FROM delivery d JOIN jobs j ON j.ref=d.ref
                   WHERE j.workspace=? AND j.login=? AND j.uid=? AND j.item IN ("""+",".join("?"*len(ids))+")"
            statuses={r["item"]:dict(r) for r in self.db.execute(sql,(*owner,*ids))}
        for r in rows:
            if r["id"] in statuses:
                r["delivery"]=statuses[r["id"]]

    def _ready(self,owner,ids):
        rows=self.q.listing(owner,items=ids)
        self.decorate(owner,rows)
        ready={r["id"]:r for r in rows if r.get("status")=="ready" and r.get("number")
               and r.get("delivery",{}).get("state") in (None,"failed")}
        if set(ready)!=set(ids):
            raise LetterError("Доступны только ваши готовые письма без отправки. Обновите список.",409)
        return ready

    def _local(self,owner,work,box,item):
        tail="\n\n"+box["signature"] if box["signature"] else ""
        draft=work(action="mail-check",id=item,tail=tail)
        with self.q.lock:
            job=self.db.execute("SELECT * FROM jobs WHERE workspace=? AND login=? AND uid=? AND item=?",
                                (*owner,item)).fetchone()
        if (not job or job["state"]!="preparing" or not job["card"] or draft.get("blocked")
                or draft["id"]!=item or draft["letterId"]!=job["card"]
                or registry._signature(draft)!=job["signature"]):
            raise LetterError("Письмо или его получатель изменились. Проверьте исходящие.",409)
        return job,draft,tail

    @staticmethod
    def _verify(crm,box,job,draft,entry,card):
        registry._checked_card(card,registry.card_fields(crm.uid,draft,[],job["ref"]))
        if (str(card.get("ufCrm7Outnum"))!=entry["number"] or str(card.get("ufCrm7Outdate"))[:10]!=entry["date"]
                or (card.get("ufCrm7Senderemail") or "").strip().lower() not in ("",box["address"])
                or any(card.get(k) not in (False,None,"","0",0,"N") for k in FLAGS)):
            raise LetterError("В Б24 изменились реквизиты или способ отправки.",409)
        ids=mail.file_ids(card)
        if len(ids)!=int(entry["files"])+1:
            raise LetterError("Изменился состав приложений. Проверьте карточку Б24.",409)
        return dict(ref=job["ref"],id=job["item"],letterId=job["card"],number=entry["number"],
                    date=entry["date"],files=int(entry["files"]),file_ids=ids,revision=draft["revision"])

    def _review(self,owner,session,name,guard,data):
        ids=_session_ids(data.get("ids"))
        ready=self._ready(owner,ids)
        crm=self.q.authorize(owner)
        box=self._sender(owner,crm)
        work=self.q.connect(owner)
        items=[]
        snapshots=[]
        for item in ids:
            guard()
            job,draft,tail=self._local(owner,work,box,item)
            card=_card(crm,job["card"])
            snapshot=self._verify(crm,box,job,draft,ready[item],card)
            snapshots.append(snapshot)
            items.append(dict(id=item,company=draft["company"],address=draft["email"],letterId=job["card"],
                              subject=draft["subject"],body=draft["body"]+tail,number=snapshot["number"],
                              files=snapshot["files"]))
        guard()
        token=secrets.token_urlsafe(24)
        with self.q.lock:
            now=time.monotonic()
            self.tickets={key:v for key,v in self.tickets.items() if v[0]>now}
            if len(self.tickets)>=256:
                self.tickets.pop(next(iter(self.tickets)))
            self.tickets[token]=(now+600,owner,session,box["revision"],snapshots,name)
        return dict(ticket=token,items=items,sender=box["address"],name=name)

    def handle(self,action,owner,session,name,guard,data):
        if self.stopped.is_set() or action not in ROUTES or set(data)-set(ROUTES[action]):
            raise LetterError("Действие недоступно.",403)
        guard()
        crm=self.q.authorize(owner)
        if action in ("mailbox","mail-connect","mail-disconnect"):
            return self._mailbox(owner,crm,guard,action,data)
        if action=="mail-review":
            return self._review(owner,session,name,guard,data)
        if action=="mail-confirm":
            return self._confirm(owner,session,guard,data)
        if action=="mail-reconcile":
            item=_session_ids([data.get("id")])[0]
            with self._lock(owner):
                self._reconcile(owner,item,guard)
            return {"ok":True}
        raise LetterError("Действие недоступно.",403)

    def _confirm(self,owner,session,guard,data):
        token=data.get("ticket")
        if not isinstance(token,str) or data.get("confirmed") is not True:
            raise LetterError("Сначала проверьте письма и подтвердите отправку.",409)
        with self.q.lock:
            preview=self.tickets.get(token)
            if not preview or preview[0]<=time.monotonic() or preview[1:3]!=(owner,session):
                raise LetterError("Проверка устарела. Сверьте письма заново.",409)
            del self.tickets[token]
        _,_,_,revision,snapshots,name=preview
        ids=[s["id"] for s in snapshots]
        guard()
        with self._lock(owner):
            box=self._box(owner)
            if not box or revision!=box["revision"]:
                raise LetterError("Подключение изменилось. Проверьте ящик.",409)
            self._ready(owner,ids)
            with self.q.lock,self.db:
                self.db.execute("BEGIN IMMEDIATE")
                for snap in snapshots:
                    cur=self.db.execute("""INSERT INTO delivery(ref,state,sender,snapshot) VALUES(?,'selected',?,?)
                          ON CONFLICT(ref) DO UPDATE SET state='selected',sender=excluded.sender,
                          snapshot=excluded.snapshot,note='',message_id=NULL,accepted=NULL
                          WHERE delivery.state='failed'""",
                          (snap["ref"],box["address"],json.dumps(snap)))
                    if cur.rowcount!=1:
                        raise LetterError("Отправка уже зарегистрирована. Обновите список.",409)
        try:
            self.launch(lambda:self._run(owner,guard,revision,name,snapshots))
        except Exception:
            for snap in snapshots:
                self._failure(snap["ref"],"Не удалось запустить отправку.")
            raise LetterError("Не удалось запустить отправку.",503) from None
        return {"selected":len(ids)}

    def _failure(self,ref,message):
        with self.q.lock,self.db:
            self.db.execute("""UPDATE delivery SET state='failed',note=?
                            WHERE ref=? AND state='selected'""",(message,ref))
            self.db.execute("""UPDATE delivery SET state='uncertain',note='Подтверждение потеряно. Проверьте почту перед повтором.'
                            WHERE ref=? AND state='sending'""",(ref,))

    def _run(self,owner,guard,revision,name,snapshots):
        for snap in snapshots:
            try:
                with self._lock(owner):
                    if self.stopped.is_set():
                        raise LetterError("Отправка прервана до передачи письма.")
                    self._deliver(owner,guard,revision,name,snap)
            except Exception as exc:
                # SMTP failures after DATA and status-update failures are not eligible for retries.
                logging.warning("Sellbird delivery %s: %s",snap["ref"][-12:],type(exc).__name__)
                note=str(exc) if isinstance(exc,LetterError) else "Проверьте ящик, карточку и разрешение на отправку."
                self._failure(snap["ref"],note)

    def _deliver(self,owner,guard,revision,name,snap):
        guard()
        crm=self.q.authorize(owner)
        box=self._sender(owner,crm)
        if box["revision"]!=revision:
            raise LetterError("Ящик изменился. Подтвердите отправку заново.",409)
        work=self.q.connect(owner)
        job,draft,tail=self._local(owner,work,box,snap["id"])
        card=_card(crm,job["card"])
        if self._verify(crm,box,job,draft,snap,card)!=snap:
            raise LetterError("Письмо или вложения изменились. Проверьте заново.",409)
        if draft.get("companyId") or draft.get("contactId"):
            crm.validate(draft,allow_contact_only=True)
        files=mail.downloads(crm,card)
        if len(files)!=len(snap["file_ids"]):
            raise LetterError("Б24 передал неполный комплект файлов.",409)
        message=mail.compose(box["address"],name,draft["email"],draft["subject"],draft["body"]+tail,files)
        del files
        with mail.connection(box["address"],self.vault.read(box)) as client:
            # The files may have taken time to download. Recheck both ends before committing DATA.
            guard()
            job,draft,_=self._local(owner,work,box,snap["id"])
            if self._verify(crm,box,job,draft,snap,_card(crm,job["card"]))!=snap:
                raise LetterError("Письмо изменилось. Обновите список и проверьте заново.",409)
            self.q.authorize(owner)
            guard()
            if self.stopped.is_set():
                raise LetterError("Отправка остановлена до передачи письма.",409)
            with self.q.lock,self.db:
                claimed=self.db.execute("""UPDATE delivery SET state='sending',message_id=?
                          WHERE ref=? AND state='selected' AND snapshot=?""",
                          (str(message["Message-ID"]),snap["ref"],json.dumps(snap)))
                if claimed.rowcount!=1:
                    return
            try:
                mail.submit(client,message)
            except LetterError as exc:
                # Explicit negative SMTP reply. A second attempt always requires a fresh review.
                with self.q.lock,self.db:
                    self.db.execute("UPDATE delivery SET state='failed',note=? WHERE ref=? AND state='sending'",
                                    (str(exc),snap["ref"]))
                return
            accepted=dt.datetime.now().astimezone().isoformat(timespec="seconds")
            with self.q.lock,self.db:
                self.db.execute("""UPDATE delivery SET state='accepted',accepted=?,
                                note='Принято почтой. Сверяем статусы в Sellbird и Б24.' WHERE ref=?""",
                                (accepted,snap["ref"]))
        self._reconcile(owner,snap["id"],guard)

    def _reconcile(self,owner,item,guard):
        """Only reconcile a durable receipt. This method has no path to SMTP."""
        with self.q.lock:
            receipt=self.db.execute("""SELECT d.*,j.item,j.card FROM delivery d JOIN jobs j ON j.ref=d.ref
                   WHERE j.workspace=? AND j.login=? AND j.uid=? AND j.item=? AND d.state='accepted'""",
                   (*owner,item)).fetchone()
        if not receipt:
            raise LetterError("Нет подтверждения приёма почтовым сервером.",409)
        snap=json.loads(receipt["snapshot"])
        failed=False
        try:
            guard()
            crm=self.q.authorize(owner)
            crm.guard=guard
            card=_card(crm,receipt["card"])
            if (card.get("xmlId")!=snap["ref"] or str(card.get("ufCrm7Outnum"))!=snap["number"]
                    or mail.file_ids(card)!=snap["file_ids"]):
                raise LetterError("Связь с письмом изменилась.",409)
            if card["stageId"]==registry.STAGE and not any(card.get(k) for k in (
                    "ufCrm7Mode","ufCrm7Sendway","ufCrm7Sentat")):
                # Intentionally bypass the intermediate robot stage for a mail already submitted.
                guard()
                crm._call("crm.item.update",{"entityTypeId":ENTITY,"id":int(receipt["card"]),
                          "fields":dict(ufCrm7Sentat=receipt["accepted"],ufCrm7Senderemail=receipt["sender"],
                                        stageId=CLOSED)})
                card=_card(crm,receipt["card"])
            if (card["stageId"]!=CLOSED or card.get("ufCrm7Senderemail")!=receipt["sender"]
                    or _timestamp(card.get("ufCrm7Sentat"))!=_timestamp(receipt["accepted"])):
                raise LetterError("Б24 не подтвердил закрытие карточки.",409)
        except Exception as exc:
            logging.warning("Sellbird receipt CRM %s: %s",snap["ref"][-12:],type(exc).__name__)
            failed=True
        try:
            guard()
            result=self.q.connect(owner)(action="mail-receipt",id=item,letterId=snap["letterId"],
                    revision=snap["revision"],messageId=receipt["message_id"],sentAt=receipt["accepted"])
            failed=failed or not result.get("ok")
        except Exception as exc:
            logging.warning("Sellbird receipt workspace %s: %s",snap["ref"][-12:],type(exc).__name__)
            failed=True
        note="Почта приняла письмо. Повторите только обновление статуса." if failed else ""
        with self.q.lock,self.db:
            self.db.execute("UPDATE delivery SET state=?,note=? WHERE ref=? AND state='accepted'",
                            ("accepted" if failed else "sent",note,snap["ref"]))
        if failed:
            raise LetterError(note,409)

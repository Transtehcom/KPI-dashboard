"""Manual comparison and two-way synchronization of draft content only."""
import hashlib
import secrets
import time

from . import sellbird_letters as letters
from .sellbird_bitrix import identifier

LetterError = letters.LetterError
DATA = ("subject", "body", "intro", "document")
DISPLAY = ("id", "email", "company", *DATA)
LIFETIME = 600


def clean(row):
    return letters.prepared([{k:row.get(k,"") for k in (*DATA,"email","company","companyId","contactId")}])[0]


def public(row):
    return {k:row[k] for k in DISPLAY} if row else None


class Exchange:
    def __init__(self, app, crm, work, workspace, session, guard):
        self.app, self.crm, self.work, self.guard = app, crm, work, guard
        self.owner = (workspace,crm.uid,hashlib.sha256(session.encode()).hexdigest())
        self.crm.guard = guard
        with app.lock:
            if not hasattr(app,"sellbird_confirmations"):
                app.sellbird_confirmations={}
            self.tickets=app.sellbird_confirmations

    def _read(self,direction,local_id,remote_id):
        if direction not in ("push","pull") or (direction=="push" and not local_id):
            raise LetterError("Выберите направление обмена и черновик.")
        if direction == "pull" and not local_id and remote_id:
            local_id = self.work(action="linked",letterId=identifier(remote_id))["id"]
        local = self.work(action="one",id=local_id) if local_id else None
        if local:
            if local["blocked"]:
                raise LetterError("Для адресата действует отказ от писем.",409)
            if remote_id and remote_id!=local["letterId"]:
                raise LetterError("Нельзя подменить связанную карточку Б24.",409)
            remote_id = local["letterId"]
        if direction=="pull" and not remote_id:
            raise LetterError("Выберите свой черновик Б24.")
        remote = self.crm.read(remote_id) if remote_id else None
        if local and remote and any(local[k]!=remote[k] for k in ("email","companyId","contactId")):
            raise LetterError("В карточке изменился адресат. Перед обменом сверьте компанию, контакт и email.",409)
        source = local if direction=="push" else remote
        if not source.get("document") or not source["body"].strip() or not source["subject"].strip():
            raise LetterError("Заполните бланк, тему и текст email в исходном черновике.",409)
        if direction=="push":
            self.crm.validate(source)
        elif source["document"] not in self.crm.forms():
            raise LetterError("Выберите действующий шаблон в Б24.",409)
        row=clean(source)
        self.guard()
        return local, remote, row

    def compare(self,direction,local_id,remote_id):
        local,remote,_=self._read(direction,local_id,remote_id)
        same=bool(local and remote and all(local[k]==remote[k] for k in DATA))
        token=None
        if not same:
            token=secrets.token_urlsafe(24)
            now=time.monotonic()
            with self.app.lock:
                for key in list(self.tickets):
                    if self.tickets[key][1]<=now:
                        del self.tickets[key]
                if len(self.tickets)>=512:
                    self.tickets.pop(next(iter(self.tickets)))
                self.tickets[token]=(self.owner,now+LIFETIME,direction,local_id,remote_id,
                                     local and local["revision"],remote and remote["revision"])
        return dict(ticket=token, same=same, direction=direction,local=public(local),remote=public(remote),
                    unbound=bool(local and not remote and not local.get("companyId")))

    def confirm(self,ticket,confirmed):
        if confirmed is not True or not isinstance(ticket,str):
            raise LetterError("Подтвердите изменения после сравнения.",409)
        with self.app.lock:
            entry=self.tickets.get(ticket)
            if not entry or entry[0]!=self.owner or entry[1]<=time.monotonic():
                raise LetterError("Сравнение устарело. Откройте его заново.",409)
            del self.tickets[ticket]
        _,_,direction,local_id,remote_id,revision,remote_revision=entry
        local,remote,row=self._read(direction,local_id,remote_id)
        if (local and local["revision"])!=revision or (remote and remote["revision"])!=remote_revision:
            raise LetterError("За время проверки письмо изменилось. Сравните версии ещё раз.",409)
        if direction=="pull" and not local:
            created=self.work(action="create",rows=[row],letterId=remote["id"])["rows"][0]
            if created["state"]!="created":
                if created["state"]=="blocked":
                    raise LetterError("Для адресата действует отказ от писем.",409)
                raise LetterError("Эта карточка или её копия уже есть в Sellbird. Откройте свои черновики.",409)
            return dict(id=created["id"],letterId=remote["id"])
        if direction=="push":
            if remote:
                remote=self.crm.update(local,remote)
            else:
                ref="sb-"+hashlib.sha256((self.owner[0]+":"+local_id).encode()).hexdigest()[:32]
                remote=self.crm.create(local,ref)
            if any(local[k]!=remote[k] for k in (*DATA,"email","companyId","contactId")):
                raise LetterError("Б24 вернул отличающиеся данные. Проверьте карточку № "+remote["id"]+" перед повтором.",409)
            self.guard()
            if local["letterId"]:
                return dict(id=local_id,letterId=remote["id"])
        saved=self.work(action="update",id=local["id"],revision=revision,rows=[row],letterId=remote["id"])
        return dict(id=saved["id"],letterId=saved["letterId"])

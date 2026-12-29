"""Helper for the existing letters_autofill process. Installed beside it without dashboard imports."""
import base64
import datetime as dt
import re


TAG = re.compile(r"sbr1-[a-f0-9]{32}-(\d{1,2})")


def marked(item):
    return bool(TAG.fullmatch(str(item.get("xmlId") or "")) and str(item.get("categoryId"))=="13")


def eligible(w,item):
    return (marked(item) and item.get("stageId")==w.STAGE_TO_SEND
            and all(w.empty(item.get(k)) for k in (w.F["mode"],"ufCrm7Sendway","ufCrm7Sentat")))


def _ids(w,item):
    attachments=item.get(w.F["attach"]) or []
    ids=[a["id"] for a in attachments if isinstance(a,dict) and a.get("id")]
    if len(set(map(str,ids)))!=len(attachments):
        raise ValueError("Не удалось проверить приложения Б24")
    return ids


def applications(w,bx,item,tpl):
    """Keep uploaded IDs when appending one template file at a time, even across a lost reply."""
    names=w.ATTACH_BY_TEMPLATE.get(tpl,[])
    if not names:
        return
    expected=int(TAG.fullmatch(item["xmlId"])[1])
    key=str(item["id"])
    ids=_ids(w,item)
    if len(ids)<expected:
        raise ValueError("Не все файлы Sellbird в Б24")
    state=w.load_state()
    done=state.get("attached",{})
    saved=done.get(key,{})
    if saved.get("names")==names and set(saved["ids"]).issubset(ids):
        return
    progress=state.get("sellbird_uploads",{})
    prior=progress.get(key)
    if prior:
        if prior["names"]!=names or not set(prior["ids"]).issubset(ids):
            raise ValueError("Б24: приложения изменены во время оформления")
        n=prior["index"]+len(ids)-len(prior["ids"])
        if n not in (prior["index"],prior["index"]+1):
            raise ValueError("Б24: нужно сверить приложения")
    elif saved or len(ids)!=expected:
        raise ValueError("Б24: состав приложений изменён")
    else:
        n=0
    for index in range(n,len(names)):
        name=names[index]
        content=base64.b64encode((w.ATTACH_DIR/name).read_bytes()).decode("ascii")
        progress[key]=dict(names=names,index=index,ids=ids)
        w.save_state(sellbird_uploads=progress)
        args={"entityTypeId":w.ENTITY,"id":item["id"]}
        bx.call("crm.item.update",dict(args,fields={w.F["attach"]:[{"id":i} for i in ids]+[[name,content]]}))
        fresh=bx.call("crm.item.get",args)["item"]
        current=_ids(w,fresh)
        if len(current)!=len(ids)+1 or not set(ids).issubset(current):
            raise ValueError("Не удалось подтвердить добавление приложения")
        ids=current
    done[key]=dict(names=names,ids=ids)
    progress.pop(key,None)
    w.save_state(attached=done,sellbird_uploads=progress)


def report(w,item,status,number=None,date=None):
    entries=w.load_state().get("sellbird",{})
    ref=item["xmlId"]
    info=dict(status=status,item=str(item["id"]),owner=str(item["assignedById"]),
              number=str(number or item.get(w.F["num"]) or ""),
              date=str(date or item.get(w.F["date"]) or "")[:10],
              files=len(item.get(w.F["attach"]) or []))
    if entries.get(ref)!=info:
        entries[ref]=info
        w.save_state(sellbird=entries)


def process(w,bx,item,crm,reg,sheet):
    """Called under the original service lock. Never move a card, run a sender or create a contact."""
    if not eligible(w,item):
        raise ValueError("Не разрешено автоматическое оформление")
    F=w.F
    key=str(item["id"])
    tpl=int(item.get(F["template"]) or 0)
    if (tpl not in w.DOC_TEMPLATE or any(w.empty(item.get(F[k])) for k in ("rcpt","email","subject"))
            or w.empty(item.get("ufCrm7Mailbody"))
            or (tpl in w.TEMPLATES_WITH_TEXT and w.empty(item.get(F["intro"])))
            or any(str(item[F[k]]).lstrip().startswith(("=","+","@")) for k in ("rcpt","subject"))):
        return report(w,item,"review")
    if len(_ids(w,item))<int(TAG.fullmatch(item["xmlId"])[1]):
        return report(w,item,"attachments")
    if reg is None:
        if w.empty(item.get(F["num"])):
            report(w,item,"waiting_registry")
        return
    state=w.load_state()
    numbers=state.get("numbers",{})
    intents=state.get("sellbird_reservations",{})
    current=item.get(F["num"])
    known=numbers.get(key)
    if current and (not known or str(current)!=str(known["num"])):
        return report(w,item,"conflict")
    if known and item.get(F["letter"]) and current:
        entry=sheet.get(str(current),{})
        if str(entry.get("item"))!=key or entry.get("conflict") or entry.get("released"):
            return report(w,item,"conflict")
        if not w.same(reg.current(int(current)) or [],entry["vals"]):
            return report(w,item,"conflict")
        if len(_ids(w,item))<int(TAG.fullmatch(item["xmlId"])[1])+len(w.ATTACH_BY_TEMPLATE.get(tpl,[])):
            return report(w,item,"attachments")
        return report(w,item,"ready")
    upd=w.plan(item,crm)
    # Never infer another recipient from the company. The reviewed address is authoritative.
    for k in (F["rcpt"],F["email"],F["subject"],F["intro"],"ufCrm7Mailbody"):
        upd.pop(k,None)
    defaults=w.general_recipient(item[F["rcpt"]])
    for field in ("addressee","greeting","mailgreet"):
        k=F[field]
        if not (item.get(k) or upd.get(k)) and defaults.get(k):
            upd[k]=defaults[k]
    if known:
        n,date=int(known["num"]),known["date"]
        entry=sheet.get(str(n),{})
        if (str(entry.get("item"))!=key or entry.get("conflict") or entry.get("released")
                or not w.same(reg.current(n) or [],entry["vals"])):
            return report(w,item,"conflict")
    else:
        intent=intents.get(key)
        date=intent["date"] if intent else dt.date.today().isoformat()
        vals=w.row_values({**item,**upd,F["date"]:date},crm)
        if not all(str(value or "").strip() for value in vals):
            return report(w,item,"review")
        if intent and (intent["ref"]!=item["xmlId"] or not w.same(vals,intent["vals"])):
            return report(w,item,"conflict")
        n=intent["num"] if intent else w.next_number(bx,reg)
        row=reg.current(n)
        if intent and row and any(row):
            if not w.same(row,vals):
                return report(w,item,"conflict")
        else:
            while True:
                # Persist the intent before the sheet write. A timeout may mask a successful reserve.
                intents[key]=dict(ref=item["xmlId"],num=n,date=date,vals=vals)
                w.save_state(sellbird_reservations=intents)
                if reg.reserve(n,vals):
                    break
                n=max(n+1,w.next_number(bx,reg))
        sheet[str(n)]={"item":item["id"],"vals":vals}
        numbers[key]=dict(num=n,date=date)
        intents.pop(key,None)
        w.save_state(numbers=numbers,last_number=max(n,state.get("last_number",0)),sheet=sheet,
                     sellbird_reservations=intents)
    if not current:
        upd[F["num"]]=n
    if not item.get(F["date"]):
        upd[F["date"]]=date
    title=w.title_for(item,upd)
    if title and title!=item.get("title"):
        upd["title"]=title
    args={"entityTypeId":w.ENTITY,"id":item["id"]}
    if upd:
        bx.call("crm.item.update",dict(args,fields=upd))
    fresh=bx.call("crm.item.get",args)["item"]
    if (not eligible(w,fresh) or fresh["xmlId"]!=item["xmlId"]
            or str(fresh.get(F["num"]))!=str(n) or fresh["assignedById"]!=item["assignedById"]
            or any(fresh.get(k)!=item.get(k) for k in (F["email"],F["subject"],F["rcpt"],F["intro"],"ufCrm7Mailbody"))):
        return report(w,item,"review",n,date)
    report(w,fresh,"preparing",n,date)
    if not fresh.get(F["letter"]):
        if w.attach_letter(bx,fresh,crm,False)=="pdf_error":
            return report(w,fresh,"pdf_error",n,date)
        fresh=bx.call("crm.item.get",args)["item"]
    if not eligible(w,fresh):
        return report(w,item,"review",n,date)
    if fresh.get(F["letter"]):
        report(w,fresh,"ready",n,date)

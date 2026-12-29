"""Read-only Bitrix24 source for marketing. Reports do not store raw contact text."""
import collections
import datetime as dt
import html
import re
import json
from urllib.parse import urlsplit, urlencode

from app.bitrix24 import Bitrix24, B24Error
from app.crm_directions import normalize_tags
from app.marketing_kpi import norm, TAGS

LOCAL=dt.timezone(dt.timedelta(hours=5))


class Reader(Bitrix24):
    """Restrict the existing REST transport, including each member of a batch, to a named read method."""
    ALLOWED = frozenset({
        "user.get","department.get","crm.company.fields","crm.lead.fields","crm.lead.list",
        "crm.company.list","crm.requisite.list","crm.status.list","crm.timeline.comment.list",
        "tasks.task.list","tasks.task.history.list",
        "tasks.task.result.list","crm.stagehistory.list","crm.deal.list","crm.activity.list",
        "disk.attachedObject.get","disk.file.get"
    })
    BATCH = frozenset({"crm.timeline.comment.list","tasks.task.history.list","tasks.task.result.list","crm.stagehistory.list",
                       "crm.activity.list"})

    def __init__(self,cfg):
        address=urlsplit(cfg["webhook"])
        if address.scheme!="https" or not address.hostname:
            raise ValueError("Для чтения требуется защищённое соединение с Б24.")
        super().__init__(dict(cfg,request_timeout_seconds=35,request_attempts=3),
                         log=lambda *args:None)

    def call(self,method,params=None):
        if method not in self.ALLOWED:
            raise PermissionError("Разрешены только методы чтения Б24.")
        try:
            return super().call(method,params)
        except B24Error:
            raise RuntimeError("Б24 не ответил на запрос "+method) from None

    def grouped(self,method,params):
        if method not in self.BATCH:
            raise PermissionError("Пакет разрешён только для перечисленных методов чтения.")
        keys=list(params)
        out={}
        for start in range(0,len(keys),20):
            chunk=keys[start:start+20]
            cmds={"q"+str(n):method+"?"+urlencode(params[k]) for n,k in enumerate(chunk)}
            try:
                reply=super().call("batch",{"cmd":cmds,"halt":0})["result"]
            except (B24Error, KeyError):
                raise RuntimeError("Не удалось прочитать пакет "+method) from None
            result=reply.get("result") or {}
            pages=reply.get("result_next") or {}
            for n,k in enumerate(chunk):
                q="q"+str(n)
                if q not in result:
                    out[k]=None
                    continue
                rows=result[q]
                if method=="tasks.task.history.list":
                    rows=rows.get('list') if isinstance(rows,dict) else None
                if method=='crm.stagehistory.list':
                    rows=rows.get("items") if isinstance(rows,dict) else None
                if isinstance(rows,dict):
                    rows=list(rows.values())
                if (q in pages and pages[q] is not None) or (isinstance(rows,list) and len(rows)>=50):
                    if method=='crm.timeline.comment.list':
                        rows=self.list_all(method,{"filter":{"ENTITY_ID":k,"ENTITY_TYPE":params[k]["filter[ENTITY_TYPE]"]},
                                "select":["ID","ENTITY_ID","ENTITY_TYPE","COMMENT","AUTHOR_ID","CREATED"]})
                    elif method=='crm.activity.list':
                        other=params[k]
                        rows=self.list_all(method,{"filter":{"BINDINGS":[{"OWNER_TYPE_ID":1,"OWNER_ID":k}],
                                                       "COMPLETED":"Y"},
                                             "select":[v for field,v in other.items() if field.startswith("select[")],
                                             "order":{"ID":"ASC"}})
                    elif method=='crm.stagehistory.list':
                        rows=self.list_all(method,{"entityTypeId":1,"filter":{"OWNER_ID":k},
                                                   "order":{"ID":"ASC"}},key="items")
                    elif method=='tasks.task.history.list':
                        rows=self.list_all(method,params[k],key="list")
                    else:
                        rows=None
                out[k]=rows if isinstance(rows,list) else None
        return out

    def listing(self,method,query):
        """Check pagination completeness independently from values returned in each row."""
        result=[]
        offset=0
        totals=set()
        while True:
            batch=self.call(method,{**query,"order":{"ID":"ASC"},"start":offset})
            part=batch.get('result')
            if not isinstance(part,list):
                raise ValueError("Неожиданный формат ответа "+method)
            result.extend(part)
            if 'total' in batch:
                totals.add(int(batch['total']))
            if not batch.get('next'):
                break
            nxt=int(batch['next'])
            if nxt<=offset or nxt>100000:
                raise ValueError("Нарушена постраничная выгрузка "+method)
            offset=nxt
        if len({str(t["ID"]) for t in result})!=len(result) or (totals and totals!={len(result)}):
            raise ValueError("Количество записей изменилось во время чтения "+method)
        return result


def code(fields,name,required=True):
    matches=[k for k,v in fields.items() if any(
        norm(v.get(label))==norm(name) for label in ('formLabel','listLabel','title'))]
    if len(matches)==1:
        return matches[0]
    if required:
        raise ValueError("Неоднозначное поле "+name)
    return None


def filled(value):
    if isinstance(value,dict):
        return filled(value.get("VALUE"))
    if isinstance(value,(list,tuple)):
        return any(filled(v) for v in value)
    return norm(value) not in {"","0","-","—","нет","не указано","не заполнено","n","false"}


def positive_id(value):
    found=re.fullmatch(r"(?:CO_)?([1-9]\d*)",str(value or ''))
    return found[1] if found else None


def has_inn(value, *, allow_nine=False):
    num=re.sub(r'\s','',str(value or ''))
    lengths=(9,10,12) if allow_nine else (10,12)
    return num if len(num) in lengths and num.isascii() and num.isdecimal() and int(num)>0 else None


_COUNTRY_FIELDS=("REG_ADDRESS_COUNTRY_CODE","REG_ADDRESS_COUNTRY","ADDRESS_COUNTRY_CODE","ADDRESS_COUNTRY")
_UZ={"узбекистан","республика узбекистан","uz","uzb","860","uzbekistan","republic of uzbekistan"}
_RU={"россия","российская федерация","рф","ru","rus","643","russia","russian federation"}


def _allow_nine_digits(company,region,labels):
    # The portal stores enumeration IDs. Resolve their display labels before matching.
    countries={norm(company.get(k)) for k in _COUNTRY_FIELDS}
    raw=company.get(region)
    regions={re.sub(r"^\d+\s*[-–—]\s*","",norm(labels.get(str(v),v)))
             for v in (raw if isinstance(raw,(list,tuple)) else [raw])}
    if countries & _RU or regions & _RU:
        return False
    return bool((countries | regions) & _UZ or regions & {"снг","cis"})


def company_audit(companies,requisites,region,source,*,client_types,region_labels=None):
    """Retain all company facts for leads. Only client cards participate in KPI 4."""
    by_company=collections.defaultdict(list)
    for row in requisites:
        if str(row.get("ENTITY_TYPE_ID"))=="4":
            by_company[str(row["ENTITY_ID"])].append(row.get('RQ_INN'))
    similar=collections.defaultdict(set)
    result={}
    for c in companies:
        ident=str(c['ID'])
        allow_nine=_allow_nine_digits(c,region,region_labels or {})
        inns={num for raw in by_company[ident] if (num:=has_inn(raw, allow_nine=allow_nine))}
        name=norm(c.get('TITLE'))
        if name:
            for inn in inns:
                similar[inn,name].add(ident)
        branch=bool(re.search(r'\bфилиал\b',name.replace('_',' ')))
        result[ident]=dict(created=Bitrix24.ekb(c.get("DATE_CREATE")),inn=bool(inns),
                name=bool(name),industry=filled(c.get('INDUSTRY')),region=filled(c.get(region)),
                company_type=filled(c.get('COMPANY_TYPE')),source=filled(c.get(source)),
                client=str(c.get("COMPANY_TYPE") or "").strip() in client_types,
                website=filled(c.get('WEB')),format=branch or bool(re.fullmatch(r'.+\S,\s*[^,]{2,}',name)),
                duplicate=False,client_duplicate=False)
    clients={k:c for k,c in result.items() if c['client']}
    duplicates=set()
    for group in similar.values():
        if len(group)<2:
            continue
        for ident in group:
            result[ident]["duplicate"]=True
        subset=group & clients.keys()
        if len(subset)>1:
            duplicates.add(tuple(sorted(subset,key=int)))
            for ident in subset:
                clients[ident]["client_duplicate"]=True
    groups=sorted(duplicates)
    if not client_types:
        return result,dict(total=None),groups
    fields=('name','inn','region','company_type','source','format','website')
    missing={f:sum(not c[f] for c in clients.values()) for f in fields}
    required=['name','inn','region','company_type','source']
    summary=dict(total=len(clients),missing=missing,
            complete=sum(all(c[k] for k in required) for c in clients.values()),
            complete_format=sum(all(c[k] for k in [*required,'format']) for c in clients.values()),
            duplicates=len(groups),suspects=sum(c["client_duplicate"] for c in clients.values()))
    return result,summary,groups


def client_type_ids(reader):
    """Use the portal's actual label. Status IDs can be customized."""
    try:
        labels=reader.list_all("crm.status.list",{"filter":{"ENTITY_ID":"COMPANY_TYPE"}})
    except (RuntimeError, B24Error):
        return set()
    return {str(row["STATUS_ID"]).strip() for row in labels
            if row.get("STATUS_ID") and norm(row.get("NAME"))=="клиент"}


def company_snapshot(a):
    fields=a.call("crm.company.fields")["result"]
    region,source=code(fields,'Регион'),code(fields,'Источник')
    labels={str(item["ID"]):item.get("VALUE") for item in fields[region].get("items") or [] if "ID" in item}
    companies=a.listing('crm.company.list',{'select':['ID','TITLE','DATE_CREATE','INDUSTRY',
        'COMPANY_TYPE','WEB',region,source,*_COUNTRY_FIELDS]})
    requisites=a.listing('crm.requisite.list',{'filter':{'ENTITY_TYPE_ID':4},
                        'select':['ID','ENTITY_TYPE_ID','ENTITY_ID','RQ_INN']})
    return company_audit(companies,requisites,region,source,client_types=client_type_ids(a),region_labels=labels)

def comment_flags(texts):
    """No client text leaves the reader. These signals never imply managerial approval."""
    lines=[norm(re.sub(r'<[^>]+>|\[/?[A-Za-z]+[^]]*\]', ' ', html.unescape(s or ''))) for s in texts]
    message=' '.join(s for s in lines if s)
    patterns={
        "interest":r'потенциал\w*\s+интерес|интерес\w*\s+(?:к|для|в|представля)|заинтересован|потребност|мож(?:но|ем)\s+предлож|предложить|актуальн\w* для|вариант\w* сотрудничества',
        "checko":r'\b(?:checko|чеко)\b|критическ\w* рис|проверк\w* контрагент',
        "investment":r'инвестиц|проект|объект|строительств|реконструкц|модернизац',
        "timeline":r'(?:\b20[2-4]\d\b|квартал|сроки?|этап|планирует|начало|планиру[ею]тся)',
        "party":r'генподряд|заказчик|подрядчик|инвестор|застройщик|инициатор|девелопер',
        "source":r'https?://|источник|www\.',
        "inn":r'\bинн\b|\b\d{10}(?:\d{2})?\b',
        "value":r'млн|миллион|миллиард|млрд|руб\.|₽',
    }
    return dict(nonempty=bool(message.strip()), **{k:bool(re.search(p,message)) for k,p in patterns.items()})


def lead_rows(reader,uid,first,until):
    meta=reader.call('crm.lead.fields')['result']
    tag=code(meta,'Теги')
    extra=code(meta,'Связанная компания',False)
    comment=code(meta,'Комментарий (обязательный)',False)
    status=reader.lead_statuses()
    excluded={k for k,v in status.items() if norm(v['name'])=='не целевой'}
    new={k for k,v in status.items() if norm(v['name'])=='не обработан'}
    if not excluded or not new:
        raise ValueError('Не найдены стадии для проверки лидов')
    archive=first is None
    fields=['ID','STATUS_ID','DATE_CREATE','DATE_MODIFY','COMPANY_ID','CREATED_BY_ID','ASSIGNED_BY_ID',tag]
    if extra:
        fields.append(extra)
    selection={'<DATE_CREATE':until,'=CREATED_BY_ID':uid}
    if archive:
        fields.extend(['TITLE','MOVED_TIME','STATUS_SEMANTIC_ID'])
    else:
        selection['>=DATE_CREATE']=first
        fields.append('COMMENTS')
        if comment:
            fields.append(comment)
    rows=reader.listing('crm.lead.list',{'filter':selection,'select':fields})
    if any(str(r['CREATED_BY_ID'])!=str(uid) or tag not in r for r in rows):
        raise ValueError('Не подтверждено авторство или отсутствуют теги')
    result=[]
    direct={}
    for r in rows:
        key=str(r["ID"])
        sid=str(r['STATUS_ID'])
        if sid not in status:
            raise ValueError('Неизвестный статус лида')
        std=positive_id(r.get('COMPANY_ID'))
        alt=positive_id(r.get(extra)) if extra else None
        if std and alt and std!=alt:
            company=None
        else:
            company=std or alt
        tags=normalize_tags(r.get(tag))
        current=dict(id=key,created=Bitrix24.ekb(r['DATE_CREATE']),reassigned=str(r.get('ASSIGNED_BY_ID'))!=str(uid),
                     author=str(uid),owner=str(r.get('ASSIGNED_BY_ID') or ''),tags=tags,
                     stage_id=sid,semantic=status[sid].get("semantics"),
                     status=status[sid]['name'],new=sid in new,excluded=sid in excluded,company=company,
                     conflict=bool(std and alt and std!=alt),
                     investment='Инвестиции' in tags)
        if (not _valid_time(r['DATE_CREATE']) or current['created']>=Bitrix24.ekb(until)
                or (not archive and current['created']<Bitrix24.ekb(first))):
            raise ValueError('Лид за пределами периода')
        if archive:
            if tags:
                current["title"]=str(r.get('TITLE') or "")[:350]
                current["modified"]=_valid_time(r.get("DATE_MODIFY"))
                current["semantic"]=r.get("STATUS_SEMANTIC_ID") or current["semantic"]
                if current["semantic"] in ("S","F"):
                    current["closed_at"]=_valid_time(r.get("MOVED_TIME"))
                result.append(current)
            continue
        result.append(current)
        if not current['excluded']:
            direct[key]=[r.get('COMMENTS') or '',(r.get(comment) or '') if comment else '']
    if archive:
        return result
    params={k:{'filter[ENTITY_ID]':k,'filter[ENTITY_TYPE]':'lead',
            **{'select['+str(i)+']':field for i,field in enumerate(
                ['ID','ENTITY_ID','ENTITY_TYPE','CREATED','AUTHOR_ID','COMMENT'])}} for k in direct}
    notes=reader.grouped('crm.timeline.comment.list',params)
    for r in result:
        if r['excluded']:
            continue
        key=r['id']
        comments=notes.get(key)
        if comments is None:
            raise ValueError('Не получен комментарий лида')
        if any(str(x['ENTITY_ID'])!=key or norm(x['ENTITY_TYPE'])!='lead' for x in comments):
            raise ValueError('Неверная связь комментария')
        mine=[x for x in comments if str(x.get('AUTHOR_ID'))==str(uid)]
        before=[x.get("COMMENT") for x in mine
                if x.get("CREATED") and Bitrix24.ekb(x["CREATED"])[:7]==r["created"][:7]]
        own=[x.get("COMMENT") for x in mine]
        r['notes']=dict(own=comment_flags(own),fields=comment_flags(direct[key]),
                        in_month=comment_flags(before),any=comment_flags([x.get("COMMENT") for x in comments])['nonempty'])
    return result

def label_set(raw):
    if isinstance(raw,dict):
        raw=list(raw.values())
    if not isinstance(raw,list):
        return None
    return {norm(v.get('title',v.get('TITLE'))) if isinstance(v,dict) else norm(v) for v in raw}


def brief_mentioned(value):
    return bool(re.search(r"(?:^|[^\w]|_)тз(?=$|[^\w]|_)|техническ\w*[\s_-]+задани",norm(value)))


def brief_in_attachments(reader, values):
    """Check attachment names only. Do not fetch file content or retain file URLs."""
    if not values:
        return False
    if isinstance(values,dict):
        values=list(values.values())
    if not isinstance(values,list):
        return None
    unknown=False
    for value in values:
        raw = str(value)
        ref = positive_id(raw.removeprefix("n"))
        if not ref:
            unknown=True
            continue
        try:
            if not raw.startswith("n"):
                attachment = reader.call("disk.attachedObject.get",{"id":ref}).get("result") or {}
                if not isinstance(attachment,dict):
                    unknown=True
                    continue
                if attachment.get("NAME"):
                    if brief_mentioned(attachment["NAME"]):
                        return True
                    continue
                ref = positive_id(attachment.get("OBJECT_ID"))
            if not ref:
                unknown=True
                continue
            obj = reader.call("disk.file.get",{"id":ref}).get("result") or {}
            if not isinstance(obj,dict) or not obj.get("NAME"):
                unknown=True
            elif brief_mentioned(obj["NAME"]):
                return True
        except RuntimeError:
            unknown=True
    return None if unknown else False


def task_rows(reader,uid,first,until,previous_ids=()):
    select=['ID','TITLE','STATUS','RESPONSIBLE_ID','CREATED_DATE','DEADLINE','CREATED_BY','CLOSED_DATE','CHANGED_DATE',
            'TASK_CONTROL','TAGS','PARENT_ID','ACCOMPLICES','UF_TASK_WEBDAV_FILES']
    jobs={}
    def add(filt):
        rows=reader.list_all('tasks.task.list',{'filter':filt,'select':select,'order':{'ID':'ASC'}},key='tasks')
        for r in rows:
            if r.get('createdDate') and Bitrix24.ekb(r['createdDate'])<Bitrix24.ekb(until):
                jobs[str(r['id'])]=r
    for role in ['RESPONSIBLE_ID','ACCOMPLICE','CREATED_BY']:
        add({role:uid,'>=CHANGED_DATE':first})
        add({role:uid,'>=DEADLINE':first,'<DEADLINE':until})
    add({'RESPONSIBLE_ID':uid,'REAL_STATUS':[1,2,3,4,6]})
    extra=[str(k) for k in previous_ids if str(k) not in jobs]
    for i in range(0,len(extra),50):
        add({'ID':extra[i:i+50]})
    history=reader.grouped('tasks.task.history.list',{k:{'taskId':k} for k in jobs})
    results=reader.grouped('tasks.task.result.list',{k:{'taskId':k} for k in jobs})
    signal=brief_mentioned
    out=[]
    for k,t in jobs.items():
        if history[k] is None:
            raise ValueError('Не вся история задач доступна')
        events=[]
        brief=False
        for h in history[k]:
            field=h.get("field")
            val=h.get("value") or {}
            if not isinstance(val,dict):
                val={}
            old,new=val.get("from"),val.get("to")
            if field in ('DESCRIPTION','RESULT','UF_TASK_WEBDAV_FILES'):
                brief=brief or signal(new)
            if field not in Bitrix24.HISTORY_FIELDS:
                continue
            if field=='DEADLINE':
                old,new=Bitrix24.ekb(old),Bitrix24.ekb(new)
            elif field not in ('RESPONSIBLE_ID','STATUS'):
                old,new=bool(old),bool(new)
            events.append([Bitrix24.ekb(h.get("createdDate")),field,old,new,int((h.get('user') or {}).get('id') or 0)])
        events.sort(key=lambda e:e[0] or '')
        labels=label_set(t.get("tags"))
        flags=[title for title in TAGS.values() if norm(title) in (labels or set())]
        file_evidence = False
        if TAGS["materials"] in flags and str(t.get("responsibleId"))==str(uid):
            file_evidence=brief_in_attachments(reader,t.get('ufTaskWebdavFiles'))
        proofs=results.get(k)
        if proofs:
            if any(str(x['taskId'])!=k for x in proofs):
                raise ValueError("ID результата не совпадает с задачей")
            brief=brief or any(signal(x.get('text')) for x in proofs)
        out.append(dict(id=k,title=str(t.get('title') or '')[:180],uid=int(t.get('responsibleId') or 0),creator=int(t.get('createdBy') or 0),
            helper=any(str(v)==str(uid) for v in t.get('accomplices') or []),parent=str(t.get('parentId') or ''),
            created=Bitrix24.ekb(t.get('createdDate')),deadline=Bitrix24.ekb(t.get('deadline')),
            closed=Bitrix24.ekb(t.get('closedDate')),status=str(t.get('status') or ''),
            control=t.get('taskControl') in ('Y',True), history=json.dumps(events),
            tags=json.dumps(flags,ensure_ascii=False) if labels is not None else None,
            has_tags=bool(labels),has_files=bool(t.get('ufTaskWebdavFiles')),brief=brief or file_evidence is True,brief_file=file_evidence,
            formal=None if proofs is None else any(filled(p.get('text')) for p in proofs),
            result_by_author=None if proofs is None else any(filled(p.get('text')) and str(p.get('createdBy'))==str(uid) for p in proofs)))
    return out


def owner_departments(reader, users, local_depts):
    departments={str(k):v for k,v in local_depts.items() if k}
    users=sorted({int(x) for x in users if positive_id(x)})
    if not users:
        return departments
    from .marketing_kpi import SALES
    try:
        labels={str(d['ID']):d['NAME'] for d in reader.list_all('department.get',{})}
        for n in range(0,len(users),50):
            for p in reader.list_all('user.get',{'FILTER':{'ID':users[n:n+50]}}):
                names=[labels.get(str(g)) for g in p.get('UF_DEPARTMENT') or [] if labels.get(str(g))]
                if names:
                    departments[str(p['ID'])]=next((g for g in names if norm(g) in SALES),names[0])
    except RuntimeError:
        pass
    return departments


def processed_rows(reader,uid,first,until,local_depts):
    """The mover of the current final stage, never the editor, creator or assignee."""
    stages=reader.lead_statuses()
    fields=['ID','STATUS_ID','STATUS_SEMANTIC_ID','ASSIGNED_BY_ID','MOVED_BY_ID','MOVED_TIME']
    records=reader.listing('crm.lead.list',{'filter':{'=MOVED_BY_ID':uid,'>=MOVED_TIME':first,
                                                     '<MOVED_TIME':until},'select':fields})
    rows=[]
    for r in records:
        status=stages.get(str(r['STATUS_ID'])) or {}
        result=r.get("STATUS_SEMANTIC_ID") or status.get("semantics")
        if result not in ("S","F"):
            continue
        actor=positive_id(r.get("MOVED_BY_ID"))
        at=_valid_time(r.get("MOVED_TIME"))
        if not actor or not at:
            raise ValueError("Нет подтверждения автора или времени смены стадии.")
        if actor!=str(uid) or not Bitrix24.ekb(first)<=at<Bitrix24.ekb(until):
            continue
        rows.append(dict(id=str(r['ID']),owner_id=positive_id(r.get("ASSIGNED_BY_ID")),
                         actor=actor,at=at,result=result))
    departments=owner_departments(reader,[r["owner_id"] for r in rows],local_depts)
    for r in rows:
        r["department"]=departments.get(r["owner_id"])
    return rows


def current_queue(reader,uid,local_depts):
    stages=reader.lead_statuses()
    statuses=[k for k,v in stages.items() if norm(v['name'])=='не обработан']
    if not statuses:
        raise ValueError('Не определена стадия «Не обработан».')
    pending=reader.listing('crm.lead.list',{'filter':{'@STATUS_ID':statuses},
            'select':['ID','STATUS_ID','ASSIGNED_BY_ID','DATE_CREATE']})
    if any(str(x.get('STATUS_ID')) not in statuses for x in pending):
        raise ValueError("Не удалось проверить фильтр стадии")
    departments=owner_departments(reader,[x["ASSIGNED_BY_ID"] for x in pending],local_depts)
    return [dict(id=str(x['ID']),stage='Не обработан',created=Bitrix24.ekb(x["DATE_CREATE"]),
            owner_id=positive_id(x['ASSIGNED_BY_ID']),department=departments.get(str(x['ASSIGNED_BY_ID'])),
            personal=str(x['ASSIGNED_BY_ID'])==str(uid)) for x in pending]

def additional_checks(a,leads,companies,uid):
    """Only show whether there is a company note. No linked contact is required."""
    checks=[l for l in leads if not l['excluded'] and not l['investment']
            and not l['notes']['own']['nonempty'] and l['company'] in companies
            and in_window(l,companies[l['company']])]
    coids={r['company'] for r in checks}
    fields=a.by_ids('crm.company.list',coids,['ID','COMMENTS'])
    comments=a.grouped('crm.timeline.comment.list',{k:{'filter[ENTITY_ID]':k,'filter[ENTITY_TYPE]':'company',
                'select[0]':'AUTHOR_ID','select[1]':'ENTITY_TYPE','select[2]':'ENTITY_ID','select[3]':'COMMENT'}
                for k in coids})
    notes={}
    for l in checks:
        coid=l['company']
        rows=comments[coid]
        if rows is None or any(str(x['ENTITY_ID'])!=coid or norm(x['ENTITY_TYPE'])!='company' for x in rows):
            raise ValueError('Не удалось сверить комментарии компаний')
        notes[l['id']]={'own':any(str(x.get('AUTHOR_ID'))==str(uid) and filled(x['COMMENT']) for x in rows),
                        'any':bool(rows),'field':bool(fields.get(coid,{}).get('COMMENTS'))}
    return dict(linkdata=notes)


def in_window(lead,company):
    if not company.get('created'):
        return False
    lag=dt.datetime.fromisoformat(lead["created"])-dt.datetime.fromisoformat(company["created"])
    return dt.timedelta(0)<=lag<=dt.timedelta(days=5)


def classify(lead,company,extra):
    """A linked company suffices. Contact channels and the website are optional."""
    if lead["excluded"]:
        return dict(reason="non_target",missing=[])
    if lead["conflict"]:
        return dict(reason="conflict",missing=[])
    if not lead["company"]:
        return dict(reason="no_link",missing=[])
    if not company:
        return dict(reason="unavailable",missing=[])
    reasons=[]
    if not lead['investment']:
        if not company.get('created'):
            reasons.append('unknown_date')
        elif not in_window(lead,company):
            reasons.append('after' if company["created"]>lead['created'] else 'old')
    missing=[k for k in ['name','inn','region','industry','source'] if not company[k]]
    if company.get('duplicate'):
        missing.append("duplicate")
    if missing:
        reasons.append('field_issues')
    if not lead['notes']['in_month']['nonempty']:
        reasons.append('outside' if lead['notes']['own']['nonempty'] else 'no_note')
    return dict(reason=reasons[0] if reasons else "review",missing=missing,reasons=reasons)


def individual(leads,month,investment,companies,extra,cfg):
    from app.crm_links import object_url
    out=[]
    for r in leads:
        if r['created'][:7]!=month or r['investment']!=investment or not normalize_tags(r.get('tags')):
            continue
        co=companies.get(r['company'])
        row=classify(r,co,extra)
        notes=r.get('notes',{})
        row.update(id=r['id'],url=object_url(cfg,"lead",r['id']),stage=r['status'],created=r['created'],
                   company=r['company'],company_url=object_url(cfg,"company",r['company']),
                   co_created=(co or {}).get('created'), forwarded=r['reassigned'],
                   own=notes.get('in_month',{}).get('nonempty',False),
                   field=notes.get('fields',{}).get('nonempty',False),
                   other_note=notes.get('any',False),company_note=any(extra['linkdata'].get(r['id'],{}).values()))
        out.append(row)
    # A company counts once. Further investment projects require a manager's decision.
    out.sort(key=lambda t:(t['created'],int(t['id'])))
    seen=set()
    for row in out:
        reason=row["reason"]
        if reason=="review":
            if row['company'] in seen:
                reason='project_repeat' if investment else 'repeat'
            seen.add(row['company'])
        row["strict"]=reason
        if not row.get("reasons"):
            row["reasons"]=[] if reason=="review" else [reason]
    return out


def get_evidence(cfg,person,first,until,task_ids,parents,departments):
    """Only boolean evidence, CRM identities and dates are retained for rendering."""
    reader=Reader(cfg['bitrix24'])
    uid=person['b24_user_id']
    users=reader.call('user.get',{'FILTER':{'ID':uid}})['result']
    if len(users)!=1 or int(users[0]['ID'])!=uid:
        raise ValueError("Проверьте соответствие сотрудника в Б24")
    user=users[0]
    names={norm(' '.join([user['NAME'],user['LAST_NAME']])),norm(' '.join([user['LAST_NAME'],user['NAME']]))}
    if norm(person["name"]) not in names:
        raise ValueError('ФИО сотрудника в справочниках не совпадают')
    companies,summary,groups=company_snapshot(reader)
    leads=lead_rows(reader,uid,first,until)
    extra=additional_checks(reader,leads,companies,uid)
    pending=current_queue(reader,uid,departments)
    jobs=task_rows(reader,uid,first,until,task_ids)
    processed=None
    if cfg.get("marketing",{}).get("processed_leads") is True:
        try:
            processed=processed_rows(reader,uid,first,until,departments)
        except (RuntimeError, ValueError, B24Error, KeyError, TypeError) as exc:
            print("Маркетинг · нет сведений об обработанных лидах",type(exc).__name__,flush=True)
    return dict(processed=processed,companies=dict(rows=companies,summary=summary,groups=groups),
                leads=dict(leads=leads,stamp=until,uid=uid),added=extra,
                current=dict(pending=pending,stamp=dt.datetime.now(LOCAL).isoformat(timespec='seconds')),
                tasks=dict(rows=jobs,parents=list(parents.intersection({o['id'] for o in jobs}))))


def _valid_time(value):
    stamp = Bitrix24.ekb(value)
    try:
        if stamp and 2000 <= dt.datetime.fromisoformat(stamp).year < 2200:
            return stamp
    except (ValueError,TypeError):
        pass
    return None


def attempt(activity):
    """Minimum observable contact. Do not retain activity text, recipients or phone numbers."""
    from .bitrix24 import is_meeting
    if str(activity.get("COMPLETED")) != "Y":
        return None
    typ = str(activity.get("TYPE_ID") or "")
    provider = str(activity.get("PROVIDER_ID") or "").upper()
    out = str(activity.get("DIRECTION")) == "2"
    start = _valid_time(activity.get("START_TIME"))
    end = _valid_time(activity.get("END_TIME"))
    at = start or _valid_time(activity.get("CREATED"))
    if typ == "2" or provider == "VOXIMPLANT_CALL":
        connected = bool(start and end and end > start)
        if not out and not connected:
            return None
        kind = ("Исходящий звонок" if out else "Входящий звонок") if connected else "Попытка звонка"
    elif (typ=="4" or provider=="CRM_EMAIL") and out:
        kind = "Отправлено письмо"
    elif provider in {"CRM_SMS","SMS","CRM_NOTIFICATION","IMOPENLINES_SESSION"} and out:
        kind = "Отправлено сообщение"
    elif is_meeting(activity):
        kind = "Встреча"
    else:
        return None
    if not at or not positive_id(activity.get("ID")) or not positive_id(activity.get("RESPONSIBLE_ID")):
        return {"unknown":True}
    return dict(id=str(activity["ID"]),at=at,owner=str(activity["RESPONSIBLE_ID"]),kind=kind)


def contacts(reader, leads):
    fields = ("ID","TYPE_ID","PROVIDER_ID","RESPONSIBLE_ID","DIRECTION","COMPLETED",
              "START_TIME","END_TIME","CREATED","SUBJECT")
    filters = {r["id"]:{"filter[BINDINGS][0][OWNER_TYPE_ID]":"1",
                        "filter[BINDINGS][0][OWNER_ID]":r["id"],
                        "filter[COMPLETED]":"Y","order[ID]":"ASC",
                        **{f"select[{i}]":k for i,k in enumerate(fields)}} for r in leads}
    replies = reader.grouped("crm.activity.list",filters)
    results = {}
    for lead in leads:
        key=lead["id"]
        batch=replies.get(key)
        if batch is None:
            results[key]=None
            continue
        events=[value for a in batch if (value:=attempt(a))]
        results[key]=events
    return results


def lead_movements(reader, leads):
    """Read one lead per batch entry, including journeys older than the common CRM import."""
    if not leads:
        return {}
    labels=reader.lead_statuses()
    queries={row["id"]:{"entityTypeId":1, "filter[OWNER_ID]":row["id"], "order[ID]":"ASC"} for row in leads}
    replies=reader.grouped("crm.stagehistory.list",queries)
    result={}
    for key in queries:
        batch=replies.get(key)
        if batch is None:
            raise ValueError("Не получена история стадий лида.")
        rows=[]
        for entry in batch:
            if str(entry.get("OWNER_ID"))!=key:
                raise ValueError("Неверная связь стадии и лида.")
            code=str(entry.get("STATUS_ID") or entry.get("STAGE_ID") or "")
            stamp=_valid_time(entry.get("CREATED_TIME"))
            if not code or not stamp or not positive_id(entry.get("ID")):
                raise ValueError("В истории лида не определена стадия или дата перехода.")
            label=labels.get(code) or {}
            rows.append(dict(id=f"lead{key}:{entry['ID']}",ts=stamp,stage_id=code,stage=label.get('name') or code,
                             semantic=entry.get("STATUS_SEMANTIC_ID") or entry.get("STAGE_SEMANTIC_ID") or label.get("semantics")))
        result[key]=rows
    return result


def deal_links(reader, leads):
    """Keep the original LEAD_ID separate from mere company coincidence."""
    fields = ["ID","LEAD_ID","COMPANY_ID","DATE_CREATE","STAGE_SEMANTIC_ID","ASSIGNED_BY_ID",
              "OPPORTUNITY","CURRENCY_ID","STAGE_ID","MOVED_TIME"]
    eligible = {x["id"] for x in leads}
    companies = {x["company"] for x in leads if x.get("company")}
    out={}
    for field, pool in (("LEAD_ID",eligible),("COMPANY_ID",companies)):
        ids=sorted(pool,key=int)
        for start in range(0,len(ids),50):
            keys=ids[start:start+50]
            query={field:keys}
            if field=="COMPANY_ID":
                query[">=DATE_CREATE"]=min(x["created"] for x in leads if x["company"] in keys)+"+05:00"
            batch=reader.listing("crm.deal.list",{"filter":query,"select":fields})
            for row in batch:
                if str(row.get(field)) not in keys or "LEAD_ID" not in row:
                    raise ValueError("Не подтверждена связь с лидом.")
                rid=positive_id(row.get("ID"))
                date=_valid_time(row.get('DATE_CREATE'))
                if not rid or not date:
                    raise ValueError("Не получены номер и дата сделки.")
                lead=positive_id(row.get("LEAD_ID"))
                if not lead and row["LEAD_ID"] not in (None,"",0,"0"):
                    raise ValueError("Некорректный ID лида в сделке.")
                if lead and lead not in eligible:
                    continue
                semantic=str(row.get("STAGE_SEMANTIC_ID") or "")
                if semantic not in ("P","S","F"):
                    raise ValueError("Нет статуса сделки.")
                if rid in out and out[rid]["lead"] and not lead:
                    continue
                out[rid]=dict(id=rid,lead=lead,company=positive_id(row.get('COMPANY_ID')),
                              amount=row.get("OPPORTUNITY"),currency=row.get("CURRENCY_ID"),
                              stage_id=row.get("STAGE_ID"),stage_since=_valid_time(row.get("MOVED_TIME")),
                              created=date,won=semantic=="S",owner=str(row.get('ASSIGNED_BY_ID') or ''))
    return list(out.values())


def assignment_file(config, leads):
    """Optional admin export. Only read an explicitly configured local file, never from an HTTP parameter."""
    import csv
    from pathlib import Path
    name = (config.get("marketing") or {}).get("assignments_csv")
    if not name:
        return {}
    file=Path(name)
    if not file.is_absolute() or file.suffix.lower()!=".csv" or file.stat().st_size>8_000_000:
        raise ValueError("Проверьте локальный файл назначений")
    eligible={r["id"] for r in leads}
    known=collections.defaultdict(list)
    with file.open("r",encoding="utf-8-sig",newline="") as stream:
        lines=csv.DictReader(stream,delimiter=";")
        if lines.fieldnames!=["lead_id","assigned_at","responsible_id"]:
            raise ValueError("Нужны столбцы lead_id, assigned_at, responsible_id")
        for record in lines:
            key=positive_id(record.get("lead_id"))
            if key not in eligible:
                continue
            at=str(record.get("assigned_at") or "").strip()
            owner=positive_id(record.get("responsible_id"))
            if not owner or not re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:[+-]\d\d:\d\d)?",at):
                raise ValueError("Неверные дата или ответственный в файле назначений")
            when=Bitrix24.ekb(dt.datetime.fromisoformat(at).isoformat())
            known[key].append(dict(owner=owner,at=when,precision="minute" if at[16:17]!=":" else "second"))
    return dict(known)

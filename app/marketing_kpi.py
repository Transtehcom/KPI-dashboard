"""Monthly Bitrix24 evidence. The KPI engine applies the payout rules and manager decisions."""
from collections import defaultdict
import datetime as dt
import json

from app import common, workload
from app.crm_links import object_url


TAGS = {"instructions": "Маркетинг: инструкции", "crm": "Маркетинг: CRM-процессы",
        "materials": "Маркетинговые материалы"}
SALES = {"оп", "отдел продаж", "отдел продаж (оп)"}


def norm(value):
    return " ".join(str(value or "").casefold().replace("ё", "е").split())


def tags(value):
    try:
        raw = json.loads(value) if isinstance(value, str) else value
        if isinstance(raw, list) and all(isinstance(t, str) for t in raw):
            return {norm(t) for t in raw if norm(t)}
    except ValueError:
        pass
    return None


def excluded_owners(cfg):
    return {str(uid) for uid in cfg.get("marketing",{}).get("inbound_excluded_ids",[])
            if str(uid).isdigit() and int(uid)>0}


def processed_leads(records,uid,month,cfg):
    """Informational only. The bonus still uses the overdue queue at the cutoff."""
    if records is None:
        return None
    skip_ids=excluded_owners(cfg)
    result=dict(total=0,converted=[],rejected=[],unknown=0)
    for r in sorted(records,key=lambda item:item["at"],reverse=True):
        if (str(r["actor"])!=str(uid) or r["at"][:7]!=month or r["result"] not in ("S","F")
                or str(r["owner_id"]) in skip_ids or norm(r["department"]) in SALES):
            continue
        if not norm(r["department"]) or not r["owner_id"]:
            result["unknown"]+=1
            continue
        bucket="converted" if r["result"]=="S" else "rejected"
        result[bucket].append(dict(id=r["id"],at=r["at"],department=r["department"],
                                   url=object_url(cfg,"lead",r["id"])))
        result["total"]+=1
    return result


def backlog(pending, day, cfg):
    """Snapshot count, not the share of correctly handled leads received during the month."""
    asof = dt.date.fromisoformat(day[:10])
    skip_ids = excluded_owners(cfg)
    result = dict(asof=day, total=0, sales=0, excluded=0, unknown=0, recent=0, overdue=[], rows=[])
    for record in pending:
        if norm(record.get("stage")) != "не обработан":
            continue
        if str(record.get("owner_id")) in skip_ids:
            result["excluded"] += 1
            continue
        result["total"] += 1
        department = record.get("department")
        created = common.parse_date(record.get("created"))
        if norm(department) in SALES:
            result["sales"] += 1
        elif not norm(department) or not created or created > asof:
            result["unknown"] += 1
        else:
            days = common.business_days_between(created, asof, cfg.get("holidays"), cfg.get("workdays"))
            current = dict(id=str(record["id"]).removeprefix("lead"),
                           created=created.isoformat(), department=department, days=days)
            result["rows"].append(current)
            if days > 2:
                result["overdue"].append(current)
            else:
                result["recent"] += 1
    result["overdue"].sort(key=lambda r:r["created"])
    return result


def inbound_overdue(queue):
    """Zero overdue leads is a verified success even when no eligible leads remain."""
    if not isinstance(queue, dict) or not isinstance(queue.get("overdue"), list):
        return None
    if queue["overdue"]:
        return len(queue["overdue"])
    recent = queue.get("recent")
    if queue.get("unknown") != 0 or type(recent) is not int or recent < 0:
        return None
    # Totals exclude skipped owners. Older snapshots may have only the three counters.
    if "total" in queue and "sales" in queue and queue["total"] != queue["sales"] + recent:
        return None
    return 0


def historical_backlog(con, month, people, cfg, cutoff):
    """Use the last successful observation. A missing historical snapshot is not an empty queue."""
    stamp = con.execute("""SELECT MAX(observed_at) FROM operations_source_history
                         WHERE source='bitrix' AND success=1 AND observed_at<=?
                         AND observed_at>=?""", (cutoff,month+"-01")).fetchone()[0]
    if not stamp:
        return None
    by_login = {e["login"]: e for e in people}
    by_name = defaultdict(list)
    for e in people:
        if norm(e.get("name")):
            by_name[norm(e["name"])].append(e)
    pending = []
    # Select the last version first, so later departures from NEW and tombstones win.
    rows = con.execute("""WITH ranked AS (
        SELECT payload,deleted,row_number() OVER (PARTITION BY entity_id ORDER BY observed_at DESC,id DESC) AS seq
        FROM operations_snapshots WHERE source='bitrix' AND entity_id LIKE 'bitrix:crm_lead:%'
        AND observed_at<=?)
        SELECT payload FROM ranked WHERE seq=1 AND deleted=0""",(stamp,))
    seen = False
    for (payload,) in rows:
        r = json.loads(payload)
        if r.get("kind") != "crm_lead":
            continue
        seen = True
        names = by_name.get(norm(r.get("owner_name")), [])
        person = by_login.get(r.get("owner")) or (names[0] if len(names)==1 else {})
        pending.append(dict(id=r.get("ref"), created=r.get("date"), stage=r.get("status"),
                            department=person.get("department"), owner_id=person.get("b24_user_id")))
    return backlog(pending,stamp,cfg) if seen else None


def state_at(task, cutoff):
    """Replay the loaded task history backwards for a previous month."""
    r = dict(task)
    hist = sorted(json.loads(r.get("history") or "[]"),key=lambda e:e[0] or "")
    keys = {"STATUS":"status","DEADLINE":"deadline","RESPONSIBLE_ID":"uid"}
    for at, field, old, _, *_ in reversed(hist):
        if at and at > cutoff and field in keys:
            r[keys[field]] = old
    past = [e for e in hist if e[0] and e[0]<=cutoff]
    r["history"] = json.dumps(past)
    r["status"] = str(r.get("status") or "")
    r["uid"] = int(r["uid"] or 0)
    if r["status"] != "5" or (r.get("closed") or "")>cutoff:
        r["closed"] = None
    if r["status"] == "5" and not r.get("closed"):
        r["closed"] = max((e[0] for e in past if e[1]=="STATUS" and str(e[3])=="5"), default=None)
        if not r["closed"]:
            r["status"] = "2"
    return r, past


def task_count(rows, month, cutoff, mode):
    due, future = [], []
    for r in rows:
        if mode=="assigned" and r["self"]:
            continue
        if mode=="workload" and r["parent"]:
            continue
        key = "agreed" if mode=="workload" else "deadline"
        deadline = r[key]
        if not deadline or deadline[:7]!=month:
            continue
        delivered = r["executed"] if mode=="workload" else r["closed"]
        early = deadline>cutoff
        status = "future" if early else ("open" if not delivered else "ok" if delivered<=deadline else "late")
        (future if early else due).append(dict(id=r["id"],deadline=deadline,delivered=delivered,
                                                status=status,own=r["self"],parent=r["parent"],
                                                late_move=r["late_move"],result=r["result"]))
    data = sorted(due+future,key=lambda r:(r["deadline"],r["id"]))
    on_time = sum(r["status"]=="ok" for r in due)
    return dict(due=len(due),ontime=on_time,late=sum(r["status"]=="late" for r in due),
                open=sum(r["status"]=="open" for r in due),future=len(future),
                rate=on_time*100/len(due) if due else None, details=data)


def task_month(tasks, uid, month, cutoff, *, other_parents=()):
    parents = {str(r.get("parent")) for r in tasks
               if r.get("parent") and (r.get("created") or "")<=cutoff}
    parents.update(str(k) for k in other_parents)
    rows = []
    for raw in tasks:
        if not raw.get("created") or raw["created"]>cutoff:
            continue
        task, hist = state_at(raw,cutoff)
        if task["uid"]!=uid or task["status"]=="7":
            continue
        # The existing helper expects a title. No private task text is needed for timing.
        full = workload.analyze({**task, "title": ""},cutoff,home=True)
        deadlines = [e for e in hist if e[1]=="DEADLINE"]
        rows.append(dict(id=str(task["id"]), deadline=task["deadline"],closed=task["closed"],
                         agreed=full["deadline"],executed=full["exec_at"], self=task["creator"]==uid,
                         parent=str(task["id"]) in parents, tags=tags(task.get("tags")),
                         late_move=any(e[2] and e[0]>e[2] for e in deadlines),
                         result=any(e[1]=="RESULT" and e[3] for e in hist),
                         file_event=any(e[1]=="UF_TASK_WEBDAV_FILES" for e in hist)))
    result = {k:task_count(rows,month,cutoff,k) for k in ("card","workload","assigned")}
    in_month = [r for r in rows if (r["deadline"] or "")[:7]==month]
    result.update(total=len(rows),with_tags=sum(bool(r['tags']) for r in rows),
                  missing_tags=sum(r['tags'] is None for r in rows), in_month=len(in_month))
    result['tagged']={}
    for key, tag in TAGS.items():
        group=[r for r in in_month if norm(tag) in (r["tags"] or set())]
        result['tagged'][key]=dict(total=len(group),done=sum(bool(r['closed']) for r in group),
                                   file_events=sum(r['file_event'] for r in group),accepted=None)
    return result


def _tasks(v, uid, month, end, cfg):
    task_list = v["tasks"]["rows"]
    work=task_month(task_list,uid,month,end,other_parents=v["tasks"]["parents"])
    source={str(r["id"]):r for r in task_list}
    rows=[]
    for item in work["card"]["details"]:
        raw=source[item["id"]]
        flags=tags(raw["tags"])
        rows.append(dict(item,title=raw.get("title",""),url=object_url(cfg,"task",item["id"],uid),
                         tags=[k for k,label in TAGS.items() if norm(label) in (flags or ())],
                         brief=raw["brief"],brief_file=raw.get("brief_file"),has_files=raw["has_files"],formal=raw["formal"]))
    def stats(items):
        due=sum(r["status"]!="future" for r in items)
        good=sum(r["status"]=="ok" for r in items)
        return dict(total=len(items),due=due,ontime=good,
                    rate=round(100*good/due,1) if due else None,
                    late=sum(r["status"]=="late" for r in items),
                    open=sum(r["status"]=="open" for r in items),
                    future=len(items)-due,brief=sum(r["brief"] for r in items),
                    done=sum(bool(r["delivered"]) for r in items),rows=items)
    groups={key:stats([i for i in rows if key in i["tags"]]) for key in TAGS}
    return dict(all=stats(rows),groups=groups,unknown=work["missing_tags"])


def build(con, cfg, person, month, evidence, people):
    """Build the marketing facts for one month without persisting an award or a decision."""
    from .marketing_source import individual
    uid=person["b24_user_id"]
    v=evidence
    if str(v["leads"]["uid"])!=str(uid):
        raise ValueError("Автор не совпадает с профилем маркетолога")
    asof=v["leads"]["stamp"][:19]
    end=min(asof,common.month_bounds(month)[1].isoformat()+"T23:59:59")
    data=dict(month=month,asof=asof,cutoff=end,items={})
    companies=v["companies"]["rows"]
    leads=[row for row in v["leads"]["leads"] if str(row.get("author"))==str(uid)]
    evidence_by_id={lead["id"]:lead for lead in leads}
    for key,investment,goal in (("marketing_companies",False,50),("marketing_investments",True,10)):
        group=individual(leads,month,investment,companies,v["added"],cfg)
        for row in group:
            notes=evidence_by_id[row["id"]].get("notes",{}).get("in_month",{})
            row["signal"]=bool(notes.get("investment" if investment else "interest"))
            row["risk_note"]=bool(notes.get("checko"))
        potential=sum(i["strict"]=="review" for i in group)
        data["items"][key]=dict(total=len(group),eligible=sum(r["reason"]!="non_target" for r in group),
                                candidates=potential,goal=goal,percent=round(100*min(1,potential/goal),1),
                                rows=group)
    queue=(backlog(v["current"]["pending"],v["current"]["stamp"],cfg) if asof[:7]==month
           else historical_backlog(con,month,people,cfg,end))
    if queue is not None:
        if cfg.get("marketing",{}).get("processed_leads") is True:
            queue["processed"]=processed_leads(v.get("processed"),uid,month,cfg)
        for record in queue.get("rows", queue["overdue"]):
            record["url"]=object_url(cfg,"lead",record["id"])
    data["items"]["marketing_inbound"]=queue
    # Current CRM cards do not establish the previous month's audit. Always date this separately.
    review=[]
    for k,c in companies.items():
        if not c["client"]:
            continue
        missing=[f for f in ("name","inn","region","company_type","source","format") if not c[f]]
        if c["client_duplicate"]:
            missing.append("duplicate")
        if missing:
            review.append(dict(id=k,url=object_url(cfg,"company",k),missing=missing))
    tasks=_tasks(v,uid,month,end,cfg)
    groups=tasks["groups"]
    data["items"]["marketing_crm"]=dict(audit=v["companies"]["summary"],audit_date=asof,
        client_ids=[str(k) for k,c in companies.items() if c["client"]],
        issues=review,instructions=groups["instructions"],crm=groups["crm"],unknown=tasks["unknown"])
    data["items"]["marketing_materials"]=dict(groups["materials"],unknown=tasks["unknown"])
    data["items"]["marketing_discipline"]=tasks["all"]
    return data

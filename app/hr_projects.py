"""B24 project inputs for HR. One read per project, independent of dashboard staffing filters."""
import datetime as dt
import hashlib
import json
import re

from .common import db_lock, month_bounds
from .crm_links import object_url
from .kpi_review import RecordReview


def definition(rules, code):
    return next(row["params"] for row in rules["positions"]["hr"]["items"] if row["code"]==code)


def day(value):
    try:
        if not value or len(value)<10:
            return None
        parsed=dt.date.fromisoformat(value[:10])
        return parsed.isoformat() if 1900<=parsed.year<2200 else None
    except (ValueError,TypeError):
        return None


def _identifier(v):
    return str(v) if re.fullmatch(r"[1-9][0-9]{0,16}",str(v)) else None


def collect(reader, project, *, creator=None):
    """Use DATE_START, never the planned start or a deadline as a start."""
    fields=["ID","GROUP_ID","CREATED_BY","RESPONSIBLE_ID","TITLE","STATUS","PARENT_ID",
            "CREATED_DATE","DATE_START","DEADLINE","CLOSED_DATE"]
    filters={"GROUP_ID":int(project)}
    if creator is not None:
        filters["CREATED_BY"]=creator
    rows=reader.list_all("tasks.task.list",{"filter":filters,
                         "order":{"ID":"ASC"},"select":fields},key="tasks")
    tasks={}
    for raw in rows:
        key=_identifier(raw["id"])
        if not key or key in tasks or str(raw.get("groupId"))!=str(project):
            raise ValueError("Проверьте выгрузку задач проекта HR.")
        if creator is not None and int(raw["createdBy"])!=creator:
            continue
        times={k:reader.ekb(raw.get(src)) for k,src in (("created","createdDate"),("started","dateStart"),
               ("deadline","deadline"),("closed","closedDate"))}
        if not day(times["created"]) or any(value and not day(value) for value in times.values()):
            raise ValueError("Проверьте даты задач проекта HR.")
        tasks[key]=dict(id=key,creator=int(raw["createdBy"]),uid=int(raw.get("responsibleId") or 0),
                        title=str(raw.get("title") or "")[:200],status=str(raw['status']),
                        parent=_identifier(raw.get("parentId")),**times)
    return list(tasks.values())


def refresh(con, cfg, rules):
    from .marketing_source import Reader
    from .hr_trial import LOCAL
    reader=Reader(cfg["bitrix24"])
    stamp=dt.datetime.now(LOCAL).replace(tzinfo=None).isoformat(timespec="seconds")
    ok=True
    for code in ("hr_vacancy_time","hr_automation"):
        project=definition(rules,code)["project_id"]
        try:
            creator=None
            if code=="hr_automation":
                creator=cfg["zup"]["hr_trial"].get("hr_user_id")
                if type(creator) is not int or creator<=0:
                    raise ValueError("Не задан ID постановщика задач HR.")
            rows=collect(reader,project,creator=creator)
            with db_lock(),con:
                con.execute("""INSERT INTO hr_project_feeds(project,observed,payload) VALUES(?,?,?)
                    ON CONFLICT(project) DO UPDATE SET observed=excluded.observed,payload=excluded.payload
                    WHERE excluded.observed>=hr_project_feeds.observed""",
                    (project,stamp,json.dumps(rows,ensure_ascii=False,allow_nan=False)))
        except Exception as exc:
            ok=False
            print("HR · сохранена предыдущая выгрузка проекта",project,type(exc).__name__,flush=True)
    return ok


def read(con, project):
    record=con.execute("SELECT observed,payload FROM hr_project_feeds WHERE project=?",(str(project),)).fetchone()
    if not record:
        return None,[]
    return record[0],json.loads(record[1])


def _version(*fields):
    return hashlib.sha256(json.dumps(fields,ensure_ascii=False).encode()).hexdigest()[:24]


def candidate_tasks(con, cfg, params):
    project=params["project_id"]
    stamp,rows=read(con,project)
    tasks={}
    for t in rows:
        if t["status"]=="7":
            continue
        start=day(t.get("started")) or day(t["created"])
        if not start or start>stamp[:10]:
            continue
        closed=day(t.get('closed')) if t["status"]=="5" else None
        item=dict(id=t["id"],title=t.get("title",""),start=start,fallback=not day(t.get("started")),
                  closed=closed,deadline=day(t.get("deadline")),status=t["status"],
                  url=object_url(cfg,"task",t["id"],t.get("uid")))
        item["version"]=_version(project,t["id"],t.get("title"),start,closed,t["status"]=="5")
        tasks[t["id"]]=item
    return stamp,tasks


def open_searches(con, employee, month, stamp, tasks):
    """Display recruiting work without a matching hire. This list never feeds payroll."""
    first, last = month_bounds(month)
    if not stamp or stamp[:10] < first.isoformat():
        return None
    cutoff = min(last, dt.date.fromisoformat(stamp[:10]))
    asof = cutoff.isoformat()
    # Automatic links require a same-day closing. An open task can only be linked
    # explicitly. Check previous months too, without using future or removed hires.
    linked = {ref for ref, hired in con.execute("""
        SELECT l.task_choice, h.hired_on
          FROM hr_hire_links l JOIN hr_hires h ON h.event=l.event
         WHERE l.emp=? AND l.uid=? AND h.hired_on<=? AND l.task_choice IS NOT NULL
    """, (employee["login"], employee["b24_user_id"], asof))
              if ref in tasks and tasks[ref]["start"] <= hired}
    rows = []
    for task in tasks.values():
        if task["id"] in linked or task["start"] > asof:
            continue
        if task["status"] == "5" and (not task["closed"] or task["closed"] <= asof):
            continue
        row = {k:task[k] for k in ("id","title","url","start","fallback","deadline")}
        row["days"] = (cutoff - dt.date.fromisoformat(task["start"])).days
        rows.append(row)
    rows.sort(key=lambda t:(t["start"], t["id"]))
    return {"asof":asof, "rows":rows}


def resolve(row,tasks,choice,confirmation,unique_day):
    hired=row['date']
    exact=[t for t in tasks.values() if t['start']<=hired and t['closed']==hired]
    automatic=exact[0]["id"] if len(exact)==1 and unique_day else None
    selected=automatic if choice=="auto" else choice
    task=tasks.get(selected)
    if task and task['start']>hired:
        task=None
    days=(dt.date.fromisoformat(hired)-dt.date.fromisoformat(task["start"])).days if task else None
    difference=(dt.date.fromisoformat(task['closed'])-dt.date.fromisoformat(hired)).days if task and task["closed"] else None
    confirmed=bool(task and (difference==0 or (choice!="auto" and confirmation==task["version"])))
    return dict(choice=choice,automatic=automatic,selected=task['id'] if task else None,
                start=task['start'] if task else None,closed=task['closed'] if task else None,
                days=days,difference=difference,confirmed=confirmed,needs_confirmation=bool(task and not confirmed),
                version=task["version"] if task else "")


def attach(con, cfg, employee, month, params, report, links, *, details):
    stamp,tasks=candidate_tasks(con,cfg,params)
    rows=report["rows"]
    review=RecordReview(con,employee["login"],month,"hr_vacancy_time","hire")
    counts={}
    for row in rows:
        if row["event"] not in review.excluded:
            counts[row["date"]]=counts.get(row["date"],0)+1
    task_durations, durations = [], []
    unresolved = opened = consistent = different = 0
    on_time = missing_levels = missing_links = rejected = 0
    for index,row in enumerate(rows,1):
        memo=links[row["event"]]
        match=resolve(row,tasks,memo['task_choice'] or 'auto',memo['confirmed_version'],counts.get(row["date"])==1)
        row["recruitment"]=match
        # A same-day hire is a real zero. It must not fall through to the task.
        if row["days"] is not None:
            row.update(kpi_start=row["published"], kpi_days=row["days"], kpi_source="hh")
        elif match["selected"]:
            fallback = tasks[match["selected"]]["fallback"]
            row.update(kpi_start=match["start"], kpi_days=match["days"],
                       kpi_source="created" if fallback else "started")
        else:
            row.update(kpi_start=None, kpi_days=None, kpi_source=None)
        level = params["levels"].get(row["level"])
        days = row["kpi_days"]
        late_days = max(0, days - level["max"]) if level and days is not None else None
        row.update(late_days=late_days, on_time=None if late_days is None else late_days == 0)
        # A matched hh.ru publication is sufficient. Keep the task's own
        # confirmation intact in case HR later switches back to task timing.
        source_ready = row["kpi_source"] == "hh" or match["confirmed"]
        decision = review.apply(row["event"], f"Приём № {index}", True if source_ready else None)
        control = review.rows[-1]
        control["counted"] = source_ready and bool(decision) and row["on_time"] is not None
        if control["excluded"]:
            continue
        missing_levels += int(not level)
        missing_links += int(not source_ready)
        rejected += int(control["value"] == 0)
        if not control["counted"]:
            unresolved += 1
        else:
            if match["confirmed"]:
                task_durations.append(match["days"])
            durations.append(days)
            on_time += int(row["on_time"])
        if match["selected"]:
            if match["difference"] is None: opened+=1
            elif match["difference"]==0: consistent+=1
            else: different+=1
    report.update(project=str(params["project_id"]),project_title=params["project_title"],tasks_asof=stamp,
                  task_mean=sum(task_durations)/len(task_durations) if task_durations else None,
                  kpi_mean=sum(durations)/len(durations) if durations else None,
                  on_time=on_time, late=len(durations)-on_time,
                  missing_levels=missing_levels, missing_links=missing_links, rejected=rejected,
                  counted=len(durations),unresolved=unresolved,open_count=opened,matched_dates=consistent,
                  mismatches=different,review_rows=review.rows)
    if details:
        report["levels"] = params["levels"]
        report["tasks"]=sorted(tasks.values(),key=lambda t:(t["start"],t["id"]),reverse=True)
        report["open_searches"]=open_searches(con,employee,month,stamp,tasks)
    return report


def automation(con,cfg,employee,month,params,*,details=False):
    """Creation month and creator define the plan. Evaluate deadlines against the last real sample."""
    stamp,tasks=read(con,params['project_id'])
    result=dict(project=str(params["project_id"]),title=params["project_title"],asof=stamp,plan=None,done=None,
                no_deadline=0,late=0,review_rows=[])
    if not stamp or stamp[:7]<month:
        return result
    review=RecordReview(con,employee["login"],month,"hr_automation","it_task")
    done=0
    rows=[]
    for t in sorted(tasks,key=lambda x:(x['created'],x['id'])):
        if str(t["creator"])!=str(employee["b24_user_id"]) or t["created"][:7]!=month or t["created"]>stamp:
            continue
        deadline=t.get("deadline")
        closed=t.get("closed") if t["status"]=="5" else None
        auto=None
        if t["status"]=="7":
            state="cancelled"
            auto=False
        elif not deadline:
            state="no_deadline"
        elif t["status"]=="5" and not closed:
            state="unknown"
        else:
            limit=deadline+("T23:59:59" if len(deadline)==10 else "")
            auto=(closed or stamp)<=limit
            state=("done" if closed else "open") if auto else "late"
        chosen=review.apply(t["id"],"Задача № "+t["id"],auto)
        rev=review.rows[-1]
        rev["counted"]=bool(chosen)
        if not rev["excluded"]:
            done+=int(bool(chosen))
            result["late"]+=int(state=="late")
            result["no_deadline"]+=int(state=="no_deadline")
        if details and not rev["excluded"]:
            rows.append(dict(id=t["id"],title=t.get('title',''),created=t["created"],deadline=deadline,
                             closed=closed,state=state,parent=t.get('parent'),url=object_url(cfg,'task',t['id'],t['uid'])))
    if details:
        result["rows"]=rows
    result.update(done=done,plan=review.included_count,review_rows=review.rows)
    return result

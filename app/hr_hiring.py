"""Per-hire recruitment levels, hh.ru publications and verified Bitrix tasks."""
from collections import Counter
import datetime as dt
import hashlib
import json
import re
from .common import month_bounds


def event_key(hire):
    return hashlib.sha256("\0".join(("kpi-hire-v1",hire.org,hire.person,hire.day.isoformat())).encode()).hexdigest()


def store_hires(con, months, hires, asof):
    """Called inside the same transaction as the validated ZUP aggregates."""
    events = {}
    for hire in hires:
        day = hire.day.isoformat()
        if day[:7] not in months or hire.day > asof:
            continue
        # The key identifies this employment episode only. Neither upstream key is stored.
        key = event_key(hire)
        events[key] = (key,day,hire.position.strip()[:200])
    first, last = month_bounds(months[0])[0], month_bounds(months[-1])[1]
    con.execute("DELETE FROM hr_hires WHERE hired_on BETWEEN ? AND ?",(first.isoformat(),last.isoformat()))
    con.executemany("INSERT INTO hr_hires(event,hired_on,position) VALUES(?,?,?)",events.values())


def store_publications(con, entries, observed=None):
    """Preserve different publication days for a reposted ID, including old archives."""
    seen = (observed or dt.datetime.now(dt.timezone(dt.timedelta(hours=5))).date()).isoformat()
    prepared = {}
    for entry in entries:
        row = entry["row"]
        vacancy = str(row["id"])
        title, city = row["name"].strip(), (row.get("city") or "").strip()
        published = dt.datetime.fromisoformat(entry["published"]).date()
        closed = dt.datetime.fromisoformat(entry["closed"]).date() if entry.get("closed") else None
        if (not re.fullmatch(r"[1-9]\d{0,16}",vacancy) or not title or
                (closed is not None and closed < published)):
            raise ValueError("Неполные данные публикации hh.ru.")
        key = vacancy,published.isoformat()
        if key in prepared and prepared[key][2] is None:
            continue
        prepared[key] = (*key,closed.isoformat() if closed else None,title[:200],city[:100],seen)
    con.executemany("""INSERT INTO hr_publications(vacancy,published,closed,title,city,seen_on)
        VALUES(?,?,?,?,?,?) ON CONFLICT(vacancy,published) DO UPDATE SET
        closed=excluded.closed,title=excluded.title,city=excluded.city,seen_on=excluded.seen_on
        WHERE excluded.seen_on>=hr_publications.seen_on""",prepared.values())


def _words(text):
    return " ".join(re.sub(r"[\W_]+"," ",text.casefold().replace("ё","е")).split())


def _rank(position, title):
    job = _words(position)
    name = _words(title)
    if not job or not name:
        return 0
    if job == name:
        return 3
    if len(job.split()) > 1 and job == _words(re.sub(r"\([^()]*\)"," ",title)):
        return 2
    if len(job.split()) > 1 and f" {job} " in f" {name} ":
        return 1
    return 0


def _options(con, month):
    end = month_bounds(month)[1].isoformat()
    offers = {}
    for r in con.execute("""SELECT vacancy,published,closed,title,city,seen_on FROM hr_publications
                            WHERE published<=? ORDER BY published DESC,vacancy""",(end,)):
        item = dict(r)
        item["key"] = item["vacancy"] + ":" + item["published"]
        offers[item["key"]] = item
    return offers


def _approval_days(approved, hired):
    """Calendar days from candidate approval to the ZUP hire, for information only."""
    if not isinstance(approved,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",approved) or approved>hired:
        return None
    try:
        return (dt.date.fromisoformat(hired)-dt.date.fromisoformat(approved)).days
    except ValueError:
        return None


def _resolve(row, offers):
    job, day = row["position"], row["hired_on"]
    choice = row["choice"] or "auto"
    ranked = []
    for key, vacancy in offers.items():
        if vacancy["published"] > day:
            continue
        rank = _rank(job,vacancy["title"])
        # A repost must not erase the earlier publication interval. An active snapshot
        # only proves availability up to the last day the opening was actually seen.
        during = day <= (vacancy["closed"] or vacancy["seen_on"])
        if rank:
            ranked.append((during,rank,vacancy["published"],key))
    ranked.sort(reverse=True)
    automatic = None
    if ranked and ranked[0][0] and ranked[0][1] >= 2:
        # Only an unambiguous exact position (possibly with a parenthetical qualifier).
        best = [key for active,score,_,key in ranked if active and score >= 2]
        if len(best)==1:
            automatic = best[0]
    selected = automatic if choice=="auto" else choice
    offer = offers.get(selected)
    if offer and offer["published"] > day:
        offer = None
    outcome = "external" if choice=="external" else "manual" if choice!="auto" and offer else (
        "automatic" if offer else "review")
    publication = offer["published"] if offer else None
    days = (dt.date.fromisoformat(day)-dt.date.fromisoformat(publication)).days if publication else None
    actual = _approval_days(row["approved_on"],day)
    return dict(event=row["event"], date=day, position=job, choice=choice, revision=row["updated"] or "",
                approved_on=row["approved_on"] if actual is not None else None, approval_days=actual,
                suggested=[r[3] for r in ranked], auto=automatic, selected=selected if offer else None,
                status=outcome, days=days, published=publication, level=row["level"])


def report(con, employee, month, expected, *, details=False, config=None, params=None):
    first,last = month_bounds(month)
    hires = list(con.execute("""SELECT h.event,h.hired_on,h.position,l.choice,l.updated,l.approved_on,l.task_choice,l.confirmed_version,l.level FROM hr_hires h
              LEFT JOIN hr_hire_links l ON l.event=h.event AND l.emp=? AND l.uid=?
              WHERE h.hired_on BETWEEN ? AND ? ORDER BY h.hired_on,h.position,h.event""",
              (employee["login"], employee["b24_user_id"], first.isoformat(), last.isoformat())))
    valid = expected is not None and len(hires)==expected
    offers = _options(con,month) if hires and valid else {}
    rows = [_resolve(h,offers) for h in hires] if valid else []
    result = {}
    if params is not None:
        from . import hr_projects,hr_quality
        result["rows"]=rows
        hr_projects.attach(con,config or {},employee,month,params,result,{r["event"]:r for r in hires},details=details)
        # Verify the full ZUP import before applying month-specific exclusions to the displayed totals.
        rows = [r for r,review in zip(rows,result["review_rows"]) if not review["excluded"]]
        result.pop("rows")
        if details:
            staff=hr_quality.read(con,month) or {}
            names={r["event"]:r["name"] for r in staff.get("rows",[])}
            for row in rows:
                row["name"]=names.get(row["event"],"")
            _approval_details(con,employee,result)
    counts = Counter(r["status"] for r in rows)
    durations = [r["days"] for r in rows if r["days"] is not None]
    approvals = [r["approval_days"] for r in rows if r["approval_days"] is not None]
    result.update(complete=valid, total=len(rows) if valid else expected, matched=len(durations),pending=counts["review"],
                  approved=len(approvals), missing_approvals=len(rows)-len(approvals),
                  approval_mean=sum(approvals)/len(approvals) if approvals else None,
                  automatic=counts["automatic"], manual=counts["manual"], external=counts["external"],
                  days=sum(durations), mean=sum(durations)/len(durations) if durations else None)
    if details:
        upper = max((r["date"] for r in rows),default="")
        result.update(rows=rows, offers=[v for v in offers.values() if v["published"]<=upper])
    return result


def _approval_details(con,employee,report):
    """Pending dates stay with the task across month changes until explicitly assigned."""
    searches=report.get("open_searches")
    if not searches:
        return
    asof=searches["asof"]
    key=(employee["login"],employee["b24_user_id"])
    saved={r["task"]:r for r in con.execute("""
        SELECT task, dates, updated FROM hr_task_approvals WHERE emp=? AND uid=? AND project=?
    """,(*key,report["project"]))}
    # A previous month may show the candidate before their later hire.
    later={}
    for task,approved in con.execute("""
        SELECT l.task_choice,l.approved_on FROM hr_hire_links l JOIN hr_hires h ON h.event=l.event
         WHERE l.emp=? AND l.uid=? AND h.hired_on>? AND l.approved_on<=?
    """,(*key,asof,asof)):
        later.setdefault(task,[]).append(approved)
    for task in report["tasks"]:
        row=saved.get(task["id"])
        pending=json.loads(row["dates"]) if row else []
        task["approval_revision"]=row["updated"] if row else ""
        task["approval_dates"]=[d for d in pending if d<=asof]
        task["later_hire_approvals"]=sorted(later.get(task["id"],[]))


def _edit_pending(view, tasks, changes):
    searches=view.get("open_searches")
    if not isinstance(changes,list) or len(changes)>len(tasks) or (changes and not searches):
        raise ValueError("Проверьте список утверждений.")
    changed=set()
    for change in changes:
        key=change.get("task_id") if isinstance(change,dict) else None
        task=tasks.get(key) if isinstance(key,str) else None
        if not task or key in changed or task["start"]>searches["asof"]:
            raise ValueError("Задача подбора недоступна за выбранный период.")
        if task["version"]!=change.get("task_version") or task["approval_revision"]!=change.get("revision"):
            raise ValueError("Задача или утверждения изменились. Обновите карточку.")
        if (task["status"]=="5" and (not task["closed"] or task["closed"]<=searches["asof"])
                and not task["approval_dates"]):
            raise ValueError("По закрытой задаче укажите дату в записи приёма.")
        dates=change.get("dates")
        if not isinstance(dates,list) or any(_approval_days(d,searches["asof"]) is None for d in dates):
            raise ValueError("Укажите дату утверждения не позже даты отчёта.")
        task["approval_dates"]=sorted(dates)
        changed.add(key)
    return changed


def _write_pending(con,employee,view,task,author):
    key=(employee["login"],employee["b24_user_id"],view["project"],task["id"])
    row=con.execute("""SELECT dates, updated FROM hr_task_approvals
                       WHERE emp=? AND uid=? AND project=? AND task=?""",key).fetchone()
    if (row["updated"] if row else "")!=task["approval_revision"]:
        raise ValueError("Утверждения уже изменены. Обновите карточку.")
    # Editing November must not delete dates entered for December.
    later=[d for d in json.loads(row["dates"]) if d>view["open_searches"]["asof"]] if row else []
    dates=task["approval_dates"]+later
    con.execute("""INSERT INTO hr_task_approvals(emp,uid,project,task,dates,author,updated)
                  VALUES(?,?,?,?,?,?,?) ON CONFLICT(emp,uid,project,task) DO UPDATE SET
                  dates=excluded.dates,author=excluded.author,updated=excluded.updated""",
                (*key,json.dumps(dates),author,dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")))


def save(con, employee, month, body, author, expected, *, config, params):
    view = report(con,employee,month,expected,details=True,config=config,params=params)
    tasks={r["id"]:r for r in view["tasks"]}
    changed=_edit_pending(view,tasks,body.get("task_approvals",[]))
    changes = body.get("links",[] if "task_approvals" in body else [body])
    if not isinstance(changes,list) or (not changes and not changed) or len(changes)>len(view["rows"]):
        raise ValueError("Выберите приёмы за этот месяц.")
    indexed = {row["event"]:row for row in view["rows"]}
    for change in changes:
        event = change.get("event") if isinstance(change,dict) else None
        if not isinstance(event,str) or event not in indexed:
            raise ValueError("Приём отсутствует в расчёте за этот месяц. Обновите карточку.")
        consumed=_store_link(con,employee,change,author,indexed.pop(event),view["offers"],tasks,params["levels"])
        if consumed:
            changed.add(consumed)
    for task_id in changed:
        _write_pending(con,employee,view,tasks[task_id],author)


def _store_link(con,employee,body,author,selected,offers,tasks,levels):
    if body.get("revision") != selected["revision"]:
        raise ValueError("Данные приёма уже изменены. Обновите карточку.")
    if not any(k in body for k in ("choice","task_id","approved_on","level")):
        raise ValueError("Выберите звено, укажите дату утверждения или измените привязку.")
    level = body.get("level", selected["level"])
    if level is not None and (not isinstance(level, str) or level not in levels):
        raise ValueError("Выберите звено из списка.")
    approved = body.get("approved_on",selected["approved_on"])
    if approved is not None and _approval_days(approved,selected["date"]) is None:
        raise ValueError("Укажите корректную дату утверждения не позже даты приёма в ЗУП.")
    choice = body.get("choice",selected["choice"])
    if "choice" in body and choice not in ("auto","external","review") and not any(
            x["key"] == choice and x["published"] <= selected["date"] for x in offers):
        raise ValueError("Выберите вакансию, опубликованную не позже даты приёма.")
    current=selected["recruitment"]
    task_id=current["choice"]
    confirmed=current["version"] if current["confirmed"] and task_id not in ("auto","review") else None
    if "task_id" in body:
        task_id=body["task_id"]
        if not isinstance(task_id,str) or type(body.get("confirm",False)) is not bool:
            raise ValueError("Проверьте задачу подбора и подтверждение.")
        confirmed=None
        if task_id not in ("auto","review"):
            task=tasks.get(task_id)
            if not task or task["start"]>selected["date"]:
                raise ValueError("Задача должна относиться к проекту подбора и начаться не позже приёма.")
            if body.get("task_version")!=task["version"]:
                raise ValueError("Задача изменилась в Б24. Обновите карточку и сверьте даты.")
            if body.get("confirm"):
                confirmed=task["version"]
    consumed=None
    if "take_approval" in body:
        take=body["take_approval"]
        selected_task=current["automatic"] if task_id=="auto" else task_id
        source=tasks.get(selected_task)
        if (not source or not isinstance(take,dict) or take.get("task_id")!=selected_task
                or take.get("revision")!=source.get("approval_revision")
                or "approved_on" not in body or approved not in source.get("approval_dates",[])):
            raise ValueError("Дата больше недоступна для этой задачи. Проверьте утверждения.")
        source["approval_dates"].remove(approved)
        consumed=selected_task
    # Editing a level or date alone never confirms or revokes the existing task.
    con.execute("""INSERT INTO hr_hire_links(emp,uid,event,choice,task_choice,confirmed_version,approved_on,level,author,updated)
                  VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(emp,uid,event) DO UPDATE SET
                  choice=excluded.choice,
                  task_choice=CASE WHEN ? THEN excluded.task_choice ELSE hr_hire_links.task_choice END,
                  confirmed_version=CASE WHEN ? THEN excluded.confirmed_version ELSE hr_hire_links.confirmed_version END,
                  approved_on=excluded.approved_on,level=excluded.level,author=excluded.author,updated=excluded.updated""",
                (employee["login"],employee["b24_user_id"],selected["event"],choice,task_id,confirmed,approved,level,author,
                 dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"),"task_id" in body,"task_id" in body))
    return consumed

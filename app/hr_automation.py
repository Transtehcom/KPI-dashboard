"""KPI 5 from the local task ledger only. No Bitrix requests or mutations."""
import datetime as dt
import json
import re
from .common import month_add, month_bounds
from .crm_links import object_url
from .marketing_kpi import state_at
from .workload import LOOKBACK_DAYS


def projects(con):
    options = {}
    for key, title in con.execute("""SELECT project_id,project FROM task_ledger
                WHERE project_id IS NOT NULL AND project_id<>'' ORDER BY created DESC,id DESC"""):
        if re.fullmatch(r"[1-9]\d{0,16}",str(key)):
            name = str(title or "").strip()[:180]
            if str(key) not in options or options[str(key)] == "Проект "+str(key):
                options[str(key)] = name or "Проект "+str(key)
    return dict(sorted(options.items(),key=lambda item:(item[1].casefold(),item[0])))


def _choice(con, employee, month):
    return con.execute("""SELECT since,project,title,updated FROM hr_project_choice
        WHERE emp=? AND uid=? AND since<=? ORDER BY since DESC LIMIT 1""",
        (employee["login"],employee["b24_user_id"],month)).fetchone()


def _last(con):
    row = con.execute("""SELECT started FROM sync_log WHERE status='ok'
        AND instr(message,'task_ledger')>0 ORDER BY id DESC LIMIT 1""").fetchone()
    return row[0] if row else None


def _count(con, config, project, month, stamp, *, details):
    """Deadline month defines the plan. Restore status and deadlines at month-end."""
    end = month_bounds(month)[1].isoformat()+"T23:59:59"
    cutoff = min(stamp,end)
    stats = dict(plan=0,done=0,review=0,late=0,children=0,cancelled=0,no_deadline=0,asof=stamp)
    rows = []
    for source in con.execute("""SELECT id,title,status,created,uid,closed,deadline,parent,history
            FROM task_ledger WHERE project_id=? ORDER BY deadline,id""",(project,)):
        if not source["created"] or source["created"]>cutoff:
            continue
        try:
            row, _ = state_at(source,cutoff)
        except (ValueError,TypeError,KeyError,IndexError):
            # A broken history must not turn a partial plan into a payment.
            return dict(plan=None,done=None,asof=stamp)
        deadline = row.get("deadline")
        if not deadline:
            if row["parent"] in (None,"","0",0) and row["status"]!="7":
                stats["no_deadline"]+=1
            continue
        if deadline[:7] != month:
            continue
        if row["parent"] not in (None,"","0",0):
            stats["children"]+=1
            continue
        if row["status"]=="7":
            stats["cancelled"]+=1
            continue
        done = row["status"]=="5" and bool(row.get("closed")) and row["closed"]<=cutoff
        review = row["status"]=="4"
        late = not done and not review and deadline<cutoff
        stats["plan"]+=1
        stats["done"]+=int(done)
        stats["review"]+=int(review)
        stats["late"]+=int(late)
        if details:
            rows.append(dict(id=str(row["id"]),title=str(row.get("title") or "")[:200],
                             deadline=deadline[:10],closed=row["closed"][:10] if done else None,
                             state="done" if done else "review" if review else "late" if late else "open",
                             url=object_url(config,"task",row["id"],row.get("uid"))))
    if details:
        stats["rows"]=rows
    return stats


def _within_window(month, stamp):
    if not stamp:
        return False
    first = month_bounds(month)[0]
    day = dt.date.fromisoformat(stamp[:10])
    return day-dt.timedelta(days=LOOKBACK_DAYS) <= first <= day


def report(con, config, employee, month, *, details=False):
    choice = _choice(con, employee, month)
    key = choice["project"] if choice else ""
    result = dict(project=key, title=choice["title"] if key else "", since=choice["since"] if choice else "",
                  revision=choice["updated"] if choice else "", plan=None, done=None)
    if not details and not key:
        return result
    stamp = _last(con)
    if details:
        options = projects(con)
        if key and key not in options:
            options[key]=result["title"]
        result["options"] = []
        for project, name in options.items():
            entry = {"id":project, "name":name}
            if _within_window(month,stamp):
                stats = _count(con,config,project,month,stamp,details=False)
                entry.update(plan=stats["plan"],done=stats["done"])
            result["options"].append(entry)
    if not key:
        return result
    if _within_window(month,stamp):
        result.update(_count(con,config,key,month,stamp,details=details))
    else:
        saved = con.execute("""SELECT payload FROM hr_project_history
            WHERE emp=? AND uid=? AND month=? AND project=?""",
            (employee["login"],employee["b24_user_id"],month,key)).fetchone()
        if saved:
            result.update(json.loads(saved[0]),archived=True)
    return result


def remember(con, config, employee, month):
    """Keep aggregate figures after the limited task history rolls forward."""
    choice = _choice(con,employee,month)
    if not choice or not choice["project"]:
        return
    stamp = _last(con)
    if not _within_window(month, stamp):
        return
    stats = _count(con,config,choice["project"],month,stamp,details=False)
    if stats['plan'] is None:
        return
    con.execute("""INSERT OR REPLACE INTO hr_project_history(emp,uid,month,project,observed,payload)
        VALUES(?,?,?,?,?,?)""",
        (employee["login"],employee["b24_user_id"],month,choice["project"],stamp,json.dumps(stats)))


def store_recent(con, config, employee):
    stamp = _last(con)
    if stamp and employee:
        for delta in range(-4,1):
            remember(con,config,employee,month_add(stamp[:7],delta))


def save(con, config, employee, month, body, author):
    choice = _choice(con,employee,month)
    if body.get("revision") != (choice["updated"] if choice else ""):
        raise ValueError("Выбор проекта уже изменился. Обновите карточку.")
    key = body.get("project")
    options = projects(con)
    if not isinstance(key,str) or (key and key not in options):
        raise ValueError("Выберите проект из загруженных задач Битрикс24.")
    con.execute("""INSERT OR REPLACE INTO hr_project_choice(emp,uid,since,project,title,author,updated)
                  VALUES(?,?,?,?,?,?,?)""",
        (employee["login"], employee["b24_user_id"],month,key,options.get(key,""),author,
         dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")))
    remember(con,config,employee,month)

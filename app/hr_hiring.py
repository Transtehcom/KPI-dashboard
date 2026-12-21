"""HR approval dates and supplementary hh.ru links for individual ZUP hiring episodes."""
from collections import Counter
import datetime as dt
import hashlib
import re
from .common import month_bounds


def store_hires(con, months, hires, asof):
    """Called inside the same transaction as the validated ZUP aggregates."""
    events = {}
    for hire in hires:
        day = hire.day.isoformat()
        if day[:7] not in months or hire.day > asof:
            continue
        # The key identifies this employment episode only. Neither upstream key is stored.
        key = hashlib.sha256("\0".join(("kpi-hire-v1",hire.org,hire.person,day)).encode()).hexdigest()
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
    """Missing or invalid dates must never earn an automatic bonus."""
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
                status=outcome, days=days)


def report(con, employee, month, expected, *, details=False):
    first,last = month_bounds(month)
    hires = list(con.execute("""SELECT h.event,h.hired_on,h.position,l.choice,l.updated,l.approved_on FROM hr_hires h
              LEFT JOIN hr_hire_links l ON l.event=h.event AND l.emp=? AND l.uid=?
              WHERE h.hired_on BETWEEN ? AND ? ORDER BY h.hired_on,h.position,h.event""",
              (employee["login"], employee["b24_user_id"], first.isoformat(), last.isoformat())))
    valid = expected is not None and len(hires)==expected
    offers = _options(con,month) if hires and valid else {}
    rows = [_resolve(h,offers) for h in hires] if valid else []
    counts = Counter(r["status"] for r in rows)
    durations = [r["days"] for r in rows if r["days"] is not None]
    approvals = [r["approval_days"] for r in rows if r["approval_days"] is not None]
    result = dict(complete=valid, total=expected, matched=len(durations), pending=counts["review"],
                  approved=len(approvals), missing_approvals=len(rows)-len(approvals),
                  approval_mean=sum(approvals)/len(approvals) if approvals else None,
                  automatic=counts["automatic"], manual=counts["manual"], external=counts["external"],
                  days=sum(durations), mean=sum(durations)/len(durations) if durations else None)
    if details:
        upper = max((r["date"] for r in rows),default="")
        result.update(rows=rows, offers=[v for v in offers.values() if v["published"]<=upper])
    return result


def save(con, employee, month, body, author, expected):
    view = report(con,employee,month,expected,details=True)
    changes = body.get("links",[body])
    if not isinstance(changes,list) or not 1 <= len(changes) <= len(view["rows"]):
        raise ValueError("Выберите приёмы за этот месяц.")
    indexed = {row["event"]:row for row in view["rows"]}
    for change in changes:
        event = change.get("event") if isinstance(change,dict) else None
        if not isinstance(event,str) or event not in indexed:
            raise ValueError("Приём отсутствует в расчёте за этот месяц. Обновите карточку.")
        _store_link(con,employee,change,author,indexed.pop(event),view["offers"])


def _store_link(con,employee,body,author,selected,offers):
    if body.get("revision") != selected["revision"]:
        raise ValueError("Данные приёма уже изменены. Обновите карточку.")
    if "choice" not in body and "approved_on" not in body:
        raise ValueError("Укажите дату утверждения или измените привязку.")
    approved = body.get("approved_on",selected["approved_on"])
    if approved is not None and _approval_days(approved,selected["date"]) is None:
        raise ValueError("Укажите корректную дату утверждения не позже даты приёма в ЗУП.")
    choice = body.get("choice",selected["choice"])
    if choice not in ("auto","external","review") and not any(
            x["key"] == choice and x["published"] <= selected["date"] for x in offers):
        raise ValueError("Выберите вакансию, опубликованную не позже даты приёма.")
    con.execute("""INSERT OR REPLACE INTO hr_hire_links(emp,uid,event,choice,approved_on,author,updated)
                   VALUES(?,?,?,?,?,?,?)""",
                (employee["login"],employee["b24_user_id"],selected["event"],choice,approved,author,
                 dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")))

"""Monthly adaptation plans. A hire, not a person, is the unit of tracking."""
from datetime import date, datetime, timezone

from . import hr_quality
from .common import db_lock, month_bounds
from .hr_trial import shift
from .kpi_review import RecordReview

CODE = "hr_productivity"
KIND = "productivity"


def _saved(con, employee):
    # A rejected date does not end the adaptation. The employee can finish in a later month.
    return {r["event"]:r for r in con.execute("""
        SELECT a.event,a.passed_on,a.updated,d.approved
          FROM hr_adaptations a LEFT JOIN kpi_decisions d
            ON d.emp=a.emp AND d.ref=a.event AND d.month=substr(a.passed_on,1,7)
           AND d.code=? AND d.kind=?
         WHERE a.emp=? AND a.uid=?
    """,(CODE,KIND,employee["login"],employee["b24_user_id"]))}


def report(con, employee, month, *, details=False):
    data = hr_quality.read(con,month)
    if not data:
        return None
    first,last = month_bounds(month)
    at = date.fromisoformat(data["at"])
    if not first <= at <= last:
        return None
    observed = date.fromisoformat(data.get("observed",data["at"]))
    saved = _saved(con,employee)
    review = RecordReview(con,employee["login"],month,CODE,KIND)
    roster = sorted(data["rows"]+data.get("adaptation_only",[]),key=lambda r:(r["hire"],r["event"]))
    rows, previous, upcoming = [], [], []
    totals = dict(plan=0,passed=0,pending=0,expired=0,dismissed=0)
    for person in roster:
        if person["no_trial"] or not person["end"]:
            continue
        hired = date.fromisoformat(person["hire"])
        deadline = min(shift(hired,3),date.fromisoformat(person["end"]))
        left = date.fromisoformat(person["left"]) if person["left"] else None
        if hired > at or deadline < first or (left and left < first):
            continue
        limit = min(deadline,at,left or at)
        event = person["event"]
        # December 2026 is the first open period with a full-month minimum.
        eligible = shift(hired,1) if month >= "2026-12" else hired
        if eligible > deadline or (left and left < eligible):
            continue
        if eligible > at:
            if details and eligible <= last and event not in review.excluded:
                upcoming.append(dict(name=person["name"],position=person["position"],
                                     hire=person["hire"],eligible_on=eligible.isoformat()))
            continue
        old = saved.get(event)
        marked = date.fromisoformat(old["passed_on"]) if old and old["passed_on"] else None
        passed = marked if marked and hired <= marked <= limit and old["approved"]!=0 else None
        if details:
            member = dict(event=event, name=person["name"],position=person["position"],
                          hire=person["hire"], deadline=deadline.isoformat(),left=person["left"],
                          remaining=max(0,(deadline-at).days), limit=limit.isoformat(),
                          passed_on=marked.isoformat() if marked and marked<=at else None,
                          later_month=marked.strftime("%Y-%m") if marked and marked>at else None,
                          revision=old["updated"] if old else "")
        if passed and passed < first:
            # Backdated entries (including months before this KPI launched) remain editable.
            if details and event not in review.excluded:
                previous.append(member)
            continue
        expired = deadline<=at and observed>deadline
        auto = bool(passed) if passed or left or expired else None
        decision = review.apply(event, f"Сотрудник № {len(review.rows)+1}", auto)
        control = review.rows[-1]
        control["dated"] = bool(marked and first <= marked <= limit)
        control["counted"] = bool(decision and control["dated"])
        if control["counted"]:
            state = "passed"
        elif left:
            state = "dismissed"
        elif expired:
            state = "expired"
        else:
            state = "pending"
        if not control["excluded"]:
            totals["plan"] += 1
            totals[state] += 1
        if details and not control["excluded"]:
            rows.append(dict(member,state=state,excluded=False,
                             rejected=bool(marked and marked<=at and old["approved"]==0)))
    result = dict(totals, at=data["at"],review_rows=review.rows)
    if details:
        result.update(rows=rows,previous=previous,upcoming=upcoming)
    return result


def save(engine, employee, month, body, author):
    from .hr_kpi import facts
    if not employee or employee.get("position") != "hr":
        raise ValueError("Сотруднику не назначен KPI HR.")
    with db_lock(), engine.con:
        card = engine.compute(employee["login"],month)
        snap = facts(engine.con,engine.config,employee,engine._ctx(month))
        if card["draft"] or card["absent"] or not snap["editable"]:
            raise ValueError("За этот месяц отметить адаптацию нельзя.")
        view = report(engine.con,employee,month,details=True)
        if not view:
            raise ValueError("Сначала загрузите данные ЗУП за этот месяц.")
        current = {row["event"]:row for row in view["rows"] + view["previous"]}
        changes = body.get("changes")
        if not isinstance(changes,list) or not 1<=len(changes)<=len(current):
            raise ValueError("Выберите сотрудников для отметки об адаптации.")
        updates = []
        for change in changes:
            event = change.get("event") if isinstance(change,dict) else None
            row = current.pop(event,None) if isinstance(event,str) else None
            if not row or "passed_on" not in change or row.get("excluded"):
                raise ValueError("Запись недоступна для изменения в этом месяце.")
            if row["later_month"] or row["revision"]!=change.get("revision"):
                raise ValueError("Уже есть более поздняя отметка. Обновите карточку и проверьте дату.")
            value = change["passed_on"]
            if value is not None:
                try:
                    valid = (isinstance(value,str) and date.fromisoformat(value).isoformat()==value
                             and row["hire"]<=value<=row["limit"])
                except ValueError:
                    valid = False
                if not valid:
                    raise ValueError("Выберите дату с момента приёма до конца адаптации, увольнения или даты отчёта.")
            updates.append((employee["login"],employee["b24_user_id"],event,value,author,
                            datetime.now(timezone.utc).isoformat(timespec="microseconds")))
        engine.con.executemany("""INSERT INTO hr_adaptations(emp,uid,event,passed_on,author,updated)
            VALUES(?,?,?,?,?,?) ON CONFLICT(emp,uid,event) DO UPDATE SET
            passed_on=excluded.passed_on,author=excluded.author,updated=excluded.updated""",updates)

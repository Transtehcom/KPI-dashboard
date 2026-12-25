"""HR payroll calculations from the local data, without names or raw ZUP identifiers."""
import json
import math

from . import hr_adaptation, hr_hiring, hr_projects, hr_quality, hr_trial as source
from .common import db_lock
from .crm_links import object_url

def owner(config):
    """Keep the original HR mapping. Don't attribute the same cohort to a second profile."""
    uid = ((config.get("zup") or {}).get("hr_trial") or {}).get("hr_user_id")
    if type(uid) is not int or uid <= 0:
        return None
    people = [p for p in config.get("employees", []) if p.get("position") == "hr"
              and p.get("b24_user_id") == uid]
    return people[0] if len(people) == 1 else None


def _snapshot(con, config, employee, month):
    if not source.enabled(config):
        return {}, {}
    data = source.report(con, config, details=True)
    row = next((r for r in data.get("months", []) if r["month"] == month), None)
    if row:
        return row, {key: data.get(key) for key in ("asof", "updated", "error", "tasks_asof", "context")}
    saved = con.execute("SELECT * FROM hr_kpi_months WHERE month=?", (month,)).fetchone()
    if saved:
        row = json.loads(saved["payload"])
        same_owner = saved["task_owner"] == employee["b24_user_id"]
        row["tasks"] = json.loads(saved["tasks"]) if same_owner and saved["tasks"] else None
        return row, {"asof": saved["observed"], "updated": saved["updated"], "archived": True,
                     "tasks_asof": saved["tasks_asof"] if same_owner else None, "context": []}
    return {}, {"error": data.get("error"), "context": []}


def facts(con, config, employee, ctx):
    """One view of the selected month is used for all HR components."""
    if "hr" not in ctx:
        month = ctx["month"]
        selected = owner(config)
        assigned = bool(selected and selected["login"] == employee["login"])
        row, summary = {}, {}
        if assigned and not ctx["future"]:
            row, summary = _snapshot(con, config, employee, month)
        ctx["hr"] = {"data": row, "summary": summary, "editable": assigned and not ctx["future"],
                     "assigned": assigned}
    return ctx["hr"]


def _extra(label, value):
    return {"label":label, "value":value if value is not None else "—"}


def _month(month):
    return month[5:7] + "." + month[:4]


def _review_assignments(engine, employee, ctx, tasks, result):
    if "rows" not in tasks:
        return tasks  # Earlier archives have totals only.
    review = engine._record_review(employee, ctx, "hr_discipline", "assignment")
    completed = violations = 0
    for task in tasks["rows"]:
        ref = task["id"]
        late = task["violations"]
        label = f"Поручение № {ref} · нарушений срока по Б24: {late}"
        accepted = review.apply(ref, label, not late)
        review.rows[-1]["url"] = object_url(engine.config,"task",ref,employee["b24_user_id"])
        if ref not in review.excluded:
            completed += int(task["completed"])
            violations += 0 if accepted else max(late, 1)
    result["review_rows"] = review.rows
    total = review.included_count
    percent = math.floor(max(0, 100 - violations / total * 100) + .5) if total else None
    return dict(total=total, completed=completed, violations=violations, efficiency=percent)


def calculate(engine, employee, ctx, code, params):
    from .engine import comp, SRC_B24
    source_zup = "1С ЗУП"
    snap = facts(engine.con, engine.config, employee, ctx)
    row = snap["data"]
    result = {"components": [], "extra": []}
    extra, components = result["extra"], result["components"]
    target = params["target"]
    if not snap["assigned"]:
        result["hr_note"] = "Нужно проверить привязку должности к ответственному HR."
        result["hr_state"] = "nodata"
    if code == "hr_vacancy_time":
        stats = hr_hiring.report(engine.con,employee,ctx["month"],row.get("hired"),
                                  config=engine.config,params=params) if snap["editable"] else None
        ratio = None
        if stats:
            result["review_rows"] = stats["review_rows"]
            extra.append(_extra("Приёмов в KPI", stats["total"]))
            if not stats["complete"]:
                result.update(hr_state="nodata", hr_note="Ждём полную загрузку приёмов из ЗУП.")
            elif not stats["total"]:
                ratio = 1.0
                result["hr_note"] = "В расчёте нет приёмов. KPI выполнен полностью."
            else:
                extra.extend(_extra(label, stats[key]) for key, label in (
                    ("on_time", "В срок"), ("late", "С просрочкой"), ("unresolved", "Нужно проверить"),
                    ("missing_levels", "Не выбрано звено"), ("missing_links", "Проверить задачу"),
                    ("matched_dates", "Даты совпадают"), ("mismatches", "Даты расходятся"),
                    ("open_count", "Приёмы с открытой задачей")))
                if stats["missing_links"] and not stats["tasks_asof"]:
                    result.update(hr_state="nodata", hr_note="Для приёмов без публикации на hh.ru нужны задачи подбора из Б24. Задачи ещё не загружены.")
                else:
                    # Each included hire has one vote. Hold payment until all are reviewed.
                    if stats["counted"]:
                        ratio = stats["on_time"] / stats["total"]
                    if stats["unresolved"]:
                        checks = []
                        if stats["missing_levels"]:
                            checks.append("выберите звено")
                        if stats["missing_links"]:
                            checks.append("выберите вакансию hh.ru или подтвердите задачу Б24")
                        if stats["rejected"]:
                            checks.append("проверьте решения «Нет»")
                        result.update(hr_state="awaiting", hr_note="В разделе «Подбор сотрудников» " + ", ".join(checks) + ".")
        components.append(comp("Доля приёмов в срок", ratio, target, "%", source="hh.ru + Битрикс24 + 1С ЗУП"))
    elif code == "hr_productivity":
        adaptation=hr_adaptation.report(engine.con,employee,ctx["month"]) if snap["editable"] and row else None
        ratio=None
        if adaptation:
            result["review_rows"]=adaptation["review_rows"]
            extra.extend(_extra(label,adaptation[key]) for key,label in (
                ("plan","В плане на месяц"), ("passed","Прошли адаптацию"),
                ("pending","Продолжают адаптацию"), ("expired","Без отметки к концу срока"),
                ("dismissed","Уволены без адаптации")))
            if adaptation["plan"]:
                ratio=adaptation["passed"]/adaptation["plan"]
            elif not snap["summary"].get("error") and not row.get("unknown_trial"):
                ratio=1.0
                result["hr_note"]="На этот месяц нет сотрудников на адаптации. KPI выполнен полностью."
            else:
                result.update(hr_state="nodata",hr_note="Проверьте данные об испытательных сроках в ЗУП.")
        elif snap["editable"]:
            result.update(hr_state="nodata",hr_note="Ждём сведения об испытательных сроках из ЗУП.")
        components.append(comp("Прошли адаптацию из плана месяца",ratio,target,"%",source="1С ЗУП + отметки HR"))
    elif code == "hr_probation":
        quality=hr_quality.report(engine.con,employee,ctx["month"]) if snap["editable"] else None
        total=quality["total"] if quality else 0
        ratio=quality["passed"]/total if total else None
        components.append(comp("Прошли испытание",ratio,target,"%",source=source_zup))
        if quality:
            result["review_rows"]=quality["review_rows"]
            extra.extend(_extra(label,quality[key]) for key,label in (
                ("total","Результатов за месяц"), ("passed","Прошли испытание"),
                ("failed","Не прошли"), ("watch","Работают менее трёх месяцев")))
            if quality["unknown"]:
                extra.append(_extra("Уточнить длительность испытания",quality["unknown"]))
            if not total:
                result.update(hr_state="hr_empty",hr_note="Нет результатов испытания за этот месяц.")
        elif snap["editable"]:
            result.update(hr_state="nodata",hr_note="Сведения об испытаниях ещё не загружены из ЗУП.")
        if row:
            extra.extend([_extra("Уволились за месяц",row["left"]),
                          _extra("Из них в первые три месяца",sum(row.get(k,0) for k in ("early","excluded_early","unknown_early"))),
                          _extra("Текучесть по месяцу приёма, справочно",
                                 None if row["turnover"] is None else f'{row["turnover"]:g}%')])
            for cohort in snap["summary"].get("context", []):
                if cohort["month"] in row["origins"] and cohort.get("turnover") is not None:
                    extra.append(_extra("Среди принятых в "+_month(cohort["month"]),
                                        f"{cohort['lost']} из {cohort['hired']} ({cohort['turnover']:g}%)"))
    elif code == "hr_automation":
        project=hr_projects.automation(engine.con,engine.config,employee,ctx["month"],params) if snap["editable"] else None
        components.append(comp("Задачи без просрочки",project["done"] if project else None,target,"шт.",source=SRC_B24))
        if project is not None:
            result["review_rows"]=project["review_rows"]
            extra.append(_extra("Проект",project["title"]))
            if project["done"] is None:
                result.update(hr_state="nodata",hr_note="Нет выгрузки проекта Б24 за этот месяц.")
            else:
                extra.extend(_extra(label,project[key]) for key,label in (
                    ("plan","Поставлено"),("done","Засчитано"),("late","Просрочено"),("no_deadline","Без срока")))
                if project["no_deadline"]:
                    result["hr_note"]="Задачи без срока можно зачесть вручную."
    elif code == "hr_discipline":
        tasks = _review_assignments(engine, employee, ctx, row.get("tasks") or {}, result)
        complete = bool(tasks and snap["summary"].get("tasks_asof"))
        efficiency = tasks.get("efficiency") if complete else None
        if complete and tasks["total"] == 0:
            efficiency = 100
            result["hr_note"] = "За месяц нет подходящих поручений. KPI выполнен полностью."
        if efficiency is None and snap["editable"]:
            result.update(hr_state="nodata", hr_note="Нет полной выгрузки поручений из Битрикс24 за этот месяц.")
        components.append(comp("Эффективность поручений", efficiency / 100 if efficiency is not None else None,
                               target, "%", source=SRC_B24))
        if complete:
            extra.extend(_extra(label, tasks[key]) for key,label in (
                ("total","Поручений в работе"), ("completed","Закрыто"), ("violations","Нарушений срока")))
    return result


def controls(engine, employee, month, *, manager):
    """Only the assigned HR or an administrator can see the roster and task titles."""
    snapshot = facts(engine.con,engine.config,employee,engine._ctx(month))
    if not snapshot["editable"]:
        return {}
    hiring=hr_projects.definition(engine.rules,"hr_vacancy_time")
    result={"hiring":hr_hiring.report(engine.con,employee,month,snapshot["data"].get("hired"),
                                        details=True,config=engine.config,params=hiring),
            "quality":hr_quality.report(engine.con,employee,month,details=True),
            "adaptation":hr_adaptation.report(engine.con,employee,month,details=True),
            "automation":hr_projects.automation(engine.con,engine.config,employee,month,
                         hr_projects.definition(engine.rules,"hr_automation"),details=True)}
    # Each review is already part of its KPI. Do not send duplicate lists.
    for panel in result.values():
        if panel:
            panel.pop("review_rows", None)
    first_month=engine.rules["positions"]["hr"].get("active_from","")
    pending=[]
    for period,count in engine.con.execute("""SELECT substr(hired_on,1,7),count(*) FROM hr_hires
            WHERE substr(hired_on,1,7)<>? AND substr(hired_on,1,7)>=?
            GROUP BY 1 ORDER BY 1 DESC LIMIT 12""",(month,first_month)):
        stats=hr_hiring.report(engine.con,employee,period,count,config=engine.config,params=hiring)
        if stats["unresolved"]:
            pending.append({"month":period,"count":stats["unresolved"]})
    result["pending_months"]=pending
    return result


def save_source(engine, employee, month, body, author, *, project):
    if employee.get("position") != "hr":
        raise ValueError("Сотруднику не назначен KPI HR.")
    if project:
        raise ValueError("Проекты подбора и автоматизации закреплены в регламенте HR.")
    with db_lock(), engine.con:
        card = engine.compute(employee["login"],month)
        snap = facts(engine.con,engine.config,employee,engine._ctx(month))
        if card["draft"] or card["absent"] or not snap["editable"]:
            raise ValueError("Нельзя изменить расчёт за этот месяц.")
        hr_hiring.save(engine.con,employee,month,body,author,snap["data"].get("hired"),
                       config=engine.config,params=hr_projects.definition(engine.rules,"hr_vacancy_time"))

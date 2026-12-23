"""HR payroll calculations from the local data, without names or raw ZUP identifiers."""
from datetime import datetime, timezone
import json
import math

from . import hr_hiring, hr_projects, hr_quality, hr_trial as source
from .common import db_lock, month_add
from .crm_links import object_url

# The saved pair is the source numerator and denominator, never a precomputed payout.
INPUTS = {
    "hr_productivity": ("Сумма рабочих дней", "Вышли на норму"),
    "hr_discipline": ("Баллов набрано", "Максимум баллов"),
}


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
        row, summary, inputs = {}, {}, {}
        if assigned and not ctx["future"]:
            row, summary = _snapshot(con, config, employee, month)
            saved = con.execute("""SELECT code, numerator, denominator, pending_review, comment, updated FROM hr_kpi_inputs
                                   WHERE emp=? AND uid=? AND month=?""",
                                (employee["login"], employee["b24_user_id"], month))
            inputs = {r["code"]: dict(r) for r in saved}
        ctx["hr"] = {"data": row, "summary": summary, "values": inputs,
                     "editable": assigned and not ctx["future"], "assigned": assigned}
    return ctx["hr"]


def _form(code, snapshot):
    saved = snapshot["values"].get(code)
    if not snapshot["editable"] or code not in INPUTS:
        return None
    return {"labels": INPUTS[code], "numerator": saved["numerator"] if saved else None,
            "denominator": saved["denominator"] if saved else None,
            "fixed": False, "decimal": code == "hr_discipline",
            "comment": saved["comment"] if saved else "", "revision": saved["updated"] if saved else ""}


def save(engine, employee, month, body, author):
    """Only allow criteria present on this month's actual card. The HTTP handler checks the role."""
    code = body.get("code")
    if not isinstance(code, str) or code not in INPUTS or employee.get("position") != "hr":
        raise ValueError("Этот показатель недоступен для ввода.")
    with db_lock(), engine.con:
        card = engine.compute(employee["login"], month)
        item = next((i for i in card["items"] if i["code"] == code), {})
        form = item.get("hr_input")
        if not form or card["absent"] or card["draft"]:
            raise ValueError("За этот месяц нельзя внести данные по выбранному показателю.")
        if body.get("revision", "") != form["revision"]:
            raise ValueError("Оценка уже изменилась. Обновите карточку и проверьте данные.")
        key = (employee["login"], employee["b24_user_id"], month, code)
        if body.get("clear") is True:
            engine.con.execute("DELETE FROM hr_kpi_inputs WHERE emp=? AND uid=? AND month=? AND code=?", key)
            return
        a, b = body.get("numerator"), body.get("denominator")
        for value in (a, b):
            if (type(value) not in (int, float) or not 0 <= value <= 1000000
                    or not math.isfinite(value) or (not form["decimal"] and not float(value).is_integer())):
                raise ValueError("Проверьте значения. Количество людей, процессов и дней указывается целым числом.")
        if b <= 0:
            raise ValueError("Второе значение должно быть больше нуля.")
        if code == "hr_discipline" and a > b:
            raise ValueError("Результат не может превышать общее количество.")
        comment = body.get("comment", "")
        if not isinstance(comment, str) or len(comment) > 500:
            raise ValueError("Комментарий должен содержать не более 500 символов.")
        engine.con.execute("""INSERT OR REPLACE INTO hr_kpi_inputs
            (emp,uid,month,code,numerator,denominator,pending_review,comment,author,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (*key, a, b, int(item.get("hr_state") == "hr_observing"), comment.strip(), author,
             datetime.now(timezone.utc).isoformat(timespec="microseconds")))


def _extra(label, value):
    return {"label":label, "value":value if value is not None else "—"}


def _month(month):
    return month[5:7] + "." + month[:4]


def _ratio(value):
    return value["numerator"] / value["denominator"] if value else None


def _previous_days(engine, employee, month):
    prev = month_add(month, -1)
    row = engine.con.execute("""SELECT numerator, denominator FROM hr_kpi_inputs
        WHERE emp=? AND uid=? AND month=? AND code='hr_productivity'""",
        (employee["login"],employee["b24_user_id"],prev)).fetchone()
    return row[0]/row[1] if row else None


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
    from .engine import comp, SRC_MAN, SRC_B24
    source_zup = "1С ЗУП"
    snap = facts(engine.con, engine.config, employee, ctx)
    row = snap["data"]
    saved = snap["values"].get(code)
    form = _form(code, snap)
    result = {"components": [], "extra": []}
    if form:
        result["hr_input"] = form
    extra, components = result["extra"], result["components"]
    target = params["target"]
    fact = _ratio(saved)
    if not snap["assigned"]:
        result["hr_note"] = "Нужно проверить привязку должности к ответственному HR."
        result["hr_state"] = "nodata"
    if code == "hr_vacancy_time":
        stats = hr_hiring.report(engine.con,employee,ctx["month"],row.get("hired"),
                                  config=engine.config,params=params) if snap["editable"] else None
        components.append(comp("От начала задачи до приёма", stats["task_mean"] if stats else None,
                               target, "дн", op="<=", source="Битрикс24 + 1С ЗУП"))
        if stats:
            result["review_rows"]=stats["review_rows"]
            extra.append(_extra("Принято по ЗУП", stats["total"]))
            if not stats["complete"]:
                result.update(hr_state="nodata",hr_note="Ждём полную загрузку приёмов из ЗУП.")
            elif not stats["total"]:
                result.update(hr_state="hr_empty",hr_note="В этом месяце нет приёмов.")
            else:
                extra.extend(_extra(label,stats[key]) for key,label in (
                    ("counted","В расчёте"), ("unresolved","Нужно проверить"),
                    ("matched_dates","Даты совпадают"), ("mismatches","Даты расходятся"),
                    ("open_count","Приёмы с открытой задачей")))
                if stats["mean"] is not None:
                    extra.append(_extra("Справочно · от публикации до приёма, дн.",round(stats["mean"],2)))
                if not stats["tasks_asof"]:
                    result.update(hr_state="nodata",hr_note="Задачи подбора ещё не загружены из Б24.")
                elif stats["unresolved"]:
                    result.update(hr_state="awaiting",hr_note="Для начисления проверьте связи с задачами. Пока учтены только подтверждённые сроки.")
                elif not stats["counted"]:
                    result.update(hr_state="nodata",hr_note="Все приёмы исключены из расчёта.")
    elif code == "hr_productivity":
        components.append(comp("До выхода на норму", fact, target, "дн", op="<=", source=SRC_MAN))
        if snap["editable"]:
            review = engine._record_review(employee, ctx, code, "productivity")
            hires = engine.con.execute("""SELECT event, position FROM hr_hires WHERE substr(hired_on,1,7)=?
                                          ORDER BY hired_on, event""", (ctx["month"],))
            agreed = 0
            for i, (event, position) in enumerate(hires, 1):
                agreed += int(bool(review.apply(event, f"Приём № {i} · {position or 'Должность не указана'}", None)))
            if review.rows:
                result["review_rows"] = review.rows
                extra.append(_extra("Приёмов для проверки", review.included_count))
                extra.append(_extra("Согласовано приёмов", agreed))
            previous = _previous_days(engine,employee,ctx["month"])
            extra.append(_extra("Среднее за прошлый месяц, раб. дн.",previous))
            if previous is not None and fact is not None:
                extra.append(_extra("Изменение, раб. дн.",round(fact-previous,2)))
            if not saved:
                result["hr_note"] = "Учитываются сотрудники, которые вышли на норму в этом месяце."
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
        efficiency = tasks.get("efficiency")
        fallback = not saved and params["tasks_fallback"] and efficiency is not None
        if fallback:
            fact = efficiency/100
        components.append(comp("Эффективность поручений" if fallback else "Доля набранных баллов",
                               fact,target,"%",source=SRC_B24 if fallback else SRC_MAN))
        if tasks:
            if not fallback:
                components.append(comp("Эффективность поручений, справочно",
                                       efficiency / 100 if efficiency is not None else None,
                                       1.0, "%", source=SRC_B24, informative=True))
            extra.extend(_extra(label, tasks[key]) for key,label in (
                ("total","Поручений в работе"), ("completed","Закрыто"), ("violations","Нарушений срока")))
        if fallback:
            result["hr_note"] = "До ввода итоговых баллов учитывается эффективность поручений Б24."
        elif not saved and snap["editable"]:
            result["hr_note"] = "Эффективность поручений показана справочно. Для начисления нужны итоговые баллы."
    if saved and form:
        fields = ("numerator","denominator")
        extra.extend(_extra(label,saved[key]) for label,key in zip(INPUTS[code],fields))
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

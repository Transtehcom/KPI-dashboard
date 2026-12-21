"""HR payroll facts. No network access and no per-person ZUP records."""
from datetime import datetime, timezone
import json
import math

from . import hr_trial as source
from .common import db_lock, month_add

# The saved pair is the source numerator and denominator, never a precomputed payout.
INPUTS = {
    "hr_vacancy_time": ("Сумма дней ожидания", "Фактические выходы"),
    "hr_probation": ("Прошли испытание", "Принято по ЗУП"),
    "hr_productivity": ("Сумма рабочих дней", "Вышли на норму"),
    "hr_automation": ("Принято процессов", "Утверждено по плану"),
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
    data = source.report(con, config)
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
    """One view of the selected month is used for all six components."""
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
    hires = snapshot["data"].get("hired")
    if code == "hr_probation" and not hires and not saved:
        return None
    return {"labels": INPUTS[code], "numerator": saved["numerator"] if saved else None,
            "denominator": hires if code == "hr_probation" else saved["denominator"] if saved else None,
            "fixed": code == "hr_probation", "decimal": code == "hr_discipline",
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
        if form["fixed"] and b != form["denominator"]:
            raise ValueError("Количество принятых в ЗУП изменилось. Обновите карточку.")
        if code in ("hr_probation", "hr_discipline") and a > b:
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
    if code in ("hr_vacancy_time", "hr_productivity"):
        vacancy = code == "hr_vacancy_time"
        name = "От собеседования до выхода" if vacancy else "До выхода на норму"
        components.append(comp(name, fact, target, "дн", op="<=", source=SRC_MAN))
        if vacancy:
            extra.append(_extra("Оформлено приёмов в ЗУП", row.get("hired")))
        elif snap["editable"]:
            previous = _previous_days(engine,employee,ctx["month"])
            extra.append(_extra("Среднее за прошлый месяц, раб. дн.",previous))
            if previous is not None and fact is not None:
                extra.append(_extra("Изменение, раб. дн.",round(fact-previous,2)))
        if not saved and snap["editable"]:
            result["hr_note"] = ("Для расчёта нужны дни от финального собеседования до выхода на работу."
                                 if vacancy else "Учитываются сотрудники, которые вышли на норму в этом месяце.")
    elif code == "hr_probation":
        hired = row.get("hired")
        if saved and saved["denominator"] != hired:
            fact = None
            result["hr_note"] = "Число принятых изменилось. Проверьте и подтвердите итог заново."
        components.append(comp("Доля прошедших испытание", fact, target, "%", source=SRC_MAN))
        if row:
            extra.extend(_extra(label, row[key]) for key,label in (
                ("hired","Принято по ЗУП"), ("ongoing","Испытание продолжается"),
                ("elapsed","Плановый срок истёк"), ("on_trial_exit","Ушли до конца срока"),
                ("no_trial","Приняты без испытания")))
            if row["unknown_trial"]:
                extra.append(_extra("Срок требует уточнения",row["unknown_trial"]))
        if not hired:
            result["hr_state"] = "hr_empty" if hired == 0 else "nodata"
            result.setdefault("hr_note","Нет принятых за месяц." if hired == 0 else "Нет сведений о приёмах за месяц.")
        elif (row["ongoing"] or row["unknown_trial"]) and params["wait_for_review"]:
            result["hr_state"] = "hr_observing"
            result.setdefault("hr_note","После завершения испытаний руководитель подтверждает число прошедших.")
        elif saved and saved["pending_review"]:
            result["hr_state"] = "awaiting"
            result.setdefault("hr_note","Данные введены до окончания испытаний. Подтвердите результат повторным сохранением.")
        elif fact is None:
            result.setdefault("hr_note","ЗУП показывает срок испытания. Результат подтверждает руководитель.")
    elif code == "hr_turnover":
        # Compare actual counts, not the rounded rate displayed by the source report.
        hired = row.get("hired")
        rate = row["lost"]/hired if hired and not row["unknown_reason"] else None
        component = comp("Ушли за первые три месяца",rate,target,"%",op="<",source=source_zup)
        component["pct"] = None if rate is None else float(rate < target)
        components.append(component)
        if row:
            extra.extend(_extra(label, row[key]) for key,label in (
                ("hired","Принято за месяц"), ("lost","Из принятых ушли в первые три месяца"),
                ("observing","Наблюдение продолжается"), ("left","Всего увольнений за календарный месяц"),
                ("early","Из них в первые три месяца")))
            for m, n in sorted(row["origins"].items()):
                extra.append(_extra("Из ранних увольнений приняты в "+_month(m),n))
            if row.get("unknown_early"):
                extra.append(_extra("Уточнить основания ранних увольнений",row["unknown_early"]))
            for cohort in snap["summary"].get("context", []):
                if cohort["month"] in row["origins"] and cohort.get("turnover") is not None:
                    extra.append(_extra("Текучесть среди принятых в " + _month(cohort["month"]),
                                        f"{cohort['lost']} из {cohort['hired']} ({cohort['turnover']:g}%)"))
        if rate is None:
            result["hr_state"] = "hr_empty" if hired == 0 else "nodata"
            result.setdefault("hr_note", "Нет приёмов. Увольнения идут в расчёт по месяцу приёма." if hired==0 else
                              "Не все основания увольнения подтверждены." if row else "Нужны данные ЗУП за месяц.")
        elif row["observing"]:
            if params["wait_for_review"]:
                result["hr_state"] = "hr_observing"
            result["hr_note"] = "Период наблюдения заканчивается в "+_month(row["observing_until"])+"."
    elif code == "hr_automation":
        components.append(comp("Внедрено по утверждённому плану",fact,target,"%",source=SRC_MAN))
        if not saved and snap["editable"]:
            result["hr_note"] = "Нужны утверждённый план и число принятых процессов."
    elif code == "hr_discipline":
        tasks = row.get("tasks") or {}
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
        fields = ("numerator",) if code == "hr_probation" else ("numerator","denominator")
        extra.extend(_extra(label,saved[key]) for label,key in zip(INPUTS[code],fields))
    return result

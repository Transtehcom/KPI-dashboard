"""Расчёт KPI по правилам из kpi_rules.json на нормализованных данных SQLite."""
import datetime as dt
import re
import math
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .common import (business_days_between, month_add, month_bounds, parse_date,
                     today, weeks_of_month, working_days)
from .call_analysis import secretary_marks
from .employees import ABSENCE_KINDS
from .zup_absences import LABELS as ZUP_ABSENCE_KINDS
from .onec_receivables import state_at
from .onec_logistics import FORWARDER_STATUSES
from .supply_purchases import qualifying_purchase_groups
from .kpi_review import RecordReview
from .crm_links import record_url, employee_url
from . import hr_kpi, tender_followups
from .kpi_activity_audit import ActivityReviews

SRC_B24, SRC_1C, SRC_MAN = "Битрикс24", "1С", "Оценка руководителя"
SRC_INPUT = "1С + ввод руководителя"  # данные из 1С, дополненные вручную в дашборде (app/manual.py)
SRC_HAND = "Ввод руководителя"  # записи, которые руководитель вносит в дашборде (штрафы)
REJECTED = "Отклонён"  # статус тендера 1С для KPI «Операционная дисциплина и качество подачи»
CRITERIA_TITLES = {"docs": "Документооборот", "tasks": "Задачи в Битрикс24", "quality": "Качество документации",
                   "cargo_safety": "Сохранность груза и рекламации",
                   "marketing_crm": "Контроль CRM и выполнение плана",
                   "marketing_materials": "Доля принятого плана"}
EPS = 1e-9


def payout_fraction(pct):
    """Use the whole percentage shown in the UI, capped at the item's full value."""
    return min(100, max(0, math.floor(pct * 100 + 0.5))) / 100


def _in(d, first, last):
    d = parse_date(d)
    return d is not None and first <= d <= last


def _sales_doc_label(kind, row):
    return " · ".join(filter(None, [f"{kind} {row.get('doc') or row['id']} от {row['dt']}", row.get("client")]))


def _rubles(value):
    if value is None:
        return "сумма неизвестна"
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " ₽"


ORG_FORMS = re.compile(r"(?<![\w-])(ооо|оао|зао|пао|нао|ао|као|мкп|муп|гуп|фгуп|фгбу|ип|филиал|ф-л|корпорация)(?![\w-])")


def org_key(name):
    """Название компании для сравнения: без формы собственности, кавычек и знаков, «ООО "Кама"» = «КАМА»."""
    s = str(name or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"'“”„.,()]", " ", s)
    s = ORG_FORMS.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def match_kp_letters(kps, letters, days):
    """Пары (КП из 1С, письмо реестра) об одном и том же КП: та же компания, даты не дальше days дней.
    Каждое КП и каждое письмо — не больше чем в одной паре, ближайшие по дате. {id КП: письмо}."""
    used, out = set(), {}
    by_name = {}
    for i, letter in enumerate(letters):
        name = org_key(letter.get("deal"))
        if len(name) >= 3:
            by_name.setdefault(f" {name} ", []).append((i, parse_date(letter["dt"])))
    for k in sorted(kps, key=lambda r: r["dt"]):
        kk, kd = org_key(k.get("client")), parse_date(k["dt"])
        if len(kk) < 3:
            continue
        client = f" {kk} "
        best = None
        for name, candidates in by_name.items():
            if client not in name and name not in client:  # по целым словам, «Кама» ≠ «Камаз»
                continue
            for i, date in candidates:
                if i in used:
                    continue
                gap = abs((date - kd).days)
                # При равных интервалах важен исходный порядок писем, даже из разных групп.
                if gap <= days and (best is None or (gap, i) < best):
                    best = (gap, i)
        if best:
            used.add(best[1])
            out[k["id"]] = letters[best[1]]
    return out


def comp(name, fact, target, unit="", op=">=", source=None, informative=False, pace=None, fmt=None, audit=None):
    """Компонент показателя: факт против нормы. pct — степень выполнения (1.0 = норма выполнена)."""
    pct = None
    if fact is not None and target is not None:
        if op == ">=":
            pct = 1.0 if target <= 0 else fact / target
        else:  # "<=" — чем меньше, тем лучше
            if fact <= target + EPS:
                pct = 1.0
            elif target <= 0:
                pct = 0.0
            else:
                pct = target / fact
    return {"name": name, "fact": fact, "target": target, "unit": unit, "op": op, "pct": pct,
            "source": source, "informative": informative, "pace": pace, "fmt": fmt,
            **({"audit": audit} if audit else {})}


def extra_count(label, members):
    members = list(members)
    return {"label": label, "value": len(members), "members": members}


class Engine:
    def __init__(self, con, rules, config):
        self.con = con
        self.rules = rules
        self.config = config
        self.holidays = config.get("holidays", [])
        self.workdays = config.get("workdays", [])
        self.min_call = config.get("bitrix24", {}).get("min_call_seconds", 120)

    # ------------------------------------------------------------------ helpers
    def q(self, sql, *args):
        return [dict(r) for r in self.con.execute(sql, args)]

    def employees(self):
        # открытые сотрудники с KPI; без признака visible (старый config.json) — все, кроме руководителей
        return [e for e in self.config["employees"] if e.get("position") and e.get("visible", e.get("role") != "manager")]

    def employee(self, login):
        for e in self.config["employees"]:
            if e["login"] == login:
                return e
        return None

    def _ctx(self, month):
        first, last = month_bounds(month)
        t = today()
        asof = min(last, t)
        wd_total = working_days(first, last, self.holidays, self.workdays)
        wd_elapsed = working_days(first, asof, self.holidays, self.workdays) if asof >= first else 0
        in_progress = first <= t <= last
        return {"month": month, "first": first, "last": last, "asof": asof, "wd": wd_total,
                "wd_elapsed": wd_elapsed, "in_progress": in_progress, "future": first > t}

    def _absent_dates(self, e, ctx, excused=True):
        """Рабочие дни месяца, попавшие в периоды отсутствия сотрудника (absences: [{"from", "to", "kind", "reason"}]).
        excused=True — уважительные (всё, кроме прогула), False — прогулы. Возвращает {дата: период}."""
        out = {}
        for a in e.get("absences") or []:
            if a.get("informational") or (a.get("kind") != "truancy") != excused:
                continue
            d = max(ctx["first"], dt.date.fromisoformat(a["from"]))
            end = min(ctx["last"], dt.date.fromisoformat(a["to"])) if a.get("to") else ctx["last"]
            while d <= end:
                if working_days(d, d, self.holidays, self.workdays):
                    out.setdefault(d.isoformat(), a)
                d += dt.timedelta(days=1)
        return out

    def _absence(self, e, ctx):
        """Отсутствия в месяце для показа: уважительные (освобождают от норм) и прогулы (не освобождают)."""
        def periods(dates):
            seen, notes = [], []
            for a in dates.values():
                if any(a is x for x in seen):
                    continue
                seen.append(a)
                f = max(ctx["first"], dt.date.fromisoformat(a["from"]))
                t = min(ctx["last"], dt.date.fromisoformat(a["to"])) if a.get("to") else ctx["last"]
                labels = ZUP_ABSENCE_KINDS if a.get("source")=="zup" else ABSENCE_KINDS
                label = labels.get(a.get("kind"), "Отсутствие")
                note = a.get("reason")
                if a.get("source")=="zup":
                    note = "ЗУП, конец предварительный" if a.get("estimated") else "ЗУП"
                notes.append(f"{label} {f:%d.%m}–{t:%d.%m}" + (f" ({note})" if note else ""))
            return notes
        excused, truancy = self._absent_dates(e, ctx), self._absent_dates(e, ctx, excused=False)
        info = {i:a for i,a in enumerate(e.get("absences") or []) if a.get("informational")
                and a["from"] <= ctx["last"].isoformat() and a["to"] >= ctx["first"].isoformat()}
        return {"days": min(len(excused), ctx["wd"]), "periods": periods(excused),
                "truancy_days": len(truancy), "truancy": periods(truancy),
                **({"informational":periods(info)} if info else {})}

    def _pace(self, ctx, target):
        if not ctx["in_progress"] or target is None or not ctx["wd"]:
            return None
        return round(target * ctx["wd_elapsed"] / ctx["wd"], 1)

    def _work_dates(self, e, ctx, upto=None):
        """Рабочие дни месяца (по upto включительно), кроме дней уважительного отсутствия сотрудника."""
        away = self._absent_dates(e, ctx)  # прогул от нормы не освобождает
        out, d = [], ctx["first"]
        while d <= (upto or ctx["last"]):
            if working_days(d, d, self.holidays, self.workdays) and d.isoformat() not in away:
                out.append(d.isoformat())
            d += dt.timedelta(days=1)
        return out

    def _activity_member(self, table, row):
        title = row.get("name") or row.get("title") or row.get("doc") or row.get("subject") or row["id"]
        label = " · ".join(str(v) for v in (row.get("dt"), title, row.get("client") or row.get("deal")) if v)
        return {"label": label, "url": record_url(self.config, table, row)}

    def _activity_extra(self, label, table, rows, **meta):
        members = [self._activity_member(table, row) for row in rows]
        return {"label": label, "value": len(members), "members": members, **meta}

    def _kp_with_letters(self, emp, ctx, inputs=None):
        """С месяца kp_with_letters_from (правила KPI): КП = КП из 1С + письма из реестра исходящих (темы
        letters_sheet.topics), письмо той же компании в пределах kp_letter_match_days от КП — то же КП, считается раз.
        Возвращает (число, extra, строки для «Как считается») или None, если месяц раньше."""
        since = self.rules.get("kp_with_letters_from")
        if not since or ctx["month"] < since:
            return None
        kps, letters, pairs = inputs if inputs is not None else self._kp_inputs(emp, ctx)
        twin = {id(l) for l in pairs.values()}
        n = len(kps) + len(letters) - len(pairs)
        matched = []
        for kp in kps:
            if kp["id"] in pairs:
                letter = self._activity_member("kp_letters", pairs[kp["id"]])
                doc = self._activity_member("kp", kp)
                matched.append({"label": f"КП {doc['label']} ↔ письмо {letter['label']}", "url": letter["url"]})
        extra = [self._activity_extra("КП в 1С", "kp", kps),
                 self._activity_extra("Писем в реестре исходящих", "kp_letters", letters),
                 {"label": "Совпали — учтены один раз", "value": len(pairs),
                  "members": matched,
                  "hint": f"та же компания, даты не дальше {self.rules.get('kp_letter_match_days', 7)} дн."}]
        det = [[k["dt"], "КП в 1С " + (k.get("doc") or ""), k.get("client") or "—",
                f"то же, что письмо от {pairs[k['id']]['dt'][:10]}" if k["id"] in pairs else ""] for k in kps]
        det += [[l["dt"][:10], "Письмо: " + (l.get("subject") or ""), l.get("deal") or "—",
                 "совпало с КП в 1С — не считается второй раз" if id(l) in twin else ""] for l in letters]
        det.sort(key=lambda r: r[0])
        return n, extra, det

    def _kp_inputs(self, emp, ctx):
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        kps = self.q("SELECT * FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id", emp, first, last)
        letters = self.q("SELECT * FROM kp_letters WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id", emp, first, last + "T23:59:59")
        return kps, letters, match_kp_letters(kps, letters, self.rules.get("kp_letter_match_days", 7))

    def _mark_secretary(self, calls):
        """С месяца secretary_by_call_analysis_from (правила KPI): звонок секретарю — по должности контакта в Б24
        или по разбору Codex; отметка руководителя к звонку важнее обоих. В r["secretary_src"] — откуда отметка."""
        since = self.rules.get("secretary_by_call_analysis_from")
        if not since:
            return
        recent = [r for r in calls if r["dt"][:7] >= since]
        marks = secretary_marks(self.con, [r["id"] for r in recent])
        for r in recent:
            m = marks.get(r["id"]) or {}
            if m.get("manual") is not None:
                r["secretary"], r["secretary_src"] = m["manual"], "руководитель"
            elif r["secretary"]:
                r["secretary_src"] = "должность в Битрикс24"
            elif m.get("ai"):
                r["secretary"], r["secretary_src"] = 1, "разбор Codex"

    def call_minimum(self, params):
        return params.get("min_call_seconds", self.min_call)

    def call_duration_label(self, params):
        seconds = self.call_minimum(params)
        return f"От {seconds // 60} мин" if seconds % 60 == 0 else f"От {seconds} с"

    def _result_calls(self, emp, ctx, params=None, rows=None):
        """Отбор, воронка и звонки без дополнительных условий по правилам одного периода."""
        if params is None:
            params = self.call_params(emp, ctx["first"].isoformat()[:7])
        if rows is None:
            rows = self._activity_rows(emp, ctx, "call")
        def uniq(rs):  # не больше одного звонка в день на один контакт
            if not params.get("one_call_per_contact_day"):
                return rs
            seen, out_ = set(), []
            for r in rs:
                key = (r["dt"][:10], r.get("contact") or r["id"])
                if key not in seen:
                    seen.add(key)
                    out_.append(r)
            return out_
        out = [r for r in rows if r["direction"] in ("out", "in")]
        minimum = self.call_minimum(params)
        long_ = [r for r in out if (r["duration"] or 0) >= minimum]
        self._mark_secretary(long_)
        not_secr = [r for r in long_ if not r["secretary"]]
        # Повторы убираем только после отбора на каждом этапе. Первый короткий
        # или неудачный разговор не должен блокировать следующий за тот же день.
        simple = uniq(not_secr)
        funnel = [("Входящие и исходящие звонки", len(uniq(out))),
                  (self.call_duration_label(params), len(uniq(long_))), ("Не секретарь", len(simple))]
        candidates, result = not_secr, simple
        if params.get("require_lpr", True):
            candidates = [r for r in candidates if r["is_lpr"]]
            result = uniq(candidates)
            funnel.append(("Есть информация о ЛПР", len(result)))
        if params.get("require_next_step", True):
            self.mark_call_next_steps(emp, rows)
            result = uniq([r for r in candidates if r["next_step"]])
            funnel.append(("Зафиксирован след. шаг", len(result)))
        return result, funnel, simple

    def _activity_rows(self, emp, ctx, kind):
        return self.q("SELECT * FROM activities WHERE emp=? AND kind=? AND dt>=? AND dt<=? ORDER BY dt,id",
                      emp, kind, ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59")

    def _reviewed_calls(self, reviews, candidates, counted, result_calls, followup_summary, params):
        unknown = set()
        if followup_summary and followup_summary["unknown"]:
            unique = params.get("one_call_per_contact_day")
            minimum = self.call_minimum(params)
            def key(r):
                return (r["dt"][:10], r.get("contact") or r["id"]) if unique else r["id"]
            known = {key(r) for r in result_calls}
            unknown = {r["id"] for r in candidates if r.get("followup_status") == "unknown" and
                       r["direction"] in ("in", "out") and (r["duration"] or 0) >= minimum and
                       not r["secretary"] and (not params.get("require_lpr", True) or r["is_lpr"]) and key(r) not in known}
        return reviews.activities("calls", candidates, counted, unknown)

    def _remaining_calls(self, reviews, kind, candidates, selected, ctx, params, plain=False):
        excluded = reviews.exclusions(kind)
        if not (excluded and params.get("one_call_per_contact_day")):
            return selected
        included = [r for r in candidates if r["id"] not in excluded]
        result, _, simple = self._result_calls(reviews.emp, ctx, params, included)
        return (simple if plain else result) + [r for r in selected if r["id"] in excluded]

    def call_followups_ready(self, login):
        return (self.employee(login) or {}).get("position") in ("tender", "pm") and bool(
            self.con.execute("SELECT 1 FROM dataset_state WHERE dataset='crm_followups'").fetchone())

    def mark_call_next_steps(self, login, rows):
        if self.call_followups_ready(login):
            tender_followups.mark_calls(self.con, rows)
        else:
            # Previously loaded call flags remain usable until the first complete
            # follow-up refresh. Other positions retain their own next-step rule.
            now = dt.datetime.now().isoformat()
            for row in rows:
                if row.get("next_step_deadline"):
                    row["next_step"] = int(row["next_step_deadline"] >= now)

    def call_followup_summary(self, login, ctx, selected, params, *, excluded=()):
        if not params.get("require_next_step", True) or not self.call_followups_ready(login):
            return None
        unique = params.get("one_call_per_contact_day")
        rows = self.q("SELECT * FROM activities WHERE emp=? AND kind='call' AND duration>=? "
                      "AND direction IN ('in','out') AND dt>=? AND dt<=?", login, self.call_minimum(params),
                      ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59")
        if excluded:
            rows = [r for r in rows if str(r["id"]) not in excluded]
        self._mark_secretary(rows)
        self.mark_call_next_steps(login, rows)
        qualified = [r for r in rows if not r["secretary"] and (not params.get("require_lpr", True) or r["is_lpr"])]
        key = lambda r: (r["dt"][:10], r.get("contact") or r["id"]) if unique else r["id"]
        counted_keys = {key(r) for r in selected}
        overdue = {key(r) for r in qualified if r.get("followup_status") == "overdue" and key(r) not in counted_keys}
        return {
            "title": "Зафиксирован следующий шаг = Назначено дело не выполнено + Назначено выполнено",
            "rows": [["Назначено дело не выполнено", sum(r.get("followup_status") == "open" for r in selected)],
                     ["Назначено выполнено", sum(r.get("followup_status") == "completed" for r in selected)],
                     ["Назначено просрочено", len(overdue)]],
            "unknown": len({key(r) for r in qualified if r.get("followup_status") == "unknown" and key(r) not in counted_keys}),
            "hint": "Дело создано в течение 24 часов после звонка. В последней строке также дела с более чем пятью переносами."}

    def _meetings(self, emp, ctx, need_protocol=False, same_day_close=False):
        rows = self.q("SELECT * FROM activities WHERE emp=? AND kind='meeting' AND status='done' AND dt>=? AND dt<=?",
                      emp, ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59")
        selected = [r for r in rows if r["has_protocol"] and r["has_summary"]] if need_protocol else rows
        if same_day_close:
            selected = [r for r in selected if not r["closed_dt"] or r["closed_dt"][:10] <= r["dt"][:10]]
        return selected, rows

    def activity_audit(self, login, month, code, kind, *, calculated=None):
        """Only active, explicitly exposed component details may be loaded."""
        from .kpi_activity_audit import build
        employee = self.employee(login)
        position = self.rules["positions"].get((employee or {}).get("position"), {})
        item = next((i for i in self.items_for(position, month) if i["code"] == code), None) if position else None
        if position.get("draft") or not item or code not in ("base_development", "operational_activity"):
            raise ValueError("Расшифровка этого показателя недоступна")
        ctx = self._ctx(month)
        if ctx["wd"] and self._absence(employee, ctx)["days"] >= ctx["wd"]:
            raise ValueError("В этом месяце сотрудник не работал, KPI не рассчитывается")
        result = calculated if calculated is not None else getattr(self, "calc_" + code)(employee, ctx, item.get("params", {}))
        component = next((c for c in result["components"] if c.get("audit") == kind), None)
        if not component:
            raise ValueError("Расшифровка этой части KPI недоступна")
        return build(self, employee, ctx, item, component, kind, result.get("review_rows", ()))

    def _manual(self, emp, month, criterion):
        weeks = weeks_of_month(month)
        rows = self.q(f"SELECT * FROM manual_scores WHERE emp=? AND criterion=? AND week IN ({','.join('?' * len(weeks))})",
                      emp, criterion, *weeks)
        by_week = {r["week"]: r for r in rows}
        vals = [r["score"] for r in rows if r["score"] is not None]
        avg = sum(vals) / len(vals) if vals else None
        return avg, [{"week": w, "score": by_week.get(w, {}).get("score"), "comment": by_week.get(w, {}).get("comment")}
                     for w in weeks]

    def _default_plan(self, p):
        """План по умолчанию: доля общего плана отдела (sales_team_plan) или default_plan пункта."""
        team = self.rules.get("sales_team_plan")
        if p.get("team_plan") and team:
            n = len([x for x in self.employees() if x.get("position") in team["positions"]])
            return round(team["monthly_total"] / n) if n else None
        return p.get("default_plan")

    # ------------------------------------------------------------------ calculators
    def _record_review(self, e, ctx, code, kind):
        return RecordReview(self.con, e["login"], ctx["first"].strftime("%Y-%m"), code, kind)

    def calc_hr_vacancy_time(self, employee, ctx, params):
        return hr_kpi.calculate(self, employee, ctx, "hr_vacancy_time", params)

    def calc_hr_probation(self, employee, ctx, params):
        return hr_kpi.calculate(self, employee, ctx, "hr_probation", params)

    def calc_hr_productivity(self, employee, ctx, params):
        return hr_kpi.calculate(self, employee, ctx, "hr_productivity", params)

    def calc_hr_automation(self, employee, ctx, params):
        return hr_kpi.calculate(self, employee, ctx, "hr_automation", params)

    def calc_hr_discipline(self, employee, ctx, params):
        return hr_kpi.calculate(self, employee, ctx, "hr_discipline", params)

    def _marketing_facts(self, employee, ctx, code):
        # One consistent snapshot per calculation. Never look up other authors by name.
        if "marketing" not in ctx:
            from .marketing import read_snapshot
            from .marketing_review import apply
            ctx["marketing"] = read_snapshot(self.con, self.config, employee["login"], ctx["month"])
            ctx["marketing_reviews"] = apply(self.con, self.config, employee["login"], ctx["month"], ctx["marketing"])
        snapshot = ctx["marketing"]
        return snapshot["items"].get(code) if snapshot else None

    def _marketing_leads(self, employee, ctx, params, code, label):
        evidence = self._marketing_facts(employee, ctx, code)
        goal = params["target"]
        count, reviews = None, []
        if evidence is not None and isinstance(evidence.get("rows"), list):
            review = self._record_review(employee, ctx, code, "leads")
            count = 0
            seen = set()
            for row in evidence["rows"]:
                lead, company = str(row["id"]), str(row.get("company") or "")
                chosen = review.apply(lead, "№ " + lead + " · " + str(row.get("stage") or ""),
                                      row["strict"] == "review")
                # A manager can validate a second project, but not count one company twice.
                identity = company if code == "marketing_companies" and company else "lead:" + lead
                duplicate = bool(chosen and identity in seen)
                counted = bool(chosen and not duplicate)
                if counted:
                    seen.add(identity)
                    count += 1
                review.rows[-1].update(counted=counted, duplicate=duplicate)
            reviews = review.rows
        return {"components": [comp(label, count, goal, source=SRC_B24, pace=self._pace(ctx, goal))],
                "review_rows": reviews}

    def calc_marketing_companies(self, employee, ctx, params):
        return self._marketing_leads(employee, ctx, params, "marketing_companies", "Зачтено компаний")

    def calc_marketing_investments(self, employee, ctx, params):
        return self._marketing_leads(employee, ctx, params, "marketing_investments", "Зачтено инвестпроектов")

    def calc_marketing_inbound(self, employee, ctx, params):
        from .marketing_kpi import inbound_overdue
        overdue = inbound_overdue(self._marketing_facts(employee, ctx, "marketing_inbound"))
        return {"components": [comp("Просрочено вне отдела продаж", overdue, params["target"],
                                    op="<=", source=SRC_B24)],
                "review_rows": ctx["marketing_reviews"].get("marketing_inbound", [])}

    def _marketing_review(self, employee, ctx, params, code):
        from .marketing import author
        owner = author(self.config)
        can_score = bool(owner and owner["login"] == employee["login"] and not ctx["future"])
        rows = self.q("SELECT score,comment FROM monthly_scores WHERE emp=? AND month=? AND criterion=?",
                      employee["login"], ctx["month"], code) if can_score else []
        score = rows[0] if rows else {"score": None, "comment": ""}
        value = score["score"] / 100 if score["score"] is not None else None
        self._marketing_facts(employee, ctx, code)
        result = {"review_rows": ctx["marketing_reviews"].get(code, []),
                  "components": [comp(CRITERIA_TITLES[code], value, params["target"], "%",
                                       source=SRC_MAN if can_score else SRC_B24)]}
        if can_score:
            result["manual"] = {"period": "month", "month": ctx["month"], "criteria": [code],
                                "scores": {code: score}}
        return result

    def calc_marketing_crm(self, employee, ctx, params):
        result = self._marketing_review(employee, ctx, params, "marketing_crm")
        info = self._marketing_facts(employee, ctx, "marketing_crm")
        if info and info["audit"].get("total"):
            total = info["audit"]["total"]
            result["components"].append(comp("Карточки без замечаний", total-len(info["issues"]), total,
                                             source=SRC_B24, informative=True))
        return result

    def calc_marketing_materials(self, employee, ctx, params):
        return self._marketing_review(employee, ctx, params, "marketing_materials")

    def calc_marketing_discipline(self, employee, ctx, params):
        tasks = self._marketing_facts(employee, ctx, "marketing_discipline")
        rate = tasks["ontime"] / tasks["due"] if tasks and tasks["due"] else None
        return {"components": [comp("Задачи, закрытые в срок", rate, params["target"], "%", source=SRC_B24)],
                "review_rows": ctx["marketing_reviews"].get("marketing_discipline", [])}

    def calc_logistics_delivery(self, e, ctx, p):
        from .supply_delivery import delivery_deviation
        review = self._record_review(e, ctx, "logistics_delivery", "customer_order")
        raw = self.q("SELECT * FROM logistics_deliveries WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,source_doc,id",
                     e["login"], ctx["first"].isoformat(), ctx["last"].isoformat())
        groups, unlinked = {}, {}
        for row in raw:
            if not row["order_key"]:
                title = "Поручение" if row["source_kind"] == "forwarder" else "Заявка ТР"
                unlinked[row["source_kind"], row["source_key"]] = f"{title} {row['source_doc'] or row['source_key']} от {row['dt']}"
                continue
            groups.setdefault(row["order_key"], []).append(dict(row))
        known = not self._missing_datasets(ctx, ("logistics_deliveries",))
        details, good, late, missing, waiting = [], [], [], [], []
        for children in groups.values():
            row = children[-1]
            planned, actual = row["planned_date"], row["actual_date"]
            delta = delivery_deviation({"planned_date": planned, "customer_actual_date": actual}, ctx["asof"])
            auto = None if not planned else not (delta is not None and delta < 0)
            effective = review.apply(row["order_key"], row["order_doc"], auto)
            label = row["order_doc"] or row["order_key"]
            if row["order_key"] in review.excluded:
                continue
            if effective is None:
                missing.append(label)
                status = "Не задана конечная дата поставки"
            elif not effective:
                late.append(label)
                status = "Просрочен"
            else:
                good.append(label)
                if auto is True and not actual:
                    waiting.append(label)
                status = "Без просрочки" if actual else "Ожидает поставки, срок не прошёл"
            sources = ", ".join(dict.fromkeys(
                ("Поручение " if child["source_kind"] == "forwarder" else "Заявка ТР ") + child["source_doc"] for child in children))
            details.append([row["order_doc"], row["client"] or "—", sources, planned, actual,
                            f"{delta:+d} дн." if delta is not None else "—", review.result_label(row["order_key"], status)])
        total = review.included_count
        share = len(good) / total if known and total and not missing else None
        component = comp("Заказы клиентов без просрочки", share, p["target"], "%", source=SRC_1C)
        if component["pct"] is not None:
            component["pct"] = min(1, component["pct"])
        return {"components": [component], "review_rows": review.rows,
                "extra": [extra_count("Заказов клиента в расчёте", (r["label"] for r in review.rows if not r["excluded"])),
                          extra_count("Без просрочки", good), extra_count("Просрочены", late),
                          extra_count("Ожидают поставки в пределах срока", waiting),
                          extra_count("Без конечной даты поставки", missing),
                          extra_count("Документов без связанного заказа клиента", unlinked.values())],
                "warnings": (["Не загружены связи и даты заказов клиентов за весь период."] if not known else []) +
                            (["Для расчёта KPI заполните конечную дату поставки каждого заказа клиента."] if missing else []),
                "details": {"columns": ["Заказ клиента", "Клиент", "Связанные документы логиста", "Плановая дата поставки",
                                        "Фактическая дата поставки", "План минус факт", "Результат"], "rows": details}}

    def calc_logistics_budget(self, e, ctx, p):
        from .manual import logistics_budget_inclusions
        review = self._record_review(e, ctx, "logistics_budget", "customer_order")
        raw = self.q("SELECT * FROM logistics_deliveries WHERE emp=? AND dt>=? AND dt<=? "
                     "AND order_status='ТТК_ВЗакуп' ORDER BY dt,source_doc,id",
                     e["login"], ctx["first"].isoformat(), ctx["last"].isoformat())
        orders = {row["order_key"]: dict(row) for row in raw if row["order_key"]}
        inclusions = logistics_budget_inclusions(self.con, e["login"], ctx["month"])
        known = not self._missing_datasets(ctx, ("logistics_deliveries",))
        details, checks = [], []
        passed, failed, missing, excluded, partial = [], [], [], [], []
        vat_factor = Decimal("1") + Decimal(str(p["vat_rate"]))

        def money(value):
            try:
                value = Decimal(str(value))
                return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if value.is_finite() else None
            except (InvalidOperation, TypeError, ValueError):
                return None

        def without_vat(value):
            value = money(value)
            return money(value / vat_factor) if value is not None else None

        for key, row in orders.items():
            label = row["order_doc"] or key
            included = inclusions.get(key, 1)
            if key in review.excluded:
                # Keep the original key for restore, without a second copy in the budget form.
                if included:
                    review.apply(key, row["order_doc"], None)
                continue
            checks.append({"ref": key, "value": included})
            expected = money(row["expected_delivery_novat"])
            actual = money(row["actual_delivery_novat"])
            if actual is None:
                actual = without_vat(row["actual_delivery_vat"])
            difference = expected - actual if expected is not None and actual is not None else None
            try:
                shipment = Decimal(str(row["shipment_pct"]))
                if not shipment.is_finite() or not 0 <= shipment <= 100:
                    raise ValueError("Некорректный процент отгрузки")
            except (InvalidOperation, TypeError, ValueError):
                shipment = None
            auto = None
            if not included:
                excluded.append(label)
                result = "Исключён из расчёта"
            elif shipment is None:
                result = "Ожидает данных — % отгрузки"
            elif shipment < 100:
                auto = False
                result = f"Не засчитан — отгрузка {int(shipment)}%, требуется 100%"
            elif difference is None:
                absent = []
                if expected is None:
                    absent.append("«Ожидаемая МП»")
                if actual is None:
                    absent.append("«Фактическая МП»")
                result = "Ожидает данных — сумма доставки без НДС из " + " и ".join(absent)
                if row["delivery_cost_issue"]:
                    result += ". " + row["delivery_cost_issue"]
            else:
                auto = difference >= 0
                result = "Засчитан" if auto else "Не засчитан"
            if included:
                effective = review.apply(key, row["order_doc"], auto)
                bucket = missing if effective is None else passed if effective else failed
                bucket.append(label)
                if effective is False and shipment is not None and shipment < 100:
                    partial.append(label)
                result = review.result_label(key, result)
            try:
                sources = json.loads(row["delivery_cost_sources"] or "[]")
                explanation = []
                for source in sources:
                    if source.get("included"):
                        amount = f"{without_vat(source['amount']):,.2f}".replace(",", " ").replace(".", ",")
                        explanation.append(f"{source['doc']} — {amount} ₽")
                    else:
                        explanation.append(f"{source['doc']} — {source['reason']}")
            except (ValueError, TypeError, KeyError, AttributeError):
                explanation = ["Расшифровка недоступна"]
            details.append([row["order_doc"], row["client"] or "—",
                            float(expected) if expected is not None else None,
                            float(actual) if actual is not None else None,
                            float(difference) if difference is not None else None,
                            f"{int(shipment)}%" if shipment is not None else None,
                            " · ".join(explanation) or "—", result, "Да" if included else "Нет"])
        total = review.included_count
        share = len(passed) / total if known and total and not missing else None
        return {"components": [comp("Полностью отгруженные заказы с доставкой в пределах ожидаемой", share, p["target"], "%", source=SRC_1C)],
                "review_rows": review.rows,
                "extra": [extra_count("Заказы «В закуп»", (row["order_doc"] or key for key, row in orders.items() if key not in review.excluded)),
                          extra_count("В расчёте", (r["label"] for r in review.rows if not r["excluded"])),
                          extra_count("Исключены", excluded), extra_count("Засчитаны", passed),
                          extra_count("Не засчитаны", failed), extra_count("Ожидают полной отгрузки", partial),
                          extra_count("Ожидают данных", missing)],
                "warnings": (["Не загружены данные заказов и связи за весь период."] if not known else []) +
                            (["Для расчёта нужны ожидаемая доставка, суммы связанных объектов расчётов и процент отгрузки 1С. "
                              "Причины ожидания указаны в таблице."] if missing else []),
                "details": {"columns": ["Заказ клиента", "Клиент", "Ожидаемая доставка без НДС, ₽",
                                        "Фактическая доставка без НДС, ₽", "Ожидаемая минус фактическая, ₽",
                                        "% отгрузки", "Состав фактической доставки без НДС", "Результат", "Учёт"],
                            "budget_inclusion": {"column": 8, "rows": checks},
                            "money_cols": [2, 3, 4], "rows": details}}

    def calc_logistics_request_speed(self, e, ctx, p):
        from .operations import TZ
        from .logistics_request_speed import request_timing
        review = self._record_review(e, ctx, "logistics_request_speed", "transport_request")

        rows = self.q("SELECT * FROM transport_requests WHERE emp=? AND dt>=? AND dt<=? "
                      "AND NOT COALESCE(deleted,0) ORDER BY dt,doc,id", e["login"],
                      ctx["first"].isoformat(), ctx["last"].isoformat())
        details, timed = [], []
        buckets = {key: [] for key in ("good", "late", "pending", "unknown")}
        now = dt.datetime.now(TZ).replace(tzinfo=None)
        for row in rows:
            timing = request_timing(row["history"], row["status"], now, p["processing_minutes"])
            category = timing["category"]
            effective = review.apply(row["id"], row["doc"], {"good": True, "late": False}.get(category))
            received, finished = timing["received"], timing["finished"]
            if row["id"] in review.excluded:
                continue
            label = row["doc"] or row["id"]
            buckets[category if effective is None else "good" if effective else "late"].append(label)
            if category in ("good", "late") and finished is not None:
                timed.append(label)
            status = {"ВРаботе": "В работе", "ЗапросИнформации": "Запрос информации"}.get(row["status"], row["status"])
            details.append([row["doc"] or row["id"], row["dt"], e.get("onec_manager") or e["name"], status,
                            received.isoformat(timespec="seconds") if received else None,
                            finished.isoformat(timespec="seconds") if finished else None,
                            timing["duration"], review.result_label(row["id"], timing["result"])])
        known = not self._missing_datasets(ctx, ("transport_requests",))
        assessed = len(buckets["good"]) + len(buckets["late"])
        share = len(buckets["good"]) / assessed if known and assessed and not buckets["unknown"] else None
        component = comp("Заявки, отработанные не дольше 24 часов", share, p["target"], "%", source=SRC_1C)
        if share is not None:
            completion = min(Decimal(1), Decimal(len(buckets["good"])) / Decimal(assessed) / Decimal(str(p["target"])))
            component["pct"] = float(completion.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                                     .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        return {"components": [component], "review_rows": review.rows,
                "extra": [extra_count("Заявок в расчёте за месяц", (r["label"] for r in review.rows if not r["excluded"])),
                          extra_count("С рассчитанным временем", timed),
                          extra_count("В норматив", buckets["good"]), extra_count("Просрочены", buckets["late"]),
                          extra_count("Время ещё есть", buckets["pending"]),
                          extra_count("Нет данных для оценки", buckets["unknown"]),
                          {"label": "Данные 1С", "value": "Загружены за период" if known else "Период загружен не полностью"}],
                "warnings": (["История транспортных заявок загружена не за весь период."] if not known else []) +
                            (["Для части заявок не хватает корректной истории статусов. Расчёт ожидает данных."] if buckets["unknown"] else []),
                "details": {"columns": ["Заявка", "Дата заявки", "Ответственный логист", "Статус",
                                        "Поступила", "Отработана", "Время обработки", "Результат"], "rows": details}}

    def calc_logistics_cargo_safety(self, e, ctx, p):
        average, weeks, reviews = self._review_week_scores(e, ctx, "logistics_cargo_safety", "cargo_safety")
        return {"components": [comp("Средняя оценка руководителя за месяц", average, 100, "балл", source=SRC_MAN)],
                "review_rows": reviews,
                "manual": {"criteria": ["cargo_safety"], "weeks": {"cargo_safety": weeks}},
                "extra": [extra_count("Оценено недель", (r["label"] for r in reviews if not r["excluded"])),
                          extra_count("Недель в месяце", (f"Неделя с {w['week']}" for w in weeks))]}

    def calc_logistics_documents(self, e, ctx, p):
        from .supply_documents import report
        documents = report(self.con, e['login'], ctx['first'], ctx['last'], today(), table='forwarder_contracts')
        review = self._record_review(e, ctx, "logistics_documents", "forwarder_order")
        matched = [row["doc"] or row["id"] for row in documents["rows"]
                   if review.apply(row["id"], row["doc"], bool(row["has_contract"]) if documents["known"] else None)]
        total = review.included_count
        fact = len(matched) / total if documents['known'] and total else None
        return {'components': [comp('Поручения с файлом договора', fact, p.get('target', .98), '%', source=SRC_1C)],
                'review_rows': review.rows,
                'extra': [extra_count('Поручений в расчёте за месяц', (r["label"] for r in review.rows if not r["excluded"])),
                          extra_count('Засчитано поручений', matched) if documents['known'] else
                          {'label': 'Засчитано поручений', 'value': None},
                          {'label': 'Данные файлов', 'value': 'Загружены за период' if documents['known'] else 'Ожидается загрузка из 1С'}],
                'details': {'columns': ['Поручение экспедитору', 'Дата', 'Перевозчик', 'Файлы договора', 'Зачтён'],
                            'rows': [[row['doc'], row['dt'], row['carrier'],
                                      (', '.join(json.loads(row['files'] or '[]')) or '—') if documents['known'] else 'Ожидается загрузка',
                                      review.result_label(row['id'], ('Да' if row['has_contract'] else 'Нет') if documents['known'] else 'Не проверено')]
                                     for row in documents['rows'] if row['id'] not in review.excluded]}}

    def calc_logistics_discipline(self, e, ctx, p):
        review = self._record_review(e, ctx, "logistics_discipline", "forwarder_order")
        rows = self.q("SELECT * FROM forwarder_orders WHERE emp=? AND dt>=? AND dt<=? "
                      "AND NOT deleted ORDER BY dt,doc,id", e["login"],
                      ctx["first"].isoformat(), ctx["last"].isoformat())
        dates = (("dop", "ДОП"), ("dpp", "ДПП"), ("dof", "ДОФ"), ("dfp", "ДФП"))
        details, complete = [], []
        for row in rows:
            status = str(row["status"] or "").strip()
            missing = ([] if status else ["Статус"]) + [label for field, label in dates
                if parse_date(row[field]) in (None, dt.date.min)]
            if review.apply(row["id"], row["doc"], not missing):
                complete.append(row["doc"] or row["id"])
            if row["id"] in review.excluded:
                continue
            details.append([row["doc"] or row["id"], row["dt"], FORWARDER_STATUSES.get(status, status) or "—",
                            *[row[field] if parse_date(row[field]) not in (None, dt.date.min) else None for field, _ in dates],
                            ", ".join(missing) or "—", review.result_label(row["id"], "Заполнено" if not missing else "Не заполнено")])
        known = not self._missing_datasets(ctx, ("forwarder_orders",))
        total = review.included_count
        fact = len(complete) / total if known and total else None
        return {"components": [comp("Поручения со статусом и четырьмя датами", fact, 1.0, "%",
                                     source=SRC_1C, informative=True)], "review_rows": review.rows,
                "extra": [{"label": "Полностью заполнены", "value": f"{len(complete)} из {total}", "members": complete},
                          {"label": "Данные 1С", "value": "Загружены за период" if known else "Период загружен не полностью"}],
                "details": {"columns": ["Поручение", "Дата", "Статус", "ДОП", "ДПП", "ДОФ", "ДФП", "Не заполнено", "Критерий"],
                            "rows": details}}

    def _missing_datasets(self, ctx, required):
        state = {r["dataset"]: r for r in self.q("SELECT * FROM dataset_state")}
        first, asof = ctx["first"].isoformat(), min(ctx["last"], today()).isoformat()
        return [name for name in required if name not in state or
                not state[name]["date_from"] <= first <= asof <= state[name]["date_to"]]

    def _reviewed_orders(self, emp, ctx, role, code):
        review = RecordReview(self.con, emp, ctx["month"], code, "order")
        raw = self.q("SELECT * FROM conversion_orders WHERE emp=? AND role=? AND dt>=? AND dt<=? "
                     "ORDER BY dt,doc,id", emp, role,
                     ctx["first"].isoformat(), ctx["last"].isoformat())
        candidates = {}
        for r in raw:
            key = r["order_key"] or r["id"]
            if key not in candidates or r["status"] == "ТТК_ВЗакуп":
                candidates[key] = r
        included = []
        for key, r in candidates.items():
            label = f"Заказ {r['doc'] or key} от {r['dt']} · {r['client'] or '—'} · {r['status'] or 'без статуса'}"
            if code == "gross_profit" and r["amount"] is not None:
                label += f" · {r['amount']:,.2f} ₽".replace(",", " ")
            if review.apply(key, label, r["status"] == "ТТК_ВЗакуп"):
                included.append(r)
        return included, review.rows

    def _order_conversion(self, e, ctx, p, role, code):
        """Orders use their own date; denominator documents independently use their own period."""
        emp, first, last = e["login"], ctx["first"].isoformat(), ctx["last"].isoformat()
        required = ("conversion_orders", "supply_funnel") if role == "supply" else ("conversion_orders", "kp", "tenders_1c")
        missing = self._missing_datasets(ctx, required)
        known = not missing
        orders, review_rows = self._reviewed_orders(emp, ctx, role, code)
        kps, tenders, requests = [], [], []
        if role == "supply":
            requests = self.q("SELECT * FROM supply_funnel WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc", emp, first, last)
        else:
            kps = self.q("SELECT * FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc", emp, first, last)
            tenders = self.q("SELECT * FROM tenders_1c WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc", emp, first, last)
        for kind, title, documents in (("kp", "КП", kps), ("tender", "Тендер", tenders),
                                        ("supply_request", "Заявка в ОС", requests)):
            if not documents:
                continue
            review = RecordReview(self.con, emp, ctx["month"], code, kind)
            documents[:] = [r for r in documents if review.apply(
                r["id"], f"{title} {r['doc'] or r['id']} от {r['dt']} · {r.get('client') or '—'} · в знаменатель", True)]
            review_rows.extend(review.rows)
        den = len(requests) if role == "supply" else len(kps) + len(tenders)
        value = len(orders) / den if known and den else None
        target, rule = p.get("target"), None
        by_base = "growth_vs_last_year" in p
        if by_base:
            base = self.q("SELECT value FROM baselines WHERE emp=? AND metric='conversion_last_year'", emp)
            if base and base[0]["value"]:
                growth = p["growth_vs_last_year"]
                target = base[0]["value"] * (1 + growth)
                rule = f"Базовый уровень прошлого года {base[0]['value'] * 100:.1f}% + {growth * 100:.0f}%"
            else:
                rule = "Базовый уровень прошлого года не задан — используется целевая конверсия из регламента"
        denominator = "все заявки в ОС" if role == "supply" else "(КП + тендеры)"
        manual_orders = any(row["kind"] == "order" and (row["value"] is not None or row["excluded"]) for row in review_rows)
        order_label = "Учтённые заказы клиента" if manual_orders else "Заказы клиента «В закуп»"
        def count_extra(label, members, *datasets):
            if any(dataset in missing for dataset in datasets):
                return {"label": label, "value": None, "hint": "За период нет полной выгрузки"}
            return {"label": label, "value": len(members), "members": members}

        order_members = [_sales_doc_label("Заказ клиента", r) for r in orders]
        extra = [count_extra(order_label, order_members, "conversion_orders")]
        if "conversion_orders" not in missing:
            extra[0]["hint"] = "По дате заказа; каждый заказ один раз"
        if role == "supply":
            extra.append(count_extra("Все заявки в ОС", [_sales_doc_label("Заявка в ОС", r) for r in requests], "supply_funnel"))
        else:
            kp_members = [_sales_doc_label("КП", r) for r in kps]
            tender_members = [_sales_doc_label("Тендер", r) for r in tenders]
            extra.extend([count_extra("КП за период", kp_members, "kp"),
                          count_extra("Тендеры за период", tender_members, "tenders_1c"),
                          count_extra("Всего КП + тендеров", kp_members + tender_members, "kp", "tenders_1c")])
        if rule:
            extra.append({"label": "Как задана цель", "value": rule})
        details = [[r["doc"], "Заказ клиента", r["client"], r["dt"], r["status"],
                    "Числитель" + (": " + r["request_docs"] if r.get("request_docs") else "")] for r in orders]
        for kind, rows in (("КП", kps), ("Тендер", tenders), ("Заявка в ОС", requests)):
            details += [[r.get("doc"), kind, r.get("client"), r["dt"], r.get("status") or r.get("stage") or "", "Знаменатель"]
                        for r in rows]
        warnings = []
        if not known:
            labels = {"conversion_orders": "заказы клиента", "kp": "КП", "tenders_1c": "тендеры", "supply_funnel": "заявки в ОС"}
            warnings.append("Для конверсии нет полной выгрузки за выбранный период: " +
                            ", ".join(labels[name] for name in missing) + ". Обновите данные.")
        elif not den:
            warnings.append(f"Конверсия не определена: за выбранный период отсутствуют {denominator}.")
        return {"components": [comp(f"Конверсия: {order_label.lower()} / {denominator}", value, target, "%", source=SRC_1C)],
                "extra": extra, "baseline": by_base, "warnings": warnings, "review_rows": review_rows,
                "details": {"columns": ["Документ", "Вид", "Клиент", "Дата", "Статус", "Участие в расчёте"], "rows": details}}

    def calc_conversion_tender(self, e, ctx, p):
        return self._order_conversion(e, ctx, p, "sales", "conversion_tender")

    @staticmethod
    def _has_call_kpi(item):
        return item["code"] == "operational_activity" or (
            item["code"] == "base_development" and
            ("touches" in item["params"] or "result_calls_per_day" in item["params"]))

    def _call_item(self, employee, month):
        position = self.rules["positions"].get(employee.get("position"), {"items": []})
        return next((it for it in self.items_for(position, month) if self._has_call_kpi(it)), None)

    def call_params(self, login, month):
        """Параметры для загрузки звонков. Остальные должности сохраняют исходные данные."""
        item = self._call_item(self.employee(login) or {}, month)
        return item["params"] if item else {}

    def call_funnel(self, login, date_from, date_to):
        """Отбор по правилам KPI на дату звонка. Если звонков в KPI нет, воронка справочная."""
        e = self.employee(login)
        if not e:
            return None
        # Делим произвольный диапазон только при смене регламента, не по всем месяцам.
        starts = {date_from}
        for it in self.rules["positions"].get(e.get("position"), {}).get("items", []):
            if it.get("enabled") is False or not self._has_call_kpi(it):
                continue
            for month in (it.get("from"), month_add(it["until"], 1) if it.get("until") else None):
                if month:
                    boundary = dt.date.fromisoformat(month + "-01")
                    if date_from < boundary <= date_to:
                        starts.add(boundary)
        starts = sorted(starts)
        parts = []
        for i, first in enumerate(starts):
            last = starts[i + 1] - dt.timedelta(days=1) if i + 1 < len(starts) else date_to
            ctx = {"first": first, "last": last}
            item = self._call_item(e, first.isoformat()[:7])
            p = item["params"] if item else {"require_lpr": False}
            result, steps, _ = self._result_calls(login, ctx, p)
            parts.append(steps)
        if len(parts) == 1:
            summary = self.call_followup_summary(login, ctx, result, p)
        else:
            # Общими остаются первые три этапа. Дополнительные условия относятся
            # только к старым звонкам и входят в итог соответствующего периода.
            summary = None
            steps = [(title, sum(part[i][1] for part in parts)) for i, title in enumerate(
                ("Входящие и исходящие звонки", "Длительность по норме месяца", "Не секретарь"))]
            steps.append(("Зачтено по правилам месяца", sum(part[-1][1] for part in parts)))
        return {"login": login, "name": e["name"], "steps": steps, "result": steps[-1][1],
                "followup_summary": summary,
                "kpi": f"KPI {item['n']}. {item['title']}" if item else None,
                "one_per_contact_day": bool(p.get("one_call_per_contact_day")),
                "min_call": self.call_minimum(p) if len(parts) == 1 else None,
                "require_lpr": p.get("require_lpr", True) if len(parts) == 1 else None}

    def calc_base_development(self, e, ctx, p):
        emp = e["login"]
        reviews = ActivityReviews(self, emp, ctx, "base_development")
        call_rows = self._activity_rows(emp, ctx, "call")
        result_calls, call_funnel, plain_calls = self._result_calls(emp, ctx, p, call_rows)
        followup_summary = self.call_followup_summary(emp, ctx, result_calls, p)
        meetings, _ = self._meetings(emp, ctx, need_protocol=True)
        meeting_rows = self._activity_rows(emp, ctx, "meeting") if "touches" in p or "meetings_min" in p else []
        comps, extra = [], []
        if "touches" in p:
            t = p["touches"].get(ctx["month"], p["touches"]["default"])
            touch_calls = self._remaining_calls(reviews, "touch_calls", call_rows, result_calls, ctx, p)
            touches = (reviews.activities("touch_calls", call_rows, touch_calls) +
                       reviews.activities("touch_meetings", meeting_rows, [m for m in meetings if m["is_lpr"]]))
            comps.append(comp("Результативные касания", touches, t, "шт", source=SRC_B24, pace=self._pace(ctx, t)))
        if "result_calls_per_day" in p:
            # норма на месяц: N звонков × рабочие дни без дней уважительного отсутствия (прогул не вычитается)
            n = p["result_calls_per_day"]
            days, so_far = len(self._work_dates(e, ctx)), len(self._work_dates(e, ctx, upto=ctx["asof"]))
            t = n * days
            away = ctx["wd"] - days
            basis = f"{n} в день × {days} раб. дн." + (f", без {away} дн. отсутствия" if away else "")
            if p.get("calls_plain"):  # у ведущего специалиста в прежнем регламенте касания считались отдельно
                name, counted = f"Звонки {self.call_duration_label(p).lower()}, не секретарю", plain_calls
            else:
                name, counted = "Результативные звонки", result_calls
            counted = self._remaining_calls(reviews, "calls", call_rows, counted, ctx, p, p.get("calls_plain"))
            if reviews.exclusions("calls"):
                active_calls = [r for r in call_rows if not reviews.excluded("calls", r["id"])]
                result_calls, call_funnel, _ = self._result_calls(emp, ctx, p, active_calls)
                followup_summary = self.call_followup_summary(emp, ctx, result_calls, p,
                                                              excluded=reviews.exclusions("calls"))
            fact = self._reviewed_calls(reviews, call_rows, counted, result_calls, followup_summary, p)
            comps.append(comp(f"{name} ({basis})", fact, t, "шт", source=SRC_B24,
                              pace=n * so_far if ctx["in_progress"] else None, audit="calls"))
        if "meetings_min" in p:
            comps.append(comp("Встречи / ВКС", reviews.activities("meetings", meeting_rows, meetings), p["meetings_min"], "шт", source=SRC_B24,
                              pace=self._pace(ctx, p["meetings_min"]), audit="meetings"))
        kp_inputs = self._kp_inputs(emp, ctx) if "kp_out_of_tender" in p else None
        kp_sum = self._kp_with_letters(emp, ctx, reviews.visible_kp(kp_inputs)) if kp_inputs is not None else None
        kp_det = []
        if kp_sum:
            n, kp_extra, kp_det = kp_sum
            comps.append(comp("КП вне тендера: 1С + реестр исходящих", reviews.kp(p, n, kp_inputs), p["kp_out_of_tender"], "шт",
                              source="1С + журнал исходящих писем", pace=self._pace(ctx, p["kp_out_of_tender"]), audit="kp"))
            extra += kp_extra
        elif "kp_out_of_tender" in p:
            if self.config.get("letters_sheet", {}).get("url"):
                # КП вне тендера — письма тем из letters_sheet.topics в журнале исходящих
                n = self.q("SELECT COUNT(*) c FROM kp_letters WHERE emp=? AND dt>=? AND dt<=?",
                           emp, ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59")[0]["c"]
                src = "журнал исходящих писем"
            else:
                r = self.q("SELECT COUNT(*) c FROM kp WHERE emp=? AND out_of_tender=1 AND dt>=? AND dt<=?",
                           emp, ctx["first"].isoformat(), ctx["last"].isoformat())[0]
                # признак «вне тендера» в 1С может не вестись: тогда «нет данных», а не 0
                known = self.q("SELECT 1 FROM kp WHERE out_of_tender IS NOT NULL LIMIT 1")
                n, src = (r["c"] if known else None), SRC_1C
            comps.append(comp("КП вне тендера", reviews.kp(p, n, kp_inputs), p["kp_out_of_tender"], "шт", source=src,
                              pace=self._pace(ctx, p["kp_out_of_tender"]), audit="kp"))
        if "active_clients" in p:
            from .manual import kpi_decisions, kpi_exclusions
            # KPI месяца — клиенты, которые стали активными именно в этом месяце. Текущее состояние сравниваем
            # со снимком прошлого месяца, чтобы уже засчитанные клиенты не переносились в следующий месяц.
            has_snapshot = self.q("SELECT 1 FROM clients_monthly WHERE month=? LIMIT 1", ctx["month"])
            if has_snapshot and not ctx["in_progress"]:
                rows = self.q("SELECT * FROM clients_monthly WHERE emp=? AND month=?",
                              emp, ctx["month"])
                state_hint = "состояние на конец месяца"
            else:
                rows = self.q("SELECT * FROM clients WHERE emp=?", emp)
                state_hint = "состояние на сегодня" if ctx["in_progress"] or ctx["future"] else \
                    "снимка на конец месяца нет — показано текущее состояние CRM"
            prev_month = month_add(ctx["month"], -1)
            has_prev_snapshot = self.q("SELECT 1 FROM clients_monthly WHERE month=? LIMIT 1", prev_month)
            previous = kpi_decisions(self.con, emp, prev_month, "base_development", "clients")
            prev_ids = {ref for ref, value in previous.items() if value}
            if has_prev_snapshot:
                prev_ids.update(r["id"] for r in self.q(
                    "SELECT id FROM clients_monthly WHERE emp=? AND month=? AND need=1 AND strategy=1",
                    emp, prev_month) if previous.get(r["id"]) != 0)
                hint = f"стали активными в месяце; {state_hint}"
            else:
                hint = f"первый месяц учёта; {state_hint}"
            prev_ids -= kpi_exclusions(self.con, emp, prev_month, "base_development", "clients")
            approvals = reviews.decisions("clients")
            candidates = rows
            rows = [r for r in candidates if reviews.record("clients", r["id"], r["name"],
                    bool(r["need"] and r["strategy"] and r["id"] not in prev_ids))]
            comps.append(comp("Клиенты, ставшие активными в месяце", len(rows), p["active_clients"], "шт",
                              source=SRC_B24))
            active = self._activity_extra("Новые активные клиенты", "clients", rows, hint=hint)
            links = active["members"]
            extra.append(active)
            if e.get("position") == "tender_lead":
                extra[-1]["client_approvals"] = [
                    {"ref":r["id"],"label":r["name"],"url":record_url(self.config,"clients",r),
                     "value":approvals.get(r["id"])} for r in candidates if not reviews.excluded("clients", r["id"])]
            if not ("touches" in p or "result_calls_per_day" in p):  # KPI только по клиентам: показать, из чего он
                allc = [r for r in self.q("SELECT * FROM clients WHERE emp=? ORDER BY name,id", emp)
                        if not reviews.excluded("clients", r["id"])]
                extra += [self._activity_extra("Компаний, где ответственный", "clients", allc, hint="сейчас в CRM"),
                          self._activity_extra("С выявленной потребностью", "clients", (r for r in allc if r["need"])),
                          self._activity_extra("Со стратегией и датами каждого пункта", "clients",
                                               (r for r in allc if r["strategy"]))]
                return {"components": comps, "extra": extra, "funnel": None, "review_rows": reviews.rows,
                        "details": {"columns": ["Клиент, ставший активным в месяце"], "rows": [[r["name"]] for r in rows],
                                    "links": [[link["url"]] for link in links]}}
        return {
            "components": comps, "extra": extra, "review_rows": reviews.rows,
            "followup_summary": followup_summary,
            "funnel": {"title": "Как отбираются результативные звонки", "steps": call_funnel},
            "details": {"columns": ["Дата", "Клиент", "Длительность, мин", "Тема"],
                        "rows": [[r["dt"][:16].replace("T", " "), r["client"], round((r["duration"] or 0) / 60, 1),
                                  r["subject"]] for r in result_calls[:200]] +
                                [[d, client, "", kind + (f" — {note}" if note else "")] for d, kind, client, note in kp_det]},
        }

    def calc_tender_operations(self, e, ctx, p):
        """Тендеры 1С (ТТК_Тендер) сотрудника как ведущего менеджера в статусе «Отклонён» с датой тендера в месяце
        (onec_report.fetch_tenders → tenders_1c). Даты отклонения в 1С нет: «Дата итогов» почти всегда пуста. Норма — 0."""
        candidates = self.q("SELECT * FROM tenders_1c WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id",
                            e["login"], ctx["first"].isoformat(), ctx["last"].isoformat())
        reviews = ActivityReviews(self, e["login"], ctx, "tender_operations")
        rows = [r for r in candidates if not reviews.record("tenders", r["id"],
                " · ".join(str(v) for v in (r["doc"] or r["id"], r["client"], r["title"], r["status"]) if v),
                r["status"] != REJECTED) and not reviews.excluded("tenders", r["id"])]
        return {
            "review_rows": reviews.rows,
            "components": [comp("Тендеры в статусе «Отклонён»", len(rows), p.get("failures_max", 0),
                                "шт", op="<=", source=SRC_1C)],
            "details": {"columns": ["Тендер", "Клиент", "Дата тендера", "Лот"],
                        "rows": [[r["doc"], r["client"], r["dt"], r["title"]] for r in rows]},
        }

    def _review_week_scores(self, employee, ctx, code, criterion):
        _, weeks = self._manual(employee["login"], ctx["month"], criterion)
        review = self._record_review(employee, ctx, code, criterion + "_week")
        scores = []
        for week in weeks:
            if week["score"] is None:
                continue
            ref = week["week"]
            label = f"{CRITERIA_TITLES[criterion]} · неделя с {ref} · {week['score']} балл."
            accepted = review.apply(ref, label, True)
            if ref not in review.excluded:
                scores.append(week["score"] if accepted else 0)
        return sum(scores) / len(scores) if scores else None, weeks, review.rows

    def calc_exec_discipline(self, e, ctx, p):
        emp = e["login"]
        if p.get("assessment_period") == "month":
            from urllib.parse import urlencode
            from .crm_links import portal_origin, object_url
            from .task_efficiency import report
            scores = self.q("SELECT score,comment FROM monthly_scores WHERE emp=? AND month=? AND criterion='docs'", emp,ctx["month"])
            score = scores[0] if scores else {"score":None,"comment":""}
            snapshot = (report(self.con,e["b24_user_id"],ctx["month"]) if e.get("b24_user_id") else None) or {}
            value = snapshot.get("percent")
            tasks = RecordReview(self.con, emp, ctx["month"], "exec_discipline", "tasks")
            violations = 0
            task_total = snapshot.get("total")
            task_members, completed_members, violation_members, visible_tasks = [], [], [], []
            for task in snapshot.get("rows", []):
                remarks = len(task["violations"])
                member = {"label": task["title"], "url": object_url(self.config, "task", task["id"], e["b24_user_id"])}
                ok = tasks.apply(task["id"], "Задача · " + task["title"], remarks == 0)
                if str(task["id"]) in tasks.excluded:
                    task_total -= 1
                else:
                    visible_tasks.append(task)
                    task_members.append(member)
                    if task["completed"]:
                        completed_members.append(member)
                    if not ok:
                        violation_members.extend(dict(member, label=f"{task['title']} · срок {v['deadline']}")
                                                 for v in task["violations"])
                        if not remarks:
                            violation_members.append(dict(member, label=task["title"] + " · решение администратора"))
                    violations += 0 if ok else max(1, remarks)
            if snapshot and (tasks.decisions or tasks.excluded):
                value = math.floor(max(0, 100 - violations / task_total * 100) + .5) if task_total else 100
            origin = portal_origin(self.config)
            url = f"{origin}/company/personal/user/{int(e['b24_user_id'])}/tasks/effective/" if origin and e.get("b24_user_id") else None
            if url:
                url += "?" + urlencode({"apply_filter":"Y","DATETIME_datesel":"RANGE",
                    "DATETIME_from":ctx["first"].strftime("%d.%m.%Y"),"DATETIME_to":ctx["last"].strftime("%d.%m.%Y")})
            score_review = self._record_review(e, ctx, "exec_discipline", "docs_score")
            score_value = score["score"]
            if p.get("docs_source") != "contract_files" and score_value is not None:
                accepted = score_review.apply(ctx["month"], f"Документооборот · {score_value} балл.", True)
                score_value = None if ctx["month"] in score_review.excluded else score_value if accepted else 0
            result = {"components":[comp(CRITERIA_TITLES["docs"],score_value,100,"балл",source=SRC_MAN),
                                   comp("Эффективность задач Б24 за месяц",value/100 if value is not None else None,1.0,"%",source=SRC_B24)],
                    "aggregation":"equal_mean", "pay_known_components":True, "review_rows":tasks.rows + score_review.rows,
                    "manual":{"period":"month","month":ctx["month"],"criteria":["docs"],"scores":{"docs":score}},
                    "extra":[{"label":"Всего задач в расчёте за месяц","value":task_total,"members":task_members if snapshot else None},
                             {"label":"Завершено за месяц","value":len(completed_members) if tasks.excluded else snapshot.get("completed"),"members":completed_members if snapshot else None},
                             {"label":"Замечаний по срокам с учётом согласования","value":violations if snapshot else None,"members":violation_members if snapshot else None},
                             {"label":"Расчёт эффективности","value":(f"100 − ({violations} / {task_total}) × 100 ≈ {value:g}%" if task_total else "Нет задач — 100%") if snapshot else "Данные задач ещё не загружены",
                              "links":[{"label":"Открыть эффективность в Б24","url":url}] if url else [],
                              "hint":f"Период: {ctx['first']:%d.%m.%Y}–{ctx['last']:%d.%m.%Y}. " +
                                     (f"Задачи и история обновлены: {snapshot.get('fetched')}" if snapshot else "Ожидается загрузка задач и истории за этот период.")}],
                    "details":{"columns":["Задача","Роль","Создана","Завершена","Замечаний","Нарушенные сроки"],
                               "rows":[[t["title"],t["role"],t["created"],t["closed"],len(t["violations"]),
                                         ", ".join(x["deadline"].replace("T"," ") for x in t["violations"]) or "—"] for t in visible_tasks],
                               "links":[[object_url(self.config,"task",t["id"],e["b24_user_id"]),None,None,None,None,None] for t in visible_tasks]}}
            if ctx["month"] in score_review.excluded:
                result.pop("manual", None)
            if p.get("docs_source") == "contract_files":
                from .supply_documents import report as document_report
                documents = document_report(self.con,emp,ctx["first"],ctx["last"],ctx["asof"])
                contracts = RecordReview(self.con, emp, ctx["month"], "exec_discipline", "supply_contracts")
                matched = sum(bool(contracts.apply(r["id"], "Заказ поставщику · " + (r["doc"] or r["id"]),
                                                   bool(r["has_contract"]) if documents["known"] else None))
                              for r in documents["rows"])
                result["review_rows"].extend(contracts.rows)
                included = [row for row in contracts.rows if not row["excluded"]]
                complete = documents["known"] or bool(included) and all(row["value"] is not None for row in included)
                percent = matched / len(included) * 100 if complete and included else None
                result["components"][0] = comp(CRITERIA_TITLES["docs"],percent / 100 if percent is not None else None,1,"%",source=SRC_1C)
                result.pop("manual", None)
                result["extra"][0:0] = [
                    {"label":"Заказов поставщикам за месяц","value":len(included),"members":[r["label"] for r in included]},
                    {"label":"Заказов зачтено","value":matched,"members":[r["label"] for r in included if (r["auto"] if r["value"] is None else r["value"])]},
                    {"label":"Расчёт документооборота","value":
                        (f"{matched} / {len(included)} × 100%" if included else "Нет заказов для расчёта")
                        if complete else "Данные файлов договоров за период ещё не загружены"}]
                result["entry"] = {
                    "table":"supply_contracts", "title":"Договоры к заказам поставщикам", "readonly":True,
                    "note":"С декабря 2026 года достаточно действующей карточки в поле «Договор» или файла договора в заказе либо в связанной карточке. В имени файла ищем «договор» или отдельное сокращение «дог» без учёта регистра. Прочие вложения показаны справочно. Ранее учитывались только файлы договора из прежних источников. Один заказ учитывается один раз по дате заказа. Ответственный — из связанной заявки в отдел снабжения.",
                    "columns":["Заказ поставщику","Дата заказа","Поставщик","Заявка в ОС","Договор","Вложения","Основание автозачёта","Зачтён"],
                    "fields":[],
                    "rows":[{"ref":r["id"],"cells":[r["doc"],r["dt"],r["supplier"],r["request_docs"],r["contract_name"] or "—",
                              r["file_names"],r["contract_basis"],contracts.result_label(r["id"], "Да" if r["has_contract"] else "Нет")]} for r in documents["rows"] if str(r["id"]) not in contracts.excluded]}
                if not documents["known"]:
                    result["warnings"] = ["Документооборот снабжения — файлы договоров за выбранный период ещё не загружены из 1С."]
            return result
        comps, weeks_all, review_rows = [], {}, []
        for c in p.get("criteria", ["docs", "tasks"]):
            avg, weeks, reviews = self._review_week_scores(e, ctx, "exec_discipline", c)
            review_rows.extend(reviews)
            weeks_all[c] = weeks
            comps.append(comp(CRITERIA_TITLES[c], avg, 100, "балл", source=SRC_MAN))
        tasks = self.q("SELECT * FROM tasks WHERE emp=? AND deadline>=? AND deadline<=?",
                       emp, ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59")
        due = [t for t in tasks if parse_date(t["deadline"]) <= ctx["asof"]]
        on_time = [t for t in due if t["closed"] and t["closed"][:19] <= t["deadline"][:19]]
        share = len(on_time) / len(due) if due else None
        comps.append(comp("Задачи Б24 закрыты в срок (справочно)", share, 1.0, "%", source=SRC_B24, informative=True))
        overdue = [t for t in due if t not in on_time]
        return {
            "components": comps,
            "manual": {"criteria": p.get("criteria", ["docs", "tasks"]), "weeks": weeks_all},
            "review_rows": review_rows,
            "extra": [{"label": label, "value": len(rows), "members": [
                {"label": t["title"], "url": record_url(self.config,"tasks",t)} for t in rows
            ]} for label, rows in (("Задач со сроком в месяце", tasks), ("Просрочено / закрыто с опозданием", overdue))],
            "details": {"columns": ["Задача", "Срок", "Закрыта"],
                        "rows": [[t["title"], (t["deadline"] or "")[:10], (t["closed"] or "не закрыта")[:10]] for t in overdue],
                        "links": [[record_url(self.config,"tasks",t),None,None] for t in overdue]},
        }

    def _reviewed_fines(self, emp, ctx, code):
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        fines = self.q("SELECT '1c:' || id AS ref,dt,amount,reason FROM penalties WHERE emp=? AND dt>=? AND dt<=? "
                       "UNION ALL SELECT 'manual:' || id AS ref,dt,amount,reason FROM manual_penalties "
                       "WHERE emp=? AND dt>=? AND dt<=?", emp, first, last, emp, first, last)
        review = RecordReview(self.con, emp, ctx["month"], code, "penalty")
        accepted = [r for r in fines if review.apply(
            r["ref"], f"Учитывать штраф от {r['dt']} · {r['reason'] or 'без описания'} · {r['amount'] or 0} ₽", True)]
        return accepted, review.rows

    def calc_tender_receivables(self, e, ctx, p):
        emp = e["login"]
        g = self.q("SELECT * FROM guarantees WHERE emp=?", emp)
        contract = [r for r in g if r["kind"] == "contract" and _in(r["return_date"], ctx["first"], ctx["last"])]
        returns = RecordReview(self.con, emp, ctx["month"], "tender_receivables", "contract_return")
        days = []
        for r in contract:
            if r["acts_date"]:
                delay = (parse_date(r["return_date"]) - parse_date(r["acts_date"])).days
                if returns.apply(r["id"], f"Учитывать срок возврата обеспечения контракта {r['ref'] or r['id']} · {delay} дн.", True):
                    days.append(delay)
        avg_days = sum(days) / len(days) if days else None
        apps = [r for r in g if r["kind"] == "application" and _in(r["unblock_date"], ctx["first"], ctx["last"])]
        applications = RecordReview(self.con, emp, ctx["month"], "tender_receivables", "application_return")
        ok = [r for r in apps if applications.apply(r["id"], f"Возврат обеспечения заявки {r['ref'] or r['id']} в срок",
              bool(r["return_date"] and business_days_between(parse_date(r["unblock_date"]), parse_date(r["return_date"]),
                                                               self.holidays, self.workdays) <= 1))]
        total = applications.included_count
        share = len(ok) / total if total else None
        pen, fine_rows = self._reviewed_fines(emp, ctx, "tender_receivables")
        # штрафы вносит руководитель: пока за месяц нет ни штрафа, ни отметки «штрафов нет», пункт ждёт ввода
        from_1c = bool(self.q("SELECT 1 FROM penalties LIMIT 1"))
        checked = bool(self.q("SELECT 1 FROM penalty_checks WHERE emp=? AND month=?", emp, ctx["month"]))
        pen_fact = len(pen) if (fine_rows or checked or from_1c) else None
        rows = [["Обеспечение контракта", r["ref"], r["amount"], r["acts_date"], r["return_date"],
                 f"{(parse_date(r['return_date']) - parse_date(r['acts_date'])).days} дн."] for r in contract if r["acts_date"] and str(r["id"]) not in returns.excluded]
        rows += [["Обеспечение заявки", r["ref"], r["amount"], r["unblock_date"], r["return_date"] or "не возвращено",
                  "в срок" if r in ok else "просрочено"] for r in apps if str(r["id"]) not in applications.excluded]
        rows += [["Штраф", r["reason"], r["amount"], r["dt"], "", ""] for r in pen]
        return {
            "components": [
                comp("Среднее время возврата обеспечения контракта", avg_days, p["contract_return_days_max"], "дн", op="<=", source=SRC_1C),
                comp("Обеспечения заявок возвращены за 1 рабочий день", share, p["unblock_share_min"], "%", source=SRC_1C),
                comp("Штрафы за нарушение фин. дисциплины", pen_fact, p["penalties_max"], "шт", op="<=",
                     source=SRC_1C if from_1c else SRC_HAND),
            ],
            "details": {"columns": ["Тип", "Основание", "Сумма, ₽", "Дата события", "Возврат", "Итог"], "rows": rows},
            "review_rows": returns.rows + applications.rows + fine_rows,
        }

    def calc_conversion_kp_tenders(self, e, ctx, p):
        return self._order_conversion(e, ctx, p, "sales", "conversion_kp_tenders")

    def calc_conversion_sales(self, e, ctx, p):
        return self._order_conversion(e, ctx, p, "sales", "conversion_sales")

    def calc_gross_profit(self, e, ctx, p):
        """revenue — сумма заказов «В закуп» по дате заказа; ключ сохранён для существующих планов.
        gross_profit — валовая прибыль по месяцу подписания УПД/акта обеими сторонами."""
        emp = e["login"]
        metric = p.get("metric", "gross_profit")
        if metric == "revenue":
            return self._sales_order_plan(e, ctx, p)
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        counted = self.q("SELECT * FROM sales WHERE emp=? AND signed=1 AND COALESCE(signed_date, dt)>=? "
                         "AND COALESCE(signed_date, dt)<=?", emp, first, last)
        # документы месяца, не подписанные к концу месяца: засчитаются в месяце подписания
        pending = self.q("SELECT * FROM sales WHERE emp=? AND dt>=? AND dt<=? AND "
                         "(signed=0 OR signed IS NULL OR COALESCE(signed_date, dt)>?)", emp, first, last, last)

        def gp(r):
            return None if r["cost"] is None else (r["revenue"] or 0) - r["cost"]

        review = RecordReview(self.con, emp, ctx["month"], "gross_profit", "sale")
        included = []
        for records, signed in ((counted, True), (pending, False)):
            for r in records:
                label = f"Реализация {r['doc'] or r['id']} от {r['dt']} · {r['client'] or '—'}"
                if gp(r) is not None:
                    label += f" · ВП {gp(r):,.2f} ₽".replace(",", " ")
                if review.apply(r["id"], label, signed):
                    included.append(r)
        counted = [r for r in counted if str(r["id"]) not in review.excluded]
        pending = [r for r in pending if str(r["id"]) not in review.excluded]
        value = sum(gp(r) or 0 for r in included)
        # себестоимость из 1С не пришла: ВП была бы равна выручке, поэтому «нет данных»
        excluded = review.excluded | {row["ref"] for row in review.rows if row["value"] == 0}
        no_cost = any(r["cost"] is None and str(r["id"]) not in excluded for r in counted + pending)
        if no_cost:
            value = None
        plan_row = self.q("SELECT value FROM plans WHERE emp=? AND month=? AND metric=?", emp, ctx["month"], metric)
        plan = plan_row[0]["value"] if plan_row else self._default_plan(p)
        rows = [[r["doc"], r["client"], r["dt"], r["revenue"], r["cost"], gp(r),
                 (r["signed_date"] or r["dt"]) if r["signed"] else "нет"] for r in counted]
        rows += [[r["doc"], r["client"], r["dt"], r["revenue"], r["cost"], gp(r),
                  f"{r['signed_date']} — засчитано в месяце подписания" if r["signed"] and r["signed_date"]
                  else "не подписан"] for r in pending]
        res = {
            "review_rows": review.rows,
            "components": [comp("Валовая прибыль по учтённым УПД/актам", value, plan, "₽", source=SRC_1C,
                                pace=self._pace(ctx, plan))],
            "plan": {"metric": metric, "value": plan, "is_default": not plan_row},
            "extra": [{"label": "Выручка по учтённым документам", "value": sum(r["revenue"] or 0 for r in included), "fmt": "rub",
                       "members": [f"{_sales_doc_label('Реализация', r)} · {_rubles(r['revenue'] or 0)}" for r in included]},
                      {"label": "ВП по учтённым документам", "value": value, "fmt": "rub",
                       "members": [f"{_sales_doc_label('Реализация', r)} · {_rubles(gp(r))}" for r in included]},
                      {"label": "Документы месяца без подписи на конец месяца (ВП)", "value": sum(gp(r) or 0 for r in pending),
                       "members": [f"{_sales_doc_label('Реализация', r)} · {_rubles(gp(r))}" for r in pending],
                       "fmt": "rub", "hint": "засчитываются в месяце подписания обеими сторонами"}],
            "details": {"columns": ["Документ", "Клиент", "Дата документа", "Выручка, ₽", "Себестоимость, ₽", "ВП, ₽",
                                    "Подписан обеими сторонами"], "rows": rows},
        }
        if no_cost:
            for x in res["extra"][1:]:
                x["value"] = None
                x.pop("members", None)
            res["extra"].append({"label": "Себестоимость", "value": "нет данных",
                                 "hint": "в 1С не рассчитана: валовая прибыль появится, когда будет источник себестоимости"})
        return res

    def _sales_order_plan(self, e, ctx, p):
        orders, review_rows = self._reviewed_orders(e["login"], ctx, "sales", "gross_profit")
        missing = self._missing_datasets(ctx, ("conversion_orders",))
        unknown = sum(r["amount"] is None for r in orders)
        value = None if missing or unknown else round(sum(r["amount"] for r in orders), 2)
        plan_row = self.q("SELECT value FROM plans WHERE emp=? AND month=? AND metric='revenue'", e["login"], ctx["month"])
        plan = plan_row[0]["value"] if plan_row else self._default_plan(p)
        warnings = []
        if missing:
            warnings.append("Для плана продаж нет полной выгрузки заказов клиента за выбранный период. Обновите данные.")
        elif unknown:
            warnings.append(f"У {unknown} заказов отсутствует поле «Сумма». Обновите данные из 1С; факт плана пока не определён.")
        reviewed = any(row["value"] is not None or row["excluded"] for row in review_rows)
        name = "Сумма учтённых заказов клиента" if reviewed else "Сумма заказов клиента в статусе «В закуп»"
        members = [f"{_sales_doc_label('Заказ клиента', r)} · {_rubles(r['amount'])}" for r in orders]
        return {"components": [comp(name, value, plan, "₽", source=SRC_1C,
                                    pace=self._pace(ctx, plan))],
                "plan": {"metric": "revenue", "value": plan, "is_default": not plan_row},
                "extra": [{"label": "Учтённые заказы клиента" if reviewed else "Заказы клиента «В закуп»",
                           "value": None if missing else len(orders), **({"members": members} if not missing else {})},
                          {"label": "Сумма заказов", "value": value, "fmt": "rub",
                           **({"members": members} if value is not None else {}),
                           "hint": "Поле «Сумма» заказа клиента в 1С; по дате заказа и его менеджеру"}],
                "warnings": warnings, "review_rows": review_rows,
                "details": {"columns": ["Заказ клиента", "Клиент", "Дата заказа", "Статус", "Сумма, ₽"],
                            "rows": [[r["doc"], r["client"], r["dt"], r["status"], r["amount"]] for r in orders]}}

    def calc_qualified_leads(self, e, ctx, p):
        reviews = ActivityReviews(self, e["login"], ctx, "qualified_leads")
        approvals = reviews.decisions("leads")
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat() + "T23:59:59"
        rows = self.q("SELECT * FROM leads WHERE emp=? AND "
                      "(qualified_date BETWEEN ? AND ? OR first_contact BETWEEN ? AND ?)",
                      e["login"], first, last, first, last)
        names = [("need", "потребность"), ("budget", "бюджет и сроки"), ("lpr", "ЛПР"), ("solvency", "платёжеспособность"),
                 ("next_step", "следующий шаг")]
        # Keep a reviewed open lead in its review month after a later qualification or month-end.
        open_ = self.q("SELECT * FROM leads WHERE emp=? AND qualified_date IS NULL", e["login"]) if ctx["in_progress"] else []
        seen = {r["id"] for r in rows + open_}
        saved_ids = sorted((approvals.keys() | reviews.exclusions("leads")) - seen)
        for start in range(0, len(saved_ids), 500):
            refs = saved_ids[start:start+500]
            rows += self.q(f"SELECT * FROM leads WHERE emp=? AND id IN ({','.join('?' for _ in refs)})",
                           e["login"], *refs)
        dated_ids = {r["id"] for r in rows}
        rows += [r for r in open_ if r["id"] not in dated_ids]
        good, det, complete = [], [], []
        for r in rows:
            miss = [n for k, n in names if not r[k]]
            auto = not miss and (r["qualified_date"] or "")[:7] == ctx["month"]
            accepted = reviews.record("leads", r["id"], r.get("title"), auto)
            if reviews.excluded("leads", r["id"]):
                continue
            if auto:
                complete.append(r)
            if accepted:
                good.append(r)
            status = "целевой" if auto else "не квалифицирован в этом месяце"
            if miss:
                status = "не заполнено: " + ", ".join(miss)
            value = approvals.get(r["id"])
            if value == 0:
                status += " · не согласовано администратором"
            det.append([r["title"], (r["qualified_date"] or "—")[:10], status, value])
        rows = [r for r in rows if not reviews.excluded("leads", r["id"])]
        partial = [r for r in open_ if not reviews.excluded("leads", r["id"]) and any(r[k] for k, _ in names)]
        return {
            "review_rows": reviews.rows,
            "components": [comp("Новые целевые лиды", len(good), p["min_leads"], "шт", source=SRC_B24,
                                pace=self._pace(ctx, p["min_leads"]))],
            "extra": [self._activity_extra("Лидов с выполненными 5 условиями в месяце", "leads", complete),
                      self._activity_extra("Лидов в работе, где выполнена часть условий", "leads", partial,
                                           hint="засчитаются, когда будут выполнены все пять")],
            "details": {"columns": ["Лид", "Квалифицирован", "Статус", "Согласовано"], "rows": det,
                        "links": [[record_url(self.config,"leads",r),None,None,None] for r in rows],
                        "lead_approval": {"column": 3, "rows": [r for r in reviews.rows if not r["excluded"]]}},
        }

    def calc_operational_activity(self, e, ctx, p):
        emp = e["login"]
        reviews = ActivityReviews(self, emp, ctx, "operational_activity")
        call_rows = self._activity_rows(emp, ctx, "call")
        active_calls = [r for r in call_rows if not reviews.excluded("calls", r["id"])]
        result_calls, call_funnel, _ = self._result_calls(emp, ctx, p, active_calls)
        followup_summary = self.call_followup_summary(emp, ctx, result_calls, p, excluded=reviews.exclusions("calls"))
        calls_fact = self._reviewed_calls(reviews, call_rows, result_calls, result_calls, followup_summary, p)
        wd = len(self._work_dates(e, ctx))  # рабочие дни месяца без дней уважительного отсутствия
        if "result_calls_per_day" in p:
            calls_target = p["result_calls_per_day"] * wd
            calls_name = f"Результативные звонки ({p['result_calls_per_day']} в день × {wd} раб. дн.)"
        else:
            calls_target = p["result_calls_month"]
            calls_name = "Результативные звонки"

        kp_inputs = self._kp_inputs(emp, ctx)
        visible = reviews.visible_kp(kp_inputs)
        kp_all, letters, _ = visible
        kp_target = p["kp_per_day"] * wd
        extra, kp_det = [], []
        kp_sum = self._kp_with_letters(emp, ctx, visible)
        if kp_sum:
            n, extra, kp_det = kp_sum
            kp_comp = comp(f"КП: 1С + реестр исходящих ({p['kp_per_day']} в день × {wd} раб. дн.)", reviews.kp(p, n, kp_inputs), kp_target, "шт",
                           source="1С + журнал исходящих писем", pace=self._pace(ctx, kp_target), audit="kp")
        elif p.get("kp_confirmation", "b24") == "b24":
            # регламент: КП загружено в 1С, а скан исходящего письма прикреплён к карточке сделки в Б24
            kp_fact = min(len(kp_all), len(letters))
            # письма берутся из журнала исходящих (Google-таблица), если он подключён, иначе из сделок Б24
            sheet = bool(self.config.get("letters_sheet", {}).get("url"))
            where, src = ("в журнале исходящих", "журнал исходящих писем") if sheet else ("в сделке Б24", SRC_B24)
            kp_comp = comp(f"КП в 1С, подтверждённые письмом {where} ({p['kp_per_day']} в день × {wd} раб. дн.)",
                           reviews.kp(p, kp_fact, kp_inputs), kp_target, "шт", source=f"{SRC_1C} + {src}", pace=self._pace(ctx, kp_target), audit="kp")
            extra += [self._activity_extra("КП загружено в 1С", "kp", kp_all),
                      self._activity_extra("Исходящих писем в журнале" if sheet else "Исходящих писем с КП и вложением в сделках Б24",
                                           "kp_letters", letters, hint="засчитывается меньшее из двух чисел")]
        else:
            kp_ok = [k for k in kp_all if k["confirmed"]]
            kp_comp = comp(f"КП в 1С со сканом письма ({p['kp_per_day']} в день × {wd} раб. дн.)", reviews.kp(p, len(kp_ok), kp_inputs),
                           kp_target, "шт", source=SRC_1C, pace=self._pace(ctx, kp_target), audit="kp")
            extra.append(self._activity_extra("КП без подтверждения отправки", "kp", (k for k in kp_all if not k["confirmed"])))

        meetings, meetings_all = self._meetings(emp, ctx, need_protocol=True)
        # регламент: встреча закрывается в день проведения
        late_close = [m for m in meetings if not reviews.excluded("meetings", m["id"]) and m["closed_dt"] and m["dt"] and m["closed_dt"][:10] > m["dt"][:10]]
        if p.get("meeting_same_day_close"):
            meetings, _ = self._meetings(emp, ctx, need_protocol=True, same_day_close=True)
        no_protocol = [m for m in meetings_all if not reviews.excluded("meetings", m["id"])
                       and not (m["has_protocol"] and m["has_summary"])]
        extra += [self._activity_extra("Встречи без протокола/резюме", "activities", no_protocol),
                  self._activity_extra("Встречи закрыты не в день проведения", "activities", late_close,
                                       hint="не засчитываются" if p.get("meeting_same_day_close") else "справочно")]
        det = [[d, client, kind, note] for d, kind, client, note in kp_det]
        det += [[m["dt"][:10], m["client"], "Встреча", "нет протокола или резюме"] for m in no_protocol]
        det += [[m["dt"][:10], m["client"], "Встреча", f"закрыта {m['closed_dt'][:10]}, не в день проведения"]
                for m in late_close]
        return {
            "review_rows": reviews.rows,
            "aggregation": "equal_mean",
            "components": [
                comp(calls_name, calls_fact, calls_target, "шт", source=SRC_B24, pace=self._pace(ctx, calls_target), audit="calls"),
                kp_comp,
                comp("Встречи с протоколом и резюме", reviews.activities("meetings", self._activity_rows(emp, ctx, "meeting"), meetings), p["meetings_min"], "шт", source=SRC_B24,
                     pace=self._pace(ctx, p["meetings_min"]), audit="meetings"),
            ],
            "funnel": {"title": "Как отбираются результативные звонки", "steps": call_funnel},
            "followup_summary": followup_summary,
            "extra": extra,
            "details": {"columns": ["Дата", "Клиент", "Тип", "Комментарий"], "rows": det},
        }

    def _receivable_rows(self, emp, from_1c=False):
        """Документы со сроком оплаты: этапы оплаты заказов клиентов из 1С (receivables, только from_1c — пункт
        с октября 2026; прошлые месяцы остаются на ручном вводе) или реализации со сроком, введённым руководителем."""
        if from_1c and self.has_1c_receivables():
            return self.q("SELECT * FROM receivables WHERE emp=?", emp), SRC_1C
        # в 1С сроки оплаты не ведутся: срок и дату оплаты реализаций вводит руководитель
        return self.q("SELECT id, doc, client, dt AS ship_date, due_date, paid_date, revenue AS amount FROM sales "
                      "WHERE emp=? AND due_date IS NOT NULL", emp), SRC_INPUT

    def has_1c_receivables(self):
        return bool(self.q("SELECT 1 FROM receivables LIMIT 1"))

    def calc_receivables_overdue(self, e, ctx, p):
        result = self._receivables_overdue_data(e, ctx, p)
        if not p.get("penalties_zero"):
            return result
        fines, fine_rows = self._reviewed_fines(e["login"], ctx, "receivables_overdue")
        result.setdefault("review_rows", []).extend(fine_rows)
        checked = bool(self.q("SELECT 1 FROM penalty_checks WHERE emp=? AND month=?", e["login"], ctx["month"]))
        source_known = not self._missing_datasets(ctx, ("penalties",))
        known = bool(fine_rows or checked or source_known)
        result["components"].append(comp("Штрафы за нарушение финансовой дисциплины", len(fines) if known else None,
                                         0, "шт", op="<=", source=SRC_1C if source_known else SRC_HAND))
        result["uses_penalties"] = True
        result["penalties_source_known"] = source_known
        result["payout_pending"] = not known or any(c["pct"] is None for c in result["components"])
        result["penalty_zero"] = "Есть штраф за выбранный месяц: KPI 5 полностью обнулён." if fines else None
        if result.get("extra") and self.rules.get("payout", {}).get("mode") != "proportional":
            result["extra"][0]["label"] = "Выплата по шкале просрочки (до штрафов)"
        result.setdefault("extra", []).append({"label": "Проверка штрафов",
            **({"members": [f"Штраф от {r['dt']} · {r['reason'] or 'без описания'} · {_rubles(r['amount'])}"
                             for r in fines]} if known else {}), "value":
            "Есть штраф — выплата по пункту 0 ₽" if fines else "Штрафов нет" if known else "Ожидает подтверждения руководителя"})
        return result

    def _receivables_overdue_data(self, e, ctx, p):
        """С октября 2026: самая большая просрочка оплаты за месяц в рабочих днях → доля выплаты пункта по шкале
        scale [[до N раб. дн. включительно, доля], …]; больше последнего порога — 0. Весь KPI не обнуляется.
        Сроки и оплаты — из 1С по заказам клиентов (правила оплаты и расчёты с клиентами)."""
        rows, src = self._receivable_rows(e["login"], from_1c=True)
        scale = p.get("scale", [[7, 1.0], [14, 0.5]])
        name = "Самая большая просрочка оплаты"
        if not rows and src != SRC_1C:  # сроки не введены: «просрочки 0 дн.» было бы ложным выполнением
            # (в выгрузке 1С отсутствие строк значит, что отгруженных неоплаченных заказов нет)
            return {"components": [comp(name, None, scale[0][0], "раб. дн", op="<=", source=src)]}
        kind = "receivable" if src == SRC_1C else "sale_due"
        review = RecordReview(self.con, e["login"], ctx["month"], "receivables_overdue", kind)
        worst, det, edits, considered = 0, [], [], []
        overrides = {(r["ref"], r["field"]): r["value"] for r in self.q(
            "SELECT m.ref,m.field,m.value FROM manual_fields m JOIN receivables r ON r.id=m.ref "
            "WHERE m.tbl='receivables' AND m.field IN ('due_date','paid_date') AND r.emp=?", e["login"])} if src == SRC_1C else {}
        for raw in rows:
            r = state_at(raw, ctx["asof"]) if src == SRC_1C else raw
            source_paid = r["paid_date"]
            if (raw["id"], "due_date") in overrides:
                r = {**r, "due_date": overrides[(raw["id"], "due_date")]}
            payment = overrides.get((raw["id"], "paid_date"))
            if payment is not None:
                r = {**r, "paid_date": None if payment == "unpaid" else payment}
                if source_paid and not r["amount"] and r.get("ship_date"):
                    r["amount"] = r.get("planned_amount") or raw["amount"]
            due = parse_date(r["due_date"])
            paid = parse_date(r["paid_date"])
            created = parse_date(r.get("order_date"))
            shipped = parse_date(r.get("ship_date"))
            if not due or (paid and paid < ctx["first"]) or (created and created > ctx["asof"]):
                continue
            paid_now = paid and paid <= ctx["asof"]
            has_debt = bool((r["amount"] or 0) > 0 and (not shipped or shipped <= ctx["asof"]))
            end = paid if paid_now else ctx["asof"]
            od = business_days_between(due, end, self.holidays, self.workdays) if has_debt else 0
            if review.apply(raw["id"], f"Учитывать просрочку {r['doc'] or raw['id']} · срок {r['due_date']} · {od} раб. дн.", True):
                worst = max(worst, od)
                considered.append((od, f"{r['doc'] or raw['id']} · срок {r['due_date']} · {od} раб. дн."))
            if str(raw["id"]) in review.excluded:
                continue
            if paid_now:
                status = "Оплачен с просрочкой" if od else "Оплачен"
            elif not has_debt:
                status = "Не отгружен" if not shipped or shipped > ctx["asof"] else "Нет задолженности"
            else:
                status = "Просрочен" if od else "Срок не наступил" if due > ctx["asof"] else "Не просрочен"
            if od > 0 or src == SRC_1C:
                det.append([r["doc"], r["client"], r.get("planned_amount") or r["amount"], r["due_date"],
                            paid.isoformat() if paid_now else "не оплачено", od,
                            0 if paid_now or not has_debt else r["amount"], status,
                            "—" if paid_now else "До полной оплаты"])
                edits.append({"ref": raw["id"], "manual": (raw["id"], "due_date") in overrides, "source_value": raw["due_date"],
                              "paid": {"ref": raw["id"], "manual": payment is not None, "source_value": source_paid,
                                       "effective_value": r["paid_date"]}})
        ordered = sorted(zip(det, edits), key=lambda x: (-x[0][5], x[0][3]))
        det, edits = [r for r, _ in ordered], [meta for _, meta in ordered]
        paid_edits = [meta.pop("paid") for meta in edits]
        share = next((s for days, s in scale if worst <= days), 0.0)
        bands = "; ".join(f"до {d} — {round(s * 100)}%" for d, s in scale) + f"; больше {scale[-1][0]} — 0%"
        proportional = self.rules.get("payout", {}).get("mode") == "proportional"
        performance = comp(name, worst, scale[0][0], "раб. дн", op="<=", source=src)
        return {
            "components": [performance],
            "review_rows": review.rows,
            **({"payout_share": share} if not proportional else {}),
            "extra": [{"label": "Доля стоимости KPI по выполнению" if proportional else "Выплата по шкале",
                       "value": f"{payout_fraction(performance['pct']) * 100:.0f}%" if proportional else f"{round(share * 100)}%",
                       "members": [label for days, label in considered if days == worst],
                       "hint": "Стоимость пункта × процент выполнения, максимум 100%; штраф обнуляет этот пункт" if proportional else bands},
                      {"label": "Состояние на дату", "value": ctx["asof"].isoformat()}],
            "details": {"columns": ["Заказ клиента" if src == SRC_1C else "Документ", "Клиент", "Сумма, ₽", "Срок оплаты",
                                    "Оплачено полностью", "Просрочка, раб. дн", "Остаток на дату, ₽", "Статус",
                                    "Контроль в следующих месяцах"], "rows": det,
                        **({"date_edit": {"table": "receivables", "field": "due_date", "column": 3, "rows": edits},
                            "paid_edit": {"table": "receivables", "field": "paid_date", "column": 4, "rows": paid_edits}}
                           if src == SRC_1C else {})},
        }

    def calc_receivables_pm(self, e, ctx, p):
        rows, src = self._receivable_rows(e["login"])
        if not rows:
            # сроков оплаты нет: «просрочки 0 дн.» было бы ложным выполнением
            return {"components": [comp("Оплачено в срок (по отгрузкам со сроком в месяце)", None, 1.0, "%", source=src),
                                   comp("Максимальная просрочка", None, p["overdue_days_max"], "дн", op="<=", source=src)]}
        due_in = [r for r in rows if _in(r["due_date"], ctx["first"], min(ctx["last"], ctx["asof"]))]
        payments = RecordReview(self.con, e["login"], ctx["month"], "receivables_pm", "payment_on_time")
        overdue = RecordReview(self.con, e["login"], ctx["month"], "receivables_pm", "sale_due")
        on_time = [r for r in due_in if payments.apply(r["id"], f"Оплачено в срок · {r['doc'] or r['id']} · {r['due_date']}",
                   bool(r["paid_date"] and parse_date(r["paid_date"]) <= parse_date(r["due_date"])))]
        total = payments.included_count
        share = len(on_time) / total if total else None
        # максимальная просрочка на конец месяца (или на сегодня) по всем документам
        worst, det = 0, []
        for r in rows:
            due = parse_date(r["due_date"])
            if not due or due > ctx["asof"]:
                continue
            paid = parse_date(r["paid_date"])
            if paid and paid < ctx["first"]:
                continue
            end = paid if paid and paid <= ctx["asof"] else ctx["asof"]
            od = max(0, (end - due).days)
            included = overdue.apply(r["id"], f"Учитывать просрочку {r['doc'] or r['id']} · срок {r['due_date']} · {od} дн.", True)
            if str(r["id"]) in overdue.excluded:
                continue
            if od > 0:
                if included:
                    worst = max(worst, od)
                det.append([r["doc"], r["client"], r["amount"], r["due_date"], r["paid_date"] or "не оплачено", od])
        det.sort(key=lambda x: -x[5])
        res = {
            "components": [
                comp("Оплачено в срок (по отгрузкам со сроком в месяце)", share, 1.0, "%", source=src),
                comp("Максимальная просрочка", worst, p["overdue_days_max"], "дн", op="<=", source=src),
            ],
            "details": {"columns": ["Документ", "Клиент", "Сумма, ₽", "Срок оплаты", "Оплачено", "Просрочка, дн"], "rows": det},
            "review_rows": payments.rows + overdue.rows,
        }
        if worst > p["overdue_days_max"] and p.get("zero_all_if_overdue"):
            res["zero_all"] = f"Просрочка дебиторской задолженности {worst} дн. (более {p['overdue_days_max']}). " \
                              f"По регламенту KPI не выплачивается."
        return res

    def calc_on_time_delivery(self, e, ctx, p):
        from .supply_delivery import delivery_groups, delivery_overrides
        review = self._record_review(e, ctx, "on_time_delivery", "customer_order")
        current_day = today().isoformat()
        cutoff = min(ctx["last"], ctx["asof"]).isoformat()
        rows = [r for r in delivery_groups(self.q("SELECT * FROM supplier_orders WHERE emp=? ORDER BY dt,doc,id", e["login"]), delivery_overrides(self.con))
                if r["planned_date"] and ctx["first"].isoformat() <= r["planned_date"] <= ctx["last"].isoformat()]
        det, ok, awaiting = [], [], []
        for r in rows:
            reasons = []
            actual = r["customer_actual_date"]
            pending = r["planned_date"] >= current_day and (not actual or actual > cutoff)
            if not actual or actual > ctx["asof"].isoformat():
                reasons.append("не поставлено на дату расчёта")
            elif actual > r["planned_date"]:
                reasons.append(f"опоздание {(parse_date(actual) - parse_date(r['planned_date'])).days} дн.")
            if actual and not r["complete"]:
                reasons.append("недопоставка")
            for supplier in r["rows"]:
                if not supplier.get("defect"):
                    continue
                fixed = supplier.get("defect_fixed_date")
                label = supplier.get("doc") or supplier["id"]
                if not fixed or fixed > ctx["asof"].isoformat():
                    reasons.append(f"{label}: брак не исправлен на дату расчёта")
                elif fixed > r["planned_date"]:
                    days = (parse_date(fixed) - parse_date(r["planned_date"])).days
                    reasons.append(f"{label}: брак исправлен с опозданием {days} дн.")
            effective = review.apply(r["ref"], r["doc"], None if pending else not reasons)
            if r["ref"] in review.excluded:
                continue
            if effective is None:
                awaiting.append(r["doc"])
            elif effective:
                ok.append(r["doc"])
            else:
                det.append([r["doc"], ", ".join(x["doc"] or x["id"] for x in r["rows"]), r["planned_date"], actual or "—",
                            review.result_label(r["ref"], ", ".join(reasons))])
        total = review.included_count
        late_share = len(det) / total if total else None
        component = comp("Доля просроченных поставок", late_share, p["late_share_max"], "%", op="<=", source=SRC_INPUT)
        if late_share is not None and late_share > p["late_share_max"]:
            component["pct"] = max(0, (1 - late_share) / (1 - p["late_share_max"]))
        return {
            "components": [component], "review_rows": review.rows,
            "extra": [extra_count("Заказов клиента с плановой датой в месяце", (r["label"] for r in review.rows if not r["excluded"])),
                      extra_count("Вовремя и в полном объёме", ok),
                      extra_count("Просрочено или с нарушениями", (f"{r[0]} · {r[-1]}" for r in det)),
                      extra_count("Ожидают поставки в пределах срока", awaiting)],
            "details": {"columns": ["Заказ клиента", "Заказы поставщикам", "Плановая дата поставки", "Фактическая дата поставки", "Нарушение"], "rows": det},
        }

    def calc_deferred_payment(self, e, ctx, p):
        review = self._record_review(e, ctx, "deferred_payment", "supplier_order")
        rows = self.q("SELECT * FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? AND amount_novat>=?",
                      e["login"], ctx["first"].isoformat(), ctx["last"].isoformat(), p["threshold"])
        good, pending = [], []
        for r in rows:
            auto = None
            if r["deferred_share"] is not None and r["deferral_days"] is not None:
                auto = r["deferred_share"] >= p["deferred_share_min"] - EPS and r["deferral_days"] >= p["deferral_days_min"]
            effective = review.apply(r["id"], r["doc"], auto)
            if r["id"] in review.excluded:
                continue
            if effective:
                good.append(r)
            elif effective is None:
                pending.append(r)
        total = review.included_count
        rows = [r for r in rows if r["id"] not in review.excluded]
        if p.get("basis") == "amount":
            tot = sum(r["amount_novat"] for r in rows)
            share = sum(r["amount_novat"] for r in good) / tot if tot else None
        else:
            share = len(good) / total if total else None
        # условия отсрочки вводит руководитель: пока они не введены по всем заказам, пункт ждёт ввода
        if pending:
            share = None
        splits = self._split_orders(e["login"], ctx, p["threshold"])
        res = {
            "components": [comp("Доля заказов с отсрочкой", share, p["target"], "%", source=SRC_INPUT)],
            "review_rows": review.rows,
            "extra": [extra_count(f"Заказов от {p['threshold']:,.0f} ₽ без НДС".replace(",", " "),
                                  (r["label"] for r in review.rows if not r["excluded"])),
                      extra_count("С отсрочкой ≥ 30% суммы на ≥ 14 дней", (r["doc"] or r["id"] for r in good)),
                      {**extra_count("Возможное дробление заказов", (", ".join(r["doc"] or r["id"] for r in items)
                                                                     for _, items, _ in splits)),
                       "hint": "мелкие заказы одного лота или заказа клиента у одного поставщика в сумме выше порога"},
                      extra_count("Ждут ввода условий отсрочки", (r["doc"] or r["id"] for r in pending))],
            "details": {"columns": ["Заказ", "Поставщик", "Сумма без НДС, ₽", "Доля отсрочки", "Дней отсрочки", "Засчитан"],
                        "rows": [[r["doc"], r["supplier"], r["amount_novat"], r["deferred_share"], r["deferral_days"],
                                  review.result_label(r["id"], "ждёт ввода" if r in pending else "да" if r in good else "нет")] for r in rows] +
                                [[", ".join(x["doc"] for x in items), items[0]["supplier"], total, None, None,
                                  "возможное дробление"] for _, items, total in splits],
                        "pct_cols": [3]},
        }
        if splits:
            res["warnings"] = ["KPI 2: возможное дробление заказа — " + ", ".join(x["doc"] for x in items) +
                               f" на {total:,.0f} ₽ без НДС".replace(",", " ") for _, items, total in splits]
        return res

    def _split_orders(self, emp, ctx, threshold):
        """Заказы ниже порога, которые вместе (один лот или один заказ клиента у одного поставщика) превышают порог.
        Регламент запрещает дробить заказ, чтобы уйти из-под порога 500 000 ₽."""
        rows = self.q("SELECT * FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? AND amount_novat<?",
                      emp, ctx["first"].isoformat(), ctx["last"].isoformat(), threshold)
        groups = {}
        for r in rows:
            if r["lot"]:
                key = ("lot", r["lot"])
            elif r["customer_order"]:
                key = ("order", r["customer_order"], r["supplier"])
            else:
                continue
            groups.setdefault(key, []).append(r)
        out = []
        for key, items in groups.items():
            total = sum(i["amount_novat"] or 0 for i in items)
            if len(items) > 1 and total >= threshold:
                out.append((key, items, total))
        return out

    def calc_competitive_purchases(self, e, ctx, p):
        """Закупки из той же базы заказов поставщикам, что KPI 2. Один заказ — одна закупка; заказы с одинаковым
        явно указанным лотом объединяются и проверяются по общей сумме без НДС. Проект/заказ клиента сам по себе
        лотом не считается: несколько заказов по 150 тыс. попадут в KPI только при общем лоте от порога."""
        rows = self.q("SELECT * FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt, doc",
                      e["login"], ctx["first"].isoformat(), ctx["last"].isoformat())
        def flag(items, field):
            values = [r[field] for r in items if r[field] is not None]
            return int(any(values)) if values else 0

        review = self._record_review(e, ctx, "competitive_purchases", "purchase")
        purchases = []
        for key, items, amount in qualifying_purchase_groups(rows, p["threshold"]):
            counts = [r["kp_count"] for r in items if r["kp_count"] is not None]
            purchase = {
                "key": key, "items": items, "amount": amount,
                "lot": (items[0]["lot"] or "").strip(),
                "docs": ", ".join(r["doc"] or r["id"] for r in items),
                "suppliers": ", ".join(dict.fromkeys(r["supplier"] or "—" for r in items)),
                # Источник поля kp_count — не число КП: загрузчик 1С записывает сюда количество поставщиков
                # (Поставщик 1…10) в связанной заявке в отдел снабжения.
                "supplier_count": max(counts) if counts else None,
                **{f: flag(items, f) for f in ("single_source", "emergency", "justified")},
            }
            purchases.append(purchase)

        excluded, pending, good = [], [], []
        for r in purchases:
            ref = ":".join(map(str, r["key"]))
            if ref in review.excluded:
                review.apply(ref, r["lot"] or r["docs"], None)
                continue
            if r["single_source"]:
                r["result"] = "исключена: монополия подтверждена письмом"
                excluded.append(r)
                continue
            if r["emergency"]:
                r["result"] = "исключена: аварийная закупка"
                excluded.append(r)
                continue
            competitive = r["supplier_count"] is not None and r["supplier_count"] >= p["supplier_min"]
            auto = None if r["supplier_count"] is None else bool(competitive or r["justified"])
            valid = review.apply(ref, r["lot"] or r["docs"], auto)
            if valid is None:
                r["result"] = "нет данных о поставщиках в заявке"
                pending.append(r)
                continue
            if valid:
                good.append(r)
                r["result"] = "да — не менее 3 поставщиков" if competitive else "да — утверждённое обоснование"
            else:
                r["result"] = "нет: меньше 3 поставщиков и нет утверждённого обоснования"
            r["result"] = review.result_label(ref, r["result"])
        purchases = [r for r in purchases if ":".join(map(str, r["key"])) not in review.excluded]
        base = [r for r in purchases if r not in excluded]
        share = None if pending else (len(good) / len(base) if base else None)
        # Количество поставщиков приходит только из заявки 1С и вручную не подменяется: если связи/данных нет,
        # это «нет данных», а не ожидание оценки руководителя.
        component_source = SRC_1C if pending or not base else SRC_INPUT
        return {
            "components": [comp("Доля конкурентных или обоснованных закупок", share, p["target"], "%",
                                source=component_source)], "review_rows": review.rows,
            "extra": [
                extra_count(f"Закупок от {p['threshold']:,.0f} ₽ без НДС".replace(",", " "),
                            (f"{r['docs']} · {r['result']}" for r in purchases)),
                extra_count("Не менее 3 поставщиков или есть обоснование", (r["docs"] for r in good)),
            ],
            "details": {
                "columns": ["Лот / заказы", "Поставщики по заказам", "Сумма без НДС, ₽",
                            "Поставщиков в заявке отдела снабжения", "Итог"],
                "rows": [[r["lot"] or r["docs"], r["suppliers"], r["amount"], r["supplier_count"], r["result"]]
                         for r in purchases],
            },
        }

    def calc_supply_funnel(self, e, ctx, p):
        return self._order_conversion(e, ctx, p, "supply", "supply_funnel")

    # ------------------------------------------------------------------ assembly
    @staticmethod
    def items_for(pos, month):
        """Пункты KPI должности, действующие в месяце ГГГГ-ММ: from / until — первый и последний месяц действия
        (включительно), weights — {«с какого месяца»: вес} поверх weight. Номера n — по порядку действующих пунктов:
        прошлые месяцы считаются по правилам того времени, а не задним числом."""
        out = []
        for it in pos["items"]:
            if it.get('enabled') is False:
                continue
            if (it.get("from") and month < it["from"]) or (it.get("until") and month > it["until"]):
                continue
            w = it["weight"]
            for since, v in sorted((it.get("weights") or {}).items()):
                if month >= since:
                    w = v
            out.append({**it, "weight": w})
        for n, it in enumerate(out, 1):
            it["n"] = n
        return out

    def compute(self, login, month):
        e = self.employee(login)
        pos = self.rules["positions"][e["position"]]
        ctx = self._ctx(month)
        payout_cfg = self.rules.get("payout", {})
        before_launch = month < (pos.get("active_from") or "")
        draft = before_launch or bool(pos.get("draft"))
        bonus = 0 if before_launch else (pos["kpi_bonus"] or 0)
        issues = list(pos.get("setup_issues") or [])
        if before_launch:
            issues = [f"Начисления действуют с {pos['active_from']}. За этот период премия не начисляется."]
        items, zero_all, warnings = [], [], [] if draft else issues[:1]
        absence = self._absence(e, ctx)
        absent = ctx["wd"] > 0 and absence["days"] >= ctx["wd"]  # весь месяц не работал: KPI не считается
        for it in self.items_for(pos, month):
            item_draft = draft or bool(it.get("draft"))
            if absent and not item_draft:
                items.append({**{k: it[k] for k in ("code", "n", "title", "weight", "period", "target_text", "description")},
                              "amount": round(bonus * it["weight"]), "pct": None, "status": "absent", "payout": 0, "components": []})
                continue
            if item_draft:
                r = (getattr(self, "calc_" + it["code"])(e, ctx, it.get("params", {}))
                     if it["code"] in ("logistics_discipline", "logistics_request_speed") else {"components": []})
            else:
                fn = getattr(self, "calc_" + it["code"])
                r = fn(e, ctx, it.get("params", {}))
            if item_draft and it.get("draft_notes"):
                r["draft_notes"] = it["draft_notes"]
            comps = r["components"]
            scored = [c for c in comps if not c["informative"]]
            pcts = [c["pct"] for c in scored if c["pct"] is not None]
            missing = [c for c in scored if c["pct"] is None]
            equal_mean = r.get("aggregation") == "equal_mean"
            pay_known_components = equal_mean and r.get("pay_known_components", False)
            pct = (sum(min(1, max(0, v)) for v in pcts) / len(scored)
                   if equal_mean and pcts and (not missing or pay_known_components) else min(pcts) if pcts else None)
            if equal_mean and pct is not None:
                # Tenths of a percent first, then whole percent; suppress float noise at ties.
                pct = float(Decimal(str(round(pct, 12))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
                            .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
            amount = round(bonus * it["weight"])
            awaiting_manual = any(c["source"] in (SRC_MAN, SRC_INPUT, SRC_HAND) for c in missing)
            proportional = payout_cfg.get("mode") == "proportional"
            close_pct = 0.8
            if pct is None:
                status = "awaiting" if awaiting_manual else "nodata"
                payout = amount if not proportional and payout_cfg.get("pay_when_no_data") else 0
            else:
                met = pct >= 1 - EPS
                if proportional:
                    payout = amount * payout_fraction(pct) if not missing or pay_known_components else 0
                else:
                    payout = amount if met else 0
                status = "met" if met else ("close" if pct >= close_pct - EPS else "fail")
                if proportional and 0 < pct < 1 - EPS:
                    status = "partial"
                if missing and not pay_known_components:
                    status = "awaiting" if awaiting_manual else "nodata" if proportional else status
                if not proportional and r.get("payout_share") is not None and not missing:  # legacy binary scale
                    share = r["payout_share"]
                    pct, payout = share, amount * share
                    status = "met" if share >= 1 - EPS else ("partial" if share > EPS else "fail")
            if ctx["in_progress"] and status in ("fail", "close", "nodata"):
                status = "progress_" + status
            if item_draft:
                status, pct, payout = "draft", None, 0
            if r.get("payout_pending"):
                payout, status = 0, "awaiting"
            if r.get("hr_state"):
                if r["hr_state"] in ("hr_observing","awaiting") and pct is not None:
                    r["estimated_payout"] = round(payout)
                payout, status = 0, r["hr_state"]
            if r.get("penalty_zero"):
                payout, pct, status = 0, 0, "penalty_zero"
            if r.get("zero_all"):
                zero_all.append(r["zero_all"])
            warnings += r.get("warnings", [])
            items.append({**{k: it[k] for k in ("code", "n", "title", "weight", "period", "target_text", "description")},
                          "amount": amount, "pct": min(pct, 1.0) if pct is not None else None, "status": status, "payout": round(payout),
                          **{k: v for k, v in r.items() if k not in ("zero_all", "warnings")}})
        total = sum(i["payout"] for i in items)
        if zero_all:
            total = 0
        return {
            "login": login, "name": e["name"], "url": employee_url(self.config,login), "position": e["position"], "position_title": pos["title"],
            "department": pos["department"], "salary": 0 if before_launch else (pos["salary"] or 0), "kpi_bonus": bonus, "month": month,
            "draft": draft, "setup_issues": issues,
            **({"hr_summary":ctx["hr"]["summary"]} if ctx.get("hr") else {}),
            **({"outside_fund":True} if not draft and month < (pos.get("fund_from") or "") else {}),
            "working_days": ctx["wd"], "working_days_elapsed": ctx["wd_elapsed"], "in_progress": ctx["in_progress"],
            "payout_mode": payout_cfg.get("mode", "binary"),
            "items": items, "zero_all": zero_all, "warnings": warnings, "payout": total, "payout_before_zero": sum(i["payout"] for i in items),
            "share": total / bonus if bonus else 0,
            "met_count": len([i for i in items if i["status"] == "met"]), "item_count": len(items),
            "absent": absent, "absence": absence if absence["days"] or absence["truancy_days"] or absence.get("informational") else None,
        }

    @staticmethod
    def _summary(r):
        return {"month": r["month"], "payout": r["payout"], "share": r["share"],
                "items": [{"n": i["n"], "pct": i["pct"], "status": i["status"], "payout": i["payout"]} for i in r["items"]]}

    def summary(self, login, month):
        return self._summary(self.compute(login, month))

    def trend(self, login, month, n=6):
        return [self.summary(login, month_add(month, -k)) for k in range(n - 1, -1, -1)]

    def year_trend(self, login, year, selected=None):
        current = today().strftime("%Y-%m")
        rows = []
        for number in range(1, 13):
            month = f"{year}-{number:02d}"
            row = {"month": month, "payout": None, "share": None, "future": True}
            if month <= current:
                row = self._summary(selected) if selected and selected["month"] == month else self.summary(login, month)
            rows.append(row)
        return rows

    def overview(self, month):
        groups = {}
        alerts = []
        for e in self.employees():
            r = self.compute(e["login"], month)
            previous = self.trend(e["login"], month_add(month, -1), n=5)
            row = {key: r[key] for key in ("login", "name", "draft", "absent", "zero_all", "payout", "share",
                                          "kpi_bonus", "met_count", "item_count")}
            if r.get("outside_fund"):
                row["outside_fund"] = True
            row["trend"] = [{"month": t["month"], "share": t["share"], "payout": t["payout"]} for t in (*previous, r)]
            row["items"] = [{key: i[key] for key in ("code", "n", "title", "amount", "pct", "status", "payout")}
                            for i in r["items"]]
            groups.setdefault(e["position"], []).append(row)
            if r.get("outside_fund"):
                continue
            for z in r["zero_all"]:
                alerts.append({"login": e["login"], "name": e["name"], "level": "critical", "text": z})
            for w in r["warnings"]:
                alerts.append({"login": e["login"], "name": e["name"], "level": "warning", "text": w})
            for i in r["items"]:
                if i["status"] == "awaiting":
                    reason = {"hr_vacancy_time":i.get("hr_note") or "проверьте данные приёма",
                              "hr_automation":"проверьте задачи автоматизации"}.get(
                                  i["code"], "нет оценки руководителя за месяц")
                    alerts.append({"login": e["login"], "name": e["name"], "level": "info",
                                   "text": f"KPI {i['n']} «{i['title']}»: {reason}"})
        out = []
        for key, pos in self.rules["positions"].items():
            if key in groups:
                out.append({"position": key, "title": pos["title"], "department": pos["department"],
                            "columns": [{"n": i["n"], "title": i["title"], "weight": i["weight"]}
                                        for i in self.items_for(pos, month)],
                            "employees": groups[key]})
        all_emps = [x for g in out for x in g["employees"]
                    if not x["absent"] and not x["draft"] and not x.get("outside_fund")]
        return {
            "month": month,
            "groups": out,
            "alerts": alerts,
            "totals": {
                "fund": sum(x["kpi_bonus"] for x in all_emps),
                "payout": sum(x["payout"] for x in all_emps),
                "items": sum(x["item_count"] for x in all_emps),
                "items_met": sum(x["met_count"] for x in all_emps),
                "full": len([x for x in all_emps if x["share"] >= 1 - EPS]),
                "employees": len(all_emps),
            },
        }

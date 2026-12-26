"""Bind native KPI scoring to the existing SQLite fact readers and card decorators.

Install once on the compatibility worker's App instance. No global class or
module is patched. Only compact reports are shared across API requests. Full
cards stay in App.cached_report, which returns an independent copy per viewer.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
import time

from app import engine as legacy, manual
from app.common import db_lock, month_add
from app.crm_links import employee_url

_RULE_KEYS = ("enabled", "from", "until", "weight", "weights")
_POSITION_KEYS = ("title", "department", "salary", "kpi_bonus", "draft", "active_from", "fund_from", "setup_issues")
_SCORE_KEYS = ("aggregation", "pay_known_components", "payout_share", "payout_pending",
               "hr_state", "penalty_zero", "zero_all", "warnings")
_COMPONENT_KEYS = ("fact", "target", "op", "source", "informative")
_ITEM_KEYS = ("code", "title", "weight", "n", "draft")
_CARD_KEYS = ("period", "target_text", "description")


def _pick(mapping, keys):
    return {key: mapping[key] for key in keys if key in mapping}


class _Library:
    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        self.lib = ctypes.CDLL(str(self.path))
        self.invoke = self.lib.ttk_kpi_json
        self.invoke.argtypes = (ctypes.c_char_p, ctypes.c_size_t)
        self.invoke.restype = ctypes.c_void_p
        self.release = self.lib.ttk_kpi_release
        self.release.argtypes = (ctypes.c_void_p,)
        self.release.restype = None
        available = getattr(self.lib, "ttk_kpi_sources", None)
        if available:
            available.argtypes = ()
            available.restype = ctypes.c_char_p
            self.sources = frozenset(available().decode("ascii").split())
        else:
            # Old builds only support scoring the existing components.
            self.sources = frozenset()

    def __call__(self, op, **payload):
        payload["op"] = op
        buf = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        out = self.invoke(buf, len(buf))
        if not out:
            raise RuntimeError(f"Native KPI operation failed ({op})")
        try:
            return json.loads(ctypes.string_at(out))
        finally:
            self.release(out)


class NativeEngine(legacy.Engine):
    def __init__(self, engine, library):
        super().__init__(engine.con, engine.rules, engine.config)
        self._native = library
        self._version = None
        self._depth = 0
        self._months = OrderedDict()
        self._active = {}
        self._datasets = None
        self._calendars = {}
        self._source_rows = {}

    @contextmanager
    def _snapshot(self):
        # App and its sync processes already coordinate on this reentrant lock.
        # Check once at the outermost call, never once per employee or KPI.
        with db_lock():
            if not self._depth:
                # ROLLBACK TO a savepoint changes neither total_changes nor
                # data_version. Reuse uncommitted values only within this call.
                version = object() if self.con.in_transaction else (
                    int(time.monotonic() // 30), legacy.today(), self.con.total_changes,
                    self.con.execute("PRAGMA data_version").fetchone()[0],
                    hash(repr(self.rules)), hash(repr(self.config)),
                )
                if version != self._version:
                    # The compatibility engine keeps references to these settings.
                    # They may have been replaced, not just edited in place.
                    self.holidays = self.config.get("holidays", [])
                    self.workdays = self.config.get("workdays", [])
                    self.min_call = self.config.get("bitrix24", {}).get("min_call_seconds", 120)
                    self._months.clear()
                    self._active.clear()
                    self._datasets = None
                    self._calendars.clear()
                    self._source_rows.clear()
                    self._version = version
            self._depth += 1
            try:
                yield self._version
            finally:
                self._depth -= 1

    def items_for(self, pos, month):
        # During a report the rule dictionaries are stable. Calls outside a
        # report also support ad-hoc rule dictionaries used by audits.
        key = id(pos), month
        selected = self._active.get(key) if self._depth else None
        if selected is None:
            selected = self._native("rules", month=month, items=[_pick(i, _RULE_KEYS) for i in pos["items"]])
            if self._depth:
                self._active[key] = selected
        return [{**pos["items"][s["index"]], "n": s["n"], "weight": s["weight"]} for s in selected]

    @staticmethod
    def _project(item, result):
        facts = _pick(item, _ITEM_KEYS)
        if "data" in result:
            facts["params"] = {k: v for k, v in item["params"].items() if not k.startswith("_")}
            facts["data"] = result["data"]
            return facts
        facts.update(_pick(result, _SCORE_KEYS))
        if item["code"] == "hr_vacancy_time" and result.get("hr_note"):
            facts["hr_note"] = result["hr_note"]
        keys = _COMPONENT_KEYS + (("pct",) if item["code"] == "logistics_request_speed" else ())
        facts["components"] = [_pick(c, keys) for c in result["components"]]
        return facts

    def _review(self, login, month, code, kind):
        return {
            "decisions": manual.kpi_decisions(self.con, login, month, code, kind),
            "excluded": list(manual.kpi_exclusions(self.con, login, month, code, kind)),
        }

    def _rows(self, sql, *params):
        return [tuple(row) for row in self.con.execute(sql, params)]

    def _shared_rows(self, sql, *params):
        """Only for read-only projections reused by several months."""
        key = (sql, params)
        if key not in self._source_rows:
            self._source_rows[key] = self._rows(sql, *params)
        return self._source_rows[key]

    def _calendar(self, employee, month, detail):
        if "calendar" not in self._native.sources:
            ctx = self._ctx(month)
            return ctx, self._absence(employee, ctx)
        # Pass dates only. Explanations and leave reasons stay on the card.
        periods = tuple((a["from"], a.get("to")) for a in employee.get("absences") or ()
                        if not a.get("informational") and a.get("kind") != "truancy"
                        and a["from"][:7] <= month and (not a.get("to") or a["to"][:7] >= month))
        key = month, periods
        if key not in self._calendars:
            data = self._native("calendar", month=month, today=legacy.today().isoformat(),
                                holidays=self.holidays, workdays=self.workdays, absences=periods)
            for name in ("first", "last", "asof"):
                data[name] = dt.date.fromisoformat(data[name])
            self._calendars[key] = data
        ctx = self._calendars[key].copy()
        days = ctx.pop("days")
        return ctx, self._absence(employee, ctx) if detail else {"days": days}

    def _coverage(self, ctx, *names):
        if self._datasets is None:
            self._datasets = {name: (first, last) for name, first, last in self._rows(
                "SELECT dataset,date_from,date_to FROM dataset_state")}
        return {
            "first": ctx["first"].isoformat(), "asof": ctx["asof"].isoformat(),
            "coverage": {name: self._datasets[name] for name in names if name in self._datasets},
        }

    def _order_data(self, login, ctx, item):
        month, code = ctx["month"], item["code"]
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        role = "supply" if code == "supply_funnel" else "sales"
        # A plan and conversion share the same source orders. Their decisions
        # and exclusions have separate keys and must never be reused.
        source = ctx.setdefault("orders_by_role", {})
        if role not in source:
            source[role] = self._rows(
                "SELECT id,order_key,status,amount FROM conversion_orders "
                "WHERE emp=? AND role=? AND dt>=? AND dt<=? ORDER BY dt,doc,id", login, role, first, last)
        result = {"orders": source[role], "order_review": self._review(login, month, code, "order")}
        if code == "gross_profit":
            result.update(self._coverage(ctx, "conversion_orders"))
            plan = self.con.execute("SELECT value FROM plans WHERE emp=? AND month=? AND metric='revenue'",
                                    (login, month)).fetchone()
            team = self.rules.get("sales_team_plan")
            if plan is not None:
                result["plan"] = plan[0]
            elif item["params"].get("team_plan") and team:
                result["team"] = {"total": team["monthly_total"],
                                  "count": sum(p.get("position") in team["positions"] for p in self.employees())}
            return result
        documents = (("supply_request", "supply_funnel"),) if role == "supply" else (("kp", "kp"), ("tender", "tenders_1c"))
        result.update(self._coverage(ctx, "conversion_orders", *(table for _, table in documents)))
        result.update(documents={}, reviews={})
        for kind, table in documents:
            ids = [row[0] for row in self.con.execute(
                f"SELECT id FROM {table} WHERE emp=? AND dt>=? AND dt<=?", (login, first, last))]
            result["documents"][kind] = ids
            if ids:
                result["reviews"][kind] = self._review(login, month, code, kind)
        if "growth_vs_last_year" in item["params"]:
            baseline = self.con.execute(
                "SELECT value FROM baselines WHERE emp=? AND metric='conversion_last_year'", (login,)).fetchone()
            result["baseline"] = baseline[0] if baseline is not None else None
        return result

    def _finance_data(self, login, ctx, item):
        month, code = ctx["month"], item["code"]
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        data = self._coverage(ctx, "penalties")
        data.update(last=last, holidays=self.holidays, workdays=self.workdays)
        if code == "tender_receivables" or item["params"].get("penalties_zero"):
            data["fines"] = [row[0] for row in self.con.execute(
                "SELECT '1c:' || id FROM penalties WHERE emp=? AND dt>=? AND dt<=? "
                "UNION ALL SELECT 'manual:' || id FROM manual_penalties WHERE emp=? AND dt>=? AND dt<=?",
                (login, first, last, login, first, last))]
            data["fine_review"] = self._review(login, month, code, "penalty")
            data["checked"] = bool(self.con.execute(
                "SELECT 1 FROM penalty_checks WHERE emp=? AND month=?", (login, month)).fetchone())
        if code == "tender_receivables":
            data.update(
                guarantees=self._shared_rows(
                    "SELECT id,kind,acts_date,unblock_date,return_date FROM guarantees WHERE emp=?", login),
                returns=self._review(login, month, code, "contract_return"),
                applications=self._review(login, month, code, "application_return"),
                any_penalty=bool(self._shared_rows("SELECT 1 FROM penalties LIMIT 1")))
            return data
        data["onec"] = (code == "receivables_overdue"
                        and bool(self._shared_rows("SELECT 1 FROM receivables LIMIT 1")))
        if data["onec"]:
            data["rows"] = self._shared_rows(
                "SELECT id,ship_date,due_date,paid_date,amount,order_date,planned_amount,history "
                "FROM receivables WHERE emp=?", login)
            overrides = {}
            for ref, field, value in self._shared_rows(
                    "SELECT m.ref,m.field,m.value FROM manual_fields m JOIN receivables r ON r.id=m.ref "
                    "WHERE m.tbl='receivables' AND m.field IN ('due_date','paid_date') AND r.emp=?", login):
                overrides.setdefault(ref, {})[field] = value
            data["overrides"] = overrides
        else:
            data["rows"] = self._shared_rows(
                "SELECT id,dt,due_date,paid_date,revenue FROM sales WHERE emp=? AND due_date IS NOT NULL", login)
        data["review"] = self._review(login, month, code, "receivable" if data["onec"] else "sale_due")
        if code == "receivables_pm":
            data["payments"] = self._review(login, month, code, "payment_on_time")
        return data

    def _discipline_data(self, employee, ctx, item):
        login = employee["login"]
        month, code, params = ctx["month"], item["code"], item["params"]
        if code == "logistics_cargo_safety" or (code == "exec_discipline" and params.get("assessment_period") != "month"):
            criteria = ("cargo_safety",) if code == "logistics_cargo_safety" else params.get("criteria", ("docs", "tasks"))
            weeks = ctx["weeks"]
            values = self._rows(
                f"SELECT criterion,week,score FROM manual_scores WHERE emp=? AND week IN ({','.join('?' * len(weeks))}) "
                "AND score IS NOT NULL ORDER BY week", login, *weeks)
            return {"scores": values,
                    "reviews": {c: self._review(login, month, code, c + "_week") for c in criteria}}

        logistics = code == "logistics_documents"
        table = "forwarder_contracts" if logistics else "supply_contracts"
        data = self._coverage(ctx, table)
        if logistics or params.get("docs_source") == "contract_files":
            data["documents"] = self._rows(
                f"SELECT id,has_contract FROM {table} WHERE emp=? AND dt BETWEEN ? AND ?",
                login, data["first"], ctx["last"].isoformat())
            data["doc_review"] = self._review(login, month, code, "forwarder_order" if logistics else "supply_contracts")
        else:
            row = self.con.execute(
                "SELECT score FROM monthly_scores WHERE emp=? AND month=? AND criterion='docs'", (login, month)).fetchone()
            data.update(score=row[0] if row else None, doc_review=self._review(login, month, code, "docs_score"))
        uid = employee.get("b24_user_id")
        if not logistics and uid:
            span = self._datasets.get("task_efficiency:" + str(uid))
            if span and span[0] <= data["first"] <= span[1]:
                data.update(uid=int(uid), task_coverage=span, now=dt.datetime.now().isoformat(timespec="seconds"),
                            task_review=self._review(login, month, code, "tasks"),
                            tasks=self._shared_rows(
                                "SELECT id,responsible_id,creator_id,created,deadline,closed,status,accomplices,history "
                                "FROM task_efficiency_tasks WHERE responsible_id=? OR accomplices LIKE ?",
                                int(uid), f"%{int(uid)}%"))
        return data

    def _supply_data(self, login, ctx, code):
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        if code == "on_time_delivery":
            # The order's planned delivery, not the supplier order date, sets
            # the period. A customer's linked orders may span several months.
            rows = self._shared_rows(
                "SELECT id,customer_order_key,customer_order,customer_order_date,planned_date,"
                "customer_actual_date,complete,defect,defect_fixed_date "
                "FROM supplier_orders WHERE emp=? ORDER BY dt,doc,id", login)
            overrides = {ref.removeprefix("delivery:"): value for ref, value in self._shared_rows(
                "SELECT ref,value FROM manual_fields WHERE tbl='supplier_orders' "
                "AND field='customer_actual_date' AND ref LIKE 'delivery:%'")}
            return {"first": first, "last": last, "today": legacy.today().isoformat(),
                    "asof": ctx["asof"].isoformat(), "rows": rows, "overrides": overrides,
                    "review": self._review(login, ctx["month"], code, "customer_order")}
        if code == "deferred_payment":
            rows = self._rows(
                "SELECT id,doc,amount_novat,deferred_share,deferral_days,lot,customer_order,supplier "
                "FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=?", login, first, last)
            kind = "supplier_order"
        else:
            rows = [(ref, (lot or "").strip().casefold(), *values)
                    for ref, lot, *values in self.con.execute(
                        "SELECT id,lot,amount_novat,kp_count,single_source,emergency,justified "
                        "FROM supplier_orders WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,doc",
                        (login, first, last))]
            kind = "purchase"
        return {"rows": rows, "review": self._review(login, ctx["month"], code, kind)}

    def _logistics_data(self, login, ctx, code):
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        if code == "logistics_request_speed":
            from app.operations import TZ
            data = self._coverage(ctx, "transport_requests")
            data.update(
                rows=self._rows(
                    "SELECT id,status,history FROM transport_requests WHERE emp=? AND dt>=? AND dt<=? "
                    "AND NOT COALESCE(deleted,0)", login, first, last),
                review=self._review(login, ctx["month"], code, "transport_request"),
                now=dt.datetime.now(TZ).replace(tzinfo=None).isoformat())
            return data
        data = self._coverage(ctx, "logistics_deliveries")
        if "logistics_links" not in ctx:
            ctx["logistics_links"] = self._rows(
                "SELECT order_key,order_status,planned_date,actual_date,expected_delivery_novat,"
                "actual_delivery_novat,actual_delivery_vat,shipment_pct "
                "FROM logistics_deliveries WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,source_doc,id",
                login, first, last)
        data["rows"] = ctx["logistics_links"]
        data["review"] = self._review(login, ctx["month"], code, "customer_order")
        if code == "logistics_budget":
            data["inclusions"] = manual.logistics_budget_inclusions(self.con, login, ctx["month"])
        return data

    def _activity_data(self, login, ctx, item):
        code = item["code"]
        params = item["params"]
        month = ctx["month"]
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        through = last + "T23:59:59"
        secretary_from = self.rules.get("secretary_by_call_analysis_from")
        # Column order is the wire format of kpi/activity.rs. The analysis
        # itself, notes, subjects and recordings never enter these rows.
        marks, joins = "NULL,NULL", ""
        if secretary_from and month >= secretary_from:
            marks = "CASE WHEN c.result IS NOT NULL THEN c.secretary END,m.secretary"
            joins = "LEFT JOIN call_analysis c ON c.id=a.id LEFT JOIN call_marks m ON m.id=a.id "
        calls = self._rows(
            "SELECT a.id,a.dt,a.direction,a.duration,a.is_lpr,a.secretary,a.next_step,a.contact,"
            "a.next_step_deadline,a.call_started_at,a.company_id,a.crm_activity_id," + marks +
            " FROM activities a " + joins +
            "WHERE a.emp=? AND a.kind='call' AND a.dt>=? AND a.dt<=? ORDER BY a.dt,a.id",
            login, first, through)
        meetings = self._rows(
            "SELECT id,dt,status,has_protocol,has_summary,closed_dt FROM activities "
            "WHERE emp=? AND kind='meeting' AND dt>=? AND dt<=?", login, first, through)
        tender = code == "base_development"
        field = "out_of_tender" if tender else "confirmed"
        kp = self._rows("SELECT id,dt,client," + field +
                        " FROM kp WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id", login, first, last)
        letters = self._rows("SELECT id,dt,deal FROM kp_letters WHERE emp=? AND dt>=? AND dt<=? ORDER BY dt,id",
                             login, first, through)
        since = self.rules.get("kp_with_letters_from")
        union = bool(since and month >= since)
        journal = bool(self.config.get("letters_sheet", {}).get("url"))
        raw = {
            "calls": calls, "meetings": meetings, "kp": kp, "letters": letters,
            "call_review": self._review(login, month, code, "calls"),
            "meeting_review": self._review(login, month, code, "meetings"),
            "kp_review": self._review(login, month, code, "kp"),
            "union": union, "journal": journal, "days": self.rules.get("kp_letter_match_days", 7),
            "minimum": self.call_minimum(params), "secretary_from": secretary_from,
            "now": dt.datetime.now().isoformat(),
        }
        if tender and not union and not journal:
            raw["known_outside"] = bool(self.con.execute(
                "SELECT 1 FROM kp WHERE out_of_tender IS NOT NULL LIMIT 1").fetchone())
        if calls and params.get("require_next_step", True) and self.call_followups_ready(login):
            parse = legacy.tender_followups.activity_datetime
            starts = [parse(row[9] or row[1]) for row in calls]
            lower = min(starts).isoformat()
            upper = (max(starts) + dt.timedelta(days=1)).isoformat()
            raw["coverage"] = tuple(self.con.execute(
                "SELECT date_from,date_to FROM dataset_state WHERE dataset='crm_followups'").fetchone())
            raw["followups"] = self._rows(
                "SELECT id,created,deadline,completed,moves,override_moves,override_baseline,companies "
                "FROM crm_followups WHERE present=1 AND created>=? AND created<=?", lower, upper)
        return raw

    def _compact(self, employee, ctx, item):
        """Only fetch the source columns consumed by the native reducer."""
        code = item["code"]
        if code not in self._native.sources:
            return None
        login, month = employee["login"], ctx["month"]
        first, last = ctx["first"].isoformat(), ctx["last"].isoformat()
        params = item.get("params", {})
        if (code in ("conversion_sales", "conversion_tender", "conversion_kp_tenders", "supply_funnel")
                or code == "gross_profit" and params.get("metric") == "revenue"):
            return self._order_data(login, ctx, item)
        if code in ("receivables_pm", "receivables_overdue", "tender_receivables"):
            return self._finance_data(login, ctx, item)
        if code in ("exec_discipline", "logistics_documents", "logistics_cargo_safety"):
            return self._discipline_data(employee, ctx, item)
        if code in ("on_time_delivery", "deferred_payment", "competitive_purchases"):
            return self._supply_data(login, ctx, code)
        if code in ("logistics_delivery", "logistics_budget", "logistics_request_speed"):
            return self._logistics_data(login, ctx, code)
        if code == "base_development" and {k for k in params if not k.startswith("_")} == {"active_clients"}:
            previous = month_add(month, -1)
            if not ctx["in_progress"] and self.con.execute(
                    "SELECT 1 FROM clients_monthly WHERE month=? LIMIT 1", (month,)).fetchone():
                rows = self._rows("SELECT id,need,strategy FROM clients_monthly WHERE emp=? AND month=?", login, month)
            else:
                rows = self._rows("SELECT id,need,strategy FROM clients WHERE emp=?", login)
            ids = [row[0] for row in self.con.execute(
                "SELECT id FROM clients_monthly WHERE emp=? AND month=? AND need=1 AND strategy=1",
                (login, previous))]
            return {"candidates": rows, "previous": ids, "review": self._review(login, month, code, "clients"),
                    "prior": self._review(login, previous, code, "clients")}
        if ((code == "operational_activity" and "result_calls_per_day" in params)
                or (code == "base_development" and not params.get("calls_plain")
                    and {"result_calls_per_day", "meetings_min", "kp_out_of_tender"} <= params.keys()
                    and "touches" not in params and "active_clients" not in params)):
            return self._activity_data(login, ctx, item)
        if code == "qualified_leads":
            # An open lead can only contribute if a manager already approved
            # it in the period. Keep such approvals even after qualification.
            through = last + "T23:59:59"
            rows = self._rows(
                "SELECT id,qualified_date,need,budget,lpr,solvency,next_step FROM leads "
                "WHERE emp=? AND (qualified_date BETWEEN ? AND ? OR first_contact BETWEEN ? AND ? "
                "OR id IN (SELECT ref FROM lead_approvals WHERE emp=? AND month=?))",
                login, first, through, first, through, login, month)
            return {"candidates": rows, "review": self._review(login, month, code, "leads")}
        if code == "tender_operations":
            rows = self._rows("SELECT id,status FROM tenders_1c WHERE emp=? AND dt>=? AND dt<=?", login, first, last)
            return {"candidates": rows, "review": self._review(login, month, code, "tenders")}
        return None

    def _facts(self, employee, ctx, item, draft, absent, detail):
        code = item["code"]
        if draft and code not in ("logistics_discipline", "logistics_request_speed"):
            result = {"components": []}
        elif absent and not draft:
            result = {"components": []}
        elif not detail and not draft and (source := self._compact(employee, ctx, item)) is not None:
            result = {"data": source}
        else:
            result = getattr(self, "calc_" + code)(employee, ctx, item.get("params", {}))
        if draft and item.get("draft_notes"):
            result["draft_notes"] = item["draft_notes"]
        return result

    def _month(self, login, month, *, detail=False):
        key = login, month
        if not detail and key in self._months:
            self._months.move_to_end(key)
            return self._months[key]

        employee = self.employee(login)
        pos = self.rules["positions"][employee["position"]]
        ctx, absence = self._calendar(employee, month, detail)
        absent = ctx["wd"] > 0 and absence["days"] >= ctx["wd"]
        draft = month < (pos.get("active_from") or "") or bool(pos.get("draft"))
        items = self.items_for(pos, month)
        raw, facts = [], []
        for item in items:
            value = self._facts(employee, ctx, item, draft or bool(item.get("draft")), absent, detail)
            facts.append(self._project(item, value))
            if detail:
                raw.append(value)
        report = self._native(
            "compute", employee=_pick(employee, ("login", "name", "position")),
            month=month, wd=ctx["wd"], wd_elapsed=ctx["wd_elapsed"], in_progress=ctx["in_progress"],
            days=absence["days"], position=_pick(pos, _POSITION_KEYS), items=facts,
            payout=_pick(self.rules.get("payout", {}), ("mode", "pay_when_no_data")),
        )
        for scored, value in zip(report["items"], facts, strict=True):
            if scored["code"] == "hr_vacancy_time" and value.get("hr_note"):
                scored.setdefault("hr_note", value["hr_note"])  # Older libraries omit the note.
        self._months[key] = report
        self._months.move_to_end(key)
        if len(self._months) > 1024:
            self._months.popitem(last=False)
        if not detail:
            return report

        # Do not let deletions, review decorations, or viewer-specific masking
        # applied by App.build_employee and the HTTP handler mutate the cache.
        card = {**report, "url": employee_url(self.config, login), "items": [],
                "absence": absence if absence["days"] or absence["truancy_days"] or absence.get("informational") else None}
        for field in ("setup_issues", "warnings", "zero_all"):
            card[field] = report[field].copy()
        if ctx.get("hr"):
            card["hr_summary"] = ctx["hr"]["summary"]
        for item, scored, value in zip(items, report["items"], raw, strict=True):
            card["items"].append({**scored, **_pick(item, _CARD_KEYS),
                                  **{k: v for k, v in value.items() if k not in ("zero_all", "warnings")}})
        return card

    def compute(self, login, month):
        with self._snapshot():
            return self._month(login, month, detail=True)

    def summary(self, login, month):
        return self.trend(login, month, n=1)[0]

    def trend(self, login, month, n=6):
        with self._snapshot():
            rows = [self._month(login, month_add(month, -i)) for i in range(n - 1, -1, -1)]
            return self._native("trend", rows=rows)

    def year_trend(self, login, year, selected=None):
        with self._snapshot():
            current = legacy.today().strftime("%Y-%m")
            rows = []
            for n in range(1, 13):
                month = f"{year}-{n:02d}"
                if month <= current:
                    # An existing card can include non-serializable detail
                    # values. Only its scalar summary belongs on the chart.
                    if selected and selected["month"] == month:
                        rows.append(self._summary(selected))
                    else:
                        rows.append(self._month(login, month))
            return self._native("year_trend", year=str(year), current=current, rows=rows)

    def overview(self, month):
        with self._snapshot():
            employees = []
            for person in self.employees():
                login = person["login"]
                current = self._month(login, month)
                history = [_pick(self._month(login, month_add(month, -n)), ("month", "payout", "share"))
                           for n in range(5, 0, -1)]
                employees.append({"row": current, "previous": history})
            positions = [
                {"position": key, "title": pos["title"], "department": pos["department"],
                 "columns": [_pick(item, ("n", "title", "weight")) for item in self.items_for(pos, month)]}
                for key, pos in self.rules["positions"].items()
            ]
            return self._native("overview", month=month, employees=employees, positions=positions)


def install(app, dll_path):
    """Attach the Rust library to one fully initialized compatibility App."""
    with db_lock():
        if isinstance(app.engine, NativeEngine):
            if app.engine._native.path != Path(dll_path).resolve(strict=True):
                raise ValueError("A different KPI library is already installed on this App")
            return app.engine
        native = NativeEngine(app.engine, _Library(dll_path))
        cached_report = app.cached_report

        def versioned_report(key, calculate):
            # Also invalidate App's own cache for in-memory settings edits and
            # rollbacks that do not increase SQLite's total_changes counter.
            with native._snapshot() as version:
                return cached_report((version, key), calculate)

        app.engine = native
        app.cached_report = versioned_report
        return native

"""Веб-сервер дашборда: авторизация, API, статика."""
import datetime as dt
import copy
import gzip
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import secrets
import socket
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
import threading
import time
import traceback
from dataclasses import dataclass
from functools import cached_property, lru_cache
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from .crm_links import employee_url, portal_origin
from . import call_feedback, call_recheck, operations, operations_views, marketing, hr_trial, hr_kpi
from . import tender_followups, daily_calls, kpi_deleted, presence
from . import mail_credentials, workmail
from . import supplier_directory
from . import supplier_export, gpt_voice, help_requests
from . import section_access, department_reports, sellbird_panel, sellbird_profiles, personnel, hh_dashboard

from . import money, onec_money, onec_suppliers, sales_panel, b24_calendar, call_analysis, call_records, employees, manual, metrics, sync, transcripts, workload
from .common import (ROOT, connect, current_month, db_lock, load_config, load_rules, month_add, month_bounds,
                     weeks_of_month)
from .engine import CRITERIA_TITLES, Engine
from .onec import OneC
from .funnel import DATE_FIELDS as FUNNEL_DATE_FIELDS, KINDS as FUNNEL_KINDS, deal_funnel, sales_staff

WEB = os.path.join(ROOT, "web")
PAGE_HEAD = (b'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
             b'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
             b'<link rel="icon" type="image/png" href="/assets/favicon.png"><link rel="icon" href="/assets/favicon.ico" sizes="any">'
             b'<link rel="apple-touch-icon" href="/assets/icon-180.png"></head><body>')
ASSET_TYPES = {".woff2": "font/woff2", ".png": "image/png", ".ico": "image/x-icon", ".svg": "image/svg+xml",
               ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
PLAN_METRICS = {"gross_profit", "revenue"}
BITRIX_APP_PATHS = {"/bitrix24/ttkgpt/", "/bitrix24/ttkgpt/install", "/bitrix24/ttkgpt/activate"}
# защита от подбора пароля: не больше LOGIN_MAX_FAILS неудачных попыток за LOGIN_WINDOW секунд
LOGIN_MAX_FAILS = 10
LOGIN_WINDOW = 15 * 60
BODY_LIMITS = {
    **{hh_dashboard.PREFIX + k: (8192, "Слишком длинный запрос hh.ru.")
       for k in ("configure", "begin", "disconnect", "preview", "save", "forget",
                 "hourly-enable", "hourly-disable", "hourly-now")},
    "/api/personnel": (personnel.MAX_BODY, "Размер набора статистики превышает 8 МБ."),
    "/api/staff/workmail": (4096, "Неверный размер запроса подключения почты."),
    "/api/help": (14_000_000, "Общий размер скриншотов — до 10 МБ."),
    "/api/gpt-voice": (14_000_000, "Размер аудиозаписи превышает 10 МБ"),
    "/api/gpt-upload": (14_000_000, "Размер запроса загрузки превышает лимит 10 МБ для изображения"),
}


class BadRequest(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


@dataclass
class JsonResponse:
    data: object
    code: int = 200
    cookie: str | None = None


@dataclass
class FileResponse:
    body: bytes
    filename: str
    content_type: str


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode(), 200_000).hex()
    return h, salt


def set_password(con, login, password):
    h, salt = hash_password(password)
    with db_lock():
        con.execute("INSERT OR REPLACE INTO users (login, pwd_hash, salt) VALUES (?,?,?)", (login, h, salt))
        con.execute("DELETE FROM sessions WHERE login=?", (login,))
        con.commit()


class App:
    def __init__(self, *, config=None, con=None):
        self.config = config if config is not None else load_config()
        self.rules = load_rules()
        self.con = con if con is not None else connect()
        employees.apply(self.con, self.config, self.rules)  # сотрудники — из базы (раздел «Сотрудники»)
        self.engine = Engine(self.con, self.rules, self.config)
        # та же блокировка, под которой синхронизация пишет в базу: расчёт не увидит недописанные таблицы
        self.lock = db_lock()
        self.operations_lock = threading.Lock()
        # Off until explicitly enabled. Demo passwords must never unlock a live connector.
        self.hh = None
        if (self.config.get("mode","demo") != "demo" and isinstance(self.config.get("hh"),dict)
                and self.config["hh"].get("enabled") is True):
            self.hh = hh_dashboard.PersonnelHH()
        self.login_fails = {}  # (ip, login) -> [время неудачных попыток]
        self.money_busy = threading.Lock()  # идёт загрузка остатков и планов платежей из 1С («Деньги»)
        self.suppliers_busy = threading.Lock()  # идёт загрузка закупок из 1С («Поставщики»)

    def gpt_service(self):
        from .gpt_assistant import GPTAssistant
        with self.lock:
            if not hasattr(self,"_gpt"):
                self._gpt=GPTAssistant(self.con,self.config,self.rules,bitrix_app=self.bitrix_app_service)
            return self._gpt

    def processing_jobs(self):
        from .call_jobs import JobQueue
        with self.lock:
            if not hasattr(self, "_call_jobs"):
                self._call_jobs = JobQueue(self.con, self.config)
            return self._call_jobs

    def bitrix_app_service(self):
        from .bitrix_app import BitrixApp
        with self.lock:
            if not hasattr(self, "_bitrix_app"):
                self._bitrix_app = BitrixApp(self.con, self.config, bot_factory=self.bitrix_bot_service)
            return self._bitrix_app

    def bitrix_bot_service(self):
        from .bitrix_bot import BitrixBot
        with self.lock:
            if not hasattr(self, "_bitrix_bot"):
                self._bitrix_bot = BitrixBot(self.con, self.config, self.bitrix_app_service(), self.gpt_service)
            return self._bitrix_bot

    def login_blocked(self, key):
        now = time.monotonic()
        if now >= getattr(self, "_next_login_cleanup", 0):
            self.login_fails = {k: ts for k, ts in self.login_fails.items() if ts and now - ts[-1] < LOGIN_WINDOW}
            self._next_login_cleanup = now + LOGIN_WINDOW
        fails = [t for t in self.login_fails.get(key, []) if now - t < LOGIN_WINDOW]
        self.login_fails[key] = fails
        return len(fails) >= LOGIN_MAX_FAILS

    def login_failed(self, key):
        self.login_fails.setdefault(key, []).append(time.monotonic())

    def user(self, login):
        return next((e for e in self.config["employees"] if e["login"] == login), None)

    def check_password(self, login, password):
        r = self.con.execute("SELECT * FROM users WHERE login=?", (login,)).fetchone()
        if not r or not self.user(login):
            return False
        h, _ = hash_password(password, r["salt"])
        return hmac.compare_digest(h, r["pwd_hash"])

    def session_user(self, token):
        if not token:
            return None
        r = self.con.execute("SELECT * FROM sessions WHERE token=?", (token,)).fetchone()
        if not r or r["expires"] < dt.datetime.now().isoformat():
            return None
        return self.user(r["login"])

    def refresh_money(self):
        """Загрузить остатки и планы платежей из 1С в фоне; при ошибке прежние суммы остаются, причина видна на странице."""
        if not self.money_busy.acquire(blocking=False):
            return False

        def work():
            try:
                data = onec_money.fetch(OneC(self.config["onec"], log=lambda *a: None))
                with db_lock():
                    onec_money.store(self.con, data)
                    self.con.commit()
            except Exception as e:  # noqa
                with db_lock():
                    onec_money.store_error(self.con, f"{type(e).__name__}: {e}")
                    self.con.commit()
            finally:
                self.money_busy.release()
        threading.Thread(target=work, daemon=True).start()
        return True

    def refresh_suppliers(self):
        """Загрузить закупки из 1С в фоне; при ошибке прежние данные остаются, причина видна на странице."""
        if not self.suppliers_busy.acquire(blocking=False):
            return False

        def work():
            try:
                lines, quotes = onec_suppliers.fetch_all(OneC(self.config["onec"], log=lambda *a: None))
                with db_lock():
                    onec_suppliers.store(self.con, lines)
                    onec_suppliers.store_quotes(self.con, quotes)
                    self.con.commit()
            except Exception as e:  # noqa
                with db_lock():
                    onec_suppliers.store_error(self.con, f"{type(e).__name__}: {e}")
                    self.con.commit()
            finally:
                self.suppliers_busy.release()
        threading.Thread(target=work, daemon=True).start()
        return True

    def refresh_supplier_directory(self):
        if supplier_directory.refreshing():
            return False
        onec = OneC(self.config['onec'], log=lambda *args: None)
        threading.Thread(target=supplier_directory.refresh, args=(self.con, onec), daemon=True).start()
        return True

    def sales_team(self):  # сотрудники отдела ОП для панели «Метрики → Отдел продаж»
        return {r[0]: r[1] for r in self.con.execute("SELECT login, name FROM employees WHERE department = 'ОП' ORDER BY sort")}

    @cached_property
    def presence(self):
        return presence.Presence()

    def new_session(self, login):
        token = secrets.token_urlsafe(32)
        hours = self.config.get("server", {}).get("session_hours", 12)
        exp = (dt.datetime.now() + dt.timedelta(hours=hours)).isoformat()
        with db_lock():
            self.con.execute("INSERT INTO sessions VALUES (?,?,?)", (token, login, exp))
            self.presence.touch(self.con, login, token, signed_in=True)
            self.con.execute("DELETE FROM sessions WHERE expires < ?", (dt.datetime.now().isoformat(),))
            self.con.commit()
        return token

    # ---------- данные для интерфейса
    def department_title(self, e):
        """Отдел сотрудника из раздела «Сотрудники», иначе — отдел его KPI; полное название из kpi_rules.json."""
        dep = e.get("department") or self.rules["positions"].get(e.get("position"), {}).get("department")
        return self.rules.get("departments", {}).get(dep, dep) if dep else None

    def last_sync(self, is_mgr):
        last = sync.last_sync(self.con)
        if not last:
            return last
        if is_mgr:
            return dict(last, message=sync.display_message(last["message"]))
        return {key: last[key] for key in ("id", "started", "finished", "status")}

    def bootstrap(self, me):
        is_mgr = me.get("role") == "manager"
        own_mail = self.config.get("mode") != "demo" and (is_mgr or any(
            o["login"] == me["login"] for o in mail_credentials.accounts(self.con)))
        # руководителю — все открытые сотрудники, в том числе без KPI (в меню они помечены «KPI не назначен»)
        emps = [e for e in self.config["employees"] if e.get("visible", e.get("role") != "manager")] if is_mgr else [me]
        visible_sections = list(section_access.SECTIONS) if is_mgr else section_access.visible(self.con, me.get("department"))
        # A department cannot grant access to recruiting statistics.
        visible_sections = [key for key in visible_sections if key != "personnel"]
        if personnel.allowed(me):
            visible_sections.append("personnel")
        metric_kinds = section_access.metric_kinds(me) if "metrics" in visible_sections else ()
        if not metric_kinds:
            visible_sections = [key for key in visible_sections if key != "metrics"]
        department_kpi = []
        if not is_mgr and "kpi" in visible_sections and me.get("view_dept_kpi"):
            department_kpi = [{"login": e["login"], "name": e["name"], "position": e["position"]} for e in self.config["employees"]
                              if e["login"] != me["login"] and employees.can_view_colleague_kpi(me, e)]
        allowed_positions = {e.get("position") for e in [me, *department_kpi]} if "kpi" in visible_sections else set()
        cm = current_month()
        return {
            "me": {"login": me["login"], "name": me["name"], "url": employee_url(self.config,me["login"]), "role": me.get("role", "employee")},
            **({"home_employees": [{"login": e["login"], "name": e["name"], "position": e.get("position")}
                                  for e in self.config["employees"]]} if is_mgr else {}),
            "employees": [{"login": e["login"], "name": e["name"], "position": e.get("position"),
                           "position_title": e.get("title") or self.rules["positions"].get(e.get("position"), {}).get("title"),
                           "department_title": self.department_title(e), "url": employee_url(self.config,e["login"])}
                          for e in emps],
            "positions": {k: {"title": v["title"], "department": v["department"], "salary": v["salary"],
                              "kpi_bonus": v["kpi_bonus"], "doc": v.get("doc"),
                              "draft": bool(v.get("draft")), "setup_issues": v.get("setup_issues", []),
                              "items": [{**{x: i.get(x) for x in ("n", "title", "weight", "period", "target_text", "description")},
                                         **({"code": i["code"]} if k == "hr" else {}),
                                         **({"draft_notes": i["draft_notes"]} if v.get("draft") and i.get("draft_notes") else {})}
                                        for i in Engine.items_for(v, cm)]}  # регламент текущего месяца
                          for k, v in self.rules["positions"].items() if is_mgr or k in allowed_positions},
            "months": [month_add(cm, -k) for k in range(0, 12)],
            "current_month": cm,
            "department_employees": [{"login": e["login"], "name": e["name"], "position": e.get("position")}
                                     for e in department_reports.roster(me, self.config["employees"])]
                                    if department_reports.enabled(me) and "workload" in visible_sections else [],
            "department_kpi": department_kpi,
            "metric_kinds": metric_kinds,
            "marketing_funnel": "funnel" in visible_sections and marketing.author(self.config) is not None,
            "hr_login": (hr_kpi.owner(self.config) or {}).get("login") if is_mgr else None,
            "visible_sections": visible_sections + (["mail"] if own_mail else []),
            "mode": self.config.get("mode", "demo"),
            "payout_mode": self.rules.get("payout", {}).get("mode", "binary"),
            "criteria_titles": CRITERIA_TITLES,
            "last_sync": self.last_sync(is_mgr),
            "sync_running": sync.is_running(),
            "operations_enabled": bool(self.config.get('operations',{}).get('enabled')),
        }

    def calendar(self, me, is_mgr, q):
        """Расписание ответственных из «Воронок» на день: login — ключи через запятую (логин или «id:<ID в Б24>»).
        Учитывает право сотрудника на просмотр отчётов отдела."""
        try:
            day = dt.date.fromisoformat(q.get("date") or dt.date.today().isoformat())
        except ValueError:
            raise BadRequest("Некорректная дата")
        cfg = self.config.get("bitrix24", {})
        if self.config.get("mode", "demo") == "demo" or not cfg.get("webhook") or "ВАШ-ПОРТАЛ" in cfg["webhook"]:
            return {"date": day.isoformat(), "unavailable": "Битрикс24 не подключён — календарь доступен в рабочем режиме"}
        by_login = {e["login"]: e.get("b24_user_id") for e in self.config["employees"]}
        viewers = {e["login"] for e in department_reports.roster(me, self.config["employees"])}
        allowed = {str(uid) for login, uid in by_login.items() if uid and login in viewers}
        allowed.difference_update(str(uid) for login, uid in by_login.items() if uid and login not in viewers)
        people = []
        for key in [k for k in (q.get("login") or "").split(",") if k][:6]:
            m = re.fullmatch(r"id:(\d+)", key)
            uid = int(m.group(1)) if m else by_login.get(key)
            if not uid:
                people.append({"key": key, "error": "Нет ID в Битрикс24 — укажите его в разделе «Сотрудники»"})
            elif not is_mgr and str(uid) not in allowed:
                people.append({"key": key, "error": "Нет доступа к расписанию сотрудника"})
            else:
                try:
                    people.append({"key": key, **b24_calendar.day_schedule(cfg, int(uid), day)})
                except Exception as e:  # noqa
                    traceback.print_exc()
                    people.append({"key": key, "error": f"Битрикс24 не ответил: {e}"})
        return {"date": day.isoformat(), "people": people}

    def calls(self, me, is_mgr, q, date_from, date_to):
        """Раздел «Звонки»: сотрудник видит свои звонки, с правом listen_dept — звонки своего отдела,
        администратор — всех. login — один сотрудник из доступных, без него — все доступные."""
        allowed = call_records.audible_logins(self.config, me)
        if allowed is not None and me["login"] not in allowed:
            allowed = [me["login"]] + allowed  # свои звонки видны в списке, даже если слушать их нельзя
        login = q.get("login") or None
        if login and (not self.user(login) or (allowed is not None and login not in allowed)):
            raise BadRequest("Сотрудник не найден")
        emps = [login] if login else allowed
        deal = None
        if q.get("deal"):
            if not str(q["deal"]).strip().isdigit():
                raise BadRequest("Номер сделки — число (ID сделки в Битрикс24)")
            deal = int(q["deal"])
        if deal is not None:  # по сделке — все звонки, без периода
            date_from = date_to = None
        rows = call_records.listing(self.con, self.config, emps=emps, deal=deal, date_from=date_from, date_to=date_to,
                                    with_listens=is_mgr, feedback_pending=is_mgr and q.get("feedback") == "pending")
        names = {e["login"]: e["name"] for e in self.config["employees"]}
        for r in rows:
            r["emp_name"] = names.get(r["emp"], r["emp"])
            r["can_listen"] = call_records.can_listen(self.config, me, r)
            if not r["can_listen"]:
                r["analysis"] = None
            r["can_rate"] = not is_mgr and r["emp"] == me["login"] and r["can_listen"] and bool(r["analysis"])
        audible_ids = [r["id"] for r in rows if r["can_listen"]]
        feedback = call_feedback.listing(self.con, audible_ids, author=None if is_mgr else me["login"])
        rechecks = call_recheck.listing(self.con, audible_ids, author=None if is_mgr else me["login"])
        for r in rows:
            r["feedback"] = feedback.get(r["id"], [])
            for item in r["feedback"]:
                item["author_name"] = names.get(item["author"], item["author"])
                item["rechecks"] = [review for review in rechecks.get(r["id"], []) if review["author"] == item["author"]]
        # кого можно выбрать в фильтре: администратору — сотрудников с ID в Б24 (их звонки выгружаются), руководителю отдела — свой отдел
        choices = [e for e in self.config["employees"] if (e.get("b24_user_id") if allowed is None else e["login"] in allowed)]
        return {"calls": rows, "login": login, "deal": deal, "date_from": date_from, "date_to": date_to,
                "employees": [{"login": e["login"], "name": e["name"]} for e in choices],
                "keep_from": call_records.keep_from(self.config),
                "portal": b24_calendar._portal(self.config.get("bitrix24", {})),
                "model_options": call_analysis.model_options(is_mgr),
                "feedback_criteria": [{"key": key, "label": label} for key, label in call_feedback.CRITERIA.items()],
                "download": call_records.status() if is_mgr else None}

    def employee(self, login, month):
        return self.cached_report(("employee", login, month), lambda: self.build_employee(login, month))

    def activity_review_result(self, login, month, code, kind):
        """One consistent post-save snapshot. Avoid rebuilding the team and the whole year."""
        data = self.engine.compute(login, month)
        item = next(i for i in data["items"] if i["code"] == code)
        audit = self.engine.activity_audit(login, month, code, kind, calculated=item)
        return {"ok": True, "audit": audit, "summary": self.engine._summary(data),
                "met_count": data["met_count"], "deleted_count": kpi_deleted.count(self.con, login, month),
                "item": {k:item[k] for k in ("code", "pct", "payout", "status", "components",
                                            "extra", "funnel", "followup_summary") if k in item}}

    def overview(self, month):
        return self.cached_report(("overview", month), lambda: self.engine.overview(month))

    def cached_report(self, key, calculate):
        with db_lock():
            version = (int(time.monotonic() // 30), dt.date.today(), self.con.total_changes,
                       self.con.execute("PRAGMA data_version").fetchone()[0])
            if version != getattr(self, "_report_version", None):
                self._report_cache = {}
                self._report_version = version
            if key not in self._report_cache:
                if len(self._report_cache) >= 64:
                    self._report_cache.clear()
                self._report_cache[key] = calculate()
            return copy.deepcopy(self._report_cache[key])

    def build_employee(self, login, month):
        r = self.engine.compute(login, month)
        first, last = month_bounds(month)
        entry_minimums = {rule["code"]: rule["params"]["threshold"]
                          for rule in self.engine.items_for(self.rules["positions"][r["position"]], month)
                          if rule["code"] in ("deferred_payment", "competitive_purchases")}
        for it in r["items"]:
            if it["code"] == "receivables_overdue" and self.engine.has_1c_receivables():
                pass  # сроки и оплаты пришли из 1С — ручной ввод не нужен
            elif it["code"] in manual.ENTRY:
                it["entry"] = manual.entry(self.con, it["code"], login, first, last,
                                           minimum_amount_novat=entry_minimums.get(it["code"]))
            if it["code"] == "tender_receivables" or it.get("uses_penalties"):
                it["penalties"] = manual.penalties_block(self.con, login, month)
                it["penalties"]["source_known"] = bool(it.get("penalties_source_known"))
            kpi_deleted.active_item(it)
        r["trend"] = self.engine.year_trend(login, month[:4], selected=r)
        r["weeks"] = weeks_of_month(month)
        return r


@lru_cache(maxsize=64)
def _read_public_file(path, fingerprint):
    with open(path, "rb") as f:
        body = f.read()
    if path.endswith(".html"):
        body = PAGE_HEAD + body + b"</body></html>"
    return body, 'W/"' + hashlib.sha256(body).hexdigest() + '"'


def _compress(body):
    return gzip.compress(body, compresslevel=5, mtime=0)


_compress_public_file = lru_cache(maxsize=64)(_compress)


class Handler(BaseHTTPRequestHandler):
    app: App = None
    server_version = "KPIDashboard/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- ответы
    def encode_body(self, body, compress=_compress):
        self.send_header("Vary", "Accept-Encoding")
        if len(body) < 1024:
            return body
        accepted = {}
        for entry in self.headers.get("Accept-Encoding", "").lower().split(","):
            parts = entry.strip().split(";")
            quality = 1.0
            for parameter in parts[1:]:
                if parameter.strip().startswith("q="):
                    try:
                        quality = float(parameter.strip()[2:])
                    except ValueError:
                        quality = 0.0
            accepted[parts[0]] = quality
        if accepted.get("gzip", accepted.get("*", 0)) <= 0:
            return body
        compressed = compress(body)
        if len(compressed) >= len(body):
            return body
        self.send_header("Content-Encoding", "gzip")
        return compressed

    def send_dashboard_response(self, code):
        self.send_response(code)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")

    def send_json(self, obj, code=200, cookie=None):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_dashboard_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        body = self.encode_body(body)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, ctype):
        stat = os.stat(path)
        body, etag = _read_public_file(path, (stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns))
        conditional = [tag.strip() for tag in self.headers.get("If-None-Match", "").split(",")]
        if etag in conditional or "*" in conditional:
            self.send_dashboard_response(304)
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", "no-cache" if path.endswith(".html") else "public, max-age=86400")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_dashboard_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("ETag", etag)
        body = self.encode_body(body, compress=_compress_public_file)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        if path.endswith(".html"):  # после обновления дашборда браузер не должен показывать старую страницу
            self.send_header("Cache-Control", "no-cache")
        elif os.path.dirname(path).endswith("assets"):
            self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def send_call_audio(self, me, record_id):
        """Аудио записи звонка с проверкой прав; каждое прослушивание и каждый отказ — в журнал (listen_log).
        Поддерживает Range: браузер запрашивает файл частями при перемотке."""
        app = self.app
        with app.lock:
            row = call_records.get(app.con, record_id)
            if not row:
                return JsonResponse({"error": "Запись не найдена"}, 404)
            if not call_records.can_listen(app.config, me, row):
                call_records.log_listen(app.con, me["login"], row, self.client_ip(), "denied")
                return JsonResponse({"error": "Нет прав на прослушивание этой записи"}, 403)
            path = call_records.file_path(app.config, row)
            if not path or not os.path.isfile(path):
                return JsonResponse({"error": "Запись ещё не скачана или удалена по сроку хранения"}, 404)
            rng = self.headers.get("Range") or ""
            if not rng or rng.replace(" ", "").startswith("bytes=0-"):  # начало воспроизведения, а не перемотка
                call_records.log_listen(app.con, me["login"], row, self.client_ip())
        size = os.path.getsize(path)
        start, end = 0, size - 1
        if rng:
            m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", rng)
            if not m or not (m.group(1) or m.group(2)):
                start = None
            elif m.group(1):
                start, end = int(m.group(1)), min(int(m.group(2) or size - 1), size - 1)
            else:  # bytes=-N — последние N байт
                start = max(0, size - int(m.group(2)))
            if start is None or start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 16, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionError, BrokenPipeError):
            pass  # браузер прервал загрузку (перемотка, пауза, закрытие страницы)

    def client_ip(self):
        """Адрес клиента. За обратным прокси (server.trust_proxy) все запросы приходят с 127.0.0.1,
        поэтому адрес берётся из последнего элемента X-Forwarded-For — его дописывает сам прокси."""
        ip = self.client_address[0]
        if self.app.config.get("server", {}).get("trust_proxy") and ip in ("127.0.0.1", "::1"):
            return (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip() or ip
        return ip

    def token(self):
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return c["kpi_session"].value if "kpi_session" in c else None

    def body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if "Transfer-Encoding" in self.headers or len(lengths) > 1:
            raise BadRequest("Некорректный размер запроса")
        if not lengths:
            raise BadRequest("Укажите Content-Length", 411)
        value = lengths[0].strip()
        if not re.fullmatch("[0-9]+", value):
            raise BadRequest("Некорректный размер запроса")
        path = urlparse(self.path).path
        limit, message = BODY_LIMITS.get(path, (1_048_576, "Размер запроса превышает 1 МБ"))
        value = value.lstrip("0") or "0"
        if len(value) > len(str(limit)) or int(value) > limit:
            raise BadRequest(message, 413)
        n = int(value)
        if not n:
            if path in BODY_LIMITS:
                raise BadRequest("Пустой запрос")
            return {}
        types = self.headers.get_all("Content-Type", [])
        if len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json":
            raise BadRequest("Ожидается JSON", 415)
        raw = self.rfile.read(n)
        if len(raw) != n:
            raise BadRequest("Тело запроса получено не полностью")
        try:
            b = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise BadRequest("Некорректный JSON")
        if not isinstance(b, dict):
            raise BadRequest("Некорректный JSON")
        return b

    # ---------- проверка параметров
    @staticmethod
    def month_param(v):
        if not isinstance(v, str) or not MONTH_RE.match(v):
            raise BadRequest("Месяц указывается в формате ГГГГ-ММ")
        return v

    @staticmethod
    def number_param(v, lo=0.0, hi=None):
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise BadRequest("Значение должно быть числом")
        if not math.isfinite(x) or x < lo or (hi is not None and x > hi):
            raise BadRequest(f"Значение должно быть от {lo:g}" + (f" до {hi:g}" if hi is not None else ""))
        return x

    def employee_param(self, login):
        e = self.app.engine.employee(login) if isinstance(login, str) else None
        if not e or not e.get("position"):
            raise BadRequest("Сотрудник не найден")
        return login

    @staticmethod
    def date_param(v):
        """Необязательная дата ГГГГ-ММ-ДД из строки запроса."""
        if not v:
            return None
        try:
            return dt.date.fromisoformat(v).isoformat()
        except (TypeError, ValueError):
            raise BadRequest("Дата указывается в формате ГГГГ-ММ-ДД")

    @staticmethod
    def week_param(v):
        try:
            d = dt.date.fromisoformat(v)
        except (TypeError, ValueError):
            raise BadRequest("Неделя указывается датой понедельника ГГГГ-ММ-ДД")
        if d.weekday() != 0:
            raise BadRequest("Неделя указывается датой понедельника")
        return v

    # ---------- маршруты
    def bitrix_app_response(self, method, url):
        fields = {}
        if method == "POST":
            try:
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                size = int(lengths[0])
            except (TypeError, ValueError):
                self.close_connection = True
                return self.send_json({"error": "Некорректный размер запроса"}, 400)
            if not 0 < size <= 65536:
                self.close_connection = True
                return self.send_json({"error": "Допустимый размер запроса — до 64 КБ"}, 413)
            content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if content_type != "application/x-www-form-urlencoded":
                self.close_connection = True
                return self.send_json({"error": "Ожидается форма Битрикс24"}, 415)
            try:
                values = parse_qs(self.rfile.read(size).decode("utf-8"), keep_blank_values=True,
                                  strict_parsing=True, max_num_fields=128, errors="strict")
                query = parse_qs(url.query, keep_blank_values=True, max_num_fields=32, errors="strict")
                if any(len(items) != 1 for items in values.values()):
                    raise ValueError
                fields = {name: items[0] for name, items in values.items()}
                for name in ("DOMAIN", "PROTOCOL"):
                    if name in query:
                        if len(query[name]) != 1 or name in fields and fields[name] != query[name][0]:
                            raise ValueError
                        fields[name] = query[name][0]
            except (UnicodeError, ValueError):
                return self.send_json({"error": "Некорректная форма Битрикс24"}, 400)
        try:
            status, page = self.app.bitrix_app_service().page(method, url.path, fields)
        except Exception:
            return self.send_json({"error": "Не удалось обработать подключение Битрикс24"}, 500)
        body = page.encode("utf-8")
        portal = portal_origin(self.app.config)
        ancestors = "'self'" + (" " + portal if portal else "")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline' https://api.bitrix24.tech; base-uri 'none'; "
                         "form-action 'self'; frame-ancestors " + ancestors)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/routecheck" or u.path.startswith("/routecheck/"):
            from . import routecheck
            return routecheck.serve(self, u)
        link = getattr(self.app, "hh", None)
        if link and (u.path == "/api/hh/callback" or (link.local and u.path == "/hh-finish")):
            return link.callback(self, ticket=u.path == "/hh-finish")
        if u.path == "/sellbird" or u.path.startswith("/sellbird/"):
            return sellbird_panel.serve(self, u)
        if u.path in BITRIX_APP_PATHS:
            return self.bitrix_app_response("GET", u)
        if not u.path.startswith("/api/"):
            if u.path in ("/", "/index.html"):
                return self.send_file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")
            if u.path.startswith("/assets/"):  # шрифты и значок: только файлы из web/assets с разрешёнными расширениями
                name = os.path.basename(u.path)
                ctype = ASSET_TYPES.get(os.path.splitext(name)[1].lower())
                path = os.path.join(WEB, "assets", name)
                if ctype and os.path.isfile(path):
                    return self.send_file(path, ctype)
            self.send_response(404)
            self.end_headers()
            return
        self.api("GET", u.path, {k: v[0] for k, v in parse_qs(u.query).items()})

    def do_DELETE(self):
        u = urlparse(self.path)
        if u.path.startswith("/sellbird/"):
            return sellbird_panel.serve(self, u)
        self.send_error(405)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/routecheck" or u.path.startswith("/routecheck/"):
            from . import routecheck
            return routecheck.serve(self, u)
        if u.path == "/sellbird" or u.path.startswith("/sellbird/"):
            return sellbird_panel.serve(self, u)
        if u.path in BITRIX_APP_PATHS:
            return self.bitrix_app_response("POST", u)
        self.api("POST", u.path, {k: v[0] for k, v in parse_qs(u.query).items()})

    def operations_report(self, con, config, kind, first, last, employee, channel, cutoff):
        tables = ('operations_snapshots', 'operations_source_history', 'operations_events',
                  'operations_item_scope', 'operations_price_approval', 'operations_deadline_approval')
        revision = tuple(con.execute('SELECT MAX(id) FROM ' + table).fetchone()[0] for table in tables)
        key = (kind, first, last, employee, channel, revision, json.dumps(config, sort_keys=True),
               cutoff.replace(second=0, microsecond=0))
        cache = getattr(self.app, '_operations_cache', {})
        if key not in cache:
            report = operations_views.build(con, config, kind, first, last, employee, channel, now=cutoff)
            if len(cache) >= 4:
                del cache[next(iter(cache))]
            cache[key] = report
            self.app._operations_cache = cache
        return JsonResponse(cache[key])

    def operations_response(self, method, path, query, body, me, report_con=None, people=None):
        if me.get('role') != 'manager' and method != 'GET':
            return JsonResponse({'error':'Доступно только руководителю'},403)
        app = self.app
        today = dt.date.today()
        last = self.date_param(query.get('date_to')) or today.isoformat()
        first = self.date_param(query.get('date_from')) or last
        if first > last:
            raise BadRequest('Начало периода позже его конца')
        cutoff = min(dt.datetime.combine(dt.date.fromisoformat(last),dt.time.max),dt.datetime.now())
        con = report_con if report_con is not None else app.con
        config = {'employees': people} if people is not None else app.config
        if path == '/api/operations' and method == 'GET':
            kind = query.get('kind') or 'sales'
            if kind not in ('sales','supply'):
                raise BadRequest('Неизвестная панель')
            employee = query.get('emp') or 'Все'
            valid_employees = {e['login'] for e in config.get('employees',[])}
            if employee != 'Все' and employee not in valid_employees:
                raise BadRequest('Сотрудник не найден')
            channel = query.get('channel') or 'Все'
            if channel not in ('Все','Тендеры','Прямые'):
                raise BadRequest('Неизвестный канал')
            if report_con is not None:
                return JsonResponse(operations_views.build(con, config, kind, first, last, employee, channel, now=cutoff))
            with app.lock:
                config = {'employees': copy.deepcopy(app.config.get('employees', []))}
                filename = app.con.execute('PRAGMA database_list').fetchone()[2]
                if not filename:
                    return self.operations_report(app.con, config, kind, first, last, employee, channel, cutoff)
            with app.operations_lock, closing(sqlite3.connect(Path(filename).as_uri() + '?mode=ro', uri=True)) as reader:
                reader.row_factory = sqlite3.Row
                reader.execute('BEGIN')
                return self.operations_report(reader, config, kind, first, last, employee, channel, cutoff)
        with app.lock:
            identity = str(body.get('request_id') or query.get('request_id') or query.get('id') or '')
            entity = operations.get_entity(con,'onec',identity,cutoff) or operations.get_entity(con,'bitrix',identity,cutoff)
            if entity is None:
                return JsonResponse({'error':'Документ не найден в выбранном срезе'},404)
            if report_con is not None and entity.get('kind') not in operations_views.SALE_KINDS | {'supply'}:
                sales = operations_views.build(con, config, 'sales', first, last, now=cutoff)
                if not any(doc['id'] == identity for row in sales['records'] for doc in row.get('documents', [])):
                    return JsonResponse({'error': 'Документ отсутствует в отчёте продаж'}, 404)
            if path == '/api/operations/price-comparison' and method == 'GET':
                if entity.get('kind') != 'supply' or entity.get('status') != 'Отработана':
                    raise BadRequest('Выберите отработанную заявку снабжения')
                operations_views.attach_supply_comparison(con, entity, cutoff)
                fields = ('name','title','unit','selected_price','currency','previous_price','comparison_note')
                return JsonResponse({'items': [{key:item.get(key) for key in fields} for item in entity.get('items') or []]})
            if path == '/api/operations/document' and method == 'GET':
                document = operations_views.document_detail(con,config,identity,cutoff)
                versions = [row for row in operations.versions(con,entity.get('_source') or 'onec',cutoff) if row['id']==identity]
                history = [{'observed_at':row['_observed_at'],'status':row.get('status'),'due':row.get('due'),'owner':row.get('owner')} for row in versions]
                events = [event for event in operations.events(con,entity.get('_source') or 'onec',cutoff) if event.get('entity_id')==identity]
                return JsonResponse({'document':document,'history':history,'events':events})
            if path == '/api/operations/deadline-approval' and method == 'POST':
                try:
                    operations_views.approve_deadline(app.con,identity,body.get('due'),body.get('reason'),me['login'])
                except ValueError as exc:
                    raise BadRequest(str(exc)) from None
                app.con.commit()
                return JsonResponse({'ok':True})
            item_id = str(body.get('item_id') or query.get('item_id') or '')
            item = next((row for row in entity.get('items') or [] if row.get('id')==item_id),None)
            if item is None:
                return JsonResponse({'error':'Позиция документа не найдена'},404)
            if path == '/api/operations/prices' and method == 'GET':
                history = operations_views.price_history(con,{**item,'request_id':identity},cutoff)
                return JsonResponse({'history':history})
            try:
                if path == '/api/operations/item-scope' and method == 'POST':
                    operations_views.set_item_scope(app.con,identity,item_id,body.get('included'),body.get('reason'),me['login'])
                elif path == '/api/operations/price-approval' and method == 'POST':
                    supplier = str(body.get('supplier_id') or '')
                    if not any(str(offer.get('supplier_id'))==supplier for offer in item.get('offers') or []):
                        # A prior supplier offer may be approved for a new request.
                        candidates = operations_views.price_history(app.con,{**item,'request_id':identity},cutoff).get('offers',[])
                        if not any(str(offer.get('supplier_id'))==supplier for offer in candidates):
                            return JsonResponse({'error':'Предложение поставщика не найдено'},404)
                    operations_views.approve_price(app.con,identity,item_id,supplier,me['login'])
                else:
                    return JsonResponse({'error':'Маршрут не найден'},404)
            except ValueError as exc:
                raise BadRequest(str(exc)) from None
            app.con.commit()
            return JsonResponse({'ok':True})

    def api(self, method, path, q):
        response = self.api_response(method, path, q)
        if isinstance(response, FileResponse):
            self.send_response(200)
            self.send_header('Content-Type', response.content_type)
            if response.content_type.startswith('text/javascript'):
                self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            else:
                self.send_header('Content-Disposition', 'attachment; filename="' + response.filename + '"')
            self.send_header('Content-Length', str(len(response.body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(response.body)
            return
        if response is not None:
            # Socket writes can wait on a slow client. Release database locks first.
            self.send_json(response.data, response.code, response.cookie)

    def personnel_response(self, method, path, query, me):
        if not personnel.allowed(me):
            return JsonResponse({"error": "Нет доступа к разделу «Персонал»."}, 403)
        link = getattr(self.app, "hh", None)
        if link and path.startswith(hh_dashboard.PREFIX):
            return link.api(self, method, path, query)
        if path == "/api/personnel/app.js" and method == "GET":
            return FileResponse(personnel.app_script(), "personnel.js", "text/javascript; charset=utf-8")
        if path not in ("/api/personnel", "/api/personnel/version"):
            return JsonResponse({"error": "Не найдено"}, 404)
        if method != "GET" and not (method == "POST" and path == "/api/personnel"):
            return JsonResponse({"error": "Метод недоступен"}, 405)
        # Read the upload without holding the dashboard's database lock, then check
        # the session again in case the permission was revoked during the upload.
        data = self.body() if method == "POST" else None
        app = self.app
        with app.lock:
            if not personnel.allowed(app.session_user(self.token()) or {}):
                return JsonResponse({"error": "Нет доступа к разделу «Персонал»."}, 403)
            try:
                if path == "/api/personnel/version":
                    result={"revision":personnel.version(app.con)}
                    if query.get("calendar")=="1":
                        result["archive_revision"]=personnel.archive_version(app.con)
                    return JsonResponse(result)
                if data is not None:
                    return JsonResponse(personnel.save(app.con, data))
                if "report" in query:
                    return JsonResponse(personnel.report(app.con, query["report"]))
                if query.get("calendar")=="1":
                    if not hasattr(app,"personnel_months"):
                        app.personnel_months=personnel.MonthlyReports()
                    listing=app.personnel_months.view(app.con,query)
                else:
                    listing=personnel.listing(app.con)
                show_hh = link and (app.session_user(self.token()) or {}).get("role") == "manager"
            except personnel.Conflict as exc:
                return JsonResponse({"error": str(exc)}, 409)
            except ValueError as exc:
                raise BadRequest(str(exc)) from None

        if show_hh:
            listing["hh"] = link.status(hh_dashboard.identity(self), take_notice=True)
        return JsonResponse(listing)

    def api_response(self, method, path, q):
        app = self.app
        stack = ExitStack()
        try:
            is_personnel = path == "/api/personnel" or path.startswith("/api/personnel/")
            b = self.body() if method == "POST" and not is_personnel else {}
            if path == "/api/login" and method == "POST":
                login = str(b.get("login") or "").strip().lower()
                key = (self.client_ip(), login)
                with app.lock:
                    if app.login_blocked(key):
                        return JsonResponse({"error": "Слишком много неудачных попыток входа. Попробуйте через 15 минут"}, 429)
                    ok = app.check_password(login, str(b.get("password") or ""))
                    if not ok:
                        app.login_failed(key)
                        return JsonResponse({"error": "Неверный логин или пароль"}, 401)
                    app.login_fails.pop(key, None)
                    if getattr(app, "hh", None):
                        app.hh.clear(hh_dashboard.identity(self))
                    tok = app.new_session(login)
                secure = "; Secure" if app.config.get("server", {}).get("secure_cookie") else ""
                return JsonResponse({"ok": True}, cookie=f"kpi_session={tok}; HttpOnly; SameSite=Lax; Path=/{secure}")
            if path == "/api/logout" and method == "POST":
                if getattr(app, "hh", None):
                    app.hh.clear(hh_dashboard.identity(self))
                with db_lock():
                    token = self.token()
                    user = app.session_user(token)
                    if user:
                        app.presence.leave(app.con, user["login"], token)
                    app.con.execute("DELETE FROM sessions WHERE token=?", (token,))
                    app.con.commit()
                return JsonResponse({"ok": True}, cookie="kpi_session=; Max-Age=0; Path=/")

            # соединение с базой одно на все потоки: без блокировки параллельные запросы мешают друг другу
            with app.lock:
                me = app.session_user(self.token())
            if method == "POST" and path.startswith(hh_dashboard.PREFIX) and (
                    not me or me.get("role") != "manager"):
                # Consume the bounded JSON before closing the Windows socket on denial.
                # Otherwise unread bytes may turn the 401/403 into a connection reset.
                self.body()
                return JsonResponse({"error": "Требуется вход"}, 401) if not me else JsonResponse(
                    {"error": "Подключение доступно только администратору."}, 403)
            if not me:
                return JsonResponse({"error": "Требуется вход"}, 401)
            is_mgr = me.get("role") == "manager"
            if is_personnel:
                return self.personnel_response(method, path, q, me)
            if path == "/api/presence":
                if method != "POST":
                    return JsonResponse({"error":"Метод недоступен."}, 405)
                if not isinstance(b, dict) or set(b) - {"staff"} or type(b.get("staff", False)) is not bool:
                    raise BadRequest("Некорректный запрос статуса")
                with app.lock:
                    token = self.token()
                    current = app.session_user(token)
                    if not current:
                        return JsonResponse({"error":"Требуется вход"}, 401)
                    with app.con:
                        app.presence.touch(app.con, current["login"], token)
                    result = {"ok": True}
                    if b.get("staff"):
                        records = app.presence.snapshot(app, current)
                        if records:
                            result["presence"] = {r["id"]:r for r in records.values()}
                    return JsonResponse(result)
            if path == "/api/staff/workmail" and method == "POST":
                def assigned():
                    recipient = help_requests.recipient(app.con)
                    return recipient and recipient["login"] == me["login"] and (
                        app.config.get("mode") != "demo" or app.config.get("sellbird_external_mail") is True)
                login = str(b.get("login") or "")
                action = b.get("action","connect")
                with app.lock:
                    if not assigned():
                        return JsonResponse({"error":"Доступно назначенному отладчику ttkGPT"},403)
                    binding = mail_credentials.binding_for(app.con,login)
                    revision = binding["revision"] if binding else None
                    if "revision" in b and b["revision"] != revision and (binding or action != "disconnect"):
                        return JsonResponse({"error":"Подключение изменилось. Откройте карточку заново."},409)
                    if action == "disconnect":
                        if not b.get("revision"):
                            raise BadRequest("Откройте карточку сотрудника заново.")
                        if binding:
                            try:
                                mail_credentials.disconnect(app.con,binding)
                            except OSError:
                                raise BadRequest("Не удалось удалить сохранённый пароль в Windows. Повторите попытку.") from None
                        return JsonResponse({"ok":True})
                    if not sellbird_profiles.pilot_accounts_ready(app, login, me["login"]):
                        raise BadRequest("Для рабочей почты смените стандартные пароли сотрудника, отладчика и администраторов тестовой копии.")
                    if action != "connect":
                        raise BadRequest("Неизвестная операция с ящиком.")
                mailbox = str(b.get("mailbox") or "").strip().lower()
                if binding and binding["mailbox"].lower() != mailbox:
                    return JsonResponse({"error":"Сначала отключите текущий ящик кнопкой «Удалить почту»."},409)
                password = b.pop("password",None)
                try:
                    mail_credentials.validate(mailbox,password)
                    with app.lock:
                        if not assigned():
                            return JsonResponse({"error":"Назначение отладчика изменилось"},403)
                        if not sellbird_profiles.pilot_accounts_ready(app, login, me["login"]):
                            raise BadRequest("Перед подключением рабочей почты смените стандартные пароли.")
                        current = mail_credentials.binding_for(app.con,login)
                        if (current["revision"] if current else None) != revision:
                            return JsonResponse({"error":"Подключение изменилось. Откройте карточку заново."},409)
                        revision = mail_credentials.save(app.con,login,mailbox,password)
                except ValueError as exc:
                    raise BadRequest(str(exc)) from None
                except OSError:
                    raise BadRequest("Не удалось сохранить подключение в Windows.") from None
                return JsonResponse({"ok":True,"revision":revision})
            if path == "/api/mail" and method == "GET":
                if app.config.get("mode") == "demo":
                    return JsonResponse({"error":"Почта доступна в рабочем дашборде"},403)
                owners = [o for o in mail_credentials.accounts(app.con) if is_mgr or o["login"] == me["login"]]
                selected = q.get("login") or ("" if is_mgr else me["login"])
                visible = [o for o in owners if not selected or o["login"] == selected]
                if (selected or not is_mgr) and not visible:
                    return JsonResponse({"error":"Нет доступа к ящику"},403)
                if q.get("thread"):
                    if len(visible) != 1:
                        raise BadRequest("Выберите ящик сотрудника.")
                    result = workmail.report(app.config, visible[0], q["thread"])
                else:
                    result = workmail.overview(app.config,visible)
                    result["employees"] = [{"login":o["login"],"name":o["name"]} for o in owners]
                if result is None:
                    return JsonResponse({"error":"Состав переписки изменился. Обновите список."}, 404)
                return JsonResponse(result)
            section = section_access.section_for(path)
            if section and not is_mgr:
                with app.lock:
                    if section not in section_access.visible(app.con, me.get("department")):
                        return JsonResponse({"error": "Раздел закрыт для вашего отдела"}, 403)
            people = None
            report_con = app.con
            if path in ('/api/metrics', '/api/funnel', '/api/call-funnel', '/api/calendar') and method != 'GET':
                return JsonResponse({'error': 'Метод недоступен'}, 405)
            if section == 'metrics' and not is_mgr:
                # The operations API supplies Sales and Supply. Logistics uses /api/metrics.
                kind = 'sales'
                if path == '/api/metrics':
                    kind = q.get('kind')
                elif path == '/api/operations':
                    kind = q.get('kind') or 'sales'
                if kind not in section_access.metric_kinds(me):
                    return JsonResponse({'error': 'Направление метрик закрыто для вашего отдела'}, 403)
            if section in department_reports.SECTIONS and not is_mgr and method == 'GET':
                people = department_reports.roster(me, app.config['employees'])
                if section in ('metrics', 'carriers'):
                    cutoff = None
                    if path.startswith('/api/operations'):
                        end = self.date_param(q.get('date_to')) or dt.date.today().isoformat()
                        cutoff = min(dt.datetime.combine(dt.date.fromisoformat(end), dt.time.max), dt.datetime.now()).isoformat()
                    with app.lock:
                        report_con = stack.enter_context(department_reports.reader(app.con, people, section, cutoff))
            if path == "/api/help" and method == "POST":
                try:
                    help_requests.send(app.con,app.bitrix_bot_service(),me,b)
                except ValueError as exc:
                    raise BadRequest(str(exc))
                return JsonResponse({"ok":True})
            if path == "/api/gpt-telegram" and method == "POST":
                telegram = app.bitrix_bot_service().telegram
                if b.get("action") == "unlink":
                    telegram.unlink(me["login"])
                    return JsonResponse({"ok":True})
                try:
                    return JsonResponse(telegram.ticket(me["login"]))
                except ValueError as exc:
                    raise BadRequest(str(exc))
            month = self.month_param(q["month"]) if q.get("month") else current_month()

            if path == '/api/supplier-directory/gpt' and method == 'POST':
                if not is_mgr:
                    return JsonResponse({'error': 'Доступно только руководителю'}, 403)
                with app.lock:
                    if not supplier_directory.meta(app.con)['synced_at']:
                        return JsonResponse({'error': 'Дождитесь загрузки базы поставщиков из 1С'}, 409)
                    data = supplier_directory.rows(app.con, b.get('search', ''))
                result = supplier_export.start(app.gpt_service(), me['login'], data,
                                               model=b.get('model') or 'gpt-6-luna',
                                               effort=b.get('effort') or 'medium', fast=b.get('fast', False))
                return JsonResponse(result)

            if path in ('/api/carriers', '/api/carriers.xlsx') and method == 'GET':
                from . import carrier_directory
                with app.lock:
                    rows = carrier_directory.rows(report_con)
                if path.endswith('.xlsx'):
                    search = q.get('search', '').strip().casefold()
                    rows = [row for row in rows if search in ' '.join(str(v or '') for v in row).casefold()]
                    return FileResponse(carrier_directory.workbook(rows), 'carriers.xlsx',
                                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                return JsonResponse({'columns': carrier_directory.COLUMNS, 'rows': rows})

            if path in ('/api/supplier-directory', '/api/supplier-directory.xlsx') and method == 'GET':
                started = False
                with app.lock:
                    if path.endswith('.xlsx'):
                        if not supplier_directory.meta(app.con)['synced_at']:
                            return JsonResponse({'error': 'Дождитесь первой загрузки базы поставщиков из 1С'}, 409)
                    elif q.get('refresh') or supplier_directory.is_stale(app.con):
                        started = app.refresh_supplier_directory()
                    data = supplier_directory.rows(app.con, q.get('search', ''))
                    source_meta = supplier_directory.meta(app.con)
                if path.endswith('.xlsx'):
                    return FileResponse(supplier_directory.xlsx(data), 'supplier-directory.xlsx',
                                        'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                return JsonResponse({'mode': 'directory', 'list': data, 'meta': source_meta,
                                     'columns': supplier_directory.DISPLAY,
                                     'refreshing': started or supplier_directory.refreshing()})

            if path == '/api/operations' or path.startswith('/api/operations/'):
                return self.operations_response(method,path,q,b,me,report_con if people is not None else None,people)

            if path == "/api/calendar":  # расписание из Битрикс24 на день — запрос в Б24 без общей блокировки базы
                return JsonResponse(app.calendar(me, is_mgr, q))
            if path == "/api/call-audio":  # аудио отдаётся долго — без общей блокировки базы
                return self.send_call_audio(me, q.get("id") or "")

            if path in ("/api/gpt-voice", "/api/gpt-upload", "/api/gpt-document", "/api/gpt-document-delete", "/api/gpt-document-protection"):
                service = app.gpt_service()
                try:
                    if path == "/api/gpt-voice" and method == "POST":
                        with app.lock:
                            service.check_chat(me["login"], str(b.get("id") or ""))
                        raw = gpt_voice.decode_upload(b.get("content"))
                        return JsonResponse({"text": gpt_voice.recognize(str(b.get("name") or ""), raw)})
                    if path == "/api/gpt-upload" and method == "POST":
                        return JsonResponse(service.document_upload(me["login"], str(b.get("id") or ""), b.get("name"), b.get("content"), protected=b.get("protected", False)))
                    if path == "/api/gpt-document-protection" and method == "POST":
                        return JsonResponse(service.document_protection(me["login"], str(b.get("id") or ""), str(b.get("document") or ""), b.get("protected")))
                    if path == "/api/gpt-document" and method == "GET":
                        return JsonResponse(service.document_download(me["login"], q.get("id") or "", q.get("document") or ""))
                    if path == "/api/gpt-document-delete" and method == "POST":
                        return JsonResponse(service.document_delete(me["login"], str(b.get("id") or ""), str(b.get("document") or "")))
                except ValueError as exc:
                    raise BadRequest(str(exc))
                return JsonResponse({"error": "Метод недоступен"}, 405)

            with app.lock:
                if path.startswith("/api/gpt-"):
                    service=app.gpt_service()
                    try:
                        if path == "/api/gpt-chats" and method == "GET":
                            shared = service.shared_chat(me["login"])
                            return JsonResponse({**service.chats(me["login"]), "shared_chat_id":shared["id"]})
                        if path == "/api/gpt-chat" and method == "GET":
                            return JsonResponse(service.chat(me["login"],q.get("id") or "",q.get("after")))
                        if path == "/api/gpt-preview" and method == "GET":
                            return JsonResponse(service.preview(me["login"],q.get("id") or "",int(q.get("message") or 0)))
                        if path == "/api/gpt-new" and method == "POST":
                            return JsonResponse(service.create_chat(me["login"], shared=True))
                        if path == "/api/gpt-manage" and method == "POST":
                            return JsonResponse(service.manage_chat(me["login"], str(b.get("id") or ""), b.get("action"), b.get("value")))
                        if path == "/api/gpt-send" and method == "POST":
                            return JsonResponse(service.submit(me["login"],str(b.get("id") or ""),b.get("text"),
                                b.get("model"),b.get("effort") or "medium",b.get("month"),fast=b.get("fast",False)))
                        if path == "/api/gpt-cancel" and method == "POST":
                            service.cancel(me["login"],str(b.get("id") or ""))
                            return JsonResponse({"ok":True})
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                    return JsonResponse({"error":"Маршрут GPT не найден"},404)
                if path == "/api/bootstrap":
                    return JsonResponse(app.bootstrap(me))
                if path in ("/api/hr-trial", "/api/hr-summary"):
                    if not is_mgr:
                        return JsonResponse({"error": "Сводка HR доступна администраторам"}, 403)
                    if method != "GET":
                        return JsonResponse({"error": "Доступно только чтение"}, 405)
                    return JsonResponse(hr_trial.report(app.con, app.config))
                if path == "/api/overview":
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    return JsonResponse(marketing.with_trial_overview(app.con, app.config, app.overview(month)))
                if path == "/api/funnel":  # воронки сделок и лидов открыты всем, кто вошёл в дашборд
                    kind = q.get("kind") or "deals"
                    if kind == "marketing":
                        first, last = self.date_param(q.get("date_from")), self.date_param(q.get("date_to"))
                        if first and last and first>last:
                            raise BadRequest("Начало периода позже его конца")
                        managers = [i for i in (q.get("manager") or "").split(",") if i]
                        tag = (q.get("tag") or "").strip()
                        tags = [s for s in tag.split("|") if s]
                        dep = q.get("department") or None
                        if (len(managers)>50 or any(not re.fullmatch(r"[1-9][0-9]{0,15}",i) for i in managers)
                                or len(tags)>50 or any(len(s)>120 for s in tags) or len(dep or "")>150):
                            raise BadRequest("Проверьте фильтр воронки")
                        return JsonResponse(marketing.report(app.con,app.config,people=people,
                            start=first or "",end=last or "",managers=managers,tag=tags,
                            department="" if dep=="_none" else dep))
                    if kind not in FUNNEL_KINDS:
                        raise BadRequest("Неизвестная воронка")
                    date_field = q.get("date_field") or "created"
                    if date_field not in FUNNEL_DATE_FIELDS:
                        raise BadRequest("Неизвестная дата для отбора")
                    date_from, date_to = self.date_param(q.get("date_from")), self.date_param(q.get("date_to"))
                    if date_from and date_to and date_from > date_to:
                        raise BadRequest("Начало периода позже его конца")
                    logins = [x for x in (q.get("login") or "").split(",") if x]  # несколько ответственных через запятую
                    # отделы через запятую; «_none» — ответственные без отдела (нет в разделе «Сотрудники»)
                    deps = [("" if x == "_none" else x) for x in q["department"].split(",") if x] if q.get("department") else None
                    mode = q.get("mode") or "date"
                    if mode not in ("date", "fact"):
                        raise BadRequest("Неизвестный вид воронок")
                    from .crm_directions import selected_directions
                    try:
                        directions = selected_directions(q.get('directions'))
                    except ValueError as exc:
                        raise BadRequest(str(exc)) from None
                    roster = sales_staff(app.con)
                    if people is not None:
                        logins_in_scope = {e["login"] for e in people}
                        outside_ids = {str(e["b24_user_id"]) for e in app.config["employees"]
                                       if e.get("b24_user_id") and e["login"] not in logins_in_scope}
                        roster = [e for e in roster if e["login"] in logins_in_scope
                                  and str(e.get("b24_user_id")) not in outside_ids]
                    return JsonResponse(deal_funnel(app.con, app.config, logins, q.get("category"), kind,
                                                      date_from, date_to, date_field, deps, mode, directions, roster=roster))
                if path == "/api/call-funnel":
                    date_from, date_to = self.date_param(q.get("date_from")), self.date_param(q.get("date_to"))
                    if not date_from and not date_to:  # период не выбран — текущий месяц, как в KPI
                        first, last = month_bounds(current_month())
                        date_from, date_to = first.isoformat(), last.isoformat()
                    date_from = date_from or "2000-01-01"
                    date_to = date_to or dt.date.today().isoformat()
                    if date_from > date_to:
                        raise BadRequest("Начало периода позже его конца")
                    allowed = {e["login"] for e in people or [me]}
                    results = []
                    eligible = {e["login"] for e in sales_staff(app.con)}
                    for key in [k for k in (q.get("login") or "").split(",") if k][:20]:
                        if key not in eligible or not app.engine.employee(key):
                            continue  # ответственный не из дашборда — звонки по нему не выгружаются
                        if not is_mgr and key not in allowed:
                            results.append({"login": key, "error": "Нет доступа к воронке звонков сотрудника"})
                            continue
                        results.append(app.engine.call_funnel(key, dt.date.fromisoformat(date_from),
                                                              dt.date.fromisoformat(date_to)))
                    thresholds = {person["min_call"] for person in results if "min_call" in person}
                    return JsonResponse({"date_from": date_from, "date_to": date_to,
                                           "min_call": thresholds.pop() if len(thresholds) == 1 else None,
                                           "people": results})
                if path == "/api/metrics":  # «Метрики»: где сейчас находится работа отдела — только руководителю
                    if q.get("kind") not in ("supply", "logistics", "sales"):
                        raise BadRequest("Неизвестный раздел метрик")
                    today_ = dt.date.today()
                    date_from = self.date_param(q.get("date_from")) or today_.replace(day=1).isoformat()
                    date_to = self.date_param(q.get("date_to")) or today_.isoformat()
                    if date_from > date_to:
                        raise BadRequest("Начало периода позже его конца")
                    names = {e["login"]: e["name"] for e in (app.config["employees"] if people is None else people)}
                    if q.get("kind") == "sales":
                        return JsonResponse(sales_panel.build(report_con, {k:v for k,v in app.sales_team().items() if k in names}, channel=q.get("channel") or "Все",
                                                                emp=q.get("emp") or "Все",
                                                                portal=portal_origin(app.config)))
                    if q.get("kind") == "logistics":
                        # очередь — по заявкам окна синхронизации: более старые строки в базе не обновляются
                        since = month_bounds(month_add(current_month(), -app.config.get("sync", {}).get("months_back", 6)))[0]
                        return JsonResponse(metrics.logistics(report_con, names, date_from, date_to, since.isoformat(), today_))
                    return JsonResponse(metrics.supply(report_con, names, date_from, date_to, today=today_,
                                                         params=app.config.get("metrics", {}).get("supply")))
                if path == "/api/kpi-deleted":
                    if not is_mgr:
                        return JsonResponse({"error":"Удалённые записи доступны администратору."},403)
                    if method != "GET":
                        return JsonResponse({"error":"Метод недоступен."},405)
                    login = self.employee_param(q.get("login"))
                    if not app.engine.employee(login).get("position"):
                        raise BadRequest("Сотруднику не назначен KPI")
                    return JsonResponse({"login":login, "month":month,
                                         "records":kpi_deleted.listing(app.engine,login,month)})
                if path == "/api/kpi-records" and method == "GET":
                    login = q.get("login") or me["login"]
                    if not is_mgr and login != me["login"] and not employees.can_view_colleague_kpi(me, app.user(login)):
                        return JsonResponse({"error": "Нет доступа к дашборду другого сотрудника"}, 403)
                    if not app.engine.employee(login) or not app.engine.employee(login).get("position"):
                        return JsonResponse({"error": "Сотрудник не найден"}, 404)
                    try:
                        return JsonResponse(app.engine.activity_audit(login, month, q.get("code"), q.get("kind")))
                    except ValueError as e:
                        raise BadRequest(str(e))
                if path in ("/api/employee", "/api/employee-trend"):
                    login = q.get("login") or me["login"]
                    if not is_mgr and login != me["login"] and not employees.can_view_colleague_kpi(me, app.user(login)):
                        return JsonResponse({"error": "Нет доступа к дашборду другого сотрудника"}, 403)
                    if not app.engine.employee(login) or not app.engine.employee(login).get("position"):
                        return JsonResponse({"error": "Сотрудник не найден"}, 404)
                    if path == "/api/employee-trend":
                        if "year" in q:
                            year = q["year"]
                            if not re.fullmatch(r"[0-9]{4}", year) or not 1 <= int(year) <= 9999:
                                raise BadRequest("Укажите год четырьмя цифрами от 0001 до 9999")
                            trend = app.cached_report(("employee-year-trend", login, year), lambda: app.engine.year_trend(login, year))
                            return JsonResponse({"trend": trend})
                        trend = app.cached_report(("employee-trend", login, month), lambda: app.engine.trend(login, month))
                        return JsonResponse({"trend": trend})
                    result = app.employee(login, month)
                    if is_mgr:
                        result["deleted_count"] = kpi_deleted.count(app.con,login,month)
                    if not is_mgr and login != me["login"] and result.get("absence"):
                        # Department reviewers see adjusted norms and day counts, not private reasons or dates.
                        result["absence"].update(periods=[], truancy=[])
                        result["absence"].pop("informational", None)
                    if (result.get("position") == "hr" and not result.get("draft") and not result.get("absent")
                            and (is_mgr or login == me["login"])):
                        result["hr_controls"] = hr_kpi.controls(app.engine, app.engine.employee(login), month,
                                                                manager=is_mgr)
                        adaptation = result["hr_controls"].get("adaptation") or {}
                        names = {p["event"]:p["name"] for p in adaptation.get("rows",[]) if p.get("name")}
                        for item in result["items"]:
                            if item["code"] == "hr_productivity":
                                for row in item.get("review_rows", []):
                                    if row["ref"] in names:
                                        row["label"] = names[row["ref"]]
                    if result.get("position") == "hr" and not is_mgr:
                        if login != me["login"]:
                            result.pop("hr_summary", None)
                        for item in result["items"]:
                            if login != me["login"]:
                                item.pop("extra", None)
                                item.pop("hr_note", None)
                                item.pop("review_rows", None)
                    if result.get("position") == "marketing":
                        if is_mgr or login == me["login"]:
                            evidence = marketing.read_snapshot(app.con, app.config, login, month)
                            if evidence and result["draft"]:
                                result["marketing_trial"] = evidence
                                result["marketing_scores"] = marketing.indicators(evidence)
                                result["marketing_trend"] = marketing.trend(
                                    app.con, app.config, login,
                                    before=app.rules["positions"]["marketing"].get("active_from"))
                            elif evidence and not result["absent"]:
                                from . import marketing_review
                                marketing_review.apply(app.con, app.config, login, month, evidence)
                                kpi_deleted.active_marketing(evidence, result["items"])
                                result["marketing_evidence"] = {k: v for k, v in evidence.items()
                                                                if k in ("month", "asof", "cutoff", "items")}
                        else:
                            # Department access covers scores. Keep CRM records and comments private.
                            for item in result["items"]:
                                item.pop("review_rows", None)
                                item.pop("manual", None)
                    return JsonResponse(result)
                if path == "/api/calls":  # звонки с записью: сотрудник — свои, администратор — любого или по сделке
                    # период «с … по …» (ГГГГ-ММ-ДД, любая граница может быть пустой); all=1 — всё время; без них — месяц
                    date_from, date_to = self.date_param(q.get("date_from")), self.date_param(q.get("date_to"))
                    if not (date_from or date_to) and not q.get("all"):
                        first, last = month_bounds(month)
                        date_from, date_to = first.isoformat(), last.isoformat()
                    if date_from and date_to and date_from > date_to:
                        raise BadRequest("Начало периода позже его конца")
                    return JsonResponse(app.calls(me, is_mgr, q, date_from, date_to))
                if path == "/api/calls-job":  # ход ручной обработки звонков (кнопка «Обработать…» в разделе «Звонки»)
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    return JsonResponse({**app.processing_jobs().listing(), "busy": call_records.status()["running"],
                                         "auto": daily_calls.admin_settings(app.con,app.config)})
                if path == "/api/calls-auto" and method == "GET":
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только администратору"}, 403)
                    return JsonResponse(daily_calls.admin_settings(app.con,app.config))
                if path == "/api/call-transcript":  # расшифровка — те же права, что на прослушивание, и запись в журнал
                    row = call_records.get(app.con, q.get("id") or "")
                    if not row:
                        return JsonResponse({"error": "Запись не найдена"}, 404)
                    if not call_records.can_listen(app.config, me, row):
                        call_records.log_listen(app.con, me["login"], row, self.client_ip(), "denied")
                        return JsonResponse({"error": "Нет прав на эту расшифровку"}, 403)
                    tr = transcripts.get(app.con, row["id"])
                    if not tr or not tr.get("engine"):  # нет строки или только неудачные попытки
                        return JsonResponse({"error": "Расшифровки ещё нет"}, 404)
                    call_records.log_listen(app.con, me["login"], row, self.client_ip(), "read")
                    an = call_analysis.get(app.con, row["id"])
                    sents = call_analysis.sentences(tr["segments"])
                    roles = an.pop("roles", "") if an else ""
                    if len(roles) != len(sents):  # разбор сделан по другой расшифровке — роли не подходят
                        roles = ""
                    return JsonResponse({"id": row["id"], "segments": tr["segments"], "duration": tr["duration"],
                                           "sentences": [[t, roles[i].replace("-", "") if roles else "", s]
                                                         for i, (t, s) in enumerate(sents)],
                                           "analysis": an})
                if path == "/api/listen-log":
                    if not is_mgr:
                        return JsonResponse({"error": "Журнал прослушиваний доступен только администратору"}, 403)
                    today_ = dt.date.today()
                    date_from = self.date_param(q.get("date_from")) or (today_ - dt.timedelta(days=30)).isoformat()
                    date_to = self.date_param(q.get("date_to")) or today_.isoformat()
                    names = {e["login"]: e["name"] for e in app.config["employees"]}
                    rows = call_records.listen_journal(app.con, date_from, date_to, q.get("login") or None, config=app.config)
                    for r in rows:
                        r["name"], r["emp_name"] = names.get(r["login"], r["login"]), names.get(r["emp"], r["emp"])
                    return JsonResponse({"date_from": date_from, "date_to": date_to, "rows": rows})
                if path == "/api/staff":
                    def add_mail_setup(data):
                        recipient = help_requests.recipient(app.con)
                        if (app.config.get("mode") != "demo" or app.config.get("sellbird_external_mail") is True) and recipient and recipient["login"] == me["login"]:
                            data["mail_setup"] = [dict(r) for r in app.con.execute("""
                                SELECT e.login,e.name,a.mailbox,a.revision,a.revision='pilot' AS pilot,
                                       EXISTS(SELECT 1 FROM workmail_purge_queue p WHERE p.login=e.login) AS purging
                                FROM employees e
                                LEFT JOIN workmail_accounts a ON a.login=e.login ORDER BY e.name,e.login""")]
                        return data
                    if not is_mgr:
                        if method != "GET":
                            return JsonResponse({"error": "Доступно только администратору"}, 403)
                        setup = add_mail_setup({})
                        directory = employees.directory(app.con, app.rules, app.config, include_login=True)
                        app.presence.annotate(app, me, directory, expose_login="mail_setup" in setup)
                        return JsonResponse({**directory, **setup})
                    if method == "POST":
                        try:
                            if b.get("action") == "department-sections":
                                departments = employees.listing(app.con, app.rules)["departments"]
                                try:
                                    section_access.save(app.con, b.get("department"), b.get("sections"),
                                                        {d["key"] for d in departments} | {""})
                                except ValueError as exc:
                                    raise BadRequest(str(exc))
                            elif b.get("action") == "help-recipient":
                                try:
                                    help_requests.configure(app.con,str(b.get("login") or ""))
                                except ValueError as exc:
                                    raise BadRequest(str(exc))
                            elif b.get("action") == "delete":
                                employees.delete(app.con, str(b.get("login") or ""), me["login"])
                            elif b.get("action") in ("create", "update"):
                                employees.save(app.con, app.rules, b, me["login"], b["action"] == "create", hash_password)
                            else:
                                raise BadRequest("Неизвестное действие")
                        except employees.EmployeeError as e:
                            raise BadRequest(str(e))
                        employees.apply(app.con, app.config, app.rules)
                    listing = employees.listing(app.con, app.rules, app.config)
                    listing["section_labels"] = section_access.SECTIONS
                    listing["department_sections"] = {key: section_access.visible(app.con, key)
                        for key in {"", *(section_access.department_key(d["key"]) for d in listing["departments"])}}
                    recipient = help_requests.recipient(app.con)
                    listing["help_recipient"] = recipient["login"] if recipient else ""
                    for employee in listing["employees"]:
                        employee["url"] = employee_url(app.config, employee["login"])
                    app.presence.annotate(app, app.user(me["login"]), listing, expose_login=True)
                    return JsonResponse(add_mail_setup(listing))
                if path == "/api/call-feedback" and method == "POST":
                    row = call_records.get(app.con, str(b.get("id") or ""))
                    if not row:
                        return JsonResponse({"error": "Запись не найдена"}, 404)
                    if is_mgr or row["emp"] != me["login"] or not call_records.can_listen(app.config, me, row):
                        return JsonResponse({"error": "Оценивать можно только разбор своих звонков с доступом к прослушиванию"}, 403)
                    if not app.con.execute("SELECT 1 FROM call_analysis WHERE id=? AND result IS NOT NULL", (row["id"],)).fetchone():
                        raise BadRequest("Дождитесь разбора звонка перед оценкой")
                    try:
                        return JsonResponse({"feedback": call_feedback.save(app.con, row["id"], me["login"], b)})
                    except ValueError as e:
                        raise BadRequest(str(e))
                if path in ("/api/hr-hire-link", "/api/hr-project", "/api/hr-adaptation"):
                    if method != "POST":
                        return JsonResponse({"error": "Метод недоступен"}, 405)
                    project = path == "/api/hr-project"
                    if not is_mgr and (project or b.get("emp") != me["login"] or me.get("position") != "hr"):
                        return JsonResponse({"error": "Нет доступа к настройкам KPI HR"}, 403)
                    emp, period = self.employee_param(b.get("emp")), self.month_param(b.get("month"))
                    try:
                        if path == "/api/hr-adaptation":
                            from . import hr_adaptation
                            hr_adaptation.save(app.engine, app.engine.employee(emp), period, b, me["login"])
                        else:
                            hr_kpi.save_source(app.engine, app.engine.employee(emp), period, b,
                                               me["login"], project=project)
                    except (ValueError,TypeError) as exc:
                        raise BadRequest(str(exc)) from None
                    return JsonResponse({"ok": True})
                if method == "POST" and not is_mgr:
                    return JsonResponse({"error": "Изменять данные может только руководитель"}, 403)
                if path == "/api/calls-auto" and method == "POST":
                    try:
                        daily_calls.set_settings(app.con, b, me["login"])
                        return JsonResponse(daily_calls.admin_settings(app.con,app.config))
                    except daily_calls.SettingsConflict as exc:
                        return JsonResponse({"error": str(exc)}, 409)
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                if path == "/api/tender-followup-moves" and method == "POST":
                    with db_lock():
                        try:
                            tender_followups.set_moves(app.con, str(b.get("id") or ""), b.get("value"), me["login"])
                            app.con.commit()
                        except ValueError as exc:
                            app.con.rollback()
                            raise BadRequest(str(exc))
                    return JsonResponse({"ok": True})
                if path == "/api/logistics-budget-inclusion" and method == "POST":
                    emp = self.employee_param(b.get("emp"))
                    month = self.month_param(b.get("month"))
                    if app.engine.employee(emp).get("position") != "logistics":
                        raise BadRequest("Учёт заказов доступен для KPI 2 логиста")
                    try:
                        with db_lock():
                            manual.set_logistics_budget_inclusion(app.con,emp,month,str(b.get("ref") or ""),b.get("value"),me["login"])
                            app.con.commit()
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                    return JsonResponse({"ok": True})
                if path in ("/api/kpi-decision", "/api/kpi-exclusion") and method == "POST":
                    if not is_mgr:
                        return JsonResponse({"error": "Согласование доступно администратору"}, 403)
                    emp = self.employee_param(b.get("emp"))
                    month = self.month_param(b.get("month"))
                    code, kind, ref = (b.get(field) for field in ("code", "kind", "ref"))
                    if "value" not in b or not all(isinstance(key, str) and key for key in (code, kind, ref)):
                        raise BadRequest("Не указана запись KPI или решение")
                    employee = app.engine.employee(emp)
                    if not employee or employee.get("position") not in app.rules["positions"]:
                        raise BadRequest("Сотруднику не назначен KPI")
                    try:
                        with db_lock(), app.con:
                            kpi_deleted.update(app.engine,emp,month,code,kind,ref,b,me["login"],
                                               exclusion=path == "/api/kpi-exclusion")
                            if (b.get("return_audit") is True and kind in ("calls", "meetings", "kp")
                                    and (employee["position"], code) in (("tender", "base_development"),
                                                                         ("pm", "operational_activity"))):
                                return JsonResponse(app.activity_review_result(emp, month, code, kind))
                    except ValueError as exc:
                        raise BadRequest(str(exc)) from None
                    return JsonResponse({"ok": True})
                if path == "/api/client-approval" and method == "POST":
                    emp = self.employee_param(b.get("emp"))
                    month = self.month_param(b.get("month"))
                    if app.engine.employee(emp).get("position") != "tender_lead":
                        raise BadRequest("Согласование активных клиентов доступно для ведущего тендерного специалиста")
                    try:
                        manual.set_client_approval(app.con,emp,month,str(b.get("ref") or ""),b.get("value"),me["login"])
                        app.con.commit()
                    except ValueError as e:
                        raise BadRequest(str(e))
                    return JsonResponse({"ok":True})
                if path == "/api/lead-approval" and method == "POST":
                    emp = self.employee_param(b.get("emp"))
                    month = self.month_param(b.get("month"))
                    position = app.rules["positions"].get(app.engine.employee(emp).get("position"), {})
                    if not position or not any(i["code"] == "qualified_leads" for i in app.engine.items_for(position,month)):
                        raise BadRequest("Согласование доступно для KPI качества квалифицированных лидов")
                    try:
                        manual.set_lead_approval(app.con,emp,month,str(b.get("ref") or ""),b.get("value"),me["login"])
                        app.con.commit()
                    except ValueError as e:
                        raise BadRequest(str(e))
                    return JsonResponse({"ok":True})
                if path == "/api/call-feedback-reprocess" and method == "POST":
                    record = str(b.get("id") or "")
                    if not call_records.get(app.con, record):
                        return JsonResponse({"error": "Звонок не найден"}, 404)
                    if type(b.get("revision")) is not int:
                        raise BadRequest("Укажите версию замечания")
                    feedback = call_feedback.get(app.con, record, str(b.get("author") or ""))
                    if not feedback:
                        return JsonResponse({"error": "Замечание не найдено"}, 404)
                    if feedback["revision"] != b["revision"]:
                        return JsonResponse({"error": "Сотрудник изменил замечание; обновите список"}, 409)
                    try:
                        job = app.processing_jobs().create([record], force=True, feedback=feedback, author=me["login"],
                            model=b.get("model") or call_analysis.MODEL, effort=b.get("effort") or call_analysis.EFFORT,
                            run_at=b.get("run_at"), fast=b.get("fast",False))
                    except call_feedback.FeedbackConflict as exc:
                        return JsonResponse({"error": str(exc)}, 409)
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                    return JsonResponse({"ok": True, "job": job, "message": "Создана двухэтапная проверка замечания"})
                if path == "/api/call-feedback-review" and method == "POST":
                    try:
                        result = call_feedback.resolve(app.con, str(b.get("id") or ""), str(b.get("author") or ""),
                                                       b.get("revision"), b.get("note", ""), me["login"])
                        return JsonResponse({"feedback": result})
                    except call_feedback.FeedbackConflict as e:
                        return JsonResponse({"error": str(e)}, 409)
                    except ValueError as e:
                        raise BadRequest(str(e))
                if path == "/api/logistics-cargo-assessment" and method == "POST":
                    from . import logistics_cargo

                    emp, month = self.employee_param(b.get("emp")), self.month_param(b.get("month"))
                    if app.engine.employee(emp).get("position") != "logistics":
                        raise BadRequest("Оценка KPI 4 доступна для логиста")
                    try:
                        with db_lock(), app.con:
                            logistics_cargo.save(app.con, emp, month, b.get("criteria"), me["login"])
                            if "cargo_value" in b:
                                logistics_cargo.save_summary(app.con, emp, month, b.get("cargo_value"), b.get("comment"), me["login"])
                            manual.set_month_score(app.con, emp, month, "cargo_safety", b.get("score"), b.get("comment"), me["login"])
                    except (ValueError, TypeError) as exc:
                        raise BadRequest(str(exc)) from None
                    return JsonResponse({"ok": True})
                if path == "/api/hr-input" and method == "POST":
                    # Old tabs must not silently save a grade that the dashboard no longer uses.
                    raise BadRequest("Ручная оценка KPI HR отключена. Обновите страницу.")
                if path == "/api/month-score" and method == "POST":
                    emp, month = self.employee_param(b.get("emp")), self.month_param(b.get("month"))
                    criterion = b.get("criterion")
                    if not isinstance(criterion, str) or manual.MONTH_CRITERIA.get(criterion) != app.engine.employee(emp).get("position"):
                        raise BadRequest("Этот критерий недоступен для должности сотрудника")
                    if manual.MONTH_CRITERIA[criterion] == "marketing":
                        card = app.engine.compute(emp, month)
                        if "score" not in b or not any(criterion in item.get("manual", {}).get("criteria", [])
                                                       for item in card["items"]):
                            raise BadRequest("Нет доступной оценки маркетолога за этот месяц")
                    try:
                        with db_lock():
                            manual.set_month_score(app.con,emp,month,b.get("criterion"),b.get("score"),b.get("comment"),me["login"])
                            app.con.commit()
                    except (ValueError,TypeError) as exc:
                        raise BadRequest(str(exc)) from None
                    return JsonResponse({"ok":True})
                if path == "/api/score" and method == "POST":
                    score = b.get("score")
                    if score is not None:
                        score = self.number_param(score, 0, 100)
                    if (b.get("criterion") not in CRITERIA_TITLES or
                            manual.MONTH_CRITERIA.get(b.get("criterion")) == "marketing"):
                        raise BadRequest("Неизвестный критерий оценки")
                    self.employee_param(b.get("emp"))
                    self.week_param(b.get("week"))
                    with db_lock():
                        if score is None:
                            app.con.execute("DELETE FROM manual_scores WHERE emp=? AND week=? AND criterion=?",
                                            (b["emp"], b["week"], b["criterion"]))
                        else:
                            app.con.execute("INSERT OR REPLACE INTO manual_scores VALUES (?,?,?,?,?,?,datetime('now'))",
                                            (b["emp"], b["week"], b["criterion"], score, str(b.get("comment") or "")[:500],
                                             me["login"]))
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path == "/api/manual" and method == "POST":
                    with db_lock():
                        try:
                            emp = manual.set_value(app.con, b.get("table"), str(b.get("ref") or ""), b.get("field"),
                                                   b.get("value"), me["login"])
                            self.employee_param(emp)  # запись должна относиться к сотруднику из дашборда
                        except (ValueError, KeyError, BadRequest) as e:
                            app.con.rollback()
                            raise BadRequest(f"Не сохранено: {e}")
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path == "/api/penalty" and method == "POST":
                    emp, month = self.employee_param(b.get("emp")), self.month_param(b.get("month"))
                    with db_lock():
                        try:
                            if b.get("action") == "add":
                                manual.add_penalty(app.con, emp, b.get("dt"), b.get("amount"), b.get("reason"), me["login"])
                            elif b.get("action") == "delete":
                                manual.delete_penalty(app.con, emp, int(b.get("id") or 0))
                            elif b.get("action") == "check":
                                manual.set_penalty_check(app.con, emp, month, bool(b.get("checked")), me["login"])
                            else:
                                raise ValueError("неизвестное действие")
                        except ValueError as e:
                            app.con.rollback()
                            raise BadRequest(f"Не сохранено: {e}")
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path == "/api/plan" and method == "POST":
                    metric = b.get("metric", "gross_profit")
                    if metric not in PLAN_METRICS:
                        raise BadRequest("Неизвестный показатель плана")
                    row = (self.employee_param(b.get("emp")), self.month_param(b.get("month")), metric,
                           self.number_param(b.get("value")))
                    with db_lock():
                        app.con.execute("INSERT OR REPLACE INTO plans VALUES (?,?,?,?)", row)
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path == "/api/suppliers" and method == "GET":  # вкладка «Поставщики»: закупки и цены из 1С — только руководителю
                    today_ = dt.date.today()
                    date_from = self.date_param(q.get("date_from")) or today_.replace(month=1, day=1).isoformat()
                    date_to = self.date_param(q.get("date_to")) or today_.isoformat()
                    if q.get("refresh") or onec_suppliers.is_stale(app.con):  # открытие вкладки обновляет данные из 1С в фоне, если им больше часа
                        app.refresh_suppliers()
                    res = {"period": [date_from, date_to], "meta": onec_suppliers.meta(app.con), "refreshing": app.suppliers_busy.locked()}
                    if q.get("mode") == "requests":  # «Заявки поставщикам»: предложения из заявок в отдел снабжения
                        res["mode"] = "requests"
                        key = onec_suppliers.quote_find_partner(app.con, q.get("partner"), q.get("inn"))
                        if (q.get("partner") or q.get("inn")) and not key:
                            res["not_found"] = True
                        if key:
                            res.update(onec_suppliers.build_quotes(app.con, key, date_from, date_to, q.get("item") or None))
                        else:
                            res["list"] = onec_suppliers.quote_suppliers(app.con, date_from, date_to, q.get("not_bought") == "1", q.get("search"))
                        return JsonResponse(res)
                    key = onec_suppliers.find_partner(app.con, q.get("partner"), q.get("inn"))
                    if (q.get("partner") or q.get("inn")) and not key:
                        res["not_found"] = True  # поставщика нет в закупках 1С: страница покажет список, а не пустую карточку
                    if key:
                        res.update(onec_suppliers.build(app.con, key, date_from, date_to, q.get("item") or None))
                    else:
                        res["list"] = onec_suppliers.suppliers(app.con, date_from, date_to, q.get("search"))
                    return JsonResponse(res)
                if path == "/api/workload" and method == "GET":
                    portal = urlparse(portal_origin(app.config) or "").netloc
                    data = workload.build(app.con, app.config, viewer_logins=None if is_mgr else {e["login"] for e in people or [me]},
                                          portal=portal or None, dept_titles=app.rules.get("departments"),
                                          home=q.get("view") == "home")
                    if not is_mgr:
                        data.pop("configuration", None)
                    return JsonResponse(data)
                if path == "/api/workload-members" and method == "POST":
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только администратору"}, 403)
                    try:
                        workload.save_members(app.con, app.config, b.get("members"), me["login"])
                    except ValueError as error:
                        raise BadRequest(str(error)) from None
                    return JsonResponse({"ok": True})
                if path == "/api/money" and method == "GET":  # вкладка «Деньги» — только руководителю
                    st = money.settings(app.con)
                    stale = not st["synced_at"] or dt.datetime.fromisoformat(st["synced_at"]) < dt.datetime.now() - dt.timedelta(minutes=15)
                    if stale:  # открытие вкладки обновляет данные из 1С в фоне, если им больше 15 минут
                        app.refresh_money()
                    try:
                        data = money.build(app.con, date_from=self.date_param(q.get("date_from")),
                                           date_to=self.date_param(q.get("date_to")))
                    except ValueError as e:
                        raise BadRequest(str(e))
                    return JsonResponse({**data, "refreshing": app.money_busy.locked()})
                if path == "/api/money" and method == "POST":
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    with db_lock():
                        try:
                            act = b.get("action")
                            if act == "settings":
                                money.save_settings(app.con, b)
                            elif act == "item":
                                money.save_item(app.con, b, me["login"])
                            elif act == "delete":
                                money.delete_item(app.con, b.get("id"))
                            elif act == "override":
                                money.save_override(app.con, b.get("id"), b.get("plan"), b.get("approval"))
                            elif act == "refresh":
                                app.refresh_money()
                            elif act == "expect":
                                money.save_expect(app.con, b.get("id"), b.get("expected"))
                            else:
                                raise ValueError("неизвестное действие")
                        except (ValueError, KeyError, TypeError) as e:
                            app.con.rollback()
                            raise BadRequest(f"Не сохранено: {e}")
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path in ("/api/sales-object", "/api/sales-action") and method == "POST":  # реестр и действия панели ОП
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    obj = path == "/api/sales-object"
                    with db_lock():
                        try:
                            if b.get("action") == "delete":
                                (sales_panel.delete_object if obj else sales_panel.delete_action)(app.con, str(b.get("id") or ""))
                            elif obj:
                                sales_panel.save_object(app.con, b, app.sales_team(), me["login"])
                            else:
                                sales_panel.save_action(app.con, b, me["login"])
                        except (ValueError, KeyError) as e:
                            app.con.rollback()
                            raise BadRequest(f"Не сохранено: {e}")
                        app.con.commit()
                    return JsonResponse({"ok": True})
                if path == "/api/calls-job-cancel" and method == "POST":
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    try:
                        row = app.processing_jobs().cancel(str(b.get("id") or ""))
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                    return JsonResponse({"ok": True, "job": row})
                if path == "/api/calls-process" and method == "POST":  # обработать звонок / «всё» / последние N из текущего списка
                    if not is_mgr:
                        return JsonResponse({"error": "Доступно только руководителю"}, 403)
                    if "reprocess" in b and type(b["reprocess"]) is not bool:
                        raise BadRequest("Выберите, обрабатывать ли готовые разборы повторно")
                    batch = not bool(b.get("id"))
                    skip_processed = False
                    if b.get("id"):
                        if not call_records.get(app.con, str(b["id"])):
                            return JsonResponse({"error": "Звонок не найден"}, 404)
                        ids, force = [str(b["id"])], True  # один звонок — всегда заново
                    elif b.get("ids"):
                        if not isinstance(b["ids"], list) or len(b["ids"]) > 10000:
                            raise BadRequest("Выберите от 1 до 10 000 звонков")
                        ids = list(dict.fromkeys(str(i) for i in b["ids"]))
                        if not all(call_records.get(app.con, i) for i in ids):
                            return JsonResponse({"error": "Звонок не найден"}, 404)
                        force = True
                    else:
                        mode = b.get("mode")
                        if mode not in ("all", "last", "range"):
                            raise BadRequest("Ожидается mode: all, last или range")
                        date_from, date_to = self.date_param(q.get("date_from")), self.date_param(q.get("date_to"))
                        if mode == "range":  # любой период из меню, независимо от периода и сделки на странице
                            date_from, date_to = self.date_param(b.get("date_from")), self.date_param(b.get("date_to"))
                            if not (date_from and date_to):
                                raise BadRequest("Укажите период")
                            q = {**q, "deal": None}
                        elif not (date_from or date_to) and not q.get("all"):
                            first, last = month_bounds(month)
                            date_from, date_to = first.isoformat(), last.isoformat()
                        with app.lock:
                            rows = app.calls(me, is_mgr, q, date_from, date_to)["calls"]
                        rows = [r for r in rows if r["audio"] == "ready"]  # от новых к старым
                        if mode == "last":
                            n = int(b.get("n") or 0)
                            if n not in (20, 50, 100):
                                raise BadRequest("Ожидается 20, 50 или 100")
                            rows = rows[:n]
                        ids, force = [r["id"] for r in rows], False
                    model, effort = b.get("model") or call_analysis.MODEL, b.get("effort") or call_analysis.EFFORT
                    try:
                        call_analysis.validate_selection(model, effort)
                        call_analysis.validate_fast(b.get("fast", False))
                    except ValueError as exc:
                        raise BadRequest(str(exc)) from None
                    if batch:
                        with app.lock:
                            pending = call_analysis.todo(app.con, ids, accept_old=True)
                        processed = len(ids) - len(pending)
                        if processed and "reprocess" not in b:
                            return JsonResponse({"needs_choice": True, "ids": ids, "total": len(ids),
                                                 "processed": processed, "pending": len(pending)})
                        force = b.get("reprocess", False)
                        skip_processed = not force
                        if skip_processed:
                            ids = list(pending)
                        if not ids:
                            return JsonResponse({"ok": True, "job": None, "message": "Выбранные звонки уже обработаны"})
                    try:
                        row = app.processing_jobs().create(ids, force, model, effort,
                                                           run_at=b.get("run_at"), author=me["login"], fast=b.get("fast",False),
                                                           skip_processed=skip_processed)
                    except ValueError as exc:
                        raise BadRequest(str(exc))
                    return JsonResponse({"ok": True, "job": row, "message": "Задача создана: " + str(row["total"]) + " звонков"})
                if path == "/api/call-secretary" and method == "POST":  # отметка руководителя «секретарь» к звонку
                    if not call_records.get(app.con, str(b.get("id") or "")):
                        return JsonResponse({"error": "Звонок не найден"}, 404)
                    v = b.get("value")
                    if v not in (None, 0, 1, True, False):
                        raise BadRequest("Ожидается 1, 0 или null")
                    call_analysis.set_secretary(app.con, b["id"], None if v is None else int(v), me["login"])
                    return JsonResponse({"ok": True})
                if path == "/api/baseline" and method == "POST":
                    if b.get("metric", "conversion_last_year") != "conversion_last_year":
                        raise BadRequest("Неизвестный показатель")
                    row = (self.employee_param(b.get("emp")), "conversion_last_year", self.number_param(b.get("value"), 0, 1))
                    with db_lock():
                        app.con.execute("INSERT OR REPLACE INTO baselines VALUES (?,?,?)", row)
                        app.con.commit()
                    return JsonResponse({"ok": True})
            if path == "/api/sync" and method == "POST":
                return JsonResponse(sync.start_background(app.con, app.config))
            if path == "/api/sync":  # ход синхронизации; когда закончилась — итог последней
                journal = q.get("journal") == "1"
                with app.lock:
                    if journal:
                        current = app.session_user(self.token())
                        if not current or current.get("role") != "manager":
                            return JsonResponse({"error":"Журнал доступен только администратору."},403)
                        history = sync.history(app.con)
                        last = history[0] if history else None
                    else:
                        last = app.last_sync(is_mgr)
                    progress = sync.progress(journal=journal)
                if journal:
                    progress["history"] = history
                if not is_mgr:
                    progress.pop("step", None)
                return JsonResponse({**progress, "last_sync": last})
            return JsonResponse({"error": "Не найдено"}, 404)
        except BadRequest as e:
            self.close_connection = True
            return JsonResponse({"error": str(e)}, e.code)
        except Exception:  # noqa
            traceback.print_exc()
            return JsonResponse({"error": "Ошибка сервера"}, 500)
        finally:
            stack.close()


class DashboardHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.allow_reuse_port = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve():
    app = App()
    Handler.app = app
    cfg = app.config
    # демо-база, созданная до появления воронок сделок и лидов, пересоздаётся
    demo_outdated = cfg.get("mode", "demo") == "demo" and not app.con.execute(
        "SELECT COUNT(*) FROM crm_deals WHERE entity = 'lead'").fetchone()[0]
    if not sync.last_sync(app.con) or demo_outdated:
        print("Первая синхронизация…")
        print(sync.run(app.con, cfg)["message"])
    if cfg.get("mode", "demo") == "demo":
        have = {r["login"] for r in app.con.execute("SELECT login FROM users")}
        for e in cfg["employees"]:
            if e["login"] not in have:
                set_password(app.con, e["login"], "demo")
        print("Демо-режим: у всех пользователей без пароля установлен пароль demo")
    host = cfg.get("server", {}).get("host", "0.0.0.0")
    port = int(cfg.get("server", {}).get("port", 8080))
    try:
        httpd = DashboardHTTPServer((host, port), Handler)
    except OSError as e:
        print(f"Не удалось занять порт {port}: {e}. Возможно, дашборд уже запущен в другом окне "
              f"или порт занят другой программой — поменяйте server.port в config.json.")
        return
    app.gpt_service()  # восстановить прерванные чаты только после успешной привязки порта
    app.processing_jobs().start()
    bot = app.bitrix_bot_service()
    from .telegram_bot import Telegram
    bot.telegram = Telegram(bot)
    threading.Thread(target=bot.telegram.run, daemon=True, name="telegram-ttkgpt").start()
    bot.start()
    sync.start_scheduler(app.con, cfg)  # только процесс, успешно занявший порт, запускает автообновления
    if app.hh:
        app.hh.start_hourly(app)
    mail_stop = workmail.start(cfg, app.con)
    from . import sellbird_clients
    client_directory = sellbird_clients.install(app)
    from . import sellbird_registration
    try:
        app.sellbird_registration = sellbird_registration.install(app)
        if app.sellbird_registration:
            print("Sellbird registration ready", flush=True)
    except Exception as exc:
        app.sellbird_registration = None
        print("Sellbird registration unavailable",type(exc).__name__,flush=True)
    url = f"http://localhost:{port}"
    print(f"Дашборд KPI работает: {url}  (Ctrl+C или закрытие окна — остановить)")
    if cfg.get("server", {}).get("open_browser", True):
        import webbrowser
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    finally:
        bot.telegram.stop.set()
        if app.sellbird_registration:
            app.sellbird_registration.close()
        if client_directory:
            client_directory.stop()
        if app.hh:
            app.hh.stop_hourly()
        mail_stop.set()
        bot.stop()
        httpd.server_close()

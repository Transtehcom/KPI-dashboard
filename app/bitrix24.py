"""Загрузка данных из Битрикс24 через входящий вебхук (REST API) и нормализация в таблицы дашборда."""
import datetime as dt
import json
import re
import time
import urllib.parse
import urllib.request

from .common import parse_date
from .client_qualification import qualify_client
from . import tender_followups
from .crm_directions import normalize_tags
from .crm_activities import (activity_bindings, activity_datetime, activity_deadline, call_binding, followup_activity,
                             is_crm_task, is_next_step_for_call, is_todo_or_task, planned_activity)

OWNER_TYPES = {"LEAD": 1, "DEAL": 2, "CONTACT": 3, "COMPANY": 4}

# встречу ставят универсальным «Делом» — узнаём её по теме: встреча, переговоры, ВКС/ЗВКС, видеоконференция, визит, выезд…
MEETING_RE = (r"встре[чт]|переговор|\bз?вкс|видео\W?(конф|связ|звон|встреч)|конференц|\bвизит|\bвыезд|\bприезд"
              r"|^\s*посещение\s+(?!(?:сайта?|портала?|страницы|веб[- ]?сайта?)\b)\S"
              r"|\bzoom\b|\bзум\b|телемост|\bteams\b|контур\W?толк|\bmeet\b")
# …но не дело-напоминание «назначить/согласовать/перенести встречу»
MEETING_NOT_RE = (r"\b(назначить|назначь|договориться|договорись|согласовать|перенести|перенос|запланировать"
                  r"|организовать|подготовить|подготовиться|подтвердить|пригласить|отправить|напомнить)\b")


def is_meeting(activity, cfg=None):
    """Тип «Встреча» или дело/задача из карточки CRM с подходящей темой."""
    if str(activity.get("TYPE_ID")) == "1":
        return True
    if not is_todo_or_task(activity):
        return False
    cfg = cfg or {}
    subj = activity.get("SUBJECT") or ""
    return bool(re.search(cfg.get("meeting_regex") or MEETING_RE, subj, re.I)) and \
        not re.search(cfg.get("meeting_exclude_regex") or MEETING_NOT_RE, subj, re.I)


class B24Error(Exception):
    pass


def order_key(num):
    """Номер заказа клиента 1С для сопоставления: «00ЦБ-000067», «ЦБ-67» и «67» дают одно и то же — 67."""
    m = re.search(r"(\d+)\s*$", str(num or "").strip())
    return str(int(m.group(1))) if m else None


class Bitrix24:
    def __init__(self, cfg, log=print, *, opener=None):
        self.opener = opener
        self.cfg = cfg
        self.url = cfg["webhook"].rstrip("/") + "/"
        self.log = log
        self.f = cfg.get("fields", {})

    # ---------- транспорт
    def call(self, method, params=None):
        data = json.dumps(params or {}).encode("utf-8")
        req = urllib.request.Request(self.url + method + ".json", data=data,
                                     headers={"Content-Type": "application/json"})
        attempts = max(1, min(5, int(self.cfg.get("request_attempts", 5))))
        for attempt in range(attempts):
            try:
                open_request = self.opener.open if self.opener is not None else urllib.request.urlopen
                with open_request(req, timeout=self.cfg.get("request_timeout_seconds",60)) as r:
                    limit=self.cfg.get("response_limit_bytes")
                    body=r.read(limit+1) if limit is not None else r.read()
                    if limit is not None and len(body)>limit:
                        raise B24Error("Ответ Б24 превышает допустимый размер")
                    res = json.loads(body.decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "ignore")
                if "QUERY_LIMIT_EXCEEDED" in body and attempt < attempts - 1:
                    time.sleep(2 + attempt * 2)
                    continue
                raise B24Error(f"{method}: HTTP {e.code} {body[:300]}")
            except OSError as e:  # таймаут SSL-рукопожатия, обрыв соединения: портал иногда отвечает не с первого раза
                if attempt < attempts - 1:
                    time.sleep(5 + attempt * 5)
                    continue
                raise B24Error(f"{method}: нет связи с порталом ({e})")
        if "error" in res:
            raise B24Error(f"{method}: {res.get('error')} {res.get('error_description', '')}")
        time.sleep(0.4)  # лимит Б24 — около 2 запросов в секунду
        return res

    def list_all(self, method, params, key=None):
        """Постраничная выборка (по 50 записей)."""
        out, start = [], 0
        while True:
            res = self.call(method, {**params, "start": start})
            chunk = res.get("result", [])
            if key:
                chunk = chunk.get(key, [])
            out.extend(chunk)
            if "next" not in res:
                return out
            start = res["next"]

    def batch(self, cmds):
        """Пакет команд по 50 за запрос: {ключ: (метод, параметры)} → ({ключ: результат}, {ключ: ошибка}).
        Параметры — плоские (id=…), как в строке запроса."""
        items, results, errors = list(cmds.items()), {}, {}
        for i in range(0, len(items), 50):
            chunk = {k: f"{m}?{urllib.parse.urlencode(p)}" for k, (m, p) in items[i:i + 50]}
            res = self.call("batch", {"halt": 0, "cmd": chunk}).get("result", {})
            results.update(res.get("result") or {})
            errors.update(res.get("result_error") or {})
        return results, errors

    def by_ids(self, method, ids, select):
        ids = list({int(i) for i in ids if i})
        out = {}
        for i in range(0, len(ids), 50):
            for r in self.list_all(method, {"filter": {"ID": ids[i:i + 50]}, "select": select}):
                out[str(r["ID"])] = r
        return out

    def fetch_recordings(self, employees, day):
        """Read recordings for one calendar day in UTC+5 without loading KPI datasets."""
        if not employees:
            return []
        timezone = dt.timezone(dt.timedelta(hours=5))
        first = dt.datetime.combine(day, dt.time(), timezone)
        last = first + dt.timedelta(days=1)
        calls = self.list_all("voximplant.statistic.get", {
            "FILTER": {">=CALL_START_DATE": first.isoformat(), "<CALL_START_DATE": last.isoformat(),
                       "PORTAL_USER_ID": sorted(employees)}, "SORT": "CALL_START_DATE", "ORDER": "ASC"})
        rows = []
        for call in calls:
            started = dt.datetime.fromisoformat(str(call["CALL_START_DATE"]).replace("Z", "+00:00"))
            started = started.replace(tzinfo=timezone) if started.tzinfo is None else started.astimezone(timezone)
            login = employees.get(int(call.get("PORTAL_USER_ID") or 0))
            if not (login and first <= started < last and (call.get("RECORD_FILE_ID") or call.get("CALL_RECORD_URL"))):
                continue
            kind, identity = call.get("CRM_ENTITY_TYPE"), str(call.get("CRM_ENTITY_ID") or "")
            reference = f"{kind}:{identity}" if kind in OWNER_TYPES and identity else None
            rows.append({"id": "call" + str(call["ID"]), "call_id": call.get("CALL_ID"), "emp": login,
                         "dt": started.replace(tzinfo=None).isoformat(timespec="seconds"),
                         "direction": "out" if str(call.get("CALL_TYPE")) == "1" else "in",
                         "duration": int(call.get("CALL_DURATION") or 0), "phone": call.get("PHONE_NUMBER"),
                         "crm_entity": reference, "client_ref": reference, "client": "",
                         "crm_activity_id": str(call.get("CRM_ACTIVITY_ID") or "") or None,
                         "record_file_id": str(call.get("RECORD_FILE_ID") or "") or None,
                         "record_url": call.get("CALL_RECORD_URL") or None})
        for kind in OWNER_TYPES:
            prefix = kind + ":"
            related = [row for row in rows if (row["crm_entity"] or "").startswith(prefix)]
            if not related:
                continue
            entities = self.by_ids("crm." + kind.lower() + ".list",
                                   [row["crm_entity"].split(":", 1)[1] for row in related],
                                   ["ID", "NAME", "LAST_NAME", "COMPANY_ID"] if kind == "CONTACT" else ["ID", "TITLE"])
            companies = self.by_ids("crm.company.list", [entity.get("COMPANY_ID") for entity in entities.values()],
                                    ["ID", "TITLE"]) if kind == "CONTACT" else {}
            for row in related:
                entity = entities.get(row["crm_entity"].split(":", 1)[1], {})
                row["client"] = entity.get("TITLE") or " ".join(filter(None, [entity.get("NAME"), entity.get("LAST_NAME")]))
                company = companies.get(str(entity.get("COMPANY_ID")), {})
                if company.get("TITLE"):
                    row["client"] = company["TITLE"]
                    row["client_ref"] = "COMPANY:" + str(entity["COMPANY_ID"])
        return rows

    # ---------- утилиты
    @staticmethod
    def flag(v):
        if v is None or v is False:
            return 0
        if isinstance(v, (list, dict)):
            return int(bool(v))
        s = str(v).strip().lower()
        return 0 if s in ("", "n", "0", "нет", "false", "none") else 1

    @staticmethod
    def yes(v):
        """«Да» в поле: галочка Да/Нет или строка «да/нет» (засчитывается только ответ, начинающийся с «да»)."""
        if isinstance(v, bool) or v in (None, "", "Y", "N", 0, 1, "0", "1"):
            return Bitrix24.flag(v)
        s = re.sub(r"[^\wё+]", "", str(v).strip().lower())
        return int(s.startswith("да") or s in ("yes", "y", "+", "выявлена"))

    @staticmethod
    def next_step_activity(a, call_activity_id):
        """Любое дело, кроме самого звонка и повторного звонка."""
        return str(a.get("ID")) != str(call_activity_id) and followup_activity(a)

    def next_step_index(self, activities, calls, include_completed=False):
        """Read explicit bindings for open dated non-call plans, including old plans."""
        candidates = {str(a["ID"]): a for a in activities
                      if (followup_activity(a) and str(a.get("COMPLETED") or "").upper() == "N" and activity_deadline(a))
                      or (include_completed and tender_followups.assigned_activity(a))}
        if not candidates:
            return {}
        bindings, errors = self.batch({"binding" + aid: ("crm.activity.binding.list", {"activityId": aid})
                                       for aid in candidates})
        if errors or any("binding" + aid not in bindings for aid in candidates):
            raise B24Error("Не удалось прочитать CRM-привязки следующих шагов; расчёт KPI не обновлён")
        index = {}
        for aid, activity in candidates.items():
            row = {**activity, "BINDINGS": bindings["binding" + aid]}
            for owner in activity_bindings(row):
                index.setdefault(owner, []).append(row)
        return index

    def fetch_followups(self, date_from):
        rows = self.list_all("crm.activity.list", {
            "filter": {">=CREATED": date_from.isoformat(), "TYPE_ID": [1, 3, 6]},
            "select": ["ID", "OWNER_TYPE_ID", "OWNER_ID", "TYPE_ID", "PROVIDER_ID", "SUBJECT", "CREATED",
                       "COMPLETED", "DEADLINE", "START_TIME"], "order": {"ID": "ASC"}})
        index = self.next_step_index(rows, [], include_completed=True)
        return self.followup_rows(index)

    @staticmethod
    def followup_rows(index):
        rows = {str(row["ID"]): row for group in index.values() for row in group
                if tender_followups.assigned_activity(row)}
        return [tender_followups.normalize(row) for row in rows.values()]

    @staticmethod
    def lpr(v):
        """Поле «ЛПР» заполнено по существу: прочерк, точка, «+», «нет» и подсказка поля «ФИО лица» не считаются."""
        if isinstance(v, str) and v.strip().lower().strip(" .-—–_+") in ("", "фио лица", "фио", "ф.и.о. лица", "ф.и.о"):
            return 0
        return Bitrix24.flag(v)

    @staticmethod
    def filled(v):
        """Текст по существу: пустое поле, прочерк или «нет» не считаются заполнением (поле может быть обязательным)."""
        s = str(v or "").strip().lower().strip(" .-—–_")
        return int(bool(s) and s not in ("нет", "no", "0", "не знаю"))

    @staticmethod
    def num(v):
        """Число из поля Б24 (поле типа «Деньги» приходит как «100000|RUB»)."""
        if v in (None, "", False):
            return None
        try:
            return float(str(v).split("|")[0].replace(" ", "").replace(",", "."))
        except ValueError:
            return None

    @staticmethod
    def iso(v):
        if not v:
            return None
        return str(v)[:19]

    # ---------- сбор
    def fetch_clients(self, employees):
        metadata = self.call("crm.company.fields").get("result") or {}
        resolved = []
        for key, labels in (("company_need", ("Потребность выявлена", "Потребность выявлена (да/нет)")),
                            ("company_strategy", ("Стратегия",)),
                            ("company_strategy_dates", ("Дата реализации стратегии",))):
            code = self.f.get(key)
            if code not in metadata:
                wanted = {label.casefold() for label in labels}
                code = next((name for name, field in metadata.items() if name.startswith("UF_") and
                             wanted & {str(field.get(label) or "").strip().casefold()
                                       for label in ("formLabel", "listLabel", "title")}), None)
            if not code:
                raise B24Error(f"Не найдено поле компании «{labels[0]}» для KPI активных клиентов")
            resolved.append(code)
        rows = self.list_all("crm.company.list", {"filter": {"ASSIGNED_BY_ID": [int(uid) for uid in employees]},
                             "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "DATE_MODIFY"] + resolved})
        out = []
        for company in rows:
            owner = employees.get(int(company.get("ASSIGNED_BY_ID") or 0))
            if owner:
                out.append({"id": "co" + str(company["ID"]), "emp": owner, "name": company.get("TITLE"),
                            "updated": str(company.get("DATE_MODIFY"))[:19],
                            **qualify_client(*(company.get(code) for code in resolved))})
        return out

    def fetch(self, employees, date_from, record_employees=None, followup_from=None, call_params=None):
        """employees: {b24_user_id: login} — сотрудники с KPI. record_employees — те, чьи записи звонков нужны
        разделу «Звонки» (все сотрудники с ID в Б24; по умолчанию — employees). Возвращает словарь таблица → строки."""
        uids = [int(u) for u in employees]
        emp = lambda uid: employees.get(int(uid)) if uid not in (None, "") else None
        record_employees = record_employees or employees
        rec_emp = lambda uid: record_employees.get(int(uid)) if uid not in (None, "") else None
        df = date_from.isoformat()
        df_long = (date_from - dt.timedelta(days=150)).isoformat()
        out = {}

        # активности CRM (встречи, следующие шаги)
        self.log("Б24: дела CRM")
        acts = self.list_all("crm.activity.list", {
            "filter": {">=CREATED": df},
            "select": ["ID", "OWNER_TYPE_ID", "OWNER_ID", "TYPE_ID", "PROVIDER_ID", "DIRECTION", "CREATED", "START_TIME", "DEADLINE",
                       "END_TIME", "COMPLETED", "SUBJECT", "DESCRIPTION", "RESPONSIBLE_ID", "STORAGE_ELEMENT_IDS", "FILES",
                       "LAST_UPDATED", "ASSOCIATED_ENTITY_ID"],
            "order": {"ID": "ASC"}})
        # звонки (телефония): исходящие и входящие; в KPI учитываются оба направления
        self.log("Б24: звонки")
        calls = self.list_all("voximplant.statistic.get", {
            "FILTER": {">=CALL_START_DATE": df, "PORTAL_USER_ID": sorted(set(uids) | {int(u) for u in record_employees})},
            "SORT": "CALL_START_DATE", "ORDER": "ASC"})
        # Open plans can predate the synchronization window and the call itself.
        open_acts = self.list_all("crm.activity.list", {
            "filter": {"COMPLETED": "N"},
            "select": ["ID", "OWNER_TYPE_ID", "OWNER_ID", "TYPE_ID", "PROVIDER_ID", "SUBJECT",
                       "COMPLETED", "DEADLINE", "START_TIME", "CREATED"], "order": {"ID": "ASC"}})
        historical_plans = []
        if followup_from and followup_from < date_from:
            historical_plans = self.list_all("crm.activity.list", {
                "filter": {">=CREATED": followup_from.isoformat(), "<CREATED": df, "TYPE_ID": [1, 3, 6]},
                "select": ["ID", "OWNER_TYPE_ID", "OWNER_ID", "TYPE_ID", "PROVIDER_ID", "SUBJECT", "CREATED",
                           "COMPLETED", "DEADLINE", "START_TIME"], "order": {"ID": "ASC"}})
        all_activities = {str(a["ID"]): a for a in [*open_acts, *historical_plans, *acts]}
        by_owner = self.next_step_index(all_activities.values(), calls, include_completed=True)
        out["crm_followups"] = self.followup_rows(by_owner)
        # к чему привязаны звонки и встречи: контакт, компания или лид
        bound = {"CONTACT": set(), "COMPANY": set(), "LEAD": set(), "DEAL": set()}
        for c in calls:
            if c.get("CRM_ENTITY_TYPE") in bound and c.get("CRM_ENTITY_ID"):
                bound[c["CRM_ENTITY_TYPE"]].add(str(c["CRM_ENTITY_ID"]))
        type_names = {v: k for k, v in OWNER_TYPES.items()}
        for a in acts:
            t = type_names.get(int(a.get("OWNER_TYPE_ID") or 0))
            if t in bound and a.get("OWNER_ID"):
                bound[t].add(str(a["OWNER_ID"]))

        # информация о ЛПР у контакта: одно поле или список (галочка «ЛПР» и/или строка «ЛПР (ФИО)») — достаточно любого
        lpr_fields = self.f.get("contact_is_lpr") or []
        lpr_fields = [lpr_fields] if isinstance(lpr_fields, str) else list(lpr_fields)
        lead_lpr_field = self.f.get("lead_lpr")
        company_lpr_field = self.f.get("company_lpr")  # если задано, ЛПР определяется только по полю компании (поля контакта и лида не учитываются)
        if company_lpr_field:
            lpr_fields, lead_lpr_field = [], None
        contact_select = ["ID", "NAME", "LAST_NAME", "POST", "COMPANY_ID"] + lpr_fields
        contacts = self.by_ids("crm.contact.list", bound["CONTACT"], contact_select)
        leads_of_calls = self.by_ids("crm.lead.list", bound["LEAD"],
                                     ["ID", "TITLE", "COMPANY_ID"] + ([lead_lpr_field] if lead_lpr_field else []))
        deals_of_calls = self.by_ids("crm.deal.list", bound["DEAL"], ["ID", "TITLE", "COMPANY_ID"])
        companies_of_calls = self.by_ids("crm.company.list",
                                         bound["COMPANY"] | {str(c["COMPANY_ID"]) for c in contacts.values() if c.get("COMPANY_ID")} |
                                         {str(l["COMPANY_ID"]) for l in leads_of_calls.values() if l.get("COMPANY_ID")} |
                                         {str(d["COMPANY_ID"]) for d in deals_of_calls.values() if d.get("COMPANY_ID")},
                                         ["ID", "TITLE"] + ([company_lpr_field] if company_lpr_field else []))
        secr = [s.lower() for s in self.cfg.get("secretary_posts", [])]
        company_has_lpr = set()

        def contact_flags(c):
            if not c:
                return 0, 0
            post = (c.get("POST") or "").lower()
            is_secr = int(any(s in post for s in secr))
            if company_lpr_field:
                return int(str(c.get("COMPANY_ID")) in company_has_lpr), is_secr
            is_lpr = int(any(self.lpr(c.get(f)) for f in lpr_fields)) if lpr_fields else int(bool(post) and not is_secr)
            return is_lpr, is_secr

        # компании, у которых в CRM уже есть ЛПР: звонок по такой компании даёт «информацию об ЛПР»
        company_ids = sorted(bound["COMPANY"], key=int)
        if company_lpr_field:
            company_has_lpr = {i for i, c in companies_of_calls.items() if self.lpr(c.get(company_lpr_field))}
            company_ids = []
        for i in range(0, len(company_ids), 50):
            for c in self.list_all("crm.contact.list", {"filter": {"COMPANY_ID": company_ids[i:i + 50]},
                                                        "select": contact_select}):
                if contact_flags(c)[0]:
                    company_has_lpr.add(str(c.get("COMPANY_ID")))
            if lead_lpr_field:  # и лиды компании с заполненным полем «ЛПР»: звонок на компанию, а не на сам лид
                for ld in self.list_all("crm.lead.list", {"filter": {"COMPANY_ID": company_ids[i:i + 50]},
                                                         "select": ["ID", "COMPANY_ID", lead_lpr_field]}):
                    if self.lpr(ld.get(lead_lpr_field)):
                        company_has_lpr.add(str(ld.get("COMPANY_ID")))

        def entity_info(etype, eid):
            """(есть ЛПР, секретарь, название клиента) для сущности CRM, к которой привязан звонок или встреча."""
            eid = str(eid)
            if etype == "CONTACT":
                c = contacts.get(eid)
                if not c:
                    return 0, 0, ""
                name = companies_of_calls.get(str(c.get("COMPANY_ID")), {}).get("TITLE") or \
                    " ".join(x for x in (c.get("NAME"), c.get("LAST_NAME")) if x)
                return (*contact_flags(c), name)
            if etype == "COMPANY":
                return int(eid in company_has_lpr), 0, companies_of_calls.get(eid, {}).get("TITLE", "")
            if etype == "LEAD":
                ld = leads_of_calls.get(eid, {})
                if company_lpr_field:
                    return int(str(ld.get("COMPANY_ID")) in company_has_lpr), 0, ld.get("TITLE", "")
                return (self.lpr(ld.get(lead_lpr_field)) if lead_lpr_field else 0), 0, ld.get("TITLE", "")
            return 0, 0, ""

        rows, records = [], []
        def client_reference(etype, eid):
            if etype == "CONTACT":
                contact_row = contacts.get(str(eid), {})
                company = str(contact_row.get("COMPANY_ID") or "")
                return "COMPANY:" + company if companies_of_calls.get(company, {}).get("TITLE") else "CONTACT:" + str(eid)
            return f"{etype}:{eid}" if etype in ("COMPANY", "LEAD") else None
        for c in calls:
            login, rec_login = emp(c.get("PORTAL_USER_ID")), rec_emp(c.get("PORTAL_USER_ID"))
            if not (login or rec_login):
                continue
            start = str(c.get("CALL_START_DATE"))[:19]
            direction = "out" if str(c.get("CALL_TYPE")) == "1" else "in"  # 2 — входящий, 3 — с переадресацией, 4 — обратный
            is_lpr, is_secr, client = entity_info(c.get("CRM_ENTITY_TYPE"), c.get("CRM_ENTITY_ID"))
            contact = f"{c['CRM_ENTITY_TYPE']}:{c['CRM_ENTITY_ID']}" if c.get("CRM_ENTITY_ID") \
                else "tel:" + str(c.get("PHONE_NUMBER") or c["ID"])
            # запись разговора: копия на Диске Б24 (RECORD_FILE_ID) или ссылка на АТС (CALL_RECORD_URL) — для раздела «Звонки»
            if rec_login and (c.get("RECORD_FILE_ID") or c.get("CALL_RECORD_URL")):
                records.append({"id": "call" + str(c["ID"]), "call_id": c.get("CALL_ID"), "emp": rec_login, "dt": start,
                                "direction": direction, "duration": int(c.get("CALL_DURATION") or 0),
                                "phone": c.get("PHONE_NUMBER"), "crm_entity": contact if c.get("CRM_ENTITY_ID") else None,
                                "client_ref": client_reference(c.get("CRM_ENTITY_TYPE"), c.get("CRM_ENTITY_ID")),
                                "client": client, "crm_activity_id": str(c.get("CRM_ACTIVITY_ID") or "") or None,
                                "record_file_id": str(c.get("RECORD_FILE_ID") or "") or None,
                                "record_url": c.get("CALL_RECORD_URL") or None})
            if not login:  # звонки сотрудника без KPI — только записи, в KPI не идут
                continue
            etype, eid = c.get("CRM_ENTITY_TYPE"), str(c.get("CRM_ENTITY_ID") or "")
            related = {"CONTACT": contacts, "LEAD": leads_of_calls, "DEAL": deals_of_calls}
            company_id = eid if etype == "COMPANY" else str(related.get(etype, {}).get(eid, {}).get("COMPANY_ID") or "")
            # Параметры действуют на дату звонка. Данные встреч и лидов обрабатываются отдельно.
            params = call_params(login, start[:7]) if call_params else {}
            if not params.get("require_lpr", True):
                is_lpr = None
            nxt = step_deadline = None
            if params.get("require_next_step", True):
                company_call = {**c, "CRM_ENTITY_TYPE": "COMPANY", "CRM_ENTITY_ID": company_id}
                steps = [a for a in by_owner.get((4, company_id), []) if is_next_step_for_call(a, company_call)]
                step_deadline = max((activity_deadline(a) for a in steps), default=None)
                nxt = int(bool(step_deadline))
            # с кем разговор (contact): сущность CRM, а если звонок не привязан — номер телефона
            rows.append({"id": "call" + str(c["ID"]), "emp": login, "dt": start, "kind": "call", "direction": direction,
                         "duration": int(c.get("CALL_DURATION") or 0), "is_lpr": is_lpr, "secretary": is_secr,
                         "next_step": nxt, "next_step_deadline": step_deadline.isoformat() if step_deadline else None, "status": "done", "subject": "", "client": client, "contact": contact,
                         "client_ref": client_reference(c.get("CRM_ENTITY_TYPE"), c.get("CRM_ENTITY_ID")),
                         "company_id": company_id,
                         "call_started_at": activity_datetime(c.get("CALL_START_DATE")).isoformat(),
                         "crm_activity_id": str(c.get("CRM_ACTIVITY_ID") or "") or None})
        out["call_records"] = records
        meeting_calendar = self._meeting_calendar_files(df, include_description=True)
        meetings = [a for a in acts if emp(a.get("RESPONSIBLE_ID")) and is_meeting(a, self.cfg)]
        task_ids = sorted({str(a["ASSOCIATED_ENTITY_ID"]) for a in meetings
                           if is_crm_task(a) and a.get("ASSOCIATED_ENTITY_ID")})
        meeting_tasks = {}
        for i in range(0, len(task_ids), 50):
            tasks = self.list_all("tasks.task.list", {"filter": {"ID": task_ids[i:i + 50]},
                "select": ["ID", "DESCRIPTION", "UF_TASK_WEBDAV_FILES", "START_DATE_PLAN", "DATE_START",
                           "CLOSED_DATE", "DEADLINE", "STATUS"]}, key="tasks")
            meeting_tasks.update((str(t["id"]), t) for t in tasks)
        for a in meetings:
            login = emp(a.get("RESPONSIBLE_ID"))
            etype = type_names.get(int(a.get("OWNER_TYPE_ID") or 0))
            is_lpr, _, client = entity_info(etype, a["OWNER_ID"])
            if etype not in ("CONTACT", "LEAD"):
                is_lpr = 1  # встреча по сделке или компании
            rows.append(self.meeting_row(a, login, etype, is_lpr, client,
                                         client_reference(etype, a["OWNER_ID"]), meeting_calendar,
                                         meeting_tasks.get(str(a.get("ASSOCIATED_ENTITY_ID"))) if is_crm_task(a) else None))
        out["activities"] = rows

        # исходящие письма с КП и вложением в карточках сделок — подтверждение отправки КП (ПМ, KPI 4)
        kw = [k.lower() for k in self.cfg.get("kp_email_keywords", [])]
        letters = []
        for a in acts:
            if str(a.get("TYPE_ID")) != "4" or str(a.get("DIRECTION")) != "2" or str(a.get("OWNER_TYPE_ID")) != "2":
                continue  # 4 — e-mail, 2 — исходящее, 2 — сделка
            text = f"{a.get('SUBJECT') or ''} {a.get('DESCRIPTION') or ''}".lower()
            if kw and not any(k in text for k in kw):
                continue
            login = emp(a.get("RESPONSIBLE_ID"))
            if not login or not (a.get("STORAGE_ELEMENT_IDS") or a.get("FILES")):
                continue
            letters.append({"id": "mail" + str(a["ID"]), "emp": login, "dt": self.iso(a.get("START_TIME") or a.get("CREATED")),
                            "deal": str(a["OWNER_ID"]), "subject": a.get("SUBJECT")})
        out["kp_letters"] = letters

        # тендеры: сделки воронки тендеров + история стадий
        self.log("Б24: торги")
        cat = self.cfg.get("tender_category_id")
        uf = [self.f.get("deal_planned_cost"), self.f.get("deal_actual_cost")]
        deals = self.list_all("crm.deal.list", {
            "filter": {"CATEGORY_ID": cat, "ASSIGNED_BY_ID": uids, ">=DATE_MODIFY": df_long},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "COMPANY_ID", "DATE_CREATE", "CLOSEDATE", "STAGE_ID",
                       "STAGE_SEMANTIC_ID", "OPPORTUNITY"] + [u for u in uf if u]})
        hist = self.list_all("crm.stagehistory.list", {
            "entityTypeId": 2, "filter": {"CATEGORY_ID": cat, ">=CREATED_TIME": df_long},
            "select": ["OWNER_ID", "STAGE_ID", "STAGE_SEMANTIC_ID", "CREATED_TIME"], "order": {"ID": "ASC"}}, key="items")
        h_by = {}
        for h in hist:
            h_by.setdefault(str(h["OWNER_ID"]), []).append(h)
        st = self.cfg.get("tender_stages", {})
        companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals], ["ID", "TITLE"])
        rows = []
        for d in deals:
            login = emp(d.get("ASSIGNED_BY_ID"))
            if not login:
                continue
            hs = h_by.get(str(d["ID"]), [])
            visited = {h["STAGE_ID"] for h in hs} | {d.get("STAGE_ID")}

            def first_time(stages):
                ts = [h["CREATED_TIME"] for h in hs if h["STAGE_ID"] in stages]
                return str(min(ts))[:10] if ts else None

            sem = d.get("STAGE_SEMANTIC_ID")
            result = "won" if sem == "S" else "lost" if sem == "F" else "open"
            final_ts = [h["CREATED_TIME"] for h in hs if h.get("STAGE_SEMANTIC_ID") in ("S", "F")]
            result_date = (str(max(final_ts))[:10] if final_ts else str(d.get("CLOSEDATE") or "")[:10]) if result != "open" else None
            rows.append({
                "id": "deal" + str(d["ID"]), "emp": login, "title": d.get("TITLE"),
                "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "created": str(d.get("DATE_CREATE"))[:10],
                "in_work": int(bool(visited & set(st.get("in_work", [])))),
                "price_review": int(bool(visited & set(st.get("price_review", [])))),
                "submitted_date": first_time(set(st.get("submitted", []))),
                "result": result, "result_date": result_date, "price": float(d.get("OPPORTUNITY") or 0),
                # проигрыш по ошибке тендерного отдела (KPI «Операционная дисциплина и качество подачи»)
                "rejected": int(result == "lost" and d.get("STAGE_ID") in set(st.get("rejected", []))),
                "planned_cost": self.num(d.get(uf[0])) if uf[0] else None,
                "actual_cost": self.num(d.get(uf[1])) if uf[1] else None})
        out["tenders"] = rows + self._legacy_tenders(emp, df_long, deals)

        # сделки воронки продаж (конверсия проектного менеджера)
        self.log("Б24: сделки продаж")
        deals = self.list_all("crm.deal.list", {
            "filter": {"CATEGORY_ID": self.cfg.get("sales_category_id", 0), "ASSIGNED_BY_ID": uids, "CLOSED": "Y", ">=CLOSEDATE": df},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "COMPANY_ID", "DATE_CREATE", "CLOSEDATE", "STAGE_SEMANTIC_ID", "OPPORTUNITY"]})
        companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals], ["ID", "TITLE"])
        out["deals"] = [{"id": "deal" + str(d["ID"]), "emp": emp(d["ASSIGNED_BY_ID"]), "title": d.get("TITLE"),
                         "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                         "created": str(d.get("DATE_CREATE"))[:10], "closed_date": str(d.get("CLOSEDATE"))[:10],
                         "result": "won" if d.get("STAGE_SEMANTIC_ID") == "S" else "lost", "amount": float(d.get("OPPORTUNITY") or 0)}
                        for d in deals if emp(d.get("ASSIGNED_BY_ID"))]

        # лиды
        self.log("Б24: лиды")
        # лиды: 5 условий квалификации из регламента. Потребность, бюджет и сроки, ЛПР, платёжеспособность — поля лида
        # (ЛПР ещё и по полям ЛПР у контакта лида), следующий шаг — запланированный звонок, встреча или дело с датой.
        # Дату квалификации (первое обнаружение) запоминает синхронизация — sync.qualify_leads.
        def fields_of(key):
            v = self.f.get(key) or []
            return [v] if isinstance(v, str) else list(v)
        lf = {k: fields_of("lead_" + k) for k in ("need", "budget", "lpr", "solvency")}
        if company_lpr_field:
            lf["lpr"] = []  # ЛПР — только по полю компании лида
        lead_statuses = self.lead_statuses()
        yes = self._enum_yes("crm.lead.fields", [f for v in lf.values() for f in v])
        leads = self.list_all("crm.lead.list", {
            "filter": {"ASSIGNED_BY_ID": uids, ">=DATE_MODIFY": df},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "STATUS_ID", "DATE_CREATE", "CONTACT_ID", "COMPANY_ID"] +
                      [f for v in lf.values() for f in v]})
        lead_contacts = self.by_ids("crm.contact.list", [l.get("CONTACT_ID") for l in leads], ["ID"] + lpr_fields)
        lead_companies_lpr = set()
        if company_lpr_field:
            lead_companies_lpr = {i for i, c in self.by_ids("crm.company.list", [l.get("COMPANY_ID") for l in leads],
                                                            ["ID", company_lpr_field]).items() if self.lpr(c.get(company_lpr_field))}
        planned = set()
        ids = [l["ID"] for l in leads]
        for i in range(0, len(ids), 50):
            for a in self.list_all("crm.activity.list", {
                    "filter": {"OWNER_TYPE_ID": 1, "OWNER_ID": ids[i:i + 50], "COMPLETED": "N"},
                    "select": ["ID", "OWNER_ID", "TYPE_ID", "PROVIDER_ID", "DEADLINE", "START_TIME"]}):
                kind_ok = str(a.get("TYPE_ID")) in ("1", "2") or is_todo_or_task(a)
                if kind_ok and activity_deadline(a):
                    planned.add(str(a["OWNER_ID"]))

        def has(l, key):
            return int(any(str(l.get(f)) in yes[f] if f in yes else (self.lpr if key == "lpr" else self.flag)(l.get(f)) for f in lf[key]))
        rows = []
        for l in leads:
            login = emp(l.get("ASSIGNED_BY_ID"))
            if not login:
                continue
            contact = lead_contacts.get(str(l.get("CONTACT_ID")))
            lpr = has(l, "lpr") or int(bool(contact) and any(self.lpr(contact.get(f)) for f in lpr_fields)) or \
                int(str(l.get("COMPANY_ID")) in lead_companies_lpr)
            rows.append({"id": "lead" + str(l["ID"]), "emp": login, "title": l.get("TITLE"),
                         "first_contact": str(l.get("DATE_CREATE"))[:10], "qualified_date": None,
                         "status": l.get("STATUS_ID"),
                         "lost": (lead_statuses.get(l.get("STATUS_ID")) or {}).get("semantics") == "failure",
                         "need": has(l, "need"), "budget": has(l, "budget"), "lpr": lpr,
                         "solvency": has(l, "solvency"), "next_step": int(str(l["ID"]) in planned)})
        out["leads"] = rows

        # компании: активные клиенты с выявленной потребностью и стратегией
        self.log("Б24: компании")
        if self.f.get("company_need") and self.f.get("company_strategy"):
            out["clients"] = self.fetch_clients(employees)

        # проваленные сделки для KPI 3 тендерного отдела: воронка «Реализация», стадия «Сделка провалена»
        fc = self.cfg.get("deal_failures") or {}
        if fc.get("stages"):
            self.log("Б24: проваленные сделки")
            flt = {"STAGE_ID": fc["stages"], "ASSIGNED_BY_ID": uids}
            if fc.get("category_id") is not None:
                flt["CATEGORY_ID"] = fc["category_id"]
            deals = self.list_all("crm.deal.list", {"filter": flt, "select": [
                "ID", "TITLE", "ASSIGNED_BY_ID", "STAGE_ID", "MOVED_TIME", "CLOSEDATE", "DATE_MODIFY", "COMPANY_ID"]})
            companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals], ["ID", "TITLE"])
            names = {s["STATUS_ID"]: s["NAME"] for s in self.list_all("crm.status.list", {"filter": {
                "ENTITY_ID": f"DEAL_STAGE_{fc['category_id']}" if fc.get("category_id") else "DEAL_STAGE"}})}
            out["deal_failures"] = [{
                "id": "fail" + str(d["ID"]), "emp": emp(d.get("ASSIGNED_BY_ID")), "title": d.get("TITLE"),
                "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                # дата провала — дата закрытия сделки (CLOSEDATE): MOVED_TIME сбивается массовыми переносами сделок;
                # без неё — переход на стадию
                "dt": (self.iso(d.get("CLOSEDATE")) or self.iso(d.get("MOVED_TIME")) or self.iso(d.get("DATE_MODIFY")) or "")[:10] or None,
                "stage": names.get(d.get("STAGE_ID"), d.get("STAGE_ID")),
                "reason": fc.get("reason") or names.get(d.get("STAGE_ID"))}
                for d in deals if emp(d.get("ASSIGNED_BY_ID"))]

        # задачи
        self.log("Б24: задачи")
        tasks = self.list_all("tasks.task.list", {
            "filter": {"RESPONSIBLE_ID": uids, ">=DEADLINE": df},
            "select": ["ID", "TITLE", "RESPONSIBLE_ID", "CREATED_DATE", "DEADLINE", "CLOSED_DATE", "STATUS"]}, key="tasks")
        out["tasks"] = [{"id": "task" + str(t["id"]), "emp": emp(t.get("responsibleId")), "title": t.get("title"),
                         "created": self.iso(t.get("createdDate")), "deadline": self.iso(t.get("deadline")),
                         "closed": self.iso(t.get("closedDate")), "status": str(t.get("status"))}
                        for t in tasks if emp(t.get("responsibleId")) and t.get("deadline")]
        return out

    # ---------- задачи для вкладки «Загрузка»: выполнение и качество, без часов (ТЗ «Загрузка сотрудников» 2.1)
    HISTORY_FIELDS = {"NEW", "STATUS", "DEADLINE", "RESPONSIBLE_ID", "RESULT", "UF_TASK_WEBDAV_FILES"}

    @staticmethod
    def ekb(v):
        """Время Б24 (ISO со смещением или Unix-время) → «ГГГГ-ММ-ДДTЧЧ:ММ:СС» по Екатеринбургу (UTC+5)."""
        if v in (None, "", "0", 0):
            return None
        tz = dt.timezone(dt.timedelta(hours=5))
        s = str(v)
        try:
            d = dt.datetime.fromtimestamp(int(s), tz) if s.isdigit() else dt.datetime.fromisoformat(s)
        except ValueError:
            return s[:19]
        return (d.astimezone(tz) if d.tzinfo else d).strftime("%Y-%m-%dT%H:%M:%S")

    def fetch_task_ledger(self, include, lookback_days):
        """(пользователи портала — для имён постановщиков, задачи) для «Загрузки». include — ID сотрудников Б24,
        чьи задачи нужны (раздел «Сотрудники»; None — все активные сотрудники портала).
        Задачи — открытые и изменённые за lookback_days, с историей статусов, сроков, ответственного и результата.
        Время работы (оценка, списания, таймеры) не запрашивается."""
        self.log("Б24: сотрудники и задачи для загрузки")
        users = [u for u in self.list_all("user.get", {"FILTER": {"ACTIVE": True}}) if u.get("USER_TYPE") == "employee"]
        people = [{"id": "u" + str(u["ID"]), "uid": int(u["ID"]),
                   "name": " ".join(x for x in (u.get("LAST_NAME"), u.get("NAME")) if x).strip() or "ID " + str(u["ID"]),
                   "position": u.get("WORK_POSITION") or None, "dept": str((u.get("UF_DEPARTMENT") or [""])[0]),
                   "tracked": int(include is None or int(u["ID"]) in include)} for u in users]
        uids = [p["uid"] for p in people if p["tracked"]]
        if not uids:
            return people, []
        select = ["ID", "TITLE", "STATUS", "PRIORITY", "RESPONSIBLE_ID", "CREATED_BY", "CREATED_DATE", "DEADLINE",
                  "CLOSED_DATE", "TASK_CONTROL", "GROUP_ID", "PARENT_ID", "TAGS"]
        since = (dt.date.today() - dt.timedelta(days=lookback_days)).isoformat()
        tasks = {}
        for flt in ({"RESPONSIBLE_ID": uids, "REAL_STATUS": [1, 2, 3, 4, 6]}, {"RESPONSIBLE_ID": uids, ">=CHANGED_DATE": since}):
            for t in self.list_all("tasks.task.list", {"filter": flt, "select": select}, key="tasks"):
                tasks[str(t["id"])] = t
        res, _ = self.batch({tid: ("tasks.task.history.list", {"taskId": tid}) for tid in tasks})
        rows = []
        for tid, t in tasks.items():
            hist = []
            for h in (res.get(tid) or {}).get("list") or []:
                if h.get("field") not in self.HISTORY_FIELDS:
                    continue
                v = h.get("value") or {}
                was, now = v.get("from"), v.get("to")
                if h["field"] == "DEADLINE":
                    was, now = self.ekb(was), self.ekb(now)
                hist.append([self.ekb(h.get("createdDate")), h["field"], was, now, int((h.get("user") or {}).get("id") or 0)])
            hist.sort(key=lambda x: x[0] or "")
            tags = [x.get("title") for x in t["tags"].values()] if isinstance(t.get("tags"), dict) else []
            group = t.get("group") if isinstance(t.get("group"), dict) else {}
            gid, parent = str(t.get("groupId") or "0"), t.get("parentId")
            rows.append({"id": tid, "uid": int(t.get("responsibleId") or 0), "title": t.get("title"), "status": str(t.get("status")),
                         "priority": str(t.get("priority") or "1"),
                         "project": group.get("name") or (f"Проект {gid}" if gid != "0" else None), "project_id": gid if gid != "0" else None,
                         "tags": json.dumps([x for x in tags if x], ensure_ascii=False), "creator": int(t.get("createdBy") or 0),
                         "control": int(t.get("taskControl") == "Y"), "created": self.ekb(t.get("createdDate")),
                         "deadline": self.ekb(t.get("deadline")), "closed": self.ekb(t.get("closedDate")),
                         "parent": str(parent) if parent not in (None, "", "0", 0) else None,
                         "history": json.dumps(hist, ensure_ascii=False)})
        return people, rows

    # ---------- воронки для вкладки «Воронки»: текущий срез сделок и лидов CRM
    @staticmethod
    def _semantics(st):
        """Смысл стадии: S — успех, F — провал, P — в работе."""
        sem = str((st.get("EXTRA") or {}).get("SEMANTICS") or st.get("SEMANTICS") or "").lower()
        return "S" if sem in ("s", "success") else "F" if sem in ("f", "failure", "apology") else "P"

    def _legacy_tenders(self, emp, df_long, current):
        """Торги, которые до появления воронки тендеров велись в другой воронке (bitrix24.legacy_tenders).

        Прежние стадии той воронки удалены, поэтому дошли ли торги до рассмотрения заявки, видно только по итогу:
        победа — сделка перешла на стадии исполнения договора (won_stages), рассмотрены и проиграны — reviewed_lost_stages.
        Копии выигранных тендеров, которые создаются в этой воронке после победы, пропускаются (совпадение названия)."""
        lc = self.cfg.get("legacy_tenders")
        if not lc:
            return []
        self.log("Б24: торги до воронки тендеров")
        won_st, lost_st = set(lc.get("won_stages", [])), set(lc.get("reviewed_lost_stages", []))
        titles = {d.get("TITLE") for d in self.list_all("crm.deal.list", {
            "filter": {"CATEGORY_ID": self.cfg.get("tender_category_id")}, "select": ["TITLE"]})}
        deals = [d for d in self.list_all("crm.deal.list", {
            "filter": {"CATEGORY_ID": lc["category_id"], ">=DATE_MODIFY": df_long},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "COMPANY_ID", "DATE_CREATE", "CLOSEDATE", "STAGE_ID",
                       "STAGE_SEMANTIC_ID", "OPPORTUNITY"]}) if d.get("TITLE") not in titles and emp(d.get("ASSIGNED_BY_ID"))]
        hist = {}
        ids = [d["ID"] for d in deals]
        for i in range(0, len(ids), 50):
            for h in self.list_all("crm.stagehistory.list", {
                    "entityTypeId": 2, "filter": {"OWNER_ID": ids[i:i + 50]},
                    "select": ["OWNER_ID", "STAGE_ID", "STAGE_SEMANTIC_ID", "CREATED_TIME"], "order": {"ID": "ASC"}}, key="items"):
                hist.setdefault(str(h["OWNER_ID"]), []).append(h)
        companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals], ["ID", "TITLE"])
        rows = []
        for d in deals:
            hs = hist.get(str(d["ID"]), [])
            won_ts = [str(h["CREATED_TIME"]) for h in hs if h["STAGE_ID"] in won_st]
            if d.get("STAGE_ID") in won_st and not won_ts:
                won_ts = [str(d.get("CLOSEDATE") or d.get("DATE_CREATE"))]
            if won_ts:
                result, result_date = "won", min(won_ts)[:10]
            elif d.get("STAGE_SEMANTIC_ID") == "F":
                final = [str(h["CREATED_TIME"]) for h in hs if h.get("STAGE_SEMANTIC_ID") == "F"]
                result, result_date = "lost", (max(final) if final else str(d.get("CLOSEDATE") or ""))[:10]
            else:
                result, result_date = "open", None
            rows.append({
                "id": "deal" + str(d["ID"]), "emp": emp(d.get("ASSIGNED_BY_ID")), "title": d.get("TITLE"),
                "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "created": str(d.get("DATE_CREATE"))[:10], "in_work": 1,
                "price_review": int(result == "won" or d.get("STAGE_ID") in lost_st),
                "submitted_date": None, "result": result, "result_date": result_date,
                "rejected": int(result == "lost" and d.get("STAGE_ID") in set(lc.get("rejected_stages", []))),
                "price": float(d.get("OPPORTUNITY") or 0), "planned_cost": None, "actual_cost": None})
        return rows

    def meeting_row(self, a, login, etype, is_lpr, client, client_ref, meeting_calendar, task=None):
        task = task or {}
        start = a.get("START_TIME")
        if is_crm_task(a):
            dates = (start, task.get("startDatePlan"), task.get("dateStart"), task.get("closedDate"),
                     task.get("deadline"), a.get("DEADLINE"))
            start = next((v for v in dates if activity_datetime(v)), None)
        files = a.get("STORAGE_ELEMENT_IDS") or a.get("FILES")
        files = files or task.get("ufTaskWebdavFiles")
        description = str(a.get("DESCRIPTION") or "").strip()
        if len(description) < 20:
            description = str(task.get("description") or description).strip()
        calendar = {}
        if not files or len(description) < 20:
            calendar = meeting_calendar(a.get("RESPONSIBLE_ID"), a.get("SUBJECT"), str(start or "")[:10]) or {}
        files = files or calendar.get("UF_WEBDAV_CAL_EVENT")
        if len(description) < 20:
            description = str(calendar.get("DESCRIPTION") or description).strip()
        done = str(task["status"]) == "5" if task.get("status") is not None else a.get("COMPLETED") == "Y"
        return {"id": "act" + str(a["ID"]), "emp": login, "dt": self.iso(start), "kind": "meeting",
                "direction": "out", "duration": 0, "is_lpr": is_lpr, "secretary": 0, "next_step": 1,
                "status": "done" if done else "planned", "has_protocol": int(bool(files)),
                "has_summary": int(len(description) >= 20),
                # точной даты закрытия дела в REST нет — берём дату последнего изменения
                "closed_dt": self.iso(task.get("closedDate") or a.get("LAST_UPDATED")) if done else None,
                "subject": a.get("SUBJECT"), "client": client,
                "contact": f"{etype}:{a['OWNER_ID']}" if etype else None,
                "client_ref": client_ref}

    def _meeting_calendar_files(self, date_from, include_description=False):
        """Файлы встречи, прикреплённые к её событию в календаре (у дела с участниками Б24 создаёт событие,
        и протокол часто прикладывают туда; REST дела эти файлы не отдаёт).
        Событие ищется в календаре ответственного по теме и дате, файлы берутся у исходного события (PARENT_ID)."""
        by_user, parents = {}, {}
        norm = lambda s: re.sub(r"\s+", " ", str(s or "")).strip().casefold()

        def events(uid):
            if uid not in by_user:
                try:
                    rows = self.call("calendar.event.get", {
                        "type": "user", "ownerId": uid, "from": date_from,
                        "to": (dt.date.today() + dt.timedelta(days=1)).isoformat()}).get("result") or []
                except B24Error as e:
                    self.log(f"Б24: календарь сотрудника {uid} недоступен — {e}")
                    rows = []
                idx = {}
                for e in rows:
                    m = re.match(r"(\d\d)\.(\d\d)\.(\d{4})", str(e.get("DATE_FROM") or ""))
                    if m:
                        idx.setdefault((norm(e.get("NAME")), f"{m[3]}-{m[2]}-{m[1]}"), e.get("PARENT_ID") or e.get("ID"))
                by_user[uid] = idx
            return by_user[uid]

        def files(uid, subject, day):
            parent = events(str(uid)).get((norm(subject), day)) if uid and day else None
            if not parent:
                return None
            if parent not in parents:
                try:
                    ev = self.call("calendar.event.getbyid", {"id": parent}).get("result") or {}
                except B24Error:
                    ev = {}
                parents[parent] = ev
            event = parents[parent]
            return event if include_description else event.get("UF_WEBDAV_CAL_EVENT") or None
        return files

    def resolve_field(self, method, code, label):
        """Код пользовательского поля: code из настроек, а если такого поля больше нет (поле пересоздали —
        Б24 даёт новый код) — поле с названием label. Без этого фильтр по несуществующему полю Б24 молча игнорирует."""
        fields = self.call(method).get("result") or {}
        if not code or code in fields:
            return code
        want = label.strip().lower()
        found = next((k for k, f in fields.items() if k.startswith("UF_") and want in
                      {str(f.get(x) or "").strip().lower() for x in ("formLabel", "listLabel", "title")}), None)
        self.log(f"Б24: поля {code} нет" + (f", используется «{label}» ({found}) — обновите код в config.json" if found
                                            else f", поле «{label}» не найдено"))
        return found

    def _enum_yes(self, method, fields):
        """Для полей-списков: какие значения означают «да» ({поле: {ID вариантов}}). Остальные поля сюда не попадают."""
        meta = self.call(method).get("result", {})
        out = {}
        for f in fields:
            m = meta.get(f) or {}
            if m.get("type") == "enumeration":
                out[f] = {str(i.get("ID")) for i in m.get("items", [])
                          if str(i.get("VALUE", "")).strip().lower() in ("да", "yes", "проверена", "проверено")}
        return out

    def order_owners(self, field):
        """Номер заказа клиента 1С, записанный в сделке (поле field) → [(ID ответственного, дата создания сделки)].
        В поле можно указать несколько номеров через запятую или пробел. Номера в 1С каждый год начинаются заново,
        поэтому вместе с ответственным отдаётся дата сделки — по ней выбирается заказ нужного года."""
        out = {}
        for d in self.list_all("crm.deal.list", {"filter": {"!" + field: ""},
                                                  "select": ["ID", "ASSIGNED_BY_ID", "DATE_CREATE", field]}):
            for num in re.split(r"[,;\s]+", str(d.get(field) or "")):
                key = order_key(num)
                if key:
                    out.setdefault(key, []).append((int(d["ASSIGNED_BY_ID"]), str(d.get("DATE_CREATE"))[:10]))
        return out

    def _stages(self, entity_id):
        # фильтр по ENTITY_ID принимает только строку, поэтому справочники запрашиваются по одному
        return {st["STATUS_ID"]: {"name": st.get("NAME"), "sort": int(st.get("SORT") or 0), "semantics": self._semantics(st)}
                for st in self.list_all("crm.status.list", {"filter": {"ENTITY_ID": entity_id}, "order": {"SORT": "ASC"}})}

    def deal_stages(self):
        """Воронки и стадии сделок: {category_id: {"name": ..., "stages": {stage_id: {"name", "sort", "semantics"}}}}."""
        cats = self.call("crm.category.list", {"entityTypeId": 2})["result"].get("categories", [])
        res = {str(c["id"]): {"name": c.get("name") or "Общая", "stages": {}} for c in cats}
        res.setdefault("0", {"name": "Общая", "stages": {}})
        for cid in res:
            res[cid]["stages"] = self._stages("DEAL_STAGE" if cid == "0" else f"DEAL_STAGE_{cid}")
        return res

    def lead_statuses(self):
        """Статусы лидов: {status_id: {"name", "sort", "semantics"}}."""
        return self._stages("STATUS")

    def _user_names(self, ids):
        uids = sorted({int(i) for i in ids if i})
        users = {}
        for i in range(0, len(uids), 50):
            for u in self.list_all("user.get", {"FILTER": {"ID": uids[i:i + 50]}}):
                users[str(u["ID"])] = " ".join(x for x in (u.get("NAME"), u.get("LAST_NAME")) if x) or f"Пользователь {u['ID']}"
        return users

    def crm_tag_field(self, entity):
        cache = getattr(self, '_crm_tag_fields', {})
        if entity not in cache:
            fields = self.call('crm.' + entity + '.fields').get('result') or {}
            found = [code for code, meta in fields.items() if any(
                str(meta.get(label) or '').strip().casefold() in {'тег', 'теги'}
                for label in ('title', 'formLabel', 'listLabel'))]
            if len(found) != 1:
                raise B24Error('Поле «Теги» для ' + entity + ' не определено однозначно')
            cache[entity] = found[0]
            self._crm_tag_fields = cache
        return cache[entity]

    def fetch_crm_deals(self, employees, fcfg):
        """Текущий срез открытых сделок для воронки сделок."""
        self.log("Б24: сделки для воронки")
        tags_field = self.crm_tag_field('deal')
        stages = self.deal_stages()
        flt = {"CLOSED": "N"}
        if fcfg.get("include_closed"):
            flt = {}
        if fcfg.get("category_ids"):
            flt["CATEGORY_ID"] = fcfg["category_ids"]
        deals = self.list_all("crm.deal.list", {
            "filter": flt, "order": {"ID": "ASC"},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "CATEGORY_ID", "STAGE_ID", "STAGE_SEMANTIC_ID", "OPPORTUNITY",
                       "DATE_CREATE", "MOVED_TIME", "COMPANY_ID", tags_field]})
        companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals], ["ID", "TITLE"])
        users = self._user_names(d.get("ASSIGNED_BY_ID") for d in deals)
        snap = time.strftime("%Y-%m-%dT%H:%M:%S")
        rows = []
        for d in deals:
            cid = str(d.get("CATEGORY_ID") or "0")
            cat = stages.get(cid, {"name": cid, "stages": {}})
            st = cat["stages"].get(d.get("STAGE_ID"), {})
            rid = str(d.get("ASSIGNED_BY_ID") or "")
            rows.append({
                "id": "deal" + str(d["ID"]), "entity": "deal", "emp": employees.get(int(rid)) if rid else None,
                "responsible_id": rid, "responsible": users.get(rid, ""), "category_id": cid, "category": cat["name"],
                "stage_id": d.get("STAGE_ID"), "stage": st.get("name") or d.get("STAGE_ID"), "stage_sort": st.get("sort", 0),
                "semantic": d.get("STAGE_SEMANTIC_ID"), "title": d.get("TITLE"),
                "tags": json.dumps(normalize_tags(d.get(tags_field)), ensure_ascii=False),
                "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "amount": self.num(d.get("OPPORTUNITY")) or 0, "created": self.iso(d.get("DATE_CREATE")),
                "stage_since": self.iso(d.get("MOVED_TIME")) or self.iso(d.get("DATE_CREATE")), "snapshot": snap})
        return rows

    def fetch_crm_fact(self, employees, since, dcfg, retained=()):
        """Переходы лидов и сделок по стадиям с даты since (ГГГГ-ММ-ДД) и карточки этих записей (в том числе закрытых):
        для «Воронки → Факт». Возвращает (переходы → stage_moves, записи → fact_records)."""
        self.log("Б24: история стадий лидов и сделок")
        deal_tags, lead_tags = self.crm_tag_field('deal'), self.crm_tag_field('lead')
        stages, statuses = self.deal_stages(), self.lead_statuses()
        moves, owners = [], {"lead": set(), "deal": set()}
        for identity in retained:
            match = re.fullmatch(r'(lead|deal)(\d+)', identity)
            if match:
                owners[match[1]].add(match[2])
        for entity, type_id in (("lead", 1), ("deal", 2)):
            flt = {">=CREATED_TIME": since}
            if entity == "deal" and dcfg.get("category_ids"):
                flt["CATEGORY_ID"] = dcfg["category_ids"]
            for h in self.list_all("crm.stagehistory.list", {"entityTypeId": type_id, "filter": flt, "order": {"ID": "ASC"}}, key="items"):
                stage_id = h.get("STAGE_ID") or h.get("STATUS_ID")  # у лидов поля называются STATUS_*
                cid = str(h.get("CATEGORY_ID") or "0") if entity == "deal" else "lead"
                if entity == "deal":
                    st = (stages.get(cid) or {"stages": {}})["stages"].get(stage_id, {})
                    cat = (stages.get(cid) or {}).get("name") or cid
                else:
                    st, cat = statuses.get(stage_id, {}), "Лиды"
                owners[entity].add(h["OWNER_ID"])
                moves.append({"id": f"{entity}{h['OWNER_ID']}:{h['ID']}", "entity": entity, "rid": f"{entity}{h['OWNER_ID']}",
                              "category_id": cid, "category": cat, "stage_id": stage_id, "stage": st.get("name") or stage_id,
                              "stage_sort": st.get("sort", 0), "semantic": h.get("STAGE_SEMANTIC_ID") or h.get("STATUS_SEMANTIC_ID"),
                              "ts": self.iso(h.get("CREATED_TIME"))})
        deals = self.by_ids("crm.deal.list", owners["deal"], ["ID", "TITLE", "ASSIGNED_BY_ID", "CATEGORY_ID", "STAGE_ID", "STAGE_SEMANTIC_ID",
                                                               "OPPORTUNITY", "DATE_CREATE", "MOVED_TIME", "COMPANY_ID", deal_tags])
        leads = self.by_ids("crm.lead.list", owners["lead"], ["ID", "TITLE", "ASSIGNED_BY_ID", "STATUS_ID", "STATUS_SEMANTIC_ID",
                                                               "OPPORTUNITY", "DATE_CREATE", "MOVED_TIME", "COMPANY_TITLE", "COMPANY_ID", lead_tags])
        companies = self.by_ids("crm.company.list", [d.get("COMPANY_ID") for d in deals.values()], ["ID", "TITLE"])
        users = self._user_names(d.get("ASSIGNED_BY_ID") for d in [*deals.values(), *leads.values()])
        snap = time.strftime("%Y-%m-%dT%H:%M:%S")
        records = []
        for d in deals.values():
            cid = str(d.get("CATEGORY_ID") or "0")
            cat = stages.get(cid, {"name": cid, "stages": {}})
            st = cat["stages"].get(d.get("STAGE_ID"), {})
            rid = str(d.get("ASSIGNED_BY_ID") or "")
            records.append({
                "id": "deal" + str(d["ID"]), "entity": "deal", "emp": employees.get(int(rid)) if rid else None,
                "responsible_id": rid, "responsible": users.get(rid, ""), "category_id": cid, "category": cat["name"],
                "stage_id": d.get("STAGE_ID"), "stage": st.get("name") or d.get("STAGE_ID"), "stage_sort": st.get("sort", 0),
                "semantic": d.get("STAGE_SEMANTIC_ID"), "title": d.get("TITLE"),
                "tags": json.dumps(normalize_tags(d.get(deal_tags)), ensure_ascii=False),
                "client": companies.get(str(d.get("COMPANY_ID")), {}).get("TITLE", ""), "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "amount": self.num(d.get("OPPORTUNITY")) or 0, "created": self.iso(d.get("DATE_CREATE")),
                "stage_since": self.iso(d.get("MOVED_TIME")) or self.iso(d.get("DATE_CREATE")), "snapshot": snap})
        for d in leads.values():
            st = statuses.get(d.get("STATUS_ID"), {})
            rid = str(d.get("ASSIGNED_BY_ID") or "")
            records.append({
                "id": "lead" + str(d["ID"]), "entity": "lead", "emp": employees.get(int(rid)) if rid else None,
                "responsible_id": rid, "responsible": users.get(rid, ""), "category_id": "lead", "category": "Лиды",
                "stage_id": d.get("STATUS_ID"), "stage": st.get("name") or d.get("STATUS_ID"), "stage_sort": st.get("sort", 0),
                "semantic": d.get("STATUS_SEMANTIC_ID"), "title": d.get("TITLE"), "client": d.get("COMPANY_TITLE") or "", "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "tags": json.dumps(normalize_tags(d.get(lead_tags)), ensure_ascii=False),
                "amount": self.num(d.get("OPPORTUNITY")) or 0, "created": self.iso(d.get("DATE_CREATE")),
                "stage_since": self.iso(d.get("MOVED_TIME")) or self.iso(d.get("DATE_CREATE")), "snapshot": snap})
        known = {r["id"] for r in records}
        return [m for m in moves if m["rid"] in known], records  # переходы удалённых записей не нужны

    def fetch_crm_leads(self, employees, fcfg):
        """Текущий срез открытых лидов для воронки лидов (хранится в той же таблице crm_deals, entity = lead)."""
        self.log("Б24: лиды для воронки")
        tags_field = self.crm_tag_field('lead')
        statuses = self.lead_statuses()
        flt = {} if fcfg.get("include_closed") else {"STATUS_SEMANTIC_ID": "P"}
        leads = self.list_all("crm.lead.list", {
            "filter": flt, "order": {"ID": "ASC"},
            "select": ["ID", "TITLE", "ASSIGNED_BY_ID", "STATUS_ID", "STATUS_SEMANTIC_ID", "OPPORTUNITY", "DATE_CREATE",
                       "MOVED_TIME", "COMPANY_TITLE", "COMPANY_ID", tags_field]})
        users = self._user_names(d.get("ASSIGNED_BY_ID") for d in leads)
        snap = time.strftime("%Y-%m-%dT%H:%M:%S")
        rows = []
        for d in leads:
            st = statuses.get(d.get("STATUS_ID"), {})
            rid = str(d.get("ASSIGNED_BY_ID") or "")
            rows.append({
                "id": "lead" + str(d["ID"]), "entity": "lead", "emp": employees.get(int(rid)) if rid else None,
                "responsible_id": rid, "responsible": users.get(rid, ""), "category_id": "lead", "category": "Лиды",
                "stage_id": d.get("STATUS_ID"), "stage": st.get("name") or d.get("STATUS_ID"), "stage_sort": st.get("sort", 0),
                "semantic": d.get("STATUS_SEMANTIC_ID"), "title": d.get("TITLE"), "client": d.get("COMPANY_TITLE") or "", "client_ref": "COMPANY:" + str(d["COMPANY_ID"]) if d.get("COMPANY_ID") else None,
                "tags": json.dumps(normalize_tags(d.get(tags_field)), ensure_ascii=False),
                "amount": self.num(d.get("OPPORTUNITY")) or 0, "created": self.iso(d.get("DATE_CREATE")),
                "stage_since": self.iso(d.get("MOVED_TIME")) or self.iso(d.get("DATE_CREATE")), "snapshot": snap})
        return rows

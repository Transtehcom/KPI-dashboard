"""Bounded, parameterized, read-only access to synchronized dashboard data."""
import datetime as dt
import json
import re

from . import b24_calendar, call_analysis, call_records, gpt_weather, money, sync
from .common import current_month, db_lock, month_bounds
from .crm_links import record_url
from .engine import Engine
from .anonymize import GENERIC
from .gpt_live import LiveSources, LIVE_TOOLS

TOOLS = ["weather", "calendar", "employees", "kpi", "search", "calls", "call_detail", "money", "sync_status", "operations_report", "python_calculate", *LIVE_TOOLS]
SEARCH = {
    "clients": ("id,name,emp,need,strategy,updated", ["name"], "name"),
    "crm_deals": ("id,entity,title,client,emp,stage,amount,created,stage_since,client_ref", ["title", "client"], "title"),
    "conversion_orders": ("id,doc,client,emp,dt,status,amount,role", ["doc", "client"], "doc"),
    "supplier_orders": ("id,doc,supplier,emp,dt,amount_novat,planned_date,actual_date,customer_order", ["doc", "supplier", "customer_order"], "doc"),
    "receivables": ("id,doc,client,emp,amount,due_date,paid_date,order_date", ["doc", "client"], "doc"),
    "supply_funnel": ("id,emp,doc,dt,customer_order,client,status,stage,suppliers", ["doc", "customer_order", "client"], "doc"),
    "supply_contracts": ("id,emp,doc,dt,supplier,contract_name,has_contract", ["doc", "supplier", "contract_name"], "doc"),
    "transport_requests": ("id,emp,doc,dt,status,route,carrier,cost,due_at", ["doc", "route", "carrier"], "doc"),
    "forwarder_orders": ("id,emp,doc,dt,status,route,carrier,ship_date,delivery_date,plan_sum,fact_sum", ["doc", "route", "carrier"], "doc"),
}


def tool_output_fits(encoded):
    return len(encoded) <= 55_000


def page_offset(parameters):
    offset = parameters.get("offset", 0)
    if type(offset) is not int or offset < 0 or offset > 2**63-1:
        raise ValueError("offset должен быть неотрицательным целым числом")
    return offset


class DataTools:
    def __init__(self, con, config, rules, access=None):
        self.actor_login = access.login if access else None
        self.access = access if access and not access.admin else None
        if self.access:
            config = {**config, "employees": [self.access.employee]}
        self.con, self.config, self.engine = con, config, Engine(con, rules, config)
        self.live = LiveSources(config, access=self.access)
        with db_lock():
            con.create_function("gpt_casefold",1,lambda value:str(value or "").casefold())

    def seed(self, privacy):
        privacy.config_secrets(self.config)
        for employee in self.config.get("employees", []):
            label = privacy.register("СОТРУДНИК", employee["name"])
            privacy.alias(label, employee["login"])
            privacy.alias(label, employee.get("onec_manager"))
            for word in re.findall(r"[А-Яа-яЁёA-Za-z-]{3,}",employee["name"]):
                privacy.register("СОТРУДНИК",word)
        # The existing call masker intentionally preserves our company; GPT must mask it too.
        for name in ("ТрансТехКом", "Транстехком", "ТТК"):
            privacy.register("КОМПАНИЯ", name)
        names = []
        with db_lock():
            for table, field in (("clients", "name"), ("crm_deals", "client"), ("conversion_orders", "client"),
                                 ("supplier_orders", "supplier"), ("receivables", "client")):
                if self.access and table not in self.access.tables:
                    continue
                where = " AND emp=?" if self.access else ""
                args = (self.access.login,) if self.access else ()
                for row in self.con.execute(f"SELECT DISTINCT {field} FROM {table} WHERE {field} IS NOT NULL" + where, args):
                    names.append(row[0])
        for name in names:
            privacy.register("КОМПАНИЯ", name)
            for word in re.findall(r"[А-Яа-яЁёA-Za-z-]{4,}",name or ""):
                if word.casefold() not in GENERIC:
                    privacy.register("КОМПАНИЯ",word)

    def employee(self, value):
        value = value.strip().casefold()
        choices = [e for e in self.config.get("employees", []) if e.get("position")]
        exact = [e for e in choices if value in (e["login"].casefold(), e["name"].casefold())]
        matches = exact or [e for e in choices if value and value in e["name"].casefold()]
        if len(matches) != 1:
            raise ValueError("Уточните сотрудника через employees: имя не найдено или неоднозначно")
        return matches[0]

    def calendar(self, query, employee, privacy):
        try:
            params = json.loads(query) if query.strip().startswith("{") else {"date": query}
            params = privacy.restore(params)
            if not isinstance(params, dict):
                raise ValueError()
            day = dt.date.fromisoformat(params.get("date") or dt.date.today().isoformat())
        except (TypeError, ValueError):
            raise ValueError("Укажите query с date в формате ГГГГ-ММ-ДД и employee либо user_id") from None
        uid = str(params.get("user_id") or "")
        if self.access:
            if uid and uid != self.access.uid():
                raise ValueError("Доступен только ваш собственный календарь")
            uid = self.access.uid()
        name = "Сотрудник Б24"
        if self.access:
            name = self.access.employee["name"]
        if not uid:
            value = privacy.restore(employee or "").strip().casefold()
            people = self.config.get("employees", [])
            matches = [e for e in people if value in (e["login"].casefold(), e["name"].casefold())]
            matches = matches or [e for e in people if value and value in e["name"].casefold()]
            if len(matches) != 1:
                raise ValueError("Найдите сотрудника через employees или b24_search entity=user и передайте user_id")
            name = matches[0]["name"]
            uid = str(matches[0].get("b24_user_id") or "")
        if not re.fullmatch(r"[1-9]\d{0,19}", uid):
            raise ValueError("Нужен ID сотрудника Б24 из employees или b24_search entity=user")
        cfg = self.config.get("bitrix24", {})
        if not cfg.get("webhook"):
            raise ValueError("Подключение календаря Б24 не настроено")
        try:
            schedule = b24_calendar.day_schedule({**cfg, "request_attempts": 1, "request_timeout_seconds": 25}, int(uid), day,
                                                 **({"personal_read": self.live.b24_read} if self.live.b24_read else {}))
        except Exception:
            raise ValueError("Не удалось загрузить расписание из Б24") from None
        errors = {}
        for key in ("calendar_error", "tasks_error", "activities_error"):
            error = schedule.get(key)
            if error:
                errors[key] = "Вебхуку нужно разрешение «Календарь»" if key == "calendar_error" and error == "scope" else "Источник расписания недоступен — проверьте права и соединение Б24"
        items = []
        for index, event in enumerate(schedule.get("items", [])[:100]):
            sid = privacy.source("calendar:" + uid + ":" + day.isoformat() + ":" + str(index), str(event.get("title") or "Расписание"), event.get("url"), "Календарь Б24")
            items.append({**event, "source": sid})
        source = privacy.source("calendar:" + uid + ":" + day.isoformat(), name + " — расписание на " + day.isoformat(), None, "Календарь Б24")
        return self.protect({
            "employee": name, "user_id": uid, "date": day.isoformat(),
            "origin": "Расписание Б24 — источник календаря дашборда",
            "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
            "cache_seconds": b24_calendar.CACHE_SECONDS,
            "items": items, "total_items": len(schedule.get("items", [])),
            "limit": 100, "errors": errors, "source": source,
        }, privacy)

    def execute(self, tool, query, employee, month, privacy):
        if tool not in TOOLS:
            raise ValueError("Неизвестный инструмент; произвольный SQL и изменение данных недоступны")
        if self.live.b24_read and self.access:
            from .section_access import visible
            section = {"kpi":"kpi", "calendar":"funnel", "calls":"calls", "call_detail":"calls",
                       "money":"money", "operations_report":"metrics", "employees":"staff"}.get(tool)
            with db_lock():
                if section and section not in visible(self.con, self.access.employee.get("department")):
                    raise ValueError("Этот раздел дашборда закрыт для вашего отдела.")
        if tool == "weather":
            return gpt_weather.lookup(query or "{}", self.config, privacy)
        if self.access:
            self.access.check_tool(tool)
            if not tool.startswith("onec_"):
                self.access.check_employee(privacy.restore(employee or ""))
            if tool in ("calendar", "kpi", "calls", "call_detail"):
                employee = self.access.login
        if tool == "python_calculate":
            from .gpt_calculate import calculate
            return calculate(query)
        if tool == 'operations_report':
            from . import operations_views
            if self.access:
                raise ValueError('Панели отделов доступны только руководителю')
            try:
                parameters=privacy.restore(json.loads(query or '{}'))
                if not isinstance(parameters,dict):
                    raise ValueError()
                kind=parameters.get('kind','sales')
                if kind not in ('sales','supply'):
                    raise ValueError()
                today=dt.date.today().isoformat()
                first=dt.date.fromisoformat(parameters.get('date_from') or parameters.get('date') or today).isoformat()
                last=dt.date.fromisoformat(parameters.get('date_to') or parameters.get('date') or today).isoformat()
                if first>last:
                    raise ValueError()
            except (TypeError,ValueError):
                raise ValueError('Укажите kind sales/supply и даты date_from/date_to в формате ГГГГ-ММ-ДД') from None
            who=self.employee(employee)['login'] if employee else 'Все'
            offset = page_offset(parameters)
            section = parameters.get('section', 'all')
            if section not in ('all', 'records', 'events'):
                raise ValueError('section должна быть all, records или events')
            with db_lock():
                report=operations_views.build(self.con,self.config,kind,first,last,who)
            result={key:report[key] for key in ('kind','date_from','date_to','cutoff','history_start','coverage','results','warnings')}
            memberships = {}
            tiles = []
            for tile in report['tiles']:
                tiles.append({k:v for k,v in tile.items() if k not in ('record_ids','event_ids')})
                for group, ids in [('records', tile.get('record_ids', [])), ('events', tile.get('event_ids', []))]:
                    for identity in ids:
                        memberships.setdefault((group,identity), []).append(tile['key'])
            result.update(records=[],events=[],tiles=tiles,total_records=len(report['records']),total_events=len(report['events']),
                          next_offset=None,source=privacy.source('operations:'+kind+':'+first+':'+last,'Панель '+('продаж' if kind=='sales' else 'снабжения')+' '+first+' — '+last,'#metrics-'+kind,'Дашборд'))
            result = self.protect(result, privacy)
            size = len(json.dumps(result, ensure_ascii=False))
            position = 0
            for group in ('records','events'):
                if section not in ('all',group):
                    continue
                entries = report[group]
                if group == 'records':
                    entries = sorted(entries, key=lambda row:row['id'])
                for index in range(max(0,offset-position), len(entries)):
                    row = entries[index]
                    if group == 'records':
                        item = {key:row.get(key) for key in ('id','title','client','owner','owner_name','status','due','closed_at','late_seconds','timeliness','item_count','filled_count','required_count','completeness')}
                        item['source'] = privacy.source('operations:'+row['id'],row.get('title') or row['id'],row.get('url') or '#metrics-'+kind,'1С / Битрикс24')
                    else:
                        item = dict(row)
                    item['tile_keys'] = memberships.get((group,row['id']), [])
                    item = self.protect(item,privacy)
                    size += len(json.dumps(item,ensure_ascii=False)) + 2
                    if size > 54000:
                        if position + index == offset:
                            raise ValueError('Отдельная запись отчёта превышает размер ответа инструмента')
                        result['next_offset'] = position + index
                        return result
                    result[group].append(item)
                position += len(entries)
            return result
        if tool == "calendar":
            return self.calendar(query or "", employee, privacy)
        if tool in LIVE_TOOLS:
            return self.live.execute(tool, query, privacy)
        query, employee = privacy.restore(query or ""), privacy.restore(employee or "")
        month = month or current_month()
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise ValueError("Месяц должен быть в формате ГГГГ-ММ")
        first, last = month_bounds(month)
        with db_lock():
            if tool == "employees":
                rows = []
                for e in self.config.get("employees", []):
                    sid = privacy.source("employee:" + e["login"], e["name"], "#emp-" + e["login"])
                    aliases = [privacy.register("СОТРУДНИК", word) for word in re.findall(r"[А-Яа-яЁёA-Za-z-]{3,}", e["name"])]
                    rows.append({"employee": e["name"], "aliases":list(dict.fromkeys(aliases)), "position": e.get("position"), "department": e.get("department"), "b24_id":privacy.register("ОБЪЕКТ",e["b24_user_id"]) if e.get("b24_user_id") else None, "source": sid})
                result = {"employees": rows}
            elif tool == "kpi":
                e = self.employee(employee or query)
                report = self.engine.compute(e["login"], month)
                result = {"employee": e["name"], "month": month, "payout": report["payout"], "items": []}
                for item in report["items"]:
                    result["items"].append({key: item[key] for key in ("n", "code", "title", "pct", "amount", "payout", "status", "components")})
                    for field in ("funnel", "extra", "details"):
                        if field in item:
                            value = item[field]
                            if field == "details":
                                value = {"columns": value.get("columns"), "rows": value.get("rows", [])[:20],
                                         "total_rows": len(value.get("rows", []))}
                            result["items"][-1][field] = value
                result["source"] = privacy.source("kpi:" + e["login"] + ":" + month,
                                                   "KPI " + e["name"] + " за " + month, "#emp-" + e["login"])
                privacy.sources[result["source"]]["month"] = month
            elif tool == "search":
                offset = 0
                if query.lstrip().startswith("{"):
                    params = json.loads(query)
                    offset = page_offset(params)
                    query = params.get("text","")
                    if not isinstance(query,str):
                        raise ValueError("text должен быть строкой")
                if not query.strip() or len(query) > 300:
                    raise ValueError("Укажите имя, компанию или номер документа (до 300 символов)")
                rows, totals = [], {}
                for table, (columns, fields, title) in SEARCH.items():
                    if self.live.b24_read and table in ("clients", "crm_deals"):
                        continue  # CRM cards must be read through the employee's portal session.
                    if self.access and table not in self.access.tables:
                        continue
                    where = "(" + " OR ".join(f"gpt_casefold({field}) LIKE ?" for field in fields) + ")"
                    parameters=["%" + query.casefold() + "%"] * len(fields)
                    if self.access:
                        where += " AND emp=?"
                        parameters.append(self.access.login)
                    sql = f"SELECT {columns} FROM {table} WHERE " + where + " ORDER BY id LIMIT 12 OFFSET ?"
                    found = self.con.execute(sql, [*parameters,offset]).fetchall()
                    count_sql=f"SELECT COUNT(*) FROM {table} WHERE " + where
                    totals[table]=self.con.execute(count_sql,parameters).fetchone()[0]
                    for row in found:
                        data = dict(row)
                        raw_id = str(data["id"])
                        sid = privacy.source(table + ":" + raw_id, str(data.get(title) or raw_id), record_url(self.config, table, data),
                                             "Битрикс24" if table in ("clients", "crm_deals") else "1С")
                        data["id"] = privacy.register("ОБЪЕКТ", raw_id)
                        rows.append({"dataset": table, "source": sid, **data})
                result = {"rows": rows, "totals":totals,"period":"Все сохранённые периоды; поиск не ограничен выбранным месяцем", "limit_per_dataset":12,
                          "next_offset":offset+12 if any(total>offset+12 for total in totals.values()) else None}
            elif tool in ("calls", "call_detail"):
                transcript_read = None
                offset = 0
                if tool == "calls" and query.lstrip().startswith("{"):
                    params = json.loads(query)
                    offset = page_offset(params)
                    query = params.get("client", "")
                    if not isinstance(query, str):
                        raise ValueError("client должен быть строкой")
                    first = dt.date.fromisoformat(params.get("date_from", first.isoformat()))
                    last = dt.date.fromisoformat(params.get("date_to", last.isoformat()))
                    if first > last:
                        raise ValueError("Проверьте начало и конец периода звонков")
                args = []
                where = "c.id=?" if tool == "call_detail" else "c.dt>=? AND c.dt<?"
                args += [query] if tool == "call_detail" else [first.isoformat(), (last+dt.timedelta(days=1)).isoformat()]
                if employee:
                    where += " AND c.emp=?"
                    args.append(self.employee(employee)["login"])
                if query and tool == "calls":
                    where += " AND gpt_casefold(c.client) LIKE ?"
                    args.append("%" + query.casefold() + "%")
                rows = []
                for row in self.con.execute("SELECT c.id,c.emp,c.dt,c.direction,c.duration,c.client,c.client_ref,c.crm_activity_id,c.purged "
                                            "FROM call_records c WHERE " + where + " ORDER BY c.dt DESC,c.id DESC LIMIT 20 OFFSET ?", [*args,offset]):
                    data = dict(row)
                    rid = data["id"]
                    sid = privacy.source("call:" + rid, "Звонок " + data["dt"], record_url(self.config, "call_records", data), "Битрикс24")
                    readable = not self.access or call_records.can_listen(self.config, self.access.employee, data)
                    if tool == "call_detail" and not readable:
                        raise ValueError("Нет прав на эту расшифровку и разбор звонка")
                    data["analysis"] = call_analysis.get(self.con, rid) if readable else None
                    if tool == "call_detail" and readable and not data["purged"]:
                        transcript = self.con.execute("SELECT segments FROM call_transcripts WHERE id=?", (rid,)).fetchone()
                        if transcript:
                            lines = call_analysis.sentences(json.loads(transcript["segments"] or "[]"))
                            data["sentences"] = lines[:120]
                            data["total_sentences"] = len(lines)
                            if lines and self.actor_login:
                                transcript_read = {"id": rid, "emp": data["emp"]}
                    data.pop("crm_activity_id", None)
                    data.pop("client_ref", None)
                    data.update(id=privacy.register("ОБЪЕКТ", rid), source=sid)
                    rows.append(data)
                count,seconds,known = self.con.execute("SELECT COUNT(*),COALESCE(SUM(c.duration),0),COUNT(c.duration) FROM call_records c WHERE "+where,args).fetchone()
                result = {"calls":rows,"total_count":count,"total_duration_seconds":seconds,"calls_with_duration":known,"limit":20}
            elif tool == "money":
                report = money.build(self.con, date_from=first.isoformat(), date_to=last.isoformat())
                # Full calendar is not useful in a prompt; keep scalar summaries and bounded lists.
                result = {key: value[:15] if isinstance(value, list) else value for key, value in report.items() if key != "calendar"}
                result["source"] = privacy.source("money:" + month, "Деньги за " + month, "#money", "1С / Дашборд")
            else:
                latest = sync.last_sync(self.con)
                result = {key: latest.get(key) for key in ("started", "finished", "status")} if latest else {"status": "Нет синхронизаций"}
                result["source"] = privacy.source("sync", "Статус обновления данных", None)
        # All identifiers and known employee logins are replaced before general text masking.
        if tool in ("calls", "call_detail"):
            with privacy.document("Расшифровки звонков", force=True):
                self.seed(privacy)
                result = self.protect(result, privacy)
                if tool == "calls":
                    page = []
                    size = 0
                    for item in result["calls"]:
                        length = len(json.dumps(item, ensure_ascii=False)) + 2
                        if length > 53000:
                            item = {**item, "analysis":None, "analysis_in_call_detail":True}
                            length = len(json.dumps(item, ensure_ascii=False)) + 2
                        if size + length > 53000:
                            if not page:
                                raise ValueError("Отдельная запись звонка превышает размер ответа инструмента")
                            break
                        size += length
                        page.append(item)
                    result["calls"] = page
                    end = offset + len(page)
                    result["next_offset"] = end if end < count else None
                if transcript_read and tool_output_fits(json.dumps(result, ensure_ascii=False)):
                    call_records.log_listen(self.con, self.actor_login, transcript_read, "GPT", "read")
                return result
        return self.protect(result, privacy)

    def protect(self, value, privacy):
        title = " ".join(str(value.get(key) or "") for key in ("title", "name", "filename", "file_name", "doc", "basis", "entity", "type")) if isinstance(value, dict) else ""
        with privacy.document(title):
            return self._protect(value, privacy)

    def _protect(self, value, privacy):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key == "id":
                    out[key] = item if isinstance(item,str) and item.startswith("[") else privacy.register("ОБЪЕКТ", item)
                elif key in ("doc","customer_order","basis"):
                    out[key] = privacy.register("ДОКУМЕНТ",item) if item else item
                elif key in ("phone","inn","kpp","account","bik","email","address","bank_account"):
                    out[key] = privacy.register("РЕКВИЗИТ",item) if item else item
                elif key in ("client","supplier","party"):
                    out[key] = privacy.register("КОМПАНИЯ",item) if item else item
                elif key in ("emp", "login", "responsible_id"):
                    e = next((e for e in self.config.get("employees", []) if e["login"] == item), None)
                    out[key] = privacy.register("СОТРУДНИК", e["name"] if e else item) if item else item
                elif key in ("client_ref", "order_key", "customer_order_key", "author_key"):
                    out[key] = privacy.register("ОБЪЕКТ", item) if item else item
                elif key not in ("url", "pii", "links", "file", "record_url"):
                    out[key] = self.protect(item, privacy)
            return out
        if isinstance(value, (list, tuple)):
            return [self.protect(item, privacy) for item in value]
        return privacy.mask(value) if isinstance(value, str) else value

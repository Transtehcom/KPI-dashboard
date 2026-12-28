"""Синхронизация: демо-данные или выгрузка из Битрикс24 и 1С."""
import datetime as dt
import re
import threading
import traceback
from functools import lru_cache
from urllib.error import HTTPError

from . import call_records, demo, employees, manual, workload, task_efficiency, supply_documents, hr_trial
from .bitrix24 import Bitrix24
from .common import current_month, db_lock, load_rules, merge_rows, month_add, month_bounds, replace_rows, today
from .engine import Engine
from .letters import fetch_letters
from . import b24_sales_register, onec_money, onec_sales_register, operations, onec_operations, tender_followups
from . import supplier_directory, onec_workload
from .onec import DATASETS, KEEP_UNMAPPED, UNMAPPED, OneC, supplier_date_from

B24_DATE_FIELDS = {"activities": "dt", "kp_letters": "dt", "tenders": None, "deals": "closed_date",
                   "leads": "qualified_date", "clients": None, "tasks": "deadline", "deal_failures": "dt"}

_running = threading.Lock()
# ход текущей синхронизации: когда началась и какой шаг выполняется (для кнопки «Обновить данные»)
_progress = {"started": None, "step": ""}
_progress_lock = threading.Lock()
_in_progress = []

# The database keeps the original diagnostic for the scheduler. Web clients get
# only the diagnostic text, without webhook URLs and authorization parameters.
_PRIVATE = re.compile(
    r"https?://[^\s<>\"']+|/rest/\d+/[^\s<>\"']+|Bearer\s+\S+|"
    r"\b(?:access_token|refresh_token|token|password|passwd|secret|client_secret|api[_-]?key|пароль)\s*[:=]\s*\S+",
    re.IGNORECASE,
)


def display_message(text):
    return _PRIVATE.sub("[СКРЫТО]", text or "")


def history(con):
    rows = con.execute("SELECT id,started,finished,status,message FROM sync_log ORDER BY id DESC LIMIT 20")
    return [dict(row, message=display_message(row["message"])) for row in rows]


def is_running():
    return _running.locked()


def progress(*, journal=False):
    with _progress_lock:
        state = dict(_progress, running=is_running())
        if journal:
            state["current_log"] = "\n".join(_in_progress) if state["running"] else ""
    state["step"] = display_message(state["step"])
    if journal:
        state["current_log"] = display_message(state["current_log"])
    return state


def start_background(con, config):
    """Запустить синхронизацию в фоне. Возвращает started или busy, не дожидаясь окончания (выгрузка идёт минуты)."""
    if is_running():
        return {"status": "busy", **progress()}
    threading.Thread(target=run, args=(con, config), daemon=True).start()
    return {"status": "started"}


def run(con, config, force_demo=False):
    if not _running.acquire(blocking=False):
        return {"status": "busy", "message": "Синхронизация уже выполняется"}
    try:
        return _run_once(con, config, force_demo)
    finally:
        # A failed log write must not leave the hourly scheduler permanently busy.
        with _progress_lock:
            _in_progress.clear()
            _running.release()


def _run_once(con, config, force_demo):
    started = dt.datetime.now().isoformat(timespec="seconds")
    with _progress_lock:
        _progress.update(started=started, step="Подготовка")
        _in_progress[:] = ["Подготовка"]

    class Log(list):  # журнал синхронизации; последняя строка — текущий шаг
        def append(self, line):
            super().append(line)
            with _progress_lock:
                _progress["step"] = line
                _in_progress.append(line)

    log = Log()
    status = "ok"
    try:
        rules = load_rules()
        employees.apply(con, config, rules)  # сотрудники — из раздела «Сотрудники» (таблица employees)
        if config.get("mode", "demo") == "demo" or force_demo:
            counts = demo.generate(con, config)
            log.append("Демо-данные: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
        else:
            from . import zup_absences
            if zup_absences.enabled(config):
                log.append("ЗУП · отсутствия сотрудников")
                try:
                    updated = zup_absences.refresh(con, config, rules)
                except Exception:
                    updated = False
                log.append("ЗУП · отсутствия обновлены" if updated else
                           "ЗУП · не удалось загрузить отсутствия, проверьте данные в разделе «Сотрудники»")
            if hr_trial.enabled(config):
                log.append("ЗУП · данные для KPI HR")
                try:
                    updated = hr_trial.refresh(con, config)
                except Exception:
                    updated = False
                log.append("ЗУП · отчёт HR обновлён" if updated else
                           "ЗУП · обновление не удалось, предыдущие итоги сохранены")
            # Marketing uses its own B24 reader. Do not enrol it in the sales/1C imports.
            emps = [e for e in config["employees"] if e.get("position")
                    and not rules["positions"].get(e["position"], {}).get("draft")
                    and not rules["positions"].get(e["position"], {}).get("separate_import")]
            logins = [e["login"] for e in emps]
            months = config.get("sync", {}).get("months_back", 6)
            date_from = month_bounds(month_add(current_month(), -months))[0]
            date_to = today()
            # сначала всё выгружаем (это долго), потом пишем одной транзакцией под db_lock,
            # чтобы дашборд никогда не видел наполовину обновлённые таблицы
            writes = []  # (источник, таблица, строки, поле даты)
            register = None
            money_data, money_err = None, None
            b24 = None
            operations_enabled = bool(config.get('operations',{}).get('enabled'))
            operations_data, operations_error, operations_bitrix = None, None, None
            operations_bitrix_error = None
            workload_onec_data = None

            if config.get("bitrix24", {}).get("webhook") and "ВАШ-ПОРТАЛ" not in config["bitrix24"]["webhook"]:
                b24 = Bitrix24(config["bitrix24"], log=log.append)
                if hr_trial.enabled(config):
                    from . import hr_projects
                    try:
                        refreshed=hr_projects.refresh(con,config,rules)
                    except Exception:
                        refreshed=False
                    log.append("Б24 · проекты HR обновлены" if refreshed else
                               "Б24 · часть проектов HR не обновлена, сохранены предыдущие данные")
                by_uid = {int(e["b24_user_id"]): e["login"] for e in emps if e.get("b24_user_id")}
                # воронки и данные для KPI выгружаются независимо: ошибка в одном не мешает обновить другое
                try:
                    rows = b24.fetch_crm_deals(by_uid, config.get("deal_funnel", {})) + \
                        b24.fetch_crm_leads(by_uid, config.get("lead_funnel", {}))
                    writes.append(("Б24", "crm_deals", rows, None))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка Битрикс24 (воронки): {e}")
                    traceback.print_exc()
                try:  # «Воронки → Факт»: переходы по стадиям за последние дни (config.funnel_fact_days, по умолчанию 120)
                    since = (dt.date.today() - dt.timedelta(days=int(config.get("funnel_fact_days", 120)))).isoformat()
                    retained = [row[0] for row in con.execute('SELECT id FROM fact_records')]
                    moves, records = b24.fetch_crm_fact(by_uid, since, config.get("deal_funnel", {}), retained=retained)
                    writes.append(("Б24", "stage_moves", moves, None))
                    writes.append(("Б24", "fact_records", records, None))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка Битрикс24 (воронки, факт): {e}")
                    traceback.print_exc()
                try:
                    # записи звонков — по всем сотрудникам с ID в Б24 (раздел «Звонки»), KPI — только с должностью
                    everyone = {int(e["b24_user_id"]): e["login"] for e in config["employees"] if e.get("b24_user_id")}
                    followup_logins = [e["login"] for e in config["employees"] if e.get("position") in ("tender", "pm")]
                    followup_from = date_from
                    if followup_logins:
                        earliest = con.execute("SELECT MIN(dt) FROM activities WHERE kind='call' AND emp IN (" +
                                               ",".join("?" for _ in followup_logins) + ")", followup_logins).fetchone()[0]
                        if earliest:
                            followup_from = min(date_from, dt.date.fromisoformat(earliest[:10]))
                    call_params = lru_cache(maxsize=None)(Engine(con, rules, config).call_params)
                    data = b24.fetch(by_uid, date_from, record_employees=everyone, followup_from=followup_from,
                                     call_params=call_params)
                    if config.get("letters_sheet", {}).get("url"):
                        data.pop("kp_letters", None)  # письма с КП берутся из журнала исходящих (ниже)
                    for table, rows in data.items():
                        writes.append(("Б24", table, rows, B24_DATE_FIELDS.get(table)))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка Битрикс24 (данные для KPI): {e}")
                    traceback.print_exc()
                try:  # задачи с историей для вкладки «Загрузка»: сотрудники из раздела «Сотрудники» с ID в Б24
                    people, ledger = b24.fetch_task_ledger({p["uid"] for p in workload.members(config)}, workload.LOOKBACK_DAYS)
                    writes.append(("Б24", "task_people", people, None))
                    writes.append(("Б24", "task_ledger", ledger, None))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка Битрикс24 (задачи для загрузки): {e}")
                    traceback.print_exc()
                try:
                    rows = task_efficiency.fetch(b24,config["employees"],date_from)
                    writes.append(("Б24","task_efficiency_tasks",rows,None))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка Битрикс24 (месячная эффективность задач): {e}")
                    traceback.print_exc()
            else:
                log.append("Битрикс24 не настроен (bitrix24.webhook)")

            if config.get("letters_sheet", {}).get("url"):
                try:
                    writes.append(("Журнал писем", "kp_letters",
                                   fetch_letters(config["letters_sheet"], emps, date_from, log=log.append), "dt"))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка журнала исходящих писем: {e}")
                    traceback.print_exc()

            if config.get("onec", {}).get("base_url") and "СЕРВЕР-1С" not in config["onec"]["base_url"]:
                try:
                    onec_cfg = config["onec"]
                    field = config.get("bitrix24", {}).get("fields", {}).get("deal_order_1c")
                    sales_ds = onec_cfg.get("datasets", {}).get("sales", {})
                    if field and b24 and sales_ds.get("source") == "sales_by_lead":
                        field = b24.resolve_field("crm.deal.fields", field, "№ заказа клиента 1С")
                    if field and b24 and sales_ds.get("source") == "sales_by_lead":
                        # выручка по заказу клиента, указанному в сделке Б24, — ответственному за сделку
                        by_uid = {int(e["b24_user_id"]): e["onec_manager"] for e in emps
                                  if e.get("b24_user_id") and e.get("onec_manager")}
                        owners = {k: [(by_uid[u], d) for u, d in v if u in by_uid] for k, v in b24.order_owners(field).items()}
                        owners = {k: v for k, v in owners.items() if v}
                        log.append(f"Б24: сделок с номером заказа 1С — {len(owners)}")
                        # те же владельцы заказов — для дебиторки по заказам клиентов
                        onec_cfg = {**onec_cfg, "datasets": {
                            **onec_cfg["datasets"],
                            **{k: {**ds, "order_managers": owners} for k, ds in onec_cfg["datasets"].items()
                               if k in ("sales", "receivables") and isinstance(ds, dict)}}}
                    onec = OneC(onec_cfg, log=log.append)
                    if supplier_directory.is_stale(con) and supplier_directory.refresh(con, onec, log.append) == 'error':
                        status = 'error'
                    managers = {str(e["onec_manager"]).strip().lower(): e["login"] for e in emps if e.get("onec_manager")}
                    data = onec.fetch(con, managers, date_from, date_to)
                    if onec_cfg.get('datasets', {}).get('forwarder_orders', {}).get('source') == 'forwarder_orders':
                        file_entity = onec_cfg['datasets']['forwarder_orders'].get('contract_files_entity')
                        if not file_entity:
                            try:
                                onec._odata(supply_documents.FORWARDER_FILES,
                                            {'$format': 'json', '$select': 'Ref_Key', '$top': 1})
                                file_entity = supply_documents.FORWARDER_FILES
                            except HTTPError as exc:
                                if exc.code not in (403, 404):
                                    status = 'error'
                                log.append(f'1С: справочник файлов поручений экспедитору недоступен (HTTP {exc.code})')
                            except Exception as exc:
                                status = 'error'
                                log.append(f'Ошибка проверки справочника файлов поручений: {exc}')
                        if file_entity:
                            try:
                                forwarder_contracts = supply_documents.fetch_forwarder_contracts(onec, managers, date_from, date_to, file_entity)
                                writes.append(('1С', 'forwarder_contracts', forwarder_contracts, 'dt'))
                            except Exception as e:
                                status = 'error'
                                log.append(f'Ошибка файлов поручений экспедитору из 1С: {e}')
                    supplier_ds = onec_cfg.get("datasets", {}).get("supplier_orders", {})
                    if supplier_ds.get("source") == "supply_requests":
                        try:
                            contract_rows = supply_documents.fetch(onec, supplier_ds, managers, date_from, date_to)
                            writes.append(("1С", "supply_contracts", contract_rows, "dt"))
                        except Exception as e:
                            status = "error"
                            log.append(f"Ошибка договоров снабжения из 1С: {e}")
                    try:  # реестр «Метрики → Отдел продаж»: тендеры, КП и заказы клиентов с начала года
                        register = onec_sales_register.fetch(onec, managers)
                    except Exception as e:  # noqa
                        log.append(f"Реестр продаж из 1С не загружен: {e}")
                    try:  # вкладка «Деньги»: остатки и планы платежей
                        money_data = onec_money.fetch(onec)
                    except Exception as e:  # noqa
                        money_err = f"{type(e).__name__}: {e}"
                        log.append(f"Деньги из 1С не загружены: {e}")
                    for table, rows in data.items():
                        date_field = next((d for t, d in DATASETS.values() if t == table), None)
                        writes.append(("1С", table, rows, date_field))
                except Exception as e:  # noqa
                    status = "error"
                    log.append(f"Ошибка 1С: {e}")
                    traceback.print_exc()
            else:
                log.append("1С не настроена (onec.base_url)")

            if config.get('onec', {}).get('base_url') and 'СЕРВЕР-1С' not in config['onec']['base_url']:
                try:
                    log.append('1С → документы для загрузки сотрудников')
                    workload_onec_data = onec_workload.fetch(OneC(config['onec'], log=log.append), config, date_from)
                except Exception as exc:
                    workload_onec_data = {'rows': [], 'entities': [],
                                          'errors': {'__fetch__': type(exc).__name__}, 'since': date_from.isoformat()}
                if workload_onec_data.get('errors'):
                    status = 'error'
                    for entity, error in workload_onec_data['errors'].items():
                        log.append(f'Ошибка 1С (загрузка сотрудников, {entity}): {error}')

            if operations_enabled and config.get('onec',{}).get('base_url') and 'СЕРВЕР-1С' not in config['onec']['base_url']:
                try:
                    log.append('1С → история панелей продаж и снабжения')
                    operations_data = onec_operations.fetch(OneC(config['onec'],log=log.append),config)
                    if operations_data.get('errors'):
                        operations_error = 'Не загружены источники панели: '+', '.join(operations_data['errors'])
                except Exception as exc:
                    operations_error = 'Ошибка загрузки панели 1С: '+type(exc).__name__

            if operations_enabled and b24:
                required = {'crm_deals','call_records','task_ledger'}
                completed = {table for source,table,_,_ in writes if source=='Б24'}
                if required <= completed:
                    try:
                        if operations_data and not operations_error:
                            current_entities = operations_data.get('entities',[])
                        else:
                            with db_lock():
                                current_entities = operations.snapshot(con,'onec')
                        operations_bitrix = operations.fetch_bitrix(b24,config,current_entities)
                    except Exception as exc:
                        operations_bitrix_error = 'Ошибка загрузки связей панели Б24: '+type(exc).__name__
                else:
                    operations_bitrix_error = 'Не завершена загрузка источников Б24 для панели'

            if writes or workload_onec_data is not None or operations_data is not None or operations_error or operations_bitrix is not None or operations_bitrix_error:
                with db_lock():
                    try:
                        if workload_onec_data is not None:
                            workload.store_onec(con, workload_onec_data)
                        for src, table, rows, date_field in writes:
                            if table == "crm_followups":
                                tender_followups.store(con, rows, followup_from.isoformat())
                                continue
                            if table == "call_records":  # записи звонков копятся, а не перезаписываются
                                call_records.upsert(con, rows, commit=False)
                                continue
                            if table == "task_efficiency_tasks":
                                replace_rows(con,table,rows,commit=False)
                                for employee in config["employees"]:
                                    if employee.get("position") == "supply" and employee.get("b24_user_id"):
                                        con.execute("INSERT OR REPLACE INTO dataset_state VALUES(?,?,?,?)",
                                            ("task_efficiency:"+str(employee["b24_user_id"]),date_from.isoformat(),date_to.isoformat(),dt.datetime.now().isoformat()))
                                continue
                            if table == "leads":
                                rows = qualify_leads(con, rows)
                            # воронки сделок и лидов — срез по всем ответственным, заменяется целиком
                            owners = logins
                            if table in KEEP_UNMAPPED:  # и ответственные не из дашборда («1c:ФИО»)
                                owners = logins + [r[0] for r in con.execute(
                                    f"SELECT DISTINCT emp FROM {table} WHERE emp LIKE ?", (UNMAPPED + "%",))]
                            if table in ("stage_moves", "fact_records"):
                                # История «Воронки → Факт» накапливается; повторная выгрузка обновляет записи по ID.
                                merge_rows(con, table, rows, commit=False)
                            elif table == "receivables" and config.get("onec", {}).get("datasets", {}).get("receivables", {}).get("source") == "order_payments":
                                # Полная выгрузка всех заказов с графиком оплаты, включая старые неоплаченные.
                                replace_rows(con, table, rows, commit=False)
                            else:
                                window_from = supplier_date_from(con, date_from) if src == "1С" and table == "supplier_orders" and \
                                    config.get("onec", {}).get("datasets", {}).get("supplier_orders", {}).get("source") == "supply_requests" else date_from
                                replace_rows(con, table, rows, emps=None if table in ("crm_deals", "task_ledger", "task_people", "supply_contracts", "forwarder_contracts") else owners,
                                             date_field=date_field, date_from=window_from.isoformat(), commit=False)
                            if src == "1С" and table in ("conversion_orders", "kp", "tenders_1c", "supply_funnel", "penalties", "supply_contracts", "forwarder_contracts", "forwarder_orders", "logistics_deliveries", "transport_requests"):
                                con.execute("INSERT OR REPLACE INTO dataset_state VALUES (?,?,?,?)",
                                            (table, date_from.isoformat(), date_to.isoformat(), dt.datetime.now().isoformat()))
                        manual.apply(con)  # ручной ввод руководителя поверх свежей выгрузки
                        if money_data is not None:
                            onec_money.store(con, money_data)
                            log.append(f"1С → деньги: счетов {len(money_data['cash'])}, платежей {len(money_data['plan'])}")
                        elif money_err:
                            onec_money.store_error(con, money_err)
                        if register is not None:
                            new, upd = onec_sales_register.upsert(con, register)
                            log.append(f"1С → реестр продаж: новых {new}, обновлено {upd}")
                        if any(table == "crm_deals" and rows for _, table, rows, _ in writes):
                            new, upd = onec_sales_register.upsert(con, b24_sales_register.from_bitrix(con))
                            log.append(f"Б24 → реестр продаж: новых {new}, обновлено {upd}")
                        if any(table == "clients" for _, table, _, _ in writes):
                            snapshot_clients(con, current_month())
                        if operations_enabled:
                            if operations_data is not None and not operations_error:
                                entities = list(operations_data['entities'])
                                entities.append(operations.source_metadata(operations_data))
                                operations.capture(con,'onec',entities,operations_data.get('events',[]))
                                log.append(f'1С → история панели: документов {len(entities)-1}')
                            elif operations_error:
                                operations.mark_failure(con,'onec',operations_error)
                                status='error'
                                log.append(operations_error)
                            if operations_bitrix is not None:
                                operations.capture_bitrix(con,config,source_data=operations_bitrix)
                                log.append('Б24 → история панели обновлена')
                            elif operations_bitrix_error:
                                operations.mark_failure(con,'bitrix',operations_bitrix_error)
                                status='error'
                                log.append(operations_bitrix_error)
                        con.commit()
                    except Exception as e:  # noqa
                        con.rollback()
                        status = "error"
                        log.append(f"Ошибка записи в базу, данные не изменены: {e}")
                        traceback.print_exc()
                    else:
                        for src, table, rows, _ in writes:
                            log.append(f"{src} → {table}: {len(rows)}")
                        if b24 and any(table == "call_records" for _, table, _, _ in writes):
                            call_records.start_background(con, config)  # аудио — в фоне, после синхронизации
                        if b24 and any(table == "fact_records" for _, table, _, _ in writes):
                            from . import marketing
                            marketing.start_refresh(con, config)
    finally:
        finished = dt.datetime.now().isoformat(timespec="seconds")
        with db_lock():
            try:
                con.execute("INSERT INTO sync_log (started, finished, status, message) VALUES (?,?,?,?)",
                            (started, finished, status, "\n".join(log)))
                con.commit()
            except Exception:
                con.rollback()
                raise
    return {"status": status, "message": "\n".join(log), "finished": finished}


def qualify_leads(con, rows):
    """Лиды с выполненными 5 условиями квалификации: запомнить дату первого обнаружения (lead_qualified)
    и проставить её в qualified_date. Месяц лида потом не меняется, даже если поля изменят или лид проиграют.
    Проигранные (lost) лиды без такой даты не записываются."""
    seen = {r["id"]: r["first_seen"] for r in con.execute("SELECT id, first_seen FROM lead_qualified")}
    now = dt.datetime.now().isoformat(timespec="seconds")
    out = []
    for r in rows:
        full = all(r.get(k) for k in ("need", "budget", "lpr", "solvency", "next_step"))
        if r["id"] in seen:
            r.update(qualified_date=seen[r["id"]], need=1, budget=1, lpr=1, solvency=1, next_step=1)
        elif full and not r.get("lost"):
            con.execute("INSERT INTO lead_qualified VALUES (?,?,?)", (r["id"], r["emp"], now))
            r["qualified_date"] = now
        elif r.get("lost"):
            continue
        out.append(r)
    return out


def snapshot_clients(con, month):
    """Запомнить состояние клиентов на месяц: прошлые месяцы KPI «7 активных клиентов» считаются по снимку,
    а не по текущему состоянию CRM, которое со временем меняется."""
    con.execute("DELETE FROM clients_monthly WHERE month=?", (month,))
    con.execute("INSERT INTO clients_monthly (month, id, emp, name, need, strategy) "
                "SELECT ?, id, emp, name, need, strategy FROM clients", (month,))


def last_sync(con):
    r = con.execute("SELECT * FROM sync_log ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def start_scheduler(con, config):
    minutes = config.get("sync", {}).get("interval_minutes", 60)
    if config.get("mode", "demo") == "demo" or not minutes:
        return

    def loop():
        import time
        while True:
            try:
                delay = 30
                if not is_running():
                    with db_lock():
                        last = last_sync(con)
                    interval = minutes * 60
                    if last:
                        # Access rights require an administrator's action. Keep these
                        # failures on the regular schedule instead of reloading all sources.
                        access_denied = any(f"HTTP Error {code}:" in (last.get("message") or "") for code in (401, 403))
                        retry = last.get("status") != "ok" and not access_denied
                        base = (last.get("finished") if retry else last.get("started")) or last.get("finished")
                        due = dt.datetime.fromisoformat(base) + dt.timedelta(seconds=min(interval, 300) if retry else interval)
                        delay = max(0, min(30, (due - dt.datetime.now()).total_seconds()))
                    else:
                        delay = 0
                    if delay <= 0:
                        print("Автообновление Б24 и 1С: запуск", dt.datetime.now().isoformat(timespec="seconds"), flush=True)
                        result = run(con, config)
                        print("Автообновление Б24 и 1С:", result["status"], flush=True)
                        delay = 30
            except Exception:  # noqa
                traceback.print_exc()
                delay = 30
            # Журнал переживает перезапуск сервера. Короткое ожидание также учитывает ручные обновления.
            time.sleep(delay)

    threading.Thread(target=loop, daemon=True).start()

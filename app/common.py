"""Общие функции: конфиг, база SQLite, даты."""
import calendar
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA_DIR, "kpi.sqlite")

_db_lock = threading.RLock()


def load_json(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return json.load(f)


def load_config():
    path = os.path.join(ROOT, "config.json")
    if not os.path.exists(path):
        path = os.path.join(ROOT, "config.example.json")
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    apply_timezone(config.get("timezone"))
    return config


def apply_timezone(name):
    """Часовой пояс процесса: от него зависят отметки времени синхронизации, «сегодня» в периодах и сроки сессий.
    Нужен, когда сервер работает в UTC. На Windows не применяется — там берётся пояс системы."""
    if name and hasattr(time, "tzset") and os.environ.get("TZ") != name:
        os.environ["TZ"] = name
        time.tzset()


def load_rules():
    return load_json("kpi_rules.json")


SCHEMA = """
CREATE TABLE IF NOT EXISTS gpt_chats (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL, created TEXT, updated TEXT, privacy TEXT);
CREATE TABLE IF NOT EXISTS gpt_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, role TEXT NOT NULL, status TEXT NOT NULL,
 content TEXT, masked_content TEXT, sources TEXT, outbound TEXT, created TEXT, finished TEXT, model TEXT, effort TEXT, month TEXT);
CREATE INDEX IF NOT EXISTS ix_gpt_chat_messages ON gpt_messages(chat_id,id);
CREATE UNIQUE INDEX IF NOT EXISTS ix_gpt_one_turn ON gpt_messages(chat_id) WHERE role='assistant' AND status='running';
CREATE TABLE IF NOT EXISTS gpt_documents (
 id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, name TEXT NOT NULL, content BLOB NOT NULL,
 created TEXT NOT NULL, parent_id TEXT, unit_count INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS ix_gpt_documents_chat ON gpt_documents(chat_id,created);
CREATE TABLE IF NOT EXISTS gpt_image_metadata (
 document_id TEXT PRIMARY KEY REFERENCES gpt_documents(id) ON DELETE CASCADE,
 mime TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL, protected INTEGER NOT NULL DEFAULT 0);
CREATE TRIGGER IF NOT EXISTS delete_gpt_image_metadata AFTER DELETE ON gpt_documents
 BEGIN DELETE FROM gpt_image_metadata WHERE document_id=OLD.id; END;
CREATE TABLE IF NOT EXISTS gpt_document_protection (
 document_id TEXT PRIMARY KEY REFERENCES gpt_documents(id) ON DELETE CASCADE,
 protected INTEGER NOT NULL DEFAULT 0);
CREATE TRIGGER IF NOT EXISTS delete_gpt_document_protection AFTER DELETE ON gpt_documents
 BEGIN DELETE FROM gpt_document_protection WHERE document_id=OLD.id; END;
CREATE TABLE IF NOT EXISTS gpt_document_outputs (
 chat_id TEXT NOT NULL, message_id INTEGER NOT NULL, document_id TEXT NOT NULL,
 PRIMARY KEY(message_id,document_id));
CREATE TRIGGER IF NOT EXISTS delete_gpt_document_outputs AFTER DELETE ON gpt_documents
 BEGIN DELETE FROM gpt_document_outputs WHERE document_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS delete_gpt_message_outputs AFTER DELETE ON gpt_messages
 BEGIN DELETE FROM gpt_document_outputs WHERE message_id=OLD.id; END;
CREATE TABLE IF NOT EXISTS gpt_document_deletions (
 id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, name TEXT NOT NULL, created TEXT,
 parent_id TEXT, size INTEGER, deleted TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gpt_chat_scopes (chat_id TEXT PRIMARY KEY, scope TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gpt_shared_chats (owner TEXT PRIMARY KEY, chat_id TEXT NOT NULL UNIQUE
 REFERENCES gpt_chats(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS gpt_chat_groups (chat_id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gpt_codex_sessions (
 chat_id TEXT PRIMARY KEY, thread_id TEXT UNIQUE, master_hash TEXT NOT NULL, scope TEXT NOT NULL,
 busy INTEGER NOT NULL DEFAULT 0, active_message INTEGER, last_message INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS call_processing_jobs (
 id TEXT PRIMARY KEY, ids TEXT NOT NULL, force INTEGER NOT NULL DEFAULT 0,
 model TEXT NOT NULL, effort TEXT NOT NULL, author TEXT, created TEXT NOT NULL,
 run_at TEXT NOT NULL, started TEXT, finished TEXT, status TEXT NOT NULL,
 total INTEGER NOT NULL, done INTEGER NOT NULL DEFAULT 0, failed INTEGER NOT NULL DEFAULT 0,
 skipped INTEGER NOT NULL DEFAULT 0, current TEXT, message TEXT);
CREATE INDEX IF NOT EXISTS ix_call_jobs_due ON call_processing_jobs(status,run_at);
-- Only the existing weekday job can opt into API processing. No key or transcript here.
CREATE TABLE IF NOT EXISTS call_api_batches (
 job TEXT PRIMARY KEY, phase TEXT NOT NULL, input_id TEXT, remote_id TEXT,
 sent_at TEXT, checked_at TEXT, retries INTEGER NOT NULL DEFAULT 0,
 cancel_requested INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS call_batch_items (
 job TEXT NOT NULL, record TEXT NOT NULL, custom_id TEXT UNIQUE, digest TEXT,
 status TEXT NOT NULL, error TEXT, PRIMARY KEY(job,record));
CREATE INDEX IF NOT EXISTS ix_call_batch_pending ON call_batch_items(record,status);
CREATE TABLE IF NOT EXISTS call_auto_settings (
 id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL,
 model TEXT NOT NULL, effort TEXT NOT NULL, fast INTEGER NOT NULL, period TEXT NOT NULL,
 revision INTEGER NOT NULL, author TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS call_feedback_rechecks (
 id TEXT PRIMARY KEY, record TEXT NOT NULL, author TEXT NOT NULL, revision INTEGER NOT NULL,
 requested_by TEXT, created TEXT, finished TEXT, status TEXT, feedback TEXT,
 before_result TEXT, blind_result TEXT, final_result TEXT, review TEXT, pii TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS ix_feedback_rechecks ON call_feedback_rechecks(record,author,created);


CREATE TABLE IF NOT EXISTS activities (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, kind TEXT, direction TEXT, duration INTEGER,
  is_lpr INTEGER, secretary INTEGER, next_step INTEGER, status TEXT,
  has_protocol INTEGER, has_summary INTEGER, subject TEXT, client TEXT, closed_dt TEXT, contact TEXT);
CREATE INDEX IF NOT EXISTS ix_act ON activities(emp, dt);

CREATE TABLE IF NOT EXISTS crm_followups (
  id TEXT PRIMARY KEY, created TEXT, deadline TEXT, completed INTEGER, subject TEXT, companies TEXT,
  moves INTEGER NOT NULL DEFAULT 0, last_deadline TEXT, override_moves INTEGER, override_baseline INTEGER,
  author TEXT, manual_updated TEXT, observed_at TEXT, present INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_crm_followups_created ON crm_followups(created);

CREATE TABLE IF NOT EXISTS tenders (
  id TEXT PRIMARY KEY, emp TEXT, title TEXT, client TEXT, created TEXT,
  in_work INTEGER, price_review INTEGER, submitted_date TEXT,
  result TEXT, result_date TEXT, price REAL, planned_cost REAL, actual_cost REAL, rejected INTEGER);

CREATE TABLE IF NOT EXISTS deals (
  id TEXT PRIMARY KEY, emp TEXT, title TEXT, client TEXT, created TEXT,
  closed_date TEXT, result TEXT, amount REAL);

-- текущий срез сделок и лидов CRM для вкладки «Воронки» (все ответственные, не только сотрудники с KPI);
-- entity: deal — сделка, lead — лид
CREATE TABLE IF NOT EXISTS crm_deals (
  id TEXT PRIMARY KEY, emp TEXT, responsible_id TEXT, responsible TEXT, category_id TEXT, category TEXT,
  stage_id TEXT, stage TEXT, stage_sort INTEGER, semantic TEXT, title TEXT, client TEXT, amount REAL,
  created TEXT, stage_since TEXT, snapshot TEXT, entity TEXT);

-- Сводка HR содержит только месячные количества без кадровых записей.
CREATE TABLE IF NOT EXISTS hr_trial_report (
 id INTEGER PRIMARY KEY CHECK(id=1), checked TEXT NOT NULL, updated TEXT, error TEXT, payload TEXT);

CREATE TABLE IF NOT EXISTS marketing_months (
 login TEXT NOT NULL, author TEXT NOT NULL, month TEXT NOT NULL, updated TEXT NOT NULL,
 funnel TEXT NOT NULL, trial TEXT NOT NULL, PRIMARY KEY(login,author,month));
CREATE TABLE IF NOT EXISTS marketing_funnel_history (
 login TEXT NOT NULL, author TEXT NOT NULL, before_month TEXT NOT NULL, updated TEXT NOT NULL,
 funnel TEXT NOT NULL, PRIMARY KEY(login,author));
-- «Воронки → Факт»: переходы лидов и сделок по стадиям (crm.stagehistory.list) и карточки этих записей, в том числе закрытых
CREATE TABLE IF NOT EXISTS stage_moves (
  id TEXT PRIMARY KEY, entity TEXT, rid TEXT, category_id TEXT, category TEXT, stage_id TEXT, stage TEXT, stage_sort INTEGER,
  semantic TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS idx_stage_moves_ts ON stage_moves(entity, ts);
CREATE TABLE IF NOT EXISTS fact_records (
  id TEXT PRIMARY KEY, emp TEXT, responsible_id TEXT, responsible TEXT, category_id TEXT, category TEXT,
  stage_id TEXT, stage TEXT, stage_sort INTEGER, semantic TEXT, title TEXT, client TEXT, amount REAL,
  created TEXT, stage_since TEXT, snapshot TEXT, entity TEXT);

CREATE TABLE IF NOT EXISTS leads (
  id TEXT PRIMARY KEY, emp TEXT, title TEXT, first_contact TEXT, qualified_date TEXT,
  need INTEGER, budget INTEGER, lpr INTEGER, solvency INTEGER, next_step INTEGER, status TEXT);

-- когда дашборд впервые увидел у лида все 5 условий квалификации: лид засчитывается в этом месяце навсегда
CREATE TABLE IF NOT EXISTS lead_qualified (
  id TEXT PRIMARY KEY, emp TEXT, first_seen TEXT);

CREATE TABLE IF NOT EXISTS clients (
  id TEXT PRIMARY KEY, emp TEXT, name TEXT, need INTEGER, strategy INTEGER, updated TEXT);

-- состояние клиентов на конец месяца: при синхронизации перезаписывается только текущий месяц
CREATE TABLE IF NOT EXISTS clients_monthly (
  month TEXT, id TEXT, emp TEXT, name TEXT, need INTEGER, strategy INTEGER, PRIMARY KEY (month, id));

CREATE TABLE IF NOT EXISTS kp (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, client TEXT, amount REAL,
  out_of_tender INTEGER, confirmed INTEGER, source TEXT, doc TEXT, ordered INTEGER);

-- проваленные сделки (воронка «Реализация», стадия «Сделка провалена») — KPI 3 тендерного отдела
CREATE TABLE IF NOT EXISTS deal_failures (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, title TEXT, client TEXT, stage TEXT, reason TEXT);

-- тендеры из 1С (ТТК_Тендер): ведущий менеджер и статус — для конверсии тендерного отдела, как в «Отчёте ОП»;
-- ordered — на основании тендера создан заказ клиента
CREATE TABLE IF NOT EXISTS tenders_1c (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, doc TEXT, client TEXT, title TEXT, status TEXT, amount REAL, ordered INTEGER);

-- Orders are counted independently for their sales manager and linked supply responsibles.
CREATE TABLE IF NOT EXISTS conversion_orders (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, doc TEXT, client TEXT, status TEXT, role TEXT,
  order_key TEXT, request_docs TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS dataset_state (
  dataset TEXT PRIMARY KEY, date_from TEXT, date_to TEXT, updated_at TEXT);

-- исходящие письма с КП и вложением в карточках сделок Б24 (подтверждение отправки КП)
CREATE TABLE IF NOT EXISTS kp_letters (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, deal TEXT, subject TEXT);

CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, emp TEXT, title TEXT, created TEXT, deadline TEXT, closed TEXT, status TEXT);

-- задачи Битрикс24 для вкладки «Загрузка» (app/workload.py): открытые и изменённые за полгода, без часов и таймеров.
-- uid — ответственный (ID в Б24), creator — постановщик, control — «принять работу после завершения»,
-- history — JSON [[время, поле, было, стало, кто]] по статусам, срокам, ответственному и результату; время — Екатеринбург
DROP TABLE IF EXISTS workload_tasks;
CREATE TABLE IF NOT EXISTS task_ledger (
  id TEXT PRIMARY KEY, uid INTEGER, title TEXT, status TEXT, priority TEXT, project TEXT, tags TEXT, creator INTEGER,
  control INTEGER, created TEXT, deadline TEXT, closed TEXT, parent TEXT, history TEXT);
-- сотрудники Б24 для «Загрузки»: имя, должность, отдел (ID отдела; названия — config.workload.departments);
-- tracked — входит в панель (workload.include_b24_ids), остальные — только для имён постановщиков
CREATE TABLE IF NOT EXISTS task_people (id TEXT PRIMARY KEY, uid INTEGER, name TEXT, position TEXT, dept TEXT, tracked INTEGER);

-- состав таблицы «Загрузка» и направление сотрудника, независимо от синхронизации источников
CREATE TABLE IF NOT EXISTS workload_member_settings (
  login TEXT PRIMARY KEY, included INTEGER NOT NULL CHECK(included IN (0,1)), direction TEXT,
  updated_by TEXT, updated_at TEXT NOT NULL);

-- документы 1С для «Загрузки», независимый срез по каждому типу документа и сотруднику
CREATE TABLE IF NOT EXISTS workload_onec_documents (
  id TEXT PRIMARY KEY, emp TEXT, entity TEXT, ref TEXT, number TEXT, date TEXT, posted INTEGER,
  deadline TEXT, deadline_source TEXT, closed_at TEXT, owner_field TEXT, url TEXT);
CREATE INDEX IF NOT EXISTS ix_workload_onec_emp ON workload_onec_documents(emp);
CREATE TABLE IF NOT EXISTS workload_onec_state (
  entity TEXT PRIMARY KEY, updated TEXT, since TEXT, error TEXT);

CREATE TABLE IF NOT EXISTS sales (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, doc TEXT, client TEXT, revenue REAL, cost REAL, signed INTEGER,
  signed_date TEXT, due_date TEXT, paid_date TEXT);

CREATE TABLE IF NOT EXISTS receivables (
  id TEXT PRIMARY KEY, emp TEXT, doc TEXT, client TEXT, ship_date TEXT, due_date TEXT,
  paid_date TEXT, amount REAL);

CREATE TABLE IF NOT EXISTS guarantees (
  id TEXT PRIMARY KEY, emp TEXT, kind TEXT, ref TEXT, amount REAL,
  acts_date TEXT, unblock_date TEXT, return_date TEXT);

CREATE TABLE IF NOT EXISTS penalties (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, amount REAL, reason TEXT);

CREATE TABLE IF NOT EXISTS supplier_orders (
  id TEXT PRIMARY KEY, emp TEXT, doc TEXT, dt TEXT, supplier TEXT, lot TEXT, amount_novat REAL,
  planned_date TEXT, actual_date TEXT, complete INTEGER, defect INTEGER, mis_sort INTEGER,
  deferred_share REAL, deferral_days INTEGER,
  kp_count INTEGER, relevant INTEGER, evidence INTEGER, affiliated INTEGER,
  single_source INTEGER, emergency INTEGER, justified INTEGER, customer_order TEXT);

CREATE TABLE IF NOT EXISTS supply_contracts (
  id TEXT PRIMARY KEY, emp TEXT, doc TEXT, dt TEXT, supplier TEXT, request_docs TEXT,
  contract_name TEXT, contract_key TEXT, files TEXT, has_contract INTEGER);
CREATE INDEX IF NOT EXISTS ix_supply_contracts_emp_date ON supply_contracts(emp,dt);

CREATE TABLE IF NOT EXISTS supply_funnel (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, customer_order TEXT, client TEXT, stage TEXT, doc TEXT,
  status TEXT, created_at TEXT, closed_at TEXT, due_at TEXT, order_dt TEXT, suppliers INTEGER);

-- значения, которые руководитель вводит вручную к записям из 1С (срок и дата оплаты реализации, брак, отсрочка…);
-- после каждой синхронизации заново накладываются на таблицу (app/manual.py)
-- заявки на расчёт транспортных расходов (app/onec_logistics.py): все статусы, emp — логист («1c:ФИО» не из дашборда)
CREATE TABLE IF NOT EXISTS transport_requests (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, created_at TEXT, doc TEXT, status TEXT, posted INTEGER, deleted INTEGER,
  sales_manager TEXT, address TEXT, history TEXT, route TEXT, carrier TEXT, cost REAL, due_at TEXT);

-- поручения экспедитору (app/onec_logistics.py): статус ТТК_Статус, плановая отгрузка, emp — ответственный логист
CREATE TABLE IF NOT EXISTS forwarder_orders (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, created_at TEXT, doc TEXT, status TEXT, posted INTEGER, deleted INTEGER,
  ship_date TEXT, delivery_date TEXT, plan_sum REAL, carrier TEXT, route TEXT, fact_sum REAL,
  dop TEXT, dof TEXT, dpp TEXT, dfp TEXT);
CREATE TABLE IF NOT EXISTS forwarder_contracts (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, doc TEXT, carrier TEXT, files TEXT, has_contract INTEGER);

CREATE TABLE IF NOT EXISTS logistics_deliveries (
  id TEXT PRIMARY KEY, emp TEXT, dt TEXT, source_kind TEXT, source_key TEXT, source_doc TEXT,
  order_key TEXT, order_doc TEXT, order_date TEXT, client TEXT, planned_date TEXT, actual_date TEXT,
  order_status TEXT, quote_key TEXT, quote_doc TEXT, quote_date TEXT, delivery_novat REAL,
  comparison_kind TEXT, comparison_key TEXT, comparison_doc TEXT, comparison_date TEXT,
  comparison_amount REAL, comparison_issue TEXT,
  expected_delivery_novat REAL, actual_delivery_novat REAL,
  expected_delivery_vat REAL, actual_delivery_vat REAL, delivery_cost_sources TEXT, delivery_cost_issue TEXT,
  shipment_pct REAL);

-- панель «Метрики → Отдел продаж» (макет «Метрики ОП.xlsx»): реестр объектов и действия вводятся вручную
CREATE TABLE IF NOT EXISTS sales_objects (
  id TEXT PRIMARY KEY, type TEXT, client TEXT, emp TEXT, channel TEXT, stage TEXT, entered TEXT, due TEXT,
  f_req TEXT, f_plant TEXT, f_log TEXT, f_extra TEXT, f_price TEXT, ready TEXT, proof TEXT, handover TEXT, docs TEXT,
  order_1c TEXT, debt REAL, pay_due TEXT, url TEXT, updated_by TEXT, updated_at TEXT,
  source TEXT, status_1c TEXT, amount REAL, stage_auto INTEGER);
CREATE TABLE IF NOT EXISTS sales_actions (
  id TEXT PRIMARY KEY, obj_id TEXT, what TEXT, dept TEXT, executor TEXT, due TEXT, kind TEXT, status TEXT,
  needs_id TEXT, question TEXT, link TEXT, ord INTEGER, updated_by TEXT, updated_at TEXT);

-- вкладка «Деньги»: настройки, строки «кто должен» / «плановые выплаты» (kind in / out) и обещанные клиентами даты оплаты
CREATE TABLE IF NOT EXISTS money_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS money_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, party TEXT, basis TEXT, type TEXT, amount REAL, owed REAL, contract TEXT,
  plan TEXT, approval TEXT, priority TEXT, updated_by TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS money_expect (rec_id TEXT PRIMARY KEY, expected TEXT);
CREATE TABLE IF NOT EXISTS money_hidden_debtor_orders (order_id TEXT PRIMARY KEY NOT NULL);
-- загрузка из 1С: остатки по счетам и кассам, плановые платежи (kind out — выплаты, in — авансы клиентов); правки руководителя — override
CREATE TABLE IF NOT EXISTS money_cash (account TEXT, currency TEXT, amount REAL, last TEXT);
CREATE TABLE IF NOT EXISTS money_plan (
  id TEXT PRIMARY KEY, kind TEXT, source TEXT, doc TEXT, doc_date TEXT, party TEXT, basis TEXT, purpose TEXT, detail TEXT,
  amount REAL, currency TEXT, contract TEXT, plan TEXT, approval TEXT, priority TEXT);
-- фактические поступления и выплаты для плиток периода: документы поступления и полностью оплаченные/закрытые заявки
CREATE TABLE IF NOT EXISTS money_actual (
  id TEXT PRIMARY KEY, kind TEXT, doc TEXT, dt TEXT, amount REAL, currency TEXT);
CREATE TABLE IF NOT EXISTS money_override (id TEXT PRIMARY KEY, plan TEXT, approval TEXT);
-- вкладка «Поставщики»: строки поступлений (in) и возвратов (ret) из 1С, цены и суммы без НДС; supplier_meta — время и ошибка загрузки
CREATE TABLE IF NOT EXISTS supplier_lines (
  id TEXT PRIMARY KEY, kind TEXT, doc TEXT, doc_date TEXT, partner_key TEXT, partner TEXT, inn TEXT, item_key TEXT, item TEXT,
  unit TEXT, qty REAL, amount REAL, currency TEXT);
CREATE INDEX IF NOT EXISTS supplier_lines_partner ON supplier_lines (partner_key, doc_date);
CREATE INDEX IF NOT EXISTS supplier_lines_item ON supplier_lines (item_key, doc_date);
CREATE TABLE IF NOT EXISTS supplier_meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS supplier_directory (
  id TEXT PRIMARY KEY, name TEXT, inn TEXT, fields TEXT);
CREATE TABLE IF NOT EXISTS supplier_region_enrichment (
  supplier_key TEXT PRIMARY KEY, region TEXT, source_url TEXT, source_title TEXT, evidence TEXT, checked_at TEXT);
-- «Заявки поставщикам»: предложения поставщиков из заявок в отдел снабжения (статус «Отработана»), по строке заявки и поставщику;
-- price пусто — поставщика запрашивали, цены нет; best — лучшая цена в строке; chosen — выбран текущим поставщиком строки
CREATE TABLE IF NOT EXISTS supplier_quotes (
  id TEXT PRIMARY KEY, req_id TEXT, req_number TEXT, req_date TEXT, partner_key TEXT, partner TEXT, inn TEXT, item_key TEXT, item TEXT,
  unit TEXT, qty REAL, price REAL, amount REAL, term_days INTEGER, best INTEGER, chosen INTEGER);
CREATE INDEX IF NOT EXISTS supplier_quotes_partner ON supplier_quotes (partner_key, req_date);
CREATE INDEX IF NOT EXISTS supplier_quotes_item ON supplier_quotes (item_key, req_date);

CREATE TABLE IF NOT EXISTS manual_fields (
  tbl TEXT, ref TEXT, field TEXT, value TEXT, author TEXT, updated TEXT,
  PRIMARY KEY (tbl, ref, field));

-- штрафы за нарушение финансовой дисциплины, которые вносит руководитель, и отметка «за месяц штрафов нет»
CREATE TABLE IF NOT EXISTS manual_penalties (
  id INTEGER PRIMARY KEY AUTOINCREMENT, emp TEXT, dt TEXT, amount REAL, reason TEXT, author TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS penalty_checks (
  emp TEXT, month TEXT, author TEXT, updated TEXT, PRIMARY KEY (emp, month));

CREATE TABLE IF NOT EXISTS manual_scores (
  emp TEXT, week TEXT, criterion TEXT, score REAL, comment TEXT, author TEXT, updated TEXT,
  PRIMARY KEY (emp, week, criterion));

CREATE TABLE IF NOT EXISTS monthly_scores (
  emp TEXT, month TEXT, criterion TEXT, score REAL, comment TEXT, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month, criterion));

-- История HR. Храним только сводные показатели и ручные итоги за месяц.
CREATE TABLE IF NOT EXISTS hr_kpi_months (
  month TEXT PRIMARY KEY, updated TEXT NOT NULL, observed TEXT NOT NULL, payload TEXT NOT NULL,
  task_owner INTEGER, tasks_asof TEXT, tasks TEXT);
CREATE TABLE IF NOT EXISTS hr_kpi_inputs (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, month TEXT NOT NULL, code TEXT NOT NULL,
  numerator REAL NOT NULL, denominator REAL NOT NULL CHECK(denominator>0),
  pending_review INTEGER NOT NULL DEFAULT 0,
  comment TEXT NOT NULL, author TEXT NOT NULL, updated TEXT NOT NULL,
  PRIMARY KEY(emp,uid,month,code));

-- Даты и названия для связи приёмов с публикациями. Ни резюме, ни идентификаторов людей из ЗУП.
CREATE TABLE IF NOT EXISTS hr_hires (
  event TEXT PRIMARY KEY, hired_on TEXT NOT NULL, position TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS hr_hires_day ON hr_hires(hired_on);
CREATE TABLE IF NOT EXISTS hr_publications (
  vacancy TEXT NOT NULL, published TEXT NOT NULL, closed TEXT, title TEXT NOT NULL, city TEXT NOT NULL,
  seen_on TEXT NOT NULL, PRIMARY KEY(vacancy,published));
CREATE TABLE IF NOT EXISTS hr_hire_links (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, event TEXT NOT NULL, choice TEXT NOT NULL,
  author TEXT NOT NULL, updated TEXT NOT NULL, approved_on TEXT, task_choice TEXT, confirmed_version TEXT, level TEXT,
  PRIMARY KEY(emp,uid,event));
CREATE TABLE IF NOT EXISTS hr_adaptations (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, event TEXT NOT NULL, passed_on TEXT, author TEXT NOT NULL,
  updated TEXT NOT NULL, PRIMARY KEY(emp,uid,event));
CREATE TABLE IF NOT EXISTS hr_task_approvals (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, project TEXT NOT NULL, task TEXT NOT NULL,
  dates TEXT NOT NULL, author TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(emp,uid,project,task));
CREATE TABLE IF NOT EXISTS hr_project_feeds (
  project TEXT PRIMARY KEY, observed TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hr_probation_months (
  month TEXT PRIMARY KEY, updated TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hr_project_choice (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, since TEXT NOT NULL, project TEXT NOT NULL, title TEXT NOT NULL,
  author TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(emp,uid,since));
CREATE TABLE IF NOT EXISTS hr_project_history (
  emp TEXT NOT NULL, uid INTEGER NOT NULL, month TEXT NOT NULL, project TEXT NOT NULL,
  observed TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(emp,uid,month,project));

CREATE TABLE IF NOT EXISTS logistics_cargo_checks (
  emp TEXT, month TEXT, criterion TEXT, cases INTEGER, damage REAL, comment TEXT, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month, criterion));

CREATE TABLE IF NOT EXISTS logistics_cargo_summary (
  emp TEXT, month TEXT, cargo_value REAL, comment TEXT, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month));

CREATE TABLE IF NOT EXISTS kpi_decisions (
    emp TEXT NOT NULL, month TEXT NOT NULL, code TEXT NOT NULL, kind TEXT NOT NULL,
    ref TEXT NOT NULL, approved INTEGER NOT NULL CHECK (approved IN (0,1)), author TEXT NOT NULL,
    updated TEXT NOT NULL, PRIMARY KEY(emp, month, code, kind, ref)
);
CREATE TABLE IF NOT EXISTS kpi_exclusions (
    emp TEXT NOT NULL, month TEXT NOT NULL, code TEXT NOT NULL, kind TEXT NOT NULL,
    ref TEXT NOT NULL, author TEXT NOT NULL, updated TEXT NOT NULL, label TEXT,
    PRIMARY KEY(emp, month, code, kind, ref)
);
CREATE TABLE IF NOT EXISTS client_approvals (
  emp TEXT, month TEXT, ref TEXT, approved INTEGER, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month, ref));

CREATE TABLE IF NOT EXISTS lead_approvals (
  emp TEXT, month TEXT, ref TEXT, approved INTEGER, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month, ref));

CREATE TABLE IF NOT EXISTS logistics_budget_inclusions (
  emp TEXT, month TEXT, ref TEXT, included INTEGER, author TEXT, updated TEXT,
  PRIMARY KEY (emp, month, ref));

-- Задачи исполнителей/соисполнителей с историей для формулы месячной эффективности.
CREATE TABLE IF NOT EXISTS task_efficiency_tasks (
  id TEXT PRIMARY KEY, title TEXT, responsible_id INTEGER, creator_id INTEGER,
  created TEXT, deadline TEXT, closed TEXT, status TEXT, accomplices TEXT, history TEXT);

CREATE TABLE IF NOT EXISTS plans (
  emp TEXT, month TEXT, metric TEXT, value REAL, PRIMARY KEY (emp, month, metric));

CREATE TABLE IF NOT EXISTS baselines (
  emp TEXT, metric TEXT, value REAL, PRIMARY KEY (emp, metric));

-- сотрудники дашборда (раздел «Сотрудники»); при первом запуске переносятся из config.json (app/employees.py)
CREATE TABLE IF NOT EXISTS help_recipient (id INTEGER PRIMARY KEY CHECK(id=1), login TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retired_logins (login TEXT PRIMARY KEY COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS workmail_accounts (
    login TEXT PRIMARY KEY, mailbox TEXT UNIQUE COLLATE NOCASE NOT NULL, revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sellbird_templates (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, revision TEXT NOT NULL,
    name TEXT NOT NULL, mode TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    document TEXT NOT NULL, intro TEXT NOT NULL, generate_intro INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS sellbird_template_owner ON sellbird_templates(owner, name);
CREATE TABLE IF NOT EXISTS workmail_migrations (name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS workmail_purge_queue (
    login TEXT NOT NULL, mailbox TEXT NOT NULL COLLATE NOCASE, PRIMARY KEY(login,mailbox)
);
CREATE TABLE IF NOT EXISTS department_section_access (department TEXT PRIMARY KEY, sections TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS help_deliveries (
  sender TEXT, request_id TEXT, digest TEXT NOT NULL, recipient INTEGER NOT NULL,
  sent INTEGER NOT NULL DEFAULT 0, busy INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(sender,request_id));
CREATE TABLE IF NOT EXISTS employees (
  login TEXT PRIMARY KEY, name TEXT, department TEXT, title TEXT, position TEXT, b24_user_id INTEGER,
  onec_manager TEXT, visible INTEGER, admin INTEGER, absences TEXT, sort INTEGER, listen_dept INTEGER, view_dept_kpi INTEGER NOT NULL DEFAULT 0,
  view_personnel INTEGER NOT NULL DEFAULT 0);
-- Keep auto-imported dates apart from employees.absences (the manager's own edits).
CREATE TABLE IF NOT EXISTS zup_absence_profiles (
  login TEXT PRIMARY KEY, profile TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS zup_absence_sync (
  id INTEGER PRIMARY KEY CHECK(id=1), source TEXT NOT NULL, checked TEXT NOT NULL,
  updated TEXT, error TEXT, info TEXT);
-- Only aggregate vacancy counters and report labels. Never the imported files or candidate records.
CREATE TABLE IF NOT EXISTS personnel_archived (
  sequence INTEGER PRIMARY KEY AUTOINCREMENT, vacancy TEXT NOT NULL, published TEXT NOT NULL,
  closed TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(vacancy,closed));
CREATE TABLE IF NOT EXISTS personnel_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, created TEXT NOT NULL,
  row_count INTEGER NOT NULL, payload TEXT NOT NULL, base_id INTEGER, is_previous INTEGER NOT NULL DEFAULT 0);

-- записи разговоров из телефонии Б24 (app/call_records.py). Не в SYNC_TABLES: синхронизация обновляет сведения
-- о звонке, но не трогает скачанный файл. id — как у звонка в activities («call» + ID статистики),
-- call_id — CALL_ID телефонии (для методов telephony.*), bindings — привязки дела звонка «DEAL:12,CONTACT:3»,
-- file — путь к аудио относительно папки записей
CREATE TABLE IF NOT EXISTS call_records (
  id TEXT PRIMARY KEY, call_id TEXT, emp TEXT, dt TEXT, direction TEXT, duration INTEGER, phone TEXT,
  crm_entity TEXT, client TEXT, crm_activity_id TEXT, bindings TEXT, bindings_checked TEXT,
  record_file_id TEXT, record_url TEXT, file TEXT, file_size INTEGER, downloaded TEXT,
  attempts INTEGER DEFAULT 0, error TEXT, purged TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS ix_call_records ON call_records(emp, dt);

-- расшифровки записей звонков (app/transcripts.py): segments — JSON [[начало, конец, текст], …] без голосового меню,
-- text — сплошной текст, spent — секунд на распознавание; error/attempts — неудачные попытки
CREATE TABLE IF NOT EXISTS call_transcripts (
  id TEXT PRIMARY KEY, segments TEXT, text TEXT, duration REAL, engine TEXT, spent REAL, created TEXT,
  error TEXT, attempts INTEGER DEFAULT 0);

-- разбор звонков через Codex (app/call_analysis.py): result — JSON с метками вместо персональных данных,
-- pii — таблица замен (только на этом компьютере, удаляется вместе с записью по сроку хранения), roles — роль говорящего
-- по предложениям расшифровки (М — сотрудник, К — собеседник, А — автоответчик, «-» — не определена);
-- version — версия инструкции для Codex (PROMPT_VERSION): разборы прежней версии делаются заново
CREATE TABLE IF NOT EXISTS call_analysis (
  id TEXT PRIMARY KEY, version INTEGER, call_type TEXT, offer INTEGER, agreement INTEGER, result TEXT, roles TEXT,
  pii TEXT, model TEXT, tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, spent REAL, created TEXT,
  error TEXT, attempts INTEGER DEFAULT 0, secretary INTEGER);

-- отметка руководителя к звонку поверх разбора Codex (повторный разбор её не стирает): secretary 1/0
CREATE TABLE IF NOT EXISTS call_marks (
  id TEXT PRIMARY KEY, secretary INTEGER, author TEXT, updated TEXT);

-- Оценка сотрудником разбора своего звонка и результат проверки администратором.
CREATE TABLE IF NOT EXISTS call_feedback (
  record TEXT, author TEXT, rating INTEGER, comment TEXT, criteria TEXT, updated TEXT,
  revision INTEGER, resolved_by TEXT, resolved_at TEXT, resolution TEXT,
  PRIMARY KEY (record, author));

-- журнал прослушиваний записей звонков: кто, какую запись (call_records.id), чей звонок, когда, с какого адреса;
-- result: ok — прослушал, read — открыл расшифровку, denied — запросил чужую запись без прав
CREATE TABLE IF NOT EXISTS listen_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, login TEXT, record TEXT, emp TEXT, ip TEXT, result TEXT);
CREATE INDEX IF NOT EXISTS ix_listen_log ON listen_log(ts);

CREATE TABLE IF NOT EXISTS users (
  login TEXT PRIMARY KEY, pwd_hash TEXT, salt TEXT);

CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY, login TEXT, expires TEXT);

CREATE TABLE IF NOT EXISTS employee_presence (
  login TEXT PRIMARY KEY, last_login INTEGER, last_seen INTEGER NOT NULL);

CREATE TABLE IF NOT EXISTS sync_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, status TEXT, message TEXT);
"""

# таблицы, которые полностью перезаписываются при синхронизации
SYNC_TABLES = ["activities", "tenders", "deals", "crm_deals", "stage_moves", "fact_records", "leads", "clients", "kp", "kp_letters", "tasks", "sales", "supply_contracts", "forwarder_contracts",
               "receivables", "guarantees", "penalties", "supplier_orders", "supply_funnel", "transport_requests", "forwarder_orders", "tenders_1c",
               "deal_failures", "task_ledger", "task_people", "conversion_orders", "task_efficiency_tasks", "logistics_deliveries"]

# столбцы, добавленные после первой версии: в старых базах их создаёт migrate()
ADDED_COLUMNS = {"activities": [("closed_dt", "TEXT"), ("contact", "TEXT")], "tenders_1c": [("ordered", "INTEGER")],
                 "conversion_orders": [("amount", "REAL")],
                 "receivables": [("order_date", "TEXT"), ("planned_amount", "REAL"), ("history", "TEXT")],
                 "sales": [("signed_date", "TEXT"), ("due_date", "TEXT"), ("paid_date", "TEXT")],
                 "crm_deals": [("entity", "TEXT")], "tenders": [("rejected", "INTEGER")],
                 "supply_funnel": [("doc", "TEXT"), ("status", "TEXT"), ("created_at", "TEXT"), ("closed_at", "TEXT"),
                                   ("due_at", "TEXT"), ("order_dt", "TEXT"), ("suppliers", "INTEGER")], "kp": [("doc", "TEXT"), ("ordered", "INTEGER")],
                 "employees": [("listen_dept", "INTEGER"), ("view_dept_kpi", "INTEGER NOT NULL DEFAULT 0"),
                               ("view_personnel", "INTEGER NOT NULL DEFAULT 0")], "call_analysis": [("secretary", "INTEGER")],
                 "transport_requests": [("history", "TEXT"), ("route", "TEXT"), ("carrier", "TEXT"), ("cost", "REAL"), ("due_at", "TEXT")],
                 "forwarder_orders": [("fact_sum", "REAL"), ("dop", "TEXT"), ("dof", "TEXT"), ("dpp", "TEXT"), ("dfp", "TEXT"),
                                      ("carrier_key", "TEXT"), ("carrier_card", "TEXT")],
                 "logistics_deliveries": [("order_status", "TEXT"), ("quote_key", "TEXT"), ("quote_doc", "TEXT"),
                                          ("quote_date", "TEXT"), ("delivery_novat", "REAL"), ("comparison_kind", "TEXT"),
                                          ("comparison_key", "TEXT"), ("comparison_doc", "TEXT"), ("comparison_date", "TEXT"),
                                          ("comparison_amount", "REAL"), ("comparison_issue", "TEXT"),
                                          ("expected_delivery_novat", "REAL"), ("actual_delivery_novat", "REAL"),
                                          ("expected_delivery_vat", "REAL"), ("actual_delivery_vat", "REAL"),
                                          ("delivery_cost_sources", "TEXT"), ("delivery_cost_issue", "TEXT"),
                                          ("shipment_pct", "REAL")],
                 "sales_objects": [("source", "TEXT"), ("status_1c", "TEXT"), ("amount", "REAL"), ("stage_auto", "INTEGER")]}

for _crm_table in ("activities", "call_records", "tenders", "deals", "crm_deals", "fact_records", "deal_failures"):
    ADDED_COLUMNS.setdefault(_crm_table, []).append(("client_ref", "TEXT"))
for _funnel_table in ("crm_deals", "fact_records"):
    ADDED_COLUMNS[_funnel_table].append(("tags", "TEXT"))
ADDED_COLUMNS["workload_onec_documents"] = [("status", "TEXT"), ("payment_pct", "REAL"),
                                           ("receipt_pct", "REAL"), ("closed_at_source", "TEXT")]
ADDED_COLUMNS["task_ledger"] = [("project_id", "TEXT")]
ADDED_COLUMNS["hr_hire_links"] = [("approved_on", "TEXT"), ("task_choice", "TEXT"), ("confirmed_version", "TEXT"), ("level", "TEXT")]
ADDED_COLUMNS["kpi_exclusions"] = [("label", "TEXT")]
ADDED_COLUMNS["clients"] = [("strategy_count", "INTEGER"), ("strategy_date_count", "INTEGER")]
ADDED_COLUMNS["employees"].extend([("sellbird_workspace", "TEXT"), ("sellbird_mail_revision", "TEXT")])
ADDED_COLUMNS["activities"].append(("crm_activity_id", "TEXT"))
ADDED_COLUMNS["activities"].append(("next_step_deadline", "TEXT"))
ADDED_COLUMNS["activities"].append(("company_id", "TEXT"))
ADDED_COLUMNS["activities"].append(("call_started_at", "TEXT"))
ADDED_COLUMNS["crm_followups"] = [("last_deadline", "TEXT")]
ADDED_COLUMNS["call_processing_jobs"] = [("errors", "TEXT")]
ADDED_COLUMNS["supplier_orders"] = [("customer_order_key", "TEXT"), ("customer_order_date", "TEXT"),
                                     ("customer_actual_date", "TEXT"), ("defect_fixed_date", "TEXT"),
                                     ("author_key", "TEXT")]


ADDED_COLUMNS["gpt_messages"] = [("fast", "INTEGER NOT NULL DEFAULT 0")]
ADDED_COLUMNS["call_processing_jobs"].append(("fast", "INTEGER NOT NULL DEFAULT 0"))
ADDED_COLUMNS["call_processing_jobs"].append(("skip_processed", "INTEGER NOT NULL DEFAULT 0"))

def migrate(con):
    for table, cols in ADDED_COLUMNS.items():
        have = table_columns(con, table)
        for name, ctype in cols:
            if name not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ctype}")
    con.commit()


def connect(path=None):
    uri = False
    if path is None:
        configured = load_config().get("database_path")
        if configured:
            # A missing production volume must not silently create an empty dashboard.
            path = (Path(ROOT) / configured).resolve().as_uri() + "?mode=rw"
            uri = True
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
            path = DB_PATH
    con = sqlite3.connect(path, uri=uri, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    migrate(con)
    from .operations import ensure_schema
    ensure_schema(con)
    return con


def db_lock():
    return _db_lock


def table_columns(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


def replace_rows(con, table, rows, emps=None, date_field=None, date_from=None, commit=True):
    """Заменить данные таблицы: удаляет записи сотрудников emps (за период, если задан) и вставляет rows.

    commit=False — не фиксировать транзакцию (вызывающий сам делает commit под db_lock)."""
    cols = table_columns(con, table)
    with _db_lock:
        if emps is None:
            con.execute(f"DELETE FROM {table}")
        else:
            q = f"DELETE FROM {table} WHERE emp IN ({','.join('?' * len(emps))})"
            args = list(emps)
            if date_field and date_from:
                q += f" AND ({date_field} >= ? OR {date_field} IS NULL)"
                args.append(date_from)
            con.execute(q, args)
        for r in rows:
            keys = [k for k in r if k in cols]
            con.execute(
                f"INSERT OR REPLACE INTO {table} ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                [r[k] for k in keys])
        if commit:
            con.commit()


def merge_rows(con, table, rows, commit=True):
    """Добавить или обновить строки по первичному ключу, не удаляя накопленные ранее."""
    cols = table_columns(con, table)
    with _db_lock:
        for r in rows:
            keys = [k for k in r if k in cols]
            con.execute(
                f"INSERT OR REPLACE INTO {table} ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                [r[k] for k in keys])
        if commit:
            con.commit()


# ---------- даты ----------

def parse_date(s):
    if not s:
        return None
    if isinstance(s, (dt.date, dt.datetime)):
        return s if isinstance(s, dt.date) and not isinstance(s, dt.datetime) else s.date()
    s = str(s)[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        for fmt in ("%d.%m.%Y",):
            try:
                return dt.datetime.strptime(s, fmt).date()
            except ValueError:
                pass
    return None


def month_bounds(month):
    y, m = map(int, month.split("-"))
    first = dt.date(y, m, 1)
    last = dt.date(y, m, calendar.monthrange(y, m)[1])
    return first, last


def month_add(month, delta):
    y, m = map(int, month.split("-"))
    idx = y * 12 + (m - 1) + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def quarter_months(month):
    y, m = map(int, month.split("-"))
    q0 = (m - 1) // 3 * 3 + 1
    return [f"{y:04d}-{q0 + i:02d}" for i in range(3)]


def working_days(first, last, holidays, workdays=None):
    """Рабочие дни с first по last включительно. holidays — праздники, workdays — рабочие субботы/воскресенья (переносы)."""
    hol = set(holidays or [])
    extra = set(workdays or [])
    n = 0
    d = first
    while d <= last:
        iso = d.isoformat()
        if (d.weekday() < 5 and iso not in hol) or iso in extra:
            n += 1
        d += dt.timedelta(days=1)
    return n


def business_days_between(a, b, holidays, workdays=None):
    """Количество рабочих дней после a до b включительно (0, если b <= a)."""
    if not a or not b or b <= a:
        return 0
    return working_days(a + dt.timedelta(days=1), b, holidays, workdays)


def weeks_of_month(month):
    """Понедельники недель месяца. Неделя относится к месяцу, на который приходится её четверг,
    поэтому каждая неделя (и её оценка) попадает ровно в один месяц."""
    first, last = month_bounds(month)
    monday = first - dt.timedelta(days=first.weekday())
    if monday + dt.timedelta(days=3) < first:
        monday += dt.timedelta(days=7)
    res = []
    while monday + dt.timedelta(days=3) <= last:
        res.append(monday.isoformat())
        monday += dt.timedelta(days=7)
    return res


def today():
    return dt.date.today()


def current_month():
    t = today()
    return f"{t.year:04d}-{t.month:02d}"

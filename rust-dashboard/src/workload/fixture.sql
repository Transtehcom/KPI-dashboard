-- Local fixtures only. No dashboard state, credentials or customer data.
CREATE TABLE department_section_access(department TEXT PRIMARY KEY, sections TEXT);
INSERT INTO department_section_access VALUES
    ('ОП', '["workload","metrics"]'), ('Основа','["workload"]'),
    ('ОЛ', '["workload","metrics"]'), ('ОС', '["workload","metrics"]'),
    ('', '["workload"]'), ('HR', '["workload"]');
CREATE TABLE task_ledger(
    id TEXT PRIMARY KEY, uid INTEGER, title TEXT, status TEXT, priority TEXT,
    project TEXT, tags TEXT, creator INTEGER, control INTEGER, created TEXT,
    deadline TEXT, closed TEXT, parent TEXT, history TEXT, project_id TEXT);
CREATE TABLE task_people(uid INTEGER, name TEXT);
CREATE TABLE workload_member_settings(
    login TEXT PRIMARY KEY, included INTEGER NOT NULL CHECK(included IN (0,1)),
    direction TEXT, updated_by TEXT, updated_at TEXT NOT NULL);
CREATE TABLE workload_onec_documents(
    id TEXT PRIMARY KEY, emp TEXT, entity TEXT, ref TEXT, number TEXT,
    date TEXT, posted INTEGER, deadline TEXT, deadline_source TEXT, closed_at TEXT,
    owner_field TEXT, url TEXT, status TEXT, payment_pct REAL,
    receipt_pct REAL, closed_at_source TEXT);
CREATE TABLE workload_onec_state(entity TEXT PRIMARY KEY, updated TEXT, since TEXT, error TEXT);
CREATE TABLE operations_events(
    id INTEGER PRIMARY KEY, source TEXT, event_id TEXT, entity_id TEXT,
    event_at TEXT, observed_at TEXT, hash TEXT, payload TEXT);
CREATE TABLE operations_sources(source TEXT PRIMARY KEY, started_at TEXT, updated_at TEXT, error TEXT);
CREATE TABLE operations_source_history(
    id INTEGER PRIMARY KEY, source TEXT, observed_at TEXT, success INTEGER, error TEXT);
CREATE TABLE operations_snapshots(
    id INTEGER PRIMARY KEY, source TEXT, entity_id TEXT, observed_at TEXT, hash TEXT, payload TEXT,
    deleted INTEGER DEFAULT 0, summary TEXT);
CREATE TABLE operations_item_scope(
    id INTEGER PRIMARY KEY, request_id TEXT, item_id TEXT, included INTEGER, reason TEXT, author TEXT, created_at TEXT);
CREATE TABLE operations_price_approval(
    id INTEGER PRIMARY KEY, request_id TEXT, item_id TEXT, supplier_id TEXT, author TEXT, created_at TEXT, target_signature TEXT);
CREATE TABLE operations_deadline_approval(
    id INTEGER PRIMARY KEY, request_id TEXT, due TEXT, reason TEXT, author TEXT, created_at TEXT);

CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY, captured_at TEXT);
INSERT INTO ttk_rust_snapshot VALUES (1,'2026-04-04T12:15:40');
CREATE TABLE department_section_access(department TEXT PRIMARY KEY, sections TEXT);
INSERT INTO department_section_access VALUES ('ОП','["money"]'),('ОС','[]');
CREATE TABLE money_settings(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE money_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT,party TEXT,basis TEXT,type TEXT,amount REAL,owed REAL,
    contract TEXT,plan TEXT,approval TEXT,priority TEXT,updated_by TEXT,updated_at TEXT);
CREATE TABLE money_expect(rec_id TEXT PRIMARY KEY,expected TEXT);
CREATE TABLE money_hidden_debtor_orders(order_id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE money_cash(account TEXT,currency TEXT,amount REAL,last TEXT);
CREATE TABLE money_plan(
    id TEXT PRIMARY KEY,kind TEXT,source TEXT,doc TEXT,doc_date TEXT,party TEXT,basis TEXT,
    purpose TEXT,detail TEXT,amount REAL,currency TEXT,contract TEXT,plan TEXT,approval TEXT,priority TEXT);
CREATE TABLE money_actual(id TEXT PRIMARY KEY,kind TEXT,doc TEXT,dt TEXT,amount REAL,currency TEXT);
CREATE TABLE money_override(id TEXT PRIMARY KEY,plan TEXT,approval TEXT);
CREATE TABLE receivables(
    id TEXT PRIMARY KEY,emp TEXT,doc TEXT,client TEXT,ship_date TEXT,due_date TEXT,paid_date TEXT,amount REAL);

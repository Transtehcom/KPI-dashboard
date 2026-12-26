CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY, captured_at TEXT);
INSERT INTO ttk_rust_snapshot VALUES (1,'2026-04-04T12:15:40');
CREATE TABLE department_section_access(department TEXT PRIMARY KEY,sections TEXT);
INSERT INTO department_section_access VALUES('ОП','["metrics"]'),('ОС','["metrics"]');
CREATE TABLE employees(login TEXT PRIMARY KEY,name TEXT,department TEXT,sort INTEGER,onec_manager TEXT);
INSERT INTO employees VALUES
    ('seller','Seller','ОП',1,'S'),('peer','Peer','ОП',2,'P'),('supply','Supply','ОС',3,'X'),
    ('full','Full department','Отдел продаж',4,'F');
CREATE TABLE sales_objects (
    id TEXT PRIMARY KEY,type TEXT,client TEXT,emp TEXT,channel TEXT,stage TEXT,entered TEXT,due TEXT,
    f_req TEXT,f_plant TEXT,f_log TEXT,f_extra TEXT,f_price TEXT,ready TEXT,proof TEXT,handover TEXT,docs TEXT,
    order_1c TEXT,debt REAL,pay_due TEXT,url TEXT,updated_by TEXT,updated_at TEXT,
    source TEXT,status_1c TEXT,amount REAL,stage_auto INTEGER);
CREATE TABLE sales_actions (
    id TEXT PRIMARY KEY,obj_id TEXT,what TEXT,dept TEXT,executor TEXT,due TEXT,kind TEXT,status TEXT,
    needs_id TEXT,question TEXT,link TEXT,ord INTEGER,updated_by TEXT,updated_at TEXT);
INSERT INTO sales_objects(id,type,client,emp,channel,stage,stage_auto,source,status_1c,amount,order_1c,debt,pay_due) VALUES
    ('Б24-С-77','Сделка','Main','seller','Прямые','КП',1,'1С','Новый',350,'ORD-1',125,'2026-04-05'),
    ('legacy','Исполнение','Imported','peer','Тендеры',null,1,'1С','Заявка',120,null,null,null),
    ('closed','Сделка','Past','seller','Прямые','Закрыто успешно',0,null,null,null,null,null,null);
INSERT INTO sales_actions(id,obj_id,what,dept,executor,due,kind,status,needs_id,ord) VALUES
    ('A1','Б24-С-77','Call','Продажи','Seller','2026-04-04T08:00','Контакт','Открыто','Нет',11);
CREATE TABLE supply_funnel(id TEXT,emp TEXT,customer_order TEXT,stage TEXT,doc TEXT);
INSERT INTO supply_funnel VALUES ('f1','seller','ORD-1','ordered','SUP-1');
CREATE TABLE sales(id TEXT,emp TEXT,doc TEXT,signed INTEGER);
INSERT INTO sales VALUES ('s1','seller','ORD-1',1);
CREATE TABLE receivables(id TEXT,emp TEXT,doc TEXT,amount REAL,due_date TEXT,paid_date TEXT);
CREATE TABLE crm_deals(id TEXT,emp TEXT,client TEXT,client_ref TEXT);
INSERT INTO crm_deals VALUES ('deal77','seller','Main','COMPANY:12');
CREATE TABLE supplier_orders(id TEXT,emp TEXT);
CREATE TABLE forwarder_orders(id TEXT,emp TEXT);
CREATE TABLE transport_requests(id TEXT,emp TEXT,sales_manager TEXT);

INSERT INTO operations_sources(source,started_at,updated_at) VALUES
 ('onec','2026-03-30T06:00:00','2026-04-04T11:00:00'),
 ('bitrix','2026-04-01T10:00:00','2026-04-04T08:30:00');
INSERT INTO operations_source_history(source,observed_at,success,error) VALUES
 ('onec','2026-03-30T06:00:00',1,null),('onec','2026-04-01T11:00:00',1,null),
 ('onec','2026-04-04T11:00:00',1,null),('onec','2026-04-04T11:15:00',0,'retry'),
 ('bitrix','2026-04-01T10:00:00',1,null),('bitrix','2026-04-04T08:30:00',1,null);

INSERT INTO operations_snapshots(source,entity_id,observed_at,payload) VALUES
 ('onec','meta','2026-03-30T06:00:00','{"id":"meta","kind":"source_meta","warnings":["notice","notice",""]}'),
 ('onec','T','2026-04-01T06:00:00','{"id":"T","kind":"tender","date":"2026-04-01","number":"T","owner":"first","due":"2026-04-01","status":"Действует","links":[],"channel":"Тендеры","amount":4500}'),
 ('onec','KP','2026-04-01T10:00:00','{"id":"KP","kind":"kp","date":"2026-04-01T05:30:00+00:00","title":"KP","owner":"first","due":"2026-04-02","status":"Действует","links":["T"]}'),
 ('onec','SO','2026-04-02T10:00:00','{"id":"SO","kind":"order","date":"2026-04-02","number":"SO","owner":"lead","due":"2026-04-05","status":"open","links":["KP","transport"]}'),
 ('onec','SO2','2026-04-02T10:00:00','{"id":"SO2","kind":"order","date":"2026-04-02","number":"SO2","owner":"lead","due":"2026-04-08","status":"open","links":["transport"]}'),
 ('onec','transport','2026-04-02T10:00:00','{"id":"transport","kind":"transport","date":"2026-04-01","number":"ride","owner":"other","sales_owner":"lead","due":"2026-04-03T11:30:00","status":"Отработана","closed_at":"2026-04-02T14:00:00","links":[]}'),
 ('onec','late','2026-04-02T10:00:00','{"id":"late","kind":"tender","date":"2026-04-02","number":"late","owner":"first","due":"2026-04-03","status":"Проиграно"}'),
 ('onec','old','2026-04-01T10:00:00','{"id":"old","kind":"order","date":"2026-04-01","number":"old","owner":"first","due":"2026-04-01","status":"open"}'),
 ('onec','switched','2026-04-01T10:00:00','{"id":"switched","kind":"order","owner":"first","due":"2026-04-01","title":"owner first"}'),
 ('onec','switched','2026-04-03T10:00:00','{"id":"switched","kind":"order","owner":"other","due":"2026-04-06","title":"owner other"}'),
 ('onec','moved','2026-04-01T10:00:00','{"id":"moved","kind":"order","owner":"other","due":"2026-04-01","title":"owner other"}'),
 ('onec','moved','2026-04-03T10:00:00','{"id":"moved","kind":"order","owner":"first","due":"2026-04-06","title":"owner first"}'),
 ('onec','onec:b:supply:r1','2026-04-01T10:00:00','{"id":"onec:b:supply:r1","kind":"supply","date":"2026-04-01","number":"r1","owner":"other","due":"2026-04-01T10:30:00","status":"Отработана","closed_at":"2026-04-01T11:30:00","items":[{"id":"a","item_id":"p","unit_id":"u","unit":"шт","quantity":1,"selected_supplier_id":"s1","selected_price":110,"selected_supplier_name":"vendor","delivery":"self","offers":[{"supplier_id":"s1","price":110,"unit":"шт","quantity":1,"offered_at":"2026-04-01","delivery":"self"}]}]}'),
 ('onec','onec:b:supply:r2','2026-04-02T10:00:00','{"id":"onec:b:supply:r2","kind":"supply","date":"2026-04-02","number":"r2","owner":"other","due":"2026-04-04","status":"Отработана","closed_at":"2026-04-03T11:30:00","items":[{"id":"a","item_id":"p","unit_id":"u","unit":"шт","quantity":2,"delivery":"self","selected_supplier_id":"s2","selected_price":120,"offers":[{"supplier_id":"s2","price":120,"unit":"шт","quantity":2,"offered_at":"2026-04-03","delivery":"self"}]},{"id":"b","quantity":3,"offers":[]}]}'),
 ('onec','onec:b:supply:r3','2026-04-02T10:00:00','{"id":"onec:b:supply:r3","kind":"supply","date":"2026-04-02","number":"r3","owner":"other","sales_owner":"lead","due":"2026-04-03","status":"open","links":["SO"],"items":[{"id":"a","item_id":"p","unit_id":"u","unit":"шт","quantity":2,"delivery":"self"}]}'),
 ('onec','onec:b:supply:r3','2026-04-04T10:00:00','{"id":"onec:b:supply:r3","kind":"supply","date":"2026-04-02","number":"r3","owner":"other","sales_owner":"lead","due":"2026-04-05","status":"open","links":["SO"],"items":[{"id":"a","item_id":"p","unit_id":"u","unit":"шт","quantity":2,"delivery":"self"}]}'),
 ('onec','onec:b:supply:r4','2026-04-04T10:00:00','{"id":"onec:b:supply:r4","kind":"supply","date":"2026-04-04","number":"r4","owner":"first","due":"2026-04-04T12:00:00","status":"open","items":[],"links":[]}'),
 ('onec','onec:b:supply:r5','2026-04-04T10:00:00','{"id":"onec:b:supply:r5","kind":"supply","date":"2026-04-04","number":"r5","owner":"first","due":"2026-04-03","status":"Отработана","items":[],"links":[]}'),
 ('onec','onec:b:supply:r6','2026-04-04T10:00:00','{"id":"onec:b:supply:r6","kind":"supply","date":"2026-04-04","number":"r6","owner":"other","due":"2026-04-03","due_verified":false,"status":"closed","closed_at":"2026-04-04T10:00:00","items":[]}'),
 ('bitrix','deal','2026-04-01T10:00:00','{"id":"deal","kind":"crm_deal","date":"2026-04-01","owner":"first","client":"Client","status":"done","closed_at":"2026-04-01T10:00:00","links":["call"]}'),
 ('bitrix','call','2026-04-01T10:00:00','{"id":"call","kind":"call","owner":"first","title":"first call"}'),
 ('bitrix','act','2026-04-01T10:00:00','{"id":"act","kind":"activity","owner":"lead","title":"meeting","status":"Y","links":["deal"]}'),
 ('bitrix','task','2026-04-01T10:00:00','{"id":"task","kind":"task","owner":"lead","title":"task"}'),
 ('bitrix','standalone','2026-04-01T10:00:00','{"id":"standalone","kind":"call","owner":"first","title":"call"}');
INSERT INTO operations_snapshots(source,entity_id,observed_at,deleted,payload) VALUES
 ('onec','old','2026-04-03T10:00:00',1,'{"id":"old","kind":"order","owner":"first"}');
INSERT INTO operations_events(source,event_id,entity_id,event_at,observed_at,payload) VALUES
 ('onec','e1','T','2026-04-01T11:00:00','2026-04-01T11:00:00','{"id":"e1","entity_id":"T","kind":"submitted","author":"First","at":"2026-04-01T11:00:00","url":"e1cib/data/Document_Заявка?ref=abc"}'),
 ('onec','e2','onec:b:supply:r1','2026-04-01T11:30:00','2026-04-02T09:00:00','{"id":"e2","entity_id":"onec:b:supply:r1","kind":"closed","author":"First","at":"2026-04-01T11:30:00"}'),
 ('onec','e3','onec:b:supply:r2','2026-04-03T11:31:00','2026-04-03T12:00:00','{"id":"e3","entity_id":"onec:b:supply:r2","kind":"closed","author":"lead","at":"2026-04-03T11:31:00","url":"javascript:alert(1)"}'),
 ('bitrix','e4','call','2026-04-02T10:00:00','2026-04-02T11:00:00','{"id":"e4","entity_id":"call","kind":"call","author":2,"at":"2026-04-02T10:00:00"}'),
 ('bitrix','e4','call','2026-04-03T10:00:00','2026-04-03T11:00:00','{"id":"e4","entity_id":"call","kind":"call","author":2,"at":"2026-04-03T10:00:00"}'),
 ('bitrix','e5','act','2026-04-01T11:00:00','2026-04-01T11:00:00','{"id":"e5","entity_id":"act","kind":"meeting_planned","author":"lead","at":"2026-04-01T11:00:00"}'),
 ('bitrix','e6','act','2026-04-02T11:00:00','2026-04-02T11:00:00','{"id":"e6","entity_id":"act","kind":"meeting","author":"lead","at":"2026-04-02T11:00:00"}'),
 ('bitrix','e7','task','2026-04-02T11:00:00','2026-04-02T11:00:00','{"id":"e7","entity_id":"task","kind":"task_completed","author":"lead","at":"2026-04-02T11:00:00"}'),
 ('bitrix','e8','standalone','2026-04-02T11:00:00','2026-04-02T11:00:00','{"id":"e8","entity_id":"standalone","kind":"call","author":"first","at":"2026-04-02T11:00:00","observed_only":true}'),
 ('bitrix','e9','standalone','2026-04-01T09:00:00','2026-04-01T11:00:00','{"id":"e9","entity_id":"standalone","kind":"call","author":"first","at":"2026-04-01T09:00:00"}');
INSERT INTO operations_item_scope(request_id,item_id,included,reason,author,created_at)
 VALUES('onec:b:supply:r2','b',0,'exclude','admin','2026-04-04T09:00:00');

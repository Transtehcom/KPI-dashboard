INSERT INTO money_settings VALUES
    ('asof','2026-04-01'),('adjust','150.01'),('synced_at','2026-03-31T12:00:00'),
    ('client_debt','2050.10'),('client_debt_orders','2'),('client_debt_rows','[{"id":"one","amount":2050.1}]');
INSERT INTO money_cash VALUES
    ('Cash','руб.',1000.20,'2026-03-29'),('Bank','руб.',50.11,'2026-03-30'),
    ('Other','USD',357,'2026-03-10'),('Overdraft','EUR',-158,'2026-03-12');
INSERT INTO money_actual VALUES
    ('in','in','A','2026-04-01',23.55,'руб.'),('out','out','B','2026-04-03',17.14,'руб.'),
    ('early','out','C','2026-03-31',14.15,'руб.'),('usd','in','D','2026-04-02',4,'USD'),
    ('late','out','E','2026-04-09',11,'руб.');
INSERT INTO receivables(id,doc,client,due_date,paid_date,amount) VALUES
    ('visible-0','Visible','Client A','2026-03-25',null,2050.10),
    ('hidden-0','Hidden','Client B','2026-03-28',null,300),
    ('hidden-1','Hidden','Client B','2026-03-29','',400),
    ('zero','Zero','Client C','2026-03-18','',0),
    ('paid','Paid','Client D','2026-03-18','2026-03-19',100);
INSERT INTO money_hidden_debtor_orders VALUES ('hidden');
INSERT INTO money_expect VALUES('visible-0','2026-04-01');
INSERT INTO money_plan(id,kind,source,doc,doc_date,party,basis,purpose,detail,amount,currency,contract,plan,approval,priority) VALUES
    ('pre','in','customer_plan','Q','2026-03-12','Client A','Visible',null,'expected',1000.51,'руб.','2026-03-31','2026-04-02',null,null),
    ('future','in','other',null,null,'Client C',null,null,null,700.51,'руб.',null,'2026-04-01',null,null),
    ('req','out','request','P','2026-03-31','Vendor A','delivery','Доставка','claim',1589.12,'руб.','2026-04-01','2026-04-01','Не согласовано','Обязательный'),
    ('unscheduled','out','request','P',null,'Vendor B','delivery','Доставка',null,150,'руб.',null,null,'Согласовано',null),
    ('unsigned','out','supplier',null,null,'Vendor C','manual','Прочее',null,155,'руб.',null,'2026-04-01','Не согласовано',null),
    ('beyond','out','supplier','D',null,'Vendor D','manual','Доставка',null,320.8,'руб.',null,'2026-04-10','Согласовано',null),
    ('usd1','out','supplier','E',null,'Vendor E','manual','Прочее',null,180,'USD',null,'2026-04-02','Согласовано',null),
    ('usd2','in','customer_plan','F',null,'Client B',null,null,null,210.7,'USD',null,'2026-04-01',null,null);
INSERT INTO money_items(kind,party,basis,type,amount,owed,contract,plan,approval,priority) VALUES
    ('in','Client Z','Manual','Аванс',100.05,70.05,'2026-04-03','2026-04-03',null,null),
    ('out','Vendor X','Manual','Доставка',223.2,null,'2026-04-01','2026-04-03','Согласовано','Отложить');

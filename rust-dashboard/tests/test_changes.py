"""Reference-vs-HTTP mutation tests. Two unrelated disposable SQLite files."""
import json,sqlite3,tempfile,unittest
from pathlib import Path
from http.client import HTTPMessage
from test_http import send,launch,shutdown,cleanup
from app import common,server
import snapshot


class LocalEdits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp=tempfile.TemporaryDirectory()
        cls.addClassCleanup(cleanup,tmp)
        source=Path(tmp.name)
        cls.data=source/"stage"
        cfg={"mode":"live","database_path":"input.sqlite","server":{"secure_cookie":False},
             "operations":{"enabled":True}}
        (source/"config.json").write_text(json.dumps(cfg),encoding="utf-8")
        cls.db=db=common.connect(str(source/"input.sqlite"))
        cls.addClassCleanup(db.close)
        with db:
            for n,pos in enumerate(["pm","tender_lead","tender","supply","logistics","marketing"]):
                db.execute("INSERT INTO employees(login,name,position,admin,visible,sort,absences) VALUES(?,?,?,0,1,?,'[]')",
                           (pos,pos,pos,n))
            db.execute("INSERT INTO employees(login,name,admin,visible,sort,absences) VALUES('qa','QA',1,0,9,'[]')")
            db.execute("UPDATE employees SET b24_user_id=71 WHERE login='marketing'")
            trial={"month":"2026-12","asof":"2026-12-24","cutoff":"2026-12-24","items":{
                "marketing_companies":{"rows":[{"id":"501","stage":"Первый контакт","strict":"review","company":"1"}],
                                       "total":1,"candidates":1,"goal":5},
                "marketing_inbound":{"rows":[],"overdue":[],"recent":0,"unknown":0,"sales":0,"total":0}}}
            db.execute("INSERT INTO marketing_months VALUES('marketing','71','2026-12','2026-12-24','[]',?)",
                       (json.dumps(trial),))
            db.execute("INSERT INTO clients(id,emp) VALUES('acct','tender_lead')")
            db.execute("INSERT INTO leads(id,emp) VALUES('lead','pm')")
            db.execute("INSERT INTO sales(id,emp) VALUES('sale','pm')")
            db.execute("INSERT INTO receivables(id,emp) VALUES('receipt','pm')")
            db.execute("INSERT INTO supplier_orders(id,emp,customer_order_key) VALUES('order','supply','ticket')")
            db.execute("INSERT INTO crm_followups(id,present,moves) VALUES('act',1,2)")
            db.execute("INSERT INTO logistics_deliveries(id,emp,dt,order_key,order_status) VALUES('route','logistics','2026-12-01','doc','ТТК_ВЗакуп')")
            for login in ["qa","pm"]:
                server.set_password(db,login,"synthetic-only")
        snapshot.make(source,cls.data)
        cls.reference=server.App(config=cfg,con=db)
        cls.me=cls.reference.new_session("qa")
        cls.proc,cls.port=launch(cls.data)
        cls.addClassCleanup(shutdown,cls.proc)
        cls.cookies={}
        for login in ["qa","pm"]:
            status,h,_=send(cls.port,"/api/login",dict(login=login,password="synthetic-only"))
            assert status==200
            cls.cookies[login]=h["set-cookie"].split(";",1)[0]
        cls.local=sqlite3.connect((cls.data/"dashboard.sqlite").as_uri()+"?mode=ro",uri=True)
        cls.addClassCleanup(cls.local.close)

    def verify(self,action,data,table,expected=200):
        path="/api/"+action
        h=server.Handler.__new__(server.Handler)
        h.app=self.reference
        h.headers=HTTPMessage()
        h.headers["Cookie"]="kpi_session="+self.me
        h.client_address=("127.0.0.1",1);h.path=path
        h.body=lambda:data
        result=h.api_response('POST',path,{})
        self.assertEqual(result.code,expected,(action,result.data))
        code,headers,body=send(self.port,path,data,self.cookies["qa"])
        self.assertEqual((code,json.loads(body)),(result.code,result.data),action)
        self.assertEqual(headers["x-ttk-engine"],"rust",action)
        def state(con):
            names=[r[1] for r in con.execute(f"pragma table_info({table})")
                   if r[1] not in ("updated","manual_updated","updated_at")]
            return [tuple(r) for r in con.execute(f"SELECT {','.join(names)} FROM {table} ORDER BY rowid")]
        self.assertEqual(state(self.db),state(self.local),action)
        status,_,_=send(self.port,path,data,self.cookies["pm"])
        self.assertEqual(status,403,action)
        self.assertEqual(state(self.db),state(self.local),action)

    def test_dates_are_validated_before_writes(self):
        for value in ("2026-+1","2026- 1","2026-1"):
            with self.subTest(value=value):
                self.verify("plan",dict(emp="pm",month=value,value=11),"plans",400)
        for value in ("2026-1-5","2026-01-05","20260105"):
            with self.subTest(value=value):
                self.verify("score",dict(emp="supply",week=value,criterion="tasks",score=100),"manual_scores",
                            400 if value=="2026-1-5" else 200)
        self.verify("manual",dict(table="sales",ref="sale",field="due_date",value="2026-1-5"),"manual_fields",400)

    def test_plans_and_grades(self):
        for metric in ("gross_profit","revenue"):
            self.verify("plan",dict(emp="pm",month="2026-12",metric=metric,value=21000),"plans")
        self.verify("plan",dict(emp="pm",month="2026-13",value=3),"plans",400)
        self.verify("baseline",dict(emp="pm",value=.67),"baselines")
        for score in [33.3,100,None]:
            self.verify("score",dict(emp="supply",week="2026-12-07",criterion="tasks",score=score,comment="Проверено"),"manual_scores")
            self.verify("month-score",dict(emp="supply",month="2026-12",criterion="docs",score=score,comment="Комментарий"),"monthly_scores")
        self.verify("score",dict(emp="supply",week="2026-12-08",criterion="tasks",score=100),"manual_scores",400)

    def test_manual(self):
        for tbl,ref,field,raw in [
            ("sales","sale","due_date","2026-12-20"), ("receivables","receipt","paid_date","unpaid"),
            ("supplier_orders","order","customer_actual_date","2026-12-02"),
            ("supplier_orders","order","defect",True), ("supplier_orders","order","deferred_share","25,5"),
            ("supplier_orders","order","lot","Проба"), ("supplier_orders","order","deferral_days",2)
        ]:
            for value in (raw,None):
                self.verify("manual",dict(table=tbl,ref=ref,field=field,value=value),"manual_fields")
                self.assertEqual([tuple(r) for r in self.db.execute(f"select * from {tbl}")],self.local.execute(f"select * from {tbl}").fetchall())
        self.verify("manual",dict(table="sales",ref="sale",field="due_date",value="2026-14-48"),"manual_fields",400)

    def test_penalty(self):
        info=dict(emp="tender",month="2026-12")
        self.verify("penalty",dict(info,action="add",dt="2026-12-07",amount="2 300,25",reason="Тест"),"manual_penalties")
        self.verify("penalty",dict(info,action="delete",id=1),"manual_penalties")
        for checked in [True,False]:
            self.verify("penalty",dict(info,action="check",checked=checked),"penalty_checks")

    def test_approvals(self):
        for n in (1,0,None):
            self.verify("client-approval",dict(emp="tender_lead",month="2026-12",ref="acct",value=n),"client_approvals")
            self.verify("lead-approval",dict(emp="pm",month="2026-12",ref="lead",value=n),"lead_approvals")
            self.verify("tender-followup-moves",dict(id="act",value=n),"crm_followups")
        self.verify("logistics-budget-inclusion",dict(emp="logistics",month="2026-12",ref="doc",value=1),"logistics_budget_inclusions")

    def test_marketing_monthly_manual(self):
        for criterion in ("marketing_materials","marketing_crm"):
            args=dict(emp="marketing",month="2026-12",criterion=criterion)
            for score in [100,0,None]:
                self.verify("month-score",dict(args,score=score,comment="План"),"monthly_scores")
            self.verify("month-score",args,"monthly_scores",400)
            self.verify("month-score",dict(args,month="2026-11",score=100),"monthly_scores",400)

    def test_kpi_review_recycle(self):
        employee="/api/employee?login=marketing&month=2026-12"
        bin_url="/api/kpi-deleted?login=marketing&month=2026-12"
        def report(path):
            status,h,body=send(self.port,path,cookie=self.cookies["qa"])
            self.assertEqual(status,200)
            self.assertEqual(h["x-ttk-engine"],"rust")
            return json.loads(body)
        def leads():
            return report(employee)["items"][0]
        record=dict(emp="marketing",month="2026-12",code="marketing_companies",kind="leads",ref="501")
        self.assertEqual(leads()["components"][0]["fact"],1)
        for value in (0,1,None):
            self.verify("kpi-decision",dict(record,value=value),"kpi_decisions")
            self.assertEqual(leads()["components"][0]["fact"],int(value!=0))
        self.verify("kpi-exclusion",dict(record,value=True),"kpi_exclusions")
        self.assertEqual(leads()["review_rows"],[])
        deleted,=report(bin_url)["records"]
        self.assertTrue(deleted["available"])
        self.assertEqual(deleted["ref"],"501")
        self.assertEqual(deleted["author"],"QA")
        self.assertEqual(send(self.port,bin_url,cookie=self.cookies["pm"])[0],403)
        self.verify("kpi-decision",dict(record,value=1),"kpi_decisions",400)
        self.verify("kpi-exclusion",dict(record,value=False,revision="outdated"),"kpi_exclusions",400)
        self.verify("kpi-exclusion",dict(record,value=False),"kpi_exclusions")
        self.assertEqual(leads()["components"][0]["fact"],1)
        self.assertEqual(report(bin_url)["records"],[])
        self.verify("kpi-exclusion",dict(record,value=False,revision=deleted["revision"]),"kpi_exclusions",400)
        self.verify("kpi-decision",dict(record,ref="404",value=1),"kpi_decisions",400)

    def test_logistics_assessment(self):
        from app.logistics_cargo import CRITERIA
        criteria=[dict(criterion=key,cases=idx,damage="1.005",comment="Тест") for idx,(key,_) in enumerate(CRITERIA)]
        body=dict(emp="logistics",month="2026-12",criteria=criteria,cargo_value="203.285",comment="Тест",score=80)
        for table in ("logistics_cargo_checks","logistics_cargo_summary","monthly_scores"):
            self.verify("logistics-cargo-assessment",body,table)
        criteria[0]["cases"]=-1
        self.verify("logistics-cargo-assessment",body,"logistics_cargo_checks",400)


if __name__=="__main__":
    unittest.main()

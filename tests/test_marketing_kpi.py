"""Trial output is attached at the read boundary; payroll and other draft cards stay unchanged."""
import json
import unittest
from http.client import HTTPMessage
from unittest.mock import patch

from app import common, marketing as m, marketing_kpi as trial, marketing_source, section_access, server


class Cache(unittest.TestCase):
    def setUp(self):
        people=[dict(login="boss",name="Руководитель",role="manager"),
                dict(login="author",name="Автор",position="marketing",role="employee",department="Маркетинг",
                     b24_user_id=7,visible=True),
                dict(login="sales",name="Менеджер",position="pm",role="employee",department="ОП",
                     b24_user_id=11,visible=True),
                dict(login="other",name="Сотрудник",role="employee",department="ОП",b24_user_id=12)]
        cfg=dict(mode="demo",employees=people,marketing={"enabled":True,"author_id":7})
        self.con=common.connect(":memory:")
        self.addCleanup(self.con.close)
        self.app=server.App(config=cfg,con=self.con)
        self.person=m.author(self.app.config)
        self.tokens={p["login"]:self.app.new_session(p["login"]) for p in people}
        self.leads=[dict(id=str(i),author="7",owner=str(i+10),semantic="S",status="Успех",
                    created="2026-11-02T10:00:00",tags=["EPC" if i==1 else "БПЛА"]) for i in [1,2]]
        self.funnel=m.enrich(self.leads,7,{},{"1":[],"2":[]},[],{"11":"Менеджер","12":"Сотрудник"},"2026-11-30")
        self.trial=dict(preliminary=True,month="2026-11",items={})
        self.months={"2026-11":(self.funnel,self.trial)}

    def api(self,path,who,query,status=200):
        h=server.Handler.__new__(server.Handler)
        h.app=self.app
        h.path=path
        h.headers=HTTPMessage()
        h.client_address=("127.0.0.1",1)
        if who:h.headers["Cookie"]="kpi_session="+self.tokens[who]
        res=h.api_response("GET",path,query)
        self.assertEqual(res.code,status)
        return res.data

    def test_isolated_kpi_and_cache(self):
        before=self.app.engine.overview("2026-11")
        m.save(self.con,self.person,self.months,"2026-11-30T23:59:00")
        after=self.app.engine.overview("2026-11")
        self.assertEqual(before["totals"],after["totals"])
        for who in ("boss","author"):
            res=self.api("/api/employee",who,{"login":"author","month":"2026-11"})
            self.assertEqual(res["marketing_trial"],self.trial)
            self.assertEqual(res["payout"],0)
            self.assertTrue(all(i["status"]=="draft" and i["pct"] is None for i in res["items"]))
        self.api("/api/employee","other",{"login":"author","month":"2026-11"},403)
        self.assertNotIn("marketing_trial",self.api("/api/employee","boss",{"login":"sales","month":"2026-11"}))
        self.assertNotIn("marketing_trial",self.api("/api/employee","boss",{"login":"author","month":"2026-10"}))

    def test_access_rules_before_counts_tags_and_drilldown(self):
        m.save(self.con,self.person,self.months,"2026-11-30T23:59:00")
        q={"kind":"marketing"}
        self.api("/api/funnel",None,q,401)
        with patch.object(marketing_source.Reader,"call",side_effect=AssertionError):
            self.assertEqual(self.api("/api/funnel","boss",q)["steps"]["total"],2)
            personal=self.api("/api/funnel","sales",q)
            self.assertEqual(personal["steps"]["total"],1)
            self.assertNotIn("БПЛА",json.dumps(personal,ensure_ascii=False))
            self.assertEqual(self.api("/api/funnel","sales",dict(q,manager="12"))["steps"]["total"],0)
            self.app.user("sales")["view_dept_kpi"]=True
            self.assertEqual(self.api("/api/funnel","sales",q)["steps"]["total"],2)
            section_access.save(self.con,"ОП",["kpi"],["ОП"])
            self.api("/api/funnel","sales",q,403)
            self.api("/api/funnel","boss",dict(q,date_from="2026-11-30",date_to="2026-11-02"),400)

    def test_wrong_profile_and_stale_results(self):
        self.assertFalse(m.report(self.con,self.app.config)["available"])
        m.save(self.con,self.person,self.months,"2026-11-30T23:59:00")
        m.save(self.con,self.person,{"2026-11":([],self.trial)},"2026-11-30T10:00:00")
        self.assertEqual(m.report(self.con,self.app.config)["steps"]["total"],2)
        self.app.config["marketing"]["author_id"]=9
        self.assertFalse(m.report(self.con,self.app.config)["available"])
        self.assertIsNone(m.read_trial(self.con,self.app.config,"author","2026-11"))

    def test_two_business_days_and_unknown_owner(self):
        records=[dict(id=str(i),stage="Не обработан",created=day,department=dep) for i,(day,dep) in enumerate([
            ("2026-11-20","ОП"),("2026-11-20","Маркетинг"),("2026-11-23","Маркетинг"),
            ("2026-11-24","Маркетинг"),("2026-11-20",None)])]
        result=trial.backlog(records,"2026-11-25",{})
        self.assertEqual(len(result["overdue"]),1)
        self.assertEqual(result["unknown"],1)
        self.assertEqual(result["sales"],1)
        self.assertEqual(result["recent"],2)

    def test_discipline_and_tagged_assignments(self):
        def task(i,deadline,closed,tags):
            return dict(id=str(i),created="2026-11-01T10:00:00",status="5" if closed else "2",uid=7,creator=11,
                        deadline="2026-11-"+deadline+"T10:00:00",closed=("2026-11-"+closed+"T10:00:00" if closed else None),
                        history="[]",tags=json.dumps(tags),parent="",control=False,
                        brief=i==1,formal=True,has_files=True)
        jobs=[task(1,"04","04",[trial.TAGS["materials"]]),task(2,"08","09",[trial.TAGS["crm"]]),
              task(3,"16",None,[trial.TAGS["instructions"]]),task(4,"28",None,[])]
        groups=trial._tasks({"tasks":dict(rows=jobs,parents=[])},7,"2026-11","2026-11-18T12:00:00",{})
        self.assertEqual(groups["all"]["rate"],33.3)
        self.assertEqual(groups["all"]["future"],1)
        self.assertEqual(groups["groups"]["materials"]["brief"],1)
        self.assertEqual(groups["groups"]["crm"]["late"],1)
        self.assertEqual(groups["groups"]["instructions"]["open"],1)


class DisplayTest(unittest.TestCase):
    def test_trial_ratios_have_no_payout_or_new_grades(self):
        items=dict(marketing_companies=dict(candidates=51,goal=50),
                   marketing_investments=dict(candidates=3,goal=10),
                   marketing_inbound=dict(overdue=[{}],unknown=0,recent=1),
                   marketing_discipline=dict(ontime=2,due=5))
        scores=m.indicators({"items":items})
        self.assertEqual(len(scores),6)
        self.assertEqual(scores["marketing_companies"],1)
        self.assertEqual(scores["marketing_investments"],.30)
        self.assertEqual(scores["marketing_inbound"],0)
        self.assertAlmostEqual(scores["marketing_discipline"],.4/.95)
        self.assertIsNone(scores["marketing_crm"])
        self.assertIsNone(scores["marketing_materials"])
        items["marketing_discipline"]["due"]=0
        items["marketing_inbound"]=None
        self.assertIsNone(m.indicators({"items":items})["marketing_inbound"])
        self.assertIsNone(m.indicators({"items":items})["marketing_discipline"])

    def test_inbound_zero_is_not_missing_but_incomplete_or_unknown_is_not_success(self):
        for evidence, score in (
            (dict(overdue=[],unknown=0,recent=0),1.0),
            (dict(overdue=[],unknown=0,recent=1),1.0),
            (dict(overdue=[],unknown=2,recent=0),None),
            (dict(overdue=[{"id":"100"}],unknown=2,recent=0),0.0),
            (dict(overdue=[],recent=0),None),
            (dict(unknown=0,recent=0),None),
            (dict(overdue=[],unknown=0,recent=0,total=1,sales=0),None),
            ({},None), (None,None)
        ):
            with self.subTest(queue=evidence):
                self.assertEqual(m.indicators({"items":{"marketing_inbound":evidence}})["marketing_inbound"],score)

    def test_tag_selection_and_department_are_applied_within_permissions(self):
        rows=[dict(id=str(n),created="2026-12-03",tags=[tag],owner=str(n),manager="Name "+str(n),
                   company=None,taken=None,meeting=None,request=None,first=None,no_touch=False,
                   unknown_touch=False,distributed=None,check=[],deals=[]) for n,tag in [(1,"EPC"),(2,"БПЛА"),(3,"Скрытый")]]
        cfg={"employees":[{"b24_user_id":n,"department":"ОП" if n==1 else "ОС"} for n in (1,2,3)]}
        args=dict(permitted={"1","2"},tag=["EPC","БПЛА"])
        result=m.summarize(rows,cfg,**args)
        self.assertEqual(result["steps"]["total"],2)
        self.assertNotIn("Скрытый",str(result))
        self.assertEqual(m.summarize(rows,cfg,department="ОС",**args)["steps"]["total"],1)

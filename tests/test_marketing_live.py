"""Monthly marketing KPI ownership, scoring, rights and payroll regression checks."""
import datetime as dt
from http.client import HTTPMessage
import unittest
from unittest.mock import patch

from app import common, marketing, server


class LiveMarketingTest(unittest.TestCase):
    month = "2026-12"

    def setUp(self):
        today = patch("app.engine.today", return_value=dt.date(2026, 12, 18))
        today.start()
        self.addCleanup(today.stop)
        self.con = common.connect(":memory:")
        self.addCleanup(self.con.close)
        cfg = {"mode": "demo", "marketing": {"author_id": 7, "enabled": True}, "employees": [
            dict(login="boss", name="Администратор", role="manager"),
            dict(login="test", name="Маркетолог", position="marketing", role="employee",
                 department="Маркетинг", visible=True, b24_user_id=7),
            dict(login="other", name="Другой сотрудник", role="employee", department="ОП", b24_user_id=8)
        ]}
        self.app = server.App(config=cfg, con=self.con)
        self.author = marketing.author(self.app.config)
        self.sessions = {e["login"]:self.app.new_session(e["login"]) for e in cfg["employees"]}
        self.items = {
            "marketing_companies": self.leads(37),
            "marketing_investments": self.leads(3),
            "marketing_inbound": dict(overdue=[dict(id="33"), dict(id="34")], recent=6, unknown=0),
            "marketing_crm": dict(audit={"total":100}, issues=[{"id":"555"}]),
            "marketing_materials": dict(rows=[], total=0),
            "marketing_discipline": dict(due=5, ontime=2, late=3, future=2, rows=[]),
        }
        self.update()

    @staticmethod
    def leads(n):
        rows = [dict(id=str(j+1), company=str(800+j), strict="review", reason="review")
                for j in range(n)]
        return dict(rows=rows, candidates=n, goal=50, total=n, eligible=n)

    def update(self):
        snapshot = dict(month=self.month, asof=self.month+"-18T10:00:00", items=self.items, preliminary=True)
        marketing.save(self.con, self.author, {self.month:([],snapshot)}, snapshot["asof"])

    def request(self, who="boss", body=None, path="/api/employee", status=200):
        h = server.Handler.__new__(server.Handler)
        h.app, h.path = self.app, path
        h.headers = HTTPMessage()
        h.headers["Cookie"] = "kpi_session="+self.sessions[who]
        h.client_address = ("127.0.0.1",1)
        h.body = lambda: body
        res = h.api_response("POST" if body is not None else "GET", path,
                             {"login":"test", "month":self.month})
        self.assertEqual(res.code,status)
        return res.data

    def score(self, criterion, value, who="boss", status=200, **extra):
        data = dict(emp="test", month=self.month, criterion=criterion, score=value, comment="Проверено")
        self.request(who, {**data, **extra}, "/api/month-score", status)

    def decide(self, ref, value, code="marketing_companies", who="boss", status=200,
               endpoint="/api/kpi-decision"):
        self.request(who, dict(emp="test",month=self.month,code=code,kind="leads",ref=ref,value=value),
                     endpoint, status)

    def test_record_controls_for_inbound_crm_materials_and_discipline(self):
        def set_row(code,kind,ref,value,remove=False,who="boss",status=200):
            self.request(who,dict(emp="test",month=self.month,code="marketing_"+code,
                                  kind=kind,ref=ref,value=value),
                         "/api/kpi-exclusion" if remove else "/api/kpi-decision",status)
        def group():
            return dict(total=3,due=2,ontime=1,late=1,open=0,future=1,
                        rows=[dict(id=str(n),status=status,brief=False)
                              for n,status in enumerate(("ok","late","future"),1)])
        self.items["marketing_inbound"].update(
            recent=1,rows=[dict(id="33",days=3),dict(id="34",days=4),dict(id="35",days=1)],
            processed=dict(total=2,converted=[dict(id="36")],rejected=[dict(id="37")],unknown=0))
        self.items["marketing_crm"].update(client_ids=["555","666"],audit={"total":2},
                                           instructions=group(),crm=group())
        self.items["marketing_materials"]=group()
        self.items["marketing_discipline"]=group()
        self.update()
        self.score("marketing_crm",80)
        self.score("marketing_materials",70)
        card=self.request()
        inbound,crm,materials,disc=card["items"][2:]
        self.assertEqual([len(x["review_rows"]) for x in (inbound,crm,materials,disc)],[5,8,3,3])
        self.assertEqual(inbound["payout"],0)
        set_row("inbound","incoming","33",1,who="test",status=403)
        set_row("inbound","incoming","33",1)
        set_row("inbound","incoming","34",True,remove=True)
        set_row("inbound","converted","36",0)
        set_row("inbound","rejected","37",True,remove=True)
        set_row("crm","company","555",1)
        set_row("crm","company","666",True,remove=True)
        set_row("crm","instructions","2",1)
        set_row("crm","crm","1",False,remove=True)
        set_row("materials","materials","1",0)
        set_row("discipline","discipline","2",1)
        set_row("discipline","discipline","404",1,status=400)
        self.update()
        reviewed=self.request()
        q,c,m,d=reviewed["items"][2:]
        self.assertEqual(q["payout"],1500)
        self.assertEqual(c["payout"],crm["payout"])
        self.assertEqual(m["payout"],materials["payout"])
        self.assertEqual(d["pct"],1)
        details=reviewed["marketing_evidence"]["items"]
        self.assertEqual(details["marketing_inbound"]["processed"]["total"],0)
        self.assertEqual(details["marketing_crm"]["audit"]["total"],1)
        self.assertEqual(details["marketing_crm"]["issues"],[])
        self.assertEqual(details["marketing_crm"]["instructions"]["ontime"],2)
        self.assertEqual(details["marketing_crm"]["crm"]["ontime"],1)
        self.assertEqual(details["marketing_materials"]["ontime"],0)
        self.assertEqual(details["marketing_discipline"]["due"],2)
        set_row("inbound","incoming","34",False,remove=True)
        set_row("discipline","discipline","2",None)
        q,c,m,d=self.request()["items"][2:]
        self.assertEqual(q["payout"],0)
        self.assertEqual(d["pct"],disc["pct"])

    def test_scored_month_matches_all_surfaces(self):
        card = self.request()
        self.assertFalse(card["draft"])
        self.assertNotIn("marketing_trial",card)
        self.assertIn("marketing_evidence",card)
        self.assertEqual((card["salary"],card["kpi_bonus"]),(100000,10000))
        self.assertEqual([x["amount"] for x in card["items"]],[2500,2000,1500,1500,1500,1000])
        self.assertEqual([x["payout"] for x in card["items"]],[1850,600,0,0,0,420])
        self.assertEqual([x["status"] for x in card["items"][3:5]],["awaiting"]*2)
        self.assertEqual(card["payout"],2870)
        self.assertEqual(card["share"],.287)
        self.assertEqual(self.request("test")["payout"],card["payout"])
        overview = self.request(path="/api/overview")
        self.assertEqual(overview["totals"]["fund"],10000)
        self.assertEqual(overview["totals"]["payout"],2870)
        self.assertEqual(overview["totals"]["items"],6)
        self.assertEqual(overview["groups"][0]["employees"][0]["trend"][-1]["payout"],2870)
        self.assertNotIn("trial",overview["groups"][0])
        self.assertNotIn("review_rows",str(overview))
        self.assertEqual(self.request(path="/api/employee-trend")["trend"][-1]["payout"],2870)

    def test_monthly_grades_use_actual_plan_percentage_and_can_be_cleared(self):
        self.score("marketing_crm",80)
        self.score("marketing_materials",45)
        self.assertEqual(self.request()["payout"],2870+1200+750)
        self.score("marketing_materials",90)
        self.update()
        self.assertEqual(self.request()["payout"],2870+1200+1500)
        self.score("marketing_crm",None)
        self.score("marketing_materials",0)
        result = self.request()
        self.assertEqual(result["payout"],2870)
        self.assertEqual(result["items"][3]["status"],"awaiting")
        self.assertEqual(result["items"][4]["pct"],0)
        self.assertEqual(result["items"][4]["manual"]["scores"]["marketing_materials"]["comment"],"Проверено")

    def test_permissions_and_periods_are_checked_on_write(self):
        self.request("other", status=403)
        self.score("marketing_crm",100,who="test",status=403)
        self.score("marketing_crm",100,month="2026-11",status=400)
        self.score("marketing_crm",100,month="2027-01",status=400)
        self.score("marketing_materials",101,status=400)
        self.score("marketing_materials",True,status=400)
        self.score("marketing_crm",-1,status=400)
        self.score("marketing_inbound",100,status=400)
        self.decide("1",0,who="test",status=403)
        self.decide("9999",0,status=400)
        self.assertEqual(self.request()["payout"],2870)

    def test_processed_counters_are_clickable_but_have_no_effect_on_payroll(self):
        goals=[tuple(r.get(k) for k in ("payout","status","pct")) for r in self.request()["items"]]
        jobs=self.items["marketing_inbound"]
        jobs["processed"]=dict(total=2,unknown=0,converted=[dict(id="91")],rejected=[dict(id="92")])
        self.update()
        for role in ("boss","test"):
            results=self.request(role)
            self.assertEqual(goals,[(r["payout"],r["status"],r["pct"]) for r in results["items"]])
            shown=results["marketing_evidence"]["items"]["marketing_inbound"]["processed"]
            self.assertEqual((shown["total"],shown["converted"][0]["id"],shown["rejected"][0]["id"]),(2,"91","92"))
        jobs.update(overdue=[],recent=1)
        self.update()
        self.assertEqual(self.request()["items"][2]["payout"],1500)
        jobs["processed"]=None
        self.update()
        self.assertEqual(self.request()["items"][2]["payout"],1500)
        self.app.user("other").update(department=self.author["department"],view_dept_kpi=True)
        self.assertNotIn("marketing_evidence",self.request("other"))

    def test_each_record_decision_has_its_own_scope(self):
        self.decide("1",0)
        self.assertEqual(self.request()["payout"],2820)
        self.decide("1",None)
        self.decide("1",True,code="marketing_investments",endpoint="/api/kpi-exclusion")
        self.update()
        self.assertEqual(self.request()["payout"],2670)
        self.decide("1",False,code="marketing_investments",endpoint="/api/kpi-exclusion")
        self.assertEqual(self.request()["payout"],2870)

    def test_company_is_counted_once_and_projects_need_independent_confirmation(self):
        for key in ("marketing_companies","marketing_investments"):
            self.items[key]["rows"].append(dict(id="100", company="800", strict="repeat",
                                                reason="review"))
        self.update()
        self.decide("100",1)
        self.assertEqual(self.request()["payout"],2870)
        self.decide("100",1,code="marketing_investments")
        self.assertEqual(self.request()["payout"],3070)

    def test_full_month_capped_and_not_retroactive(self):
        self.items["marketing_companies"] = self.leads(53)
        self.items["marketing_investments"] = self.leads(11)
        self.items["marketing_inbound"].update(overdue=[])
        self.items["marketing_discipline"].update(ontime=5,late=0)
        self.update()
        self.score("marketing_crm",100)
        self.score("marketing_materials",100)
        self.assertEqual(self.request()["payout"],10000)
        self.assertEqual(self.request(path="/api/overview")["totals"]["full"],1)
        self.assertEqual(self.app.engine.overview("2026-11")["totals"]["fund"],0)
        self.assertTrue(self.app.engine.compute("test","2026-11")["draft"])

    def test_confirmed_zero_without_recent_inbound_leads_is_full_credit_everywhere(self):
        from app.marketing_kpi import backlog
        cfg = {"marketing":{"inbound_excluded_ids":[90]}}
        sales = [dict(id=str(n), owner_id=11, department="ОП", stage="Не обработан",
                      created="2026-12-01") for n in range(21)]
        skipped = [dict(id=str(30+n), owner_id=90, department="ОС", stage="Не обработан",
                        created="2026-12-01") for n in range(2)]
        for rows in (sales + skipped, [], sales, skipped):
            with self.subTest(count=len(rows)):
                queue = backlog(rows, "2026-12-18T10:27:00", cfg)
                self.assertEqual((queue["recent"],queue["unknown"],len(queue["overdue"])),(0,0,0))
                self.items["marketing_inbound"] = queue
                self.update()
                card = self.request()
                point = card["items"][2]
                component = point["components"][0]
                self.assertEqual((component["fact"],component["target"],component["pct"]),(0,0,1))
                self.assertEqual((point["pct"],point["status"],point["payout"]),(1,"met",1500))
                self.assertEqual(card["payout"],4370)
                self.assertEqual(self.request("test")["payout"],4370)
                self.assertEqual(self.request(path="/api/overview")["totals"]["payout"],4370)
                self.assertEqual(self.request(path="/api/employee-trend")["trend"][-1]["payout"],4370)
                self.assertEqual(card["trend"][11]["payout"],4370)
                self.assertEqual(marketing.indicators({"items":self.items})["marketing_inbound"],1)

    def test_last_overdue_lead_can_be_excluded_and_restored_without_affecting_processed_counts(self):
        from app.marketing_kpi import backlog
        queue=backlog([dict(id="98",owner_id=8,department="ОС",stage="Не обработан",
                            created="2026-12-14")],"2026-12-18",{})
        queue["processed"]=dict(total=1,converted=[dict(id="100")],rejected=[],unknown=3)
        self.items["marketing_inbound"]=queue
        self.update()
        for excluded,expected in ((False,0),(True,1500),(False,0)):
            self.request("boss",dict(emp="test",month=self.month,code="marketing_inbound",kind="incoming",
                                     ref="98",value=excluded),"/api/kpi-exclusion")
            card=self.request()
            self.assertEqual(card["items"][2]["payout"],expected)
            self.assertEqual(card["marketing_evidence"]["items"]["marketing_inbound"]["processed"]["total"],1)

    def test_missing_data_does_not_create_a_full_payment(self):
        self.items["marketing_inbound"]=None
        self.items["marketing_discipline"].update(ontime=0,due=0)
        self.update()
        card=self.request()
        self.assertIsNone(card["items"][2]["pct"])
        self.assertIsNone(card["items"][5]["pct"])
        self.items["marketing_inbound"]=dict(overdue=[],unknown=1,recent=1)
        self.update()
        self.assertIsNone(self.request()["items"][2]["pct"])
        self.app.config["marketing"]["author_id"]=90
        changed=self.app.engine.compute("test",self.month)
        self.assertEqual(changed["payout"],0)
        self.assertTrue(all(i["pct"] is None for i in changed["items"]))

    def test_full_month_absence_has_no_fund_or_grades(self):
        self.author["absences"]=[{"from":"2026-12-01","to":"2026-12-31","kind":"vacation"}]
        card=self.app.engine.compute("test",self.month)
        self.assertTrue(card["absent"])
        self.assertEqual(card["payout"],0)
        self.assertEqual(self.app.engine.overview(self.month)["totals"]["fund"],0)

    def test_department_view_sees_amounts_without_crm_rows_or_manager_comments(self):
        self.app.user("other").update(department=self.author["department"],view_dept_kpi=True)
        self.score("marketing_crm",80)
        owner = self.request("test")
        other = self.request("other")
        self.assertEqual(other["payout"],owner["payout"])
        self.assertEqual(other["payout"],4070)
        self.assertNotIn("marketing_evidence",other)
        self.assertTrue(all("manual" not in i and "review_rows" not in i for i in other["items"]))
        self.assertNotIn("Проверено",str(other))
        self.assertIn("Проверено",str(self.request("test")))
        self.assertIn("marketing_evidence",self.request())
        self.score("marketing_crm",100,who="other",status=403)
        self.decide("1",0,who="other",status=403)
        self.app.user("other")["view_dept_kpi"]=False
        self.request("other",status=403)

    def test_snapshot_without_old_trial_flag_and_reload_after_a_manual_correction(self):
        self.decide("1",0)
        evidence=dict(month=self.month, asof="2026-12-18T11:00:00", items=self.items)
        self.items["marketing_companies"]=self.leads(39)
        marketing.save(self.con,self.author,{self.month:([],evidence)},evidence["asof"])
        refreshed=self.request()
        self.assertEqual(refreshed["items"][0]["components"][0]["fact"],38)
        self.assertEqual(refreshed["payout"],2920)
        self.assertNotIn("preliminary",refreshed["marketing_evidence"])
        self.update()
        self.assertEqual(self.request()["payout"],2920)

    def test_absence_of_snapshot_does_not_create_perfect_scores_or_pay_the_full_amount(self):
        with self.con:
            self.con.execute("DELETE FROM marketing_months")
        card=self.request()
        self.assertFalse(card["draft"])
        self.assertNotIn("marketing_evidence",card)
        self.assertEqual(card["payout"],0)
        self.assertTrue(all(i["pct"] is None for i in card["items"]))
        self.assertEqual([x["status"] for x in card["items"][3:5]],["awaiting","awaiting"])
        self.assertEqual(self.request(path="/api/overview")["totals"]["items_met"],0)

    def test_absent_employee_cannot_be_graded_and_wrong_writer_cannot_set_a_marketing_grade(self):
        self.author["absences"]=[{"from":"2026-12-01","to":"2026-12-31","kind":"vacation"}]
        self.score("marketing_crm",100,status=400)
        self.request("boss",dict(emp="test",week="2026-12-14",criterion="marketing_crm",score=100),
                     "/api/score",400)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM monthly_scores").fetchone()[0],0)

    def test_trial_chart_does_not_repeat_a_live_month_with_uncorrected_values(self):
        self.decide("1",0)
        self.month="2026-11"
        self.update()
        archived=self.request()
        self.assertTrue(archived["draft"])
        self.assertEqual(archived["payout"],0)
        self.assertEqual([r["month"] for r in archived["marketing_trend"]],["2026-11"])
        self.assertNotIn("marketing_evidence",archived)

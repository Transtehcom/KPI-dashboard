"""Live HR cards use the standard engine. All inputs are synthetic."""
from datetime import date
from http.client import HTTPMessage
import json
import unittest
from unittest.mock import patch

from app import common, server, hr_trial as source


class HRLive(unittest.TestCase):
    def setUp(self):
        day = patch("app.engine.today", return_value=date(2026,12,21))
        day.start()
        self.addCleanup(day.stop)
        self.db = common.connect(":memory:")
        self.addCleanup(self.db.close)
        cfg = {"mode":"demo", "employees":[
            dict(login="director",name="Директор",role="manager",b24_user_id=1),
            dict(login="hr",name="Руководитель ОУП",role="employee",visible=True,
                 position="hr",department="ОУП",b24_user_id=15),
            dict(login="other",name="Другой сотрудник",role="employee",department="ОУП",b24_user_id=20)
        ]}
        self.app = server.App(config=cfg,con=self.db)
        self.config = self.app.config
        self.config.update(mode="live",zup={"base_url":"https://example.test/ZUP/",
            "user":"sample-user","password":"fixture-password","hr_trial":{
            "enabled":True,"months":["2026-11","2026-12"],"hr_user_id":15,"supervisor_ids":[1]}})
        self.tokens = {e["login"]:self.app.new_session(e["login"]) for e in self.config["employees"]}
        self.hires=[source.Hire("office",str(i),date(2026,11,2),3) for i in range(4)]
        self.leave=[]
        self.refresh()

    def refresh(self, asof=date(2026,12,21)):
        with patch("app.zup_hr.fetch",return_value=(asof,self.hires,self.leave)):
            self.assertTrue(source.refresh(self.db,self.config))

    def api(self,path,role="director",month="2026-12",data=None,expect=200):
        h=server.Handler.__new__(server.Handler)
        h.app, h.path = self.app,path
        h.headers=HTTPMessage()
        h.client_address=("127.0.0.1",1)
        if role:
            h.headers["Cookie"]="kpi_session="+self.tokens[role]
        h.body=lambda:data
        result=h.api_response("GET" if data is None else "POST",path,{"login":"hr","month":month})
        self.assertEqual(result.code,expect,result.data.get("error"))
        return result.data

    def card(self,month="2026-12",role="director"):
        return self.api("/api/employee",role,month)

    def save(self,code,top,bottom,month="2026-12",role="director",expect=200,**other):
        status=self.db.execute("SELECT updated FROM hr_kpi_inputs WHERE emp='hr' AND month=? AND code=?",
                               (month,"hr_"+code)).fetchone()
        other.setdefault("revision", status[0] if status else "")
        inp=dict(emp="hr",month=month,code="hr_"+code,numerator=top,denominator=bottom,
                 comment="Проверено",**other)
        self.api("/api/hr-input",role,month,inp,expect)

    def test_live_structure_and_missing_data(self):
        card=self.card()
        self.assertFalse(card["draft"])
        self.assertEqual([i["amount"] for i in card["items"]],[2000,2000,2000,2000,1000,1000])
        self.assertEqual((card["salary"],card["kpi_bonus"]),(100000,10000))
        self.assertTrue(all(i["components"] and i["components"][0]["source"] for i in card["items"]))
        self.assertTrue(all("draft_notes" not in i for i in card["items"]))
        self.assertIsNone(card["items"][3]["pct"])
        self.assertIsNone(card["items"][1]["pct"])
        self.assertEqual(card["payout"],0)
        self.assertTrue(self.card("2026-10")["draft"])
        self.assertEqual(self.card("2026-10")["kpi_bonus"],0)
        self.assertEqual(self.api("/api/bootstrap")["hr_login"],"hr")
        self.assertFalse(self.api("/api/bootstrap")["positions"]["hr"]["draft"])

    def test_persist_manual_totals_run_standard_rounding_and_clear(self):
        self.save("vacancy_time",56,2)
        self.save("productivity",120,2)
        self.save("automation",1,2)
        self.save("discipline",2,3)
        self.refresh()
        card=self.card()
        self.assertEqual([x["payout"] for x in card["items"]],[1000,0,1000,0,500,670])
        self.assertEqual(card["payout"],3170)
        self.assertEqual(card["trend"][11]["payout"],3170)
        self.assertEqual(self.api("/api/employee-trend")["trend"][-1]["payout"],3170)
        self.assertEqual(card["items"][5]["hr_input"]["comment"],"Проверено")
        self.save("vacancy_time",0,2)
        self.assertEqual(self.card()["items"][0]["payout"],2000)
        self.save("automation",0,2)
        self.assertEqual(self.card()["items"][4]["pct"],0)
        self.save("automation",None,None,clear=True)
        self.assertIsNone(self.card()["items"][4]["pct"])

    def test_turnover_uses_unrounded_ratio_strictly_less_than_ten_percent(self):
        self.hires=[source.Hire("office",str(i),date(2026,11,2),3) for i in range(10)]
        self.leave=[source.Leave("office","1",date(2026,12,3),"included")]
        self.refresh(date(2027,2,2))
        nov=self.card("2026-11")
        self.assertEqual(nov["items"][3]["pct"],0)
        self.assertEqual(nov["items"][3]["payout"],0)
        self.assertIsNone(self.card()["items"][3]["pct"])
        self.hires.append(source.Hire("office","extra",date(2026,11,2),3))
        self.refresh(date(2027,2,2))
        self.assertEqual(self.card("2026-11")["items"][3]["pct"],1)
        self.save("probation",10,11,month="2026-11")
        self.assertEqual(self.card("2026-11")["items"][1]["pct"],1)

    def test_inputs_require_rights_and_current_roster(self):
        self.api("/api/employee",role="other",expect=403)
        self.save("automation",1,1,role="hr",expect=403)
        self.save("automation",1,1,role="other",expect=403)
        self.save("probation",1,1,expect=400)
        self.save("probation",2,3,month="2026-11",expect=400)
        self.save("turnover",1,1,expect=400)
        for a,b in [(1,0),(-1,1),(1.2,2),(True,1),("bad",2),(float("nan"),1)]:
            self.save("vacancy_time",a,b,expect=400)
        self.save("discipline",11,10,expect=400)
        self.save("automation",1,1,month="2027-01",expect=400)
        self.save("automation",1,1,month="2026-10",expect=400)
        self.save("discipline",1,2)
        self.app.user("other")["view_dept_kpi"]=True
        peer=self.card(role="other")
        self.assertNotIn("hr_input",str(peer))
        self.assertNotIn("Проверено",str(peer))
        self.assertNotIn("hr_summary",peer)
        self.assertEqual(peer["payout"],self.card()["payout"])
        self.app.user("hr")["b24_user_id"]=88
        self.assertEqual(self.app.engine.compute("hr","2026-12")["payout"],0)
        self.save("discipline",1,2,expect=400)

    def test_monthly_absence_and_no_synthetic_pass(self):
        self.app.user("hr")["absences"]=[{"from":"2026-12-01","to":"2026-12-31","kind":"vacation"}]
        card=self.card()
        self.assertTrue(card["absent"])
        self.assertTrue(all(i["status"]=="absent" for i in card["items"]))
        self.assertEqual(self.api("/api/overview")["totals"]["fund"],0)
        self.save("automation",1,1,expect=400)

    def test_open_cohort_shows_provisional_value_but_no_early_award(self):
        nov=self.card("2026-11")
        current=nov["items"][3]
        self.assertEqual(current["status"],"hr_observing")
        self.assertEqual((current["components"][0]["fact"], current["pct"]), (0,1))
        self.assertEqual((current["payout"],current["estimated_payout"]),(0,2000))
        self.assertEqual(nov["items"][1]["status"],"hr_observing")
        self.assertIsNone(nov["items"][1]["pct"])
        self.assertTrue(nov["outside_fund"])
        self.assertEqual(self.api("/api/overview",month="2026-11")["totals"]["fund"],0)
        self.assertEqual(self.api("/api/overview")["totals"]["fund"],10000)
        self.refresh(date(2027,2,2))
        final=self.card("2026-11")["items"][3]
        self.assertEqual((final["payout"],final["status"]),(2000,"met"))
        self.assertNotIn("estimated_payout",final)

    def test_superseded_revision_and_zero_restoration(self):
        self.save("automation",1,2)
        self.save("automation",0,2,revision="",expect=400)
        self.assertEqual(self.card()["items"][4]["payout"],500)
        self.save("automation",0,2)
        self.assertEqual(self.card()["items"][4]["payout"],0)
        self.assertEqual(self.card()["items"][4]["hr_input"]["numerator"],0)

    def test_known_task_efficiency_does_not_replace_overall_points(self):
        now="2026-12-19T10:00:00"
        self.db.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                        (now, now, "ok", "Б24 → task_ledger"))
        self.db.execute("""INSERT INTO task_ledger(id,uid,creator,title,status,created,deadline,closed,history)
                        VALUES('x',15,1,'test','5','2026-12-01','2026-12-12','2026-12-10','[]')""")
        item=self.card()["items"][5]
        self.assertEqual(item["status"],"awaiting")
        self.assertEqual(item["payout"],0)
        self.assertTrue(item["components"][1]["informative"])
        self.assertEqual(item["components"][1]["fact"],1)
        self.save("discipline",7.5,10)
        self.assertEqual(self.card()["items"][5]["payout"],750)

    def test_rolling_window_preserves_months_and_inputs_after_rollover(self):
        conf=self.config["zup"]["hr_trial"]
        self.assertEqual(source.periods(conf,date(2027,1,1)),["2026-11","2026-12","2027-01"])
        self.assertEqual(source.periods(conf,date(2027,3,7)),["2026-12","2027-01","2027-02","2027-03"])
        self.save("productivity",40,1,month="2026-11")
        self.save("productivity",30,1)
        self.refresh(date(2027,2,28))
        with patch("app.hr_trial.periods", wraps=source.periods) as original:
            # Explicitly simulate a later snapshot without altering the machine clock.
            def months(options, today=None):
                return ["2026-12","2027-01","2027-02","2027-03"] if today else options["months"]
            original.side_effect=months
            self.refresh(date(2027,3,1))
        archived=self.card("2026-11")
        self.assertTrue(archived["hr_summary"]["archived"])
        self.assertEqual(archived["items"][2]["payout"],1500)
        self.assertEqual(archived["items"][3]["payout"],2000)
        self.assertIn(-10,[i["value"] for i in self.card()["items"][2]["extra"]])

    def test_probation_values_need_review_if_hired_count_changed(self):
        self.refresh(date(2027,2,28))
        self.save("probation",4,4,month="2026-11")
        self.assertEqual(self.card("2026-11")["items"][1]["payout"],2000)
        self.hires.append(source.Hire("office","late",date(2026,11,1),3))
        self.refresh(date(2027,2,28))
        again=self.card("2026-11")["items"][1]
        self.assertEqual(again["payout"],0)
        self.assertIsNone(again["pct"])
        self.assertIn("Число принятых",again["hr_note"])

    def test_expired_probation_does_not_convert_an_unverified_count_to_payment(self):
        self.save("probation",4,4,month="2026-11")
        initial=self.card("2026-11")["items"][1]
        self.assertEqual((initial["payout"],initial["estimated_payout"]),(0,2000))
        self.refresh(date(2027,2,28))
        result=self.card("2026-11")["items"][1]
        self.assertEqual((result["status"],result["payout"]),("awaiting",0))
        self.save("probation",4,4,month="2026-11")
        self.assertEqual(self.card("2026-11")["items"][1]["payout"],2000)

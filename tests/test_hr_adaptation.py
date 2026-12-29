"""Monthly HR adaptation is independent of the ZUP probation outcome."""
from datetime import date
import json
import unittest
from unittest.mock import patch
from app import hr_trial as source, section_access
import test_hr_live as legacy


def hire(n, day="2026-10-05",duration=3):
    return source.Hire("demo-office",str(n),date.fromisoformat(day),duration,
                       "Тестовая должность","Сотрудник "+str(n))


class Adaptation(unittest.TestCase):
    api = legacy.HRLive.api
    card = legacy.HRLive.card
    save = legacy.HRLive.save

    def setUp(self):
        legacy.HRLive.setUp(self)
        self.config["zup"]["hr_trial"]["months"]=["2026-11","2026-12","2027-01","2027-02"]
        self.leave=[]
        self.hires=[hire(1)]
        self.observe()

    def refresh(self,asof=date(2026,12,21)):
        legacy.HRLive.refresh(self,asof)

    def observe(self,at="2027-02-20"):
        self.stamp=date.fromisoformat(at)
        self.refresh(self.stamp)

    def view(self,month="2026-12",role="director"):
        with patch("app.engine.today",return_value=self.stamp):
            return self.card(month,role)

    def roster(self,month="2026-12",role="director"):
        return self.view(month,role)["hr_controls"]["adaptation"]

    def mark(self,month,value,role="hr",index=0,expect=200,**fields):
        row=self.roster(month)["rows"][index]
        data=dict(event=row["event"],revision=row["revision"],passed_on=value)
        self.post(month,[{**data,**fields}],role,expect)

    def post(self,month,changes,role="hr",expect=200):
        with patch("app.engine.today",return_value=self.stamp):
            self.api("/api/hr-adaptation",role,month,dict(emp="hr",month=month,changes=changes),expect)

    def review(self,month,event,value,exclude=False,expect=200):
        with patch("app.engine.today",return_value=self.stamp):
            self.api("/api/kpi-exclusion" if exclude else "/api/kpi-decision","director",month,
                     dict(emp="hr",month=month,code="hr_productivity",kind="productivity",
                          ref=event,value=value),expect)

    def test_october_hire_can_finish_before_rollout_and_restore_without_touching_kpi_two(self):
        before=self.view("2026-11")
        self.assertEqual(len(before["hr_controls"]["adaptation"]["rows"]),1)
        self.mark("2026-11","2026-10-24")
        for month in ("2026-11","2026-12","2027-01"):
            card=self.view(month)
            self.assertEqual(card["hr_controls"]["adaptation"]["rows"],[])
            self.assertEqual(card["items"][2]["payout"],2000)
            self.assertEqual(card["items"][2]["pct"],1)
        self.assertEqual(before["hr_controls"]["quality"],self.view("2026-11")["hr_controls"]["quality"])
        self.assertTrue(self.view("2026-12")["hr_controls"]["quality"]["rows"][0]["active"])
        old=self.roster("2026-11")["previous"][0]
        self.post("2026-11",[dict(event=old["event"],revision=old["revision"],passed_on=None)],role="director")
        self.assertEqual(len(self.roster()["rows"]),1)

    def test_november_or_december_completion_hides_only_in_following_months(self):
        self.hires=[hire(1),hire(2,"2026-10-06")]
        self.observe()
        self.mark("2026-11","2026-11-28")
        self.assertEqual(self.roster("2026-11")["passed"],1)
        self.assertEqual(self.roster("2026-11")["plan"],2)
        self.assertEqual(self.view("2026-11")["items"][2]["payout"],1000)
        self.assertEqual([r["name"] for r in self.roster()["rows"]],["Сотрудник 2"])
        self.mark("2026-12","2026-12-10",role="director")
        self.observe()
        self.assertEqual(self.roster()["passed"],1)
        self.assertEqual(self.view()["items"][2]["payout"],2000)
        self.assertEqual(self.roster("2027-01")["plan"],0)
        self.assertEqual(self.roster("2026-11")["passed"],1)
        self.assertEqual(self.roster("2026-11")["rows"][1]["state"],"pending")
        self.assertIsNone(self.view("2026-11")["items"][2]["review_rows"][1]["auto"])

    def test_three_month_boundary_is_inclusive_then_expires_until_month_end(self):
        for day,state in (("2027-01-01","pending"),("2027-01-05","pending"),("2027-01-06","expired"),
                          ("2027-01-31","expired")):
            with self.subTest(day=day):
                self.observe(day)
                r=self.roster("2027-01")["rows"][0]
                self.assertEqual((r["state"],r["deadline"]),(state,"2027-01-05"))
        self.mark("2027-01","2027-01-06",expect=400)
        self.mark("2027-01","2027-01-05")
        self.assertEqual(self.roster("2027-01")["passed"],1)
        self.mark("2027-01",None)
        self.observe()
        self.assertEqual(self.roster("2027-01")["expired"],1)
        self.assertEqual(self.roster("2027-02")["rows"],[])
        self.assertEqual(self.view("2027-02")["items"][2]["payout"],2000)

    def test_one_out_of_five_is_four_hundred_and_departures_are_failed(self):
        self.hires=[hire(1,"2026-09-10"),hire(2),hire(3,"2026-10-12"),hire(4,"2026-11-01"),
                    hire(5,"2026-11-08"),hire(6,"2026-12-03",0)]
        self.leave=[source.Leave("demo-office","3",date(2026,12,11),"excluded")]
        self.observe()
        self.mark("2026-12","2026-12-15",index=1)
        c=self.view()
        q=c["hr_controls"]["adaptation"]
        self.assertEqual((q["plan"],q["passed"],q["expired"],q["dismissed"],q["pending"]),(5,1,1,1,2))
        self.assertEqual((c["items"][2]["pct"],c["items"][2]["payout"]),(.2,400))
        self.assertNotIn("hr_input",c["items"][2])
        self.assertEqual(c["trend"][11]["payout"],c["payout"])
        self.assertNotIn("Сотрудник 3",[r["name"] for r in self.roster("2027-01")["rows"]])
        self.mark("2026-12","2026-12-12",index=2,expect=400)
        self.save("productivity",1,2,expect=400)
        self.assertEqual(self.view()["items"][2]["payout"],400)

    def test_review_and_exclusion_only_affect_their_indicator(self):
        self.hires=[hire(1),hire(2,"2026-10-06")]
        self.observe()
        self.mark("2026-12","2026-12-02")
        q=self.roster()
        event=q["rows"][0]["event"]
        self.review("2026-12",event,0)
        self.assertEqual(self.roster()["passed"],0)
        self.assertEqual(self.roster("2027-01")["plan"],2)
        self.review("2026-12",event,None)
        self.assertEqual(self.roster()["passed"],1)
        self.assertEqual(self.roster("2027-01")["plan"],1)
        self.review("2026-12",q["rows"][1]["event"],True,exclude=True)
        self.assertEqual(self.view()["items"][2]["payout"],2000)
        self.assertEqual(self.view()["hr_controls"]["quality"]["watch"],2)
        self.review("2026-12",q["rows"][1]["event"],False,exclude=True)
        self.assertEqual(self.view()["items"][2]["payout"],1000)

    def test_role_checks_privacy_revisions_and_atomic_validation(self):
        self.hires=[hire(1),hire(2)]
        self.observe("2026-12-21")
        rows=self.roster(role="hr")["rows"]
        self.assertEqual(len(rows),2)
        for day in ("2026-10-04","2026-12-22","2026-02-30",False,[],{},17):
            self.mark("2026-12",day,expect=400)
        self.mark("2026-12","2026-11-01",role="other",expect=403)
        self.mark("2026-12","2026-11-01",role=None,expect=401)
        self.mark("2026-12","2026-11-01",event="missing",expect=400)
        first=dict(event=rows[0]["event"],revision="",passed_on="2026-12-02")
        second=dict(event=rows[1]["event"],revision="",passed_on="2026-10-01")
        self.post("2026-12",[first,second],expect=400)
        self.assertEqual(self.roster()["passed"],0)
        self.post("2026-12",[first])
        self.post("2026-12",[first],expect=400)
        self.app.user("other")["view_dept_kpi"]=True
        self.assertNotIn("Сотрудник 1",str(self.view(role="other")))
        self.assertNotIn("hr_controls",self.view(role="other"))
        self.assertNotIn("Сотрудник 1",str(self.api("/api/overview")))
        self.assertNotIn("Сотрудник 1",str(self.app.engine.compute("hr","2026-12")))
        section_access.save(self.db,"ОУП",["calls"],["ОУП"])
        self.post("2026-12",[dict(second,passed_on="2026-12-12")],expect=403)
        self.assertNotIn("Сотрудник 1",str(list(map(tuple,self.db.execute("SELECT * FROM hr_adaptations")))))

    def test_empty_plan_is_distinct_from_missing_data_and_five_still_adapting(self):
        self.hires=[hire(i,"2026-11-01") for i in range(5)]
        self.observe("2026-12-23")
        self.assertEqual(self.roster()["plan"],5)
        self.assertEqual((self.view()["items"][2]["pct"],self.view()["items"][2]["payout"]),(0,0))
        self.assertEqual(self.view("2026-11")["items"][2]["payout"],0)
        self.mark("2026-12","2026-12-16")
        self.assertEqual(self.view()["items"][2]["payout"],400)
        with self.db:
            self.db.execute("DELETE FROM hr_probation_months WHERE month='2026-11'")
        self.assertEqual(self.view("2026-11")["items"][2]["payout"],0)
        self.assertEqual(self.view("2026-11")["items"][2]["status"],"nodata")

    def test_first_month_is_a_preview_only_until_the_exact_anniversary(self):
        self.hires=[hire(i,"2026-12-"+day) for i,day in enumerate(("21","22","25"),1)]
        self.observe("2026-12-29")
        december=self.roster()
        self.assertEqual((december["plan"],december["rows"],december["upcoming"]),(0,[],[]))
        self.assertEqual(self.view()["items"][2]["payout"],2000)
        self.assertEqual(self.view()["hr_controls"]["quality"]["watch"],3)
        self.observe("2027-01-01")
        january=self.roster("2027-01")
        self.assertEqual([x["eligible_on"] for x in january["upcoming"]],
                         ["2027-01-21","2027-01-22","2027-01-25"])
        self.assertEqual(january["plan"],0)
        self.assertEqual(self.view("2027-01")["items"][2]["review_rows"],[])
        self.app.user("other")["view_dept_kpi"]=True
        self.assertNotIn("hr_controls",self.view("2027-01","other"))
        self.assertNotIn("Сотрудник 1",json.dumps(self.view("2027-01","other"),ensure_ascii=False))
        for day,count in (("20",0),("21",1),("22",2),("25",3)):
            self.observe("2027-01-"+day)
            q=self.roster("2027-01")
            self.assertEqual((q["plan"],len(q["upcoming"])),(count,3-count))
        self.mark("2027-01","2027-01-24")
        self.assertEqual(self.view("2027-01")["items"][2]["payout"],660)

    def test_no_first_month_result_after_early_departure_and_month_end_clamping(self):
        self.hires=[hire(1,"2027-01-31"),hire(2,"2027-01-20")]
        self.leave=[source.Leave("demo-office","2",date(2027,2,2),"excluded")]
        self.observe("2027-02-14")
        q=self.roster("2027-02")
        self.assertEqual((q["plan"],len(q["upcoming"])),(0,1))
        self.assertEqual(q["upcoming"][0]["eligible_on"],"2027-02-28")
        self.observe("2027-02-28")
        self.assertEqual(self.roster("2027-02")["plan"],1)

    def test_end_of_month_and_longer_probation_use_three_calendar_months(self):
        self.hires=[hire(1,"2026-11-30",6)]
        self.observe("2027-03-01")
        r=self.roster("2027-02")["rows"][0]
        self.assertEqual(r["deadline"],"2027-02-28")
        self.assertEqual(r["state"],"expired")
        self.assertEqual(self.view("2027-02")["hr_controls"]["quality"]["total"],0)
        self.mark("2027-02","2027-02-28")
        self.assertEqual(self.roster("2027-02")["passed"],1)

    def test_creator_must_enter_a_date_before_approving_and_cannot_rewrite_from_earlier_month(self):
        record=self.roster()["rows"][0]
        self.review("2026-12",record["event"],1,expect=400)
        self.mark("2026-12","2026-12-04")
        self.assertEqual(self.roster("2026-11")["rows"][0]["later_month"],"2026-12")
        self.mark("2026-11","2026-11-04",expect=400)
        self.assertEqual(self.roster()["rows"][0]["passed_on"],"2026-12-04")

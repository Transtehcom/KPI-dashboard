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
        amounts = [2500, 2500, 2000, 2000, 1000]
        self.assertEqual([i["amount"] for i in card["items"]], amounts)
        self.assertEqual(sum(amounts), card["kpi_bonus"])
        self.assertEqual((card["salary"],card["kpi_bonus"]),(130000,10000))
        self.assertEqual(card["salary"] + card["payout"], 132500)
        for role in ("hr", "director"):
            profile = self.api("/api/bootstrap", role)["positions"]["hr"]
            self.assertEqual(profile["salary"], 130000)
            self.assertEqual([round(i["weight"] * profile["kpi_bonus"]) for i in profile["items"]], amounts)
            november = self.card("2026-11", role)
            self.assertEqual((november["salary"], november["kpi_bonus"]), (130000, 10000))
            self.assertEqual([i["amount"] for i in november["items"]], amounts)
            self.assertTrue(november["outside_fund"])
        self.assertEqual(self.card("2026-10")["salary"], 0)
        self.assertTrue(all(i["components"] and i["components"][0]["source"] for i in card["items"]))
        self.assertTrue(all("draft_notes" not in i for i in card["items"]))
        self.assertIsNone(card["items"][3]["pct"])
        self.assertIsNone(card["items"][1]["pct"])
        self.assertEqual(card["payout"],2500)
        self.assertTrue(self.card("2026-10")["draft"])
        self.assertEqual(self.card("2026-10")["kpi_bonus"],0)
        self.assertEqual(self.api("/api/bootstrap")["hr_login"],"hr")
        self.assertFalse(self.api("/api/bootstrap")["positions"]["hr"]["draft"])

    def test_auto_totals_and_monthly_rounding_reject_old_grades(self):
        # Totals entered under the former HR 1 and 5 rules must not bypass either new source.
        self.save("vacancy_time",56,2,expect=400)
        self.save("automation",1,2,expect=400)
        self.save("productivity",120,2,expect=400)
        group=self.card()["hr_controls"]["adaptation"]["rows"]
        changes=[dict(event=r["event"],revision="",passed_on="2026-12-01") for r in group[:2]]
        self.api("/api/hr-adaptation","hr",data=dict(emp="hr",month="2026-12",changes=changes))
        self.save("discipline",2,3,expect=400)
        self.task_feed(3,1)
        self.refresh()
        card=self.card()
        self.assertEqual([x["payout"] for x in card["items"]],[2500,0,1000,0,670])
        self.assertEqual(card["payout"],4170)
        self.assertEqual(card["trend"][11]["payout"],4170)
        self.assertEqual(self.api("/api/employee-trend")["trend"][-1]["payout"],4170)
        self.assertNotIn("hr_input",card["items"][4])
        self.save("productivity",0,2,expect=400)
        changes=[dict(event=r["event"],revision="",passed_on="2026-12-02") for r in group[2:]]
        self.api("/api/hr-adaptation","director",data=dict(emp="hr",month="2026-12",changes=changes))
        self.assertEqual(self.card()["items"][2]["payout"],2000)
        self.save("discipline",0,2,expect=400)
        self.save("discipline",None,None,clear=True,expect=400)
        self.assertEqual(self.card()["items"][4]["pct"],.67)

    def test_turnover_by_hiring_month_is_information_only(self):
        self.hires=[source.Hire("office",str(i),date(2026,11,2),3) for i in range(10)]
        self.leave=[source.Leave("office","1",date(2026,12,3),"included")]
        self.refresh(date(2027,2,2))
        def turnover():
            row=self.card("2026-11")["items"][1]
            self.assertEqual((row["pct"],row["payout"]),(None,0))
            return next(r["value"] for r in row["extra"] if r["label"].startswith("Текучесть"))
        self.assertEqual(turnover(),"10%")
        self.assertEqual(self.card()["items"][1]["pct"],0)
        self.hires.append(source.Hire("office","extra",date(2026,11,2),3))
        self.refresh(date(2027,2,2))
        self.assertTrue(turnover().startswith("9."))
        self.save("probation",10,11,month="2026-11",expect=400)
        self.assertEqual(self.card()["items"][1]["pct"],0)

    def test_inputs_require_rights_and_current_roster(self):
        self.api("/api/employee",role="other",expect=403)
        self.save("automation",1,1,role="hr",expect=403)
        self.save("automation",1,1,role="other",expect=403)
        self.save("probation",1,1,expect=400)
        self.save("probation",2,3,month="2026-11",expect=400)
        self.save("turnover",1,1,expect=400)
        for a,b in [(1,0),(-1,1),(1.2,2),(True,1),("bad",2),(float("nan"),1)]:
            self.save("productivity",a,b,expect=400)
        self.save("discipline",11,10,expect=400)
        self.save("productivity",1,1,month="2027-01",expect=400)
        self.save("productivity",1,1,month="2026-10",expect=400)
        self.save("discipline",1,2,expect=400)
        self.task_feed(2,1)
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

    def test_open_cohort_does_not_get_an_early_or_retroactive_award(self):
        nov=self.card("2026-11")
        current=nov["items"][1]
        self.assertEqual(current["status"],"hr_empty")
        self.assertIsNone(current["pct"])
        self.assertEqual(nov["hr_controls"]["quality"]["watch"],4)
        self.assertTrue(nov["outside_fund"])
        self.assertEqual(self.api("/api/overview",month="2026-11")["totals"]["fund"],0)
        self.assertEqual(self.api("/api/overview")["totals"]["fund"],10000)
        self.refresh(date(2027,2,2))
        final=self.card("2026-11")["items"][1]
        self.assertEqual((final["payout"],final["status"]),(0,"hr_empty"))
        self.assertNotIn("estimated_payout",final)

    def task_feed(self, count, late, month="2026-12", status="ok"):
        now=month+"-19T10:00:00"
        with self.db:
            self.db.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                            (now, now, status, "Б24 → task_ledger"))
            self.db.executemany("""INSERT INTO task_ledger(id,uid,creator,title,status,created,deadline,closed,history)
                           VALUES(?,15,1,'test','5',?,?,?,'[]')""",
                         [(str(n+1),month+"-01",month+"-12",month+("-14" if n<late else "-10"))
                          for n in range(count)])

    def test_discipline_ignores_saved_points_and_disallows_new_grades(self):
        with self.db:
            self.db.execute("""INSERT INTO hr_kpi_inputs
                (emp,uid,month,code,numerator,denominator,pending_review,comment,author,updated)
                VALUES ('hr',15,'2026-12','hr_discipline',9,10,0,'legacy-score','director','v1')""")
        self.save("discipline",0,2,revision="v1",expect=400)
        self.save("discipline",None,None,clear=True,expect=400)
        self.assertIsNone(self.card()["items"][4]["pct"])
        self.assertNotIn("legacy-score",str(self.card()))
        self.task_feed(14,3)
        item=self.card()["items"][4]
        self.assertEqual((item["pct"],item["payout"]),(.79,790))
        self.assertEqual(len(item["components"]),1)
        self.assertNotIn("hr_input",item)
        self.assertNotIn("Доля набранных баллов",str(item))
        self.assertEqual(item["components"][0]["source"],"Битрикс24")
        self.assertFalse(item["components"][0]["informative"])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_kpi_inputs").fetchone()[0],1)

    def test_completed_load_with_no_assignments_pays_but_unknown_or_failed_load_does_not(self):
        self.assertIsNone(self.card()["items"][4]["pct"])
        self.task_feed(0,0,status="error")
        self.assertEqual(self.card()["items"][4]["payout"],0)
        self.task_feed(0,0)
        item=self.card()["items"][4]
        self.assertEqual((item["pct"],item["payout"],item["status"]),(1,1000,"met"))
        self.assertIn("поручений",item["hr_note"].lower())
        self.assertEqual(self.card()["trend"][11]["payout"],3500)
        self.assertEqual(self.api("/api/overview")["totals"]["payout"],3500)
        self.config["zup"]["hr_trial"]["supervisor_ids"]=[]
        self.db.execute("UPDATE sync_log SET message='new version'")
        self.assertEqual(self.card()["items"][4]["payout"],0)

    def test_discipline_uses_verified_ledger_scope_and_standard_rounding(self):
        self.task_feed(19,1,month="2026-11")
        item=self.card("2026-11")["items"][4]
        self.assertEqual((item["pct"],item["payout"]),(.95,950))
        self.assertEqual(self.card("2026-11",role="hr")["items"][4]["payout"],950)
        self.assertTrue(self.card("2026-11")["outside_fund"])
        self.assertIsNone(self.card()["items"][4]["pct"])
        self.assertEqual(self.api("/api/overview",month="2026-11")["totals"]["fund"],0)

    def test_rolling_window_preserves_months_and_inputs_after_rollover(self):
        conf=self.config["zup"]["hr_trial"]
        self.assertEqual(source.periods(conf,date(2027,1,1)),["2026-11","2026-12","2027-01"])
        self.assertEqual(source.periods(conf,date(2027,3,7)),["2026-12","2027-01","2027-02","2027-03"])
        group=self.card("2026-11")["hr_controls"]["adaptation"]["rows"]
        changes=[dict(event=r["event"],revision="",passed_on="2026-11-25") for r in group[:3]]
        self.api("/api/hr-adaptation","hr",month="2026-11",data=dict(emp="hr",month="2026-11",changes=changes))
        self.task_feed(4,1,month="2026-11")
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
        self.assertEqual(archived["items"][1]["payout"],0)
        self.assertEqual(archived["items"][4]["payout"],750)
        self.assertEqual(self.card()["hr_controls"]["adaptation"]["plan"],1)

    def test_probation_reloads_changed_outcomes_and_rejects_old_manual_counts(self):
        self.hires=[source.Hire("office",str(i),date(2026,9,10),3) for i in range(10)]
        self.save("probation",4,4,month="2026-11",expect=400)
        self.refresh()
        self.assertEqual(self.card()["items"][1]["payout"],2500)
        self.leave=[source.Leave("office","1",date(2026,12,3),"included")]
        self.refresh()
        self.assertEqual(self.card()["items"][1]["payout"],2500)
        self.leave.append(source.Leave("office","2",date(2026,12,4),"included"))
        self.refresh()
        quality = self.card()["items"][1]
        self.assertAlmostEqual(quality["pct"], .8 / .9)
        self.assertEqual(quality["payout"], 2225)  # 89% от 2 500 ₽
        self.assertEqual(self.card()["hr_controls"]["quality"]["failed"],2)

    def test_expired_probation_does_not_convert_a_legacy_count_to_payment(self):
        self.db.execute("""INSERT INTO hr_kpi_inputs
            (emp,uid,month,code,numerator,denominator,pending_review,comment,author,updated)
            VALUES('hr',15,'2026-11','hr_probation',4,4,1,'test','director','v1')""")
        self.assertEqual(self.card("2026-11")["items"][1]["payout"],0)
        self.refresh(date(2027,2,28))
        result=self.card("2026-11")["items"][1]
        self.assertEqual((result["status"],result["payout"]),("hr_empty",0))
        self.assertNotIn("hr_input",result)

    def recruit(self):
        from app.hr_hiring import store_publications
        self.hires=[
            source.Hire("office","raw-person-one",date(2026,12,15),3,"Инженер"),
            source.Hire("office","raw-person-two",date(2026,12,19),3,"Ведущий специалист")]
        self.refresh()
        ads=[
            ("1","Инженер","2026-12-01",None),
            ("2","Ведущий специалист","2026-11-07","2026-12-21"),
            ("3","Ведущий специалист","2026-12-17",None),
            ("4","Другая должность","2026-12-20",None),
            ("5","Ранее закрыта","2026-11-01","2026-12-01")]
        with self.db:
            store_publications(self.db,[{"row":dict(id=k,name=n),"published":p,"closed":c} for k,n,p,c in ads],
                               observed=date(2026,12,21))

    def link(self, index, choice, who="hr", status=200, **extra):
        hiring=self.card()["hr_controls"]["hiring"]
        row=hiring["rows"][index]
        data=dict(emp="hr",month="2026-12",event=row["event"],revision=row["revision"],choice=choice)
        self.api("/api/hr-hire-link",who,data={**data,**extra},expect=status)

    def feed_project(self,project,*rows):
        payload=[dict(dict(id=str(index),creator=15,uid=20,status="2",title="Тест",created="2026-12-01",
                           parent=None,deadline=None,started=None,closed=None),**record)
                 for index,record in enumerate(rows,1)]
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO hr_project_feeds VALUES(?,?,?)",
                            (project,"2026-12-21T11:00:00",json.dumps(payload)))

    def test_pay_uses_task_even_without_a_vacancy_and_holds_partial_month(self):
        self.recruit()
        self.link(0,"auto",level="specialist")
        self.feed_project("15",dict(status="5",closed="2026-12-15"),dict(created="2026-11-07"))
        card=self.card(role="hr")
        view=card["hr_controls"]["hiring"]
        self.assertEqual((view["automatic"],view["pending"],view["mean"]),(1,1,14))
        self.assertEqual(view["rows"][0]["days"],14)
        self.assertIsNone(view["rows"][1]["days"])
        self.assertFalse(any("публикации" in r["label"] for r in card["items"][0]["extra"]))
        self.assertEqual(view["rows"][1]["status"],"review")
        self.assertNotIn("raw-person",json.dumps(view))
        self.assertNotIn("office",str(list(map(tuple,self.db.execute("SELECT * FROM hr_hires")))))
        item=card["items"][0]
        self.assertEqual((item["payout"],item["estimated_payout"],item["status"]),(0,1250,"awaiting"))
        self.assertEqual(item["components"][0]["fact"],.5)
        version=next(t["version"] for t in view["tasks"] if t["id"]=="2")
        self.link(1,"external",task_id="2",task_version=version,confirm=True,level="specialist")
        self.refresh()
        card=self.card()
        item=card["items"][0]
        self.assertEqual(item["components"][0]["fact"],.5)
        self.assertEqual((item["payout"],item["pct"]),(1250,.5))
        self.assertEqual(self.api("/api/overview")["totals"]["payout"],1250)
        self.assertEqual(card["trend"][11]["payout"],1250)
        self.assertEqual(card["hr_controls"]["hiring"]["rows"][1]["recruitment"]["start"],"2026-11-07")
        for choice in ("3:2026-12-17","auto","review","external"):
            self.link(1,choice)
            self.assertEqual(self.card()["items"][0]["payout"],2500 if choice=="3:2026-12-17" else 1250)
        self.link(0,"external")
        no_hh=self.card()
        self.assertIsNone(no_hh["hr_controls"]["hiring"]["mean"])
        self.assertEqual(no_hh["items"][0]["payout"],1250)
        self.link(1,"auto",task_id="review")
        self.assertEqual(self.card()["items"][0]["payout"],0)

    def test_same_day_and_inclusive_maximum_follow_each_hires_level(self):
        self.recruit()
        self.link(0,"external",level="specialist")
        self.link(1,"external",level="specialist")
        def pair(start):
            self.feed_project("15",dict(created="2026-12-15",status="5",closed="2026-12-15"),
                              dict(created=start,status="5",closed="2026-12-19"))
            return self.card()["items"][0]
        item=pair("2026-12-19")
        self.assertEqual((item["components"][0]["fact"],item["payout"]),(1,2500))
        self.assertEqual(pair("2026-11-14")["payout"],2500)
        item=pair("2026-11-13")
        self.assertEqual((item["components"][0]["fact"],item["payout"]),(.5,1250))

    def test_task_only_edits_validation_revision_authorization_and_atomicity(self):
        self.recruit()
        self.feed_project("15",dict(created="2026-12-02"))
        self.link(0,"external")
        view=self.card()["hr_controls"]["hiring"]
        rows=view["rows"]
        edit=dict(event=rows[0]["event"],revision=rows[0]["revision"],task_id="1",
                  task_version=view["tasks"][0]["version"],confirm=True)
        body=dict(emp="hr",month="2026-12",links=[edit])
        self.api("/api/hr-hire-link","other",data=body,expect=403)
        self.api("/api/hr-hire-link","hr",data=body)
        self.api("/api/hr-hire-link","director",data=body,expect=400)
        for wrong in ("2026-12-16","2026-11-31","2026-2-1","2026-10-01T10:10:00","20261201","bad",1,True,[]):
            self.link(0,"external",status=400,approved_on=wrong)
        current=self.card()["hr_controls"]["hiring"]["rows"][0]
        self.assertEqual((current["choice"],current["recruitment"]["days"]),("external",13))
        body["links"]=[dict(edit,task_id="review",revision=current["revision"]),
                       dict(event=rows[1]["event"],revision="",task_id="404")]
        self.api("/api/hr-hire-link","hr",data=body,expect=400)
        self.assertEqual(self.card()["hr_controls"]["hiring"]["rows"][0]["recruitment"]["start"],"2026-12-02")

    def test_preexisting_hh_choices_survive_migration_without_becoming_approval_dates(self):
        self.recruit()
        first=self.card()["hr_controls"]["hiring"]["rows"][0]
        # Exercise an existing installation of the pre-approval schema.
        with self.db:
            self.db.execute("DROP TABLE hr_hire_links")
            self.db.execute("""CREATE TABLE hr_hire_links (
              emp TEXT NOT NULL, uid INTEGER NOT NULL, event TEXT NOT NULL, choice TEXT NOT NULL,
              author TEXT NOT NULL, updated TEXT NOT NULL, PRIMARY KEY(emp,uid,event))""")
            self.db.execute("INSERT INTO hr_hire_links VALUES ('hr',15,?,'external','hr','version1')",(first["event"],))
        common.migrate(self.db)
        common.migrate(self.db)
        card=self.card()
        saved=card["hr_controls"]["hiring"]["rows"][0]
        self.assertEqual((saved["choice"],saved["revision"],saved["approved_on"]),("external","version1",None))
        self.assertEqual(card["items"][0]["payout"],0)

    def test_owner_can_change_automatic_choice_and_decline_unresolved(self):
        self.recruit()
        self.link(1,"external")
        self.link(0,"5:2026-11-01")
        self.assertEqual(self.card()["hr_controls"]["hiring"]["mean"],44)
        self.assertIsNone(self.card()["items"][0]["components"][0]["fact"])
        self.link(0,"review")
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.link(0,"auto")
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.link(0,"4:2026-12-20",status=400)
        self.link(0,"1:2026-12-01",status=400,revision="")
        self.link(0,"external",status=400,month="2026-11")
        self.link(0,"external",who="other",status=403)
        self.link(0,"invalid",status=400)
        self.link(0,"external",status=400,event="stale")
        self.app.user("other")["view_dept_kpi"]=True
        self.assertNotIn("hr_controls",self.card(role="other"))
        self.assertNotIn("hr_controls",self.api("/api/overview")["groups"][0]["employees"][0])

    def test_multiple_link_updates_are_atomic(self):
        self.recruit()
        rows=self.card()["hr_controls"]["hiring"]["rows"]
        changes=[dict(event=r["event"],revision="",choice="external") for r in rows]
        body=dict(emp="hr",month="2026-12",links=changes)
        changes[1]["choice"]="garbage"
        self.api("/api/hr-hire-link","hr",data=body,expect=400)
        self.assertEqual(self.db.execute("select count(*) from hr_hire_links").fetchone()[0],0)
        changes[1]["choice"]="external"
        self.api("/api/hr-hire-link","hr",data=body)
        self.assertEqual(self.card()["hr_controls"]["hiring"]["external"],2)

    def test_automation_uses_project_feed_without_network_and_keeps_rights(self):
        self.feed_project("19",dict(deadline="2026-12-22",parent="234"),
                          dict(deadline="2026-12-02"),dict(creator=42),dict(status="7"))
        with patch("app.bitrix24.Bitrix24.call",side_effect=AssertionError("network forbidden")):
            before=self.card()
            a=before["hr_controls"]["automation"]
            self.assertEqual((a["project"],a["plan"],a["done"],a["late"]),("19",3,1,1))
            self.assertEqual((before["items"][3]["pct"],before["items"][3]["payout"]),(.5,1000))
            self.assertEqual(self.api("/api/overview")["totals"]["payout"],3500)
            self.assertIn("automation",self.card(role="hr")["hr_controls"])
            body=dict(emp="hr",month="2026-12",project="123",revision="")
            self.api("/api/hr-project","hr",data=body,expect=403)
            self.api("/api/hr-project","director",data=body,expect=400)
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_project_choice").fetchone()[0],0)

    def test_project_is_pinned_and_task_uses_creation_month_even_when_crossing_due_date(self):
        self.feed_project("19",dict(created="2026-11-29",deadline="2026-12-22"),dict(deadline="2026-12-22"))
        self.feed_project("15",dict(deadline="2026-12-22"))
        self.assertEqual(self.card("2026-11")["hr_controls"]["automation"]["done"],1)
        self.assertEqual(self.card()["hr_controls"]["automation"]["plan"],1)
        self.assertEqual(self.card()["items"][3]["payout"],1000)
        self.feed_project("19",dict(created="2026-11-29",deadline="2026-12-01"),dict(deadline="2026-12-22"))
        self.assertEqual(self.card("2026-11")["items"][3]["payout"],0)
        self.assertEqual(self.card()["items"][3]["payout"],1000)

    def test_staff_changes_require_kpi_section_and_known_employee(self):
        from app import section_access
        self.recruit()
        view=self.card()["hr_controls"]["hiring"]
        row=view["rows"][0]
        body=dict(emp="hr",month="2026-12",event=row["event"],revision="",choice="external")
        self.api("/api/hr-hire-link",None,data=body,expect=401)
        self.api("/api/hr-hire-link","hr",data=dict(body,emp="other"),expect=403)
        section_access.save(self.db,"ОУП",["calls"],["ОУП"])
        self.api("/api/hr-hire-link","hr",data=body,expect=403)
        self.api("/api/hr-hire-link","director",data=body)
        self.assertEqual(self.card()["hr_controls"]["hiring"]["external"],1)

    def test_incomplete_or_stale_hr_response_never_pays_pending_hires(self):
        self.recruit()
        self.db.execute("DELETE FROM hr_hires WHERE position='Инженер'")
        self.db.commit()
        card=self.card()
        self.assertFalse(card["hr_controls"]["hiring"]["complete"])
        self.assertEqual(card["items"][0]["payout"],0)
        self.assertIsNone(card["items"][0]["pct"])

    def test_unrelated_broken_history_does_not_break_other_project(self):
        self.feed_project("19",dict(deadline="2026-12-22"))
        self.db.execute("""INSERT INTO task_ledger(id,project_id,uid,creator,title,status,created,history)
                           VALUES('x','123',15,1,'test','2','2026-12-01','not-json')""")
        self.db.commit()
        self.assertEqual(self.card()["items"][3]["payout"],1000)
        self.assertEqual(self.card()["items"][4]["payout"],0)

    def test_december_without_hires_links_to_unresolved_prior_month(self):
        data=self.card(role="hr")["hr_controls"]
        self.assertEqual(data["hiring"]["total"],0)
        self.assertEqual(data["pending_months"],[{"month":"2026-11","count":4}])
        rows=self.card(month="2026-11")["hr_controls"]["hiring"]["rows"]
        changes=[dict(event=r["event"],revision="",choice="external") for r in rows]
        self.api("/api/hr-hire-link","hr",data=dict(emp="hr",month="2026-11",links=changes))
        self.assertEqual(self.card(role="hr")["hr_controls"]["pending_months"],[{"month":"2026-11","count":4}])
        rows=self.card(month="2026-11")["hr_controls"]["hiring"]["rows"]
        self.feed_project("15",dict(created="2026-10-25"))
        version=self.card(month="2026-11")["hr_controls"]["hiring"]["tasks"][0]["version"]
        changes=[dict(event=r["event"],revision=r["revision"],task_id="1",task_version=version,confirm=True,level="specialist") for r in rows]
        self.api("/api/hr-hire-link","hr",data=dict(emp="hr",month="2026-11",links=changes))
        self.assertEqual(self.card(role="hr")["hr_controls"]["pending_months"],[])
        self.assertEqual(self.card(month="2026-11")["items"][0]["payout"],2500)

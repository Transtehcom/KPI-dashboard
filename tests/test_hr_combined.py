"""Integration checks with synthetic HR events. Test fixtures never contact a live ERP or portal."""
import json
import unittest
from datetime import date
from unittest.mock import patch
from app import common, hr_trial as source, hr_kpi
import test_hr_live as legacy


def task(n, created="2026-12-01", start=None, closed=None, deadline="2026-12-23", **changes):
    data=dict(id=str(n),title="Тестовая задача "+str(n),created=created,started=start,closed=closed,
              deadline=deadline,uid=20,creator=15,parent=None,status="5" if closed else "2",history=[])
    return dict(data,**changes)


class UpdatedHR(unittest.TestCase):
    setUp=legacy.HRLive.setUp
    refresh=legacy.HRLive.refresh
    api=legacy.HRLive.api
    card=legacy.HRLive.card
    recruit=legacy.HRLive.recruit
    save=legacy.HRLive.save

    def feed(self, tasks, project="15", at="2026-12-21T11:00:00"):
        with self.db:
            self.db.execute("""INSERT OR REPLACE INTO hr_project_feeds(project,observed,payload)
                               VALUES(?,?,?)""",(project,at,json.dumps(tasks)))

    def decide(self, code, kind, ref, value, *, month="2026-12", role="director", exclude=False, expect=200):
        self.api("/api/kpi-exclusion" if exclude else "/api/kpi-decision",role,month,
                 dict(emp="hr",month=month,code=code,kind=kind,ref=ref,value=value),expect)

    def set_link(self,index,task_id,confirm=False,month="2026-12",role="hr",expect=200,**override):
        h=self.card(month)["hr_controls"]["hiring"]
        row=h["rows"][index]
        version=next((x["version"] for x in h["tasks"] if x["id"]==task_id),"")
        body=dict(event=row["event"],revision=row["revision"],task_id=task_id,
                  task_version=version,confirm=confirm,month=month,emp="hr")
        self.api("/api/hr-hire-link",role,month,{**body,**override},expect)

    def test_publication_takes_precedence_after_task_confirmation_and_dates_remain_independent(self):
        from app.hr_hiring import store_publications
        self.hires = [source.Hire("demo", "person", date(2026, 12, 22), 3, "Бухгалтер")]
        self.refresh(date(2026, 12, 25))
        with self.db:
            store_publications(self.db, [
                {"row":dict(id="91",name="Бухгалтер"),"published":"2026-06-24","closed":"2026-12-23"},
                {"row":dict(id="92",name="Пример"),"published":"2026-12-22","closed":None}],
                observed=date(2026,12,25))
        self.feed([task(9,"2026-11-10",closed="2026-12-23")],at="2026-12-25T10:00:00")
        self.set_link(0,"9",approved_on="2026-11-25",level="middle")
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.set_link(0,"9",True)
        card = self.card()
        h = card["hr_controls"]["hiring"]
        r = h["rows"][0]
        self.assertEqual((r["kpi_days"],r["kpi_source"],r["kpi_start"]), (181, "hh", "2026-06-24"))
        self.assertEqual((r["approval_days"],r["recruitment"]["days"]),(27,42))
        self.assertEqual((h["kpi_mean"],h["task_mean"]),(181,42))
        k = card["items"][0]
        self.assertEqual((k["components"][0]["fact"], k["components"][0]["target"]), (0,1))
        self.assertEqual((k["payout"],card["trend"][11]["payout"],self.api("/api/overview")["totals"]["payout"]),(0,0,0))
        self.set_link(0,"9",True,choice="92:2026-12-22")
        same = self.card()
        self.assertEqual(same["hr_controls"]["hiring"]["rows"][0]["kpi_days"],0)
        self.assertEqual(same["items"][0]["payout"],2500)
        self.set_link(0,"9",True,choice="external")
        fallback = self.card()
        r = fallback["hr_controls"]["hiring"]["rows"][0]
        self.assertEqual((r["kpi_days"],r["kpi_source"],r["kpi_start"]), (42,"created","2026-11-10"))
        self.assertEqual(fallback["items"][0]["payout"],2500)
        self.feed([task(9,"2026-11-10","2026-12-11","2026-12-22")],at="2026-12-25T10:01:00")
        r = self.card()["hr_controls"]["hiring"]["rows"][0]
        self.assertEqual((r["kpi_days"],r["kpi_source"],r["kpi_start"]), (11,"started","2026-12-11"))

    def test_project_start_priority_ideal_match_and_confirmation_of_other_day(self):
        self.recruit()
        self.feed([task(1,"2026-10-12","2026-12-01","2026-12-15"),
                   task(2,"2026-11-07",None,"2026-12-17")])
        self.set_link(0,"auto",level="specialist")
        self.set_link(1,"auto",level="specialist")
        first=self.card()
        v=first["hr_controls"]["hiring"]
        self.assertEqual((v["project"],v["unresolved"],v["task_mean"]),("15",1,14))
        self.assertEqual(v["rows"][0]["recruitment"]["difference"],0)
        self.assertEqual(first["items"][0]["payout"],0)
        self.set_link(1,"2")
        c=self.card()
        result=c["hr_controls"]["hiring"]["rows"][1]["recruitment"]
        self.assertEqual((result["days"],result["difference"],result["needs_confirmation"]),(42,-2,True))
        self.assertEqual(c["items"][0]["payout"],0)
        self.set_link(1,"2",True)
        self.refresh()
        c=self.card()
        self.assertEqual((c["items"][0]["components"][0]["fact"],c["items"][0]["payout"]),(.5,1250))
        self.assertEqual(self.api("/api/overview")["totals"]["payout"],1250)
        self.assertEqual(c["trend"][11]["payout"],1250)
        self.feed([task(1,"2026-10-12","2026-12-01","2026-12-15"),task(2,"2026-11-07",None,"2026-12-20")])
        changed=self.card()
        self.assertEqual(changed["items"][0]["payout"],0)
        self.assertEqual(changed["hr_controls"]["hiring"]["rows"][1]["recruitment"]["difference"],1)

    def test_one_open_task_may_be_confirmed_for_several_people(self):
        self.recruit()
        self.feed([task(8,"2026-12-03")])
        self.set_link(0,"8",True,level="specialist")
        self.set_link(1,"8",True,level="middle")
        c=self.card()
        self.assertEqual(c["items"][0]["payout"],2500)
        self.assertEqual(c["hr_controls"]["hiring"]["kpi_mean"],15)
        self.assertEqual(c["hr_controls"]["hiring"]["open_count"],2)
        self.assertEqual(c["hr_controls"]["hiring"]["task_mean"],14)
        self.assertEqual(c["items"][0]["components"][0]["source"],"hh.ru + Битрикс24 + 1С ЗУП")
        row=c["items"][0]["review_rows"][0]
        self.decide("hr_vacancy_time",row["kind"],row["ref"],0)
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.decide("hr_vacancy_time",row["kind"],row["ref"],True,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.decide("hr_vacancy_time",row["kind"],row["ref"],False,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.decide("hr_vacancy_time",row["kind"],row["ref"],None)
        self.assertEqual(self.card()["items"][0]["payout"],2500)

    def test_no_guessing_duplicate_dates_and_invalid_task_choices_do_not_pay(self):
        self.recruit()
        self.feed([task(1,closed="2026-12-15"),task(2,closed="2026-12-15"),
                   task(3,created="2026-12-20"),task(4,status="7")])
        self.feed([task(5)],"19")
        self.assertEqual(self.card()["hr_controls"]["hiring"]["unresolved"],2)
        for key in ("3","4","5","600","-1"):
            self.set_link(0,key,True,expect=400)
        self.set_link(0,"1",role="other",expect=403)
        self.set_link(0,"1",task_version="old",expect=400)
        self.set_link(0,"1",True,level="specialist")
        self.set_link(1,"2",True,level="specialist")
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.feed([task(2,closed="2026-12-15")])
        # The first hire still has a matching publication even though task 1 disappeared.
        card=self.card()
        self.assertEqual(card["items"][0]["payout"],2500)
        first=card["hr_controls"]["hiring"]["rows"][0]
        self.assertIsNone(first["recruitment"]["selected"])
        self.api("/api/hr-hire-link","hr",data=dict(emp="hr",month="2026-12",
                 event=first["event"],revision=first["revision"],choice="external"))
        self.assertEqual(self.card()["items"][0]["payout"],0)

    def test_results_in_decision_month_early_departures_and_privacy(self):
        self.hires=[source.Hire("company",str(i),date(2026,9,10),3,"Инженер","Пример "+str(i)) for i in range(3)]
        self.hires+=[source.Hire("company","late",date(2026,10,19),3,"Стажёр","Юный Тест"),
                    source.Hire("company","active",date(2026,12,8),3,"Специалист","Новый Тест")]
        self.leave=[source.Leave("company","late",date(2026,11,17),"excluded"),
                    source.Leave("company","1",date(2026,12,1),"unknown")]
        self.refresh()
        nov=self.card("2026-11")
        self.assertEqual((nov["hr_controls"]["quality"]["failed"],nov["items"][1]["payout"]),(1,0))
        c=self.card(role="hr")
        q=c["hr_controls"]["quality"]
        self.assertEqual((q["passed"],q["failed"],q["total"]),(2,1,3))
        self.assertEqual(c["items"][1]["payout"],1850)
        self.assertEqual(next(r["value"] for r in c["items"][1]["extra"]
                              if r["label"]=="Из них в первые три месяца"),1)
        newcomer=next(r for r in q["rows"] if r["name"]=="Новый Тест")
        self.assertEqual((newcomer["tenure"],newcomer["end"],newcomer["remaining"]),(13,"2027-03-08",77))
        self.assertEqual(sum(r["active"] for r in q["rows"]),1)
        self.assertNotIn("Пример",str(self.api("/api/overview")))
        self.assertNotIn("Новый Тест",str(self.app.engine.compute("hr","2026-12")))
        self.assertNotIn("Пример",str(self.api("/api/hr-trial")))
        self.assertIn("Новый Тест",[r["label"] for r in c["items"][2]["review_rows"]])
        self.app.user("other")["view_dept_kpi"]=True
        other=self.card(role="other")
        self.assertNotIn("hr_controls",other)
        self.assertNotIn("review_rows",str(other))
        self.assertNotIn("Новый Тест",str(other))
        row=next(r for r in c["items"][1]["review_rows"] if r["auto"] is False)
        self.decide("hr_probation",row["kind"],row["ref"],1,role="other",expect=403)
        self.decide("hr_probation",row["kind"],row["ref"],1)
        self.assertEqual(self.card()["items"][1]["payout"],2500)
        self.decide("hr_probation",row["kind"],row["ref"],None)
        self.decide("hr_probation",row["kind"],row["ref"],True,exclude=True)
        self.refresh()
        self.assertEqual(self.card()["items"][1]["payout"],2500)
        self.decide("hr_probation",row["kind"],row["ref"],False,exclude=True)
        self.assertEqual(self.card()["items"][1]["payout"],1850)

    def test_it_only_owner_creator_month_and_deadline_manual(self):
        rows=[task(1,creator=8),task(2,created="2026-11-20")]
        self.feed(rows,"19")
        self.assertEqual(self.card()["items"][3]["pct"],0)
        rows.extend([task(3,parent="1"),task(4,deadline="2026-12-08",closed="2026-12-10")])
        self.feed(rows,"19")
        self.assertEqual(self.card()["items"][3]["payout"],1000)
        rows.extend([task(5,deadline="2026-12-11"),task(6,closed="2026-12-20"),task(7,deadline=None)])
        self.feed(rows,"19")
        c=self.card()
        self.assertEqual(c["items"][3]["payout"],2000)
        self.assertEqual({r["ref"] for r in c["items"][3]["review_rows"]},{"3","4","5","6","7"})
        self.assertEqual(c["hr_controls"]["automation"]["no_deadline"],1)
        self.feed(rows,"19","2026-12-24T11:00:00")
        self.assertEqual(self.card()["items"][3]["payout"],1000)
        manual=next(r for r in c["items"][3]["review_rows"] if r["ref"]=="7")
        self.assertIsNone(manual["auto"])
        self.decide("hr_automation",manual["kind"],"7",1)
        self.assertEqual(self.card()["items"][3]["payout"],2000)
        self.decide("hr_automation",manual["kind"],"7",True,exclude=True)
        self.assertEqual(self.card()["items"][3]["payout"],1000)
        self.decide("hr_automation",manual["kind"],"7",False,exclude=True)
        self.assertEqual(self.card()["items"][3]["payout"],2000)
        self.decide("hr_automation",manual["kind"],"1",1,expect=400)

    def test_staff_reviews_adjust_discipline_using_only_eligible_tasks(self):
        self.recruit()
        now="2026-12-19T10:00:00"
        self.db.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                        (now, now, "ok", "Б24 → task_ledger"))
        self.db.execute("""INSERT INTO task_ledger(id,uid,creator,title,status,created,deadline,closed,history)
                        VALUES('123',15,1,'test','5','2026-12-01','2026-12-12','2026-12-10','[]')""")
        self.save("discipline",7.5,10,expect=400)
        self.save("productivity",120,2,expect=400)
        row=self.card()["hr_controls"]["adaptation"]["rows"][0]
        self.api("/api/hr-adaptation","hr",data=dict(emp="hr",month="2026-12",changes=[
            dict(event=row["event"],revision="",passed_on="2026-12-17")]))
        prod,disc=self.card()["items"][2::2]
        self.assertEqual(len(prod["review_rows"]),2)
        self.assertEqual([r["ref"] for r in disc["review_rows"]],["123"])
        ref=prod["review_rows"][0]["ref"]
        self.decide("hr_productivity","productivity",ref,1,role="hr",expect=403)
        self.decide("hr_productivity","productivity",ref,1)
        self.decide("hr_discipline","assignment","123",0)
        prod,disc=self.card()["items"][2::2]
        self.assertEqual((prod["payout"],disc["payout"]),(1000,0))
        self.assertEqual(disc["components"][0]["fact"],0)
        self.assertTrue(any(x["label"]=="Прошли адаптацию" and x["value"]==1 for x in prod["extra"]))
        self.decide("hr_discipline","assignment","123",True,exclude=True)
        self.assertEqual(self.card()["items"][4]["payout"],1000)
        self.decide("hr_discipline","assignment","123",False,exclude=True)
        self.decide("hr_discipline","assignment","123",None)
        self.assertEqual(self.card()["items"][4]["components"][0]["fact"],1)
        self.assertEqual(self.card()["items"][4]["payout"],1000)
        self.assertNotIn("rows", source.report(self.db,self.config)["months"][-1]["tasks"])

    def test_scoped_project_import_timezone_and_failed_refresh_hold_last_good_records(self):
        from app import hr_projects
        self.config["bitrix24"]={"webhook":"https://example.test/invalid/"}
        failing=[]
        def fetch(method, params, key):
            self.assertEqual((method,key),("tasks.task.list","tasks"))
            self.assertIn("DATE_START",params["select"])
            self.assertNotIn("START_DATE_PLAN",params["select"])
            group=params["filter"]["GROUP_ID"]
            if group in failing:
                raise RuntimeError("private-error")
            base=dict(id="777",groupId=group,createdBy=15,responsibleId=12,status="2",
                      title="Тест",createdDate="2026-11-30T23:15:00+03:00",
                      deadline="2026-12-03T11:00:00+05:00",dateStart=None)
            if group==15:
                return [dict(base,dateStart="2026-12-01T22:30:00+03:00",createdBy=11)]
            if group==19:
                self.assertEqual(params["filter"]["CREATED_BY"],15)
                return [base,dict(base,createdBy=99,id="123",title="Задача стороннего отдела")]
            raise AssertionError(group)
        with patch("app.marketing_source.Reader.list_all", side_effect=fetch):
            self.assertTrue(hr_projects.refresh(self.db,self.config,self.app.rules))
            observed,rows=hr_projects.read(self.db,"19")
            self.assertEqual([x["id"] for x in rows],["777"])
            self.assertEqual(rows[0]["created"],"2026-12-01T01:15:00")
            self.assertEqual(hr_projects.read(self.db,"15")[1][0]["started"],"2026-12-02T00:30:00")
            failing.append(19)
            with patch("builtins.print") as log:
                self.assertFalse(hr_projects.refresh(self.db,self.config,self.app.rules))
            self.assertNotIn("private-error",str(log.call_args_list))
            self.assertEqual(hr_projects.read(self.db,"19"),(observed,rows))
        with self.db:
            self.db.execute("UPDATE hr_project_feeds SET observed='2026-12-21T11:00:00'")
        self.assertEqual(self.card("2026-11")["hr_controls"]["automation"]["plan"],0)
        self.assertEqual(self.card()["hr_controls"]["automation"]["plan"],1)

    def test_time_of_day_and_exact_termination_date(self):
        limit="2026-12-21T11:00:00"
        self.feed([task(1,deadline=limit),task(2,deadline=limit,closed=limit),
                   task(3,deadline=limit,closed="2026-12-21T11:00:01")],"19",limit)
        self.assertEqual(self.card()["hr_controls"]["automation"]["done"],2)
        with self.db:
            self.db.execute("UPDATE hr_project_feeds SET observed='2026-12-21T11:00:01' WHERE project='19'")
        self.assertEqual(self.card()["hr_controls"]["automation"]["done"],1)
        self.hires=[source.Hire("demo","1",date(2026,9,15),3),
                    source.Hire("demo","2",date(2026,10,31),0)]
        self.leave=[source.Leave("demo","1",date(2026,12,15),"excluded")]
        self.refresh()
        q=self.card()["hr_controls"]["quality"]
        self.assertEqual((q["passed"],q["failed"],q["total"]),(1,0,1))
        self.assertTrue(any(x["no_trial"] and x["outcome"] is None for x in q["rows"]))

    def test_open_recruitment_is_visible_without_hires_and_keeps_empty_month_score(self):
        self.feed([task(10, "2026-10-01", title="Тестовая вакансия"),
                   task(11, "2026-11-03", start="2026-12-01", deadline=None),
                   task(12, closed="2026-12-16"), task(13, status="7"),
                   task(14, "2026-12-29"), task(15, "2026-12-21")])
        self.feed([task(16, title="Посторонний проект")], "19")
        for role in ("hr", "director"):
            c = self.card(role=role)
            h = c["hr_controls"]["hiring"]
            waiting = h["open_searches"]
            self.assertEqual(waiting["asof"], "2026-12-21")
            self.assertEqual([(t["id"], t["days"]) for t in waiting["rows"]],
                             [("10",81), ("11",20), ("15",0)])
            self.assertTrue(waiting["rows"][0]["fallback"])
            self.assertIsNone(waiting["rows"][1]["deadline"])
            self.assertFalse(waiting["rows"][1]["fallback"])
            self.assertEqual((h["total"], h["unresolved"], h["counted"], h["task_mean"]), (0,0,0,None))
            self.assertEqual((c["items"][0]["payout"], c["items"][0]["pct"]), (2500,1))
            self.assertFalse(c["items"][0]["review_rows"])
        self.app.user("other")["view_dept_kpi"] = True
        self.assertNotIn("open_searches", str(self.card(role="other")))
        self.assertNotIn("Тестовая вакансия", str(self.api("/api/overview")))

    def test_search_period_end_unlinked_tasks_and_multi_hire_do_not_double_count(self):
        self.recruit()
        self.feed([task(1, "2026-11-03"), task(2, "2026-11-15", closed="2026-12-15"),
                   task(3, "2026-11-30", closed="2026-11-30")])
        def searches(period):
            return self.card(period)["hr_controls"]["hiring"]["open_searches"]
        nov = searches("2026-11")
        self.assertEqual(nov["asof"], "2026-11-30")
        self.assertEqual([(r["id"],r["days"]) for r in nov["rows"]], [("1",27),("2",15)])
        self.assertEqual([x["id"] for x in searches("2026-12")["rows"]], ["1"])
        self.set_link(0,"auto",level="specialist")
        self.set_link(1,"1",True,level="middle")
        self.assertEqual(searches("2026-12")["rows"], [])
        self.assertEqual(searches("2026-11"), nov)
        h = self.card()["hr_controls"]["hiring"]
        self.assertIn("1",[t["id"] for t in h["tasks"]])
        self.assertEqual((h["counted"],h["unresolved"],h["task_mean"]),(2,0,38))
        self.set_link(0,"1",True)
        self.assertEqual(searches("2026-12")["rows"], [])
        self.set_link(0,"auto")
        self.set_link(1,"review")
        self.assertEqual([x["id"] for x in searches("2026-12")["rows"]], ["1"])

    def test_earlier_recruitment_link_is_not_lost_after_month_change(self):
        self.feed([task(1, "2026-10-15")])
        self.set_link(0,"1",True,month="2026-11")
        self.assertEqual(self.card()["hr_controls"]["hiring"]["open_searches"]["rows"], [])
        with self.db:
            self.db.execute("DELETE FROM hr_hires WHERE event IN (SELECT event FROM hr_hire_links)")
        waiting = self.card()["hr_controls"]["hiring"]["open_searches"]
        self.assertEqual([r["id"] for r in waiting["rows"]], ["1"])

    def save_approval(self,index,day,*,role="hr",month="2026-12",expect=200,**fields):
        row=self.card(month)["hr_controls"]["hiring"]["rows"][index]
        data=dict(emp="hr",month=month,event=row["event"],revision=row["revision"],approved_on=day)
        self.api("/api/hr-hire-link",role,month,{**data,**fields},expect)

    def test_approval_is_independent_of_task_choice_and_survives_reload(self):
        self.recruit()
        self.feed([task(9,"2026-11-15")])
        self.save_approval(0,"2026-12-15")
        self.save_approval(1,"2026-11-30",role="director",choice="external")
        h=self.card()["hr_controls"]["hiring"]
        self.assertEqual([r["approval_days"] for r in h["rows"]],[0,19])
        self.assertEqual((h["approved"],h["missing_approvals"],h["approval_mean"]),(2,0,9.5))
        self.set_link(0,"9",True)
        self.set_link(1,"9",True)
        self.refresh()
        c=self.card(role="hr")
        entered=c["hr_controls"]["hiring"]["rows"]
        self.assertEqual([r["approved_on"] for r in entered],["2026-12-15","2026-11-30"])
        self.assertTrue(all(r["recruitment"]["confirmed"] for r in entered))
        self.save_approval(1,"2026-12-05")
        self.refresh()
        current=self.card()["hr_controls"]["hiring"]["rows"][1]
        self.assertEqual((current["approval_days"],current["choice"]),(14,"external"))
        self.assertEqual(current["recruitment"],entered[1]["recruitment"])
        self.save_approval(1,None)
        current=self.card()["hr_controls"]["hiring"]["rows"][1]
        self.assertIsNone(current["approved_on"])
        self.assertIsNone(current["approval_days"])
        self.assertEqual(current["recruitment"],entered[1]["recruitment"])
        self.assertEqual(self.card()["hr_controls"]["hiring"]["rows"][0]["approved_on"],"2026-12-15")

    def test_approval_requires_valid_dates_access_and_the_latest_revision(self):
        self.recruit()
        self.save_approval(0,"2026-12-01",role="other",expect=403)
        self.save_approval(0,"2026-12-01",role=None,expect=401)
        self.save_approval(0,"2026-12-01",role="director")
        self.save_approval(0,"2026-12-02",revision="",expect=400)
        for value in ("2026-12-16","2026-02-29","20261201","bad",[],True,0,{}):
            self.save_approval(0,value,expect=400)
        rows=self.card()["hr_controls"]["hiring"]["rows"]
        self.assertEqual(rows[0]["approved_on"],"2026-12-01")
        updates=[dict(event=r["event"],revision=r["revision"],approved_on=value)
                 for r,value in zip(rows,["2026-12-03","2026-12-20"])]
        self.api("/api/hr-hire-link","hr",data=dict(emp="hr",month="2026-12",links=updates),expect=400)
        self.assertEqual(self.card()["hr_controls"]["hiring"]["rows"][0]["approved_on"],"2026-12-01")
        self.app.user("other")["view_dept_kpi"]=True
        self.assertNotIn("approved_on",str(self.card(role="other")))
        self.assertNotIn("approved_on",str(self.api("/api/overview")))

    def pending(self, task_id, dates, *, month="2026-12", role="hr", expect=200, **extra):
        h=self.card(month)["hr_controls"]["hiring"]
        t=next(t for t in h["tasks"] if t["id"]==task_id)
        change=dict(task_id=task_id,task_version=t["version"],revision=t["approval_revision"],dates=dates)
        body=dict(emp="hr",month=month,task_approvals=[{**change,**extra}])
        self.api("/api/hr-hire-link",role,month,body,expect)

    def test_candidate_dates_without_a_hire_roll_forward_and_are_not_payroll(self):
        self.feed([task(9,"2026-11-10"), task(10,closed="2026-12-10")])
        self.pending("9",["2026-11-25"],month="2026-11")
        self.refresh()
        c=self.card(role="hr")
        h=c["hr_controls"]["hiring"]
        self.assertEqual(h["total"],0)
        t=next(t for t in h["tasks"] if t["id"]=="9")
        self.assertEqual(t["approval_dates"],["2026-11-25"])
        self.assertEqual((c["items"][0]["payout"],c["items"][0]["pct"]),(2500,1))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_hire_links").fetchone()[0],0)
        self.pending("9",["2026-12-05"],role="director")
        self.pending("9",["2026-11-28"],revision=t["approval_revision"],expect=400)
        h=self.card("2026-11")["hr_controls"]["hiring"]
        self.assertEqual(h["tasks"][-1]["approval_dates"],[])
        self.pending("9",["2026-11-27"],month="2026-11")
        latest=self.card()["hr_controls"]["hiring"]["tasks"][-1]
        self.assertEqual(latest["approval_dates"],["2026-11-27","2026-12-05"])
        self.pending("9",[])
        self.assertEqual(self.card()["hr_controls"]["hiring"]["tasks"][-1]["approval_dates"],[])
        self.app.user("other")["view_dept_kpi"]=True
        self.assertNotIn("approval_dates",str(self.card(role="other")))

    def test_candidate_date_moves_to_one_hire_only_on_explicit_selection(self):
        self.feed([task(9,"2026-11-10")])
        self.pending("9",["2026-11-25","2026-12-10"])
        self.recruit()
        def info():
            return self.card()["hr_controls"]["hiring"]
        self.set_link(0,"9",True,level="specialist")
        self.assertIsNone(info()["rows"][0]["approved_on"])
        self.assertEqual(len(info()["tasks"][0]["approval_dates"]),2)
        rev=info()["tasks"][0]["approval_revision"]
        initial=self.card()["items"][0]["payout"]
        self.save_approval(0,"2026-11-25",take_approval=dict(task_id="9",revision=rev))
        self.assertEqual(info()["rows"][0]["approval_days"],20)
        self.assertEqual(info()["tasks"][0]["approval_dates"],["2026-12-10"])
        self.assertEqual(self.card()["items"][0]["payout"],initial)
        self.set_link(1,"9",True,approved_on="2026-11-25",take_approval=dict(task_id="9",revision=rev),expect=400)
        self.assertIsNone(info()["rows"][1]["recruitment"]["selected"])
        rev=info()["tasks"][0]["approval_revision"]
        self.set_link(1,"9",True,level="specialist",approved_on="2026-12-10",take_approval=dict(task_id="9",revision=rev))
        self.assertEqual(info()["tasks"][0]["approval_dates"],[])
        self.assertEqual([r["approval_days"] for r in info()["rows"]],[20,9])
        self.assertEqual(info()["task_mean"],37)
        self.assertEqual(self.card()["items"][0]["payout"],1250)
        self.assertEqual(self.card("2026-11")["hr_controls"]["hiring"]["tasks"][0]["later_hire_approvals"],["2026-11-25"])

    def test_pending_dates_check_period_task_version_permissions_and_atomic_changes(self):
        self.feed([task(9), task(10,closed="2026-12-20")])
        self.pending("9",["2026-12-10"],role="other",expect=403)
        self.pending("9",["2026-12-10"],task_version="old",expect=400)
        for invalid in (["2026-12-22"],["bad"],[False],[None],"2026-12-12",{}):
            self.pending("9",invalid,expect=400)
        self.pending("10",["2026-12-10"],expect=400)
        self.pending("9",["2026-12-10"])
        self.feed([task(9,closed="2026-12-20")])
        h=self.card()["hr_controls"]["hiring"]
        self.assertEqual(h["tasks"][0]["approval_dates"],["2026-12-10"])
        self.pending("9",["2026-12-11"])
        self.assertEqual(self.card()["hr_controls"]["hiring"]["tasks"][0]["approval_dates"],["2026-12-11"])

    def test_approval_on_a_late_closing_does_not_confirm_or_change_the_link(self):
        self.hires=[source.Hire("office","A",date(2026,12,22),3,"Бухгалтер")]
        self.refresh(date(2026,12,23))
        self.feed([task(9,"2026-11-10",closed="2026-12-23")],at="2026-12-23T12:00:00")
        self.set_link(0,"9")
        before=self.card()
        original=before["hr_controls"]["hiring"]["rows"][0]
        self.assertFalse(original["recruitment"]["confirmed"])
        self.save_approval(0,"2026-11-25",role="director")
        after=self.card()
        row=after["hr_controls"]["hiring"]["rows"][0]
        self.assertEqual(row["recruitment"],original["recruitment"])
        self.assertEqual((row["approval_days"],row["recruitment"]["days"]),(27,42))
        self.assertEqual(after["items"][0]["payout"],0)
        self.assertEqual(after["items"][0]["status"],"awaiting")
        self.assertEqual(after["items"][0]["pct"],before["items"][0]["pct"])
        self.assertEqual(self.card("2026-11")["hr_controls"]["hiring"]["tasks"][0]["later_hire_approvals"],["2026-11-25"])

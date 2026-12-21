"""Synthetic HR hiring cohorts, aggregate-only import and access controls."""
from datetime import date, datetime
import json
import unittest
from unittest.mock import patch
from http.client import HTTPMessage
from app import common, hr_trial as hr, server


def hire(person, stamp, duration=3, org="office"):
    return hr.Hire(org, person, date.fromisoformat(stamp), duration)


def leave(person, stamp, cause="included", org="office"):
    return hr.Leave(org, person, date.fromisoformat(stamp), cause)


DATES = ["2026-11", "2026-12"]
TODAY = date(2026, 12, 21)


class Cohorts(unittest.TestCase):
    def test_calendar_events_dont_change_hiring_denominator(self):
        hires = [hire(str(i), "2026-10-12") for i in range(4)]
        hires += [hire(str(i), "2026-11-12") for i in range(4,8)]
        exits = [leave("1","2026-11-10"),leave("2","2026-12-10"),leave("older","2026-11-01")]
        result = hr.aggregate(DATES, TODAY, hires, exits)
        nov, dec = result["months"]
        self.assertEqual((nov["hired"],nov["left"],nov["early"],nov["observing"]), (4,2,1,4))
        self.assertEqual((nov["turnover"],nov["ongoing"]), (0,4))
        self.assertEqual((dec["hired"],dec["left"],dec["early"]), (0,1,1))
        self.assertIsNone(dec["turnover"])
        self.assertEqual(nov["origins"],{"2026-10":1})
        self.assertEqual(dec["origins"],{"2026-10":1})
        self.assertEqual(result["context"][0]["turnover"],50)
        self.assertNotIn("older",json.dumps(result))
        self.assertNotIn("office",json.dumps(result))

    def test_three_calendar_months_are_exclusive_and_not_ninety_days(self):
        self.assertEqual(hr.shift(date(2026,11,30),3),date(2027,2,28))
        hires = [hire(n, "2026-11-30") for n in ("a","b","c")]
        exits = [leave("a","2027-02-27"),leave("b","2027-02-28"),leave("c","2027-03-01")]
        nov=hr.aggregate(DATES,date(2027,3,2),hires,exits)["months"][0]
        self.assertEqual(nov["lost"],1)
        self.assertEqual(nov["turnover"],33.3)
        self.assertEqual(nov["observing"],0)
        self.assertEqual(nov["elapsed"],2)
        self.assertEqual(nov["on_trial_exit"],1)

    def test_rehire_repeated_document_and_organization(self):
        h = hire("a","2026-11-01")
        result = hr.aggregate(DATES,TODAY,[h,h,hire("a","2026-12-02")],
                              [leave("a","2026-11-22"),leave("a","2026-12-10",org="other")])
        nov,dec = result["months"]
        self.assertEqual((nov["hired"],nov["lost"],nov["turnover"]),(1,1,100))
        self.assertEqual((dec["hired"],dec["lost"],dec["turnover"]),(1,0,0))
        self.assertEqual(dec["early"],0)

    def test_unknown_reason_is_not_an_automatic_pass(self):
        hires=[hire("a","2026-11-01",0),hire("b","2026-11-04",1)]
        exits=[leave("a","2026-12-02","unknown"),leave("b","2026-12-06","excluded")]
        nov,dec=hr.aggregate(DATES,TODAY,hires,exits)["months"]
        self.assertEqual(nov["no_trial"],1)
        self.assertEqual(nov["elapsed"],1)
        self.assertEqual(nov["unknown_reason"],1)
        self.assertIsNone(nov["turnover"])
        self.assertEqual((dec["early"], dec["unknown_early"]),(0,1))

    def test_future_events_excluded_no_automatic_pass_after_probation_date(self):
        hires=[hire("a","2026-11-03",1),hire("b","2026-11-04",0.5),hire("c","2026-12-31")]
        nov,dec=hr.aggregate(DATES,TODAY,hires,[leave("a","2026-12-30")])["months"]
        self.assertEqual(nov["elapsed"],1)
        self.assertEqual(nov["unknown_trial"],1)
        self.assertIsNone(nov["passed"])
        self.assertEqual(dec["hired"],0)
        self.assertEqual(dec["left"],0)

    def test_unlinked_period_and_conflicting_duplicates_are_not_silently_counted(self):
        with self.assertRaises(ValueError):
            hr.aggregate(DATES,TODAY,[hire("a","2026-11-01"),hire("a","2026-11-01",2)],[])
        with self.assertRaises(ValueError):
            hr.aggregate(DATES,TODAY,[hire("a","2026-11-01"),hire("a","2026-11-09")],[])


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.con = common.connect(":memory:")
        self.addCleanup(self.con.close)
        cfg = {"mode":"demo", "employees":[
            dict(login="admin",role="manager",name="Администратор"),
            dict(login="hr",role="manager",name="HR-директор",visible=False,b24_user_id=15),
            dict(login="member",role="employee",name="Сотрудник",position="hr",visible=True,view_personnel=True),
        ]}
        self.app = server.App(config=cfg,con=self.con)
        self.tokens = {e["login"]:self.app.new_session(e["login"]) for e in cfg["employees"]}
        self.cfg = self.app.config
        self.cfg.update(mode="live",zup={"base_url":"https://example.test/ZUP/",
            "user":"sample-user","password":"synthetic-password","hr_trial":{
                "enabled":True,"months":DATES,"hr_user_id":15,"supervisor_ids":[33]}})
        self.hires=[hire("sample-person-id","2026-11-08")]
        self.decisions=[leave("sample-person-id","2026-12-10")]

    def request(self, who, status, method="GET"):
        h = server.Handler.__new__(server.Handler)
        h.app, h.path = self.app, "/api/hr-trial"
        h.headers = HTTPMessage()
        h.body = lambda:{}
        h.client_address = ("127.0.0.1",1)
        if who:
            h.headers["Cookie"]="kpi_session="+self.tokens[who]
        res=h.api_response(method,h.path,{})
        self.assertEqual(res.code,status)
        return res.data

    def fresh(self):
        with patch("app.zup_hr.fetch",return_value=(TODAY,self.hires,self.decisions)):
            self.assertTrue(hr.refresh(self.con,self.cfg))

    def test_unmapped_employee_gets_no_data_and_import_does_not_export_people(self):
        before = [self.app.engine.overview(m) for m in DATES]
        self.fresh()
        self.assertEqual(before,[self.app.engine.overview(m) for m in DATES])
        self.assertFalse(self.app.rules["positions"]["hr"]["draft"])
        self.assertEqual(self.app.engine.compute("member","2026-12")["payout"],0)
        data = self.request("hr",200)
        self.assertNotIn("trial",data)
        self.assertTrue(data["available"])
        stored = self.con.execute("SELECT payload FROM hr_trial_report").fetchone()[0]
        self.assertEqual(json.loads(stored)["months"][0]["lost"],1)
        for k in ("sample-user","sample-person-id","synthetic-password","office","2026-11-08","2026-12-10"):
            self.assertNotIn(k,stored)
            self.assertNotIn(k,json.dumps(data))

    def test_access_admin_only_no_role_or_personnel_expansion(self):
        self.request(None,401)
        self.request("member",403)
        self.request("admin",405,"POST")
        self.assertFalse(self.request("admin",200)["available"])
        bootstrap = self.app.bootstrap(self.app.user("admin"))
        self.assertIsNone(bootstrap["hr_login"])
        self.assertEqual([i["code"] for i in bootstrap["positions"]["hr"]["items"]],
                         ["hr_vacancy_time","hr_probation","hr_productivity","hr_turnover",
                          "hr_automation","hr_discipline"])
        self.assertIsNone(self.app.bootstrap(self.app.user("member"))["hr_login"])
        self.fresh()
        self.assertTrue(self.request("admin",200)["available"])
        self.request("member",403)
        self.cfg["zup"]["hr_trial"]["enabled"]=False
        self.assertFalse(self.request("admin",200)["available"])
        self.assertIsNone(self.app.bootstrap(self.app.user("admin"))["hr_login"])

    def test_error_keeps_last_complete_snapshot_and_suppresses_private_errors(self):
        self.fresh()
        before=self.request("admin",200)
        with patch("app.zup_hr.fetch",side_effect=ValueError("private-payload")):
            self.assertFalse(hr.refresh(self.con,self.cfg))
        fallback=self.request("admin",200)
        self.assertTrue(fallback["error"])
        self.assertEqual(fallback["months"],before["months"])
        self.assertEqual(fallback["updated"],before["updated"])
        self.assertNotIn("private-payload",str(fallback))
        self.fresh()
        self.assertIsNone(self.request("admin",200)["error"])

    def test_no_network_for_demo_or_disabled(self):
        with patch("app.zup_hr.Reader") as reader:
            self.cfg["mode"]="demo"
            self.assertFalse(hr.refresh(self.con,self.cfg))
            self.cfg["mode"]="live"
            self.cfg["zup"]["hr_trial"]["enabled"]=False
            self.assertFalse(hr.refresh(self.con,self.cfg))
            reader.assert_not_called()

    def test_local_task_contribution_excludes_self_and_other_departments(self):
        self.fresh()
        self.assertIsNone(self.request("hr",200)["months"][0]["tasks"])
        stamp="2026-12-18T12:00:00"
        self.con.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                         (stamp, stamp, "ok", "Б24 → task_ledger: 3"))
        for key, creator, closed in (("x",33,"2026-11-02"), ("y",33,"2026-11-05"),
                                     ("z",15,"2026-11-05"), ("zz",42,"2026-11-05")):
            self.con.execute("""INSERT INTO task_ledger(id,uid,creator,title,status,created,deadline,closed,history)
                  VALUES(?,15,?,'Private name','5','2026-11-01','2026-11-03',?,?)""",
                  (key,creator,closed,json.dumps([[closed,"STATUS","2","5","15"]])))
        data = self.request("hr",200)
        self.assertEqual(data["months"][0]["tasks"],{"total":2,"completed":2,"violations":1,"efficiency":50})
        self.assertIsNone(data["months"][1]["tasks"]["efficiency"])
        self.assertNotIn("Private name",str(data))

    def test_invalid_months_are_not_queried(self):
        for bad in ([],["2026-13"],["2026-11","2027-01"],["2026-12","2026-12"]):
            with self.assertRaises(ValueError):
                hr.periods({"months":bad})

    def test_existing_hourly_cycle_refreshes_hr_without_blocking_ordinary_sources(self):
        from app import sync
        from app.zup import ZupError

        with patch("app.zup_hr.fetch", return_value=(TODAY,self.hires,self.decisions)) as read:
            sync.run(self.con,self.cfg)
            read.assert_called_once()
            self.assertTrue(self.request("admin",200)["available"])
        with patch("app.zup_hr.fetch",side_effect=ZupError("ЗУП вернула HTTP 401.")):
            with patch("app.sync.fetch_letters",return_value=[]) as usual:
                self.cfg["letters_sheet"]={"url":"https://example.invalid/"}
                sync.run(self.con,self.cfg)
                usual.assert_called_once()
        data=self.request("admin",200)
        self.assertIn("401",data["error"])
        self.assertTrue(data["available"])
        self.assertFalse(sync.is_running())

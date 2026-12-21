"""Local-only fixtures for vacancy history, date assignment and project snapshots."""
import datetime as dt
import json
import unittest

from app import common, hh_connector as hh, hh_sync, hr_automation, hr_hiring
from app.hr_trial import Hire


class Sources(unittest.TestCase):
    def setUp(self):
        self.db = common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.owner = dict(login="hr", b24_user_id=15)

    def test_calendar_day_in_office_zone_and_moving_without_new_count_snapshot(self):
        active = dict(id="92", name="Старший специалист", area={"name":"Город"},
                      published_at="2026-11-30T21:30:00+00:00", counters=dict(views=4,responses=1),
                      contacts={"phone":"do-not-keep"}, resume="never-store")
        closed = dict(id="87", name="Инженер", published_at="2026-10-12T10:00:00+05:00",
                      archived_at="2026-11-20T11:00:00+05:00", contacts="private")

        def get(endpoint,params):
            if endpoint == hh.QUALITY:
                return {"employer_statistics":{"received":0}}
            self.assertIn(endpoint,[hh.ACTIVE,hh.ARCHIVE])
            return dict(page=0,pages=1,found=1,items=[active if endpoint==hh.ACTIVE else closed])

        def collect():
            data=hh.statistics(get, include_archive=True)
            self.assertNotIn("do-not-keep",str(data))
            self.assertNotIn("never-store",str(data))
            self.assertNotIn("published",data["rows"][0])
            return data

        stamp=dt.datetime(2026,12,10,10,tzinfo=hh.LOCAL).timestamp()
        self.assertEqual(hh_sync.store_snapshot(self.db,collect(),0,stamp),"updated")
        rows=self.db.execute("SELECT published,title FROM hr_publications ORDER BY vacancy").fetchall()
        self.assertEqual([tuple(r) for r in rows],[("2026-10-12","Инженер"),("2026-12-01","Старший специалист")])
        active["published_at"]="2026-12-12T10:00:00+05:00"
        self.assertEqual(hh_sync.store_snapshot(self.db,collect(),1,stamp+86400*3),"unchanged")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_publications").fetchone()[0],3)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM personnel_reports").fetchone()[0],1)
        # One vacancy number, different placement periods, no invented availability in the gap.
        events=[Hire("org",str(day),dt.date(2026,12,day),3,"Старший специалист") for day in (9,11,12)]
        hr_hiring.store_hires(self.db,["2026-12"],events,dt.date(2026,12,14))
        link=hr_hiring.report(self.db,self.owner,"2026-12",3,details=True)
        self.assertEqual([r["days"] for r in link["rows"]],[8,None,0])
        self.assertEqual((link["matched"],link["pending"],link["mean"]),(2,1,4))

    def test_same_day_is_zero_not_missing_and_duplicate_hire_has_one_key(self):
        hire=Hire("secret-org-key","secret-employee-key",dt.date(2026,11,1),3,"Инженер")
        hr_hiring.store_hires(self.db,["2026-11"],[hire,hire],dt.date(2026,11,2))
        hr_hiring.store_publications(self.db,[dict(published="2026-11-01",row=dict(name="ИНЖЕНЕР",id="72"))],
                                    dt.date(2026,11,2))
        report=hr_hiring.report(self.db,self.owner,"2026-11",1,details=True)
        self.assertEqual(report["mean"],0)
        self.assertEqual(report["matched"],1)
        self.assertNotIn("secret-",json.dumps(report))
        self.assertFalse(hr_hiring.report(self.db,self.owner,"2026-11",2)["complete"])

    def test_deadline_moved_next_month_and_archive_after_ledger_rollover(self):
        self.db.execute("""INSERT INTO sync_log(started,finished,status,message)
              VALUES ('2026-12-05T08:00:00','2026-12-05T08:02:00','ok','task_ledger')""")
        hist = json.dumps([["2026-12-03T08:00:00","DEADLINE","2026-11-30","2026-12-12",17]])
        self.db.execute("""INSERT INTO task_ledger(id,project_id,project,uid,creator,created,deadline,status,history)
                    VALUES('12','9','Тест',17,12,'2026-11-15','2026-12-12','2',?)""",(hist,))
        hr_automation.save(self.db,{},self.owner,"2026-11",{"project":"9","revision":""},"admin")
        result = hr_automation.report(self.db,{},self.owner,"2026-11",details=True)
        self.assertEqual((result["plan"],result["done"]),(1,0))
        self.assertEqual(result["rows"][0]["deadline"],"2026-11-30")
        hr_automation.store_recent(self.db,{},self.owner)
        self.db.execute("DELETE FROM task_ledger")
        self.db.execute("""INSERT INTO sync_log(started,finished,status,message)
              VALUES ('2027-09-01T10:00:00','2027-09-01T10:01:00','ok','task_ledger')""")
        result = hr_automation.report(self.db,{},self.owner,"2026-11",details=True)
        self.assertTrue(result["archived"])
        self.assertEqual(result["plan"],1)
        self.assertNotIn("rows",result)

    def test_empty_plan_does_not_count_unscheduled_work_or_subtasks(self):
        self.db.execute("""INSERT INTO sync_log(started,finished,status,message)
              VALUES ('2026-12-21T08:00:00','2026-12-21T08:02:00','ok','task_ledger')""")
        self.db.executemany("""INSERT INTO task_ledger(id,project_id,project,uid,creator,created,deadline,parent,status,history)
             VALUES(?,'12','Тест',21,10,'2026-12-01',?,?,?,'[]')""",
             [("1",None,None,"2"),("2","2026-12-10","1","5"),("3","2026-12-15",None,"7")])
        hr_automation.save(self.db,{},self.owner,"2026-12",{"project":"12","revision":""},"admin")
        result=hr_automation.report(self.db,{},self.owner,"2026-12")
        self.assertEqual((result["plan"],result["done"],result["children"],result["cancelled"],result["no_deadline"]),
                         (0,0,1,1,1))

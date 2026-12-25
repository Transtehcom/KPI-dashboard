"""Public KPI cards hide deleted records. The administrator's per-month bin can undo them."""
from datetime import date
import json
from unittest.mock import patch
import unittest

from app import common, manual, hr_trial
import test_hr_live as legacy
import test_marketing_live as marketing


class DeletedHR(unittest.TestCase):
    setUp = legacy.HRLive.setUp
    refresh = legacy.HRLive.refresh
    api = legacy.HRLive.api
    card = legacy.HRLive.card
    feed_project = legacy.HRLive.feed_project
    link = legacy.HRLive.link

    def prepare(self):
        self.hires=[
            hr_trial.Hire("demo","one",date(2026,12,10),3,"Первая должность","Имя Один"),
            hr_trial.Hire("demo","two",date(2026,12,19),3,"Вторая должность","Имя Два")]
        self.refresh()
        self.feed_project("15",dict(status="5", closed="2026-12-10"),dict(created="2026-11-18"))
        self.link(0,"external",approved_on="2026-12-02")

    def change(self, code, kind, ref, value=True, *, role="director", expect=200, decision=False, **kw):
        return self.api("/api/kpi-decision" if decision else "/api/kpi-exclusion",role,
                        data=dict(emp="hr",month="2026-12",code=code,kind=kind,ref=ref,value=value,**kw),
                        expect=expect)

    def removed(self, role="director", month="2026-12", expect=200):
        return self.api("/api/kpi-deleted",role=role,month=month,expect=expect).get("records",[])

    def test_removal_is_scoped_private_persistent_and_reversible(self):
        self.prepare()
        card=self.card()
        original=card["hr_controls"]["hiring"]
        ref=original["rows"][0]["event"]
        self.assertEqual(len(original["rows"]),2)
        self.assertEqual(card["deleted_count"],0)
        self.change("hr_vacancy_time","hire",ref,1,decision=True)
        self.change("hr_vacancy_time","hire",ref)
        self.refresh()
        for role in ("hr","director"):
            result=self.card(role=role)
            h=result["hr_controls"]["hiring"]
            self.assertEqual((h["total"],h["unresolved"],h["counted"],h["approved"]),(1,1,0,0))
            self.assertEqual([r["name"] for r in h["rows"]],["Имя Два"])
            self.assertNotIn(ref,str(result["items"][0]))
            self.assertNotIn("Имя Один",str(h))
            self.assertEqual(len(result["hr_controls"]["quality"]["rows"]),2)
            self.assertEqual(result["hr_controls"]["adaptation"]["plan"],2)
            if role=="hr":
                self.assertNotIn("deleted_count",result)
            else:
                self.assertEqual(result["deleted_count"],1)
        self.removed("hr",expect=403)
        self.removed("other",expect=403)
        self.removed(None,expect=401)
        self.assertEqual(self.removed(month="2026-11"),[])
        self.change("hr_vacancy_time","hire",ref,False,role="hr",expect=403)
        self.change("hr_vacancy_time","hire",ref,0,decision=True,expect=400)
        self.api("/api/hr-hire-link","hr",data=dict(emp="hr",month="2026-12",event=ref,
                 revision=original["rows"][0]["revision"],approved_on=None),expect=400)
        deleted,=self.removed()
        self.assertIn("Имя Один",deleted["label"])
        self.assertIn("Первая должность",deleted["label"])
        self.assertEqual((deleted["n"],deleted["kind"],deleted["ref"]),(1,"hire",ref))
        self.assertEqual(deleted["author"],"Директор")
        self.assertTrue(deleted["removed_at"])
        self.change("hr_vacancy_time","hire",ref,False,revision="outdated",expect=400)
        self.change("hr_vacancy_time","hire",ref,False,revision=deleted["revision"])
        self.assertEqual(self.removed(),[])
        back=self.card()
        self.assertEqual(back["hr_controls"]["hiring"],original)
        self.assertEqual(back["items"][0]["review_rows"][0]["value"],1)
        self.assertEqual(back["deleted_count"],0)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_hires WHERE event=?",(ref,)).fetchone()[0],1)

    def test_old_exclusion_gets_a_label_and_does_not_leave_an_empty_approval_card(self):
        self.prepare()
        refs=[r["event"] for r in self.card()["hr_controls"]["hiring"]["rows"]]
        for ref in refs:
            self.db.execute("""INSERT INTO kpi_exclusions(emp,month,code,kind,ref,author,updated)
                            VALUES('hr','2026-12','hr_vacancy_time','hire',?,'director','2026-12-21 08:15:00')""",(ref,))
        self.db.commit()
        c=self.card()
        self.assertEqual(c["hr_controls"]["hiring"]["rows"],[])
        self.assertEqual(c["items"][0]["review_rows"],[])
        self.assertEqual(c["items"][0]["payout"],2000)
        self.assertTrue(c["hr_controls"]["hiring"]["open_searches"]["rows"])
        self.assertEqual(len(self.removed()),2)
        self.assertIn("Имя Один",str(self.removed()))

    def test_all_hr_rosters_and_prior_month_switches(self):
        self.prepare()
        self.feed_project("19",dict(deadline="2026-12-29"))
        self.add_task()
        for n,key,kind in ((2,"quality","trial"),(3,"adaptation","productivity"),
                           (4,"automation","it_task"),(5,None,"assignment")):
            before=self.card()
            item=before["items"][n-1]
            ref=item["review_rows"][0]["ref"]
            self.change(item["code"],kind,ref)
            card=self.card()
            self.assertNotIn(ref,[r["ref"] for r in card["items"][n-1]["review_rows"]])
            if key:
                rows=card["hr_controls"][key]["rows"]
                self.assertNotIn(ref,[r.get("event",r.get("id")) for r in rows])
            self.assertEqual([r["n"] for r in self.removed()],[n])
            self.change(item["code"],kind,ref,False)
            self.assertEqual(self.card()["items"][n-1]["payout"],item["payout"])

    def add_task(self):
        stamp="2026-12-21T11:00:00"
        self.db.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                        (stamp, stamp, "ok", "Б24 → task_ledger"))
        self.db.execute("""INSERT INTO task_ledger(id,uid,creator,title,status,created,deadline,closed,history)
                    VALUES('999',15,1,'test','5','2026-12-01','2026-12-10','2026-12-12','[]')""")
        self.db.commit()


class DeletedMarketing(unittest.TestCase):
    setUp=marketing.LiveMarketingTest.setUp
    month=marketing.LiveMarketingTest.month
    leads=staticmethod(marketing.LiveMarketingTest.leads)
    request=marketing.LiveMarketingTest.request
    update=marketing.LiveMarketingTest.update
    decide=marketing.LiveMarketingTest.decide

    def test_marketing_evidence_never_rebuilds_an_excluded_lead(self):
        for n,code in enumerate(("marketing_companies","marketing_investments")):
            first=self.request()
            before=first["marketing_evidence"]["items"][code]
            self.decide("1",True,code=code,endpoint="/api/kpi-exclusion")
            self.update()
            card=self.request()
            info=card["marketing_evidence"]["items"][code]
            self.assertEqual(info["total"],len(before["rows"])-1)
            self.assertEqual(len(info["rows"]),info["total"])
            self.assertNotIn("1",[r["id"] for r in info["rows"]])
            self.assertNotIn("1",[r["ref"] for r in card["items"][n]["review_rows"]])
            deleted=self.request(path="/api/kpi-deleted")["records"]
            self.assertEqual([(r["code"],r["ref"]) for r in deleted],[(code,"1")])
            self.decide("1",False,code=code,endpoint="/api/kpi-exclusion")
            self.assertEqual(self.request()["items"][n]["payout"],first["items"][n]["payout"])

    def test_removed_source_cannot_be_fabricated_and_can_be_reinstated_later(self):
        self.decide("404",True,status=400,endpoint="/api/kpi-exclusion")
        self.decide("1",True,endpoint="/api/kpi-exclusion")
        saved=self.items["marketing_companies"]
        self.items["marketing_companies"]=self.leads(0)
        self.update()
        deleted,=self.request(path="/api/kpi-deleted")["records"]
        self.assertFalse(deleted["available"])
        self.assertIn("1",deleted["label"])
        self.decide("1",False,endpoint="/api/kpi-exclusion")
        self.items["marketing_companies"]=saved
        self.update()
        self.assertEqual(self.request()["items"][0]["payout"],1850)

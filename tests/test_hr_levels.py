"""Per-hire recruitment level, source selection, access and month isolation."""
from datetime import date
import unittest

from app import hr_hiring, hr_trial
import test_hr_combined as combined


class HiringLevelTests(unittest.TestCase):
    setUp = combined.UpdatedHR.setUp
    refresh = combined.UpdatedHR.refresh
    api = combined.UpdatedHR.api
    card = combined.UpdatedHR.card
    feed = combined.UpdatedHR.feed
    set_link = combined.UpdatedHR.set_link
    decide = combined.UpdatedHR.decide

    def prepare(self):
        self.hires = [hr_trial.Hire("demo", "one", date(2026, 12, 21), 3, "Инженер"),
                      hr_trial.Hire("demo", "two", date(2026, 12, 22), 3, "Бухгалтер")]
        self.refresh(date(2026, 12, 25))
        self.feed([combined.task(9, "2026-11-10", start="2026-11-12")], at="2026-12-25T10:00:00")
        with self.db:
            hr_hiring.store_publications(self.db, [
                {"row":dict(id="91",name="Бухгалтер"),"published":"2026-06-24","closed":"2026-12-23"}],
                observed=date(2026,12,25))

    def hires_view(self):
        return self.card()["hr_controls"]["hiring"]

    def change(self, index, level, *, expect=200, role="hr", revision=None):
        row = self.hires_view()["rows"][index]
        self.api("/api/hr-hire-link",role, data={
            "emp":"hr","month":"2026-12","event":row["event"],"level":level,
            "revision":row["revision"] if revision is None else revision}, expect=expect)

    def test_one_task_two_independent_levels_survive_changes_refresh_and_undo(self):
        self.prepare()
        self.set_link(0,"9",True,approved_on="2026-12-05")
        self.set_link(1,"9",True,approved_on="2026-11-25")
        self.change(0,"specialist")
        self.change(1,"senior",role="director")
        self.refresh(date(2026,12,25))
        view = self.hires_view()
        self.assertEqual([(k,v["min"],v["max"]) for k,v in view["levels"].items()],
                         [("senior",60,90),("middle",35,45),("specialist",21,35)])
        first,second = view["rows"]
        self.assertEqual((first["level"],first["kpi_source"],first["kpi_days"]),("specialist","started",39))
        self.assertEqual((second["level"],second["kpi_source"],second["kpi_days"]),("senior","hh",181))
        self.assertEqual([r["approved_on"] for r in view["rows"]],["2026-12-05","2026-11-25"])
        self.assertTrue(all(r["recruitment"]["confirmed"] for r in view["rows"]))
        self.change(1,"middle")
        self.assertEqual(self.hires_view()["rows"][1]["level"],"middle")
        self.decide("hr_vacancy_time","hire",second["event"],True,exclude=True)
        self.assertEqual(self.hires_view()["total"],1)
        self.decide("hr_vacancy_time","hire",second["event"],False,exclude=True)
        self.assertEqual(self.hires_view()["rows"][1]["level"],"middle")
        self.assertEqual(self.hires_view()["rows"][0],first)

    def test_level_alone_never_confirms_or_selects_a_task(self):
        self.prepare()
        self.change(1,"middle")
        second = self.hires_view()["rows"][1]
        self.assertEqual(second["level"],"middle")
        self.assertEqual(second["kpi_days"],181)
        self.assertIsNone(second["recruitment"]["selected"])
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.set_link(1,"9",True)
        self.assertEqual(self.hires_view()["rows"][1]["level"],"middle")

    def test_invalid_key_access_conflict_and_atomic_batch(self):
        self.prepare()
        previous = self.hires_view()["rows"]
        for level in ("bad", "", "45", 0, True, {}, []):
            with self.subTest(level=level):
                self.change(1,level,expect=400)
        self.change(1,"middle",expect=403,role="other")
        self.api("/api/hr-hire-link","director",data={"emp":"hr","month":"2026-12","links":[
            dict(event=r["event"],revision=r["revision"],level=level)
            for r,level in zip(previous,["senior","typo"])]},expect=400)
        self.assertEqual(self.hires_view()["rows"],previous)
        self.change(0,"middle")
        self.change(0,"senior",revision=previous[0]["revision"],expect=400)
        self.assertEqual(self.hires_view()["rows"][0]["level"],"middle")

    def test_inclusive_maximum_and_first_late_day_are_individual_not_monthly(self):
        from datetime import timedelta
        end = date(2026,12,22)
        for level,low,top in (("senior",60,90),("middle",35,45),("specialist",21,35)):
            self.hires=[hr_trial.Hire("demo", level, end, 3, "Тест")]
            self.refresh(date(2026,12,25))
            for days in (0, low-1, low, low+1, top, top+1, top+50):
                with self.subTest(level=level, days=days):
                    self.feed([combined.task(9,(end-timedelta(days=days)).isoformat(),closed=end.isoformat())],
                              at="2026-12-25T10:00:00")
                    self.change(0,level)
                    card=self.card()
                    row=card["hr_controls"]["hiring"]["rows"][0]
                    self.assertEqual(row["kpi_days"],days)
                    self.assertEqual(row["on_time"],days<=top)
                    self.assertEqual(row["late_days"],max(0,days-top))
                    self.assertEqual(card["items"][0]["payout"],2000 if days<=top else 0)

    def test_two_of_three_different_levels_are_67_percent_and_1340_rubles(self):
        from datetime import timedelta
        ends=[date(2026,12,day) for day in (20,21,22)]
        self.hires=[hr_trial.Hire("demo",str(i),end,3,"Тест") for i,end in enumerate(ends,1)]
        self.refresh(date(2026,12,25))
        self.feed([combined.task(i,(end-timedelta(days=days)).isoformat(),closed=end.isoformat())
                   for i,(end,days) in enumerate(zip(ends,[66,45,36]),1)],at="2026-12-25T10:00:00")
        self.assertEqual(self.hires_view()["missing_levels"],3)
        self.change(0,"senior")
        self.change(1,"middle")
        pending=self.card()["items"][0]
        self.assertEqual((pending["status"],pending["payout"]),("awaiting",0))
        self.change(2,"specialist")
        card=self.card()
        view=card["hr_controls"]["hiring"]
        self.assertEqual((view["on_time"],view["late"],view["total"]),(2,1,3))
        self.assertEqual(round(card["items"][0]["pct"]*100),67)
        self.assertEqual(card["items"][0]["payout"],1340)
        self.assertEqual(card["trend"][11]["payout"],1340)
        self.assertEqual(self.api("/api/overview")["totals"]["payout"],1340)
        event=view["rows"][2]["event"]
        self.decide("hr_vacancy_time","hire",event,True,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],2000)
        self.decide("hr_vacancy_time","hire",event,False,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],1340)
        self.change(2,None)
        self.assertEqual(self.card()["items"][0]["status"],"awaiting")

    def test_empty_zup_month_gets_full_amount_but_a_missing_import_does_not(self):
        self.feed([combined.task(123)])
        item=self.card()["items"][0]
        self.assertEqual((item["pct"],item["payout"],item["status"]),(1,2000,"met"))
        self.prepare()
        self.db.execute("DELETE FROM hr_hires WHERE hired_on='2026-12-22'")
        item=self.card()["items"][0]
        self.assertIsNone(item["pct"])
        self.assertEqual(item["payout"],0)

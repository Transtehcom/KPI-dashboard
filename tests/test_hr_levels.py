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

    def test_december_hh_hires_without_a_logistics_task_pay_half_across_views(self):
        self.hires = [hr_trial.Hire("demo", "a", date(2026, 12, 22), 3, "Бухгалтер"),
                      hr_trial.Hire("demo", "b", date(2026, 12, 25), 3, "Специалист по логистике")]
        self.refresh(date(2026, 12, 25))
        self.feed([combined.task(9, "2026-11-10", closed="2026-12-23")], at="2026-12-25T10:00:00")
        with self.db:
            hr_hiring.store_publications(self.db, [
                {"row":dict(id="91",name="Бухгалтер"),"published":"2026-06-24","closed":"2026-07-24"},
                {"row":dict(id="92",name="Специалист по логистике"),"published":"2026-12-01"}],
                observed=date(2026,12,25))
        self.set_link(0,"9",True,choice="91:2026-06-24",level="senior")
        self.change(1,"specialist")
        event=self.hires_view()["rows"][1]["event"]
        self.decide("hr_vacancy_time","hire",event,1)
        card=self.card(role="hr")
        item=card["items"][0]
        self.assertEqual((item["pct"],item["payout"],item["status"]),(.5,1250,"partial"))
        view=card["hr_controls"]["hiring"]
        self.assertEqual([(r["kpi_source"],r["kpi_days"],r["on_time"]) for r in view["rows"]],
                         [("hh",181,False),("hh",24,True)])
        self.assertEqual((view["counted"],view["on_time"],view["late"],view["missing_links"],view["unresolved"]),
                         (2,1,1,0,0))
        self.assertIsNone(view["rows"][1]["recruitment"]["selected"])
        self.assertEqual((view["task_mean"],view["kpi_mean"]),(42,102.5))
        self.assertEqual(card["trend"][11]["payout"],1250)
        overview=self.api("/api/overview")
        self.assertEqual(overview["totals"]["payout"],1250)
        self.assertFalse(any("Скорость закрытия вакансий" in a["text"] for a in overview["alerts"]))
        self.assertEqual(self.card("2026-11")["hr_controls"]["pending_months"],[])

    def test_hh_hire_does_not_depend_on_project_feed_but_needs_level_and_review(self):
        self.hires=[hr_trial.Hire("demo","one",date(2026,12,21),3,"Инженер")]
        self.refresh()
        with self.db:
            hr_hiring.store_publications(self.db,[
                {"row":dict(id="91",name="Инженер"),"published":"2026-12-21"}],observed=date(2026,12,21))
        missing=self.card()["items"][0]
        self.assertEqual((missing["status"],missing["payout"]),("awaiting",0))
        self.change(0,"specialist")
        card=self.card()
        view=card["hr_controls"]["hiring"]
        self.assertIsNone(view["tasks_asof"])
        self.assertEqual((view["kpi_mean"],view["task_mean"]),(0,None))
        self.assertEqual(card["items"][0]["payout"],2500)
        event=view["rows"][0]["event"]
        self.decide("hr_vacancy_time","hire",event,0)
        held=self.card()["items"][0]
        self.assertEqual((held["status"],held["payout"]),("awaiting",0))
        self.assertNotIn("задач",held["hr_note"])
        self.decide("hr_vacancy_time","hire",event,None)
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.set_link(0,"auto",choice="external")
        self.decide("hr_vacancy_time","hire",event,1)
        self.assertEqual(self.card()["items"][0]["payout"],0)

    def test_optional_task_confirmation_only_matters_after_switch_to_task_timing(self):
        self.hires=[hr_trial.Hire("demo","one",date(2026,12,21),3,"Инженер")]
        self.refresh()
        with self.db:
            hr_hiring.store_publications(self.db,[
                {"row":dict(id="91",name="Инженер"),"published":"2026-12-01"}],observed=date(2026,12,21))
        self.feed([combined.task(9,"2026-11-01",start="2026-12-02")])
        self.set_link(0,"9",False,level="specialist")
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.assertIsNone(self.hires_view()["task_mean"])
        self.set_link(0,"9",False,choice="external")
        self.assertEqual(self.card()["items"][0]["status"],"awaiting")
        self.assertEqual(self.hires_view()["missing_links"],1)
        self.set_link(0,"9",True)
        view=self.hires_view()
        self.assertEqual((view["rows"][0]["kpi_source"],view["kpi_mean"]),("started",19))
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.feed([])
        self.assertEqual(self.card()["items"][0]["payout"],0)
        self.set_link(0,"auto",choice="auto")
        self.assertEqual(self.card()["items"][0]["payout"],2500)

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
                    self.assertEqual(card["items"][0]["payout"],2500 if days<=top else 0)

    def test_two_of_three_different_levels_are_67_percent_and_1675_rubles(self):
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
        self.assertEqual(card["items"][0]["payout"],1675)
        self.assertEqual(card["trend"][11]["payout"],1675)
        self.assertEqual(self.api("/api/overview")["totals"]["payout"],1675)
        event=view["rows"][2]["event"]
        self.decide("hr_vacancy_time","hire",event,True,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],2500)
        self.decide("hr_vacancy_time","hire",event,False,exclude=True)
        self.assertEqual(self.card()["items"][0]["payout"],1675)
        self.change(2,None)
        self.assertEqual(self.card()["items"][0]["status"],"awaiting")

    def test_empty_zup_month_gets_full_amount_but_a_missing_import_does_not(self):
        self.feed([combined.task(123)])
        item=self.card()["items"][0]
        self.assertEqual((item["pct"],item["payout"],item["status"]),(1,2500,"met"))
        self.prepare()
        self.db.execute("DELETE FROM hr_hires WHERE hired_on='2026-12-22'")
        item=self.card()["items"][0]
        self.assertIsNone(item["pct"])
        self.assertEqual(item["payout"],0)

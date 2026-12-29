"""Synthetic marketing funnel, source and access fixtures."""
import datetime as dt
import json
import unittest

from app import common, marketing as m, marketing_source as src


def lead(i, **more):
    item=dict(id=str(i),author="7",owner="11",tags=["EPC"],status="В работе",semantic="P",
              created="2026-11-01T10:00:00",company=str(100+i),stage_id="IN_PROCESS")
    return dict(item,**more)


def move(i,code,at,semantic="P"):
    titles={"D":"Распределённые","N":"Не обработан","TK":"Запросили ТКП",
            "M":"Переговоры о встрече","S":"Качественный лид","F":"Не целевой"}
    return dict(id=f"lead1:{i}",stage_id=code,stage=titles[code],semantic=semantic,ts="2026-11-01T"+at)


def call(i=1, **more):
    return dict(dict(ID=str(i),COMPLETED="Y",TYPE_ID="2",DIRECTION="2",
                     START_TIME="2026-11-01T11:10:00+05:00",END_TIME="2026-11-01T11:10:00+05:00",
                     RESPONSIBLE_ID="11",PROVIDER_ID="VOXIMPLANT_CALL",SUBJECT="do not retain this"),**more)


def deal(i, **more):
    return dict(dict(id=str(i),lead="1",owner="11",company="101",created="2026-11-12T10:00:00",won=False),**more)


class Funnel(unittest.TestCase):
    def setUp(self):
        self.events=[move(2,"D","11:00:00"),move(3,"D","11:00:00"),
                     move(10,"M","11:00:00"),move(12,"S","12:00:00","S")]
        self.leads=[lead(1,status="Качественный лид",semantic="S"),lead(2,tags=["Инвестиции"]),
                    lead(3,tags=[]),lead(4,author="8")]
        self.cfg={"bitrix24":{"webhook":"https://example.test/rest/user/secret-value"}}

    def calculate(self, **kw):
        params=dict(leads=self.leads,uid="7",stages={"1":self.events,"2":[move(4,"D","10:30:00")]},
                    touches={"1":[src.attempt(call())],"2":[]},deals=[deal(1),deal(2,won=True)],
                    names={"11":"Менеджер","12":"Другой"},stamp="2026-12-18T12:10:00")
        rows=m.enrich(**dict(params,**kw))
        return m.summarize(rows,self.cfg)

    def test_excluded_first_caller_is_not_timed_or_reassigned_to_the_current_owner(self):
        rows=m.enrich([lead(1,owner="11",semantic="S"),lead(2,owner="11")],7,
            {"1":self.events,"2":self.events[:3]},
            {"1":[src.attempt(call(RESPONSIBLE_ID="90")),src.attempt(call(2,START_TIME="2026-11-01T11:40:00+05:00"))],
             "2":[src.attempt(call(3,START_TIME="2026-11-01T11:05:00+05:00"))]},
            [],{"11":"Менеджер","90":"Директор"},"2026-12-18T12:10:00",
            {"1":[dict(owner="90",at="2026-11-01T11:04:00")]})
        before=m.summarize(rows,self.cfg)
        self.assertEqual(before["exact_managers"][0]["seconds"],360)
        cfg=dict(self.cfg,marketing={"funnel_excluded_ids":[90]})
        for scope in (None,{"11"},{"11","90"}):
            result=m.summarize(rows,cfg,permitted=scope)
            self.assertEqual(result["managers"],[dict(id="11",name="Менеджер",count=1,seconds=300)])
            self.assertEqual(result["exact_managers"],[])
            self.assertEqual(result["assignments"],0)
            self.assertEqual((result["steps"]["total"],result["steps"]["taken"],result["no_touch"]),(2,2,0))
            one=next(row for row in result["rows"] if row["id"]=="1")
            self.assertTrue(one["first"])
            self.assertNotIn("owner",one["first"])
            self.assertNotIn("url",one["first"])
            self.assertIsNone(one["seconds"])
            self.assertIsNone(one["exact_seconds"])
            self.assertNotIn("Директор",str(result))
        self.assertEqual(m.summarize(rows,self.cfg),before)

    def test_excluded_owner_and_deal_are_out_before_filters_periods_and_conversions(self):
        rows=m.enrich([lead(1,owner="90",semantic="S",tags=["Только директор"]),lead(2,owner="11")],7,
            {"1":self.events},{"1":[],"2":[]},[deal(3,owner="90",won=True)],
            {"11":"Менеджер","90":"Директор"},"2026-12-18T12:10:00")
        cfg=dict(self.cfg,marketing={"funnel_excluded_ids":["90"]})
        before=m.summarize(rows,self.cfg)
        result=m.summarize(rows,cfg)
        self.assertEqual((result["steps"]["total"],result["no_touch"]),(1,0))
        self.assertEqual((result["steps"]["created"],result["steps"]["won"]),(0,0))
        self.assertEqual((result["created_pct"],result["won_pct"]),(0,0))
        self.assertEqual(result["filters"]["managers"],[dict(id="11",name="Менеджер",count=1)])
        self.assertEqual(result["filters"]["tags"],["EPC"])
        self.assertNotIn("Директор",str(result))
        self.assertFalse(m.summarize(rows,cfg,managers=["90"])["rows"])
        self.assertEqual(m.summarize(rows,cfg,managers=["90","11"])["steps"]["total"],1)
        self.assertFalse(m.summarize(rows,cfg,permitted={"90"})["rows"])
        self.assertEqual(m.summarize(rows,self.cfg),before)

    def test_inbound_kpi_exclusions_do_not_change_funnel_by_default(self):
        self.cfg["marketing"]={"inbound_excluded_ids":[11]}
        self.assertEqual(self.calculate()["managers"][0]["seconds"],600)

    def test_qualified_cohort_dedup_skips_and_conversions(self):
        data=self.calculate()
        self.assertEqual(data["steps"],dict(total=2,taken=1,meeting=1,request=0,created=2,won=1))
        self.assertEqual((data["created_leads"],data["won_leads"]),(1,1))
        self.assertEqual(data["created_pct"],50)
        self.assertEqual(data["won_pct"],50)
        self.assertEqual(data["no_touch"],0)
        self.assertEqual(data["managers"][0]["seconds"],600)
        self.assertEqual(next(r for r in data["rows"] if r["id"]=="1")["first"]["kind"],"Попытка звонка")
        self.assertNotIn("secret-value",str(data))
        self.assertNotIn("do not retain",str(data))

    def test_a_real_attempt_and_departure_from_distribution_are_both_required(self):
        leads=[lead(1),lead(2),lead(3),lead(4,author="7",owner="7"),lead(5,semantic="F")]
        transitions=[move(2,"D","11:00:00"),move(3,"M","11:30:00")]
        events={str(i):transitions for i in [1,2,4,5]}
        missed=src.attempt(call())
        author_call=src.attempt(call(RESPONSIBLE_ID="7"))
        rows=m.enrich(leads,7,events,{"1":[missed],"2":[author_call],"3":[missed],"4":[missed],"5":[]},
                      [],{"7":"Автор","11":"Менеджер"},"2026-12-18T12:10:00")
        data=m.summarize(rows,{"marketing":{"author_id":7}})
        self.assertEqual((data["steps"]["total"],data["steps"]["taken"]),(4,1))
        self.assertEqual([x["id"] for x in data["rows"] if x["taken"]],["1"])
        self.assertEqual(data["no_touch"],1)
        self.assertNotIn("7",[r["id"] for r in data["filters"]["managers"]])
        self.assertTrue(all(not r['taken'] or (r['first'] and not r['no_touch']) for r in data["rows"]))
        self.assertEqual(m.summarize(rows,{"marketing":{"author_id":7}},managers=["7"])["steps"]["total"],0)

    def test_cached_no_contact_is_not_counted_even_before_next_refresh(self):
        rows=self.calculate(touches={"1":[],"2":[]})["rows"]
        closed=next(r for r in rows if r["id"]=="1")
        closed["taken"]="2026-11-01T11:00:00"
        data=m.summarize(rows,self.cfg)
        self.assertEqual(data["steps"]["taken"],0)
        self.assertFalse(any(r["taken"] for r in data["rows"]))
        self.assertTrue(closed["taken"])

    def test_direct_close_without_an_attempt_is_not_taken(self):
        d=self.calculate(stages={"1":[move(1,"D","10:30:00"),move(2,"S","12:00:00","S")],
                                 "2":[move(3,"N","10:40:00"),move(4,"TK","11:50:00")]},
                         deals=[],touches={"1":[],"2":[]})
        self.assertEqual(d["steps"]["taken"],0)
        self.assertEqual(d["steps"]["request"],1)
        self.assertEqual(d["steps"]["won"],0)
        self.assertEqual(d["no_touch"],1)

    def test_contacts_before_distribution_after_closure_and_missing_data(self):
        early=src.attempt(call(START_TIME="2026-11-01T10:15:00+05:00"))
        late=src.attempt(call(START_TIME="2026-11-01T13:15:00+05:00"))
        self.assertEqual(self.calculate(touches={"1":[early,late],"2":[]})["no_touch"],0)
        self.assertEqual(self.calculate(touches={"1":[late],"2":[]})["no_touch"],1)
        d=self.calculate(touches={"1":None,"2":[]})
        self.assertEqual(d["no_touch"],0)
        self.assertEqual(d["unknown_touch"],1)
        self.assertEqual(d["managers"],[])

    def test_first_attempt_by_previous_owner(self):
        d=self.calculate(touches={"1":[src.attempt(call()),src.attempt(call(2,
                 RESPONSIBLE_ID="12", START_TIME="2026-11-01T11:02:00+05:00"))],"2":[]})
        self.assertEqual(d["managers"][0]["name"],"Другой")
        self.assertEqual(d["managers"][0]["seconds"],120)
        self.assertEqual(d["no_touch"],0)

    def test_completed_attempts_only(self):
        self.assertIsNotNone(src.attempt(call()))
        self.assertIsNone(src.attempt(call(DIRECTION="1")))
        self.assertIsNone(src.attempt(call(COMPLETED="N")))
        self.assertIsNotNone(src.attempt(call(TYPE_ID="4",PROVIDER_ID="CRM_EMAIL")))
        self.assertIsNone(src.attempt(call(TYPE_ID="4",PROVIDER_ID="CRM_EMAIL",DIRECTION="1")))
        self.assertIsNone(src.attempt(call(TYPE_ID="6",PROVIDER_ID="CRM_TODO",SUBJECT="Назначить встречу")))

    def test_missing_information_not_fictional_zero(self):
        d=self.calculate(leads=[])
        self.assertIsNone(d["won_pct"])
        self.assertIsNone(d["created_pct"])
        self.assertEqual(d["managers"],[])

    def test_company_candidates_are_decided_at_each_deal_creation(self):
        leads=[lead(1,semantic="F"),lead(2,company="101",created="2026-11-12T10:00:00"),
               lead(3,company="101",tags=[]),lead(4,company="101",author="8")]
        result=self.calculate(leads=leads,deals=[
            deal(1,lead=None,created="2026-11-01T10:00:00"),
            deal(2,lead=None,won=True),deal(2,lead=None,won=True),
            deal(3,lead=None,created="2026-11-12T10:00:01"),deal(4,lead="9"),
            deal(5,lead="2",created="2026-11-12T10:00:01")])
        self.assertEqual((result["steps"]["created"],result["steps"]["won"],result["unmatched"]),(2,1,1))
        self.assertEqual((result["created_leads"],result["won_leads"]),(2,1))
        self.assertEqual({(r["id"],d["id"]) for r in result["rows"] for d in r["deals"]},{("1","2"),("2","5")})
        self.assertEqual([(r["id"],[d["id"] for d in r["check"]]) for r in result["rows"]],
                         [("2",["3"]),("1",["3"])])

    def test_direct_and_company_deals_count_once_per_deal_and_once_per_lead(self):
        result=self.calculate(deals=[deal(1),deal(1,lead=None),deal(2,lead=None,won=True),deal(2,lead=None,won=True),
                   deal(3,lead=None,won=True),deal(4,lead="2"),deal(5,lead="9")])
        self.assertEqual((result["steps"]["created"],result["steps"]["won"],result["unmatched"]),(4,2,0))
        self.assertEqual((result["created_leads"],result["won_leads"]),(2,1))
        self.assertEqual((result["created_pct"],result["won_pct"]),(100,50))
        pairs={(r["id"],d["id"]):d.get("via_company",False) for r in result["rows"] for d in r["deals"]}
        self.assertEqual(pairs,{("1","1"):False,("1","2"):True,("1","3"):True,("2","4"):False})

    def test_any_stage_can_supply_the_single_earlier_marketing_lead(self):
        for semantic in ("P","F","S"):
            result=self.calculate(leads=[lead(1,semantic=semantic),lead(2,company=None)],
                deals=[deal(1,lead=None,won=True),deal(2,lead=None,company=None),
                       deal(3,lead=None,created="2026-10-10T00:00:00"),deal(4,lead=None,company="105")])
            self.assertEqual((result["steps"]["created"],result["won_leads"],result["unmatched"]),(1,1,0))
            self.assertEqual([d["id"] for r in result["rows"] for d in r["deals"]],["1"])

    def test_direct_link_elsewhere_blocks_company_fallback_in_duplicate_input(self):
        for ids in ((None,"9"),("9",None)):
            result=self.calculate(deals=[deal(1,lead=lid) for lid in ids])
            self.assertEqual((result["steps"]["created"],result["unmatched"]),(0,0))

    def test_exact_and_approximate_timers_are_never_combined(self):
        self.assertEqual(self.calculate()["exact_managers"],[])
        entries={"1":[dict(owner="11",at="2026-11-01T11:04:00",precision="second")]}
        d=self.calculate(assignments=entries)
        self.assertEqual(d["exact_managers"][0]["seconds"],360)
        self.assertEqual(d["managers"][0]["seconds"],600)
        entries["1"].append(dict(owner="12",at="2026-11-01T11:05:00"))
        self.assertEqual(self.calculate(assignments=entries)["exact_managers"],[])

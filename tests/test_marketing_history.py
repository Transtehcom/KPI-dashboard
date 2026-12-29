"""An all-time marketing funnel must not invent historical KPI assessments."""
import json
import unittest

from app import common, marketing as m, marketing_source as source


def lead(i, created="2026-06-11T09:00:00", owner="12", tags=None, **extra):
    item=dict(id=str(i),author="7",owner=owner,company="88",status="В работе",
              stage_id="WORK",semantic="P",tags=["EPC"] if tags is None else tags,
              created=created,title="Лид "+str(i))
    item.update(extra)
    return item


class History(unittest.TestCase):
    def setUp(self):
        self.db=common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.who=dict(login="mark",position="marketing",name="Автор",department="Маркетинг",b24_user_id=7)
        self.team=[self.who,dict(login="person",b24_user_id=12,name="Менеджер",department="ОП"),
                   dict(login="other",b24_user_id=13,name="Коллега",department="ОС")]
        self.cfg={"employees":self.team,"marketing":{"author_id":7,"enabled":True}}
        self.stamp="2026-12-20T14:00:00"
        self.trial=dict(month="2026-12",items={})

    def rows(self, *leads):
        return m.enrich(leads,7,{}, {r["id"]:[] for r in leads}, [], {"12":"Менеджер","13":"Коллега"}, self.stamp)

    def store(self, old, recent, stamp=None):
        m.save(self.db,self.who,{"2026-12":(recent,self.trial)},stamp or self.stamp,
               archive={"before":"2026-11","rows":old})

    def test_closing_milestone_and_amounts_survive_stage_changes_and_deduplicate(self):
        old=self.rows(lead(10))
        recent=self.rows(lead(11,"2026-12-01T10:00:00",owner="13",company="99"))
        def deal(i,lead="10",owner="12",won=False,company="88"):
            return dict(id=str(i),lead=lead,company=company,created="2026-12-02T10:00:00",owner=owner,won=won)
        old[0]["deals"]=[deal(1),deal(1),deal(2,won=True),deal(3),deal(4,owner="13")]
        recent[0]["check"]=[deal(5,lead=None,owner="13",company="99")]
        self.store(old,recent)
        with self.db:
            for i,amount,stage in [(1,100.10,"Ожидает оплаты"),(2,20.2,"Сделка успешна"),
                                   (3,15.25,"Подготовка"),(4,33,"Закрывающие документы"),(5,12,"Ожидает оплаты")]:
                self.db.execute("""INSERT INTO fact_records(id,entity,amount,stage,stage_since)
                                   VALUES(?, 'deal', ?, ?, '2026-12-11T12:00:00')""",("deal"+str(i),amount,stage))
            for idx,(rid,day) in enumerate([("deal1",10),("deal1",15),("deal2",13),("deal3",21),("deal5",14)]):
                self.db.execute("""INSERT INTO stage_moves(id,rid,entity,stage_id,stage,ts)
                                   VALUES(?,?,'deal','C6:FINAL_INVOICE','Закрывающие документы',?)""",
                                ("move"+str(idx),rid,f"2026-12-{day}T08:00:00"))
        full=m.report(self.db,self.cfg)
        self.assertEqual((full["steps"]["created"],full["steps"]["won"],full["won_leads"]),(5,4,2))
        self.assertEqual(full["created_amounts"],{"RUB":"180.55"})
        self.assertEqual(full["won_amounts"],{"RUB":"165.30"})
        by_id={d["id"]:d for r in full["rows"] for d in r["deals"]}
        self.assertEqual(by_id["1"]["closing_at"],"2026-12-10T08:00:00")
        self.assertEqual(by_id["1"]["stage"],"Ожидает оплаты")
        self.assertFalse(by_id["3"]["won"])
        self.assertTrue(by_id["5"]["via_company"])
        self.assertEqual(m.report(self.db,self.cfg,start="2026-12-01")["won_amounts"],{"RUB":"12.00"})
        scoped=m.report(self.db,self.cfg,people=self.team[:2])
        self.assertEqual((scoped["created_amounts"],scoped["won_amounts"]),({"RUB":"135.55"},{"RUB":"120.30"}))
        self.assertEqual((scoped["won_leads"],scoped["steps"]["won"]),(1,2))

    def test_unconfirmed_deal_is_never_in_amount_or_success_even_at_closing_stage(self):
        rows=self.rows(lead(10),lead(11))
        for r in rows:
            r["check"]=[dict(id="99",lead=None,company="88",created="2026-12-02T10:00:00",owner="12",won=False)]
        self.store(rows,[])
        self.db.execute("""INSERT INTO fact_records(id,entity,amount,stage_id,stage_since)
                           VALUES('deal99','deal',900,'C6:FINAL_INVOICE','2026-12-04T10:00:00')""")
        data=m.report(self.db,self.cfg)
        self.assertEqual((data["steps"]["created"],data["steps"]["won"],data["unmatched"]),(0,0,1))
        self.assertEqual((data["created_amounts"],data["won_amounts"]),({},{}))

    def test_known_zero_unknown_value_and_different_currencies(self):
        old=self.rows(lead(10))
        old[0]["deals"]=[dict(id=str(i),lead="10",company="88",created="2026-12-02T10:00:00",
                              owner="12",won=True,amount=price,currency=currency)
                        for i,(price,currency) in enumerate([("0","RUB"),("2.30","USD"),(None,"RUB")],1)]
        self.store(old,[])
        report=m.report(self.db,self.cfg)
        self.assertEqual(report["created_amounts"],{"RUB":"0.00","USD":"2.30"})
        self.assertEqual(report["created_missing_amount"],1)

    def test_ambiguity_survives_filters_access_and_old_single_company_origin(self):
        old=self.rows(lead(10,semantic="S",owner="13",title="Скрытый лид"))
        recent=self.rows(lead(11,"2026-12-01T15:00:00",tags=["Другой"]))
        old[0]["company_confirmed"]=True
        for row in old+recent:
            row["check"]=[dict(id="85",company="88",lead=None,created="2026-12-02T10:00:00",owner="12",won=True)]
        self.store(old,recent)
        report=m.report(self.db,self.cfg)
        self.assertEqual((report["steps"]["created"],report["won_leads"],report["unmatched"]),(0,0,1))
        self.assertEqual({r["id"] for r in report["rows"] if r["check"]},{"10","11"})
        for filters in (dict(start="2026-12-01"),dict(tag="Другой"),dict(people=self.team[:2]),
                        dict(managers=["12"]),dict(department="ОП")):
            report=m.report(self.db,self.cfg,**filters)
            self.assertEqual((report["steps"]["created"],report["won_leads"],report["unmatched"]),(0,0,1))
            self.assertEqual([r["id"] for r in report["rows"]],["11"])
            self.assertNotIn("Скрытый лид",json.dumps(report,ensure_ascii=False))
        self.assertEqual(m.report(self.db,self.cfg,people=self.team[2:])["unmatched"],0)
        self.cfg["marketing"]["funnel_excluded_ids"]=[13]
        self.assertEqual(m.report(self.db,self.cfg)["created_leads"],1)
        self.cfg["marketing"]["funnel_excluded_ids"]=[]
        # A newer direct link overrides a cached company match even when the archive refresh fails.
        recent[0]["deals"]=[dict(id="85",company="88",lead="11",created="2026-12-02T10:00:00",owner="13",won=False)]
        recent[0]["check"]=[]
        m.save(self.db,self.who,{"2026-12":(recent,self.trial)},"2026-12-21T11:00:00")
        report=m.report(self.db,self.cfg)
        self.assertEqual((report["created_leads"],report["won_leads"],report["unmatched"]),(1,0,0))
        self.assertEqual([r["id"] for r in report["rows"] if r["deals"]],["11"])
        self.assertEqual(m.report(self.db,self.cfg,end="2026-11-30")["unmatched"],0)

    def test_all_company_leads_count_even_if_only_one_snapshot_has_the_deal(self):
        old=self.rows(lead(10,semantic="F"))
        recent=self.rows(lead(11,"2026-12-01T15:00:00"))
        recent[0]["check"]=[dict(id="85",company="88",lead=None,created="2026-12-02T10:00:00",owner="12",won=True)]
        self.store(old,recent)
        report=m.report(self.db,self.cfg)
        self.assertEqual((report["created_leads"],report["unmatched"]),(0,1))
        self.assertEqual({r["id"] for r in report["rows"] if r["check"]},{"10","11"})

    def test_newer_direct_assignment_wins_over_stale_direct_deal_in_archive(self):
        old=self.rows(lead(10))
        recent=self.rows(lead(11,"2026-12-01T15:00:00"))
        for r in old+recent:
            r["deals"]=[dict(id="85",company="88",lead=r["id"],created="2026-12-02T10:00:00",
                             owner="12",won=r["id"]=="10")]
        self.store(old,recent)
        report=m.report(self.db,self.cfg)
        self.assertEqual((report["created_leads"],report["won_leads"],report["steps"]["created"]),(1,0,1))
        self.assertEqual([r["id"] for r in report["rows"] if r["deals"]],["11"])

    def test_all_time_includes_earlier_leads_without_guessing_an_employee_kpi(self):
        old=self.rows(lead(10),lead(11,"2025-02-01T22:00:00"),lead(12,owner="13",tags=["Чужой"]))
        recent=self.rows(lead(14,"2026-12-11T15:00:00"))
        self.store(old,recent)
        full=m.report(self.db,self.cfg)
        self.assertEqual(full["steps"]["total"],4)
        self.assertEqual([r["id"] for r in full["rows"]],["14","12","10","11"])
        self.assertIn('2025-02',full['selected'])
        self.assertTrue(full['history_complete'])
        self.assertIsNone(m.read_snapshot(self.db,self.cfg,'mark','2025-02'))
        self.assertEqual([r["month"] for r in m.trend(self.db,self.cfg,'mark')],["2026-12"])
        early=m.report(self.db,self.cfg,start="2025-01-01",end="2025-12-31")
        self.assertEqual([r["id"] for r in early["rows"]],["11"])
        june=m.report(self.db,self.cfg,start="2026-06-11",end="2026-06-11",department="ОП")
        self.assertEqual([r['id'] for r in june['rows']],['10'])
        own=m.report(self.db,self.cfg,people=[self.team[1]])
        self.assertEqual(own["steps"]["total"],3)
        self.assertNotIn("Чужой",json.dumps(own,ensure_ascii=False))
        self.assertEqual(m.report(self.db,self.cfg,managers=["13"],tag=["Чужой"])["steps"]["total"],1)

    def test_excluded_owner_does_not_set_start_date_or_survive_archive_reload(self):
        older=self.rows(lead(20,"2024-01-03T08:00:00",owner="13"),
                        lead(21,"2025-02-04T08:00:00",owner="12"))
        self.store(older,[])
        self.cfg["marketing"]["funnel_excluded_ids"]=[13]
        result=m.report(self.db,self.cfg)
        self.assertEqual((result["start"],result["steps"]["total"]),("2025-02-04",1))
        self.assertNotIn("2024-01",result["months"])
        self.assertFalse(m.report(self.db,self.cfg,managers=["13"])["rows"])
        self.assertFalse(m.report(self.db,self.cfg,department="ОС")["rows"])
        self.cfg["marketing"]["funnel_excluded_ids"]=[]
        self.assertEqual(m.report(self.db,self.cfg)["steps"]["total"],2)

    def test_author_isolation_newer_refresh_wins_and_deleted_leads_disappear(self):
        self.store(self.rows(lead(9)),[])
        self.store(self.rows(lead(10)),[],"2026-12-21T14:10:00")
        self.store(self.rows(lead(12)),[],"2026-12-19T13:00:00")
        self.assertEqual([r["id"] for r in m.report(self.db,self.cfg)["rows"]],["10"])
        self.cfg["marketing"]["author_id"]=8
        self.who["b24_user_id"]=8
        self.assertFalse(m.report(self.db,self.cfg)["available"])

    def test_legacy_or_failed_history_is_not_silently_reported_as_complete(self):
        now=self.rows(lead(1,"2026-12-08T00:00:00"))
        m.save(self.db,self.who,{"2026-12":(now,self.trial)},self.stamp)
        self.assertFalse(m.report(self.db,self.cfg)["history_complete"])
        self.store(self.rows(lead(2)),now)
        m.save(self.db,self.who,{"2026-12":(now,self.trial)},"2026-12-22T00:00:00")
        stale=m.report(self.db,self.cfg)
        self.assertEqual(stale["steps"]["total"],2)
        self.assertFalse(stale["history_complete"])
        self.assertEqual(stale["history_updated"],self.stamp)

    def test_month_leaving_the_payroll_window_is_represented_once_in_the_funnel(self):
        old=self.rows(lead(1,"2026-10-12T10:00:00"))
        m.save(self.db,self.who,{"2026-10":(old,dict(month="2026-10",items={}))},"2026-11-07T10:00:00")
        refreshed=self.rows(lead(1,"2026-10-12T10:00:00",owner="13"))
        self.store(refreshed,[])
        report=m.report(self.db,self.cfg)
        self.assertEqual([(r["id"],r["owner"]) for r in report["rows"]],[("1","13")])
        self.assertEqual([(r["id"],r["count"]) for r in report["filters"]["managers"]],[("13",1)])
        self.assertIsNotNone(m.read_snapshot(self.db,self.cfg,'mark','2026-10'))

class ArchiveReader:
    def call(self, method):
        if method=="crm.lead.fields":
            return {"result":{"T":{"formLabel":"Теги"}}}
        raise AssertionError(method)

    def lead_statuses(self):
        return {"NEW":{"name":"Не обработан","semantics":"P"},
                "DIST":{"name":"Распределённые","semantics":"P"},
                "CONVERTED":{"name":"Качественный лид","semantics":"S"},
                "FAIL":{"name":"Не целевой","semantics":"F"}}

    def listing(self, method, params):
        if method=="crm.lead.list":
            data=[dict(ID="41",CREATED_BY_ID="7",ASSIGNED_BY_ID="12",STATUS_ID="CONVERTED",
                  DATE_CREATE="2024-02-02T09:00:00+05:00",MOVED_TIME="2024-02-11T09:00:00+05:00",
                  TITLE="Ранний лид",COMPANY_ID="88",T=["Новое направление"]),
                  dict(ID="42",CREATED_BY_ID="7",ASSIGNED_BY_ID="12",STATUS_ID="NEW",
                  DATE_CREATE="2025-01-02T09:00:00+05:00",TITLE="Без тега",COMPANY_ID="89",T=[])]
        elif method=="crm.deal.list":
            data=[dict(ID="85",LEAD_ID="41",COMPANY_ID="88",ASSIGNED_BY_ID="12",OPPORTUNITY="0.2500",CURRENCY_ID="RUB",
                       DATE_CREATE="2024-02-11T09:00:00+05:00",STAGE_SEMANTIC_ID="S")]
        else:
            raise AssertionError(method)
        for k,r in params["filter"].items():
            if k.startswith('<'):
                data=[x for x in data if x[k[1:]]<r]
            elif k.startswith('>='):
                data=[x for x in data if x[k[2:]]>=r]
            elif k.startswith('='):
                data=[x for x in data if x[k[1:]]==str(r)]
            else:
                data=[x for x in data if x[k] in r]
        return [{k:v for k,v in x.items() if k in params["select"]} for x in data]

    def grouped(self, method, params):
        if method=="crm.stagehistory.list":
            return {k:[dict(OWNER_ID=k,ID="81",STATUS_ID="DIST",CREATED_TIME="2024-02-02T06:02:00+02:00"),
                       dict(OWNER_ID=k,ID="82",STATUS_ID="CONVERTED",CREATED_TIME="2024-02-11T09:00:00+05:00")]
                    for k in params}
        if method=="crm.activity.list":
            return {k:[dict(ID="99",COMPLETED="Y",TYPE_ID="2",DIRECTION="2",
                            START_TIME="2024-02-02T09:04:00+05:00",RESPONSIBLE_ID="12")] for k in params}
        raise AssertionError("Older funnel needs neither comment text nor contact lists")


class Acquisition(unittest.TestCase):
    setUp=History.setUp
    def test_direct_deal_cannot_be_overwritten_by_empty_company_query_result(self):
        class Reader:
            def listing(self,method,query):
                direct="LEAD_ID" in query["filter"]
                return [dict(ID="85",LEAD_ID="41" if direct else None,COMPANY_ID="88",
                             DATE_CREATE="2026-12-02T10:00:00+05:00",STAGE_SEMANTIC_ID="P")]
        self.assertEqual(source.deal_links(Reader(),[lead(41)])[0]["lead"],"41")

    def test_long_history_reads_before_the_kpi_window_and_handles_company_without_contact(self):
        result=m.collect_archive(self.db,self.cfg,self.who,self.team,ArchiveReader(),
                                 "2026-11-01T00:00:00+05:00",self.stamp)
        self.assertEqual(result["before"],"2026-11")
        self.assertEqual(len(result["rows"]),1)
        row=result["rows"][0]
        self.assertEqual((row["id"],row["company"],row["title"]),("41","88","Ранний лид"))
        self.assertEqual(row["taken"],"2024-02-11T09:00:00")
        self.assertEqual(row["seconds"],120)
        self.assertEqual(row["first"]["kind"],"Попытка звонка")
        self.assertEqual([d["id"] for d in row["deals"] if d["won"]],["85"])
        self.assertEqual((row["deals"][0]["amount"],row["deals"][0]["currency"]),("0.2500","RUB"))

    def test_incomplete_activities_do_not_replace_history_with_false_negatives(self):
        class Incomplete(ArchiveReader):
            def grouped(self,method,params):
                if method=="crm.activity.list":
                    return {k:None for k in params}
                return super().grouped(method,params)
        with self.assertRaises(ValueError):
            m.collect_archive(self.db,self.cfg,self.who,self.team,Incomplete(),
                              "2026-11-01T00:00:00+05:00",self.stamp)

    def test_stage_batch_preserves_per_lead_boundary_and_paginates(self):
        from unittest.mock import patch
        from app.bitrix24 import Bitrix24
        api=source.Reader({'webhook':'https://example.test/no-secret'})
        def reply(_client,method,params):
            if method=="batch":
                return {"result":{"result":{"q0":{"items":[{"OWNER_ID":"41","ID":"1"}]}},
                                  "result_next":{"q0":1}}}
            if method=="crm.stagehistory.list":
                key=params['filter']['OWNER_ID']
                part={"items":[{"OWNER_ID":key,"ID":str(params["start"]+1)}]}
                return dict(result=part,next=1) if not params['start'] else dict(result=part)
            raise AssertionError(method)
        with patch.object(Bitrix24,"call",reply):
            items=api.grouped("crm.stagehistory.list",{"41":{"entityTypeId":1,"filter[OWNER_ID]":"41"}})
        self.assertEqual(items["41"],[{"OWNER_ID":"41","ID":"1"},{"OWNER_ID":"41","ID":"2"}])

class RefreshTests(unittest.TestCase):
    setUp=History.setUp

    def test_failed_history_does_not_hold_back_recent_kpi_or_erase_existing_cache(self):
        from unittest.mock import patch
        with self.db:
            self.db.execute("""INSERT INTO employees(login,name,position,b24_user_id,department)
                               VALUES ('mark','Автор','marketing',7,'Маркетинг')""")
        self.cfg["marketing"]["full_history"]=True
        self.cfg["bitrix24"]={}
        class CompanyReader(ArchiveReader):
            def listing(self,method,params):
                if method=="crm.deal.list" and "COMPANY_ID" in params["filter"]:
                    return [dict(ID="86",LEAD_ID=None,COMPANY_ID="88",ASSIGNED_BY_ID="12",
                                 DATE_CREATE="2024-02-11T09:00:00+05:00",STAGE_SEMANTIC_ID="P")]
                return super().listing(method,params)
        reader=CompanyReader()
        def evidence(cfg,who,first,until,ids,parents,departments):
            return dict(leads=dict(leads=[],stamp=until,uid=7),added=dict(connected={},linkdata={}),
                        tasks=dict(rows=[],parents=[]),current=dict(stamp=until,pending=[]),
                        companies=dict(rows={},summary=dict(total=0)))
        real=m.dt.datetime
        class Now(real):
            day_of_refresh=20
            @classmethod
            def now(cls, tz=None):
                return cls(2026,12,cls.day_of_refresh,14,0,0,tzinfo=tz)
        with patch.object(source,'get_evidence',evidence),patch.object(source,'Reader',return_value=reader),patch.object(m.dt,"datetime",Now):
            m.refresh(self.db,self.cfg)
            self.assertEqual(m.report(self.db,self.cfg)["steps"]["total"],1)
            self.assertTrue(m.report(self.db,self.cfg)["history_complete"])
            self.assertEqual(m.report(self.db,self.cfg)["steps"]["created"],2)
            self.assertEqual(m.report(self.db,self.cfg)["created_leads"],1)
            Now.day_of_refresh=21
            with patch.object(reader,"listing",side_effect=RuntimeError("test")):
                m.refresh(self.db,self.cfg)
            data=m.report(self.db,self.cfg)
            self.assertEqual(data["steps"]["total"],1)
            self.assertEqual(data["stamp"],"2026-12-21T14:00:00")
            self.assertFalse(data["history_complete"])
            self.assertEqual(data["steps"]["created"],2)
            self.assertEqual(m.read_snapshot(self.db,self.cfg,"mark","2026-12")["asof"],data["stamp"])

    def test_historical_leads_cannot_use_unconfirmed_authorship(self):
        class WrongOwner(ArchiveReader):
            def listing(self,method,params):
                return [dict(ID="41",CREATED_BY_ID="8",T=["EPC"])]
        with self.assertRaises(ValueError):
            source.lead_rows(WrongOwner(),7,None,"2026-11-01T00:00:00+05:00")
    def test_incomplete_or_cross_linked_stage_batch_is_rejected(self):
        class BadStage(ArchiveReader):
            def grouped(self,method,params):
                return {"41":[dict(OWNER_ID=55,ID=1,STATUS_ID="NEW",CREATED_TIME="2026-11-01T13:00:00+05:00")]}
        with self.assertRaises(ValueError):
            source.lead_movements(BadStage(),[{"id":"41"}])

class ProcessedLeads(unittest.TestCase):
    def setUp(self):
        self.cfg={"marketing":{"inbound_excluded_ids":[17]}}
        self.rows=[
            dict(id="1",owner_id="7",actor="7",at="2026-12-01T00:00:00",result="S",department="Маркетинг"),
            dict(id="2",owner_id="14",actor="7",at="2026-12-09T12:00:00",result="F",department="ОС"),
            dict(id="3",owner_id="11",actor="7",at="2026-12-09T12:00:00",result="F",department="ОП"),
            dict(id="4",owner_id="17",actor="7",at="2026-12-09T12:00:00",result="S",department="Администрация"),
            dict(id="5",owner_id="7",actor="8",at="2026-12-12T12:00:00",result="S",department="Маркетинг"),
            dict(id="6",owner_id="7",actor="7",at="2026-11-30T23:59:59",result="F",department="Маркетинг"),
            dict(id="7",owner_id="9",actor="7",at="2026-12-10T12:00:00",result="S",department=None),
            dict(id="8",owner_id="7",actor="7",at="2026-12-10T12:00:00",result="P",department="Маркетинг")]
    def test_only_confirmed_mover_in_the_closing_month_outside_sales(self):
        from app import marketing_kpi
        result=marketing_kpi.processed_leads(self.rows,7,"2026-12",self.cfg)
        self.assertEqual([x["id"] for x in result["converted"]],["1"])
        self.assertEqual([x["id"] for x in result["rejected"]],["2"])
        self.assertEqual(result["unknown"],1)
        self.assertEqual(result["total"],2)
        self.assertNotIn("owner_id",str(result))
        self.assertNotIn("actor",str(result))
        self.assertIsNone(marketing_kpi.processed_leads(None,7,"2026-12",self.cfg))

    def test_move_time_is_converted_to_ekaterinburg_and_unrelated_actors_never_count(self):
        from app import marketing_kpi
        class Moves:
            def lead_statuses(self):
                return {"CONVERTED":{"semantics":"S"},"JUNK":{"semantics":"F"},"NEW":{"semantics":"P"}}
            def listing(self,method,query):
                data=[dict(ID="21",STATUS_ID="CONVERTED",ASSIGNED_BY_ID="7",MOVED_BY_ID="7",
                           MOVED_TIME="2026-11-30T22:30:00+03:00",MODIFY_BY_ID="13",CREATED_BY_ID="13"),
                      dict(ID="22",STATUS_ID="JUNK",ASSIGNED_BY_ID="7",MOVED_BY_ID="13",
                           MOVED_TIME="2026-12-11T12:00:00+05:00",MODIFY_BY_ID="7",CREATED_BY_ID="7")]
                return [{k:v for k,v in x.items() if k in query["select"]} for x in data]
            def list_all(self,method,params):
                return []
        rows=source.processed_rows(Moves(),7,"2026-11-01T00:00:00+05:00","2026-12-17T00:00:00+05:00",{7:"Маркетинг"})
        data=marketing_kpi.processed_leads(rows,7,"2026-12",self.cfg)
        self.assertEqual(data["total"],1)
        self.assertEqual(data["converted"][0]["at"],"2026-12-01T00:30:00")
        self.assertEqual(data["rejected"],[])

    def test_source_without_mover_is_unavailable_not_an_invented_zero(self):
        class Missing:
            def lead_statuses(self):
                return {"CONVERTED":{"semantics":"S"}}
            def listing(self,method,query):
                return [dict(ID="44",ASSIGNED_BY_ID="7",STATUS_ID="CONVERTED",
                             MOVED_TIME="2026-12-01T00:00:00+05:00",MODIFY_BY_ID="7")]
        with self.assertRaises(ValueError):
            source.processed_rows(Missing(),7,"2026-11-01T00:00:00+05:00","2026-12-21T12:00:00+05:00",{})

import sqlite3
import unittest
from unittest.mock import Mock
from app import sellbird_sources as src
from app.sellbird_directory import Directory, NotReady


class SourceTests(unittest.TestCase):
    def test_partial_or_duplicate_pages_never_replace_a_snapshot(self):
        api=Mock()
        api.call.return_value={"total":2,"result":[{"ID":"1"}]}
        with self.assertRaises(src.Incomplete):
            src.list_rows(api,"crm.contact.list",["ID"])
        with self.assertRaises(ValueError):
            src.list_rows(api,"crm.contact.update",["ID"])
        self.assertEqual(api.call.call_count,1)
        api.call.return_value={"total":2,"result":[{"ID":"1"},{"ID":"1"}]}
        with self.assertRaises(src.Incomplete):
            src.list_rows(api,"crm.contact.list",["ID"])

    def test_collect_all_types_and_no_unrelated_contact_details(self):
        fake={
          "crm.company.list":[dict(ID=1,TITLE="ООО Маяк",ASSIGNED_BY_ID=5,EMAIL=[{"VALUE":"company@mail.ru"}])],
          "crm.contact.list":[dict(ID=55,NAME="Олег",ASSIGNED_BY_ID=5,COMPANY_ID=4),
                              dict(ID=6,NAME="Чужой",ASSIGNED_BY_ID=6,COMPANY_ID=1,EMAIL=[{"VALUE":"hidden@sample.test"}])],
          "crm.lead.list":[dict(ID=77,COMPANY_TITLE="Маяк Сервис",STATUS_ID="JUNK",PHONE=[{"VALUE":"8 (921) 000-00-15"}])],
          "crm.requisite.list":[dict(ID=8,ENTITY_ID=1,RQ_INN="5900123456",RQ_KPP="590001001")]}
        catalog={
          "Catalog_Партнеры":[dict(Ref_Key="p",Description="Партнёр Тест",КонтактнаяИнформация=[{"Тип":"ВебСайт","Представление":"partner.example"}])],
          "Catalog_Контрагенты":[dict(Ref_Key="i",Description="Поставщик Тест",ИНН="1122334455")],
          "Catalog_КонтактныеЛицаПартнеров":[dict(Ref_Key="c",КонтактнаяИнформация=[{"Тип":"АдресЭлектроннойПочты","АдресЭП":"user@other.test"}])]}
        def call(method,params=None):
            if method=="crm.company.fields":return {"result":{}}
            if method=="crm.status.list":return {"result":[]}
            if method=="batch":
                return {"result":{"result":{k:[{"COMPANY_ID":1}] for k in params["cmd"]},"result_error":{}}}
            self.assertNotIn("STATUS_ID",params.get("filter",{}))
            return {"total":len(fake[method]),"result":fake[method]}
        api=Mock()
        api.call.side_effect=call
        ut=Mock()
        ut.odata_snapshot.side_effect=lambda entity,params,limit:{"value":catalog[entity],"odata.count":len(catalog[entity])}
        data=src.build(api,ut,{"5","6"},lambda:{"site:colleague.test"})
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        d=Directory(db)
        d.publish(data)
        for rec in ({"inn":["5900123456"]},{"phones":["+79210000015"]},{"name":"Маяк Сервис"},
                    {"web":["partner.example"]},{"inn":["1122334455"]},{"emails":["user@other.test"]},
                    {"emails":["hidden@sample.test"]},{"web":["colleague.test"]}):
            self.assertTrue(d.excluded(rec),rec)
        card=d.page("5","companies")["items"][0]
        self.assertEqual([x["name"] for x in card["contacts"]],["Олег"])
        self.assertNotIn("hidden",str(card))
        self.assertNotIn("Чужой",str(card))
        self.assertEqual(card["inn"],["5900123456"])

    def test_refresh_failure_stops_discovery_and_retries(self):
        from app.sellbird_directory import Snapshot
        clock=[100]
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        d=Directory(db,clock=lambda:clock[0])
        loader=Mock(side_effect=[Snapshot({"5"}),OSError("private"),Snapshot({"5"})])
        sync=src.Hourly(d,loader,clock=lambda:clock[0])
        self.assertTrue(sync.tick())
        clock[0]+=3599
        self.assertFalse(sync.tick())
        self.assertEqual(loader.call_count,1)
        clock[0]+=1
        self.assertFalse(sync.tick())
        self.assertTrue(d.page("5","contacts")["failed"])
        with self.assertRaises(NotReady):d.accept("5",[{"name":"Новая"}])
        clock[0]+=300
        self.assertTrue(sync.tick())
        self.assertTrue(d.page("5","contacts")["ready"])
        self.assertEqual(loader.call_count,3)

    def test_hourly_means_between_starts_not_end_plus_one_hour(self):
        from app.sellbird_directory import Snapshot
        clock=[700]
        def read():
            clock[0]+=35
            return Snapshot({"11"})
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        d=Directory(db,clock=lambda:clock[0])
        service=src.Hourly(d,read,clock=lambda:clock[0])
        self.assertTrue(service.tick())
        self.assertEqual(service.next_at,4300)
        clock[0]=4300
        self.assertTrue(service.tick())
        self.assertEqual(service.next_at,7900)

from datetime import date
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

from app import zup, zup_hr as source

MONTHS = ["2026-11","2026-12"]
TODAY = date(2026,12,21)
ORG, PERSON, FIRST, SECOND, CODE, EXTRA = [f"00000000-0000-0000-0000-{x:012d}" for x in range(1,7)]


class FakeReader:
    def __init__(self):
        self.data = {name:[] for name in source.PROJECTIONS}
        self.data[source.HIRE] = [{"Ref_Key":FIRST, "Posted":True, "DeletionMark":False, "Организация_Key":ORG,
            "Сотрудник_Key":PERSON, "ДатаПриема":"2026-11-18T00:00:00", "ДлительностьИспытательногоСрока":3.0}]
        self.data[source.LEAVE] = [{"Ref_Key":SECOND,"Posted":True,"DeletionMark":False,"Организация_Key":ORG,
            "Сотрудник_Key":PERSON, "ДатаУвольнения":"2026-12-03T00:00:00", "СтатьяТКРФ":CODE,
            "СтатьяТКРФ_Type":"StandardODATA.Catalog_ОснованияУвольнения"}]
        self.data[source.GROUNDS] = [{"Ref_Key":CODE, "ТекстОснования":"по инициативе работника"}]
        self.data[source.HISTORY] = [
            {"Сотрудник_Key":PERSON, "Организация_Key":ORG, "ВидСобытия":"Прием","Active":True,
             "Period":"2026-11-18T00:00:00"},
            {"Сотрудник_Key":PERSON, "Организация_Key":ORG, "ВидСобытия":"Увольнение","Active":True,
             "Period":"2026-12-04T00:00:00"}]

    def rows(self, entity, where):
        return [r.copy() for r in self.data[entity]]


class Reconcile(unittest.TestCase):
    def setUp(self):
        self.reader=FakeReader()

    def read(self):
        return source.fetch(self.reader,MONTHS,TODAY)

    def test_role_is_resolved_for_both_a_single_and_group_hire_without_employee_names(self):
        self.reader.data[source.HIRE][0]["Должность_Key"]=EXTRA
        self.reader.data[source.POSITIONS]=[dict(Ref_Key=EXTRA,Description="Инженер")]
        for grouped in (False,True):
            if grouped:
                line=self.reader.data[source.HIRE].pop()
                self.reader.data[source.HIRE+"Списком"]=[{k:line[k] for k in ("Ref_Key","Организация_Key","Posted","DeletionMark")}]
                self.reader.data[source.HIRE+"Списком_Сотрудники"]=[line]
            _,hires,_=self.read()
            self.assertEqual(hires[0].position,"Инженер")
        self.assertEqual(source.PROJECTIONS[source.STAFF],"Ref_Key,Description")
        self.assertNotIn("Catalog_ФизическиеЛица",source.PROJECTIONS)

    def test_scoped_name_lookup_resolves_only_the_confirmed_hires(self):
        self.reader.data[source.STAFF]=[{"Ref_Key":PERSON,"Description":"Тестовый Сотрудник"}]
        _,hires,_=self.read()
        self.assertEqual(hires[0].name,"Тестовый Сотрудник")
        self.reader.data[source.STAFF].append({"Ref_Key":EXTRA,"Description":"Чужие данные"})
        with self.assertRaises(ValueError):
            self.read()

    def test_orders_supply_dates_and_next_day_register_is_valid(self):
        _,hires,exits=self.read()
        self.assertEqual(len(hires),1)
        self.assertEqual(exits[0].day,date(2026,12,3))
        self.assertEqual(exits[0].cause,"included")
        self.reader.data[source.HISTORY][1]["Period"]="2026-12-03T00:00:00"
        self.assertEqual(self.read()[2],exits)

    def test_mismatch_and_cancelled_orders_do_not_pass(self):
        self.reader.data[source.HISTORY][1]["Period"]="2026-12-05T00:00:00"
        with self.assertRaises(zup.ZupError):
            self.read()
        self.reader.data[source.HIRE][0]["Posted"]=False
        with self.assertRaises(ValueError):
            self.read()

    def test_posted_list_and_deleted_list(self):
        for name in (source.HIRE,source.LEAVE):
            line=self.reader.data[name].pop()
            header={s:line[s] for s in ("Ref_Key","DeletionMark","Posted","Организация_Key")}
            self.reader.data[name+"Списком"]=[header]
            self.reader.data[name+"Списком_Сотрудники"]=[line]
        _,hires,exits=self.read()
        self.assertEqual((len(hires),len(exits)),(1,1))
        self.reader.data[source.HISTORY].pop()
        self.reader.data[source.LEAVE+"Списком"][0]["DeletionMark"]=True
        self.assertEqual(self.read()[2],[])

    def test_future_or_invalid_dates_are_rejected(self):
        self.reader.data[source.HIRE][0]["ДатаПриема"]="2026-12-25"
        with self.assertRaises(ValueError):
            self.read()

    def test_grounds_other_than_standard_are_not_loaded(self):
        self.reader.data[source.LEAVE][0]["СтатьяТКРФ_Type"]="StandardODATA.Custom"
        self.assertEqual(self.read()[2][0].cause,"unknown")
        self.assertEqual(source._cause("по инициативе работодателя"),"included")
        self.assertEqual(source._cause("по соглашению сторон"),"excluded")
        self.assertEqual(source._cause("требуется проверка"),"unknown")


class Network(unittest.TestCase):
    def setUp(self):
        self.settings={"user":"test","password":"fixture-secret","base_url":"https://example.test/ZUP/"}

    def test_no_implicit_http_or_ut_credentials(self):
        with self.assertRaises(zup.ZupError):
            source.Reader({"base_url":self.settings["base_url"]})
        plain={**self.settings,"base_url":"http://example.test/ZUP/"}
        with self.assertRaises(zup.ZupError):
            source.Reader(plain)
        with self.assertRaises(zup.ZupError):
            source.Reader({**plain,"hr_trial":{"allow_http_for":"http://example.test/UT/"}})
        self.assertEqual(source.Reader({**plain,"hr_trial":{"allow_http_for":plain["base_url"]}}).host,"example.test")

    def test_http_reads_have_fixed_fields_no_redirects_no_external_next_links(self):
        with patch("app.zup_hr.http.client.HTTPSConnection") as connector:
            client=source.Reader(self.settings)
            conn=connector.return_value
            response=conn.getresponse.return_value
            response.status=200
            response.read.side_effect=[json.dumps({"value":[{"Ref_Key":FIRST}],
                                                  "odata.nextLink":"https://other.invalid/private"}).encode(),
                                       b'{"value":[]}']
            self.assertEqual(client.rows(source.HIRE,"Posted eq true"),[{"Ref_Key":FIRST}])
            self.assertEqual(conn.request.call_count,2)
            for i,call in enumerate(conn.request.call_args_list):
                method, uri=call.args
                self.assertEqual(method,"GET")
                self.assertFalse(urlsplit(uri).netloc)
                params=parse_qs(urlsplit(uri).query)
                self.assertEqual(params["$skip"],[str(i)])
                self.assertEqual(params["$select"],[source.PROJECTIONS[source.HIRE]])
            for host_call in connector.call_args_list:
                self.assertEqual(host_call.args[0],"example.test")
            with self.assertRaises(KeyError):
                client.rows("Catalog_ФизическиеЛица","true")
            conn.request.reset_mock()
            response.status=302
            with self.assertRaises(zup.ZupError):
                client.rows(source.LEAVE,"Posted eq true")
            conn.request.assert_called_once()

    def test_employee_catalog_order_is_not_a_document_line_order(self):
        with patch("app.zup_hr.http.client.HTTPSConnection") as connector:
            client=source.Reader(self.settings)
            conn=connector.return_value
            response=conn.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"value":[]}'
            for resource,order in ((source.STAFF,"Ref_Key"),
                                   (source.HIRE+"Списком_Сотрудники","Ref_Key,LineNumber")):
                client.rows(resource,"false")
                params=parse_qs(urlsplit(conn.request.call_args.args[1]).query)
                self.assertEqual(params["$orderby"],[order])

    def test_repeated_pages_fail_closed(self):
        with patch("app.zup_hr.http.client.HTTPSConnection") as connector:
            client=source.Reader(self.settings)
            response=connector.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"value":[{"id":1}],"odata.nextLink":"do-not-use"}'
            with self.assertRaises(ValueError):
                client.rows(source.HIRE,"Posted eq true")
            self.assertEqual(response.read.call_count,2)

"""Marketing checks on anonymized CRM records. No requests to the portal."""
import datetime as dt
import json
import unittest
from unittest.mock import patch

from app import common, engine, marketing, marketing_kpi, marketing_source, operations


class CompanyReader:
    def __init__(self, companies, labels):
        self.companies = companies
        self.labels = labels

    def call(self, method):
        if method == "crm.company.fields":
            return {"result":{"R":{"formLabel":"Регион"},"S":{"formLabel":"Источник"}}}
        raise AssertionError(method)

    def list_all(self, method, params):
        if method == "crm.status.list" and params["filter"]["ENTITY_ID"] == "COMPANY_TYPE":
            return self.labels
        raise AssertionError(method)

    def listing(self,method,query):
        if method == "crm.company.list":
            return [{k:v for k,v in c.items() if k in query["select"]} for c in self.companies]
        if method == "crm.requisite.list":
            return [dict(ENTITY_ID=c["ID"],ENTITY_TYPE_ID="4",RQ_INN=c["inn"]) for c in self.companies]
        raise AssertionError(method)


def company(key,title,kind="CLIENT_1",**overrides):
    fields = dict(ID=str(key),TITLE=title,COMPANY_TYPE=kind,DATE_CREATE="2026-12-01",
                  INDUSTRY="IT",HAS_EMAIL="Y",HAS_PHONE="Y",R="Пермь",S="Контакт",
                  inn=str(1234567800+key),WEB=[])
    return dict(fields,**overrides)


def lead(key,company_id,tags,author="7"):
    return dict(id=str(key),company=str(company_id),tags=tags,author=author,owner="21",
                investment="Инвестиции" in tags,excluded=False,conflict=False,
                notes=dict(in_month=dict(nonempty=True),own=dict(nonempty=True)),
                status="Новый",reassigned=True,created="2026-12-02T10:00:00")


class MarketingRules(unittest.TestCase):
    def setUp(self):
        self.db = common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.author = dict(login="market",name="Маркетолог",role="employee",visible=True,
                           department="Маркетинг",position="marketing",b24_user_id=7)
        self.admin = dict(login="director",name="Руководитель",department="Администрация",b24_user_id=20)
        self.other = dict(login="assistant",name="Сотрудник",department="Администрация",b24_user_id=21)
        self.people = [self.author, self.admin, self.other]
        self.cfg = dict(employees=self.people, marketing={"author_id":7,"inbound_excluded_ids":[20]})
        self.stamp = "2026-12-18T12:00:00"
        self.labels = [dict(STATUS_ID="CLIENT_1", NAME=" Клиент "),dict(STATUS_ID="CUSTOMER",NAME="Поставщик")]

    def calculate(self, companies, leads=(), pending=()):
        source=CompanyReader(companies,self.labels)
        rows,audit,groups=marketing_source.company_snapshot(source)
        evidence=dict(companies=dict(rows=rows,summary=audit,groups=groups),
                      leads=dict(leads=leads,stamp=self.stamp,uid=7),
                      added=dict(linkdata={},connected={}),
                      tasks=dict(rows=[],parents=[]),current=dict(stamp=self.stamp,pending=pending))
        return marketing_kpi.build(self.db,self.cfg,self.author,"2026-12",evidence,self.people)

    def test_company_snapshot_reads_exact_origin_lead_without_changing_client_audit(self):
        cards=[company(1,"Первая, ООО",LEAD_ID=10),company(2,"Вторая, ООО",LEAD_ID="CO_10"),
               company(3,"Третья, ООО",LEAD_ID=None),company(4,"Четвёртая, ООО")]
        rows,audit,_=marketing_source.company_snapshot(CompanyReader(cards,self.labels))
        self.assertEqual([rows[str(i)].get("origin_lead") for i in range(1,5)],["10",None,None,None])
        self.assertEqual(audit["total"],4)

    def test_nine_digit_inn_for_uzbekistan_and_cis_in_leads_and_company_audit(self):
        companies=[
            company(1,"Проект, АО",R="100 - СНГ",inn="123 456 789"),
            company(2,"Завод, ООО",REG_ADDRESS_COUNTRY_CODE="UZ",inn="123456788"),
            company(3,"Сервис, ООО",ADDRESS_COUNTRY="Республика Узбекистан",inn="012345678"),
            company(4,"Машзавод, АО",R="Узбекистан",inn="123456787")]
        leads=[lead(1,1,["Новые"]),lead(2,2,["Инвестиции"]),
               dict(lead(3,1,["Инвестиции"]),excluded=True,status="Не целевой")]
        data=self.calculate(companies,leads)["items"]
        self.assertEqual(data["marketing_companies"]["rows"][0]["strict"],"review")
        self.assertEqual([x["strict"] for x in data["marketing_investments"]["rows"]],["review","non_target"])
        self.assertEqual(data["marketing_crm"]["issues"],[])
        self.assertNotIn("123456789",str(data))

    def test_nine_digit_inn_requires_region_or_country_and_never_relaxes_russian_checks(self):
        cases=[
            ({},False),({"R":"СНГ"},True),({"R":"100 – снг"},True),({"R":"не СНГ"},False),
            ({"R":"100 - СНГ","REG_ADDRESS_COUNTRY_CODE":"RU"},False),
            ({"R":"СНГ","ADDRESS_COUNTRY":"Российская Федерация"},False),
            ({"R":"Россия","REG_ADDRESS_COUNTRY":"Россия"},False),
            ({"R":"Россия","inn":"1234567890"},True),({"R":"Пермь","inn":"123456789012"},True),
            ({"R":"СНГ","inn":"000000000"},False),({"R":"Узбекистан","inn":"01234567"},False),
            ({"R":"СНГ","inn":"12345678901"},False),({"R":"СНГ","inn":"12345678а"},False)]
        for attrs,ok in cases:
            with self.subTest(attrs=attrs):
                rec=company(7,"Тест, ООО",**{"inn":"123456789",**attrs})
                data=self.calculate([rec])["items"]["marketing_crm"]
                self.assertEqual(not data["issues"],ok)

    def test_cis_enum_is_resolved_by_label_and_duplicate_detection_is_preserved(self):
        class Portal(CompanyReader):
            def call(self,method):
                fields=super().call(method)
                fields["result"]["R"].update(type="enumeration",items=[
                    {"ID":"89","VALUE":"100 - СНГ"},{"ID":"100","VALUE":"Пермский край"}])
                return fields
        source=Portal([company(i,"Фирма, ООО",R=v,inn="123456789")
                       for i,v in enumerate(["89",89,"100"],1)],self.labels)
        rows,audit,groups=marketing_source.company_snapshot(source)
        self.assertTrue(rows["1"]["inn"])
        self.assertTrue(rows["2"]["inn"])
        self.assertFalse(rows["3"]["inn"])
        self.assertEqual(audit["missing"]["inn"],1)
        self.assertEqual(groups,[("1","2")])

    def test_only_selected_author_and_tags_are_counted_no_double_credit(self):
        companies=[company(i,"Фирма "+str(i)+", ООО") for i in range(1,6)]
        leads=[lead(1,1,[]),lead(2,1,["Стартапы"]),lead(3,2,["БПЛА","Инвестиции"]),
               lead(4,3,["Инвестиции"],"8"),lead(5,4,["EPC"],"8"),lead(6,5,[" "])]
        data=self.calculate(companies,leads)["items"]
        self.assertEqual([x["id"] for x in data["marketing_companies"]["rows"]],["2"])
        self.assertEqual([x["id"] for x in data["marketing_investments"]["rows"]],["3"])
        self.assertEqual(data["marketing_companies"]["candidates"],1)
        self.assertEqual(data["marketing_investments"]["candidates"],1)

    def test_qualified_company_with_no_contact_person_or_contact_channels(self):
        cos=[company(i,"Проект "+str(i)+", ООО",HAS_PHONE="N",HAS_EMAIL="N") for i in [1,2]]
        report=self.calculate(cos,[lead(1,1,["Станки"]),lead(2,2,["Инвестиции"])])
        for code in ("marketing_companies","marketing_investments"):
            self.assertEqual(report["items"][code]["candidates"],1)
            self.assertEqual(report["items"][code]["rows"][0]["missing"],[])

    def test_client_scope_branch_format_and_other_checks(self):
        rows=[company(1,"Северный ФИЛИАЛ «Тех»"),company(2,"Филиал «Восток»",S="",inn=""),
              company(3,"Предфилиальный"),company(4,"Филиал «Запад»","CUSTOMER",S=""),
              company(5,"Тех, ООО","PARTNER",R=""),company(6,"Тех, АО","",S="")]
        data=self.calculate(rows)["items"]["marketing_crm"]
        self.assertEqual(data["audit"]["total"],3)
        self.assertEqual(data["audit"]["complete_format"],1)
        self.assertEqual(data["audit"]["missing"]["format"],1)
        self.assertEqual({r["id"]:r["missing"] for r in data["issues"]},
                         {"2":["inn","source"],"3":["format"]})

    def test_other_types_neither_duplicate_a_client_nor_disappear_from_linked_leads(self):
        rows=[company(1,"Образец, ООО"),company(2,"Образец, ООО","CUSTOMER",inn="1234567801"),
              company(3,"Филиал Тест"),company(4,"ФИЛИАЛ ТЕСТ",inn="1234567803"),
              company(5,"Другая, ООО","PARTNER")]
        data=self.calculate(rows,[lead(7,5,["Свободный тег"])])["items"]
        crm=data["marketing_crm"]
        self.assertEqual((crm["audit"]["total"],crm["audit"]["duplicates"],crm["audit"]["suspects"]),(3,1,2))
        self.assertEqual({r["id"]:r["missing"] for r in crm["issues"]},{"3":["duplicate"],"4":["duplicate"]})
        self.assertEqual(data["marketing_companies"]["candidates"],1)

    def test_missing_company_dictionary_does_not_grade_suppliers_or_break_leads(self):
        self.labels=[dict(STATUS_ID="CUSTOMER",NAME="Поставщик")]
        data=self.calculate([company(1,"Тех, ООО","CUSTOMER")],[lead(1,1,["Инвестиции"])])["items"]
        self.assertIsNone(data["marketing_crm"]["audit"]["total"])
        self.assertEqual(data["marketing_crm"]["issues"],[])
        self.assertEqual(data["marketing_investments"]["candidates"],1)

    def test_current_queue_uses_assignee_id_not_department_or_creator(self):
        class Queue:
            def lead_statuses(self):
                return {"NEW":{"name":"Не обработан"}}
            def listing(self,method,query):
                return [dict(ID=i,STATUS_ID="NEW",ASSIGNED_BY_ID=owner,DATE_CREATE="2026-12-01T10:00:00")
                        for i,owner in enumerate(("20","21","22"),1)]
            def list_all(self,method,params):
                return []
        rows=marketing_source.current_queue(Queue(),7,{20:"Администрация",21:"Администрация",22:"ОП"})
        queue=marketing_kpi.backlog(rows,self.stamp,self.cfg)
        self.assertEqual([r["id"] for r in queue["overdue"]],["2"])
        self.assertEqual((queue["total"],queue["sales"],queue["excluded"]),(2,1,1))
        self.assertEqual(len(marketing_kpi.backlog(rows,self.stamp,{})["overdue"]),2)

    def test_historical_queue_uses_the_same_exclusion_and_keeps_unknown_assignees(self):
        self.db.executescript(operations.SCHEMA)
        stamp="2026-11-30T12:00:00"
        self.db.execute("INSERT INTO operations_source_history(source,observed_at,success) VALUES('bitrix',?,1)",(stamp,))
        for key,(login,name) in enumerate([("director",None),(None,"Руководитель"),
                                           ("assistant","Руководитель"),(None,None)],1):
            payload=dict(kind="crm_lead",owner=login,owner_name=name,ref=str(key),
                         date="2026-11-03",status="Не обработан")
            self.db.execute("""INSERT INTO operations_snapshots(source,entity_id,observed_at,payload)
                               VALUES ('bitrix',?,?,?)""",("bitrix:crm_lead:"+str(key),stamp,json.dumps(payload)))
        queue=marketing_kpi.historical_backlog(self.db,"2026-11",self.people,self.cfg,stamp)
        self.assertEqual([r["id"] for r in queue["overdue"]],["3"])
        self.assertEqual((queue["excluded"],queue["total"],queue["unknown"]),(2,2,1))

    @patch("app.engine.today",return_value=dt.date(2026,12,18))
    def test_monthly_report_and_payout_after_refresh(self,_today):
        rows=[company(i,"Проект "+str(i)+", ООО") for i in range(1,8)]
        leads=[lead(i,i,["Инвестиции"]) for i in range(1,7)]+[lead(7,7,[])]
        queue=[dict(id="502",owner_id="20",stage="Не обработан",created="2026-12-01",department="Администрация"),
               dict(id="503",owner_id=21,stage="Не обработан",created="2026-12-17",department="Администрация")]
        report=self.calculate(rows,leads,queue)
        marketing.save(self.db,self.author,{"2026-12":([],report)},self.stamp)
        actual=engine.Engine(self.db,common.load_rules(),self.cfg).compute("market","2026-12")
        self.assertEqual([item["components"][0]["fact"] for item in actual["items"][:3]],[0,6,0])
        self.assertEqual([item["payout"] for item in actual["items"][:4]],[0,1200,1500,0])
        self.assertEqual(actual["items"][3]["status"],"awaiting")

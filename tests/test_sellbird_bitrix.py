"""Smart process #1050 only. Fake transport, real mapping and comparison."""
import unittest
from copy import deepcopy
from app import sellbird_bitrix as bitrix
from app import sellbird_letters as letters


def draft(**changes):
    return dict({"id":"abc123","revision":"orig","email":"a@example.test","company":"Завод",
                 "companyId":"10","contactId":"20","letterId":"","subject":"Предложение",
                 "body":"Сопроводительное письмо","intro":"Текст для PDF","document":"494"}, **changes)


def bcard(**changes):
    return dict({"id":33,"assignedById":9,"categoryId":13,"stageId":"DT1050_13:NEW",
                 "companyId":10,"contactIds":[20],"updatedTime":"2026-12-10T12:00:00",
                 "ufCrm7Template":494,"ufCrm7Subject":"Б24","ufCrm7Mailbody":"В email",
                 "ufCrm7Intro":"На бланк","ufCrm7Email":"a@example.test"}, **changes)


class Portal:
    def __init__(self):
        self.items=[bcard(),bcard(id=34,assignedById=8)]
        self.calls=[]
        self.contact=dict(ID="20",ASSIGNED_BY_ID="9",COMPANY_ID="10",NAME="Алексей",EMAIL=[{"VALUE":"a@example.test"}])
        self.company=dict(ID="10",ASSIGNED_BY_ID="9",TITLE="Завод",EMAIL=[])
        self.forms=[dict(ID=key,VALUE=name) for key,name in letters.DOCUMENTS.items()]

    def call(self, method, params):
        self.calls.append((method,deepcopy(params)))
        if method=="crm.item.fields":
            return {"result":{"fields":{"ufCrm7Template":{"items":self.forms}}}}
        if method=="crm.company.list":
            return {"result":[self.company,dict(self.company,ID="11",ASSIGNED_BY_ID="8")]}
        if method=="crm.contact.list":
            return {"result":[self.contact,dict(self.contact,COMPANY_ID="11",ID="21")]}
        if method=="crm.contact.company.items.get":
            return {"result":[{"COMPANY_ID":getattr(self,"secondary",None)}]}
        if method=="crm.item.list":
            rows=self.items
            if "xmlId" in params["filter"]:
                rows=[r for r in rows if r.get("xmlId")==params["filter"]["xmlId"]]
            return {"result":{"items":rows}}
        if method=="crm.item.get":
            return {"result":{"item":next(x for x in self.items if x["id"]==int(params["id"]))}}
        if method=="crm.item.add":
            item=dict(params["fields"],id=35)
            self.items.append(item)
            return {"result":{"item":item}}
        if method=="crm.item.update":
            self.items[0].update(params["fields"])
            return {"result":{"item":self.items[0]}}
        raise AssertionError(method)

    def writes(self):
        return [v for k,v in self.calls if k in ("crm.item.add","crm.item.update")]


class BitrixTests(unittest.TestCase):
    def setUp(self):
        self.portal=Portal()
        self.crm=bitrix.Outgoing(self.portal,9)

    def test_scoped_directory_and_drafts_even_if_portal_ignores_filter(self):
        companies=self.crm.companies("",0)
        self.assertEqual(len(companies["items"]),1)
        self.assertEqual(companies["items"][0]["contacts"][0]["email"],"a@example.test")
        self.assertEqual(len(companies["items"][0]["contacts"]),1)
        cards=self.crm.cards(0)
        self.assertEqual([x["id"] for x in cards["items"]],["33"])
        self.assertEqual(len(self.crm.forms()),5)
        self.assertEqual(self.portal.writes(),[])
        with self.assertRaises(letters.LetterError):
            self.crm.read("34")
        with self.assertRaises(letters.LetterError):
            bitrix.Outgoing(self.portal,None)

    def test_never_changes_sent_numbered_or_prepared_cards(self):
        for change in (dict(stageId="DT1050_13:CLIENT"), dict(stageId="DT1050_13:UC_SEJVUO"),
                       dict(categoryId=99),dict(ufCrm7Letter={"id":5}),dict(ufCrm7Outnum="22"),
                       dict(ufCrm7Mode=500),dict(ufCrm7Sentat="2026-12-06"),dict(ufCrm7Uselink="Y"),
                       dict(ufCrm7Kpbuild=1),dict(ufCrm7Useoffer=True),dict(ufCrm7Kpurl="private link")):
            self.portal.items[0]=bcard(**change)
            with self.subTest(change=change), self.assertRaises(letters.LetterError):
                self.crm.read("33")
        self.assertEqual(self.portal.writes(),[])

    def test_create_is_draft_only_and_reconciles_retry_by_external_id(self):
        local=draft()
        ref="sb-"+"5"*32
        created=self.crm.create(local,ref)
        self.assertEqual(created["id"],"35")
        self.assertEqual(self.crm.create(local,ref)["id"],"35")
        self.assertEqual(len(self.portal.writes()),1)
        written=self.portal.writes()[0]
        self.assertEqual(written["entityTypeId"],1050)
        fields=written["fields"]
        self.assertEqual((fields["stageId"],fields["categoryId"],fields["assignedById"]),
                         ("DT1050_13:NEW",13,9))
        self.assertEqual(fields["ufCrm7Mailbody"],"Сопроводительное письмо")
        self.assertEqual(fields["ufCrm7Intro"],"Текст для PDF")
        self.assertFalse({"ufCrm7Outnum","ufCrm7Mode","ufCrm7Letter","ufCrm7Sentat","ufCrm7Kpbuild"} & fields.keys())
        self.assertEqual(int(fields["companyId"]),10)
        self.assertEqual(list(map(int,fields["contactIds"])),[20])

    def test_new_card_rechecks_company_owner_and_actual_contact_email(self):
        for candidate in (draft(companyId="11"),draft(contactId="21"),draft(email="other@example.test"),
                          draft(document=""),draft(contactId="")):
            with self.subTest(candidate=candidate), self.assertRaises(letters.LetterError):
                self.crm.create(candidate,"sb-"+"a"*32)
        self.assertEqual(self.portal.writes(),[])

    def test_owned_secondary_contact_and_mail_must_still_belong_to_sender(self):
        self.portal.contact.update(COMPANY_ID="11",EMAIL=[{"VALUE":"m@example.test"},{"VALUE":"a@example.test"}])
        self.portal.secondary="10"
        self.crm.validate(draft())
        self.portal.contact["ASSIGNED_BY_ID"]="13"
        with self.assertRaises(letters.LetterError):
            self.crm.validate(draft())
        self.assertEqual(self.portal.writes(),[])

    def test_update_only_content_fields_and_compare_versions(self):
        original=self.crm.read("33")
        self.assertEqual((original["body"],original["intro"]),("В email","На бланк"))
        self.portal.items[0]["ufCrm7Mailbody"]="Параллельная правка"
        with self.assertRaises(letters.LetterError):
            self.crm.update(draft(letterId="33"),original)
        self.assertEqual(self.portal.writes(),[])
        current=self.crm.read("33")
        self.crm.update(draft(letterId="33"),current)
        written=self.portal.writes()[0]
        self.assertEqual(int(written["id"]),33)
        self.assertEqual(set(written["fields"]),{"ufCrm7Template","ufCrm7Subject","ufCrm7Mailbody","ufCrm7Intro"})
        self.assertEqual(written["fields"]["ufCrm7Mailbody"],"Сопроводительное письмо")

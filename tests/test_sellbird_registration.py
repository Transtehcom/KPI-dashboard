"""No requests to real CRM, the letter register, mailboxes or WSL."""
import base64
import copy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app import sellbird_letters as letters, sellbird_registration as reg
from app.sellbird_bitrix import Outgoing
from app import sellbird_workspace_letters as store
from tests.test_sellbird_store import fixture


def row(i=1, **overrides):
    return dict(dict(company=f"Заказчик {i}", email=f"client{i}@example.test",
                     subject=f"Тема {i}",body=f"Сопроводительное письмо {i}"),**overrides)


def upload(name="Расчёт.pdf", data=b"%PDF-1.6\npreview"):
    return dict(name=name,data=base64.b64encode(data).decode())


class Portal:
    def __init__(self):
        self.cards={}
        self.writes=[]
        self.lose_response=False
        self.companies={10:dict(ID=10,ASSIGNED_BY_ID=9,TITLE="Завод",EMAIL=[{"VALUE":"factory@example.test"}])}
        self.contacts={20:dict(ID=20,ASSIGNED_BY_ID=9,COMPANY_ID=10,EMAIL=[{"VALUE":"info@example.test"}])}

    def call(self,method,params):
        if method=="crm.item.fields":
            return {"result":{"fields":{"ufCrm7Template":{"items":[dict(ID=k,VALUE=v) for k,v in letters.DOCUMENTS.items()]}}}}
        if method in ("crm.company.list","crm.contact.list"):
            table=self.companies if method=="crm.company.list" else self.contacts
            return {"result":[copy.deepcopy(table[params["filter"]["ID"]])]}
        if method=="crm.item.list":
            candidates=list(self.cards.values())
            for k,v in params["filter"].items():
                if k=="@id":
                    candidates=[x for x in candidates if str(x["id"]) in set(map(str,v))]
                else:
                    candidates=[x for x in candidates if str(x.get(k))==str(v)]
            return {"result":{"items":copy.deepcopy(candidates)}}
        if method=="crm.item.get":
            return {"result":{"item":copy.deepcopy(self.cards[int(params["id"])])}}
        if method=="crm.item.add":
            self.writes.append(copy.deepcopy(params))
            key=500+len(self.cards)
            card=dict(params["fields"],id=key)
            if card.get("ufCrm7Attach"):
                card["ufCrm7Attach"]=[dict(id=i+1) for i in range(len(card["ufCrm7Attach"]))]
            self.cards[key]=card
            if self.lose_response:
                self.lose_response=False
                raise TimeoutError()
            return {"result":{"item":copy.deepcopy(card)}}
        raise AssertionError("Unexpected action: "+method)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.portal=Portal()
        self.api=Outgoing(self.portal,9)
        self.api.guard=Mock()

    def test_batch_of_twenty_uses_one_card_per_letter_and_shares_files_safely(self):
        raw=[row(i) for i in range(20)]
        raw[1].update(document="490")
        raw[2].update(document="491",intro="Свой текст на бланке")
        rows,files,links=reg.prepare(raw,[upload(),upload("Чертёж.pdf")],
                                    [[0,1] if i==1 else [0] for i in range(20)])
        self.assertEqual(len(files),2)
        for i,item in enumerate(rows):
            attached=[files[k] for k in links[i]]
            ref=reg.external_id("a"*32,str(i+1),len(attached))
            found=reg.register(self.api,item,attached,ref,lambda:None)
            self.assertEqual(found["id"],500+i)
            self.assertEqual(reg.register(self.api,item,attached,ref,lambda:None)["id"],500+i)
        self.assertEqual(len(self.portal.writes),20)
        self.assertEqual(len({r["fields"]["xmlId"] for r in self.portal.writes}),20)
        for i,request in enumerate(self.portal.writes):
            f=request["fields"]
            self.assertEqual(request["entityTypeId"],1050)
            self.assertEqual((f["categoryId"],f["stageId"],f["assignedById"]),(13,"DT1050_13:CLIENT",9))
            self.assertFalse(any(k in f for k in ("ufCrm7Mode","ufCrm7Sentat","ufCrm7Outnum","ufCrm7Outdate","companyId","contactIds")))
            self.assertEqual((f["ufCrm7Subject"],f["ufCrm7Mailbody"],f["ufCrm7Rcpt"],f["ufCrm7Email"]),
                             tuple(raw[i][k] for k in ("subject","body","company","email")))
            self.assertEqual(f["ufCrm7Template"],int(rows[i]["document"]))
            self.assertEqual(f["ufCrm7Intro"],raw[i].get("intro","" if i==1 else raw[i]["body"]))
            self.assertEqual([x[0] for x in f["ufCrm7Attach"]],["Расчёт.pdf","Чертёж.pdf"] if i==1 else ["Расчёт.pdf"])

    def test_existing_company_and_contact_stay_bound_without_touching_crm_records(self):
        one=reg.prepare([row(company="Завод",email="info@example.test",companyId="10",contactId="20")])[0][0]
        ref=reg.external_id("b"*32,"abc",0)
        reg.register(self.api,one,[],ref,lambda:None)
        created=self.portal.writes[0]["fields"]
        self.assertEqual((created["companyId"],created["contactIds"]),(10,[20]))
        for bad in (dict(one,email="different@example.test"),dict(one,companyId="")):
            with self.assertRaises(letters.LetterError):
                reg.register(self.api,bad,[],reg.external_id("b"*32,"new",0),lambda:None)
        self.portal.contacts[20]["ASSIGNED_BY_ID"]=22
        with self.assertRaises(letters.LetterError):
            reg.register(self.api,one,[],reg.external_id("b"*32,"new",0),lambda:None)
        self.assertEqual(len(self.portal.writes),1)

    def test_ambiguous_add_result_recovers_only_exact_card_and_rechecks_assignment(self):
        one=reg.prepare([row()])[0][0]
        ref=reg.external_id("a"*32,"abc",0)
        self.portal.lose_response=True
        mark=Mock()
        with self.assertRaises(letters.LetterError):
            reg.register(self.api,one,[],ref,mark)
        mark.assert_called_once()
        self.assertEqual(reg.register(self.api,one,[],ref,mark,lookup_only=True)["id"],500)
        for changed in (dict(one,body="Другая версия"),dict(one,email="other@example.test")):
            with self.assertRaises(letters.LetterError):
                reg.register(self.api,changed,[],ref,mark,lookup_only=True)
        self.portal.cards.clear()
        with self.assertRaises(letters.LetterError):
            reg.register(self.api,one,[],ref,mark,lookup_only=True)
        self.assertEqual(len(self.portal.writes),1)

    def test_unattached_contact_may_be_linked_without_creating_a_company(self):
        self.portal.contacts[20]["COMPANY_ID"]="0"
        r=reg.prepare([row(email="info@example.test",contactId="20")])[0][0]
        c=reg.register(self.api,r,[],reg.external_id("a"*32,"abc",0),lambda:None)
        self.assertEqual(c["contactIds"],[20])
        self.assertNotIn("companyId",c)
        self.assertEqual(len(self.portal.writes),1)

    def test_different_stage_or_delivery_mode_is_never_reported_as_registered(self):
        r=reg.prepare([row()])[0][0]
        ref=reg.external_id("a"*32,"abc",0)
        reg.register(self.api,r,[],ref,lambda:None)
        card=self.portal.cards[500]
        for field,value in (("stageId","DT1050_13:UC_SEJVUO"),("ufCrm7Mode",500),("ufCrm7Sendway","1"),
                            ("ufCrm7Sentat","2026-12-29"),("ufCrm7Executor",33)):
            self.portal.cards[500]=dict(card,**{field:value})
            with self.assertRaises(letters.LetterError):
                reg.register(self.api,r,[],ref,lambda:None,lookup_only=True)
        self.assertEqual(len(self.portal.writes),1)

    def test_preflight_rejects_bad_files_oversized_content_and_forged_remote_fields(self):
        for invalid in [dict(row(),letterId="101"),dict(row(),stageId="SENT"),dict(row(),company=""),
                        dict(row(),subject="=IMPORTDATA(1)"),dict(row(),company="+123")]:
            with self.assertRaises(letters.LetterError):
                reg.prepare([invalid])
        for files,indices in (([upload("../hack.pdf")],[[0]]),([upload("run.cmd")],[[0]]),
                              ([upload(data=b"")],[[0]]),([upload()],[[0,0]]),
                              ([upload()],[[4]]),([upload()],[[True]]),([upload()],[]),
                              ([dict(name="a.pdf",data="broken")],[[0]])):
            with self.assertRaises(letters.LetterError):
                reg.prepare([row()],files,indices)


class RegistrationQueueTests(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path=Path(root.name)/"test.sqlite"
        self.office=Path(root.name)/"state.json"
        self.ws=fixture()
        self.addCleanup(self.ws.close)
        self.portal=Portal()
        self.active=True
        self.owner=("d"*32,"first",9)
        self.queue=reg.Queue(self.path,self.office,self.guard,lambda owner:self.work)
        self.addCleanup(lambda:self.queue.close())

    def guard(self,owner):
        if owner!=self.owner or not self.active:
            raise letters.LetterError("Нет доступа",403)
        return Outgoing(self.portal,9)

    def work(self,**params):
        return store.execute(self.ws,params)

    def test_batch_is_durable_and_isolated_and_never_approved(self):
        data=dict(rows=[row(i) for i in range(20)],files=[upload()],links=[[0] for _ in range(20)])
        result=self.queue.submit(self.owner,self.work,data)
        self.assertTrue(all(x["state"]=="created" for x in result["rows"]))
        self.assertEqual(len(self.queue.listing(self.owner)),20)
        self.assertFalse(self.queue.listing(("e"*32,"other",9)))
        self.assertFalse(self.queue.listing(("d"*32,"first",8)))
        self.queue.close()
        self.queue=reg.Queue(self.path,self.office,self.guard,lambda owner:self.work)
        self.queue.drain()
        self.assertEqual(len(self.portal.cards),20)
        self.assertEqual(self.queue.db.execute("SELECT COUNT(*) FROM files").fetchone()[0],0)
        self.assertTrue(all(x["letterId"] for x in store.pending(self.ws,0)["items"]))
        self.queue.submit(self.owner,self.work,data)
        self.queue.drain()
        self.assertEqual(len(self.portal.cards),20)
        self.assertEqual(self.ws.execute("SELECT count(*) FROM outbox WHERE status='pending_review' AND approved_by=''").fetchone()[0],20)
        self.assertEqual(sum(r["status"]=="preparing" for r in self.queue.listing(self.owner)),20)
        self.assertEqual(len(self.portal.writes),20)
        self.assertNotIn("data",str(self.queue.listing(self.owner)))

    def test_lost_reply_is_reconciled_without_another_add_or_number(self):
        result=self.queue.submit(self.owner,self.work,dict(rows=[row()]))
        local_id=result["rows"][0]["id"]
        self.portal.lose_response=True
        self.queue.drain()
        self.assertEqual(len(self.portal.cards),1)
        self.assertEqual(self.queue.listing(self.owner)[0]["status"],"preparing")
        self.queue.close()
        self.queue=reg.Queue(self.path,self.office,self.guard,lambda owner:self.work)
        if self.queue.listing(self.owner)[0]["status"]=="uncertain":
            self.queue.retry(self.owner,local_id)
        self.queue.drain()
        self.assertEqual(len(self.portal.writes),1)
        self.assertEqual(store.one(self.ws,local_id)["letterId"],"500")
        import json
        ref=self.portal.cards[500]["xmlId"]
        report={"status":"ready","item":"500","owner":"9","number":"1234","date":"2026-12-29","files":2}
        self.office.write_text(json.dumps({"sellbird":{ref:report}}),encoding="utf-8")
        self.assertEqual(self.queue.listing(self.owner)[0]["number"],"1234")
        report["owner"]="10"
        self.office.write_text(json.dumps({"sellbird":{ref:report}}),encoding="utf-8")
        self.assertNotIn("1234",str(self.queue.listing(self.owner)))

    def test_interruption_after_workspace_commit_recovers_only_new_items_and_files(self):
        store.create(self.ws,reg.prepare([row(1)])[0])
        def disconnected(**request):
            self.work(**request)
            raise TimeoutError("WSL reply lost")
        with self.assertRaises(TimeoutError):
            self.queue.submit(self.owner,disconnected,dict(rows=[row(1),row(2)],files=[upload()],links=[[0],[0]]))
        self.assertEqual(len(store.pending(self.ws,0)["items"]),2)
        self.queue.close()
        self.queue=reg.Queue(self.path,self.office,self.guard,lambda owner:self.work)
        self.queue.drain()
        self.assertEqual(len(self.portal.writes),1)
        f=self.portal.writes[0]["fields"]
        self.assertEqual(f["ufCrm7Email"],row(2)["email"])
        self.assertEqual(f["ufCrm7Attach"],[[upload()["name"],upload()["data"]]])
        self.assertEqual(self.queue.db.execute("SELECT COUNT(*) FROM files").fetchone()[0],0)

    def test_older_workspace_response_with_its_own_ids_preserves_link(self):
        def legacy(**request):
            request.pop("registrationIds",None)
            return self.work(**request)
        result=self.queue.submit(self.owner,legacy,dict(rows=[row(2)],files=[upload()],links=[[0]]))
        self.queue.drain()
        self.assertEqual(store.one(self.ws,result["rows"][0]["id"])["letterId"],"500")
        self.assertEqual(len(self.portal.writes),1)

    def test_never_register_old_blocked_or_changed_drafts(self):
        store.create(self.ws,reg.prepare([row(1)])[0])
        self.ws.execute("INSERT INTO suppressions(kind,value) VALUES('address','client2@example.test')")
        self.ws.commit()
        results=self.queue.submit(self.owner,self.work,dict(rows=[row(1),row(2),row(3)]))["rows"]
        self.assertEqual([x["state"] for x in results],["duplicate","blocked","created"])
        self.ws.execute("UPDATE outbox SET subject='Изменено' WHERE id=?",(results[2]["id"],))
        self.ws.commit()
        self.queue.drain()
        self.assertFalse(self.portal.writes)
        self.assertEqual(len(self.queue.listing(self.owner)),1)
        self.assertEqual(self.queue.listing(self.owner)[0]["status"],"error")

    def test_permission_loss_stops_the_write_and_retry_is_scoped(self):
        item=self.queue.submit(self.owner,self.work,dict(rows=[row()]))["rows"][0]["id"]
        self.active=False
        self.queue.drain()
        self.assertFalse(self.portal.writes)
        self.active=True
        with self.assertRaises(letters.LetterError):
            self.queue.retry(("e"*32,"other",9),item)
        self.queue.retry(self.owner,item)
        self.queue.drain()
        self.assertEqual(len(self.portal.writes),1)

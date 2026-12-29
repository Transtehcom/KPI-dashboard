"""Exercise a staged copy of the real office utility. No HTTP, mail or production state files."""
import base64
import copy
import datetime as dt
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import sellbird_workspace_letters as store, sellbird_registration as reg
from app.sellbird_bitrix import Outgoing
from tests.test_sellbird_registration import Portal, row, upload
from tests.test_sellbird_store import fixture


class Register:
    def __init__(self):
        self.rows={}

    def reserve(self,n,vals):
        if self.taken(n):
            return False
        self.rows[n]=vals.copy()
        return True

    def current(self,n):
        return self.rows.get(n)

    def taken(self,n):
        return n in self.rows

    def max_taken(self):
        return max(self.rows,default=2000)


class OfficeBitrix:
    ctx=None

    def __init__(self,portal):
        self.portal=portal
        self.documents={}
        self.files={}
        self.writes=[]
        self.methods=[]
        self.pending=set()
        self.failed=set()

    def call(self,method,args):
        self.methods.append(method)
        if method=="crm.item.list":
            return dict(items=copy.deepcopy(list(self.portal.cards.values())))
        if method=="user.get":
            return [dict(LAST_NAME="Тестов",EMAIL="sender@example.test")]
        if method=="crm.contact.get":
            return dict(self.portal.contacts[args["id"]],NAME="Иван",LAST_NAME="Петров",SECOND_NAME="Иванович")
        if method=="crm.company.get":
            return self.portal.companies[args["id"]]
        if method=="crm.item.get":
            return dict(item=copy.deepcopy(self.portal.cards[args["id"]]))
        if method=="crm.item.update":
            key=args["id"]
            fields=copy.deepcopy(args["fields"])
            self.writes.append(fields)
            if "ufCrm7Attach" in fields:
                prev=fields["ufCrm7Attach"]
                name,body=prev[-1]
                self.files.setdefault(key,[]).append((name,base64.b64decode(body)))
                fields["ufCrm7Attach"]=prev[:-1]+[dict(id=len(prev))]
            if "ufCrm7Letter" in fields:
                name,data=fields["ufCrm7Letter"]
                fields["ufCrm7Letter"]={"id":key,"name":name,"body":base64.b64decode(data)}
            self.portal.cards[key].update(fields)
            return {}
        if method=="crm.documentgenerator.document.add":
            key=args["entityId"]
            if key in self.documents:
                raise AssertionError("PDF requested twice")
            self.documents[key]=args["templateId"]
            return dict(document=dict(id=key))
        if method=="crm.documentgenerator.document.get":
            if args["id"] in self.pending:
                return dict(document={})
            if args["id"] in self.failed:
                return dict(document=dict(isTransformationError=True))
            return dict(document=dict(pdfUrlMachine="https://invalid.example/file.pdf"))
        raise AssertionError("Unexpected call "+method)


@unittest.skipUnless(os.environ.get("TTK_TEST_OFFICE_DIR"),"Provide the local outgoing project for isolated integration")
class WorkerRoundtrip(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder=Path(temp.name)
        source=Path(os.environ["TTK_TEST_OFFICE_DIR"]).resolve(strict=True)
        installer=Path(__file__).resolve().parents[1]/"deploy"/"windows"/"install-sellbird-office.py"
        spec=importlib.util.spec_from_file_location("installer",installer)
        hook=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        script=folder/"letters_autofill.py"
        hook.write(script,hook.render((source/script.name).read_bytes()))
        hook.write(folder/hook.NAME,hook.HELPER.read_bytes())
        with patch.object(sys,"path",[str(folder),str(source),str(source.parent/"Корреспонденция"/"mail_to_bitrix"),*sys.path]):
            spec=importlib.util.spec_from_file_location("test_outgoing_service",script)
            self.w=importlib.util.module_from_spec(spec)
            modules=patch.dict(sys.modules,{spec.name:self.w})
            modules.start()
            self.addCleanup(modules.stop)
            sys.modules.pop("ttk_sellbird_office",None)
            spec.loader.exec_module(self.w)
        self.assertEqual(self.w.HERE,folder)
        self.assertEqual(self.w.STATE.parent,folder)
        self.assertEqual(Path(self.w._sellbird.__file__).parent,folder)
        self.w.ATTACH_DIR.mkdir()
        for name in reg.REQUIRED:
            (self.w.ATTACH_DIR/name).write_bytes(b"%PDF-template")
        self.ws=fixture()
        self.addCleanup(self.ws.close)
        self.portal=Portal()
        self.bx=OfficeBitrix(self.portal)
        self.reg=Register()
        self.owner=("d"*32,"first",9)
        self.work=lambda **args:store.execute(self.ws,args)
        self.queue=reg.Queue(folder/"queue.sqlite",self.w.STATE,lambda _:Outgoing(self.portal,9),lambda _:self.work)
        self.addCleanup(self.queue.close)

    def cycle(self,*,enabled=True):
        def pdf(url,**kwargs):
            self.assertEqual(url,"https://invalid.example/file.pdf")
            return io.BytesIO(b"%PDF-generated")
        w=self.w
        with patch.object(w.Registry,"open",return_value=self.reg if enabled else None), \
             patch.object(w.company_followup,"sync"),patch.object(w.urllib.request,"urlopen",side_effect=pdf), \
             patch.object(w,"linked_client",side_effect=AssertionError("CRM contact creation forbidden")) as auto, \
             patch.object(w.time,"sleep",side_effect=AssertionError("Queued PDF must not block other letters")) as wait:
            w.process_cards(self.bx,dt.datetime.now(),full=True,dry_run=False)
            auto.assert_not_called()
            wait.assert_not_called()

    def test_slow_or_failed_pdf_does_not_block_the_batch_or_move_any_card(self):
        self.queue.submit(self.owner,self.work,dict(rows=[row(i) for i in range(3)]))
        self.queue.drain()
        self.bx.pending.add(500)
        self.bx.failed.add(501)
        self.cycle()
        records={r["letterId"]:r for r in self.queue.listing(self.owner)}
        self.assertEqual(len(self.reg.rows),3)
        self.assertEqual(records["500"]["status"],"preparing")
        self.assertEqual(records["501"]["status"],"pdf_error")
        self.assertEqual(records["502"]["status"],"ready")
        self.bx.pending.clear()
        self.bx.failed.clear()
        self.cycle()
        self.assertEqual(len(self.reg.rows),3)
        self.assertEqual({r["status"] for r in self.queue.listing(self.owner)},{"ready"})
        self.assertFalse(any("stageId" in f for f in self.bx.writes))
        self.assertEqual(self.bx.methods.count("crm.documentgenerator.document.add"),3)
        self.assertFalse(any("comment" in m for m in self.bx.methods))

    def test_batch_of_twenty_through_office_service(self):
        rows=[]
        for i in range(20):
            tpl=str(490+i%5)
            r=row(i,document=tpl)
            if tpl in ("491","494"):
                r["intro"]="Отдельный текст для бланка "+str(i)
            rows.append(r)
        rows[1].update(company="Завод",email="info@example.test",companyId="10",contactId="20")
        data=dict(rows=rows,files=[upload("Общий.pdf"),upload("Персональный.pdf")],
                  links=[[0,1] if i==0 else [0] for i in range(20)])
        self.queue.submit(self.owner,self.work,data)
        self.queue.drain()
        self.assertEqual(len(self.portal.writes),20)
        self.cycle(enabled=False)
        self.assertFalse(self.reg.rows)
        self.assertFalse(self.bx.writes)
        self.assertEqual({r["status"] for r in self.queue.listing(self.owner)},{"waiting_registry"})
        self.cycle()
        self.assertEqual(len(self.reg.rows),20)
        self.assertEqual(len(self.bx.documents),20)
        writes=len(self.bx.writes)
        self.queue.submit(self.owner,self.work,data)
        self.queue.drain()
        self.cycle()
        self.assertEqual((len(self.portal.writes),len(self.reg.rows),len(self.bx.writes)),(20,20,writes))
        self.assertTrue(all(not {"stageId","ufCrm7Mode","ufCrm7Sentat","ufCrm7Sendway"}.intersection(f)
                            for f in self.bx.writes))
        listing={int(r["letterId"]):r for r in self.queue.listing(self.owner)}
        self.assertEqual(set(self.reg.rows),set(range(2001,2021)))
        for i,r in enumerate(rows):
            key=500+i
            c=self.portal.cards[key]
            self.assertEqual(c["stageId"],"DT1050_13:CLIENT")
            self.assertEqual(c["ufCrm7Letter"]["body"],b"%PDF-generated")
            self.assertTrue(c["ufCrm7Letter"]["name"].endswith(".pdf"))
            self.assertEqual(c["ufCrm7Outnum"],2001+i)
            self.assertEqual(self.reg.rows[2001+i][1:],[r["company"],r["subject"],"Тестов"])
            self.assertEqual(c["ufCrm7Email"],r["email"])
            self.assertEqual(c["ufCrm7Mailbody"],r["body"])
            self.assertEqual(c["ufCrm7Intro"],r.get("intro",""))
            self.assertEqual(self.bx.documents[key],self.w.DOC_TEMPLATE[int(r["document"])])
            self.assertEqual(listing[key]["status"],"ready")
            self.assertEqual(listing[key]["number"],str(2001+i))
            self.assertEqual(listing[key]["files"],1+(i==0)+2*(i%5==0))
            self.assertEqual(c["ufCrm7Attach"][0],{"id":1})
            if i%5==0:
                self.assertEqual([x[0] for x in self.bx.files[key]],list(reg.REQUIRED))
        self.assertEqual(self.ws.execute("SELECT COUNT(*) FROM outbox WHERE approved_by='' AND status='pending_review'").fetchone()[0],20)

"""Transport and employee checks use test fixtures and never connect to real mailboxes."""
import io
import copy
import json
import tempfile
import contextlib
from pathlib import Path
import smtplib
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from unittest.mock import Mock, patch

from app import sellbird_mail as mail
from app.sellbird_letters import LetterError
from app import sellbird_delivery as delivery, sellbird_registration as reg, sellbird_workspace_letters as store
from app.sellbird_bitrix import Outgoing
from tests.test_sellbird_registration import Portal, row
from tests.test_sellbird_store import fixture


def portal_file(key=8):
    root="https://crm.transtehcom.ru/rest/"+"4/example/"
    return {"id":key,"urlMachine":root+"crm.controller.item.getFile/?token=demo"+str(key)}


def file_crm():
    c=Mock(uid=9)
    c.api.url="https://crm.transtehcom.ru/rest/"+"4/example/"
    return c


class Download(io.BytesIO):
    status=200

    def __init__(self,name,content):
        super().__init__(content)
        self.headers=EmailMessage()
        self.headers.add_header("Content-Disposition","attachment",filename=name)
        self.headers["Content-Type"]="application/octet-stream"
        self.headers["Content-Length"]=str(len(content))


class MailTests(unittest.TestCase):
    def test_personal_mailbox(self):
        crm=file_crm()
        good=dict(ID="9",ACTIVE=True,EMAIL="Test@transtehcom.ru")
        crm._call.return_value={"result":[good]}
        self.assertEqual(mail.sender_address(crm),"test@transtehcom.ru")
        self.assertEqual(crm._call.call_args.args[1]["filter"]["ID"],9)
        for records in ([],[good,good],[dict(good,ID=12)],[dict(good,ACTIVE="N")],
                        [dict(good,EMAIL="a@example.test")],[dict(good,EMAIL="x\n@example.test")]):
            crm._call.return_value={"result":records}
            with self.assertRaises(LetterError):
                mail.sender_address(crm)

    def test_files(self):
        crm=file_crm()
        card={"ufCrm7Letter":portal_file(),"ufCrm7Attach":[portal_file(9)],"ufCrm7Outnum":121}
        download=Mock(side_effect=[Download("Письмо.pdf",b"%PDF-reviewed"),Download("Смета.xlsx",b"PK123")])
        files=mail.downloads(crm,card,download)
        self.assertEqual(files,[("Письмо.pdf",b"%PDF-reviewed"),("Смета.xlsx",b"PK123")])
        self.assertEqual(download.call_count,2)
        for changed in ("https://attacker.example/file","file:///tmp/x","http://crm.transtehcom.ru/test",
                        portal_file()["urlMachine"].replace("/4/","/5/"),
                        portal_file()["urlMachine"].replace("getFile","other")):
            reject=Mock()
            with self.assertRaises(LetterError):
                mail.downloads(crm,dict(card,ufCrm7Letter={"id":8,"urlMachine":changed}),reject)
            reject.assert_not_called()
        with self.assertRaises(LetterError):
            mail.downloads(crm,card,Mock(return_value=Download("ошибка.pdf",b"error")))
        with self.assertRaises(LetterError):
            mail.file_ids(dict(card,ufCrm7Letter=None))
        with self.assertRaises(LetterError):
            mail.file_ids(dict(card,ufCrm7Attach=[portal_file()]))

    def test_message_and_uncertain_receipt(self):
        msg=mail.compose("test@transtehcom.ru","Тестовый сотрудник","client@example.test","Предложение",
                         "Текст\n\nПодпись",[("Письмо.pdf",b"%PDF-approved"),("Смета.xlsx",b"app")])
        actual=BytesParser(policy=policy.default).parsebytes(msg.as_bytes())
        self.assertEqual(actual["To"],"client@example.test")
        self.assertEqual(actual["From"].addresses[0].addr_spec,"test@transtehcom.ru")
        self.assertNotIn("Bcc",actual)
        self.assertNotIn("Cc",actual)
        self.assertEqual(actual["Subject"],"Предложение")
        self.assertEqual(actual.get_body().get_content().strip().replace("\r\n","\n"),"Текст\n\nПодпись")
        self.assertEqual([(a.get_filename(),a.get_payload(decode=True)) for a in actual.iter_attachments()],
                         [("Письмо.pdf",b"%PDF-approved"),("Смета.xlsx",b"app")])
        client=Mock()
        client.send_message.return_value={}
        mail.submit(client,msg)
        self.assertEqual(client.send_message.call_args.kwargs["to_addrs"],["client@example.test"])
        client.send_message.side_effect=smtplib.SMTPDataError(554,b"secret denied")
        with self.assertRaises(LetterError) as rejected:
            mail.submit(client,msg)
        self.assertNotIn("secret",str(rejected.exception))
        client.send_message.side_effect=TimeoutError()
        with self.assertRaises(mail.Uncertain):
            mail.submit(client,msg)
        self.assertEqual(client.send_message.call_count,3)

    def test_verified_smtp_authentication_no_test_message_or_secret_echo(self):
        with patch("smtplib.SMTP_SSL") as smtp:
            instance=smtp.return_value
            with mail.connection("test@transtehcom.ru","secret") as actual:
                self.assertIs(actual,instance)
            instance.login.assert_called_once_with("test@transtehcom.ru","secret")
            instance.send_message.assert_not_called()
            self.assertTrue(smtp.call_args.kwargs["context"].check_hostname)
            instance.login.side_effect=smtplib.SMTPAuthenticationError(535,b"secret fake")
            with self.assertRaises(LetterError) as err:
                with mail.connection("test@transtehcom.ru","secret"):
                    self.fail()
            self.assertNotIn("secret",str(err.exception))


class FixturePortal(Portal):
    def __init__(self):
        super().__init__()
        self.sender="employee@transtehcom.ru"
        self.url=file_crm().api.url
        self.changes=[]
        self.timeout=False

    def call(self,method,params):
        if method=="user.get":
            return {"result":[dict(ID=9,ACTIVE=True,EMAIL=self.sender)]}
        if method=="crm.item.update":
            fields=params["fields"]
            if set(fields)!={"ufCrm7Sentat","ufCrm7Senderemail","stageId"} or fields["stageId"]!="DT1050_13:SUCCESS":
                raise AssertionError("Unexpected update or robot stage")
            self.changes.append(fields)
            self.cards[int(params["id"])].update(fields)
            if self.timeout:
                self.timeout=False
                raise TimeoutError("Lost update response")
            return {"result":True}
        return super().call(method,params)


class Credentials:
    def __init__(self):
        self.saved={}
    def write(self,box,password):
        self.saved[box["revision"]]=password
    def read(self,box):
        return self.saved.get(box["revision"])
    def forget(self,box):
        self.saved.pop(box["revision"],None)


def workspace():
    db=fixture()
    db.executescript("""
        CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT);
        ALTER TABLE outbox ADD COLUMN sent_at TEXT;
        ALTER TABLE outbox ADD COLUMN message_id TEXT DEFAULT '';
        ALTER TABLE outbox ADD COLUMN thread_ref TEXT DEFAULT '';
        ALTER TABLE outbox ADD COLUMN error TEXT DEFAULT '';
    """)
    return db


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path=Path(root.name)
        self.owner=("a"*32,"employee",9)
        self.other=("b"*32,"second",22)
        self.ws=workspace()
        self.addCleanup(self.ws.close)
        self.work=lambda **args:store.execute(self.ws,args)
        self.portal=FixturePortal()
        self.mailboxes=Credentials()
        self.client=Mock()
        self.client.send_message.return_value={}
        self.authorized=True
        self.guard=Mock()
        self.queue=reg.Queue(path/"jobs.sqlite",path/"office.json",self.authorize,lambda _:self.work)
        self.addCleanup(self.queue.close)
        self.requests=[]
        self.service=delivery.Delivery(self.queue,secrets_store=self.mailboxes,launch=self.requests.append)
        self.addCleanup(self.service.close)
        smtp=patch.object(mail,"connection",side_effect=lambda a,p: contextlib.nullcontext(self.client))
        smtp.start()
        self.addCleanup(smtp.stop)
        down=patch.object(mail,"downloads",return_value=[("Письмо.pdf",b"%PDF-OK")])
        self.download=down.start()
        self.addCleanup(down.stop)
        self.session="login-session"

    def authorize(self,owner):
        if not self.authorized or owner!=self.owner:
            raise LetterError("Нет доступа.",403)
        return Outgoing(self.portal,9)

    def call(self,action,**payload):
        return self.service.handle(action,self.owner,self.session,"Сотрудник",self.guard,payload)

    def bind(self):
        return self.call("mail-connect",address=self.portal.sender,password="not-a-real-password",signature="С уважением, сотрудник")

    def register(self,n=2):
        ids=[r["id"] for r in self.queue.submit(self.owner,self.work,
              {"rows":[row(i) for i in range(n)]})["rows"]]
        self.queue.drain()
        state={}
        for key,c in self.portal.cards.items():
            c.update(ufCrm7Letter=portal_file(key),ufCrm7Outnum=key+21,ufCrm7Outdate="2026-12-29")
            state[c["xmlId"]]=dict(item=str(key),owner="9",number=str(key+21),date="2026-12-29",files=0,status="ready")
        self.queue.office_state.write_text(json.dumps({"sellbird":state}),encoding="utf-8")
        return ids

    def prepare(self,ids):
        return self.call("mail-review",ids=ids)

    def confirm(self,ticket):
        return self.call("mail-confirm",ticket=ticket,confirmed=True)

    def statuses(self):
        rows=self.queue.listing(self.owner)
        self.service.decorate(self.owner,rows)
        return {r["id"]:r.get("delivery",{}).get("state") for r in rows}

    def test_self_connect_uses_only_b24_email_and_windows_store(self):
        with self.assertRaises(LetterError):
            self.call("mail-connect",address="other@transtehcom.ru",password="wrong",signature="")
        self.assertFalse(self.mailboxes.saved)
        self.assertFalse(self.call("mailbox")["connected"])
        record=self.bind()
        self.assertTrue(record["connected"])
        self.assertNotIn("password",str(record))
        self.assertNotIn("not-a-real-password","\n".join(self.queue.db.iterdump()))
        self.assertFalse(self.client.send_message.called)
        self.call("mail-disconnect",revision=record["revision"])
        self.assertFalse(self.mailboxes.saved)
        self.assertFalse(self.call("mailbox")["connected"])

    def test_only_selected_and_confirmed_messages_leave_once(self):
        ids=self.register(3)
        with self.assertRaises(LetterError):
            self.prepare(ids)
        self.bind()
        checked=self.prepare([ids[0],ids[2]])
        self.assertEqual(len(checked["items"]),2)
        self.assertEqual(checked["items"][0]["body"],row(0)["body"]+"\n\nС уважением, сотрудник")
        self.assertNotIn("urlMachine",str(checked))
        self.assertNotIn("token=",str(checked))
        self.assertFalse(self.requests)
        ticket=checked["ticket"]
        with self.assertRaises(LetterError):
            self.call("mail-confirm",ticket=ticket,confirmed=False)
        self.assertFalse(self.client.send_message.called)
        self.confirm(ticket)
        with self.assertRaises(LetterError):
            self.confirm(ticket)
        self.assertEqual(len(self.requests),1)
        self.requests.pop()()
        self.assertEqual([x.kwargs["to_addrs"] for x in self.client.send_message.call_args_list],
                         [[row(0)["email"]],[row(2)["email"]]])
        self.assertEqual(len(self.portal.changes),2)
        self.assertEqual(self.portal.cards[501]["stageId"],reg.STAGE)
        self.assertEqual(self.portal.cards[500]["ufCrm7Senderemail"],self.portal.sender)
        self.assertEqual([r["id"] for r in store.pending(self.ws,0)["items"]],[ids[1]])
        self.assertEqual(self.statuses()[ids[0]],"sent")
        self.assertEqual(self.ws.execute("SELECT COUNT(*) FROM outbox WHERE status='sent' AND message_id!=''").fetchone()[0],2)
        with self.assertRaises(LetterError):
            self.prepare([ids[0]])

    def test_different_session_cannot_confirm_or_replay_a_second_ticket(self):
        ids=self.register(1)
        self.bind()
        one,two=self.prepare(ids),self.prepare(ids)
        self.session="another"
        with self.assertRaises(LetterError):self.confirm(one["ticket"])
        self.session="login-session"
        self.confirm(one["ticket"])
        with self.assertRaises(LetterError):self.confirm(two["ticket"])
        self.requests.pop()()
        self.assertEqual(self.client.send_message.call_count,1)
        self.assertEqual(len(self.portal.changes),1)

    def test_changes_after_review_never_send_or_move_a_card(self):
        ids=self.register(1)
        self.bind()
        saved=copy.deepcopy(self.portal.cards[500])
        for change in (dict(ufCrm7Letter=portal_file(991)),dict(ufCrm7Mailbody="Замена"),dict(companyId=7),
                       dict(assignedById=77),dict(ufCrm7Email="changed@example.test"),dict(stageId="DT1050_13:SUCCESS")):
            self.portal.cards[500]=copy.deepcopy(saved)
            preview=self.prepare(ids)
            self.portal.cards[500].update(change)
            self.confirm(preview["ticket"])
            self.requests.pop()()
            self.assertEqual(self.statuses()[ids[0]],"failed")
        self.client.send_message.assert_not_called()
        self.assertFalse(self.portal.changes)

    def test_suppression_lost_access_and_sender_change(self):
        ids=self.register(1)
        self.bind()
        self.confirm(self.prepare(ids)["ticket"])
        self.authorized=False
        self.requests.pop()()
        self.authorized=True
        self.confirm(self.prepare(ids)["ticket"])
        self.ws.execute("INSERT INTO suppressions VALUES('address',?)",(row(0)["email"],))
        self.ws.commit()
        self.requests.pop()()
        with self.assertRaises((LetterError,store.Conflict)):self.prepare(ids)
        self.ws.execute("DELETE FROM suppressions")
        self.ws.commit()
        self.confirm(self.prepare(ids)["ticket"])
        self.portal.sender="another@transtehcom.ru"
        self.requests.pop()()
        self.client.send_message.assert_not_called()
        self.assertFalse(self.portal.changes)

    def test_accepted_message_survives_lost_b24_response_without_resend(self):
        ids=self.register(1)
        self.bind()
        self.portal.timeout=True
        self.confirm(self.prepare(ids)["ticket"])
        self.requests.pop()()
        self.assertEqual(self.statuses()[ids[0]],"accepted")
        self.call("mail-reconcile",id=ids[0])
        self.assertEqual(self.statuses()[ids[0]],"sent")
        self.assertEqual(self.client.send_message.call_count,1)
        self.assertEqual(len(self.portal.changes),1)

    def test_unconfirmed_smtp_never_retries(self):
        ids=self.register()
        self.bind()
        self.client.send_message.side_effect=[TimeoutError(),{}]
        self.confirm(self.prepare(ids)["ticket"])
        self.requests.pop()()
        self.assertEqual(self.statuses(),{ids[0]:"uncertain",ids[1]:"sent"})
        with self.assertRaises(LetterError):self.prepare([ids[0]])
        with self.assertRaises(LetterError):self.call("mail-reconcile",id=ids[0])
        self.assertEqual(self.client.send_message.call_count,2)
        self.assertEqual(len(self.portal.changes),1)

"""Confirmations are single use, bound to the workspace and invalidate on either edit."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from threading import RLock

from app import sellbird_exchange as exchange, sellbird_bitrix as bitrix, sellbird_letters as letters
from app import sellbird_workspace_letters as store
from test_sellbird_bitrix import Portal, bcard
from test_sellbird_store import fixture, message


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.db=fixture()
        self.addCleanup(self.db.close)
        self.portal=Portal()
        self.crm=bitrix.Outgoing(self.portal,9)
        self.app=SimpleNamespace(lock=RLock())
        self.user={"login":"demo","b24_user_id":9}
        self.work=lambda **args:store.execute(self.db,args)
        self.session="first"
        self.key="a"*32
        self.s=exchange.Exchange(self.app,self.crm,self.work,self.key,self.session,lambda:None)
        self.key1=store.create(self.db,[message(companyId="10",contactId="20")])[0]["id"]

    def compare(self,direction="push",local=None,remote=""):
        return self.s.compare(direction,self.key1 if local is None else local,remote)

    def test_only_confirmed_one_time_action_creates_and_binds_an_outgoing_draft(self):
        view=self.compare()
        self.assertIsNone(view["remote"])
        self.assertFalse(self.portal.writes())
        token=view["ticket"]
        other=exchange.Exchange(self.app,self.crm,self.work,self.key,"other-session",lambda:None)
        with self.assertRaises(letters.LetterError):
            other.confirm(token,True)
        with self.assertRaises(letters.LetterError):
            self.s.confirm(token,False)
        self.assertEqual(self.portal.writes(),[])
        outcome=self.s.confirm(token,True)
        self.assertEqual(outcome["letterId"],"35")
        self.assertEqual(store.one(self.db,self.key1)["letterId"],"35")
        with self.assertRaises(letters.LetterError):
            self.s.confirm(token,True)
        self.assertEqual(len(self.portal.writes()),1)
        self.assertTrue(self.compare()["same"])

    def test_import_only_after_preview_then_pull_and_push_do_not_leak_extra_fields(self):
        view=self.compare("pull","","33")
        self.assertEqual(view["remote"]["body"],"В email")
        self.assertEqual(len(store.pending(self.db,0)["items"]),1)
        imported=self.s.confirm(view["ticket"],True)
        key=imported["id"]
        self.assertEqual(store.one(self.db,key)["intro"],"На бланк")
        self.assertEqual(self.portal.writes(),[])
        self.portal.items[0].update(ufCrm7Mailbody="Только email",ufCrm7Intro="Только PDF")
        self.s.confirm(self.compare("pull",key)["ticket"],True)
        pulled=store.one(self.db,key)
        self.assertEqual((pulled["body"],pulled["intro"]),("Только email","Только PDF"))
        store.update(self.db,key,pulled["revision"],message(companyId="10",contactId="20",intro="В Б24"),"33")
        self.s.confirm(self.compare("push",key)["ticket"],True)
        self.assertEqual(self.portal.items[0]["ufCrm7Intro"],"В Б24")
        self.assertEqual(len(self.portal.writes()),1)

    def test_rejects_stale_preview_and_out_of_scope_direction(self):
        with self.assertRaises(letters.LetterError):
            self.compare("push",remote="33")
        view=self.compare()
        with self.db:
            self.db.execute("UPDATE outbox SET body='Уже изменено'")
        with self.assertRaises(letters.LetterError):
            self.s.confirm(view["ticket"],True)
        self.assertFalse(self.portal.writes())
        pull=self.compare("pull","","33")
        self.portal.items[0]["ufCrm7Mailbody"]="Параллельная правка"
        with self.assertRaises(letters.LetterError):
            self.s.confirm(pull["ticket"],True)
        with self.assertRaises(letters.LetterError):
            self.compare("send")
        self.assertEqual(len(store.pending(self.db,0)["items"]),1)

    def test_expiry_and_permission_revocation_hold_processing(self):
        with patch("app.sellbird_exchange.time.monotonic",return_value=10):
            ticket=self.compare()["ticket"]
        with patch("app.sellbird_exchange.time.monotonic",return_value=9999):
            with self.assertRaises(letters.LetterError):
                self.s.confirm(ticket,True)
        ticket=self.compare()["ticket"]
        def deny():
            raise letters.LetterError("Доступ отозван",403)
        self.s.guard=deny
        with self.assertRaises(letters.LetterError):
            self.s.confirm(ticket,True)
        self.assertEqual(self.portal.writes(),[])

    def test_preview_from_crm_resolves_existing_link_and_does_not_duplicate_on_import(self):
        a=self.compare("pull","","33")
        key=self.s.confirm(a["ticket"],True)["id"]
        b=self.compare("pull","","33")
        self.assertTrue(b["same"])
        self.assertEqual(b["local"]["id"],key)
        self.assertIsNone(b["ticket"])
        self.assertEqual(len(store.pending(self.db,0)["items"]),2)

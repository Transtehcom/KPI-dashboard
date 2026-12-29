import contextlib
import json
from unittest.mock import patch, Mock

from app import sellbird_delivery as delivery, sellbird_mail as mail, sellbird_panel
from test_sellbird_register_http import RegisterRequests as Base
from tests.test_sellbird_delivery import FixturePortal, Credentials
from tests.test_sellbird_registration import row


class DeliveryRoutes(Base):
    def setUp(self):
        super().setUp()
        self.portal=FixturePortal()
        self.office=self.queue.office_state
        self.pending=[]
        self.queue.delivery=delivery.Delivery(self.queue,secrets_store=Credentials(),launch=self.pending.append)
        self.handler.app.config["sellbird_registration"]["delivery"]=True
        self.addCleanup(self.queue.delivery.close)

    def test_feature_flag_safe_mount(self):
        self.assertTrue(self.call("library")["delivery"])
        self.assertEqual(self.call("mailbox")["address"],"employee@transtehcom.ru")
        html=b'<html lang="en"><head></head><body><div id="outbox-banner"></div></body></html>'
        page=sellbird_panel.mounted_content("/",html,self.prefix,drafts_only=True,registration=True,delivery=True)
        self.assertIn(b'data-delivery="1"',page)
        self.assertNotIn(b'id="personal-dispatch"',page)
        self.assertNotIn("Отправка отключена.".encode(),page)
        self.handler.app.config["sellbird_registration"]["delivery"]=False
        self.assertFalse(self.call("library")["delivery"])
        self.call("mailbox",{},403)
        self.call("mail-connect",{"password":"x"},403)
        self.single({},"/api/personal/dispatch",403)

    def test_no_delivery_without_valid_session_and_review(self):
        self.call("mail-confirm",{"ticket":"never-issued","confirmed":True},409)
        self.call("mail-review",{"ids":[]},400)
        self.call("mail-review",{"ids":["abc"],"uid":9},400)
        self.call("mail-connect",{"address":self.portal.sender,"password":"x","host":"other.example"},400)
        self.call("mail-connect",{"address":"other@transtehcom.ru","password":"x"},403)
        self.single({},"/api/outbox/approve-all",403)
        self.single({},"/api/outbox/999/approve",403)
        self.single({},"/api/personal/dispatch",403)
        self.single({"action":"mail-receipt"},"/api/personal/letterbook",403)
        self.assertFalse(self.pending)

    def test_no_auto_send_on_connect_save_or_review(self):
        client=Mock()
        with patch.object(mail,"connection",return_value=contextlib.nullcontext(client)):
            self.call("mail-connect",{"address":self.portal.sender,"password":"test"})
        self.call("create",{"rows":[row()],"register":True})
        self.queue.drain()
        saved=self.call("registrations")["items"][0]
        self.call("mail-review",{"ids":[saved["id"]]},409)
        self.assertFalse(self.pending)
        self.assertFalse(self.portal.changes)
        client.send_message.assert_not_called()
        self.me["department"]="hidden"
        self.call("mailbox",{},403)

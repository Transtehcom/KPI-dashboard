import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from app import sellbird_panel, sellbird_registration as reg, sellbird_workspace_letters as store
from app.sellbird_bitrix import Outgoing
import test_sellbird_desk as desk
from test_sellbird_registration import Portal, row, upload


class RegisterRequests(unittest.TestCase):
    call=desk.DeskTests.call

    def setUp(self):
        desk.DeskTests.setUp(self)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.portal=Portal()
        db=Path(tmp.name)/"queue.sqlite"
        def work(**args):
            return store.execute(self.ws,args)
        self.queue=reg.Queue(db,db.parent/"office.json",lambda owner:Outgoing(self.portal,9),lambda owner:work)
        self.handler.app.sellbird_registration=self.queue
        self.handler.app.config["sellbird_registration"]={"enabled":True}
        self.addCleanup(self.queue.close)
        fake=patch("app.sellbird_desk.workspace",side_effect=lambda panel,req:work(**req))
        fake.start()
        self.addCleanup(fake.stop)

    def test_bulk_create_and_pending_share_the_same_status_queue(self):
        self.assertTrue(self.call("library")["registration"])
        payload=dict(rows=[row(i) for i in range(20)],register=True,files=[upload()],links=[[0] for _ in range(20)])
        self.call("create",{"rows":payload["rows"]},409)
        self.call("create",dict(payload,stageId="SENT"),400)
        result=self.call("create",payload)
        self.assertEqual(len(result["rows"]),20)
        self.assertTrue(all(r["registration"]=="queued" for r in result["rows"]))
        self.assertEqual(len(self.call("registrations")["items"]),20)
        self.queue.drain()
        self.assertTrue(all(r["registration"]["status"]=="preparing" for r in self.call("pending")["items"]))
        local_id=result["rows"][0]["id"]
        self.call("registration-retry",dict(id=local_id),409)
        self.call("compare",dict(id=local_id,direction="push"),409)
        self.call("update",dict(id=local_id,row=row(0),revision="fake"),409)
        self.assertEqual(len(self.portal.writes),20)

    def single(self,data,route="/api/personal/draft",status=200):
        h=self.handler
        raw=json.dumps(data).encode()
        del h.headers["Content-Length"]
        h.headers["Content-Length"]=str(len(raw))
        h.rfile=BytesIO(raw)
        h.send_json.reset_mock()
        sellbird_panel.serve(h,urlparse(self.prefix+route))
        args=h.send_json.call_args.args
        self.assertEqual(args[1] if len(args)>1 else 200,status,args[0].get("error"))
        return args[0]

    def test_single_draft_uses_free_form_and_cannot_be_edited_behind_registry(self):
        data=dict(to="factory@example.test",company="Завод",companyId="10",subject="Тема",body="Текст")
        self.single(data,status=409)
        result=self.single(dict(data,register=True,files=[upload()]))
        self.assertTrue(result["success"])
        self.single(dict(data,subject="Замена"),"/api/outbox/"+result["id"]+"/edit",409)
        self.queue.drain()
        fields=self.portal.writes[0]["fields"]
        self.assertEqual(fields["ufCrm7Template"],494)
        self.assertEqual(fields["ufCrm7Mailbody"],fields["ufCrm7Intro"])
        self.assertEqual(fields["companyId"],10)
        self.assertEqual(len(fields["ufCrm7Attach"]),1)
        self.single({},"/api/personal/dispatch",403)

    def test_permission_and_unknown_actions_are_checked_before_writes(self):
        self.call("registrations",{"uid":22},400)
        self.call("registration-retry",{"id":"other"},409)
        self.single(dict(register=True,to="bad@example.test",subject="x",body="X",company="Y",send=True),status=400)
        self.me["department"]="hidden"
        self.call("create",dict(rows=[row()],register=True),403)
        self.assertFalse(self.portal.writes)

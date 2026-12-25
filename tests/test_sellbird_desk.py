"""Run the real dashboard mount with an isolated personal storage adapter."""
from io import BytesIO
import json
from unittest.mock import patch
import unittest
from urllib.parse import urlparse
import test_sellbird_sso as base
from test_sellbird_store import fixture
from test_sellbird_letters import template
from test_sellbird_bitrix import Portal
from app import common, sellbird_panel, sellbird_profiles, sellbird_workspace_letters as store


class DeskTests(unittest.TestCase):
    def setUp(self):
        base.SellbirdAccessTests.setUp(self)
        self.handler.app.con=common.connect(":memory:")
        self.addCleanup(self.handler.app.con.close)
        self.handler.app.con.execute("INSERT INTO employees(login,sellbird_workspace) VALUES('first',?)",
                                      (self.prefix.split('/')[-1],))
        self.handler.app.con.execute("INSERT INTO department_section_access VALUES('sales','[\"sellbird\"]')")
        self.handler.app.con.commit()
        self.me["b24_user_id"]=9
        self.handler.app.config=dict(mode="live",bitrix24={"webhook":"https://example.test/"},
                                     employees=[self.me])
        self.handler.command="POST"
        self.handler.headers["Origin"]="http://127.0.0.1:18155"
        self.handler.headers["Content-Type"]="application/json"
        self.ws=fixture()
        self.addCleanup(self.ws.close)

    def call(self,action,data=None,status=200):
        h=self.handler
        encoded=json.dumps(data or {}).encode()
        h.rfile=BytesIO(encoded)
        del h.headers["Content-Length"]
        h.headers["Content-Length"]=str(len(encoded))
        h.send_json.reset_mock()
        sellbird_panel.serve(h,urlparse(self.prefix+"/api/kpi-letters/"+action))
        args=h.send_json.call_args.args
        self.assertEqual(args[1] if len(args)>1 else 200,status,args[0].get("error"))
        return args[0]

    def test_scoped_save_render_and_batch_never_dispatch(self):
        with patch("app.sellbird_desk.workspace",side_effect=lambda panel,req:store.execute(self.ws,req)), \
                patch.object(sellbird_profiles,"sender_for") as mailbox:
            self.call("template-save",template(scope="common"),403)
            self.call("template-save",template())
            info=self.call("library")
            self.assertFalse(info["manager"])
            self.assertEqual(len(info["templates"]),1)
            rows=[dict(email="customer@example.test",company="Север")]
            out=self.call("preview",dict(spec=template(),rows=rows))["rows"]
            self.assertEqual(out[0]["body"],template()["body"])
            del out[0]["index"]
            stored=self.call("create",{"rows":out})["rows"][0]
            self.assertEqual(stored["state"],"created")
            self.assertEqual(self.call("create",{"rows":out})["rows"][0]["state"],"duplicate")
            self.call("create",{"rows":[dict(out[0],status="sent")]},400)
            self.call("dispatch",{},403)
            self.call("update",dict(id=stored["id"],revision="yy",row=dict(out[0],letterId="54")),409)
            self.assertEqual(len(self.call("pending")["items"]),1)
            mailbox.assert_not_called()
            self.panel.connect.assert_not_called()

    def test_no_forged_draft_metadata_and_no_unconfirmed_remote_write(self):
        p=Portal()
        with patch("app.sellbird_desk.workspace",side_effect=lambda panel,req:store.execute(self.ws,req)), \
                patch("app.sellbird_bitrix.Bitrix24",return_value=p):
            r=dict(email="a@example.test",company="Завод",subject="Тема",body="Текст",intro="В PDF",
                   document="494",companyId="10",contactId="20")
            self.call("create",{"rows":[dict(r,letterId="33")]},400)
            key=self.call("create",{"rows":[r]})["rows"][0]["id"]
            self.assertEqual(self.call("one",{"id":key})["letterId"],"")
            self.call("confirm",{"ticket":"forged","confirmed":True},409)
            diff=self.call("compare",{"direction":"push","id":key})
            self.assertEqual(len(p.writes()),0)
            self.call("confirm",{"ticket":diff["ticket"],"confirmed":True})
            self.assertEqual(len(p.writes()),1)
            self.assertEqual(self.call("one",{"id":key})["letterId"],"35")

    def test_endpoint_denies_unscoped_mutations_and_rechecks_after_loading(self):
        self.call("library")
        self.handler.command="DELETE"
        self.call("template-remove",{},405)
        self.handler.command="POST"
        self.call("library",{"login":"someone"},400)
        def revoke(panel,req):
            self.me["login"]="second"
            return {"items":[{"name":"Private"}]}
        with patch("app.sellbird_desk.workspace",side_effect=revoke):
            result=self.call("directory",{},403)
            self.assertNotIn("Private",str(result))

    def test_outbox_adds_bulk_workflow_alongside_manual_compose(self):
        raw=b'<html><head></head><body><div id="outbox-banner"></div></body></html>'
        page=sellbird_panel.mounted_content("/",raw,self.prefix,drafts_only=True).decode()
        self.assertIn('id="personal-draft"',page)
        self.assertNotIn('id="personal-dispatch"',page)
        self.assertIn('data-sbl-open="compose"',page)
        self.assertIn('data-sbl-open="library"',page)
        self.assertIn('data-sbl-open="exchange"',page)
        self.assertIn('sellbird-letters.js',page)
        self.assertIn('sellbird-letters.css',page)

    def test_browser_revalidates_just_the_changed_editor_asset(self):
        import tempfile
        import re
        from pathlib import Path
        raw=b'<head></head><body><div id="outbox-banner"></div></body>'
        def paths():
            page=sellbird_panel.mounted_content("/",raw,self.prefix,drafts_only=True).decode()
            return dict(re.findall(r'sellbird-letters\.(js|css)\?v=([^"]+)',page))
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/"sellbird-letters.css").write_text("body{}")
            script=root/"sellbird-letters.js"
            script.write_text("first()")
            with patch.object(sellbird_panel,"LETTER_ASSETS",root,create=True):
                before=paths()
                script.write_text("secondVersion()")
                after=paths()
            self.assertNotEqual(before["js"],after["js"])
            self.assertEqual(before["css"],after["css"])

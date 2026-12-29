import gzip
import io
import json
import tempfile
from pathlib import Path
from contextlib import closing
import sqlite3
import unittest
from email.message import Message
from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlparse

from app import sellbird_panel, sellbird_profiles, sellbird_session


class SellbirdAccessTests(unittest.TestCase):
    def setUp(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.execute("CREATE TABLE department_section_access(department TEXT, sections TEXT)")
        con.execute("INSERT INTO department_section_access VALUES ('sales', '[]')")
        con.row_factory = sqlite3.Row
        con.execute("CREATE TABLE employees(login TEXT PRIMARY KEY, sellbird_workspace TEXT, sellbird_mail_revision TEXT)")
        con.execute("INSERT INTO employees(login) VALUES ('first'),('second')")
        con.execute("CREATE TABLE workmail_accounts(login TEXT,mailbox TEXT,revision TEXT)")
        self.me = {"login":"first", "name":"First", "role":"employee", "department":"sales"}
        headers = Message()
        headers["Host"] = "127.0.0.1:18155"
        self.handler = SimpleNamespace(
            command="GET", client_address=("127.0.0.1", 9876), headers=headers,
            server=SimpleNamespace(server_address=("127.0.0.1", 18155)),
            app=SimpleNamespace(config={"mode": "demo"}, lock=RLock(), con=con,
                                session_user=lambda _: self.me),
            token=lambda: "test-session", send_json=Mock(), send_header=Mock(),
            send_response=Mock(), end_headers=Mock(), wfile=io.BytesIO())
        self.panel = Mock()
        self.panel.port = 5556
        self.prefix = "/sellbird/" + sellbird_profiles.workspace_key(con, "first")
        self.factory = patch.object(sellbird_profiles, "personal_panel", return_value=self.panel)
        self.factory.start()
        self.addCleanup(self.factory.stop)

    def test_bookmark_and_api_check_department_before_contacting_service(self):
        for path in ("/sellbird/", self.prefix + "/api/stats"):
            sellbird_panel.serve(self.handler, urlparse(path))
            self.assertEqual(self.handler.send_json.call_args.args[1], 403)
        self.panel.connect.assert_not_called()

    def prepare_writer(self, payload):
        self.handler.app.config = {"mode": "live", "sellbird_drafts_only": True}
        self.handler.app.con.execute("UPDATE department_section_access SET sections='[\"sellbird\"]'")
        self.handler.command = "POST"
        self.handler.headers["Origin"] = "http://127.0.0.1:18155"
        self.handler.headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
        self.handler.rfile = io.BytesIO(data)
        self.handler.headers["Content-Length"] = str(len(data))
        self.panel.credential.return_value = "pane-credential"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        resp = conn.getresponse.return_value
        resp.status = 200
        resp.read.return_value = b'{"subject":"Test","body":"Test"}'
        resp.getheader.return_value = None
        return conn

    def test_personal_writer_is_scoped_and_has_no_mailbox_or_dispatch_access(self):
        prompt = {"brief":"Срок отгрузки"}
        conn = self.prepare_writer(prompt)
        self.handler.headers["X-KPI-Transport"] = "untrusted"
        self.handler.headers["Authorization"] = "untrusted"
        with patch.object(sellbird_profiles, "sender_for") as mailbox:
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/suggest"))
        mailbox.assert_not_called()
        conn.request.assert_called_once_with("POST", "/api/personal/suggest", json.dumps(prompt).encode(),
                                             {"Content-Type":"application/json", "Origin":"http://127.0.0.1:5556",
                                              "Authorization":"Bearer pane-credential"})
        self.handler.send_response.assert_called_once_with(200)
        self.handler.send_header.assert_any_call("Cache-Control", "no-store")
        self.assertEqual(self.handler.wfile.getvalue(), b'{"subject":"Test","body":"Test"}')

    def test_writer_refuses_extraneous_input_before_contacting_service(self):
        self.prepare_writer({"brief":"test","to":"to@example.test"})
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/suggest"))
        self.assertEqual(self.handler.send_json.call_args.args[1], 400)
        self.panel.connect.assert_not_called()

    def test_writer_rechecks_role_after_waiting_for_the_model(self):
        conn = self.prepare_writer({"brief":"test"})

        def revoke():
            self.handler.app.con.execute("UPDATE department_section_access SET sections='[]'")
            return b'{"subject":"Only for original user","body":"Test"}'

        conn.getresponse.return_value.read.side_effect = revoke
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/suggest"))
        self.assertEqual(self.handler.send_json.call_args.args[1], 403)
        self.assertEqual(self.handler.send_json.call_args.args[0]["code"], "kpi_session_changed")
        self.assertEqual(self.handler.wfile.getvalue(), b"")

    def test_writer_blocks_a_switch_to_another_account_even_for_admins(self):
        conn = self.prepare_writer({"brief":"test"})

        def switch_user():
            self.me = {"login":"second", "role":"manager", "department":"sales"}
            return b'{"subject":"Only for original user","body":"Test"}'

        conn.getresponse.return_value.read.side_effect = switch_user
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/suggest"))
        self.assertEqual(self.handler.send_json.call_args.args[1], 403)
        self.assertEqual(self.handler.wfile.getvalue(), b"")

    def test_allowed_employee_uses_service_session_and_revocation_applies_immediately(self):
        self.handler.app.con.execute("UPDATE department_section_access SET sections='[\"sellbird\"]'")
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        self.panel.credential.return_value = "pane-credential"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"{}"
        conn.getresponse.return_value.getheader.return_value = None
        self.handler.headers["Authorization"] = "Bearer browser-value"
        self.handler.headers["Cookie"] = "kpi_session=test-session"
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/stats"))
        conn.request.assert_called_once_with("GET", "/api/stats", None, {"Authorization": "Bearer pane-credential"})
        self.handler.app.con.execute("UPDATE department_section_access SET sections='[]'")
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/stats"))
        self.assertEqual(self.handler.send_json.call_args.args[1], 403)
        self.panel.connect.assert_called_once()

    def test_manager_cannot_open_another_persons_workspace(self):
        self.me.update(login="second", role="manager")
        for method in ("GET", "POST"):
            self.handler.command = method
            self.handler.headers["Origin"] = "http://127.0.0.1:18155"
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/outbox"))
            self.assertEqual(self.handler.send_json.call_args.args[1], 403)
            self.assertEqual(self.handler.send_json.call_args.args[0].get("code"), "kpi_session_changed")
            del self.handler.headers["Origin"]
        self.panel.connect.assert_not_called()

    def test_expired_bookmark_returns_to_kpi_but_api_gets_unauthorized(self):
        self.me = None
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/"))
        self.handler.send_response.assert_called_once_with(303)
        self.handler.send_header.assert_any_call("Location", "/#sellbird")
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/outbox"))
        self.assertEqual(self.handler.send_json.call_args.args[1], 401)
        self.panel.connect.assert_not_called()

    def test_missing_invalid_or_shared_workspace_fails_closed(self):
        self.me["role"] = "manager"
        con = self.handler.app.con
        for key in ("invalid", "a" * 32, None):
            with self.subTest(key=key):
                if key:
                    con.execute("UPDATE employees SET sellbird_workspace=?", (key,))
                else:
                    con.execute("DELETE FROM employees WHERE login='first'")
                sellbird_panel.serve(self.handler, urlparse("/sellbird/"))
                self.handler.send_json.assert_called_once()
                self.assertEqual(self.handler.send_json.call_args.args[1], 502)
                self.handler.send_json.reset_mock()
        self.panel.connect.assert_not_called()

    def test_unavailable_panel_offers_retry_and_a_way_back(self):
        self.me["role"] = "manager"
        self.handler.headers["Accept"] = "text/html"
        self.panel.connect.side_effect = OSError("private diagnostic")
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/"))
        self.handler.send_response.assert_called_once_with(502)
        self.handler.send_header.assert_any_call("Cache-Control", "no-store")
        page = self.handler.wfile.getvalue().decode()
        self.assertIn('href="/sellbird/"', page)
        self.assertIn('href="/"', page)
        self.assertNotIn("private diagnostic", page)

    def test_service_errors_are_localized_without_exposing_owner_diagnostics(self):
        self.me["role"] = "manager"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        self.panel.credential.return_value = "pane-credential"
        conn.getresponse.return_value.status = 503
        conn.getresponse.return_value.read.return_value = b'{"detail":"private diagnostic"}'
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/outbox"))
        self.handler.send_json.assert_called_once()
        body, status = self.handler.send_json.call_args.args
        self.assertEqual(status, 502)
        self.assertIn("Sellbird", body["message"])
        self.assertNotIn("private diagnostic", str(body))
        self.assertFalse(self.handler.wfile.getvalue())

    def test_incomplete_service_startup_does_not_leak_a_python_error(self):
        panel = sellbird_profiles.PersonalPanel("demo", "a" * 32)
        with tempfile.TemporaryDirectory() as tmp:
            panel.data = Path(tmp)
            (panel.data / "dashboard.json").write_text("null")
            with self.assertRaises(sellbird_session.PanelUnavailable):
                panel._open()

    def test_invalid_delegation_response_is_not_forwarded_to_the_dashboard(self):
        conn = Mock()
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"[]"
        with self.assertRaises(sellbird_session.PanelUnavailable):
            sellbird_session.PanelConnection._exchange(conn, "/api/pane/redeem", {})

    def test_mounted_dashboard_scopes_assets_and_removes_owner_sign_in(self):
        html = b'''<html lang="en"><script src="/static/auth.js"></script>
        <link href="/static/app.css"><script src="/static/ru.js"></script>
        <div id="lock-screen"><form><input id="lock-token"></form></div>
        <div class="frame" id="frame"><div id="outbox-banner"></div></div></html>'''
        page = sellbird_panel.mounted_content("/", html, self.prefix).decode()
        for name in ("auth.js", "ru.js", "app.css"):
            self.assertIn(f'"{self.prefix}/static/{name}"', page)
        self.assertIn('lang="ru"', page)
        self.assertNotIn("lock-token", page)
        self.assertIn('id="personal-draft"', page)
        css = sellbird_panel.mounted_content("/static/app.css", b"url(/static/mark.svg)", self.prefix)
        self.assertEqual(css, f"url({self.prefix}/static/mark.svg)".encode())

    def test_managed_settings_do_not_ask_for_mail_credentials(self):
        source = b'''<div id="settings" class="section"><input id="smtp-pass"></div>
        <!-- Controls --><div id="controls" class="section"></div>'''
        page = sellbird_panel.mounted_content("/", source, self.prefix).decode()
        self.assertNotIn("smtp-pass", page)
        self.assertIn("personal-settings", page)
        self.assertIn('id="controls"', page)

    def test_managed_mail_rejects_autopilot_but_allows_return_to_approval(self):
        self.me["role"] = "manager"
        self.handler.command = "POST"
        self.handler.headers["Origin"] = "http://127.0.0.1:18155"
        self.handler.headers["Content-Type"] = "application/json"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        self.panel.credential.return_value = "pane-credential"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"{}"
        conn.getresponse.return_value.getheader.return_value = None
        for mode in ("autopilot", "approval"):
            body = json.dumps({"mode":mode}).encode()
            self.handler.rfile = io.BytesIO(body)
            self.handler.headers["Content-Length"] = str(len(body))
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/sending-mode"))
            del self.handler.headers["Content-Length"]
            if mode == "autopilot":
                self.handler.send_json.assert_called_once()
                self.assertEqual(self.handler.send_json.call_args.args[1], 403)
                self.panel.connect.assert_not_called()
        self.assertEqual(conn.request.call_args.args[:3], ("POST", "/api/sending-mode", body))

    def test_static_script_is_compressed_without_allowing_shared_caching(self):
        from app.server import Handler
        self.me["role"] = "manager"
        self.handler.headers["Accept-Encoding"] = "gzip"
        self.handler.encode_body = lambda data: Handler.encode_body(self.handler, data)
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"// synthetic script\n" * 150
        conn.getresponse.return_value.getheader.return_value = None
        sellbird_panel.serve(self.handler, urlparse(self.prefix + "/static/ru.js"))
        self.handler.send_header.assert_any_call("Content-Encoding", "gzip")
        self.handler.send_header.assert_any_call("Cache-Control", "no-store")
        self.assertEqual(gzip.decompress(self.handler.wfile.getvalue()), b"// synthetic script\n" * 150)

    def test_navigation_to_public_entry_restarts_on_kpi_without_exposing_a_workspace(self):
        self.handler.app.config["mode"] = "live"
        self.handler.headers.replace_header("Host","kpi.transtehcom.ru")
        self.handler.headers["Sec-Fetch-Site"]="same-site"
        self.handler.headers["Sec-Fetch-Mode"]="navigate"
        self.handler.headers["Sec-Fetch-Dest"]="document"
        self.handler.headers["Origin"]="https://kpi.transtehcom.ru:8443"
        self.handler.app.session_user=Mock()
        sellbird_panel.serve(self.handler,urlparse("/sellbird/"))
        self.handler.send_response.assert_called_once_with(303)
        self.handler.send_header.assert_any_call("Location","https://kpi.transtehcom.ru/#sellbird")
        self.handler.app.session_user.assert_not_called()
        self.panel.connect.assert_not_called()
        for path in [self.prefix+"/", self.prefix+"/api/personal/account","/sellbird/?custom=1"]:
            self.handler.send_json.reset_mock()
            sellbird_panel.serve(self.handler,urlparse(path))
            self.assertEqual(self.handler.send_json.call_args.args[1],403)
        self.handler.command="POST"
        sellbird_panel.serve(self.handler,urlparse("/sellbird/"))
        self.assertEqual(self.handler.send_json.call_args.args[1],403)
        self.handler.app.session_user.assert_not_called()

    def test_dashboard_https_origins_match_the_requested_host(self):
        self.handler.app.config["mode"] = "live"
        self.me["role"] = "manager"
        self.handler.command = "POST"
        self.handler.headers["Origin"] = "https://kpi.transtehcom.ru"
        self.handler.headers["Sec-Fetch-Site"] = "same-origin"
        self.handler.headers["Content-Length"] = "2"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        self.panel.credential.return_value = "pane-credential"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"{}"
        conn.getresponse.return_value.getheader.return_value = None
        for host, origin, allowed in (
                ("kpi.transtehcom.ru", "https://kpi.transtehcom.ru", True),
                ("kpi.transtehcom.ru:443", "https://kpi.transtehcom.ru", True),
                ("kpi.transtehcom.ru:8443", "https://kpi.transtehcom.ru:8443", True),
                ("kpi.transtehcom.ru", "https://kpi.transtehcom.ru:8443", False),
                ("kpi.transtehcom.ru:8443", "https://kpi.transtehcom.ru", False),
                ("kpi.transtehcom.ru", "https://example.test", False)):
            with self.subTest(host=host, origin=origin):
                self.handler.send_json.reset_mock()
                conn.request.reset_mock()
                self.handler.rfile = io.BytesIO(b"{}")
                self.handler.headers.replace_header("Host", host)
                self.handler.headers.replace_header("Origin", origin)
                sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/draft"))
                if allowed:
                    self.handler.send_json.assert_not_called()
                    conn.request.assert_called_once()
                else:
                    conn.request.assert_not_called()
                    self.assertEqual(self.handler.send_json.call_args.args[1], 403)

    def test_live_launch_is_drafts_only_until_delivery_is_explicitly_configured(self):
        self.me["role"] = "manager"
        self.handler.app.config["mode"] = "live"
        self.handler.command = "POST"
        self.handler.headers["Origin"] = "http://127.0.0.1:18155"
        with patch.object(sellbird_profiles, "sender_for") as transport:
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/dispatch"))
            transport.assert_not_called()
        self.assertEqual(self.handler.send_json.call_args.args[1], 403)
        self.panel.connect.assert_not_called()

    def test_draft_only_mode_rejects_delivery_before_looking_up_transport(self):
        self.handler.app.config["sellbird_drafts_only"] = True
        self.me["role"] = "manager"
        self.handler.command = "POST"
        self.handler.headers["Origin"] = "http://127.0.0.1:18155"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        self.panel.credential.return_value = "pane-credential"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b"{}"
        conn.getresponse.return_value.getheader.return_value = None
        for action in ("personal/dispatch", "outbox/abc/approve", "outbox/abc/reject", "outbox/approve-all", "sellbird/start"):
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/" + action))
            self.handler.send_json.assert_called_once()
            self.assertEqual(self.handler.send_json.call_args.args[1], 403)
            self.handler.send_json.reset_mock()
        self.panel.connect.assert_not_called()
        for action in ("personal/draft", "outbox/abc/edit"):
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/" + action))
            self.assertEqual(conn.request.call_args.args[:2], ("POST", "/api/" + action))

    def test_draft_only_page_has_no_dispatch_button_and_normal_pilot_still_has_one(self):
        self.me["role"] = "manager"
        conn = Mock()
        self.panel.connect.return_value = conn, "instance"
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b'<html lang="en"><div id="outbox-banner"></div></html>'
        conn.getresponse.return_value.getheader.return_value = None
        for restricted in (True, False):
            self.handler.app.config["sellbird_drafts_only"] = restricted
            self.handler.wfile = io.BytesIO()
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/"))
            page = self.handler.wfile.getvalue().decode()
            self.assertEqual("personal-dispatch" in page, not restricted)
            self.assertEqual("Только черновики. Отправка отключена" in page, restricted)
            self.assertIn("personal-draft", page)

    def test_only_draft_mode_defaults_to_outbox_and_removes_skip_and_approval_shortcuts(self):
        source = b"""return raw || 'today';
        else if (k === 'a' && cur) { e.preventDefault(); outboxAct(cur.id, 'approve'); }
        else if (k === 'r' && cur) { e.preventDefault(); outboxAct(cur.id, 'reject'); }
        else if (k === 'e' && cur) { e.preventDefault(); deskEdit(cur.id); }"""
        self.assertEqual(sellbird_panel.mounted_content("/static/app.js", source, self.prefix), source)
        pilot = sellbird_panel.mounted_content("/static/app.js", source, self.prefix, drafts_only=True)
        self.assertIn(b"return raw || 'outbox'", pilot)
        self.assertNotIn(b"outboxAct", pilot)
        self.assertIn(b"deskEdit(cur.id)", pilot)

    def test_outbox_captions_target_the_editor_and_log_only(self):
        source = b"""case 'outbox_edited': return 'You edited a draft';
        <h2>What ' + escHtml(agentName()) + ' did here</h2>
        <textarea id="desk-body" class="desk-edit-body" aria-label="Email">
        <input aria-label="Email">"""
        script = sellbird_panel.mounted_content("/static/app.js", source, self.prefix).decode()
        self.assertIn("Вы отредактировали черновик", script)
        self.assertIn("История действий", script)
        self.assertIn('aria-label="Текст письма"', script)
        self.assertIn('<input aria-label="Email">', script)
        self.assertEqual(sellbird_panel.mounted_content("/api/outbox", source, self.prefix), source)

    def test_recreated_employee_gets_new_workspace(self):
        con = self.handler.app.con
        old_key = sellbird_profiles.workspace_key(con, "first")
        self.assertEqual(old_key, sellbird_profiles.workspace_key(con, "first"))
        con.execute("DELETE FROM employees WHERE login='first'")
        con.execute("INSERT INTO employees(login) VALUES ('first')")
        self.assertNotEqual(old_key, sellbird_profiles.workspace_key(con, "first"))

    def test_inbox_uses_session_owner_even_if_another_login_is_requested(self):
        app = self.handler.app
        self.me["role"] = "manager"
        with tempfile.TemporaryDirectory() as tmp:
            app.config["database_path"] = str(Path(tmp) / "kpi.sqlite")
            app.config["employees"] = []
            app.check_password = lambda *_: False
            for login in ("first", "second"):
                owner = {"login":login, "mailbox":login + "@example.test"}
                app.con.execute("INSERT INTO workmail_accounts VALUES (?,?,?)", (login, owner["mailbox"], login))
                with closing(sellbird_panel.workmail.connect(app.config, owner)) as db:
                    db.execute("INSERT INTO messages VALUES (?,?)", (login, json.dumps({"direction":"in","subject":login})))
                    db.commit()
            sellbird_panel.serve(self.handler, urlparse(self.prefix + "/api/personal/inbox?login=second"))
            rows = self.handler.send_json.call_args.args[0]["messages"]
            self.assertEqual([r["subject"] for r in rows], ["first"])

    def test_only_current_mailbox_grant_can_send(self):
        app = self.handler.app
        app.config = {"mode":"demo", "sellbird_external_mail":True, "employees":[]}
        app.check_password = lambda *_: False
        self.assertTrue(sellbird_profiles.sender_for(app, self.me)["preview"])
        app.con.execute("INSERT INTO workmail_accounts VALUES ('first','first@example.test','rev1')")
        self.assertFalse(sellbird_profiles.sender_for(app, self.me)["address"])
        app.con.execute("UPDATE employees SET sellbird_mail_revision='rev1' WHERE login='first'")
        with patch.object(sellbird_profiles.mail_credentials, "credential", return_value="sample") as cred:
            self.assertNotIn("password", sellbird_profiles.sender_for(app, self.me))
            cred.assert_not_called()
            self.assertEqual(sellbird_profiles.sender_for(app, self.me, password=True)["address"], "first@example.test")
            app.con.execute("UPDATE workmail_accounts SET revision='rev2'")
            self.assertFalse(sellbird_profiles.sender_for(app, self.me, password=True)["address"])
            self.assertEqual(cred.call_count, 1)



if __name__ == "__main__":
    unittest.main()

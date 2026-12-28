"""Проверки ответов API на локальной базе без внешних подключений."""
import io
import time
import unittest
from http.client import HTTPMessage
from unittest.mock import patch
from urllib.parse import urlparse

from app import section_access, sync
from app.common import connect, db_lock
from app.server import App, Handler, set_password


class DashboardAccessTest(unittest.TestCase):
    def setUp(self):
        app = self.app = App.__new__(App)
        app.con, app.lock, app.login_fails = connect(":memory:"), db_lock(), {}
        self.addCleanup(app.con.close)
        self.viewer = dict(login="one", name="One", department="ОП", position="a", visible=True)
        app.config = {"mode": "demo", "employees": [
            self.viewer, dict(self.viewer, login="two", position="b"),
            dict(self.viewer, login="hidden", position="c", visible=False),
            dict(self.viewer, login="other", department="ОС", position="d"),
            dict(login="boss", name="Boss", role="manager")]}
        app.rules = {"positions": {key: dict(title=key, department="ОП", salary=100 + i, kpi_bonus=10,
                                             items=[dict(title="Rule", weight=1)])
                                   for i, key in enumerate("abcd")}}
        self.handler = Handler.__new__(Handler)
        self.handler.app = app
        self.handler.client_address = ("127.0.0.1", 1)
        self.handler.headers = HTTPMessage()
        self.handler.headers["Cookie"] = "kpi_session=" + app.new_session("one")

    def get(self, endpoint):
        response = self.handler.api_response("GET", "/api/" + endpoint, {"all": "1"})
        self.assertEqual(response.code, 200)
        return response.data

    def test_positions_follow_authorized_kpi_cards(self):
        self.assertEqual(set(self.get("bootstrap")["positions"]), {"a"})
        self.viewer["view_dept_kpi"] = True
        positions = self.get("bootstrap")["positions"]
        self.assertEqual(set(positions), {"a", "b"})
        self.assertEqual(positions["b"]["items"][0]["title"], "Rule")
        self.assertEqual(positions["b"]["salary"], 101)
        self.assertEqual(set(self.app.bootstrap(self.app.user("boss"))["positions"]), set("abcd"))

    def test_closed_kpi_has_no_rules_or_direct_access(self):
        self.viewer["view_dept_kpi"] = True
        section_access.save(self.app.con, "ОП", [], {"ОП"})
        self.assertEqual(self.handler.api_response("GET", "/api/employee", {"login": "two"}).code, 403)
        self.assertEqual(self.get("bootstrap")["positions"], {})

    def test_sync_details_are_admin_only(self):
        self.app.con.execute("INSERT INTO sync_log (started,finished,status,message) VALUES (1,2,'error','internal')")
        with patch.dict(sync._progress, step="internal"):
            status = self.get("sync")
            for data in (status, self.get("bootstrap")):
                self.assertEqual(data["last_sync"]["status"], "error")
                self.assertEqual(data["last_sync"]["id"], 1)
                self.assertNotIn("internal", str(data))
            self.handler.headers.replace_header("Cookie", "kpi_session=" + self.app.new_session("boss"))
            self.assertEqual(self.get("sync")["step"], "internal")
            self.assertEqual(self.get("bootstrap")["last_sync"]["message"], "internal")

    def test_journal_only_for_administrators_and_not_returned_to_passive_polling(self):
        for i in range(24):
            self.app.con.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (?,?,?,?)",
                                 (str(i),str(i+1),"ok" if i==23 else "error",f"step {i}"))
        self.app.con.commit()
        def journal():
            return self.handler.api_response("GET","/api/sync",{"journal":"1"})
        self.assertEqual(journal().code,403)
        self.handler.headers.replace_header("Cookie","kpi_session="+self.app.new_session("boss"))
        self.assertNotIn("history",self.get("sync"))
        self.assertNotIn("current_log",self.get("sync"))
        with patch("app.sync.start_background",side_effect=AssertionError("unexpected refresh")):
            reply=journal()
            self.assertEqual(reply.code,200)
            result=reply.data
            self.assertEqual([x["id"] for x in result["history"]],list(range(24,4,-1)))
            self.assertEqual(result["last_sync"],result["history"][0])
            self.assertEqual(result["history"][1]["message"],"step 22")
            self.assertEqual(result["current_log"],"")
        self.handler.headers=HTTPMessage()
        self.assertEqual(journal().code,401)

    def test_journal_protects_access_links_and_tracks_only_the_current_run(self):
        self.handler.headers.replace_header("Cookie","kpi_session="+self.app.new_session("boss"))
        self.app.con.execute("INSERT INTO sync_log(started,finished,status,message) VALUES (1,2,'error',?)",
            ("Ошибка Битрикс24: https://example.test/rest/123/private-path/lead\nToken=private-token",))
        self.app.con.commit()
        def journal():
            return self.handler.api_response("GET","/api/sync",{"journal":"1"}).data
        self.assertNotIn("private-",str(journal()))
        self.assertNotIn("private-",str(self.get("bootstrap")))
        self.assertNotIn("private-",str(self.get("sync")))
        def generation(con,config):
            current=journal()
            self.assertTrue(current["running"])
            self.assertEqual(current["step"],"Подготовка")
            self.assertEqual(current["current_log"],"Подготовка")
            self.assertEqual(current["history"][0]["id"],1)
            return {"company":2}
        with patch("app.sync.employees.apply"),patch("app.sync.demo.generate",side_effect=generation):
            sync.run(self.app.con,self.app.config,force_demo=True)
        result=journal()
        self.assertFalse(result["running"])
        self.assertEqual(result["current_log"],"")
        self.assertIn("company 2",result["history"][0]["message"])
        self.assertEqual(result["history"][1]["id"],1)

    def test_password_reset_revokes_only_target_sessions(self):
        second = self.app.new_session("one")
        other = self.app.new_session("two")
        set_password(self.app.con, "one", "changed")
        self.assertIsNone(self.app.session_user(second))
        self.assertEqual(self.handler.api_response("GET", "/api/bootstrap", {}).code, 401)
        self.assertEqual(self.app.session_user(other)["login"], "two")

    def test_old_login_failures_are_discarded_across_users(self):
        now = time.monotonic()
        self.app.login_fails = {"old": [now - 3600], "active": [now] * 10}
        self.assertTrue(self.app.login_blocked("active"))
        self.assertNotIn("old", self.app.login_fails)

    def test_operations_filter_only_exposes_display_fields(self):
        section_access.save(self.app.con, "ОП", ["metrics"], {"ОП"})
        self.viewer["absences"] = [{"reason": "internal"}]
        self.assertEqual(self.get("operations")["employees"], [{"login": "one", "name": "One"}])

    def test_disabled_listening_hides_analysis_feedback_and_rechecks(self):
        con = self.app.con
        con.execute("INSERT INTO call_records (id,emp,dt) VALUES ('r','one','2026-12-01')")
        con.execute("""INSERT INTO call_analysis (id,result) VALUES ('r','{"summary":"internal"}')""")
        con.execute("""INSERT INTO call_feedback (record,author,comment,criteria) VALUES ('r','one','internal','[]')""")
        con.execute("""INSERT INTO call_feedback_rechecks (id,record,author,revision,feedback)
                       VALUES ('check','r','one',1,'{"comment":"internal"}')""")
        allowed = self.get("calls")["calls"][0]
        self.assertEqual(allowed["feedback"][0]["rechecks"][0]["source_comment"], "internal")
        self.app.config["call_records"] = {"listen_own": False}
        row = self.get("calls")["calls"][0]
        self.assertFalse(row["can_listen"])
        self.assertIsNone(row["analysis"])
        self.assertEqual(row["feedback"], [])

    def test_internal_error_is_not_in_response(self):
        with patch.object(self.app, "bootstrap", side_effect=RuntimeError("internal")):
            response = self.handler.api_response("GET", "/api/bootstrap", {})
        self.assertEqual(response.code, 500)
        self.assertNotIn("internal", response.data["error"])

    def post(self, lengths, content_type="application/json", path="/api/logout", data=b"{}", chunked=False):
        h = self.handler
        h.path, h.rfile, h.headers = path, io.BytesIO(data), HTTPMessage()
        for value in lengths:
            h.headers["Content-Length"] = value
        h.headers["Content-Type"] = content_type
        if chunked:
            h.headers["Transfer-Encoding"] = "chunked"
        return h.api_response("POST", urlparse(path).path, {}).code

    def test_malformed_lengths_are_rejected(self):
        for lengths in (["-1"], ["2", "2"], ["not-a-number"], ["+2"], ["3"]):
            with self.subTest(lengths=lengths):
                self.assertEqual(self.post(lengths), 400)
        self.assertEqual(self.post(["2"], chunked=True), 400)
        self.assertEqual(self.post([]), 411)

    def test_json_media_type_must_match_exactly(self):
        self.assertEqual(self.post(["2"], "application/jsonp"), 415)
        self.assertEqual(self.post(["2"], "Application/JSON; charset=UTF-8"), 200)

    def test_large_bodies_only_allowed_for_uploads(self):
        self.assertEqual(self.post(["1048577"]), 413)
        self.assertEqual(self.post(["4097"], path="/api/staff/workmail"), 413)
        for path in ("/api/gpt-upload", "/api/gpt-voice", "/api/help"):
            self.assertEqual(self.post(["14000001"], path=path), 413)
            # Body is valid. An anonymous upload must reach authentication.
            self.assertEqual(self.post(["14000000"], path=path, data=b"{}" + b" " * 13999998), 401)

    def test_path_parameters_preserve_body_limits(self):
        for path, size, expected in (("/api/staff/workmail", 4097, 413), ("/api/gpt-upload", 14000000, 401),
                                     ("/api/gpt-voice", 14000000, 401), ("/api/help", 14000000, 401)):
            with self.subTest(path=path):
                data = b"{}" + b" " * (size - 2)
                self.assertEqual(self.post([str(size)], path=path + ";v=1?key=value", data=data), expected)

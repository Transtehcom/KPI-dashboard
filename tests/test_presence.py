"""Status projection, session lifetime and privacy for the staff directory."""
from http.client import HTTPMessage
import unittest
from unittest.mock import patch

from app import common, employees, section_access, server


class StaffPresenceTest(unittest.TestCase):
    def setUp(self):
        self.db = common.connect(":memory:")
        self.addCleanup(self.db.close)
        cfg = {"mode":"demo", "employees":[
            dict(login="admin", name="Администратор", role="manager"),
            dict(login="lead", name="Руководитель", role="employee", department="ОП"),
            dict(login="one", name="Сотрудник", role="employee", department="ОП"),
            dict(login="other", name="Другой отдел", role="employee", department="ОС"),
            dict(login="none", name="Без отдела", role="employee")]}
        self.app = server.App(config=cfg, con=self.db)
        self.db.execute("UPDATE employees SET listen_dept=1 WHERE login IN ('lead','none')")
        self.db.execute("UPDATE employees SET view_dept_kpi=1 WHERE login='other'")
        self.db.commit()
        self.reload()
        self.tokens = {login:self.app.new_session(login) for login in ('admin','lead','other','none')}

    def reload(self):
        employees.apply(self.db, self.app.config, self.app.rules)

    def call(self, as_user, path="/api/staff", data=None, code=200, token=None):
        h = server.Handler.__new__(server.Handler)
        h.app, h.path, h.headers = self.app, path, HTTPMessage()
        h.client_address = ("127.0.0.1",1)
        if as_user or token:
            h.headers['Cookie'] = "kpi_session="+(token or self.tokens[as_user])
        h.body = lambda:data
        r = h.api_response("POST" if data is not None else "GET", path, {})
        self.assertEqual(r.code, code, r.data.get("error"))
        return r.data

    def rows(self, viewer):
        return {r['name']:r for r in self.call(viewer)["employees"]}

    def pulse(self, viewer, **kw):
        return self.call(viewer, "/api/presence", {"staff":True}, **kw)

    def test_rights_are_applied_on_server_for_both_directory_and_live_updates(self):
        admin = self.rows("admin")
        self.assertTrue(all('presence' in row for row in admin.values()))
        self.assertTrue(admin["Руководитель"]["presence"]["online"])
        first = admin["Сотрудник"]["presence"]
        self.assertIsNone(first["last_seen"])
        self.assertIsNone(first["last_login"])
        self.assertFalse(first["online"])
        lead = self.rows("lead")
        self.assertEqual({name for name,r in lead.items() if 'presence' in r},{"Руководитель","Сотрудник"})
        self.assertFalse(any("login" in r for r in lead.values()))
        users = self.pulse("lead")["presence"]
        self.assertEqual(set(users),{r["presence"]["id"] for r in lead.values() if "presence" in r})
        self.assertNotIn(admin["Другой отдел"]["presence"]["id"],users)
        for who in ("other","one","none"):
            if who not in self.tokens:
                self.tokens[who]=self.app.new_session(who)
            self.assertFalse(any('presence' in r for r in self.rows(who).values()))
            self.assertNotIn("presence",self.pulse(who))
        self.assertNotIn("presence", self.call("admin","/api/presence",{}))
        self.assertNotIn("presence", str(self.call("other","/api/bootstrap")))
        self.pulse(None,code=401)
        self.call("one","/api/presence",{"login":"admin"},400)

    def test_expiry_seen_login_multiple_sessions_and_logout(self):
        def read():
            return self.rows("admin")["Сотрудник"]["presence"]
        with patch("app.presence.now",return_value=1800000000):
            self.tokens["one"] = self.app.new_session("one")
            first = read()
            self.assertTrue(first["online"])
            self.assertEqual(first["last_login"],first["last_seen"])
            self.assertEqual(first["last_login"],1800000000)
        with patch("app.presence.now",return_value=1800000030):
            self.pulse("one")
            seen = read()
            self.assertEqual(seen["last_login"],first["last_login"])
            self.assertEqual(seen["last_seen"],1800000030)
        with patch("app.presence.now",return_value=1800000121):
            self.assertFalse(read()["online"])
            self.assertEqual(read()["last_seen"],seen["last_seen"])
            self.pulse("one")
            second = self.app.new_session("one")
            self.call("one","/api/logout",{},token=second)
            self.assertTrue(read()["online"])
            self.call("one","/api/logout",{})
            self.assertFalse(read()["online"])
            self.pulse("one",code=401)
            self.assertEqual(read()["last_login"],1800000121)

    def test_revoke_permission_department_and_session_immediately(self):
        self.tokens["one"]=self.app.new_session("one")
        self.assertTrue(self.rows("lead")["Сотрудник"]["presence"]["online"])
        self.db.execute("UPDATE sessions SET expires='2000-01-01' WHERE login='one'")
        self.assertFalse(self.rows("lead")["Сотрудник"]["presence"]["online"])
        self.tokens["one"]=self.app.new_session("one")
        server.set_password(self.db,"one","fake-new-secret")
        self.assertFalse(self.rows("lead")["Сотрудник"]["presence"]["online"])
        self.db.execute("UPDATE employees SET department='ОС' WHERE login='one'")
        self.reload()
        self.assertNotIn("presence",self.rows("lead")["Сотрудник"])
        self.db.execute("UPDATE employees SET listen_dept=0 WHERE login='lead'")
        self.reload()
        self.assertNotIn("presence",self.pulse("lead"))
        self.db.execute("UPDATE employees SET listen_dept=1 WHERE login='lead'")
        self.reload()
        section_access.save(self.db,"ОП",["calls"],{"ОП"})
        self.call("lead",code=403)
        self.assertNotIn("presence",self.pulse("lead"))

    def test_preexisting_sessions_get_seen_time_without_guessing_login(self):
        self.db.execute("INSERT INTO sessions VALUES('existing','one','2999-01-01')")
        self.pulse("one",token="existing")
        record = self.rows("admin")['Сотрудник']['presence']
        self.assertTrue(record['online'])
        self.assertIsNone(record['last_login'])
        self.assertTrue(record['last_seen'])
        employees.delete(self.db,"one","admin")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM employee_presence WHERE login='one'").fetchone()[0],0)

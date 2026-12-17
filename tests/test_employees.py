"""Тесты раздела «Сотрудники». Запуск из папки kpi-dashboard: python -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import employees  # noqa: E402
from app.common import connect, load_rules  # noqa: E402
from app.engine import Engine  # noqa: E402
from app.gpt_assistant import GPTAssistant  # noqa: E402
from app.server import hash_password  # noqa: E402

CONFIG_EMPLOYEES = [
    {"login": "boss", "name": "Руководитель", "role": "manager"},
    {"login": "pm", "name": "Пётр Менеджеров", "position": "pm", "role": "employee", "b24_user_id": 56,
     "onec_manager": "Менеджеров Пётр Петрович", "absences": [{"from": "2026-06-01", "to": "2026-06-30"}]},
]


def form(**kw):
    data = {"login": "new", "name": "Новый Сотрудник", "department": "ОС", "title": "Специалист",
            "position": "supply", "b24_user_id": "https://portal.bitrix24.ru/company/personal/user/90/",
            "onec_manager": "Сотрудник Новый Иванович", "visible": True, "admin": False, "password": "secret1"}
    data.update(kw)
    return data


class EmployeesTest(unittest.TestCase):
    def setUp(self):
        self.con = connect(":memory:")
        self.addCleanup(self.con.close)
        self.rules = load_rules()
        self.config = {"employees": [dict(e) for e in CONFIG_EMPLOYEES]}
        employees.apply(self.con, self.config, self.rules)

    def save(self, is_new=True, me="boss", **kw):
        return employees.save(self.con, self.rules, form(**kw), me, is_new, hash_password)

    def test_import_from_config_keeps_roles_and_absences(self):
        by = {e["login"]: e for e in self.config["employees"]}
        self.assertEqual(by["boss"]["role"], "manager")
        self.assertFalse(by["boss"]["visible"])
        self.assertTrue(by["pm"]["visible"])
        self.assertEqual(by["pm"]["absences"][0]["from"], "2026-06-01")
        self.assertEqual(by["pm"]["title"], self.rules["positions"]["pm"]["title"])
        self.assertEqual([e["login"] for e in Engine(self.con, self.rules, self.config).employees()], ["pm"])

    def test_public_directory_has_only_names_departments_titles_and_profile_links(self):
        config = {"bitrix24": {"webhook": "https://crm.example.test/rest/1/secret/"}}
        directory = employees.directory(self.con, self.rules, config)
        self.assertEqual(set(directory), {"employees"})
        self.assertEqual(len(directory["employees"]), 2)
        for row in directory["employees"]:
            self.assertEqual(set(row), {"name", "department", "title", "url"})
        self.assertEqual(directory["employees"][1]["url"], "https://crm.example.test/company/personal/user/56/")
        self.assertIsNone(directory["employees"][0]["url"])

    def test_create_parses_b24_link_and_sets_password(self):
        self.save()
        employees.apply(self.con, self.config, self.rules)
        new = next(e for e in self.config["employees"] if e["login"] == "new")
        self.assertEqual(new["b24_user_id"], 90)
        self.assertEqual(new["position"], "supply")
        self.assertTrue(self.con.execute("SELECT 1 FROM users WHERE login='new'").fetchone())
        self.assertIn("new", [e["login"] for e in Engine(self.con, self.rules, self.config).employees()])

    def test_listen_department_right_is_saved(self):
        self.save(listen_dept=True)
        by = {e["login"]: e for e in employees.apply(self.con, self.config, self.rules)}
        self.assertTrue(by["new"]["listen_dept"])
        self.assertFalse(by["pm"]["listen_dept"])
        employees.save(self.con, self.rules, form(listen_dept=False, password=""), "boss", False, hash_password)
        row = next(e for e in employees.listing(self.con, self.rules)["employees"] if e["login"] == "new")
        self.assertIs(row["listen_dept"], False)

    def test_validation(self):
        bad = [dict(login="Bad Login"), dict(name=""), dict(position="nope"), dict(password="123"), dict(b24_user_id="не ссылка"), dict(login="pm"), dict(b24_user_id="56")]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(employees.EmployeeError):
                self.save(**kw)

    def test_employee_without_kpi_is_listed_but_not_calculated(self):
        self.save(position="", title="Стажёр")
        employees.apply(self.con, self.config, self.rules)
        engine = Engine(self.con, self.rules, self.config)
        self.assertNotIn("new", [e["login"] for e in engine.employees()])
        from app.server import App
        app = App.__new__(App)  # без подключения к рабочей базе: нужны только config и rules
        app.config, app.rules, app.con, app.engine = self.config, self.rules, self.con, engine
        manager_boot = app.bootstrap(app.user("boss"))
        boot = {e["login"]: e for e in manager_boot["employees"]}
        self.assertEqual([e["login"] for e in manager_boot["home_employees"]],
                         [e["login"] for e in employees.listing(self.con,self.rules)["employees"]])
        self.assertNotIn("home_employees", app.bootstrap(app.user("pm")))
        self.assertIsNone(boot["new"]["position"])
        self.assertEqual(boot["new"]["position_title"], "Стажёр")
        self.assertEqual(boot["new"]["department_title"], self.rules["departments"]["ОС"])
        self.assertNotIn("boss", boot)  # закрытый

    def test_absences_saved_validated_and_kept_when_not_sent(self):
        periods = [{"from": "2026-11-10", "to": "2026-11-12", "kind": "sick", "reason": "  ОРВИ "},
                   {"from": "2026-11-02", "to": "", "kind": "leave"}]
        self.save(absences=periods)
        row = next(e for e in employees.listing(self.con, self.rules)["employees"] if e["login"] == "new")
        self.assertEqual(row["absences"], [{"from": "2026-11-02", "to": "2026-11-02", "kind": "leave"},
                                           {"from": "2026-11-10", "to": "2026-11-12", "kind": "sick", "reason": "ОРВИ"}])
        data = form(is_new=False, password="")
        data.pop("absences", None)
        employees.save(self.con, self.rules, data, "boss", False, hash_password)  # форма без отсутствий — не трогать
        row = next(e for e in employees.listing(self.con, self.rules)["employees"] if e["login"] == "new")
        self.assertEqual(len(row["absences"]), 2)
        for bad in ([{"from": "2026-11-10", "to": "2026-11-01", "kind": "sick"}], [{"from": "", "kind": "sick"}],
                    [{"from": "2026-11-10", "to": "2026-11-11", "kind": "other"}], "не список"):
            with self.subTest(bad=bad), self.assertRaises(employees.EmployeeError):
                self.save(is_new=False, password="", absences=bad)

    def test_update_keeps_password_when_empty_and_protects_last_admin(self):
        self.save()
        before = self.con.execute("SELECT pwd_hash FROM users WHERE login='new'").fetchone()[0]
        self.save(is_new=False, title="Старший специалист", password="")
        self.assertEqual(self.con.execute("SELECT pwd_hash FROM users WHERE login='new'").fetchone()[0], before)
        with self.assertRaises(employees.EmployeeError):  # снять права с самого себя
            employees.save(self.con, self.rules, form(login="boss", position="", visible=False, admin=False, password=""),
                           "boss", False, hash_password)
        with self.assertRaises(employees.EmployeeError):  # удалить самого себя
            employees.delete(self.con, "boss", "boss")

    def test_delete_removes_login_and_sessions(self):
        self.save()
        self.con.execute("INSERT INTO sessions VALUES ('t', 'new', '2999-01-01')")
        employees.delete(self.con, "new", "boss")
        self.assertFalse(self.con.execute("SELECT 1 FROM users WHERE login='new'").fetchone())
        self.assertFalse(self.con.execute("SELECT 1 FROM sessions WHERE login='new'").fetchone())
        employees.apply(self.con, self.config, self.rules)
        self.assertNotIn("new", [e["login"] for e in self.config["employees"]])
        with self.assertRaises(employees.EmployeeError):
            self.save(login=" NEW ")

    def test_former_admin_chat_prevents_legacy_login_reuse(self):
        self.save(admin=True)
        employees.apply(self.con, self.config, self.rules)
        gpt = GPTAssistant(self.con, self.config, self.rules)
        chat = gpt.create_chat("new")
        self.save(is_new=False, admin=True, name="Изменённое имя")
        gpt.check_chat("new", chat["id"])
        # Удаление в старой версии оставляло только историю.
        self.con.execute("DELETE FROM employees WHERE login='new'")
        self.con.execute("DELETE FROM users WHERE login='new'")
        self.con.execute("UPDATE gpt_chats SET owner='New' WHERE id=?", (chat["id"],))
        with self.assertRaises(employees.EmployeeError):
            self.save(admin=True, name="Другой администратор")
        self.assertTrue(self.con.execute("SELECT 1 FROM gpt_chats WHERE id=?", (chat["id"],)).fetchone())

    def test_archived_calls_prevent_legacy_login_reuse(self):
        self.con.execute("INSERT INTO call_records(id,emp) VALUES ('old','new')")
        with self.assertRaises(employees.EmployeeError):
            self.save()

    def test_external_author_name_is_not_a_login(self):
        self.con.execute("CREATE TABLE external_data(author TEXT, owner TEXT)")
        self.con.execute("INSERT INTO external_data VALUES ('new','new')")
        self.assertEqual(self.save(), "new")

    def test_archived_help_request_prevents_legacy_login_reuse(self):
        self.con.execute("INSERT INTO help_deliveries(sender,request_id,digest,recipient) VALUES ('new','r','d',1)")
        with self.assertRaises(employees.EmployeeError):
            self.save()


if __name__ == "__main__":
    unittest.main()

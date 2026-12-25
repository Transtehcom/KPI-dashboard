"""Live profiles keep HR and marketing data outside the sales and supply imports."""
import unittest
from app import employees
from app.common import connect, db_lock, load_rules
from app.engine import Engine
from app.server import App


class DraftProfileTest(unittest.TestCase):
    def setUp(self):
        app = self.app = App.__new__(App)
        app.con, app.lock = connect(":memory:"), db_lock()
        self.addCleanup(app.con.close)
        app.rules = load_rules()
        app.config = {"mode": "demo", "employees": [
            dict(login="boss", name="Администратор", role="manager"),
            dict(login="seller", name="Продажи", role="employee", position="pm", department="ОП")]}
        app.engine = Engine(app.con, app.rules, app.config)

    def test_hr_regulation_has_five_paid_items_only_from_the_effective_month(self):
        app = self.app
        profile = app.rules["positions"]["hr"]
        self.assertFalse(profile["draft"])
        self.assertEqual((profile["salary"],profile["kpi_bonus"]),(130000,10000))
        self.assertEqual([round(x["weight"]*100) for x in profile["items"]],[20,40,20,10,10])
        self.assertEqual(len({x["code"] for x in profile["items"]}),5)
        self.assertEqual([x["n"] for x in profile["items"]],list(range(1,6)))
        self.assertTrue(all(i["description"] and not i.get("draft_notes") for i in profile["items"]))
        self.assertNotIn("hr",{p["key"] for p in employees.listing(app.con,app.rules)["positions"] if p['draft']})
        self.assertIn("hr",app.bootstrap(app.user("boss"))["positions"])
        self.assertNotIn("hr",app.bootstrap(app.user("seller"))["positions"])
        app.config["employees"].append(dict(login="hr",name="HR",role="employee",position="hr",visible=True))
        before=app.engine.compute("hr","2026-10")
        self.assertTrue(before["draft"])
        self.assertEqual(before["payout"],0)
        self.assertFalse(app.engine.compute("hr","2026-12")["draft"])
        self.assertEqual(set(app.bootstrap(app.user("hr"))["positions"]),{"hr"})

    def test_marketing_effective_month_is_unchanged(self):
        app=self.app
        initial=app.engine.overview("2026-12")
        app.config["employees"].append(dict(login="mk",name="Marketing",role="employee",position="marketing",visible=True))
        self.assertEqual(app.engine.overview("2026-11")["totals"]["fund"],initial["totals"]["fund"])
        self.assertEqual(app.engine.overview("2026-12")["totals"]["fund"],initial["totals"]["fund"]+10000)

    def test_hr_and_marketing_are_not_enrolled_in_sales_import(self):
        from unittest.mock import patch
        from app import sync

        staff = [dict(login=role, name=role, position=role, role="employee") for role in ("pm", "hr", "marketing")]
        config = {"employees":staff, "mode":"live", "letters_sheet":{"url":"https://example.invalid/"}}
        with patch.object(sync, "fetch_letters", return_value=[]) as fetch:
            sync.run(self.app.con, config)
        self.assertEqual([e["login"] for e in fetch.call_args.args[1]], ["pm"])
        self.assertEqual({e["position"] for e in config["employees"]}, {"pm", "hr", "marketing"})

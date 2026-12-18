"""HR remains a draft. Marketing has a separate source and an effective month."""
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

    def test_six_unscored_items_with_sources_gaps_and_questions(self):
        for role, weights in (("hr", [20, 20, 20, 20, 10, 10]),):
            with self.subTest(role=role):
                profile = self.app.rules["positions"][role]
                self.assertTrue(profile["draft"])
                self.assertIsNone(profile["salary"])
                self.assertIsNone(profile["kpi_bonus"])
                self.app.config["employees"].append(dict(name=role, login=role, role="employee", position=role,
                                                         department=profile["department"], visible=True))
                card = self.app.engine.compute(role, "2026-12")
                self.assertTrue(card["draft"])
                self.assertEqual((card["payout"], card["kpi_bonus"], card["met_count"]), (0, 0, 0))
                self.assertEqual([round(x["weight"]*100) for x in card["items"]], weights)
                self.assertEqual(len({x["code"] for x in card["items"]}), 6)
                for x in card["items"]:
                    self.assertEqual((x["status"], x["pct"], x["amount"], x["components"]), ("draft", None, 0, []))
                    note = x["draft_notes"]
                    for key in ("source", "manual", "gap"):
                        self.assertTrue(note[key].strip())
                    self.assertTrue(note["questions"])
                    self.assertTrue(all(q.endswith("?") for q in note["questions"]))
                allowed = self.app.bootstrap(self.app.user(role))["positions"]
                self.assertEqual(set(allowed), {role})
                self.assertEqual([i["draft_notes"] for i in allowed[role]["items"]],
                                 [i["draft_notes"] for i in card["items"]])

    def test_drafts_selectable_before_assignment_and_do_not_affect_team(self):
        app = self.app
        before = app.engine.overview("2026-12")
        options = {p["key"] for p in employees.listing(app.con, app.rules)["positions"] if p['draft']}
        self.assertIn("hr", options)
        self.assertNotIn("marketing", options)
        self.assertTrue(options <= set(app.bootstrap(app.user("boss"))["positions"]))
        self.assertFalse(options & set(app.bootstrap(app.user("seller"))["positions"]))
        app.config["employees"].append(dict(login="hr", name="HR", role="employee", position="hr", visible=True))
        after = app.engine.overview("2026-12")
        self.assertEqual(before["totals"], after["totals"])
        self.assertEqual(before["alerts"], after["alerts"])
        self.assertEqual({g["position"] for g in after["groups"]}, {"pm","hr"})
        app.config["employees"].append(dict(login="mk", name="Marketing", role="employee", position="marketing", visible=True))
        self.assertEqual(app.engine.overview("2026-11")["totals"]["fund"], before["totals"]["fund"])
        self.assertEqual(app.engine.overview("2026-12")["totals"]["fund"], before["totals"]["fund"] + 10000)

    def test_hr_and_marketing_are_not_enrolled_in_sales_import(self):
        from unittest.mock import patch
        from app import sync

        staff = [dict(login=role, name=role, position=role, role="employee") for role in ("pm", "hr", "marketing")]
        config = {"employees":staff, "mode":"live", "letters_sheet":{"url":"https://example.invalid/"}}
        with patch.object(sync, "fetch_letters", return_value=[]) as fetch:
            sync.run(self.app.con, config)
        self.assertEqual([e["login"] for e in fetch.call_args.args[1]], ["pm"])
        self.assertEqual({e["position"] for e in config["employees"]}, {"pm", "hr", "marketing"})

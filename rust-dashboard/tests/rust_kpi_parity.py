"""Differential checks against the unchanged Python implementation.

Build the library first with cargo build --offline --locked --lib, then run
python -B tests/rust_kpi_parity.py. No production config or database is used.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

DASHBOARD = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(DASHBOARD), str(DASHBOARD.parent)]

from app import demo, employees
from app.common import connect, load_json, load_rules, month_add
from app.engine import Engine
from app.server import App

TODAY = dt.date(2026, 12, 16)
LIB_NAME = {"win32": "ttk_dashboard.dll", "darwin": "libttk_dashboard.dylib"}.get(
    sys.platform, "libttk_dashboard.so"
)
LIBRARY = Path(os.environ.get("TTK_KPI_LIBRARY", DASHBOARD / "target" / "debug" / LIB_NAME))


def app_shell(con, config, rules):
    # The stock reporting methods only need the engine. Avoid starting services
    # or importing the demo roster into a real employee registry.
    app = App.__new__(App)
    app.con, app.config, app.rules = con, config, rules
    app.engine = Engine(con, rules, config)
    return app


def test_config(rules):
    return {
        "mode": "demo",
        "employees": [
            {"login": code, "position": code, "role": "employee", "visible": True,
             "name": "Профиль " + code, "b24_user_id": n + 1}
            for n, code in enumerate(rules["positions"])
        ],
        "holidays": ["2026-11-04", "2026-12-31"],
        "workdays": ["2026-12-12"],
    }


class ScoreParity(unittest.TestCase):
    maxDiff = 1000

    def setUp(self):
        self.con = connect(":memory:")
        self.addCleanup(self.con.close)
        self.rules = load_rules()
        self.cfg = test_config(self.rules)
        self.clock = self.enterContext(patch("app.engine.today", return_value=TODAY))
        self.old = app_shell(self.con, self.cfg, self.rules)
        self.new = app_shell(self.con, self.cfg, self.rules)
        self.assertIsNotNone(importlib.util.find_spec("score_bridge"), "missing KPI adapter")
        import score_bridge
        score_bridge.install(self.new, LIBRARY)

    def test_equal_cards_for_all_positions_across_rule_revisions(self):
        for login in self.rules["positions"]:
            for month in ("2026-09", "2026-10", "2026-11", "2026-12", "2027-01"):
                with self.subTest(login=login, month=month):
                    self.assertEqual(self.new.engine.compute(login, month), self.old.engine.compute(login, month))

    def test_install_is_idempotent(self):
        import score_bridge
        installed = self.new.engine
        score_bridge.install(self.new, LIBRARY)
        self.assertIs(self.new.engine, installed)
        self.assertIsNot(type(installed), Engine)

    def test_annual_and_rolling_trends_stay_independent(self):
        for login in ("pm", "supply", "hr", "marketing"):
            for year in ("2025", "2026", "2027"):
                with self.subTest(login=login, year=year):
                    self.assertEqual(self.new.engine.year_trend(login, year), self.old.engine.year_trend(login, year))
            self.assertEqual(self.new.engine.trend(login, "2026-03"), self.old.engine.trend(login, "2026-03"))
        self.clock.return_value = dt.date(2026, 9, 15)
        self.assertEqual(self.new.engine.year_trend("pm", "2026"), self.old.engine.year_trend("pm", "2026"))

    def test_full_absence_and_non_excused_days(self):
        self.cfg["employees"][0]["absences"] = [
            {"from": "2026-12-01", "to": "2026-12-31", "kind": "leave"},
            {"from": "2026-11-04", "to": "2026-11-05", "kind": "truancy"}
        ]
        for month in ("2026-11", "2026-12"):
            self.assertEqual(self.new.overview(month), self.old.overview(month))
            self.assertEqual(self.new.employee("hr", month), self.old.employee("hr", month))

    def test_input_edits_reload_rules_and_visibility_and_never_mutate_cached_cards(self):
        first = self.new.employee("pm", "2026-12")
        first["items"].clear()
        self.assertTrue(self.new.employee("pm", "2026-12")["items"])
        before = self.new.overview("2026-12")
        self.rules["positions"]["pm"]["kpi_bonus"] += 125
        changed = self.new.overview("2026-12")
        self.assertEqual(changed["totals"]["fund"], before["totals"]["fund"] + 125)
        self.new.engine.employee("pm")["visible"] = False
        self.assertEqual(self.new.overview("2026-12"), self.old.engine.overview("2026-12"))

    def test_manual_review_undo_and_rollback_invalidate_cached_months(self):
        self.con.execute("INSERT INTO tenders_1c(id,emp,dt,doc,status) VALUES(?,?,?,?,?)",
                         ("id","tender","2026-12-03","T1","Отклонён"))
        self.con.commit()
        month, login = "2026-12", "tender"
        def item(app):
            return next(i for i in app.employee(login, month)["items"] if i["code"] == "tender_operations")
        original = item(self.new)
        self.assertEqual(original, item(self.old))
        self.con.execute("INSERT INTO kpi_decisions VALUES(?,?,?,?,?,?,?,?)",
                         (login,month,"tender_operations","tenders","id",0,"manager","2026-12-15"))
        changed = item(self.new)
        self.assertNotEqual(changed, original)
        self.assertEqual(changed, item(self.old))
        self.con.rollback()
        self.assertEqual(item(self.new), original)

    def test_partial_rollback_does_not_leave_uncommitted_scores_in_cache(self):
        self.con.execute("INSERT INTO tenders_1c(id,emp,dt,doc,status) VALUES "
                         "('r','tender','2026-12-01','T1','Отклонён')")
        self.con.commit()
        def score():
            return self.new.engine.summary("tender", "2026-12")
        original = score()
        self.con.execute("BEGIN")
        self.con.execute("SAVEPOINT edit")
        self.con.execute("INSERT INTO kpi_decisions VALUES "
                         "('tender','2026-12','tender_operations','tenders','r',1,'mgr','2026-12-15')")
        self.assertNotEqual(score(), original)
        self.con.execute("ROLLBACK TO edit")
        self.assertTrue(self.con.in_transaction)
        self.assertEqual(score(), original)

    def test_calendar_replacement_refreshes_monthly_targets(self):
        first = self.new.employee("pm", "2026-12")
        self.cfg["holidays"] = ["2026-12-01", "2026-12-31"]
        second = self.new.employee("pm", "2026-12")
        self.assertEqual(second["working_days"], first["working_days"] - 1)
        expected = app_shell(self.con, self.cfg, self.rules).employee("pm", "2026-12")
        self.assertEqual(second, expected)

    def test_other_database_connection_invalidates_summary_and_overview(self):
        # A second connection writes to a shared in-memory store only.
        import sqlite3
        import uuid
        url = f"file:metrics-{uuid.uuid4()}?mode=memory&cache=shared"
        reader = sqlite3.connect(url, uri=True)
        self.addCleanup(reader.close)
        reader.row_factory = sqlite3.Row
        writer = sqlite3.connect(url, uri=True)
        self.addCleanup(writer.close)
        self.con.backup(reader)
        import score_bridge
        view = app_shell(reader, self.cfg, self.rules)
        score_bridge.install(view, LIBRARY)
        before = view.overview("2026-12")
        local_changes = reader.total_changes
        writer.execute("INSERT INTO tenders_1c(id,emp,dt,doc,status) VALUES "
                       "('r','tender','2026-12-01','T1','Отклонён')")
        writer.commit()
        self.assertEqual(reader.total_changes, local_changes)
        self.assertNotEqual(view.overview("2026-12"), before)
        self.assertEqual(view.overview("2026-12"), Engine(reader, self.rules, self.cfg).overview("2026-12"))

    def test_demo_matches_every_overview_card_and_year_after_filters_change(self):
        config = load_json("config.example.json")
        with patch("app.demo.today",return_value=TODAY), patch("app.demo.current_month",return_value="2026-12"):
            demo.generate(self.con, config)
        import score_bridge
        old = app_shell(self.con, config, self.rules)
        new = app_shell(self.con, config, self.rules)
        score_bridge.install(new, LIBRARY)
        for month in ("2026-12","2026-10","2026-09","2026-11"):
            self.assertEqual(new.overview(month), old.overview(month))
        for employee in old.engine.employees():
            login = employee["login"]
            with self.subTest(position=employee["position"]):
                self.assertEqual(new.employee(login,"2026-12"), old.employee(login,"2026-12"))
                self.assertEqual(new.engine.year_trend(login,"2026"), old.engine.year_trend(login,"2026"))


@unittest.skipUnless(os.environ.get("TTK_KPI_CHECK_SNAPSHOT") == "1", "optional detached snapshot comparison")
class DetachedReports(unittest.TestCase):
    """Compare every field without printing the private reference responses."""

    def test_complete_cards_summaries_and_graphs(self):
        import sqlite3
        import score_bridge
        root = DASHBOARD.parent / "data" / "private-rust"
        cfg = json.loads((root / "snapshot.json").read_text(encoding="utf-8-sig"))
        self.assertTrue(cfg.get("test_snapshot") == 1)
        uri = (root / "dashboard.sqlite").as_uri() + "?mode=ro&immutable=1"
        db = sqlite3.connect(uri, uri=True)
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        captured = db.execute("SELECT captured_at FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
        self.assertTrue(captured == cfg.get("captured_at"))
        rules = load_rules()
        employees.apply(db, cfg, rules)
        old, new = app_shell(db, cfg, rules), app_shell(db, cfg, rules)
        score_bridge.install(new, LIBRARY)
        today = dt.date.fromisoformat(captured[:10])
        self.enterContext(patch("app.engine.today", return_value=today))
        year = int(captured[:4])
        months = [month_add(f"{year}-01", delta) for delta in range(-1, 13)]
        people = old.engine.employees()
        self.assertTrue(people)
        count = 0

        def verify(section, left, right):
            nonlocal count
            count += 1
            if left != right:
                self.fail(f"Mismatch in {section}, comparison {count}")

        for month in months:
            verify("overview", old.overview(month), new.overview(month))
        for person in people:
            login = person["login"]
            for y in range(year - 1, year + 2):
                verify("year", old.engine.year_trend(login, str(y)), new.engine.year_trend(login, str(y)))
            for month in months:
                verify("summary", old.engine.summary(login, month), new.engine.summary(login, month))
                verify("card", old.employee(login, month), new.employee(login, month))
                verify("trend", old.engine.trend(login, month), new.engine.trend(login, month))
        self.assertEqual(count, len(months) + len(people) * (3 + 3 * len(months)))
        self.assertEqual(db.total_changes, 0)
        print(f"Detached KPI comparison: {count} matches")


if __name__ == "__main__":
    unittest.main()

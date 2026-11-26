import sqlite3
import unittest
from unittest.mock import Mock, patch

from app import crm_supply_trial as trial


class SupplyTrialTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.addCleanup(self.con.close)
        self.con.row_factory = sqlite3.Row
        trial.schema(self.con)
        self.cfg = {"onec": {"base_url": "http://test/base"}, "bitrix24": {"webhook": "https://crm.invalid/rest/"}}
        self.request = {"Number": "З-1", trial.PARENT: "parent", "ДокументОснования_Type":
                        "StandardODATA." + trial.DOCUMENTS["kp"], "Менеджер_Key": "person",
                        "СтатусЗаявки": "Поступила", "ТаблицаТовары": [], "Комментарий": ""}
        self.card = {"ID": 123, "CATEGORY_ID": 5, "STAGE_ID": trial.PREPARED}
        self.choice = self.patch("candidate", return_value=(
            "kp", {"Ref_Key": "parent", "Менеджер_Key": "person"}, "request", 123))
        self.patch("read_one", return_value=self.request)
        self.patch("supplier_refs", return_value=([], []))
        self.api = Mock()
        self.api.call.side_effect = lambda *args: {"result": self.card.copy()}
        self.writes = []
        def update(api, method, fields, deal):
            self.assertEqual((method, deal), ("crm.item.update", 123))
            self.writes.append(fields.copy())
            self.card.update({("STAGE_ID" if k == "stageId" else k): v for k, v in fields.items()})
        self.update = self.patch("write_item", side_effect=update)

    def patch(self, name, **kwargs):
        p = patch.object(trial, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def tick(self):
        return trial.tick(self.con, self.cfg, self.api, Mock())

    def test_empty_request_then_independent_enrichment_and_no_second_deal(self):
        self.tick()
        self.assertEqual(self.writes, [{"stageId": trial.CALCULATED}])
        self.request.update(СтатусЗаявки="ВРаботе", Комментарий="Первая строка\nВторая строка")
        self.tick()
        self.assertEqual(self.writes[-1], {trial.COMMENT: self.request["Комментарий"]})
        self.patch("gross_cost", return_value="5546926.98")
        self.patch("supplier_refs", return_value=(["CO_7"], ["На сверке"]))
        self.request["Комментарий"] = ""
        self.tick()
        self.assertEqual(self.writes[-1], {trial.COST: "5546926.98", trial.SUPPLIERS: ["CO_7"]})
        self.tick()
        self.choice.assert_called_once()
        self.assertEqual(len(self.writes), 3)

    def test_request_already_in_work_does_not_move(self):
        self.request["СтатусЗаявки"] = "ВРаботе"
        self.tick()
        self.assertFalse(self.writes)
        self.assertIsNone(self.con.execute("SELECT * FROM trial").fetchone())

    def test_lost_move_response_is_reconciled_without_moving_again(self):
        def lost(*args):
            self.card["STAGE_ID"] = trial.CALCULATED
            raise TimeoutError()
        self.update.side_effect = lost
        with self.assertRaises(TimeoutError):
            self.tick()
        self.tick()
        self.assertEqual(self.update.call_count, 1)
        self.assertEqual(self.con.execute("SELECT moved FROM trial").fetchone()[0], 1)

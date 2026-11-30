import sqlite3
import unittest
from unittest.mock import Mock, patch
from app.crm_exchange_preview import LOGISTICS
from app.crm_exchange_watch import CARD_KEYS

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
                        "СтатусЗаявки": "Отработана", "ТаблицаТовары": [], "Комментарий": ""}
        self.card = {"ID": 123, "CATEGORY_ID": 5, "STAGE_ID": trial.PREPARED}
        self.choice = Mock(return_value=(
            "kp", {"Ref_Key": "parent", "Менеджер_Key": "person"}, "00000000-0000-0000-0000-000000000001", 123))
        self.transport = self.patch("_pages", return_value=[])
        self.patch("read_one", return_value=self.request)
        self.patch("supplier_refs", return_value=([], []))
        self.api = Mock()
        self.api.call.side_effect = lambda *args: {"result": self.card.copy()}
        self.writes = []
        def update(api, method, fields, deal):
            self.assertEqual((method, deal), ("crm.item.update", 123))
            self.writes.append(fields.copy())
            self.card.update({CARD_KEYS.get(k, k): v for k, v in fields.items()})
        self.update = self.patch("write_item", side_effect=update)

    def patch(self, name, **kwargs):
        p = patch.object(trial, name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def tick(self):
        with patch.object(trial, "candidate", self.choice):
            return trial.tick(self.con, self.cfg, self.api, Mock())

    def test_candidate_selects_processed_request_for_its_parent(self):
        self.api.list_all.return_value = [self.card]
        self.patch("read_links", return_value={})
        self.patch("load_snapshot")
        for kind in ("kp", "tender"):
            with self.subTest(kind=kind):
                root = {"Ref_Key": "parent", trial.MANAGER[kind]: "person", "Number": "123", "Date": "2026-11-25"}
                self.card.update(TITLE="123", **{trial.NUMBER: "123"})
                header = {**self.request, "ДокументОснования_Type": "StandardODATA." + trial.DOCUMENTS[kind],
                          "Date": root["Date"]}
                self.patch("_pages", return_value=[{**header, "Ref_Key": "1", "СтатусЗаявки": "Поступила"},
                                                   {**header, "Ref_Key": "2", trial.PARENT: "other"},
                                                   {**header, "Ref_Key": "3"}])
                self.patch("read_one", return_value=root)
                self.patch("plan_matches", return_value=[(kind, root, "Связать", [self.card], "")])
                self.assertEqual(trial.candidate(self.cfg, self.api, Mock()), (kind, root, "3", 123))

    def test_empty_request_then_independent_enrichment_and_no_second_deal(self):
        self.tick()
        self.assertEqual(self.writes, [{"stageId": trial.CALCULATED}])
        self.request.update(СтатусЗаявки="ВРаботе", Комментарий="Первая строка\n\nВторая строка")
        self.tick()
        self.assertNotIn(trial.COMMENT, self.card)
        self.request["СтатусЗаявки"] = "Отработана"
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

    def test_suppliers_are_added_only_from_processed_request(self):
        suppliers = self.patch("supplier_refs", return_value=(["CO_2443", "CO_3656"], []))
        self.request["СтатусЗаявки"] = "ВРаботе"
        self.tick()
        suppliers.assert_not_called()
        self.request["СтатусЗаявки"] = "Отработана"
        self.tick()
        self.assertEqual(self.card[trial.SUPPLIERS], ["CO_2443", "CO_3656"])
        self.request["СтатусЗаявки"] = "ВРаботе"
        suppliers.return_value = (["CO_7"], [])
        self.tick()
        suppliers.assert_called_once()
        self.assertEqual(self.card[trial.SUPPLIERS], ["CO_2443", "CO_3656"])

    def test_cost_uses_processed_request_net_total_times_1_22(self):
        for amounts, expected in [([123774.33], "151004.68"), ([130796.56], "159571.80"),
                                  ([10.02, 0, 20.02], "36.65")]:
            with self.subTest(amounts=amounts):
                self.request["ТаблицаТовары"] = [{"СуммаТекущегоПоставщика": a} for a in amounts]
                self.tick()
                self.assertEqual(self.card.get(trial.COST), expected)
        self.request.update(СтатусЗаявки="ВРаботе", ТаблицаТовары=[{"СуммаТекущегоПоставщика": 9000}])
        self.tick()
        self.assertEqual(self.card[trial.COST], "36.65")

    def test_status_rechecked_before_move(self):
        for status in ("Поступила", "ВРаботе", "Отменена"):
            with self.subTest(status=status):
                self.request["СтатусЗаявки"] = status
                self.tick()
                self.assertFalse(self.writes)
                self.assertIsNone(self.con.execute("SELECT * FROM trial").fetchone())

    def test_logistics_requires_processed_transport_with_both_typed_parents(self):
        self.tick()
        transport = {"Статус": "Отработана", "ДокументОснование": "parent",
                     "РезультатыРасчета": [{"СтоимостьСНДС": 50000, "Флаг": True},
                                           {"СтоимостьСНДС": 420000, "Флаг": False}],
                     "ДокументОснование_Type": self.request["ДокументОснования_Type"],
                     "ДокументОснование2": self.choice.return_value[2],
                     "ДокументОснование2_Type": "StandardODATA." + trial.DOCUMENTS["supply"]}
        for change in ({"Статус": "Поступила"}, {"Статус": "ВРаботе"}, {"ДокументОснование": "другое КП"},
                       {"ДокументОснование2": "другая заявка"}, {"ДокументОснование2": None},
                       {"ДокументОснование_Type": "StandardODATA." + trial.DOCUMENTS["tender"]}):
            self.transport.return_value = [{**transport, **change}]
            self.tick()
            self.assertEqual(self.card["STAGE_ID"], trial.CALCULATED)
            self.assertNotIn(LOGISTICS, self.card)
        self.transport.return_value = [transport]
        self.tick()
        self.tick()
        self.assertEqual(self.writes, [{"stageId": trial.CALCULATED}, {LOGISTICS: "50000.00"},
                                      {"stageId": "C5:EXECUTING"}])
        transport["РезультатыРасчета"][1]["Флаг"] = True
        self.tick()
        self.assertEqual(self.card[LOGISTICS], "470000.00")
        self.card[LOGISTICS] = "480000.00"
        self.tick()
        self.assertEqual(self.card[LOGISTICS], "480000.00")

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

    def test_active_kp_or_tender_moves_directly_from_logistics_to_submitted(self):
        self.tick()
        for kind in ("kp", "tender"):
            with self.subTest(kind=kind):
                self.request["ДокументОснования_Type"] = "StandardODATA." + trial.DOCUMENTS[kind]
                with self.con:
                    self.con.execute("UPDATE trial SET kind=?", (kind,))
                root = {"Статус": "Черновик"}
                def read(onec, entity, ref, columns=None):
                    if entity == trial.DOCUMENTS["supply"]:
                        return self.request
                    self.assertEqual((entity, ref), (trial.DOCUMENTS[kind], "parent"))
                    self.assertIn("Статус", columns.split(","))
                    return root
                with patch.object(trial, "read_one", side_effect=read):
                    self.card["STAGE_ID"] = trial.LOGISTICS_CALCULATED
                    self.tick()
                    self.assertEqual(self.card["STAGE_ID"], trial.LOGISTICS_CALCULATED)
                    root["Статус"] = "Действует"
                    self.writes.clear()
                    self.tick()
                    self.tick()
                    self.assertEqual(self.writes, [{"stageId": "C5:UC_39RB33"}])
                    if kind == "tender":
                        root["Товары"] = [{"СуммаСНДС": 311}, {"СуммаСНДС": 500, "Отменено": True}]
                        self.tick()
                        self.tick()
                        self.assertEqual(len(self.writes), 2)
                        self.assertEqual(self.writes[-1], {"opportunity": "311.00", "currencyId": "RUB",
                                                           "isManualOpportunity": "Y"})
                    self.card["STAGE_ID"] = "C5:UC_JMQI3Q"
                    self.tick()
                    self.assertEqual(self.card["STAGE_ID"], "C5:UC_JMQI3Q")

    def test_priced_draft_then_active_offer(self):
        self.tick()
        for kind, status in (("kp", "Черновик"), ("kp", "Подготавливается"), ("tender", "Черновик")):
            with self.subTest(kind=kind, status=status):
                with self.con:
                    self.con.execute("UPDATE trial SET kind=?", (kind,))
                self.request["ДокументОснования_Type"] = "StandardODATA." + trial.DOCUMENTS[kind]
                root = {"Статус": status, "СуммаДокумента": 0, "Товары": [{"СуммаСНДС": 0}]}
                def read(onec, entity, ref, columns=None):
                    if entity == trial.DOCUMENTS["supply"]:
                        return self.request
                    return {k: root[k] for k in columns.split(",") if k in root}
                with patch.object(trial, "read_one", side_effect=read):
                    self.card["STAGE_ID"] = trial.LOGISTICS_CALCULATED
                    self.card["OPPORTUNITY"] = 0
                    self.writes.clear()
                    self.tick()
                    self.assertFalse(self.writes)
                    if kind == "kp":
                        root["СуммаДокумента"] = 2417375.10
                    else:
                        root["Товары"][0]["СуммаСНДС"] = 2416.94
                    self.tick()
                    self.tick()
                    self.assertEqual(self.writes, [{"stageId": "C5:FINAL_INVOICE", "currencyId": "RUB",
                                                    "opportunity": "2417375.10" if kind == "kp" else "2416.94",
                                                    "isManualOpportunity": "Y"}])
                    root["Статус"] = "Действует"
                    self.tick()
                    self.tick()
                    self.assertEqual(self.writes[-1], {"stageId": "C5:UC_39RB33"})
                    self.assertEqual(len(self.writes), 2)

    def test_transport_carrier_from_checked_rows_only(self):
        company = {"ID": "2657", "TITLE": "Деловые линии, ООО"}
        field = "UF_CRM_TTK_CARRIERS"
        settings = {"CONTACT": "Y"}
        def lookup(method, params):
            if method == "crm.deal.userfield.list":
                return [{"FIELD_NAME": field, "USER_TYPE_ID": "crm", "MULTIPLE": "Y", "SETTINGS": settings}]
            self.assertEqual(method, "crm.company.list")
            return [company, {"ID": "27", "TITLE": "Другая компания, ООО"}]
        self.api.list_all.side_effect = lookup
        rows = [{"ТранспортнаяКомпания": "ати", "Флаг": False},
                {"ТранспортнаяКомпания": "деловые линии", "Флаг": True},
                {"ТранспортнаяКомпания": "деловыелинии ", "Флаг": True}]
        transport = {"Статус": "Отработана", "ДокументОснование": "parent",
                     "ДокументОснование_Type": self.request["ДокументОснования_Type"],
                     "ДокументОснование2": self.choice.return_value[2],
                     "ДокументОснование2_Type": "StandardODATA." + trial.DOCUMENTS["supply"],
                     "РезультатыРасчета": rows}
        self.transport.return_value = [transport]
        self.assertIn("Перевозчик", self.tick())
        self.assertNotIn(field, self.card)
        settings["COMPANY"] = "Y"
        self.card[field] = ["C_23"]
        self.tick()
        self.assertEqual(self.card[field], ["C_23", "CO_2657"])
        rows.append({"ТранспортнаяКомпания": "Другая компания", "Флаг": True})
        self.tick()
        self.assertEqual(self.card[field], ["C_23", "CO_2657", "CO_27"])
        for line in rows:
            line["Флаг"] = False
        self.tick()
        self.assertEqual(self.card[field], ["C_23"])
        rows[1]["Флаг"] = True
        self.card[field] = ["C_23", "CO_99"]
        self.tick()
        self.assertEqual(self.card[field], ["C_23", "CO_99"])

    def test_logistics_comment_from_single_processed_transport(self):
        field = "UF_CRM_1791190267"
        comment = "Поставщик 1 — маршрут А\nПоставщик 2 — маршрут Б"
        transport = {"Статус": "Отработана", "Комментарий": comment, "ДокументОснование": "parent",
                     "ДокументОснование_Type": self.request["ДокументОснования_Type"],
                     "ДокументОснование2": self.choice.return_value[2],
                     "ДокументОснование2_Type": "StandardODATA." + trial.DOCUMENTS["supply"]}
        self.transport.return_value = [transport, {**transport, "Комментарий": "Другой расчёт"}]
        self.tick()
        self.assertNotIn(field, self.card)
        self.transport.return_value = [transport]
        self.tick()
        self.assertIn("Комментарий", self.transport.call_args.args[2]["$select"].split(","))
        self.assertEqual(self.card[field], comment)
        self.card[field] = "Правка сотрудника"
        transport["Комментарий"] = "Обновлено в 1С"
        self.tick()
        self.assertEqual(self.card[field], "Правка сотрудника")

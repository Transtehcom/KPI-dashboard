import unittest

from app.crm_exchange_preview import (
    match_document, logistics_total, proposed_fields, NUMBER, NOTICE, STATUS, LOGISTICS,
)


class PreviewMatching(unittest.TestCase):
    def setUp(self):
        self.doc = dict(Number="00ЦБ-001077", Date="2026-11-13", crm_company_id=797, Клиент={"Description": "МОСОБЛЭНЕРГО"})
        self.deal = dict(ID="1082", TITLE="00ЦБ-001077 Защита", DATE_CREATE="2026-11-13",
                         COMPANY_ID="797", CATEGORY_ID="5")
        self.companies = {"797": "Мособлэнерго, АО"}

    def match(self, deals):
        return match_document(self.doc, deals, self.companies)[0]

    def test_kp_requires_unique_number_company_and_year(self):
        self.assertEqual(self.match([self.deal]), "Связать")
        for change in ({"DATE_CREATE": "2025-11-13"}, {"COMPANY_ID": "0"},
                       {NUMBER: "00ЦБ-001078"}, {"CATEGORY_ID": "0"}):
            self.assertEqual(self.match([{**self.deal, **change}]), "Проверить")
        self.assertEqual(self.match([self.deal, {**self.deal, "ID": "1083"}]), "Проверить")
        self.assertEqual(self.match([{**self.deal, "TITLE": "00ЦБ-0010779"}]), "Создать")

    def test_tender_title_fallback_and_conflicting_candidates(self):
        self.doc.update(Number="Т-000926", НомерИзвещения="2026/11/16-1706")
        candidate = {**self.deal, "TITLE": "Т926 ЛОТ № 2026/11/16-1706"}
        exact = {**candidate, NOTICE: self.doc["НомерИзвещения"]}
        self.assertEqual(self.match([candidate]), "Проверить")
        self.assertEqual(self.match([exact]), "Связать")
        self.assertEqual(self.match([exact, {**candidate, "ID": "2"}]), "Проверить")

    def test_unnumbered_company_deal_is_only_a_candidate(self):
        self.assertEqual(self.match([{**self.deal, "TITLE": "Пассивная защита"}]), "Проверить")

    def test_unselected_alternative_shipping_quotes(self):
        rows = [{"СтоимостьСНДС": 1250}, {"СтоимостьСНДС": 2000}]
        self.assertIsNone(logistics_total({"РезультатыРасчета": rows}))
        rows[1]["Флаг"] = True
        self.assertEqual(logistics_total({"РезультатыРасчета": rows}), 2000)

    def test_advanced_stage_and_existing_status_do_not_regress(self):
        fields = {key: {"title": key} for key in (NUMBER, LOGISTICS, "STAGE_ID")}
        fields[NUMBER]["type"] = "string"
        fields[STATUS] = {"title": "Статус", "type": "enumeration", "items": [{"VALUE": "Черновик", "ID": "413"}]}
        doc = {**self.doc, "Статус": "Черновик"}
        later = {**self.deal, "STAGE_ID": "C5:UC_39RB33", STATUS: "417"}
        changes, notes = proposed_fields("kp", doc, later, fields, set(fields))
        self.assertEqual(changes, [])
        self.assertTrue(notes)
        changes, _ = proposed_fields("kp", doc, {**later, "STAGE_ID": "C5:NEW", STATUS: None}, fields, set(fields))
        self.assertIn(("STAGE_ID", "Обработка заявки", "Заявка обработана"), changes)

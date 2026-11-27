import unittest
from unittest.mock import Mock

from app.crm_exchange_company import identify_companies


class CompanyMatchingTest(unittest.TestCase):
    def setUp(self):
        self.account = {"ИНН": "0277077282", "КПП": "027801001"}
        self.titles = {
            "1": "БГК, ООО", "2": "Уфимская ТЭЦ-2, филиал ООО БГК",
            "3": "Уфимская ТЭЦ-3, филиал ООО БГК", "4": "Кармановская ГРЭС, филиал ООО БГК",
            "5": "Уфимская ТЭЦ-30, филиал ООО БГК",
        }
        self.rows = [{"ENTITY_ID": i, "RQ_INN": self.account["ИНН"], "RQ_KPP": self.account["КПП"]}
                     for i in self.titles]
        self.api = Mock()
        self.api.list_all.side_effect = self.read

    def read(self, method, params):
        if method == "crm.requisite.list":
            self.assertEqual(params["filter"], {"ENTITY_TYPE_ID": 4, "@RQ_INN": ["0277077282"]})
            return self.rows
        self.assertEqual(method, "crm.company.list")
        return [{"ID": i, "TITLE": self.titles[i]} for i in params["filter"]["@ID"]]

    def select(self, kind, account, **fields):
        doc = {"Контрагент": account, **fields}
        identify_companies(self.api, [(kind, doc)], {})
        return doc["crm_company_id"]

    def test_deduplicate_requisites_and_filter_both_tax_identifiers(self):
        self.rows = [self.rows[0], self.rows[0], {**self.rows[1], "RQ_KPP": "027801002"},
                     {**self.rows[2], "RQ_INN": "0277077283"}]
        self.assertEqual(self.select("kp", self.account), 1)

    def test_kp_and_tender_use_their_own_comment_and_full_station_number(self):
        self.assertEqual(self.select("kp", self.account, Комментарий="КП для Уфимская ТЭЦ № 3"), 3)
        self.assertEqual(self.select("kp", self.account, Комментарий="Уфимская ТЭЦ-3. Доставку уточнить."), 3)
        self.assertEqual(self.select("tender", self.account, КомментарийВнутренний="уфимская тэц–30"), 5)
        self.assertEqual(self.select("tender", self.account, КомментарийВнутренний="Кармановская ГРЭС"), 4)
        self.assertIsNone(self.select("tender", self.account, Комментарий="Уфимская ТЭЦ-3"))

    def test_ambiguous_or_incidental_station_mentions(self):
        for text in ("", "Уфимская ТЭЦ", "Уфимская ТЭЦ-33", "Уфимская ТЭЦ-3 и Кармановская ГРЭС",
                     "Уфимская ТЭЦ-2 или 3", "не Уфимская ТЭЦ-3", "Доставка на Уфимская ТЭЦ-3",
                     "Уфимская ТЭЦ-3. Кармановская ГРЭС", "Уфимская ТЭЦ-3. Неизвестная ГРЭС"):
            with self.subTest(text=text):
                self.assertIsNone(self.select("kp", self.account, Комментарий=text))
        self.titles["4"] = self.titles["3"]
        self.assertIsNone(self.select("kp", self.account, Комментарий="Уфимская ТЭЦ-3"))

    def test_missing_or_unmatched_pair_never_falls_back_to_title(self):
        for account in ({}, {**self.account, "КПП": ""}, {**self.account, "КПП": "027801999"}):
            self.assertIsNone(self.select("kp", account, Комментарий="Уфимская ТЭЦ-3"))

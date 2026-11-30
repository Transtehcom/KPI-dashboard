import sqlite3
import unittest
from unittest.mock import Mock, patch

from app import crm_exchange_sync as sync
from app.crm_exchange_sync import linked_amounts
from app.crm_exchange_links import open_links
from app.crm_exchange_preview import NUMBER, PREPARED, SALE, STATUS, UNIT_COST, load_offer_vat_rates


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.con = open_links(":memory:")
        self.addCleanup(self.con.close)
        self.con.row_factory = sqlite3.Row
        self.cfg = {"onec": {"base_url": "http://test/base"}, "bitrix24": {"webhook": "https://demo.invalid/rest/"}}
        self.doc = {"Number": "КП-1", "Date": "2026-11-26", "Ref_Key": "new", "DeletionMark": False,
                    "Менеджер": {"Description": "Мерзлякова Анна Владимировна"}, "crm_company_id": 3,
                    "Клиент": {"Description": "Компания АО"}, "Статус": "Черновик"}
        self.users = [{"ID": "27", "ACTIVE": True, "LAST_NAME": "Мерзлякова", "NAME": "Анна",
                       "SECOND_NAME": "Владимировна"}]
        self.headers = {(kind, kind): {**self.doc, "Ref_Key": kind} for kind in ("kp", "tender")}
        self.start_patch("documents", return_value=self.headers)
        self.start_patch("linked_amounts", side_effect=lambda onec, kind, refs:
                         [(ref, self.headers[kind, ref]) for ref in refs])
        sync.initialize(self.con, self.cfg)
        self.headers["kp", "new"] = self.doc
        self.deals = []
        self.status_options = [{"VALUE": "Черновик", "ID": "413"}, {"VALUE": "Действует", "ID": "417"}]
        defs = {NUMBER: {"type": "string"}, STATUS: {"type": "enumeration", "items": self.status_options}, "STAGE_ID": {}}
        snap = ([("kp", self.doc)], {}, self.deals, {"3": "Компания АО"}, defs, {5: set(defs)}, "demo.invalid")
        self.start_patch("load_snapshot", return_value=snap)
        self.api = Mock()
        self.start_patch("Bitrix24", return_value=self.api)
        self.api.list_all.side_effect = self.find
        self.api.call.side_effect = self.call
        self.adds = self.updates = 0
        self.lost_reply = False

    def start_patch(self, attr, **kwargs):
        mock = patch.object(sync, attr, **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def find(self, method, params):
        if method == "user.get":
            return self.users
        filt = params["filter"]
        return [d.copy() for d in self.deals if all(
            str(value) == str(d.get(key.lstrip("="))) if not key.startswith("%")
            else str(value) in d.get(key[1:], "") for key, value in filt.items())]

    def call(self, method, params):
        if method == "crm.deal.get":
            return {"result": self.deals[0].copy()}
        if method == "crm.item.add":
            self.adds += 1
            self.deals.append({"ID": "44", "DATE_CREATE": self.doc["Date"]})
        else:
            self.assertEqual(method, "crm.item.update")
            self.updates += 1
        self.deals[0].update({sync.CARD_KEYS.get(k, k): v for k, v in params["fields"].items()})
        if "begindate" in params["fields"]:
            self.deals[0]["BEGINDATE"] = params["fields"]["begindate"] + "T00:00:00+03:00"
        if self.lost_reply:
            raise TimeoutError()
        return {"result": {"item": {"id": 44}}}

    def run_tick(self):
        return sync.tick(self.con, self.cfg)

    def test_amount_on_intake_and_later_updates_without_stage_change(self):
        self.doc["СуммаДокумента"] = "2417375.10"
        self.assertTrue(self.run_tick())
        card = self.deals[0]
        self.assertEqual((card["OPPORTUNITY"], card["CURRENCY_ID"]), ("2417375.10", "RUB"))
        card["CURRENCY_ID"] = "USD"
        self.assertTrue(self.run_tick())
        self.assertEqual(card["CURRENCY_ID"], "RUB")
        self.doc["СуммаДокумента"] = "3000000.18"
        self.assertTrue(self.run_tick())
        self.assertTrue(self.run_tick())
        self.doc["СуммаДокумента"] = 0
        self.assertTrue(self.run_tick())
        self.assertEqual((card["OPPORTUNITY"], self.updates, card["STAGE_ID"]), ("3000000.18", 2, PREPARED))

    def test_unit_prices_are_independent_of_gross_total_and_stage(self):
        self.doc["Товары"] = [{"Цена": 5740, "Количество": 41}]
        self.assertTrue(self.run_tick())
        card = self.deals[0]
        self.assertEqual(card[SALE], "5740.00")
        self.assertNotIn(UNIT_COST, card)
        card["STAGE_ID"] = "C5:UC_39RB33"
        self.doc["Товары"][0].update(Цена=0, ЦенаЗакупа=3190.16)
        self.assertTrue(self.run_tick())
        self.assertTrue(self.run_tick())
        self.assertEqual((card[SALE], card[UNIT_COST], self.updates), ("5740.00", "3190.16", 1))
        self.assertNotIn("OPPORTUNITY", card)

    def test_tender_928_uses_unit_prices(self):
        doc = {"Товары": [{"Количество": 41, "Цена": 5740, "ЦенаЗакупа": 3190.16, "СуммаСНДС": 287114.8},
                          {"Отменено": True, "Цена": 999, "ЦенаЗакупа": 920}]}
        fields = sync.amount_update("tender", doc, {})
        self.assertEqual((fields[SALE], fields[UNIT_COST], fields["opportunity"]),
                         ("5740.00", "3190.16", "287114.80"))

    def test_conflicting_line_prices_preserve_existing_field(self):
        doc = {"Товары": [{"Цена": 2, "ЦенаЗакупа": 1}, {"Цена": 3, "ЦенаЗакупа": 1}]}
        self.assertEqual(sync.amount_update("tender", doc, {SALE: "10.00"}), {UNIT_COST: "1.00"})
        doc["Товары"][0]["Цена"] = 3
        self.assertEqual(sync.amount_update("tender", doc, {UNIT_COST: 1}), {SALE: "3.00"})

    def test_kp_inclusive_unit_price_uses_its_own_vat_rate(self):
        doc = {"ЦенаВключаетНДС": True, "Товары": [{"Цена": 120, "ЦенаЗакупа": 71, "СтавкаНДС": "vat20"}]}
        with patch("app.crm_exchange_preview._pages", return_value=[{"Ref_Key": "vat20", "Ставка": 20}]):
            load_offer_vat_rates(None, "kp", [doc])
        self.assertEqual(sync.amount_update("kp", doc, {}), {SALE: "100.00", UNIT_COST: "71.00"})
        doc["Товары"][0]["СтавкаНДС"] = "unknown"
        self.assertEqual(sync.amount_update("kp", doc, {}), {UNIT_COST: "71.00"})

    def test_linked_tender_loads_gross_from_active_lines(self):
        ref = "10000000-0000-4000-8000-000000000001"
        root = {"Ref_Key": ref, "СуммаДокумента": 0, "Товары": [
            {"СуммаСНДС": "100.10"}, {"СуммаСНДС": "245.97"}, {"СуммаСНДС": "99", "Отменено": True}]}
        with patch.object(sync, "_pages", return_value=[root]) as pages:
            self.assertEqual(list(linked_amounts(None, "tender", [ref])), [(ref, root)])
        self.assertEqual(sync.amount_update("tender", root, {})["opportunity"], "346.07")
        self.assertIn("Товары", pages.call_args.args[2]["$select"])
        self.assertIn(ref, pages.call_args.args[2]["$filter"])

    def test_amount_appearing_after_submission_keeps_current_stage(self):
        self.assertTrue(self.run_tick())
        card = self.deals[0]
        card["STAGE_ID"] = "C5:UC_39RB33"
        self.assertNotIn("OPPORTUNITY", card)
        self.doc["СуммаДокумента"] = "47000.99"
        self.assertTrue(self.run_tick())
        self.assertTrue(self.run_tick())
        self.assertEqual((card["STAGE_ID"], card["OPPORTUNITY"], card["CURRENCY_ID"], self.updates),
                         ("C5:UC_39RB33", "47000.99", "RUB", 1))

    def test_only_new_and_lost_create_reply_is_reconciled_without_second_add(self):
        self.doc["Статус"] = "Действует"
        self.doc["Date"] = "2026-11-12T17:00:12"
        self.lost_reply = True
        self.run_tick()
        self.run_tick()
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (1, 0))
        self.assertEqual(self.con.execute("SELECT state FROM sync_docs WHERE ref='new'").fetchone()[0], "done")
        self.assertEqual(self.con.execute("SELECT count(*) FROM sync_docs WHERE state='baseline'").fetchone()[0], 2)
        self.assertEqual(self.deals[0]["STAGE_ID"], PREPARED)
        fields = next(c.args[1]["fields"] for c in self.api.call.call_args_list if c.args[0] == "crm.item.add")
        self.assertEqual(set(fields), {NUMBER, STATUS, "title", "companyId", "assignedById", "categoryId", "stageId", "originatorId", "originId", "begindate"})
        self.assertEqual(fields["begindate"], "2026-11-12")
        self.assertEqual(fields["title"], "КП-1")
        self.assertEqual(fields[NUMBER], self.doc["Number"].strip())
        self.assertEqual(fields["companyId"], 3)
        self.assertEqual(fields["assignedById"], 27)
        self.assertEqual(fields[STATUS], "413")
        with self.assertRaises(ValueError):
            sync.initialize(self.con, self.cfg)

    def test_unique_existing_deal_moves_only_from_initial_stage(self):
        self.deals.append({"ID": "44", "TITLE": "КП-1", "COMPANY_ID": 3, "CATEGORY_ID": 5,
                           "BEGINDATE": "2026-11-01", STATUS: "417",
                           "STAGE_ID": "C5:NEW", "DATE_CREATE": self.doc["Date"]})
        self.run_tick()
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (0, 1))
        fields = next(c.args[1]["fields"] for c in self.api.call.call_args_list if c.args[0] == "crm.item.update")
        self.assertEqual(fields, {"stageId": PREPARED, STATUS: "413", NUMBER: "КП-1"})
        self.assertEqual(self.deals[0]["BEGINDATE"], "2026-11-01")

    def test_missing_draft_option_goes_to_review_without_writes(self):
        self.status_options.pop(0)
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (0, 0))
        self.assertEqual(sync.lookup(self.con, ("kp", "new"))["state"], "review")

    def check_manual_company_creation(self, reason):
        self.doc.update(crm_company_id=None, company_review=reason)
        self.lost_reply = True
        self.run_tick()
        self.assertEqual(self.adds, 1)
        self.assertNotIn("COMPANY_ID", self.deals[0])
        self.assertEqual(self.deals[0]["STAGE_ID"], PREPARED)
        self.deals[0]["COMPANY_ID"] = "2929"
        self.run_tick()
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (1, 0))
        row = sync.lookup(self.con, ("kp", "new"))
        self.assertEqual(row["state"], "done")
        self.assertIn(reason, row["note"])
        self.assertEqual(self.deals[0]["COMPANY_ID"], "2929")

    def test_missing_company_can_be_filled_manually(self):
        self.check_manual_company_creation("Нет компании с этой парой реквизитов")

    def test_ambiguous_branch_can_be_filled_manually(self):
        self.check_manual_company_creation("Филиал по комментарию не определён")

    def test_unresolved_company_does_not_override_deal_review(self):
        self.doc.update(crm_company_id=None, company_review="Филиал по комментарию не определён")
        self.deals.append({"ID": "44", "TITLE": "КП-1", "CATEGORY_ID": 5, "COMPANY_ID": 3,
                           "STAGE_ID": "C5:NEW", "DATE_CREATE": self.doc["Date"]})
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (0, 0))
        row = sync.lookup(self.con, ("kp", "new"))
        self.assertEqual(row["state"], "review")
        self.assertIn("Филиал", row["note"])

    def test_ambiguous_manager_goes_to_review_without_writes(self):
        self.users.append({**self.users[0], "ID": "42"})
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (0, 0))
        self.assertEqual(sync.lookup(self.con, ("kp", "new"))["state"], "review")

    def test_ambiguous_match_goes_to_review_without_writes(self):
        for deal_id in ("44", "45"):
            self.deals.append({"ID": deal_id, "TITLE": "КП-1", "COMPANY_ID": 3, "CATEGORY_ID": 5,
                               "STAGE_ID": "C5:NEW", "DATE_CREATE": self.doc["Date"]})
        self.run_tick()
        self.assertEqual((self.adds, self.updates), (0, 0))
        self.assertEqual(self.con.execute("SELECT state FROM sync_docs WHERE ref='new'").fetchone()[0], "review")

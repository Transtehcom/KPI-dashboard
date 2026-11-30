import unittest
from unittest.mock import Mock

from app.crm_exchange_links import bind, open_links
from app.crm_exchange_pilot import apply_one, payload
from app.crm_exchange_preview import NOTICE, NUMBER, STATUS, plan_matches


class PilotTest(unittest.TestCase):
    def setUp(self):
        self.con = open_links(":memory:")
        self.addCleanup(self.con.close)
        self.api = Mock()
        self.doc = {"Ref_Key": "ref1", "Number": "Т-000926", "Статус": "Черновик",
                    "Date": "2026-11-27T17:27:04",
                    "ВедущийМенеджер": {"Description": "Иванова Елена"},
                    "Наименование": "Опоры", "crm_company_id": 3,
                    "НомерИзвещения": "лот", "Клиент": {"Description": "Компания, АО"}}
        self.hits = []
        self.api.list_all.side_effect = lambda method, params: (
            [{"ID": "12", "LAST_NAME": "Иванова", "NAME": "Елена", "ACTIVE": True}]
            if method == "user.get" else self.hits)
        self.fields = {NUMBER: {"type": "string"}, "STAGE_ID": {}, STATUS: {"type": "enumeration", "items": [{"VALUE": "Черновик", "ID": "413"}]}}
        self.fields[NOTICE] = {"type": "string"}
        self.deal = {"ID": "1119", "CATEGORY_ID": "5", "STAGE_ID": "C5:PREPARATION", NUMBER: None,
                     "TITLE": "т926 - Опоры", "ASSIGNED_BY_ID": "12", "COMPANY_ID": "3"}

    def apply(self, action, deals, **kwargs):
        return apply_one(self.api, self.con, "portal/onec:db", ("tender", self.doc, action, deals, ""),
                         [], self.fields, self.fields, **kwargs)

    def test_confirmed_link_survives_title_change_and_refuses_moved_deal(self):
        self.doc["Date"] = "2026-11-23"
        self.deal["TITLE"] = "Новый заголовок"
        snapshot = ([("tender", self.doc)], {}, [self.deal], {}, {}, {}, "")
        links = {("tender", "ref1"): (1119, "manual")}
        self.assertEqual(next(plan_matches(snapshot, links))[2], "Связать")
        self.deal["CATEGORY_ID"] = "6"
        self.assertEqual(next(plan_matches(snapshot, links))[2], "Проверить")

    def test_update_once_and_keep_later_stage(self):
        with self.con:
            bind(self.con, "portal/onec:db", "tender", "ref1", 1119, "manual")
        def call(method, params):
            if method == "crm.deal.get":
                return {"result": self.deal.copy()}
            self.assertEqual(method, "crm.item.update")
            self.assertEqual(params["fields"], {STATUS: "413", NUMBER: "Т-000926"})
            self.deal.update(params["fields"])
            return {"result": {"item": {"id": 1119}}}
        self.api.call.side_effect = call
        self.assertEqual(self.apply("Связать", [self.deal], expected_deal=1119)[1], "Обновлена")
        self.assertEqual(self.apply("Связать", [self.deal], expected_deal=1119)[1], "Уже совпадает")
        self.assertEqual(self.api.call.call_count, 3)
        self.assertEqual(self.con.execute("SELECT origin FROM links").fetchone()[0], "manual")

    def test_add_timeout_does_not_create_again(self):
        self.api.call.side_effect = [TimeoutError()]
        with self.assertRaises(TimeoutError):
            self.apply("Создать", [], company_id=3)
        with self.assertRaises(ValueError):
            self.apply("Проверить", [], company_id=3)
        external = "onec:db:tender:ref1"
        self.hits = [{"ID": "1119", "COMPANY_ID": "3",
                                          "ORIGINATOR_ID": "TTK_1C", "ORIGIN_ID": external}]
        self.api.call.side_effect = [{"result": {**self.deal, STATUS: "413", NUMBER: "Т-000926"}}]
        self.assertEqual(self.apply("Проверить", [], company_id=3), (1119, "Уже совпадает"))
        self.assertEqual([c.args[0] for c in self.api.call.call_args_list].count("crm.item.add"), 1)

    def test_create_then_repeat_and_refuse_wrong_target(self):
        self.api.call.side_effect = [{"result": {"item": {"id":1119}}}]
        self.assertEqual(self.apply("Создать", [], company_id=3), (1119, "Создана"))
        sent = self.api.call.call_args.args[1]["fields"]
        self.assertEqual(sent["companyId"], 3)
        self.assertEqual(sent["begindate"], "2026-11-27")
        self.assertEqual(sent[NUMBER], "Т-000926")
        self.assertEqual((sent["title"], sent["assignedById"]), ("т926 - Опоры", 12))
        self.assertEqual((sent["stageId"], sent[STATUS]), ("C5:PREPARATION", "413"))
        self.hits = [{"ID": "1119", "COMPANY_ID": "3", "ORIGINATOR_ID": "TTK_1C",
                                         "ORIGIN_ID": sent["originId"]}]
        self.api.call.side_effect = [{"result": {**self.deal, STATUS: "413", NUMBER: "Т-000926"}}]
        self.assertEqual(self.apply("Связать", [self.deal], company_id=3)[1], "Уже совпадает")
        with self.assertRaises(ValueError):
            self.apply("Связать", [self.deal], expected_deal=1120)

    def test_tender_title_keeps_three_digits_and_uses_lot(self):
        self.doc.update(Number="Т-001004", Наименование=" ОГК-10 ")
        fields = payload(self.api, "tender", self.doc, [], None, self.fields, self.fields)
        self.assertEqual(fields["title"], "т004 - ОГК-10")
        self.deal.update(TITLE="Свое название Тендерплана", ASSIGNED_BY_ID="57")
        fields = payload(self.api, "tender", self.doc, [], self.deal, self.fields, self.fields)
        self.assertNotIn("title", fields)
        self.assertNotIn("assignedById", fields)

    def test_notice_number_is_sent_only_when_creating_a_tender_with_a_notice(self):
        self.doc.update(Number="Т-000937", НомерИзвещения="ГП647258")
        self.api.call.return_value = {"result": {"item": {"id": 1119}}}
        self.apply("Создать", [], company_id=3)
        sent = self.api.call.call_args.args[1]["fields"]
        self.assertEqual(sent[NOTICE], "ГП647258")
        self.assertEqual(sent[NUMBER], "Т-000937")

        self.deal.update(STAGE_ID="C5:NEW")
        for existing in (None, "Тендерплан-001"):
            self.deal[NOTICE] = existing
            self.assertNotIn(NOTICE, payload(self.api, "tender", self.doc, [], self.deal, self.fields, self.fields))
        self.doc.update(Менеджер=self.doc["ВедущийМенеджер"])
        self.assertNotIn(NOTICE, payload(self.api, "kp", self.doc, [], None, self.fields, self.fields))
        self.doc["НомерИзвещения"] = "  "
        self.assertNotIn(NOTICE, payload(self.api, "tender", self.doc, [], None, self.fields, self.fields))

    def test_related_supply_request_does_not_change_initial_status(self):
        self.fields[STATUS]["items"].append({"VALUE": "Поступила", "ID": "417"})
        group = [("supply", {"СтатусЗаявки": "Поступила"})]
        fields = payload(self.api, "tender", self.doc, group, None, self.fields, self.fields)
        self.assertEqual(fields[STATUS], "413")

    def test_tender_created_without_company_preserves_manual_selection_on_replay(self):
        self.doc.update(crm_company_id=None, company_review="Несколько филиалов")
        self.api.call.side_effect = [{"result": {"item": {"id": 1119}}}]
        self.assertEqual(self.apply("Создать", [], create_without_company=True), (1119, "Создана"))
        fields = self.api.call.call_args.args[1]["fields"]
        self.assertNotIn("companyId", fields)
        self.hits = [{"ID": "1119", "COMPANY_ID": "19", "ORIGINATOR_ID": "TTK_1C", "ORIGIN_ID": fields["originId"]}]
        self.api.call.side_effect = [{"result": {**self.deal, "COMPANY_ID": "19", NUMBER: self.doc["Number"], STATUS: "413"}}]
        self.assertEqual(self.apply("Связать", [self.deal], create_without_company=True), (1119, "Уже совпадает"))

    def test_fill_empty_company_on_matched_card(self):
        self.doc["crm_company_id"] = 19
        self.deal["COMPANY_ID"] = "0"
        fields = payload(self.api, "tender", self.doc, [], self.deal, self.fields, self.fields)
        self.assertEqual(fields["companyId"], 19)
        self.deal["COMPANY_ID"] = "24"
        with self.assertRaisesRegex(ValueError, "отличается"):
            payload(self.api, "tender", self.doc, [], self.deal, self.fields, self.fields)

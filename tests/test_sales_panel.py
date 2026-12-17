"""Тесты панели «Метрики → Отдел продаж» (формулы листов «Реестр» и «Действия» из «Метрики ОП.xlsx»)."""
import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import b24_sales_register as b24  # noqa: E402
from app import onec_sales_register as reg  # noqa: E402
from app import sales_panel as sp  # noqa: E402
from app.common import connect  # noqa: E402

NOW = dt.datetime(2026, 10, 26, 9, 0)
TEAM = {"m1": "Менеджер 1", "ts": "Тендерный специалист"}


class SalesPanelTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.con = connect(os.path.join(self.dir.name, "t.sqlite"))

    def tearDown(self):
        self.con.close()
        self.dir.cleanup()

    def obj(self, **kw):
        sp.save_object(self.con, {"type": "Сделка", "channel": "Тендеры", "emp": "ts", **kw}, TEAM, "x")

    def act(self, **kw):
        sp.save_action(self.con, {"dept": "Продажи", "status": "Открыто", **kw}, "x")

    def test_patch_preserves_raw_debt_and_leaves_autofill_dynamic(self):
        self.obj(id="Б24-С-77", stage="КП", order_1c="ORD-1", debt=125, pay_due="2026-10-25")
        self.con.execute("INSERT INTO supply_funnel(id,customer_order,stage,doc) VALUES('s','ORD-1','ordered','S')")
        self.con.execute("INSERT INTO sales(id,doc,signed) VALUES('r','ORD-1',1)")
        obj = sp.build(self.con, TEAM, now=NOW, portal="crm.example.test")["objects"][0]
        self.assertEqual(set(obj["auto"]), {"url", "handover", "proof", "docs"})
        self.assertEqual(obj["debt"], 0)
        patch = {"action": "patch", "id": obj["id"]}
        sp.save_object(self.con, {**patch, "client": "Клиент"}, TEAM, "x")
        row = self.con.execute("SELECT client,debt,pay_due,url,handover,proof,docs FROM sales_objects").fetchone()
        self.assertEqual(tuple(row), ("Клиент", 125, "2026-10-25", None, None, None, None))
        sp.save_object(self.con, {**patch, "order_1c": ""}, TEAM, "x")
        obj = sp.build(self.con, TEAM, now=NOW)["objects"][0]
        self.assertEqual((obj["order_1c"], obj["debt"], obj["pay_due"]), (None, 125, "2026-10-25"))

    def test_patch_cannot_recreate_deleted_row_or_bypass_validation(self):
        self.obj(id="C", stage="КП")
        for fields in ({"id": "missing", "type": "Лид", "stage": "КП"}, {"id": "C", "stage": "Ошибка"},
                       {"id": "C", "debt": "ошибка"}, {"id": "C", "client": "К", "url": "старое"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                sp.save_object(self.con, {"action": "patch", **fields}, TEAM, "x")
        self.assertEqual([tuple(r) for r in self.con.execute("SELECT id,stage FROM sales_objects")], [("C", "КП")])

    def test_signed_document_matches_whole_order_number(self):
        self.con.execute("INSERT INTO sales(id,doc,signed) VALUES('r','Реализация ORD-10 от 01.10',1)")
        for order in ("ORD-1", "ORD-10", "RD-10"):
            self.obj(id=order, stage="КП", order_1c=order)
        objects = sp.build(self.con, TEAM, now=NOW)["objects"]
        self.assertEqual({o["id"]: o["docs"] for o in objects}, {"ORD-1": None, "ORD-10": "Принято", "RD-10": None})

    def test_calculation_lists_missing_parts(self):
        self.obj(id="С-1", stage="Расчёт", f_req="Готово", f_plant="Нет", f_log="Не требуется")
        o = sp.build(self.con, TEAM, now=NOW)["objects"][0]
        self.assertEqual(o["need"], "КП завода; допрасходы; цена продажи; ")

    def test_all_not_required_asks_to_check(self):
        self.obj(id="С-1", stage="Расчёт", **{f: "Не требуется" for f, _, _ in sp.FLAGS})
        self.assertEqual(sp.build(self.con, TEAM, now=NOW)["objects"][0]["need"], "Проверить применимость расчёта")

    def test_critical_action_and_rank(self):
        self.obj(id="С-1", stage="Подача", due="2026-10-27T18:00")
        self.act(id="Д-1", obj_id="С-1", what="Подать", kind="Подача", due="2026-10-27T12:00")
        self.act(id="Д-2", obj_id="С-1", what="Позвонить", kind="Контакт", due="2026-10-25T10:00")
        self.act(id="Д-3", obj_id="С-1", what="Закрыто", kind="Контакт", due="2026-10-20T10:00", status="Закрыто")
        p = sp.build(self.con, TEAM, now=NOW)["panel"]
        self.assertEqual((p["tiles"]["hard"], p["tiles"]["sales_late"]), (1, 1))
        self.assertEqual([c["tag"] for c in p["critical"]], ["Жёсткий срок", "Просрочка продаж"])

    def test_closed_object_leaves_queue_and_actions_deactivate(self):
        self.obj(id="С-1", stage="Закрыто успешно")
        self.act(id="Д-1", obj_id="С-1", due="2026-10-25T10:00")
        d = sp.build(self.con, TEAM, now=NOW)
        self.assertEqual(d["panel"]["objects"], 0)
        self.assertFalse(d["actions"][0]["active"])

    def test_action_without_object_is_flagged(self):
        self.act(id="Д-1", obj_id="нет")
        self.assertEqual(sp.build(self.con, TEAM, now=NOW)["panel"]["control"]["no_link"], 1)

    def test_debt_from_1c_by_linked_order(self):
        self.con.execute("INSERT INTO receivables (id, emp, doc, client, due_date, paid_date, amount) "
                         "VALUES ('a','m1','00ЦБ-1','К','2026-10-20',NULL,500)")
        self.obj(id="И-1", type="Исполнение", stage="Приёмка и оплата", docs="Принято", order_1c="00ЦБ-1")
        o = sp.build(self.con, TEAM, now=NOW)["objects"][0]
        self.assertEqual((o["debt"], o["debt_late"], o["need"]), (500, 500, "Оплата клиента"))

    def test_debt_zero_when_order_not_in_receivables_and_none_before_execution(self):
        self.con.execute("INSERT INTO receivables (id,doc,due_date,amount) VALUES ('planned','00ЦБ-9','2026-10-01',0)")
        self.obj(id="И-1", type="Исполнение", stage="Исполнение", order_1c="00ЦБ-9")  # заказ не отгружен: долга в дебиторке нет
        self.obj(id="С-1", stage="КП")  # до исполнения долга не бывает
        self.obj(id="И-2", type="Исполнение", stage="Приёмка и оплата", docs="Принято")  # приёмка без заказа: данных нет
        o = {x["id"]: x for x in sp.build(self.con, TEAM, now=NOW)["objects"]}
        self.assertEqual((o["И-1"]["debt"], o["И-1"]["debt_late"]), (0.0, 0))
        self.assertTrue(o["С-1"]["pre_exec"] and o["С-1"]["debt_late"] is None)
        self.assertTrue(not o["И-2"]["pre_exec"] and o["И-2"]["debt_late"] is None)

    def test_unshipped_schedule_does_not_move_order_to_payment_stage(self):
        self.con.execute("INSERT INTO receivables (id,doc,due_date,amount) VALUES ('planned','00ЦБ-9','2026-10-01',0)")
        reg.upsert(self.con, [self.row(source="order", id="И-9", type="Исполнение", stage="Исполнение", order_1c="00ЦБ-9")])
        self.assertEqual(sp.build(self.con, TEAM, now=NOW)["objects"][0]["stage"], "Исполнение")

    def test_autofill_from_supply_sales_and_bitrix_without_overwriting_manual(self):
        self.con.execute("INSERT INTO supply_funnel (id, customer_order, stage, doc) VALUES ('s1','00ЦБ-1','ordered','00ЦБ-9_1')")
        self.con.execute("INSERT INTO sales (id, doc, signed) VALUES ('r1','Реализация 00ЦБ-1 от 01.10',1)")
        self.obj(id="И-1", type="Исполнение", stage="Передача в исполнение", order_1c="00ЦБ-1")
        self.obj(id="И-2", type="Исполнение", stage="Передача в исполнение", order_1c="00ЦБ-1", handover="Не принято", docs="Не принято")
        self.obj(id="Б24-С-77", stage="КП")
        o = {x["id"]: x for x in sp.build(self.con, TEAM, now=NOW, portal="b24.example.ru")["objects"]}
        self.assertEqual((o["И-1"]["handover"], o["И-1"]["docs"], o["И-1"]["proof"]), ("Принято", "Принято", "Заявка снабжения 00ЦБ-9_1"))
        self.assertEqual(o["И-1"]["need"], "")
        self.assertEqual((o["И-2"]["handover"], o["И-2"]["docs"], o["И-2"]["auto"]), ("Не принято", "Не принято", []))
        self.assertEqual(o["Б24-С-77"]["url"], "https://b24.example.ru/crm/deal/details/77/")

    def test_rejects_unknown_stage(self):
        with self.assertRaises(ValueError):
            self.obj(id="С-1", stage="Выдумка")


    def row(self, **kw):
        return {"key": "k", "source": "tender", "id": "Т-1", "type": "Сделка", "channel": "Тендеры", "client": "К", "emp": "ts",
                "status_1c": "Действует", "amount": 100.0, "entered": "2026-03-01T10:00", "stage": None, "order_1c": None, **kw}

    def test_1c_sync_keeps_manual_stage_and_fields(self):
        reg.upsert(self.con, [self.row()])
        o = sp.build(self.con, TEAM, now=NOW)["objects"][0]
        self.assertEqual((o["stage"], o["no_stage"], o["status_1c"]), (None, True, "Действует"))
        self.obj(id="Т-1", stage="Расчёт", client="К", due="2026-10-30T10:00")  # руководитель выбрал этап и срок
        reg.upsert(self.con, [self.row(status_1c="Выиграно", amount=250.0, stage="Закрыто успешно")])
        o = sp.build(self.con, TEAM, now=NOW)["objects"][0]
        self.assertEqual((o["stage"], o["due"], o["status_1c"], o["amount"], o["source"]), ("Расчёт", "2026-10-30T10:00", "Выиграно", 250.0, "tender"))

    def test_1c_sync_updates_auto_stage_and_closes_vanished(self):
        reg.upsert(self.con, [self.row(source="kp", id="КП 1", stage="КП"), self.row(source="kp", id="КП 2", stage="КП", key="k2")])
        reg.upsert(self.con, [self.row(source="kp", id="КП 1", stage="Закрыто успешно")])
        stages = {o["id"]: o["stage"] for o in sp.build(self.con, TEAM, now=NOW)["objects"]}
        self.assertEqual(stages, {"КП 1": "Закрыто успешно", "КП 2": "Закрыто без результата"})

    def crm(self, id, entity, category, stage, title, emp="ts"):
        self.con.execute("INSERT INTO crm_deals (id, emp, category, stage, semantic, title, client, amount, created, entity) "
                         "VALUES (?,?,?,?,'P',?,?,?,?,?)", (id, emp, category, stage, title, "Клиент", 10.0, "2026-05-01T10:00:00", entity))

    def test_bitrix_deals_and_leads_join_registry_without_duplicating_1c(self):
        self.con.execute("INSERT INTO employees (login, name, department) VALUES ('ts', 'ТС', 'ОП')")
        reg.upsert(self.con, [self.row(id="Т-000822"), self.row(source="order", id="00ЦБ-000813", type="Исполнение", stage="Исполнение",
                                                            order_1c="00ЦБ-000813", key="o")])
        self.crm("deal1", "deal", "Поиск тендеров", "Ожидает результатов", "т822-Опоры")  # тендер 1С: берёт только этап
        self.crm("deal2", "deal", "Отдел продаж", "КП отправлено клиенту", "00ЦБ-000813")  # заказ 1С уже в реестре
        self.crm("deal3", "deal", "Отдел продаж", "Подготовка КП", "Новая сделка")
        self.crm("lead4", "lead", "Лиды", "Ожидают звонка", "Лид")
        self.crm("deal5", "deal", "Поиск тендеров", "В работе", "Т-новый")  # стадия неоднозначна — этап не ставится
        reg.upsert(self.con, b24.from_bitrix(self.con))
        o = {x["id"]: x for x in sp.build(self.con, TEAM, now=NOW)["objects"]}
        self.assertEqual(o["Т-000822"]["stage"], "Результат")
        self.assertEqual({k: (v["type"], v["stage"], v["channel"]) for k, v in o.items() if k.startswith("Б24")},
                         {"Б24-С-3": ("Сделка", "КП", "Прямые"), "Б24-Л-4": ("Лид", "Лиды", "Прямые"),
                          "Б24-С-5": ("Сделка", None, "Тендеры")})


if __name__ == "__main__":
    unittest.main()

import sqlite3
import unittest
from unittest.mock import Mock, patch

from app import crm_exchange_watch as w
from app.crm_exchange_links import open_links
from app.crm_exchange_preview import STATUS


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.con = open_links(":memory:")
        self.addCleanup(self.con.close)
        self.con.row_factory = sqlite3.Row
        w.schema(self.con)
        self.cfg = {"bitrix24": {"webhook":"https://demo.invalid/rest/"}, "onec":{"base_url":"http://test/base"}}
        self.doc = {"Ref_Key":"ref", "Number":"КП-1", "Date":"2026-11-25", "DeletionMark":False,
                    "Клиент":{"Description":"Компания АО"}}
        with patch.object(w, "documents", return_value={("kp","old"):self.doc}):
            w.initialize(self.con, self.cfg)
        self.fields = {"originId":"external", "originatorId":"TTK_1C", "companyId":3,
                       "stageId":w.PREPARED, w.NUMBER:"КП-1"}

    def row(self):
        return self.con.execute("SELECT * FROM pilot_run").fetchone()

    def test_baseline_and_second_initialization(self):
        with patch.object(w, "documents", return_value={("kp","old"):self.doc}), patch.object(w, "load_snapshot") as snap:
            w.tick(self.con, self.cfg)
            snap.assert_not_called()
            with self.assertRaises(ValueError):
                w.initialize(self.con,self.cfg)
        self.assertEqual(self.row()["phase"], "waiting")

    def test_unknown_outcome_never_sends_another_add(self):
        self.assertTrue(w.reserve(self.con,"kp",self.doc,3,self.fields))
        self.assertFalse(w.reserve(self.con,"kp",{**self.doc,"Ref_Key":"other"},3,self.fields))
        api = Mock()
        api.list_all.return_value = []
        with patch.object(w,"Bitrix24",return_value=api), patch.object(w,"write_item") as write:
            for _ in range(5):
                w.tick(self.con,self.cfg)
            write.assert_not_called()
        self.assertEqual(self.row()["phase"],"review")

    def test_successful_creation_then_independent_verification(self):
        api = Mock()
        api.call.return_value = {"result":[]}
        snap = ([],{},[],{}, {},{5:set()},"demo.invalid")
        match = ("kp",self.doc,"Создать",[],"")
        with (patch.object(w,"Bitrix24",return_value=api),
              patch.object(w,"documents",return_value={("kp","ref"):self.doc}),
              patch.object(w,"load_snapshot",return_value=snap),
              patch.object(w,"plan_matches",return_value=[match]),
              patch.object(w,"company_ids",return_value=[3]),
              patch.object(w,"payload",return_value={STATUS:"413"}),
              patch.object(w,"read_links",return_value={}),
              patch.object(w,"write_item",return_value=55) as send,
              patch.object(w,"verify") as check):
            w.tick(self.con,self.cfg)
            self.assertEqual(send.call_args.args[1],"crm.item.add")
            check.assert_called_once()
        row = self.row()
        import json
        fields = json.loads(row["fields"])
        card = {"ID":"55","DATE_CREATE":"2026-11-25","STAGE_ID":w.PREPARED,
                "COMPANY_ID":"3","CATEGORY_ID":"5","ORIGIN_ID":fields["originId"],"ORIGINATOR_ID":"TTK_1C",STATUS:"413"}
        api.call.return_value = {"result":card}
        api.list_all.return_value = [card]
        w.verify(self.con,api,row)
        self.assertEqual(self.row()["phase"],"checked")
        replay = Mock(return_value=(True,"Повторная обработка без изменений"))
        w.verify(self.con,api,self.row(),replay)
        replay.assert_called_once_with(55)
        self.assertEqual((self.row()["phase"],self.row()["deal"]),("done",55))

    def test_skip_matched_before_any_reservation(self):
        with (patch.object(w,"documents",return_value={("kp","ref"):self.doc}),
              patch.object(w,"load_snapshot",return_value=()),
              patch.object(w,"plan_matches",return_value=[("kp",self.doc,"Связать",[{}],"найден номер")]),
              patch.object(w,"read_links",return_value={}), patch.object(w,"write_item") as write):
            w.tick(self.con,self.cfg)
            write.assert_not_called()
        self.assertEqual(self.con.execute("SELECT state FROM pilot_seen WHERE ref='ref'").fetchone()[0],"skip")
        self.assertEqual(self.row()["phase"],"waiting")

import json
import sqlite3
import unittest
from unittest.mock import Mock

from app import sellbird_codex_search as worker
from app.sellbird_directory import Directory, Snapshot, NotReady
from app.sellbird_search import Prospecting


class CodexDiscovery(unittest.TestCase):
    def setUp(self):
        con=sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        self.directory=Directory(con)
        self.snapshot=Snapshot({"11","12"})
        self.snapshot.exclude({"web":["already.test"]})
        self.directory.publish(self.snapshot)
        self.web=Mock()
        self.codex=Mock(return_value={"status":"ok","sites":[
            {"url":"https://existing.already.test/home","name":"Known"},
            {"url":"https://www.factory.perm.ru/contacts","name":"Factory"},
            {"url":"https://factory.perm.ru/team","name":"Another name"},
            {"url":"https://unknown.test","name":"Another city"}]})
        self.search=Prospecting(self.directory,self.web,lambda:set(),codex=self.codex)

    def test_only_public_query_leaves_and_contacts_must_come_from_inspection(self):
        self.web.return_value=[{"web":["factory.perm.ru"],"name":"Кондитерская фабрика",
                                "city_match":True,"industry_match":True,"emails":["info@factory.perm.ru"]},
                               {"web":["unknown.test"],"name":"Other","city_match":False,"industry_match":True}]
        answer=self.search.find("11","Кондитерские изделия","Пермь",lambda:True,engine="codex")
        self.codex.assert_called_once_with("Кондитерские изделия","Пермь")
        self.assertEqual(self.web.call_count,1)
        self.assertEqual(self.web.call_args.args[0],"inspect")
        self.assertEqual(self.web.call_args.args[1]["hosts"],["factory.perm.ru","unknown.test"])
        self.assertEqual(answer["added"],1)
        self.assertEqual(answer["engine"],"codex")
        self.assertEqual(self.directory.page("12","new")["total"],0)
        row=self.directory.page("11","new")["items"][0]
        self.assertEqual(row["emails"],["info@factory.perm.ru"])
        self.assertEqual(row["source"],"Codex")

    def test_no_model_for_invalid_or_unauthorized_requests(self):
        for uid,phrase,ok in (("9","Кондитерские изделия",True),("11","new@company.example",True),
                              ("11","ИНН 5900000001",True),("11","Кондитерские изделия",False)):
            with self.assertRaises((ValueError,PermissionError)):
                self.search.find(uid,phrase,"Пермь",lambda:ok,engine="codex")
        self.codex.assert_not_called()
        self.web.assert_not_called()

    def test_hidden_company_data_and_tool_instructions_cannot_be_submitted(self):
        for phrase in ("one\ntwo","https://company.test","7 912 001 00 04","x@y.test",""):
            with self.assertRaises(ValueError):
                worker.prompt(phrase,"Пермь")
        prompt=worker.prompt("Кондитерские изделия","Пермь")
        self.assertIn("Кондитерские изделия",prompt)
        self.assertIn("Пермь",prompt)
        self.assertNotIn("already.test",prompt)

    def test_require_proof_of_web_search_and_no_other_tools(self):
        company={"url":"https://factory.test/products","name":"Кондитерская фабрика"}
        message={"type":"item.completed","item":{"type":"agent_message","text":json.dumps({"sites":[company]})}}
        web={"type":"item.completed","item":{"type":"web_search","query":"Кондитерские изделия Пермь"}}
        done={"type":"turn.completed"}
        def result(*events):
            return worker.parse_events("\n".join(json.dumps(e) for e in events))
        self.assertEqual(result(web,message,done)["sites"],[company])
        for parts in ((message,done),(web,message),(web,{"type":"item.completed","item":{"type":"command_execution"}},message,done)):
            with self.assertRaises(ValueError):
                result(*parts)

    def test_model_urls_are_only_candidates_and_are_sanitized(self):
        from app.sellbird_search import codex_hits
        urls=["file:///etc/hosts","http://localhost:9000","http://127.0.0.1/","http://user:pass@company.test",
              "http://service.local","https://ru.wiktionary.org/wiki","https://crm.transtehcom.ru/","https://company.test/path"]
        rows=codex_hits([{"url":u,"name":"Компания"} for u in urls])
        self.assertEqual([x["web"] for x in rows],[["company.test"]])
        self.assertNotIn("city_match",rows[0])

    def test_inactive_session_blocks_collection_after_codex(self):
        auth=Mock(side_effect=[True,False])
        with self.assertRaises(PermissionError):
            self.search.find("11","Кондитерские изделия","Пермь",auth,engine="codex")
        self.web.assert_not_called()
        self.assertFalse(self.directory.recent_sites("Кондитерские изделия","Пермь"))

    def test_plain_search_never_uses_model(self):
        self.web.return_value={"hits":[],"status":"empty"}
        with self.assertRaises(NotReady):
            self.search.find("11","Кондитерские изделия","Пермь",lambda:True)
        self.codex.assert_not_called()

    def test_codex_search_does_not_fall_back_to_another_account(self):
        for status in ("auth","limit","busy","timeout","unavailable"):
            self.codex.return_value={"status":status}
            with self.assertRaises(NotReady):
                self.search.find("11","Сладости","Пермь",lambda:True,engine="codex")
        self.assertEqual(self.codex.call_count,5)
        self.web.assert_not_called()
        self.assertEqual(self.directory.page("11","new")["total"],0)

    def test_isolated_search_command_cannot_write_or_use_the_interactive_profile(self):
        args=worker.command("codex","selected","/tmp/work","/tmp/work/sites.json")
        for arg in ("--ephemeral","--json","--search","--output-schema"):
            self.assertIn(arg,args)
        self.assertEqual(args[args.index("--sandbox")+1],"read-only")
        self.assertEqual(args[args.index("--model")+1],"selected")
        self.assertNotIn("--ignore-user-config",args)
        self.assertEqual(args[-1],"-")

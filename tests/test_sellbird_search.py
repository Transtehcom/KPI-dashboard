import sqlite3
import base64
import unittest
from unittest.mock import Mock
from app.sellbird_directory import Directory, Snapshot, NotReady
from app.sellbird_search import Prospecting


class ProspectingTests(unittest.TestCase):
    def test_bing_wrappers_are_resolved_locally_before_matching(self):
        from app.sellbird_scout_worker import destination
        prefix="https://www.bing.com/ck/a?ref=example&u=a1"
        def link(url):
            return prefix+base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")+"&ntb=1"
        self.assertEqual(destination(link("https://sever.example/info")), "https://sever.example/info")
        self.assertEqual(destination("https://factory.example/"),"https://factory.example/")
        for bad in (prefix+"bad",link("javascript:alert(0)"),link("file:///notes"),
                    link("https://user@site.example/"),link("http://127.0.0.1:8081/")):
            self.assertEqual(destination(bad),"")

    def setUp(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.d=Directory(db)
        self.s=Snapshot({"11","12"})
        self.s.exclude(dict(name="Северный завод",web=["sever.example"],emails=["office@mail.ru"]))
        self.d.publish(self.s)
        self.provider=Mock()
        self.engine=Prospecting(self.d,self.provider,lambda:set())

    def test_duplicates_before_research_and_after_contact_extraction(self):
        self.provider.side_effect=[
            [{"web":["sub.sever.example"]},{"web":["factory.test"],"name":"Завод Восток"},
             {"web":["duplicate.test"]},{"web":["uni.test"]},{"web":["uni.test"]}],
            [{"web":["factory.test"],"name":"ООО Северный завод"},
             {"web":["duplicate.test"],"emails":["Office@mail.ru"]},
             {"web":["uni.test"],"name":"Новая фирма","emails":["contact@uni.test"]}]]
        result=self.engine.find("11","автоматика","Екатеринбург",lambda:True)
        self.assertEqual(self.provider.call_args_list[1].args[1],["factory.test","duplicate.test","uni.test"])
        self.assertEqual(result["added"],1)
        self.assertEqual(self.d.page("11","new")["items"][0]["name"],"Новая фирма")
        self.assertEqual(self.d.page("12","new")["total"],0)
        self.provider.side_effect=[[{"web":["uni.test"]}]]
        self.assertEqual(self.engine.find("12","автоматика","Пермь",lambda:True)["added"],0)
        self.assertEqual(self.provider.call_count,3)

    def test_known_company_never_goes_to_provider(self):
        for phrase in ("ООО Северный завод","SEVER.example","https://sever.example"):
            self.assertEqual(self.engine.find("11",phrase,"",lambda:True)["added"],0)
        self.provider.assert_not_called()

    def test_one_russian_retry_only_for_empty_raw_results(self):
        self.provider.side_effect=[[],[{"web":["sever.example"]}]]
        result=self.engine.find("11","автоматика","Екатеринбург",lambda:True)
        self.assertEqual(self.provider.call_args_list[-1].args,("search","автоматика Екатеринбург site:ru"))
        self.assertEqual(self.provider.call_count,2)
        self.assertEqual(result["checked"],1)
        self.assertEqual(result["added"],0)

    def test_reject_same_inn_discovered_on_new_site(self):
        self.s.exclude({"inn":["6677005148"]})
        self.provider.side_effect=[[{"web":["change.test"]}],[{"web":["change.test"],"inn":["6677005148"]}]]
        self.assertEqual(self.engine.find("11","трубы","",lambda:True)["added"],0)
        self.assertEqual(self.provider.call_count,2)

    def test_no_requests_if_source_stale_or_other_workspace_missing(self):
        self.d.failed()
        with self.assertRaises(NotReady):
            self.engine.find("11","гидравлика","Пермь",lambda:True)
        self.provider.assert_not_called()
        self.d.publish(self.s)
        with self.assertRaises(NotReady):
            Prospecting(self.d,self.provider,Mock(side_effect=OSError())).find("11","гидравлика","",lambda:True)
        self.provider.assert_not_called()

    def test_peer_result_between_two_steps_does_not_get_claimed(self):
        self.provider.side_effect=[[{"web":["new.example"]}],[{"web":["new.example"],"name":"Завод"}]]
        peers=Mock(side_effect=[set(),{"site:new.example"}])
        result=Prospecting(self.d,self.provider,peers).find("11","литейный цех","",lambda:True)
        self.assertEqual(result["added"],0)

    def test_changed_session_cancels_claim(self):
        self.provider.side_effect=[[{"web":["new.example"]}],[{"web":["new.example"],"name":"Завод"}]]
        with self.assertRaises(PermissionError):
            self.engine.find("11","полимеры","",lambda:False)
        self.assertEqual(self.d.page("11","new")["total"],0)

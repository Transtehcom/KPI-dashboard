import sqlite3
import base64
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch
from app import sellbird_scout_worker as worker
from app.sellbird_directory import Directory, Snapshot, NotReady
from app.sellbird_search import Prospecting


class ProspectingTests(unittest.TestCase):
    def test_russian_city_forms_and_subject_not_just_generic_goods(self):
        self.assertTrue(worker.matches("Кондитерские изделия","Кондитерская фабрика"))
        self.assertFalse(worker.matches("Кондитерские изделия","Изделия из металла и пластика"))
        for value in ("г. Пермь","Адрес в Перми","Пермская кондитерская фабрика","привезли из Перми",
                      "доставка по Перми","Пермью","пермских предприятий"):
            self.assertTrue(worker.city_matches("Пермь",value),value)
        for value in ("Перманентный макияж","Пермаллоевые сердечники","город Тюмень","пермут"):
            self.assertFalse(worker.city_matches("Пермь",value),value)
        self.assertTrue(worker.city_matches("Казань","Казанская фабрика"))
        self.assertTrue(worker.city_matches("Нижний Новгород","производство в Нижнем Новгороде"))
        self.assertFalse(worker.city_matches("Нижний Новгород","Великий Новгород"))
        self.assertTrue(worker.city_matches("","Выберите город"))

    def test_out_of_town_results_do_not_prevent_searching_other_engines(self):
        scout=Mock()
        scout._extract_domain.side_effect=lambda url:worker.urlsplit(url).hostname
        scout._is_noise_domain.return_value=False
        search=AsyncMock(side_effect=[
            [("https://far.example","Кондитерские изделия в Калининграде")],
            [("https://factory.example","Кондитерская фабрика в Перми")]])
        with patch.object(worker,"search_page",search):
            output=asyncio.run(worker.search_sites(scout,{"phrase":"Кондитерские изделия",
                                                          "city":"Пермь","ru":False}))
        self.assertEqual(search.await_count,2)
        self.assertEqual([x["web"] for x in output["hits"]],[["factory.example"]])

    def test_russian_relevance_and_subdomain_noise(self):
        phrase="Производство металлоконструкций"
        self.assertTrue(worker.matches(phrase,"Завод металлоконструкций в Екатеринбурге"))
        self.assertFalse(worker.matches(phrase,"Что такое производство в промышленности"))
        self.assertTrue(worker.matches("Екатеринбург","г. Екатеринбург, офис"))
        self.assertFalse(worker.matches("Екатеринбург","Контакты · Тюмень"))
        for host in ("ru.wiktionary.org","ekb.2gis.ru","ru.ruwiki.ru","kartaslov.ru","www.fabricators.ru"):
            self.assertTrue(worker.directory_domain(host))
        self.assertFalse(worker.directory_domain("metall-zavod.ru"))

    def test_timeout_and_unrelated_page_do_not_starve_other_sources(self):
        scout=Mock()
        scout._extract_domain.side_effect=lambda url:worker.urlsplit(url).hostname
        scout._is_noise_domain.return_value=False
        search=AsyncMock(side_effect=[asyncio.TimeoutError(),
            [("https://dictionary.example/","Что такое производство")],
            [("https://factory.example/","Завод металлоконструкций в Екатеринбурге"),
             ("https://factory.example/contact","Металлоконструкции для Екатеринбурга")]])
        with patch.object(worker,"search_page",search):
            output=asyncio.run(worker.search_sites(scout,{"phrase":"Производство металлоконструкций",
                                                          "city":"Екатеринбург","ru":False}))
        self.assertEqual(search.await_count,3)
        self.assertEqual([x["web"] for x in output["hits"]],[["factory.example"]])
        self.assertTrue(output["hits"][0]["city_match"])
        self.assertNotIn("Что такое",str(output))

    def test_portal_or_timeout_is_not_reported_as_empty_query(self):
        for replies,state in (([None,None,None],"unavailable"),([[],None,[]],"empty"),
                              ([[("https://ru.ruwiki.ru/wiki/металл","металл")],None,[]],"irrelevant")):
            with patch.object(worker,"search_page",AsyncMock(side_effect=replies)):
                scout=Mock()
                scout._extract_domain.side_effect=lambda url:worker.urlsplit(url).hostname
                scout._is_noise_domain.return_value=False
                output=asyncio.run(worker.search_sites(scout,{"phrase":"металл","city":"","ru":False}))
            self.assertEqual(output["status"],state)
            self.assertEqual(output["hits"],[])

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

    def test_generic_hits_do_not_hide_a_local_result_from_refined_query(self):
        self.provider.side_effect=[{"status":"unlocated","hits":[{"web":["far.test"]}]},
            {"status":"ok","hits":[{"web":["near.test"],"city_match":True}]},
            [{"web":["near.test"],"industry_match":True}]]
        result=self.engine.find("11","изделия из металла","Пермь",lambda:True)
        self.assertEqual(result["added"],1)
        self.assertEqual(self.provider.call_args.args[1]["hosts"],["near.test"])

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
             {"web":["uni.test"],"name":"Новая фирма","emails":["contact@uni.test"],"industry_match":True,"city_match":True}]]
        result=self.engine.find("11","автоматика","Екатеринбург",lambda:True)
        self.assertEqual(self.provider.call_args_list[1].args[1]["hosts"],["factory.test","duplicate.test","uni.test"])
        self.assertEqual(result["added"],1)
        self.assertEqual(self.d.page("11","new")["items"][0]["name"],"Новая фирма")
        self.assertEqual(self.d.page("12","new")["total"],0)
        self.provider.side_effect=[[{"web":["uni.test"]}]]
        self.assertEqual(self.engine.find("12","автоматика","Пермь",lambda:True)["added"],0)
        self.assertEqual(self.provider.call_count,3)

    def test_details_trace_each_checked_result_without_contact_data(self):
        hits=[{"web":[h+".test"]} for h in ("first","other","wrong","far","both","down","repeat")]
        hits.append({"web":["blog.first.test"]})
        self.provider.side_effect=[hits,[
            dict(web=["first.test"],name="Первый",industry_match=True,city_match=True,emails=["x@first.test"]),
            dict(web=["other.test"],name="Второй",industry_match=True,city_match=True,emails=["office@mail.ru"]),
            dict(web=["wrong.test"],industry_match=False,city_match=True),
            dict(web=["far.test"],industry_match=True,city_match=False),
            dict(web=["both.test"],industry_match=False,city_match=False),
            dict(web=["repeat.test"],industry_match=True,city_match=True,emails=["x@first.test"])]]
        result=self.engine.find("11","Силикатные панели","Пермь",lambda:True)
        details=result["details"]
        self.assertEqual(result["checked"],len(details))
        self.assertEqual([x["status"] for x in details],
                         ["added","known","industry","city","industry_city","unavailable","repeat","repeat"])
        self.assertEqual([x["host"] for x in details],[h["web"][0] for h in hits])
        self.assertEqual((result["added"],result["duplicates"],result["unrelated"],result["unavailable"]),(1,3,3,1))
        self.assertEqual(details[0]["name"],"Первый")
        self.assertTrue(all(set(x)=={"status","name","host"} for x in details))
        self.assertNotIn("@",str(details))
        self.assertEqual(self.d.page("11","new")["total"],1)

    def test_preserve_local_subdomain_once_and_require_positive_evidence(self):
        self.provider.side_effect=[[{"web":["ekb.factory.test"]},{"web":["shop.factory.test"]}],
                                   [{"web":["ekb.factory.test"],"city_match":True}]]
        result=self.engine.find("11","автоматика","Екатеринбург",lambda:True)
        self.assertEqual(self.provider.call_args_list[1].args[1]["hosts"],["ekb.factory.test"])
        self.assertEqual(result["added"],0)
        self.assertEqual(result["unrelated"],1)

    def test_report_is_linked_to_workspace_and_owner_then_expires(self):
        self.provider.return_value=[{"web":["sever.example"],"name":"office@secret.test"}]
        result=self.engine.find("11","автоматика","Пермь",lambda:True,workspace="first")
        self.assertEqual(result["details"],[dict(host="sever.example",name="",status="known")])
        self.assertEqual(self.engine.last_report("11","first"),result)
        self.assertIsNone(self.engine.last_report("12","first"))
        self.assertIsNone(self.engine.last_report("11","second"))
        self.d.clock=lambda:result["created"]+86400
        self.assertIsNone(self.engine.last_report("11","first"))

    def test_sites_that_all_fail_still_have_reviewable_rows(self):
        self.provider.side_effect=[[{"web":["factory.test"]},{"web":["other.test"]}],TimeoutError()]
        result=self.engine.find("11","автоматика","Пермь",lambda:True)
        self.assertEqual([x["status"] for x in result["details"]],["unavailable","unavailable"])
        self.assertEqual((result["added"],result["unavailable"],result["duplicates"]),(0,2,0))

    def test_known_company_never_goes_to_provider(self):
        for phrase in ("ООО Северный завод","SEVER.example","https://sever.example"):
            self.assertEqual(self.engine.find("11",phrase,"",lambda:True)["added"],0)
        self.provider.assert_not_called()

    def test_reload_hides_old_reference_sites_without_erasing_records(self):
        import json
        noise=["kartaslov.ru","ru.wiktionary.org","soveliy.ru","ru.ruwiki.ru","fabricators.ru","economicportal.ru"]
        rows=[(str(i),"11",json.dumps(dict(web=[host],name=host,source="Sellbird")),1)
              for i,host in enumerate(noise+["factory.test"])]
        self.d.con.executemany("INSERT INTO pilot_discoveries VALUES(?,?,?,?)",rows)
        self.d.publish(self.s)
        self.assertEqual(self.d.page("11","new")["total"],1)
        self.assertEqual(self.d.page("11","new")["items"][0]["name"],"factory.test")
        self.assertEqual(self.d.con.execute("SELECT COUNT(*) FROM pilot_discoveries").fetchone()[0],7)

    def test_one_russian_retry_only_for_empty_raw_results(self):
        self.provider.side_effect=[[],[{"web":["sever.example"]}]]
        result=self.engine.find("11","автоматика","Екатеринбург",lambda:True)
        self.assertEqual(self.provider.call_args_list[-1].args,("search",{"phrase":"автоматика","city":"Екатеринбург","ru":True}))
        self.assertEqual(self.provider.call_count,2)
        self.assertEqual(result["checked"],1)
        self.assertEqual(result["added"],0)

    def test_failure_messages_distinguish_search_and_site_checks(self):
        for state,message in (("unavailable","недоступ"),("empty","запрос"),("irrelevant","отрасл")):
            self.provider.side_effect=[{"status":state,"hits":[]}]*2
            with self.assertRaisesRegex(NotReady,message):
                self.engine.find("11","автоматика","Пермь",lambda:True)
        self.provider.side_effect=[[{"web":["factory.test"]}],[]]
        result=self.engine.find("11","автоматика","Пермь",lambda:True)
        self.assertEqual(result["details"][0]["status"],"unavailable")
        self.assertEqual(result["unavailable"],1)

    def test_reject_other_city_and_unrelated_homepage_without_losing_valid_site(self):
        self.provider.side_effect=[[{"web":["a.test"],"city_match":False},{"web":["b.test"],"city_match":True},
                                    {"web":["c.test"],"city_match":False}],
            [{"web":["a.test"],"city_match":False,"industry_match":True},
             {"web":["b.test"],"city_match":True,"industry_match":False},
             {"web":["c.test"],"city_match":True,"industry_match":True}]]
        result=self.engine.find("11","автоматика","Пермь",lambda:True)
        self.assertEqual(result["added"],1)
        self.assertEqual(self.d.page("11","new")["items"][0]["web"],["c.test"])
        self.assertNotIn("city_match",self.d.page("11","new")["items"][0])
        self.assertEqual(result["unrelated"],2)

    def test_recent_public_domains_rechecked_after_restart_and_expire(self):
        hits={"status":"ok","hits":[{"web":["abc.test"]}]}
        offline={"status":"unavailable","hits":[]}
        self.provider.side_effect=[hits,[],offline,offline,[{"web":["abc.test"],"name":"Склад Восток",
            "industry_match":True,"city_match":True}],offline,offline,offline,offline]
        self.assertEqual(self.engine.find("11","автоматика","Пермь",lambda:True)["unavailable"],1)
        d=Directory(self.d.con)
        d.publish(self.s)
        engine=Prospecting(d,self.provider,lambda:set())
        second=engine.find("12","автоматика","Пермь",lambda:True)
        self.assertTrue(second["cached"])
        self.assertEqual(second["added"],1)
        self.assertFalse(d.page("11","new")["items"])
        self.assertEqual(engine.find("11","автоматика","Пермь",lambda:True)["added"],0)
        self.assertEqual(self.provider.call_count,7)
        stamp=d.clock()
        d.clock=lambda:stamp+86401
        d.publish(self.s)
        with self.assertRaises(NotReady):
            engine.find("11","автоматика","Пермь",lambda:True)

    def test_public_fallback_contains_only_hostnames_and_matches_the_same_query(self):
        hits={"status":"ok","hits":[{"web":["abc.test"],"emails":["private@abc.test"],"name":"Склад Восток"},
                                    {"web":["sever.example"]}]}
        self.provider.side_effect=[hits,[]]
        self.assertEqual(self.engine.find("11","автоматика","Пермь",lambda:True)["added"],0)
        self.assertEqual(self.d.recent_sites(" Автоматика ","ПЕРМЬ"),["abc.test"])
        self.assertEqual(self.d.recent_sites("автоматика","Тюмень"),[])
        text=str(self.d.con.execute("SELECT * FROM sellbird_search_sites").fetchall())
        for needle in ("private@", "Склад Восток", "автоматика","Пермь","sever.example"):
            self.assertNotIn(needle,text)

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

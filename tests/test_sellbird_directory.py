"""Test the pilot against synthetic companies only. No CRM or WSL requests."""
import sqlite3
import threading
import unittest

from app.sellbird_directory import Directory, Snapshot, NotReady, identifiers


def sample():
    s = Snapshot({"11", "22"})
    s.company("1", "11", {"name":"Север, ООО", "web":["https://www.sever.example/about"], "inn":["5900000001"]})
    s.company("2", "22", {"name":"Запад", "emails":["any@west.example"]})
    s.company("3", "11", {"name":"Восток"})
    s.company("4", "99", {"name":"Третья компания", "inn":["123456789"]})
    s.contact("16", "11", {"name":"Анна", "emails":["a@example.org"], "phones":["8 (912) 123-45-67"]}, ["2","1","3"])
    s.contact("17", "22", {"name":"Другой контакт", "emails":["b@example.org"]}, ["1"])
    s.contact("18", "11", {"name":"Без компании"}, [])
    s.exclude({"name":"Общий заказчик", "emails":["general@mail.ru"]})
    return s


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        self.now=1000
        self.con=sqlite3.connect(":memory:",check_same_thread=False)
        self.addCleanup(self.con.close)
        self.directory=Directory(self.con, clock=lambda:self.now)
        self.directory.publish(sample())

    def test_strict_separate_ownership_no_email_and_many_to_many(self):
        d=self.directory
        data=d.page("11","contacts")
        self.assertEqual(data["total"],2)
        person=next(x for x in data["items"] if x["id"]=="16")
        self.assertEqual({x["id"] for x in person["companies"]},{"1","3"})
        self.assertNotIn("Запад",str(data))
        firms=d.page("11","companies")
        self.assertEqual(firms["total"],2)
        self.assertNotIn("Другой контакт",str(firms))
        self.assertEqual([x["name"] for x in firms["items"][0]["contacts"]],["Анна"])
        self.assertEqual(d.page("11","contacts","без комп")["total"],1)
        self.assertEqual(d.page("11","companies","5900000001")["total"],1)
        self.assertEqual(d.page("99","companies")["total"],0)
        self.assertNotIn("a@example.org",str(d.page("22","companies")))

    def test_all_sources_are_global_and_mail_providers_do_not_collide(self):
        for row in ({"inn":["123456789"]},{"web":["sales.sever.example"]},{"name":"ООО «Север»"},
                    {"web":["WEST.example/"]},{"phones":["+7 912 1234567"]},{"emails":["GENERAL@MAIL.RU"]},
                    {"emails":["another@SEVER.example"]},{"name":"Общий заказчик, АО"}):
            self.assertTrue(self.directory.excluded(row), row)
        self.assertFalse(self.directory.excluded({"emails":["someone.else@mail.ru"]}))
        self.assertFalse(self.directory.excluded({"web":["notsever.example"]}))
        self.assertTrue(identifiers({"web":["пример.рф"]}) & identifiers({"web":["https://www.xn--e1afmkfd.xn--p1ai"]}))

    def test_independent_perm_ru_sites_are_not_the_same_company(self):
        s=sample()
        s.exclude({"web":["https://other.perm.ru/"]})
        self.directory.publish(s)
        self.assertFalse(self.directory.excluded({"emails":["info@factory.perm.ru"]}))
        self.assertTrue(self.directory.excluded({"emails":["info@sales.other.perm.ru"]}))
        s.exclude({"web":["www.factory.perm.ru"]})
        self.assertTrue(self.directory.excluded({"emails":["info@factory.perm.ru"]}))

    def test_new_results_are_claimed_once_and_removed_if_crm_catches_up(self):
        d=self.directory
        barrier=threading.Barrier(2)
        row={"name":"Бирюзовый лес", "web":["forest.example"]}
        def run(uid):
            barrier.wait()
            d.accept(uid,[row])
        jobs=[threading.Thread(target=run,args=(uid,)) for uid in ("11","22")]
        for job in jobs:job.start()
        for job in jobs:job.join(3)
        self.assertEqual(sum(d.page(uid,"new")["total"] for uid in ("11","22")),1)
        self.assertEqual(d.accept("22",[{"name":"Другой", "web":["www.forest.example"]}]),0)
        s=sample()
        s.company("5","22",row)
        d.publish(s)
        self.assertEqual(sum(d.page(uid,"new")["total"] for uid in ("11","22")),0)
        self.assertEqual(d.page("22","companies","лес")["total"],1)

    def test_refresh_replaces_owner_and_stale_sources_stop_search(self):
        d=self.directory
        fresh=Snapshot({"11","22"})
        fresh.company("1","22",{"name":"Север"})
        d.publish(fresh)
        self.assertEqual(d.page("11","companies")["total"],0)
        self.assertEqual(d.page("22","companies")["total"],1)
        d.failed()
        self.assertFalse(d.page("22","companies")["ready"])
        with self.assertRaises(NotReady):d.accept("22",[{"name":"Юг"}])
        d.publish(fresh)
        self.now+=3610
        with self.assertRaises(NotReady):d.excluded({"name":"Юг"})

    def test_no_guessing_from_empty_or_personal_names(self):
        self.assertEqual(self.directory.accept("11",[{},{"name":"ООО"}, {"contact":"Лена"}]),0)
        self.assertEqual(self.directory.accept("11",[{"name":"Новая организация","web":["valid.example"]}]),1)
        self.assertTrue(self.directory.excluded({"emails":["post@valid.example"]}))

    def test_existing_personal_workspace_is_excluded_without_a_copy_of_its_database(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from app.sellbird_directory import workspace_keys
        with TemporaryDirectory() as root:
            data=Path(root)/("f"*32)/"data"
            data.mkdir(parents=True)
            con=sqlite3.connect(data/"sellbird.db")
            con.executescript("""
                CREATE TABLE companies(name,domain,website,phone,external_id);
                CREATE TABLE prospects(company,email,phone);
                CREATE TABLE suppressions(kind,value);
                INSERT INTO companies VALUES('Пример','example.test','','','');
                INSERT INTO prospects VALUES('','single@mail.ru','+7 900 000 00 01');
                INSERT INTO suppressions VALUES('domain','blocked.test');
            """)
            con.close()
            keys=workspace_keys(Path(root))
            self.assertTrue({'site:example.test','phone:79000000001','email:single@mail.ru','site:blocked.test'}<=keys)
            self.assertNotIn('site:mail.ru',keys)

    def test_storage_order_is_preserved_and_reservations_survive_restart(self):
        self.assertEqual(self.directory.accept("11",[{"name":"Новая фирма","web":["restart.test"]}]),1)
        second=Directory(self.con)
        second.publish(sample())
        self.assertEqual(second.page("11","new")["total"],1)
        self.assertEqual(second.page("22","new")["total"],0)
        self.assertTrue(second.excluded({"web":["https://sub.restart.test/contact"]}))

    def test_saving_a_personal_draft_does_not_remove_the_finding_from_its_owner(self):
        d=self.directory
        lead={"name":"Новый завод","web":["factory.example"]}
        self.assertEqual(d.accept("11",[lead]),1)
        snapshot=sample()
        snapshot.include_workspaces(identifiers({"emails":["info@factory.example","other@another.example"]}))
        d.publish(snapshot)
        self.assertEqual(d.page("11","new")["total"],1)
        self.assertTrue(d.excluded({"web":["another.example"]}))
        self.assertEqual(d.accept("22",[lead]),0)
        snapshot.exclude(lead)
        d.publish(snapshot)
        self.assertEqual(d.page("11","new")["total"],0)

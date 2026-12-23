"""Synthetic OData rows and an in-memory dashboard. No live credentials or requests."""
from copy import deepcopy
from datetime import date
from http.client import HTTPMessage
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app import common, employees, engine, server, sync, zup, zup_absences as za

DAY = date(2026, 12, 23)
EMPTY = "0001-01-01T00:00:00"


def key(n):
    return f"00000000-0000-0000-0000-{n:012d}"


def person(n, name="Менеджеров Петр Антонович", physical=11, archived=False):
    return {"Ref_Key":key(n), "Description":name, "ВАрхиве":archived,
            "ФизическоеЛицо_Key":key(physical), "DeletionMark":False}


def state(start, end, status, *, staff=1, doc=40, correction=False, estimate=None, base=None):
    return {"Сотрудник_Key":key(staff), "Состояние":status, "Active":True,
            "Начало":start+"T00:00:00", "Окончание":end+"T00:00:00" if end else EMPTY,
            "ОкончаниеПредположительно":estimate+"T00:00:00" if estimate else EMPTY,
            "Сторно":correction, "Recorder":key(doc),"LineNumber":1,
            "ДокументОснование":key(base or doc)}


CODES = {"ОТ":21, "К":22, "Б":23, "Я":24, "НН":25, "ПР":26, "В":27, "ДО":28, "ОЖ":29}


def day_row(day, code, units=1, staff=1):
    return {"Period":day+"T00:00:00", "Сотрудник_Key":key(staff), "Active":True,
            "ВидУчетаВремени_Key":key(CODES[code]), "Дни":units, "LineNumber":1}


class Sample:
    def __init__(self):
        self.people=[person(1)]
        self.states=[]
        self.table=[]
        self.calls=[]

    def rows(self, entity, where):
        self.calls.append((entity,where))
        if entity == za.STAFF:
            return self.people
        if entity == za.STATES:
            return self.states
        if entity == za.TIMES:
            return self.table
        if entity == za.KINDS:
            return [{"Ref_Key":key(v),"БуквенныйКод":k,"РабочееВремя":k=="Я"} for k,v in CODES.items()]
        raise AssertionError(entity)


class Absences(unittest.TestCase):
    def setUp(self):
        self.cfg={"mode":"live","employees":[
            dict(login="admin",role="manager",name="Админ Тест"),
            dict(login="staff",role="employee",name="Пётр Менеджеров",position="pm",b24_user_id=16,
                 onec_manager="Менеджеров Пётр Антонович",department="ОП",visible=True),
            dict(login="peer",role="employee",name="Коллега Тест",department="ОП",view_dept_kpi=True)],
            "zup":{"base_url":"https://example.test/ZUP","user":"demo","password":"test",
                   "absences":{"enabled":True,"from_month":"2026-12","travel":"display"}}}
        self.db=common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.app=server.App(con=self.db,config=self.cfg)
        self.rules=self.app.rules
        with self.db:
            self.db.execute("UPDATE employees SET view_dept_kpi=1 WHERE login='peer'")
        self.sample=Sample()
        now=patch("app.engine.today",return_value=DAY)
        now.start()
        self.addCleanup(now.stop)

    def sync(self, expect=True):
        with patch.object(za, "Reader", return_value=self.sample):
            self.assertIs(za.refresh(self.db,self.cfg,self.rules,today=DAY),expect)

    def auto(self, login="staff"):
        info=employees.listing(self.db,self.rules,self.cfg)
        return next(e for e in info["employees"] if e["login"]==login)["zup_absences"]

    def periods(self):
        return [(r["from"],r["to"],r["kind"]) for r in self.auto()["periods"]]

    def card(self, month="2026-12"):
        return self.app.employee("staff",month)

    def test_staff_match_has_no_fuzzy_identity_or_cross_account_reuse(self):
        staff=self.cfg["employees"][1]
        cases=[
            ([person(1)], [key(1)]),
            ([person(1),person(2,archived=True)], [key(1),key(2)]),
            ([person(1),person(2,physical=13)], []),
            ([person(2,"Менеджеров Пётр Другой",physical=14)], []),
            ([person(1,"Менеджеров Пётр Антонович"),person(2,"Менеджеров Пётр Олегович",physical=13)], [key(1)]),
        ]
        for rows, expected in cases:
            with self.subTest(expected=expected, count=len(rows)):
                result=za.match_people([staff],rows)
                self.assertEqual(sorted(result["staff"]),expected)
        changed=dict(staff,onec_manager="Прежний Пётр Антонович")
        self.assertEqual(za.match_people([changed],[person(1)])["staff"],[key(1)])
        self.assertEqual(za.match_people([dict(staff,onec_manager="")],[person(1)])["staff"],[key(1)])
        collision=za.match_people([staff,dict(staff,login="other")],[person(1)])
        self.assertTrue(all(not v for v in collision.values()))

    def test_table_overrides_day_and_states_cover_days_after_last_timesheet(self):
        self.sample.states=[
            state("2026-12-01","2026-12-05","ОтпускОсновной"),
            state("2026-12-10","2026-12-12","Болезнь",doc=41),
            state("2026-12-18","2026-12-22","Болезнь",doc=42),
            state("2026-12-28","2027-01-11","ОтпускОсновной",doc=43),
            state("2025-03-19",None,"Работа",doc=44)]
        self.sample.table=[day_row("2026-12-02","К"),day_row("2026-12-03","Я"),
                           day_row("2026-12-04","Б"),day_row("2026-12-07","ДО")]
        self.sync()
        dates=self.periods()
        self.assertIn(("2026-12-02","2026-12-02","travel"),dates)
        self.assertIn(("2026-12-04","2026-12-04","sick"),dates)
        self.assertIn(("2026-12-07","2026-12-07","unpaid"),dates)
        self.assertIn(("2026-12-18","2026-12-22","sick"),dates)
        self.assertIn(("2026-12-28","2027-01-11","vacation"),dates)
        self.assertEqual(self.auto()["status"],"matched")
        dates=self.app.engine._absent_dates(self.app.user("staff"),self.app.engine._ctx("2026-12"))
        self.assertNotIn("2026-12-02",dates)
        self.assertNotIn("2026-12-03",dates)
        self.assertIn("2026-12-04",dates)
        self.assertIsNone(self.card("2026-11")["absence"])
        self.assertEqual(self.card()["absence"]["days"],len(dates))
        self.assertFalse(any("Recorder" in str(record) for record in self.auto()["periods"]))

    def test_transfer_does_not_duplicate_manual_intervals_and_manual_edit_is_preserved(self):
        original=[dict(kind="vacation",**{"from":"2026-12-02","to":"2026-12-03","reason":"ручная запись"}),
                  dict(kind="truancy",**{"from":"2026-12-04","to":"2026-12-04"})]
        self.db.execute("UPDATE employees SET absences=? WHERE login='staff'",(json.dumps(original),))
        self.sample.states=[state("2026-12-01","2026-12-07","Болезнь")]
        self.sync()
        self.sync()
        view=self.card()["absence"]
        self.assertEqual((view["days"],view["truancy_days"]),(4,1))
        self.assertIn("ручная запись",str(view))
        self.assertEqual(len(self.periods()),1)
        self.assertEqual(json.loads(self.db.execute("SELECT absences FROM employees WHERE login='staff'").fetchone()[0]),original)
        admin=next(e for e in employees.listing(self.db,self.rules,self.cfg)["employees"] if e["login"]=="staff")
        self.assertEqual(admin["absences"],original)
        self.assertEqual(admin["zup_absences"]["overlap_days"],3)
        employees.save(self.db,self.rules,admin,"admin",False,server.hash_password)
        employees.apply(self.db,self.cfg,self.rules)
        self.assertEqual(self.card()["absence"],view)
        # Later corrected source periods replace previous automatic rows; never delete manager input.
        self.sample.states=[state("2026-12-08","2026-12-08","Болезнь")]
        self.sync()
        self.assertEqual(self.card()["absence"]["days"],3)
        self.assertEqual(self.periods(),[("2026-12-08","2026-12-08","sick")])

    def test_failures_preserve_snapshot_without_disclosing_staff_or_credentials(self):
        self.sample.states=[state("2026-12-01","2026-12-04","ОтпускОсновной")]
        self.sync()
        before=self.periods()
        self.sample.rows=lambda *_: (_ for _ in ()).throw(Exception("never-show-secret"))
        self.sync(False)
        self.assertEqual(self.periods(),before)
        status=employees.listing(self.db,self.rules,self.cfg)["zup_absence_sync"]
        self.assertTrue(status["error"])
        self.assertNotIn("never-show-secret",str(status))
        self.assertTrue(status["updated"])
        self.assertEqual(self.card()["absence"]["days"],4)
        self.sample=Sample()
        self.sample.states=[state("2026-12-10","2026-12-01","Болезнь")]
        self.sync(False)
        self.assertEqual(self.periods(),before)
        self.sample.states=[state("2026-12-10","2026-12-15","Болезнь",staff=909)]
        self.sync(False)
        self.assertEqual(self.periods(),before)
        self.sample.states=[]
        self.sample.table=[day_row("2026-12-12","Я")]
        self.sync()
        self.assertEqual(self.periods(),[])
        self.assertIsNone(self.card()["absence"])

    def test_storno_return_date_partial_days_and_unknown_absence(self):
        self.sample.states=[state("2026-11-02",None,"ОтпускПоУходуЗаРебенком",estimate="2027-01-31"),
                            state("2026-12-04",None,"Работа",doc=41),
                            state("2026-12-09","2026-12-13","ОтпускОсновной",doc=42),
                            state("2026-12-09","2026-12-13","ОтпускОсновной",doc=43,base=42,correction=True),
                            state("2026-12-09","2026-12-10","ОтпускОсновной",doc=43),
                            state("2026-12-14","2026-12-14","НезнакомыйКод",doc=44)]
        self.sample.table=[day_row("2026-12-15","НН"),day_row("2026-12-16","ПР"),day_row("2026-12-17","Б",.5)]
        self.sync()
        self.assertEqual(self.periods(),[("2026-12-01","2026-12-03","maternity"),
                                        ("2026-12-09","2026-12-10","vacation"),
                                        ("2026-12-15","2026-12-15","unclear"),
                                        ("2026-12-16","2026-12-16","truancy")])
        self.assertGreater(self.auto()["warnings"],0)
        self.assertEqual(self.card()["absence"]["days"],5)
        self.assertEqual(self.card()["absence"]["truancy_days"],1)

    def test_projected_maternity_sick_and_travel_precedence(self):
        self.sample.states=[state("2026-11-01",None,"ОтпускПоУходуЗаРебенком",estimate="2027-03-25")]
        self.sync()
        self.assertTrue(self.card()["absent"])
        self.assertTrue(self.auto()["periods"][0]["estimated"])
        self.assertEqual(self.periods(),[("2026-12-01","2027-03-25","maternity")])
        self.sample.states=[state("2026-12-01","2026-12-05","ОтпускОсновной"),
                            state("2026-12-02","2026-12-04","Командировка",doc=41),
                            state("2026-12-03","2026-12-03","Болезнь",doc=42)]
        self.sync()
        self.assertEqual(self.card()["absence"]["days"],2)
        self.assertEqual(self.periods()[2],("2026-12-03","2026-12-03","sick"))
        self.cfg["zup"]["absences"]["travel"]="excused"
        self.sync()
        self.assertEqual(self.card()["absence"]["days"],4)
        self.cfg["zup"]["absences"]["travel"]="ignore"
        self.sync()
        self.assertEqual(self.card()["absence"]["days"],2)
        self.assertNotIn("travel",str(self.periods()))

    def test_changed_profile_stale_sync_and_disabled_demo(self):
        self.sample.states=[state("2026-12-01","2026-12-07","ОтпускОсновной")]
        self.sync()
        with self.db:
            self.db.execute("UPDATE employees SET b24_user_id=29 WHERE login='staff'")
        employees.apply(self.db,self.cfg,self.rules)
        self.assertIsNone(self.card()["absence"])
        self.assertEqual(self.auto()["status"],"pending")
        self.cfg["mode"]="demo"
        with patch.object(za, "Reader",side_effect=AssertionError("network")) as remote:
            self.assertFalse(za.refresh(self.db,self.cfg,self.rules,today=DAY))
            self.cfg["mode"]="live"
            self.cfg["zup"]["absences"]["enabled"]=False
            self.assertFalse(za.refresh(self.db,self.cfg,self.rules,today=DAY))
            remote.assert_not_called()

    def api(self, who, path):
        h=server.Handler.__new__(server.Handler)
        h.app,h.path = self.app,path
        h.headers=HTTPMessage()
        h.headers["Cookie"]="kpi_session="+self.app.new_session(who)
        h.client_address=("127.0.0.1",1)
        r=h.api_response("GET",path,{"login":"staff","month":"2026-12"})
        self.assertEqual(r.code,200)
        return r.data

    def test_roster_visibility_and_hourly_entrypoint(self):
        self.sample.states=[state("2026-12-01","2026-12-01","Болезнь")]
        with patch.object(za,"Reader",return_value=self.sample), patch.object(za,"office_date",return_value=DAY):
            result=sync.run(self.db,self.cfg)
        self.assertIn("отсутствия",result["message"])
        self.assertIn("zup_absences",str(self.api("admin","/api/staff")))
        for who in ("peer","staff"):
            self.assertNotIn("zup_absences",str(self.api(who,"/api/staff")))
            self.assertNotIn("Больничный",str(self.api(who,"/api/bootstrap")))
        self.assertIn("Больничный",str(self.api("staff","/api/employee")["absence"]))
        other=self.api("peer","/api/employee")["absence"]
        self.assertEqual(other["days"],1)
        self.assertNotIn("Больничный",str(other))
        self.assertNotIn("01.12",str(other))
        for t in ("zup_absence_sync","zup_absence_profiles"):
            raw=str(list(map(tuple,self.db.execute("SELECT * FROM "+t))))
            self.assertNotIn(key(1),raw)
            self.assertNotIn("Менеджеров",raw)

    def test_odata_is_scoped_read_only_and_complete(self):
        self.sample.states=[state("2026-12-01","2026-12-30","ОтпускОсновной")]
        self.sync()
        for entity,where in self.sample.calls:
            if entity in (za.STATES,za.TIMES):
                self.assertIn("Active eq true",where)
                self.assertIn("Сотрудник_Key eq guid'",where)
                self.assertIn("2026-12-01",where)
        with patch("app.zup_hr.http.client.HTTPSConnection") as connector:
            client=za.Reader(self.cfg["zup"])
            conn=connector.return_value
            response=conn.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"value":[]}'
            for resource in (za.STAFF,za.STATES,za.TIMES,za.KINDS):
                client.rows(resource,"false")
                method,uri=conn.request.call_args.args
                self.assertEqual(method,"GET")
                cols=parse_qs(urlsplit(uri).query)["$select"][0]
                self.assertNotRegex(cols,r"Диагноз|Комментарий|Заработок|Сумма|Телефон|Паспорт")
            with self.assertRaises(KeyError):
                client.rows("Catalog_ФизическиеЛица","true")
            response.status=302
            with self.assertRaises(zup.ZupError):
                client.rows(za.TIMES,"false")

    def test_from_november_including_travel_manual_priority_and_no_retroactive_days(self):
        self.cfg["zup"]["absences"].update(from_month="2026-11",travel="excused")
        self.assertEqual(employees.parse_absences([{"kind":"travel","from":"2026-12-01"}])[0]["kind"],"travel")
        self.sample.states=[state("2026-10-28","2026-11-03","Командировка"),
                            state("2026-12-14","2026-12-16","Командировка",doc=41)]
        self.sample.table=[day_row("2026-11-02","К")]
        self.assertIsNone(self.card("2026-10")["absence"])
        before=self.card()
        original=[{"from":"2026-11-02","to":"2026-11-02","kind":"leave","reason":"согласовано"}]
        with self.db:
            self.db.execute("UPDATE employees SET absences=? WHERE login='staff'",(json.dumps(original),))
        self.sync()
        nov=self.card("2026-11")
        self.assertEqual(self.auto()["overlap_days"],1)
        self.assertEqual(self.periods()[0],("2026-11-01","2026-11-03","travel"))
        self.assertIsNone(self.card("2026-10")["absence"])
        self.assertEqual(nov["absence"]["days"],2)
        self.assertIn("согласовано",str(nov["absence"]))
        self.assertIn("Командировка",str(nov["absence"]))
        self.assertIn("ЗУП",str(nov["absence"]))
        after=self.card()
        self.assertEqual(after["absence"]["days"],3)
        def plan(c):
            return [x["target"] for item in c["items"] if item["code"]=="operational_activity"
                    for x in item["components"]]
        self.assertEqual([x-y for x,y in zip(plan(before),plan(after))],[45,30,0])
        employees.apply(self.db,self.cfg,self.rules)
        self.assertEqual(self.card()["absence"],after["absence"])

    def test_partial_day_does_not_remove_a_full_workday_and_suppresses_overlap(self):
        self.cfg["zup"]["absences"]["travel"]="excused"
        self.sample.states=[state("2026-12-01","2026-12-04","ОтпускНеоплачиваемыйПоРазрешениюРаботодателя")]
        self.sample.table=[day_row("2026-12-02","ДО",.5),day_row("2026-12-04","Я"),day_row("2026-12-04","К")]
        self.sync()
        self.assertEqual(self.periods(),[("2026-12-01","2026-12-01","unpaid"),("2026-12-03","2026-12-03","unpaid")])
        self.assertEqual(self.auto()["warnings"],2)

    def test_no_stale_assignment_when_roster_changes_during_get(self):
        self.sample.states=[state("2026-12-04","2026-12-04","ОтпускОсновной")]
        self.sync()
        first=self.periods()
        self.sample.states=[state("2026-12-02","2026-12-02","Болезнь")]
        read=self.sample.rows
        def change(entity,where):
            if entity==za.TIMES:
                with self.db:
                    self.db.execute("UPDATE employees SET b24_user_id=98 WHERE login='peer'")
            return read(entity,where)
        self.sample.rows=change
        self.sync(False)
        self.assertEqual(self.periods(),first)
        with self.db:
            self.db.execute("UPDATE employees SET onec_manager='Сотрудник Второй' WHERE login='staff'")
        employees.apply(self.db,self.cfg,self.rules)
        self.assertEqual(self.auto()["status"],"pending")
        self.assertIsNone(self.card()["absence"])

    def test_empty_directory_and_permission_failure_do_not_erase_a_month(self):
        self.sample.states = [state("2026-12-01","2026-12-31","ОтпускОсновной")]
        self.sync()
        self.sample.people = []
        self.sync(False)
        self.assertTrue(self.card()["absent"])
        self.sample.rows=lambda *_: (_ for _ in ()).throw(zup.ZupError("HTTP 403 https://internal.example/secret"))
        self.sync(False)
        report=employees.listing(self.db,self.rules,self.cfg)["zup_absence_sync"]
        self.assertIn("403",report["error"])
        self.assertNotIn("secret",str(report))
        self.assertTrue(self.card()["absent"])

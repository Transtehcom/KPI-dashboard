"""Monthly Personnel view over append-only recruiting reports."""
import json
import unittest

from app import common, personnel


class MonthsTest(unittest.TestCase):
    def setUp(self):
        self.con=common.connect(":memory:")
        self.addCleanup(self.con.close)
        self.index=personnel.MonthlyReports()

    def add(self, when, rows, *, manual=None, demo=False):
        rec=dict(rows=rows,summary={})
        if not manual:
            rec.update(source="hh-demo" if demo else "hh",quality30={"received":9})
            rec["summary"]={"active":len(rows),"archive":22}
        with self.con:
            self.con.execute("""INSERT INTO personnel_reports(title,created,row_count,payload,is_previous)
                VALUES (?,?,?,?,0)""",(manual or "Срез hh.ru · служебная дата",when,len(rows),json.dumps(rec)))

    @staticmethod
    def vacancy(key,n,response=2):
        return dict(id=str(key),name="Вакансия "+str(key),views=n,responses=response,calls=1)

    def test_december_keeps_inactive_rows_and_latest_count_per_id(self):
        self.add("2026-11-30T12:00:00",[self.vacancy(3,41)])
        self.add("2026-12-01T12:00:00",[self.vacancy(2,8),self.vacancy(1,2)],manual="декабрь 2026")
        self.add("2026-12-03T14:00:00",[self.vacancy(1,10)])
        self.add("2026-12-04T12:00:00",[self.vacancy(1,12)])
        self.add("2026-12-05T12:00:00",[self.vacancy(1,30)],demo=True)
        result=self.index.view(self.con,{})
        self.assertEqual(len(result["months"]),1)
        self.assertEqual(result["months"][0]["month"],"2026-12")
        self.assertEqual(result["months"][0]["views"],20)
        self.assertEqual(result["months"][0]["responses"],4)
        self.assertEqual(result["months"][0]["conversion"],20)
        self.assertEqual(result["months"][0]["count"],2)
        self.assertEqual(result["current"]["title"],"Декабрь 2026")
        self.assertEqual(result["current"]["quality30"]["received"],9)
        self.assertIsNone(result["previous"])
        self.assertEqual(result["revision"],5)
        self.assertEqual(len(personnel.listing(self.con)["reports"]),5)
        self.assertEqual(self.index.view(self.con,{"scope":"active"})["months"][0]["views"],12)
        self.assertEqual(self.index.view(self.con,{"scope":"manual"})["months"][0]["views"],10)

    def test_monthly_navigation_and_ids(self):
        self.add("2026-12-30T17:00:00",[self.vacancy(8,50)])
        self.index.view(self.con,{})
        self.add("2027-01-02T18:00:00",[self.vacancy(8,55)])
        self.add("2027-01-03T18:00:00",[self.vacancy(8,60)])
        data=self.index.view(self.con,{})
        self.assertEqual([x["month"] for x in data["months"]],["2026-12","2027-01"])
        self.assertEqual(data["previous"]["month"],"2026-12")
        self.assertEqual(data["current"]["month"],"2027-01")
        self.assertEqual(data["current"]["rows"][0]["views"],60)
        self.assertIsNone(self.index.view(self.con,{"month":"2026-12"})["previous"])
        self.assertIsNone(self.index.view(self.con,{"compare":"none"})["previous"])
        self.assertEqual(self.index.view(self.con,{"month":"2026-12","compare":"2027-01"})["previous"]["month"],"2027-01")
        for q in ({"month":"2026-11"},{"month":"2026-13"},{"month":"2027-02"},
                  {"scope":"no"},{"compare":"2027-01"},{"month":"x"}):
            with self.assertRaises(ValueError):
                self.index.view(self.con,q)

    def test_missing_is_different_from_zero_and_manual_period_uses_title(self):
        self.add("2026-12-28T15:00:00",[self.vacancy(1,53)],manual="ноябрь 2026")
        self.add("2026-12-29T15:00:00",[self.vacancy(1,53)],manual="Произвольный период")
        self.assertEqual(self.index.view(self.con,{})["months"],[])
        self.add("2027-02-01T15:00:00",[dict(name="A",views=0),dict(name="B",views=0,responses=0)],manual="2026-12")
        out=self.index.view(self.con,{})["months"][0]
        self.assertIsNone(out["responses"])
        self.assertIsNone(out["conversion"])
        self.assertEqual(out["views"],0)
        self.assertEqual(out["month"],"2026-12")

    def test_non_active_vacancies_kept_and_raw_payload_unchanged(self):
        self.add("2026-12-01T10:00:00",[self.vacancy(3,10),self.vacancy(4,17)])
        self.add("2026-12-02T10:00:00",[self.vacancy(3,11)])
        before=personnel.listing(self.con)
        result=self.index.view(self.con,{})
        self.assertEqual(result["months"][0]["views"],28)
        self.assertEqual(result["current"]["summary"]["active"],1)
        self.assertEqual(personnel.listing(self.con),before)

    def test_archive_dates_protect_cutoff_and_keep_one_row_per_id(self):
        self.add("2026-12-17T17:00:00",[self.vacancy(1,10),self.vacancy(2,5),self.vacancy(3,8)],manual="Декабрь 2026")
        self.add("2026-12-18T15:00:00",[self.vacancy(1,12)])
        self.assertEqual(self.index.view(self.con,{})["months"][0]["count"],3)
        closed=[dict(published="2026-11-10T00:00:00",closed="2026-12-10T10:00:00",row={"id":"2","name":"Работа","responses":18}),
                dict(published="2026-10-28T00:00:00",closed="2026-11-28T22:00:00",row=self.vacancy(3,50)),
                dict(published="2026-12-12T00:00:00",closed="2026-12-16T12:00:00",row=self.vacancy(4,17))]
        self.assertEqual(personnel.record_archive(self.con,closed),3)
        result=self.index.view(self.con,{})
        self.assertEqual(result["months"][0]["views"],34)
        self.assertEqual(result["months"][0]["responses"],6)
        self.assertEqual(result["current"]["closed_ids"],["2","4"])
        self.assertEqual([r["id"] for r in result["current"]["rows"]],["1","2","4"])
        self.assertEqual(result["current"]["excluded"],1)
        self.assertEqual(personnel.record_archive(self.con,closed),0)
        self.assertEqual(result["archive_revision"],personnel.archive_version(self.con))
        self.assertEqual(len(personnel.listing(self.con)["current"]["rows"]),1)

    def test_month_only_in_archive_never_fabricates_missing_metrics(self):
        personnel.record_archive(self.con,[dict(published="2026-12-01T10:01:00",
            closed="2026-12-10T10:00:00",row={"id":"14","name":"Специалист","responses":9})])
        item=self.index.view(self.con,{})["months"][0]
        self.assertIsNone(item["views"])
        self.assertIsNone(item["conversion"])
        self.assertEqual(item["responses"],9)

    def test_calendar_access_and_incremental_refresh(self):
        from app import server, employees
        from http.client import HTTPMessage
        cfg={"mode":"demo","employees":[
            dict(login="a",name="Администратор",role="manager"),
            dict(login="b",name="HR",role="employee"),
            dict(login="c",name="Другой",role="employee")]}
        app=server.App(config=cfg,con=self.con)
        with self.con:
            self.con.execute("update employees set view_personnel=1 where login='b'")
        employees.apply(self.con,cfg,app.rules)
        def request(who):
            h=server.Handler.__new__(server.Handler)
            h.app,h.headers=app,HTTPMessage()
            if who:
                h.headers["Cookie"]="kpi_session="+app.new_session(who)
            return h.api_response("GET","/api/personnel",{"calendar":"1"})
        self.add("2026-12-03T11:00:00",[self.vacancy(1,10)])
        self.assertEqual(request(None).code,401)
        self.assertEqual(request("a").data["months"][0]["views"],10)
        self.assertEqual(request("c").code,403)
        self.add("2026-12-03T12:00:00",[self.vacancy(1,12)])
        self.assertEqual(request("b").data["months"][0]["views"],12)
        app.user("b")["view_personnel"]=False
        self.assertEqual(request("b").code,403)

    def test_start_new_month_even_when_counters_were_constant(self):
        from app import hh_sync,hh_connector
        import datetime as dt
        data={"rows":[self.vacancy(8,77)],"summary":{"active":1},"quality":None,"notices":[]}
        stamp=dt.datetime(2026,12,31,23,45,tzinfo=hh_connector.LOCAL).timestamp()
        self.assertEqual(hh_sync.store_snapshot(self.con,data,0,stamp),"updated")
        self.assertEqual(hh_sync.store_snapshot(self.con,data,1,stamp+60),"unchanged")
        self.assertEqual(hh_sync.store_snapshot(self.con,data,1,stamp+3600),"updated")
        self.assertEqual([x["month"] for x in self.index.view(self.con,{})["months"]],["2026-12","2027-01"])

    def test_archive_pages_dates_timezone_and_privacy(self):
        from app import hh_connector as hh
        inputs=[]
        def read(endpoint,params):
            self.assertEqual(endpoint,hh.ARCHIVE)
            i=params["page"]
            inputs.append(i)
            return dict(page=i,pages=2,found=2,items=[dict(id=str(40+i),name="Vacancy",
                archived_at="2026-11-30T22:30:00+00:00",published_at="2026-11-01T10:00:00+05:00",
                counters=dict(responses=0),contact="excluded",resume="excluded")])
        total, vacancies=hh.archived_vacancies(read)
        self.assertEqual((total,inputs),(2,[0,1]))
        self.assertNotIn('excluded',repr(vacancies))
        self.assertEqual(vacancies[0]["closed"],"2026-12-01T03:30:00")
        self.assertEqual(vacancies[0]["row"]["responses"],0)
        self.assertNotIn("views",vacancies[0]["row"])

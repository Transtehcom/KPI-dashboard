"""End-to-end tests for the standalone anonymous check. No portal connection required."""
import http.client
import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import routecheck, server


class RouteCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"test.sqlite"
        replacement = patch.object(routecheck, "DATABASE", self.db)
        replacement.start()
        self.addCleanup(replacement.stop)
        class TestHandler(server.Handler):
            app = SimpleNamespace(config={"mode":"demo"})
        listener = server.DashboardHTTPServer(("127.0.0.1",0), TestHandler)
        self.addCleanup(listener.server_close)
        self.port = listener.server_port
        self.host = f"127.0.0.1:{self.port}"
        threading.Thread(target=listener.serve_forever,args=(.01,),daemon=True).start()
        self.addCleanup(listener.shutdown)

    def call(self, path, data=None, status=200, **headers):
        opts={"Host":self.host,"User-Agent":"Example iPhone","Cookie":"kpi_session=do-not-log"}
        if data is not None:
            data = json.dumps(data).encode()
            opts.update({"Content-Type":"application/json","Origin":"http://"+self.host})
        opts.update(headers)
        with closing(http.client.HTTPConnection("127.0.0.1",self.port,timeout=3)) as client:
            client.request("GET" if data is None else "POST",path,body=data,headers=opts)
            res=client.getresponse()
            body=res.read().decode()
            self.assertEqual(res.status,status,body[:105])
            return body,res.headers

    def start(self):
        page,headers=self.call("/routecheck/")
        self.assertIn("no-store",headers["Cache-Control"])
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertIsNone(headers.get("Set-Cookie"))
        self.assertNotIn("do-not-log",page)
        self.assertNotIn("chatgpt.site",page)
        self.assertNotIn('src="/assets/',page)
        visit, token=re.search(r'data-visit="([a-f0-9]{16})" data-token="([\w-]{32})"',page).groups()
        return dict(visit=visit,token=token,seq=1)

    def report(self, visit):
        samples={k:dict(status="timeout",ms=10000) for k in ("crm","kpi","backup","website")}
        samples["website"]={"status":"response","ms":133}
        return dict(visit,results=samples,elapsed=10153,started=int(time.time()*1000),timing={"dns":3,"tcp":18,"tls":33})

    def test_delivery_echo_and_late_report_after_wifi_reconnect(self):
        session=self.start()
        path="/routecheck/ping?visit="+session["visit"]+"&seq=1&target="
        self.assertEqual(self.call(path+"kpi")[0],"ok")
        body,headers=self.call(path+"backup",Origin="https://kpi.transtehcom.ru",Host="kpi.transtehcom.ru:8443")
        self.assertEqual(headers["Timing-Allow-Origin"],"https://kpi.transtehcom.ru")
        self.assertEqual(headers["Access-Control-Allow-Origin"],"https://kpi.transtehcom.ru")
        self.assertNotIn("do-not-log",body)
        self.assertNotIn("Set-Cookie",headers)
        report=self.report(session)
        self.assertEqual(json.loads(self.call("/routecheck/report",report)[0]),{"ok":True})
        self.call("/routecheck/report",report)
        self.call("/routecheck/report",dict(report,seq=2))
        with closing(sqlite3.connect(self.db)) as db:
            rows=db.execute("SELECT seq,kpi_seen,backup_seen,result FROM checks ORDER BY seq").fetchall()
            self.assertEqual(len(rows),2)
            self.assertTrue(rows[0][1] and rows[0][2])
            self.assertIsNone(rows[1][1])
            self.assertEqual(json.loads(rows[0][3])["results"]["crm"]["status"],"timeout")
            self.assertEqual(db.execute("SELECT device FROM visits").fetchone()[0],"iphone")
            raw="".join(db.iterdump())
            for secret in ("do-not-log","Example iPhone",session["token"],"127.0.0.1"):
                self.assertNotIn(secret,raw)
        self.call("/routecheck/report",status=404)
        self.call("/routecheck/reports",status=404)
        self.call("/routecheck/report",dict(report,elapsed=900),status=409)
        self.call("/routecheck/report",dict(report,token="a"*32),status=403)

    def test_only_bounded_signals_can_be_recorded(self):
        session=self.start()
        report=self.report(session)
        self.call("/routecheck/report",report,status=403,Origin="https://foreign.example")
        self.call("/routecheck/report",report,status=403,Host="foreign.example")
        self.call("/routecheck/report",report,status=415,**{"Content-Type":"text/plain"})
        self.call("/routecheck/report",dict(report,extra="z"*4800),status=413)
        for override in (dict(seq=-1),dict(seq=True),dict(elapsed=-2),dict(url="https://host.test"),
                         dict(timing={"unexpected":300}),dict(results={}),
                         dict(results=dict(report["results"],crm={"status":"bad","ms":0})),
                         dict(results=dict(report["results"],crm={"status":"error","ms":1,"private":"x"}))):
            self.call("/routecheck/report",dict(report,**override),status=400)
        self.call("/routecheck/ping?visit="+session["visit"]+"&seq=1&target=unknown",status=400)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM checks").fetchone()[0],0)
            with db:
                db.execute("UPDATE visits SET issued=0")
        self.call("/routecheck/report",report,status=403)
        self.start()
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM visits").fetchone()[0],1)

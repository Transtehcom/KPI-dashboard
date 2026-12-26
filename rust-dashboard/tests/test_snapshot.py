"""Run with the dashboard's interpreter. Uses temporary, invented data only."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HERE),str(HERE.parent)]
from app import common,server
import snapshot

class Isolation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"source.sqlite"
        con=common.connect(str(self.db))
        with con:
            con.execute("INSERT INTO employees(login,name,admin,visible,position,sort,absences) VALUES ('a','Example',1,1,'pm',1,'[]')")
            con.execute("INSERT INTO users VALUES('a','copied-verifier','test-salt')")
            con.execute("INSERT INTO sessions VALUES('old-private-cookie','a','2099-12-31')")
            con.execute("INSERT INTO plans VALUES('a','2026-12','revenue',100)")
            con.execute("INSERT INTO call_records(id,record_url) VALUES('call-1','https://example.test/discard')")
        con.close()
        self.cfg={"mode":"live","database_path":str(self.db),"server":{"secure_cookie":True},
            "bitrix24":{"webhook":"https://example.test/rest/no-credentials/"},
            "onec":{"password":"secret-password"},"zup":{"password":"secret-password"},
            "letters_sheet":{"url":"https://example.test/not-a-public-link"},
            "marketing":{"author_id":99},"workload":{"day_hours":8}}
        (self.root/"config.json").write_text(json.dumps(self.cfg),encoding="utf-8")
        self.target=self.root/"isolated"

    def test_isolated_copy_has_same_kpi_inputs_without_live_sessions_or_integrations(self):
        snapshot.make(self.root,self.target)
        meta=json.loads((self.target/"snapshot.json").read_text(encoding="utf-8"))
        self.assertTrue(meta.get("letters_sheet",{}).get("url"))
        self.assertNotIn("not-a-public-link",str(meta))
        self.assertNotIn("secret-password",str(meta))
        self.assertNotIn("no-credentials",str(meta))
        self.assertEqual(meta["portal_origin"],"https://example.test")
        self.assertFalse(meta["server"]["secure_cookie"])
        con=sqlite3.connect(self.target/"dashboard.sqlite")
        self.assertEqual(con.execute("select count(*) from sessions").fetchone()[0],0)
        self.assertEqual(con.execute("select value from plans").fetchone()[0],100)
        self.assertEqual(con.execute("select count(*) from users").fetchone()[0],1)
        with con: con.execute("update plans set value=200")
        con.close()
        original=sqlite3.connect(self.db)
        self.assertEqual(original.execute("select value from plans").fetchone()[0],100)
        self.assertEqual(original.execute("select count(*) from sessions").fetchone()[0],1)
        original.close()
        with self.assertRaises(FileExistsError):snapshot.make(self.root,self.target)

    def test_download_url_is_stripped_only_from_private_copy(self):
        snapshot.make(self.root,self.target)
        for file,expected in [(self.db,"https://example.test/discard"),(self.target/"dashboard.sqlite",None)]:
            con=sqlite3.connect(file)
            try:
                self.assertEqual(con.execute("select record_url from call_records where id='call-1'").fetchone()[0],expected)
            finally:con.close()

    def test_web_subtree_cannot_hold_snapshots(self):
        from unittest.mock import patch
        preview=self.root/"test-copy"
        with patch.object(snapshot,"HERE",preview/"rust-dashboard"):
            for root in (self.root,preview):
                folder=root/"web"/"assets"
                folder.mkdir(parents=True)
                with self.assertRaises(ValueError):snapshot.make(self.root,folder/"preview-do-not-create")

    def test_zup_uses_private_fingerprint_and_no_service_url(self):
        from app import zup_absences
        self.cfg["zup"]={"base_url":"https://demo:secret-value@example.test/ZUP?session=123",
                         "absences":{"enabled":True}}
        (self.root/"config.json").write_text(json.dumps(self.cfg),encoding="utf-8")
        con=sqlite3.connect(self.db)
        with con:
            con.execute("INSERT INTO zup_absence_sync(id,source,checked) VALUES(1,?,'2026-12-24')",(zup_absences._source(self.cfg),))
        con.close()
        snapshot.make(self.root,self.target)
        for file in ("roster.json","snapshot.json"):
            meta=json.loads((self.target/file).read_text(encoding="utf-8"))
            self.assertNotIn("secret-value",str(meta))
            self.assertNotIn("base_url",meta["zup"])
        con=sqlite3.connect(self.target/"dashboard.sqlite")
        try:self.assertEqual(con.execute("SELECT source FROM zup_absence_sync").fetchone()[0],zup_absences._source(meta))
        finally:con.close()

    def test_never_uses_source_as_target(self):
        with self.assertRaises((ValueError,FileExistsError)):snapshot.make(self.root,self.root)

if __name__=="__main__":
    unittest.main()

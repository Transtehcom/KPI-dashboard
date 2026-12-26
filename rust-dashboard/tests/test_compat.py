"""An isolated compatibility worker cannot operate on, or write to, the office service."""
from pathlib import Path
import tempfile,unittest,sys,sqlite3,json
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT.parent)]
from app import common,server
import snapshot,compat


@unittest.skipUnless(sys.platform=="win32","Windows WSL audit payload")
class DemoLauncher(unittest.TestCase):
    def test_only_the_original_demo_worker_command_is_permitted(self):
        import subprocess
        from app import sellbird_profiles
        panel=sellbird_profiles.personal_panel("demo","a"*32)
        with patch.object(panel,"_open",side_effect=OSError),patch.object(subprocess,"Popen",side_effect=RuntimeError) as attempt:
            with self.assertRaises(RuntimeError):panel.connect()
        command=attempt.call_args.args[0]
        self.assertEqual(command[-1],"demo")
        line=subprocess.list2cmdline(command)
        for args in (command,line):
            compat.enforce_isolation("subprocess.Popen",(None,args,None,None))
        for change in (line+" extra",line.replace(" demo"," live"),line.replace("Sellbird-Ubuntu","other"),
                       line.replace("a"*32,"wrong"),line.replace("sellbird_workspace_worker.py","worker.py")):
            with self.assertRaises(PermissionError):
                compat.enforce_isolation("subprocess.Popen",(None,change,None,None))
        with self.assertRaises(PermissionError):
            compat.enforce_isolation("subprocess.Popen",("other.exe",line,None,None))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        src=Path(tmp.name)
        self.root=src/"preview"
        (src/"config.json").write_text(json.dumps({"mode":"live","database_path":"input.sqlite"}))
        self.original=common.connect(str(src/"input.sqlite"))
        self.addCleanup(self.original.close)
        with self.original as db:
            db.execute("INSERT INTO employees(login,name,position,admin,visible,sort,absences) VALUES ('boss','Boss','pm',1,1,1,'[]')")
            db.execute("INSERT INTO employees(login,name,position,admin,visible,sort,absences) VALUES ('peer','Peer','pm',0,1,2,'[]')")
        snapshot.make(src,self.root)
        self.worker=compat.Worker(self.root,None)
        self.addCleanup(self.worker.app.con.close)
        self.token=self.worker.app.new_session("boss")

    def get(self,path,token=None,body=None):
        data=json.dumps(body).encode() if body is not None else b''
        info,payload=self.worker.request(dict(method='GET' if body is None else 'POST',
           path=path, query={},token=token or self.token,port=18211),data)
        return info['status'],json.loads(payload)

    def test_isolation_and_cache_version(self):
        current=self.worker.app.con
        rev=lambda:current.execute("select content_rev from ttk_rust_snapshot").fetchone()[0]
        before=rev()
        self.assertEqual(self.get('/api/bootstrap',token='not-a-session')[0],401)
        self.assertEqual(self.get('/api/bootstrap')[1]['me']['login'],'boss')
        self.assertEqual(self.get('/api/presence',body={})[0],200)
        self.assertEqual(rev(),before)
        self.assertEqual(self.get('/api/plan',body={'emp':'peer','month':'2026-12','value':321})[0],200)
        self.assertGreater(rev(),before)
        self.assertEqual(self.original.execute("SELECT COUNT(*) FROM plans").fetchone()[0],0)
        self.assertEqual(current.execute("SELECT value FROM plans").fetchone()[0],321)
        self.assertNotIn("users",self.worker.app.config)

    def test_no_external_action(self):
        for path in ("/api/sync","/api/gpt-send","/api/help","/api/staff/workmail","/api/calls-process",
                     "/api/personnel/hh/begin","/api/supplier-directory/gpt"):
            with self.subTest(path=path):
                with patch("app.sync.start_background",side_effect=AssertionError):
                    self.assertIn(self.get(path,body={})[0],(403,409))
        self.assertEqual(self.get("/api/sync")[0],200)

    def test_refuse_non_preview_database(self):
        temp=self.root/"invalid"
        temp.mkdir()
        (temp/"snapshot.json").write_text(json.dumps({"test_snapshot":1}))
        sqlite3.connect(temp/"dashboard.sqlite").close()
        with self.assertRaises((ValueError,sqlite3.Error)):
            compat.Worker(temp,None)

if __name__=="__main__":
    unittest.main()

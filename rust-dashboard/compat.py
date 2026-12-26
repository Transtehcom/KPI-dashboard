"""Private compatibility worker for the Rust preview. No HTTP listener, sync or delivery."""
import argparse
from contextlib import redirect_stdout, redirect_stderr
from http.client import HTTPMessage
import io
import json
import os
import re
import subprocess
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
from urllib.parse import urlparse

def local_path(p):
    # Rust canonicalize() uses a verbatim Windows path. WSL expects a drive letter.
    value=str(p.resolve(strict=True))
    if sys.platform=="win32" and value.startswith("\\\\?\\") and re.match(r"[a-zA-Z]:\\",value[4:]):
        plain=Path(value[4:])
        if not plain.samefile(p):
            raise ValueError("Unexpected path")
        return plain
    return Path(value)

ROOT = local_path(Path(__file__)).parents[1]
sys.path[:0] = [str(ROOT),str(ROOT/"rust-dashboard")]
from app import common, employees, server, sellbird_panel, sellbird_profiles

sellbird_profiles.WORKER=local_path(sellbird_profiles.WORKER)

def demo_command(executable,argv):
    if sys.platform!="win32" or executable not in (None,"wsl.exe"):
        return False
    if isinstance(argv,str):
        # The Windows audit event receives the formatted command line.
        parts=argv.rsplit(" ",2)
        key=parts[-2] if len(parts)==3 else ""
    elif isinstance(argv,(list,tuple)) and len(argv)>=2:
        key=argv[-2]
    else:
        return False
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{32}",key):
        return False
    def mount(p):
        return "/mnt/"+p.drive[0].lower()+p.as_posix()[2:]
    expected=["wsl.exe","-d","Sellbird-Ubuntu","-u","sellbird","--cd","/tmp","--","env","-i",
              "PATH=/usr/local/bin:/usr/bin:/bin","TTK_WINDOWS_PYTHON="+mount(Path(sys.executable).resolve()),
              "/home/sellbird/app/.venv/bin/python","-I",mount(ROOT/"app"/"sellbird_workspace_worker.py"),key,"demo"]
    return argv==subprocess.list2cmdline(expected) if isinstance(argv,str) else list(argv)==expected

MAX_BODY=14_000_000
BLOCKED = set(Path(__file__).with_name("offline-posts.txt").read_text(encoding="utf-8").splitlines())
NOTE="На локальном стенде внешние действия отключены. Рабочие данные не меняются."


def enforce_isolation(event,args):
    if event=="socket.connect":
        endpoint=args[1]
        if not isinstance(endpoint,tuple) or endpoint[0] not in ("127.0.0.1","::1"):
            raise PermissionError(NOTE)
    if event=="subprocess.Popen":
        if not demo_command(args[0],args[1]):
            raise PermissionError(NOTE)


def encode(data):
    return json.dumps(data,ensure_ascii=False,default=str,allow_nan=False,separators=(",",":")).encode()


class Request(server.Handler):
    """Call the original router in-process. All browser traffic terminates in Rust."""
    def __init__(self,app,request,body):
        self.app=app
        self.command=request["method"]
        self.path=request["path"]
        self.headers=HTTPMessage()
        self.headers["Cookie"]="kpi_session="+request.get("token","")
        port=int(request["port"])
        self.server=SimpleNamespace(server_address=("127.0.0.1",port))
        self.client_address=("127.0.0.1",0)
        self.headers["Host"]=f"127.0.0.1:{port}"
        self.headers["Content-Length"]=str(len(body))
        for key in ("Content-Type","Range","Sec-Fetch-Site","Accept"):
            if key in request.get("headers",{}):
                self.headers[key]=request["headers"][key]
        if not self.headers.get("Content-Type") and self.command=="POST":
            self.headers["Content-Type"]="application/json"
        if "Origin" in request.get("headers",{}):
            self.headers["Origin"]=f"http://127.0.0.1:{port}"
        self.rfile=io.BytesIO(body)
        self.wfile=io.BytesIO()
        self.status=200
        self.out={}

    def send_response(self,status,message=None):
        self.status=status

    def send_header(self,name,value):
        if name.lower() not in ("content-length","date","server","connection","vary","content-encoding"):
            self.out[name]=value

    def end_headers(self):
        pass

    def send_json(self,obj,code=200,cookie=None):
        self.status=code
        self.out["Content-Type"]="application/json; charset=utf-8"
        if cookie:
            self.out["Set-Cookie"]=cookie
        self.wfile.write(encode(obj))

    def result(self):
        return {"status":self.status,"headers":self.out},self.wfile.getvalue()


class Worker:
    def __init__(self,root,dll):
        self.root=Path(root).resolve(strict=True)
        cfg=json.loads((self.root/"snapshot.json").read_text(encoding="utf-8"))
        if cfg.get("test_snapshot")!=1 or cfg.get("sellbird_drafts_only") is not True:
            raise ValueError("This worker needs a local-only snapshot")
        file=(self.root/"dashboard.sqlite").resolve(strict=True)
        if file.parent!=self.root:
            raise ValueError("Invalid snapshot path")
        db=sqlite3.connect(file.as_uri()+"?mode=rw",uri=True,timeout=18,check_same_thread=False)
        db.row_factory=sqlite3.Row
        try:
            row=db.execute("SELECT captured_at,staff_rev FROM ttk_rust_snapshot WHERE id=1").fetchone()
            if not row or row[0]!=cfg.get("captured_at"):
                raise ValueError("Snapshot identifier mismatch")
            self.generation=row[1]
            db.execute("PRAGMA cache_size=-48000")
            db.execute("PRAGMA temp_store=MEMORY")
            cfg["database_path"]=str(file)
            self.app=server.App(config=cfg,con=db)
        except Exception:
            db.close()
            raise
        self.app.refresh_money=self.app.refresh_suppliers=self.app.refresh_supplier_directory=lambda:False
        if dll:
            import score_bridge
            score_bridge.install(self.app,str(dll))

    def reload(self):
        revision=self.app.con.execute("SELECT staff_rev FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
        if self.generation!=revision:
            employees.apply(self.app.con,self.app.config,self.app.rules)
            self.generation=revision


    def request(self,req,raw):
        self.reload()
        h=Request(self.app,req,raw)
        path,method=h.path,h.command
        if path.startswith("/sellbird/") or urlparse(path).path=="/sellbird":
            # Never open the employee's live workspace from this port.
            demo=dict(self.app.config,mode="demo",sellbird_drafts_only=True,sellbird_external_mail=False)
            h.app=SimpleNamespace(config=demo,con=self.app.con,lock=self.app.lock,
                                  session_user=self.app.session_user)
            sellbird_panel.serve(h,urlparse(path))
        elif not path.startswith("/api/"):
            h.send_json({"error":"Не найдено"},404)
        elif method=="POST" and (path in BLOCKED or path.startswith("/api/personnel/hh/")):
            h.send_json({"error":NOTE},409)
        elif path=="/api/calendar":
            h.send_json({"date":req["query"].get("date") or common.today().isoformat(),
                         "unavailable":NOTE})
        elif path in ("/api/login","/api/logout"):
            h.send_json({"error":"Вход обслуживает сервер Rust."},403)
        else:
            result=h.api_response(method,path,req["query"])
            if isinstance(result,server.FileResponse):
                h.send_header("Content-Type",result.content_type)
                if result.content_type.startswith("text/javascript"):
                    h.send_header("Cross-Origin-Resource-Policy","same-origin")
                else:
                    h.send_header("Content-Disposition",'attachment; filename="'+result.filename+'"')
                h.wfile.write(result.body)
            elif result is not None:
                h.send_json(result.data,result.code,result.cookie)
        return h.result()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--dll",type=Path)
    args=parser.parse_args()
    stdin,stdout=sys.stdin.buffer,sys.stdout.buffer
    sys.addaudithook(enforce_isolation)
    with open(os.devnull,"w",encoding="utf-8") as quiet,redirect_stdout(quiet),redirect_stderr(quiet):
        worker=Worker(args.root,args.dll)
        while True:
            line=stdin.readline(1<<18)
            if not line: break
            if not line.endswith(b"\n"): raise ValueError("Invalid frame")
            meta=json.loads(line)
            n=meta.get("size",0)
            if type(n)!=int or not 0<=n<=MAX_BODY: raise ValueError("Invalid body length")
            body=stdin.read(n)
            if len(body)!=n: break
            try:
                info,data=worker.request(meta,body)
            except Exception:
                info,data=dict(status=500,headers={"Content-Type":"application/json; charset=utf-8"}),encode({"error":"Ошибка расчёта на стенде"})
            finally:
                if worker.app.con.in_transaction:
                    worker.app.con.rollback()
            stdout.write(encode(dict(info,size=len(data)))+b"\n")
            stdout.write(data)
            stdout.flush()
        worker.app.con.close()


if __name__=="__main__":
    main()

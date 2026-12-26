"""Differential HTTP check. Only an ephemeral second copy has synthetic test accounts.
No external calls. Only paths, item counts, aggregate timings and field names leave the test.
"""
from pathlib import Path
import argparse,contextlib,copy,datetime as dt,gc,http.client,json,os,secrets,sqlite3
import statistics,subprocess,sys,tempfile,threading,time
from urllib.parse import urlencode,urlsplit
from test_http import ROOT,launch,shutdown,send
from app import common,server
from snapshot import native_roster

IMMUTABLE=("/api/bootstrap","/api/staff","/api/overview","/api/employee","/api/employee-trend",
    "/api/calls","/api/listen-log","/api/calls-job","/api/calls-auto","/api/workload","/api/suppliers",
    "/api/supplier-directory","/api/carriers","/api/money","/api/funnel","/api/call-funnel","/api/metrics",
    "/api/personnel","/api/personnel/version","/api/hr-summary","/api/operations","/api/operations/document",
    "/api/operations/price-comparison","/api/operations/prices","/api/kpi-deleted","/api/sync")


def create_fixture(source,target,as_employee=None):
    cfg=json.loads((source/"snapshot.json").read_text(encoding="utf-8"))
    assert cfg.get("test_snapshot")==1 and cfg["sellbird_drafts_only"] is True
    assert target.resolve()!=source.resolve() and not (target/"dashboard.sqlite").exists()
    with contextlib.closing(sqlite3.connect((source/"dashboard.sqlite").resolve().as_uri()+"?mode=ro",uri=True)) as src:
        src.execute("PRAGMA query_only=ON")
        with contextlib.closing(sqlite3.connect(target/"dashboard.sqlite")) as db:
            src.backup(db,pages=16384)
            db.row_factory=sqlite3.Row
            secret=secrets.token_urlsafe(34)
            pwd,salt=server.hash_password(secret)
            with db:
                if as_employee:
                    db.execute("UPDATE employees SET admin=0 WHERE position=?",(as_employee,))
                db.execute("DELETE FROM sessions")
                db.execute("DELETE FROM users")
                db.execute("INSERT INTO users SELECT login,?,? FROM employees",(pwd,salt))
            native_roster(target,db,cfg)
    (target/"snapshot.json").write_text(json.dumps(cfg,ensure_ascii=False),encoding="utf-8")
    return cfg,secret


@contextlib.contextmanager
def pair(source,native_only=False,as_employee=None):
    with tempfile.TemporaryDirectory(prefix="rust-compare-",dir=source.parent) as tmp:
        target=Path(tmp)
        cfg,secret=create_fixture(source,target,as_employee)
        db=sqlite3.connect(target/"dashboard.sqlite",check_same_thread=False,timeout=10)
        db.row_factory=sqlite3.Row
        class Oracle(server.Handler):
            app=server.App(con=db,config=cfg)
            app.refresh_money=app.refresh_suppliers=app.refresh_supplier_directory=lambda:False
            def do_POST(self):
                if self.path not in ("/api/login","/api/logout"):return self.send_error(403)
                return super().do_POST()
            def do_GET(self):
                if urlsplit(self.path).path not in IMMUTABLE:return self.send_error(403)
                return super().do_GET()
        with server.DashboardHTTPServer(("127.0.0.1",0),Oracle) as reference:
            thread=threading.Thread(target=reference.serve_forever,daemon=True)
            thread.start()
            native,port=launch(target,mode=["--native-only"] if native_only else [])
            try:
                yield Oracle.app,secret,reference.server_port,port
            finally:
                shutdown(native)
                reference.shutdown()
                thread.join(3)
                db.close()
                for _ in range(50):
                    try:
                        with sqlite3.connect(target/"dashboard.sqlite",timeout=.1) as chk:
                            chk.execute("PRAGMA wal_checkpoint(PASSIVE)")
                        chk.close()
                        break
                    except sqlite3.Error:
                        time.sleep(.1)


def login(port,user,pwd):
    status,h,b=send(port,"/api/login",{"login":user,"password":pwd})
    assert status==200,status
    return h["set-cookie"].split(";",1)[0]


def differences(a,b,path="",limit=8):
    result=[]
    ids_a,ids_b=set(),set()
    def visit(x,y,where):
        if where.endswith("/presence/id") and isinstance(x,str) and isinstance(y,str):
            if len(x)!=16 or len(y)!=16 or x in ids_a or y in ids_b:
                result.append(where+" invalid identity")
            ids_a.add(x)
            ids_b.add(y)
            return
        if "/late_intervals/" in where and where.endswith("/end") and x==a.get("generated") and y==b.get("generated"):
            return
        if len(result)>=limit or x==y:return
        if isinstance(x,dict) and isinstance(y,dict):
            for k in set(x)|set(y):
                public=k if isinstance(k,str) and k.isascii() and len(k)<=25 and not any(ch.isdigit() for ch in k) else "*"
                if k not in x or k not in y:result.append(where+"/"+public+" missing")
                else:visit(x[k],y[k],where+"/"+public)
                if len(result)>=limit:break
        elif isinstance(x,list) and isinstance(y,list):
            if len(x)!=len(y):result.append(where+" length")
            for n,(u,v) in enumerate(zip(x,y)):
                visit(u,v,where+"/"+str(n))
                if len(result)>=limit:break
        elif isinstance(x,str) and isinstance(y,str) and where.rsplit("/",1)[-1] in ("generated","generated_at","cutoff","now","asof"):
            try:
                if abs((dt.datetime.fromisoformat(x)-dt.datetime.fromisoformat(y)).total_seconds())<=30:return
            except (TypeError,ValueError):pass
            result.append(where)
        else:result.append(where)
    visit(a,b,path)
    return result


def selections(app,area):
    emp=[e for e in app.config['employees'] if e.get("position") and e.get("visible")]
    db=app.con
    if area in ("all","core"):
        for key in ["bootstrap","staff","overview","workload?view=home","workload","calls","calls-job","calls-auto","listen-log",
                    "money","personnel?calendar=1","personnel/version?calendar=1","hr-summary","sync"]:
            yield key,"/api/"+key
        for viewer in emp:
            yield "employee-"+viewer["position"],"/api/employee?"+urlencode({"login":viewer["login"]})
            yield "trend-"+viewer["position"],"/api/employee-trend?"+urlencode({"login":viewer["login"],"year":"2026"})
    if area=="cards":
        for period in ("2026-12","2026-11","2026-07","2027-01"):
            for viewer in emp:
                yield "employee-"+viewer["position"]+"-"+period,"/api/employee?"+urlencode({"login":viewer["login"],"month":period})
    if area=="deleted":
        for period in ("2026-12","2026-11","2026-10","2026-08","2026-07"):
            for viewer in emp:
                yield "deleted-"+viewer["position"]+"-"+period,"/api/kpi-deleted?"+urlencode({"login":viewer["login"],"month":period})
    if area=="full-cards":
        day=dt.date.today().replace(day=1)
        for _ in range(14):
            month=day.strftime("%Y-%m")
            for viewer in emp:
                yield "employee-"+viewer["position"]+"-"+month,"/api/employee?"+urlencode({"login":viewer["login"],"month":month})
            day=(day-dt.timedelta(days=1)).replace(day=1)
    if area=="history":
        period=dt.date.today().replace(day=1)
        for _ in range(14):
            month=period.strftime("%Y-%m")
            yield "overview-"+month,"/api/overview?month="+month
            for viewer in emp:
                yield "trend-"+viewer["position"]+"-"+month,"/api/employee-trend?"+urlencode({"login":viewer["login"],"month":month})
            period=(period-dt.timedelta(days=1)).replace(day=1)
    if area in ("all","partners"):
        yield "carriers","/api/carriers"
        yield "supplier-directory","/api/supplier-directory"
        for term in ("урал","ё","ооо перм","резервный запрос"):
            yield "directory-filter","/api/supplier-directory?"+urlencode({"search":term})
        for label,table in (("buy","supplier_lines"),("quote","supplier_quotes")):
            specs={"mode":"requests"} if label=="quote" else {}
            for extra in ({},{"not_bought":"1"},{"search":"болт"},{"date_from":"2026-10-01","date_to":"2026-11-07"},{"partner":"0-missing"}):
                yield label+"-list","/api/suppliers?"+urlencode({**specs,**extra})
            for partner,item in db.execute(f"SELECT partner_key,item_key FROM {table} GROUP BY partner_key,item_key ORDER BY COUNT(*) DESC LIMIT 5"):
                for extra in ({},{"item":item}):
                    yield label+"-item","/api/suppliers?"+urlencode({**specs,"partner":partner,**extra})
    if area in ("all","funnels"):
        for kind in ("leads","deals","marketing","tenders"):
            for extra in ({"mode":"fact"},{"mode":"date"},{"date_field":"created","date_from":"2026-11-01","date_to":"2026-11-30"}):
                yield "funnel-"+kind,"/api/funnel?"+urlencode({"kind":kind,**extra})
        yield "call-funnel","/api/call-funnel?"+urlencode({"login":",".join(e['login'] for e in emp)})
    if area in ("all","metrics"):
        for kind in ("logistics","sales","supply"):
            yield "metrics-"+kind,"/api/metrics?kind="+kind
    if area in ("all","operations"):
        for kind in ("sales","supply"):
            # Same closed day removes dynamic age/cutoff skew between sequential requests.
            closed=(dt.date.today()-dt.timedelta(days=1)).isoformat()
            yield "operations-"+kind,"/api/operations?kind="+kind+"&date_to="+closed


def measure(port,cookie,url):
    started=time.perf_counter()
    code,h,b=send(port,url,cookie=cookie)
    elapsed=round((time.perf_counter()-started)*1000,2)
    return code,h.get("x-ttk-engine","ref"),h.get("x-ttk-cache","none"),elapsed,json.loads(b)


def fixed_fact_order():
    """Only for a separate diagnostic pass: give both calculations the same tie order.
    Python's set(by_rec) makes the first 300 equal-price IDs vary between processes.
    No filters, records, money, status, timestamps or output sorting are changed.
    """
    from app import funnel
    original=funnel._fact_rows
    def in_read_order(con,entity,date_from,date_to):
        result,moves=original(con,entity,date_from,date_to)
        ids={row["id"]:row for row in result}
        return [ids[code] for (code,) in con.execute("SELECT id FROM fact_records WHERE entity=?",(entity,)) if code in ids],moves
    funnel._fact_rows=in_read_order

def run(source,area,repeat,role,native_only=False):
    record=[]
    with pair(source,native_only,role if role!="manager" else None) as (app,secret,oracle,port):
        person=next(e for e in app.config["employees"] if
                    (e["role"]=="manager" if role=="manager" else e["role"]!="manager" and e.get("position")==role))
        a,b=[login(p,person["login"],secret) for p in (oracle,port)]
        for label,path in selections(app,area):
            left=measure(oracle,a,path)
            right=measure(port,b,path)
            diffs=differences(left[4],right[4])
            if left[0]!=right[0]:diffs.append(f"Status {left[0]} != {right[0]}")
            if left[0]>=500:diffs.append("Oracle error")
            warm=[]
            if not diffs and right[0]==200:
                for _ in range(repeat):
                    again=measure(port,b,path)
                    warm.append((measure(oracle,a,path)[3],again[3]))
                    if differences(again[4],right[4]):diffs.append("Repeated read changed")
            row=dict(route=label,role=role,code=right[0],engine=right[1],cache=right[2],diff=diffs,python_ms=left[3],rust_ms=right[3],
                     warm_py=statistics.median(p[0] for p in warm) if warm else None,
                     warm_rust=statistics.median(p[1] for p in warm) if warm else None)
            print(label,right[0],right[1],right[2],left[3],right[3],row["warm_py"],row["warm_rust"],diffs[:4],flush=True)
            record.append(row)
    print("MATCH",sum(not r["diff"] for r in record),"/",len(record),flush=True)
    return record


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--area",default="all")
    p.add_argument("--repeat",type=int,default=0)
    p.add_argument("--role",default="manager")
    p.add_argument("--output",type=Path)
    p.add_argument("--native-only",action="store_true")
    p.add_argument("--equal-id-order",action="store_true")
    args=p.parse_args()
    if args.equal_id_order:
        fixed_fact_order()
        print("Diagnostic: equal reference input order for fact funnels")
    rows=run(args.data.resolve(),args.area,args.repeat,args.role,args.native_only)
    for row in rows:
        row["reference_order"]="sql" if args.equal_id_order else "original"
    if args.output:args.output.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    sys.exit(0 if rows and all(not row["diff"] for row in rows) else 1)

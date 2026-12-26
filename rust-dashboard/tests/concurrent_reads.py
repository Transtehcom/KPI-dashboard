"""Exercise real HTTP concurrency and role changes on disposable synthetic logins only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
from pathlib import Path
import statistics
import time

from compare import differences, login, measure, pair
from test_http import send


def check(source,workers,cycles):
    with pair(source,native_only=True) as (app,secret,original,rust):
        people=app.config["employees"]
        boss=next(p for p in people if p["role"]=="manager")
        staff=[p for p in people if p.get("position") and p["role"]!="manager" and p.get("visible")]
        principals=[boss,*staff]
        assert len(principals)>=2
        credentials=[(login(original,e["login"],secret),login(rust,e["login"],secret)) for e in principals]
        public="/api/overview"
        urls=[public,"/api/employee-trend","/api/employee","/api/workload?view=home","/api/calls"]
        reference={}
        for i,(cookie,_) in enumerate(credentials):
            for url in urls:
                code,_,_,_,value=measure(original,cookie,url)
                assert code in (200,403,404)
                reference[i,url]=code,value

        def verify(job):
            i,url=job
            code,engine,cache,ms,got=measure(rust,credentials[i][1],url)
            expected,value=reference[i,url]
            assert code==expected and engine=="rust",(i,url,code,expected,engine)
            assert not differences(value,got),(i,url,differences(value,got))
            return ms,cache

        jobs=[(i,url) for _ in range(cycles) for url in urls for i in range(len(credentials))]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            start=time.perf_counter()
            timing=list(pool.map(verify,jobs))
            elapsed=time.perf_counter()-start
        times=sorted(row[0] for row in timing)
        cache=Counter(row[1] for row in timing)
        print("Matched",len(jobs),"requests",len(credentials),"accounts",workers,"workers",
              "median_ms",round(statistics.median(times),2),"p95_ms",times[int(.95*len(times))],
              "elapsed_s",round(elapsed,2),dict(cache),flush=True)

        manager=credentials[0][1]
        assert measure(rust,manager,public)[0]==200
        # The oracle and the preview use the same second copy. No changes survive pair().
        marker=app.con.execute("SELECT COUNT(*) FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
        assert marker==1 and secret and source.resolve()!=Path(app.con.execute("PRAGMA database_list").fetchone()[2]).parent.resolve()
        with app.con:
            app.con.execute("UPDATE employees SET admin=0 WHERE login=?",(boss["login"],))
        assert measure(rust,manager,public)[0] in (401,403),"stale manager access"
        employee=credentials[-1][1]
        assert send(rust,"/api/logout",{},cookie=employee)[0]==200
        for url in urls:
            assert measure(rust,employee,url)[0]==401,"cached response after logout"
        print("Revocation and logout verified")

if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--data",type=Path,required=True)
    cli.add_argument("--workers",type=int,default=8,choices=range(2,17))
    cli.add_argument("--cycles",type=int,default=4,choices=range(1,11))
    args=cli.parse_args()
    check(args.data.resolve(),args.workers,args.cycles)

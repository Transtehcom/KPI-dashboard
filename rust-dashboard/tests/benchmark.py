"""Median of paired local HTTP reads. Use an isolated copy and compare the answers first."""
import argparse
import datetime as dt
import json
from pathlib import Path
from statistics import median
from urllib.parse import urlencode

from compare import differences, login, measure, pair

def routes(app):
    yield "overview","/api/overview"
    yield "workload-home","/api/workload?view=home"
    yield "workload","/api/workload"
    yield "suppliers","/api/supplier-directory"
    yield "purchases","/api/suppliers"
    yield "requests","/api/suppliers?mode=requests"
    yield "calls","/api/calls"
    yield "sales-funnel","/api/funnel?kind=deals&mode=date"
    yield "marketing-funnel","/api/funnel?kind=marketing"
    yield "sales-metrics","/api/metrics?kind=sales"
    yield "logistics-metrics","/api/metrics?kind=logistics"
    yield "money","/api/money"
    yield "personnel","/api/personnel?calendar=1"
    for role in ["pm","tender","supply","logistics","hr","marketing"]:
        person=next((e for e in app.config["employees"] if e.get("position")==role and e.get("visible")),None)
        if person:
            yield "card-"+role,"/api/employee?"+urlencode({"login":person["login"]})
    closed=(dt.date.today()-dt.timedelta(days=1)).isoformat()
    for kind in ("sales","supply"):
        yield "operations-"+kind,"/api/operations?kind="+kind+"&date_to="+closed


def benchmark(source,repeats):
    results=[]
    with pair(source,native_only=True) as (app,secret,original,rust):
        person=next(e for e in app.config["employees"] if e["role"]=="manager")
        ports=[(port,login(port,person["login"],secret)) for port in (original,rust)]
        for label,url in routes(app):
            cold,warm=[],[]
            for ordinal in range(repeats):
                # Empty only request-level caches. Both processes keep their OS file cache.
                for name in ("_report_cache","_operations_cache"):
                    getattr(app,name,{}).clear()
                current=url+("&" if "?" in url else "?")+"__measurement="+str(ordinal)
                def read(reverse,retry=True):
                    started=dt.datetime.now().isoformat(timespec="minutes")
                    refs=ports[::-1] if reverse else ports
                    pair_result=[measure(port,cookie,current) for port,cookie in refs]
                    if reverse:pair_result.reverse()
                    a,b=pair_result
                    assert a[0]==b[0]==200 and b[1]=="rust",(label,a[:3],b[:3])
                    diff=differences(a[4],b[4])
                    # The sales panel displays wall time truncated to a minute.
                    # Rerun a pair that straddled the minute instead of ignoring this field.
                    if retry and diff==["/panel/now"] and started!=dt.datetime.now().isoformat(timespec="minutes"):
                        return read(reverse,False)
                    assert not diff,(label,diff)
                    return (a[3],b[3],b[2])
                fresh=read(ordinal%2)
                assert fresh[2]=="miss",(label,fresh)
                cold.append(fresh)
                hot=read(not ordinal%2)
                # Re-enter the time window if the 30-second cache epoch changed.
                if hot[2]=="miss":hot=read(False)
                assert hot[2]=="hit",(label,hot)
                warm.append(hot)
            row={"report":label,"samples":repeats}
            for series,values in (("cold",cold),("warm",warm)):
                for index,service in enumerate(("python","rust")):
                    row[series+"_"+service+"_ms"]=round(median(r[index] for r in values),2)
                row[series+"_factor"]=round(row[series+"_python_ms"]/row[series+"_rust_ms"],2)
            results.append(row)
            print(label,*(val for key,val in row.items() if key not in ("report","samples")),flush=True)
    return results

if __name__=="__main__":
    arg=argparse.ArgumentParser()
    arg.add_argument("--data",type=Path,required=True)
    arg.add_argument("--repeat",type=int,default=5,choices=range(3,12))
    arg.add_argument("--out",type=Path)
    opt=arg.parse_args()
    result=benchmark(opt.data.resolve(),opt.repeat)
    if opt.out:
        with opt.out.open("x",encoding="utf-8") as file:
            json.dump(result,file,ensure_ascii=False,indent=2)

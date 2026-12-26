"""Confirm what varies with Python's set order, including ties crossing the 300 row limit."""
import argparse
from decimal import Decimal
from pathlib import Path
from compare import pair,login,measure,differences,fixed_fact_order

def check(raw,native):
    # Compare visible values and record identity. Rows outside the first 300 are checked
    # separately by repeating the reference with the exact database encounter order.
    money=Decimal(0)
    reordered=truncated=0
    def totals(x,y):
        nonlocal money
        assert type(x)==type(y) or isinstance(x,(int,float)) and isinstance(y,(int,float))
        if x==y:return
        if isinstance(x,dict):
            assert x.keys()==y.keys()
            for k in x:
                if k in ("amount","total_amount") and x[k]!=y[k]:
                    diff=abs(Decimal(str(x[k]))-Decimal(str(y[k])))
                    assert diff<Decimal("0.005"),"Amount changed by at least half a kopeck"
                    assert round(x[k],2)==round(y[k],2),"Amount differs in kopecks"
                    money=max(money,diff)
                elif k!="deals":totals(x[k],y[k])
            return
        if isinstance(x,list):
            assert len(x)==len(y)
            for u,v in zip(x,y):totals(u,v)
            return
        raise AssertionError("Unexpected value difference in summary")
    for a,b in zip(raw["sections"],native["sections"]):
        left,right=a["deals"],b["deals"]
        assert [x["amount"] for x in left]==[x["amount"] for x in right]
        groups=[{entry["id"]:entry for entry in subset} for subset in (left,right)]
        assert len(groups[0])==len(left) and len(groups[1])==len(right)
        for key in groups[0].keys() & groups[1].keys():
            assert groups[0][key]==groups[1][key]
        for group,other in (groups,groups[::-1]):
            for key in group.keys()-other.keys():
                assert len(left)==300 and group[key]["amount"]==left[-1]["amount"]
        reordered+=sum(x["id"]!=y["id"] for x,y in zip(left,right))
        truncated+=len(groups[0].keys()-groups[1].keys())
        # For equal amounts and counts Python also sorts managers in arrival order.
        for section in (a,b):
            section["by_responsible"].sort(key=lambda row:str((row["login"],row["name"])))
            section["by_stage"].sort(key=lambda row:str((row["category"],row["stage"])))
    totals(raw,native)
    return reordered,truncated,money

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--data",type=Path,required=True)
    opt=p.parse_args()
    with pair(opt.data.resolve(),native_only=True) as (app,secret,original,rust):
        person=next(e for e in app.config["employees"] if e["role"]=="manager")
        first,second=[login(port,person["login"],secret) for port in (original,rust)]
        paths=["/api/funnel?kind="+kind+"&mode=fact" for kind in ("leads","deals")]
        for url in paths:
            a,b=measure(original,first,url),measure(rust,second,url)
            assert a[0]==b[0]==200 and b[1]=="rust"
            print(url,"order changes, boundary replacements, max absolute RUB deviation",*check(a[4],b[4]),flush=True)
        fixed_fact_order()
        for url in paths:
            a,b=measure(original,first,url),measure(rust,second,url)
            assert not differences(a[4],b[4])
            print(url,"identical when ordered by database read order")

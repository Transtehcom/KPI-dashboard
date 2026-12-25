"""Private HR roster and probation results. Individual names never enter shared summaries."""
from collections import Counter
import datetime as dt
import json
import re

from .common import month_bounds
from .hr_hiring import event_key
from .hr_trial import _periods, shift
from .kpi_review import RecordReview


def due_date(hire):
    term=hire.duration
    if term is None or term<=0 or term>120 or not float(term).is_integer():
        return None
    return shift(hire.day,int(term))


def _words(text):
    return re.findall(r"[^\W\d_]+",str(text or "").casefold().replace("ё","е"))


def inactive_names(config, names):
    """Use inactive B24 status only as corroboration, never as the termination date."""
    if not names or not config.get("bitrix24",{}).get("webhook"):
        return set()
    from .marketing_source import Reader
    try:
        reader=Reader(config["bitrix24"])
        users=reader.list_all("user.get",{"FILTER":{"ACTIVE":False,"USER_TYPE":"employee"},
            "select":["ID","NAME","LAST_NAME","SECOND_NAME","ACTIVE"]})
        matches=Counter()
        for u in users:
            if u.get("ACTIVE") not in (False,"N","0",0):
                continue
            surname=_words(u.get("LAST_NAME"))
            first=_words(u.get("NAME"))
            if not surname or not first:
                continue
            middle=_words(u.get("SECOND_NAME"))
            for key in names:
                words=_words(key)
                if (words[:2]==[surname[0],first[0]] and
                        (len(words)<3 or not middle or words[2]==middle[0])):
                    matches[key]+=1
        return {name for name,count in matches.items() if count==1}
    except Exception as exc:
        print("HR · не удалось подтвердить статус Б24",type(exc).__name__,flush=True)
        return set()


def snapshots(months,asof,hires,exits,config):
    periods=[(h,e) for h,e in _periods(hires,exits,asof) if h is not None]
    inactive=inactive_names(config,{h.name for h,e in periods if h.name and e and due_date(h) and e.day<due_date(h)})
    result={}
    for month in months:
        first,last=month_bounds(month)
        at=min(asof,last)
        if at<first:
            continue
        rows=[]
        adaptation_only=[]
        for h,e in periods:
            if h.day>at:
                continue
            left=e.day if e and e.day<=at else None
            due=due_date(h)
            active=not left and at<shift(h.day,3)
            failed=bool(due and left and left<due)
            outcome=left if failed else due
            decided=bool(outcome and first<=outcome<=at)
            if not (active or decided or first<=h.day<=at):
                # Longer trials still need the adaptation deadline month. Keep the two rosters separate.
                if (due and first<=shift(h.day,3)<=at and (not left or left>=first)):
                    adaptation_only.append(dict(event=event_key(h),name=h.name or "",position=h.position,
                       hire=h.day.isoformat(),end=due.isoformat(),no_trial=False,
                       left=left.isoformat() if left else None))
                continue
            rows.append(dict(event=event_key(h),name=h.name or "",position=h.position,
                hire=h.day.isoformat(),end=due.isoformat() if due else None,
                no_trial=h.duration==0,left=left.isoformat() if left else None,
                b24_inactive=bool(left and h.name in inactive),
                tenure=((left or at)-h.day).days,
                remaining=max(0,(due-at).days) if due and not left else None,
                active=active,outcome=(not failed) if decided else None,
                result_on=outcome.isoformat() if decided else None))
        result[month]=dict(at=at.isoformat(),observed=asof.isoformat(),adaptation_only=adaptation_only,
                           rows=sorted(rows,key=lambda r:(r["hire"],r["event"])))
    return result


def read(con,month):
    item=con.execute("SELECT payload FROM hr_probation_months WHERE month=?",(month,)).fetchone()
    return json.loads(item[0]) if item else None


def report(con,employee,month,*,details=False):
    data=read(con,month)
    if not data:
        return None
    review=RecordReview(con,employee["login"],month,"hr_probation","trial")
    passing=failed=watch=waiting=0
    for i,r in enumerate(data["rows"],1):
        chosen=review.apply(r["event"],f"Сотрудник № {i}",r["outcome"])
        action=review.rows[-1]
        r["excluded"]=action["excluded"]
        r["decision"]=action["value"]
        r["counted"]=not r["excluded"] and r["outcome"] is not None
        r["passed"]=bool(chosen) if r["counted"] else None
        action["counted"]=r["counted"]
        if r["excluded"]:
            continue
        if r["active"]:
            watch+=1
        if r["counted"]:
            passing+=int(r["passed"])
            failed+=int(not r["passed"])
        elif not r["no_trial"] and not r["end"]:
            waiting+=1
    result=dict(passed=passing,failed=failed,total=passing+failed,watch=watch,unknown=waiting,
                at=data["at"],review_rows=review.rows)
    if details:
        result["rows"]=[row for row in data["rows"] if not row["excluded"]]
        previous=[]
        for month_id, in con.execute("SELECT month FROM hr_probation_months WHERE month<? ORDER BY month DESC LIMIT 3",(month,)):
            older=report(con,employee,month_id)
            if older and older["failed"]:
                previous.append({"month":month_id,"count":older["failed"]})
        result["previous"]=previous
    return result

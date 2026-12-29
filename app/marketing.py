"""Cohorts of tagged leads created by the configured marketing profile."""
from collections import defaultdict
import datetime as dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import re
import threading

from . import common
from .crm_directions import normalize_tags
from .crm_links import object_url
from .marketing_kpi import inbound_overdue, norm

_refresh_lock = threading.Lock()
_CLOSING_STAGE = "C6:FINAL_INVOICE"
_CLOSING_NAME = "Закрывающие документы"


def author(config):
    """Use the verified B24 id. Do not silently switch authors on reassignment."""
    pinned = str(config.get("marketing",{}).get("author_id") or "")
    people = [x for x in config.get("employees",[]) if x.get("position")=="marketing"
              and x.get("b24_user_id") and (not pinned or str(x["b24_user_id"])==pinned)]
    return people[0] if len(people)==1 else None


def excluded_managers(cfg):
    """IDs hidden from the marketing funnel only, independent of the inbound KPI."""
    options=cfg.get("marketing",{})
    creator=options.get("author_id") or (author(cfg) or {}).get("b24_user_id")
    ids={str(i) for i in options.get("funnel_excluded_ids",[]) if str(i).isdigit() and int(i)>0}
    if creator:
        ids.add(str(creator))
    return ids


def sort_stage(move):
    number = str(move.get("id","")).rsplit(":",1)[-1]
    return move["ts"], (int(number) if number.isdigit() else 0)


def cache_deals(rows, deals, stamp):
    """Keep raw links for each cohort. Only the combined timeline can resolve ambiguity."""
    direct, candidates = defaultdict(dict), defaultdict(dict)
    linked_ids=set()
    for d in deals:
        if d["created"]>stamp or not d["id"]:
            continue
        if d["lead"]:
            linked_ids.add(d["id"])
            direct[str(d["lead"])][d["id"]] = d
        elif d["company"]:
            candidates[str(d["company"])][d["id"]] = d
    for r in rows:
        r.pop("company_confirmed",None)
        r["deals"]=[d for d in direct.get(r["id"],{}).values() if d["created"]>=r["created"]]
        r["check"]=[d for d in candidates.get(r["company"],{}).values()
                    if d["id"] not in linked_ids and d["created"]>r["created"]]


def enrich(leads, uid, stages, touches, deals, names, stamp, assignments=None):
    """Calculate each lead once. Meeting and TKP are independent observed milestones."""
    out = {}
    for lead in leads:
        lid = str(lead["id"])
        tags = normalize_tags(lead.get("tags"))
        if not tags or str(lead.get("author"))!=str(uid) or not lead["created"] or lead["created"]>stamp:
            continue
        history = sorted((s for s in stages.get(lid,[]) if s.get("ts") and
                          lead["created"]<=s["ts"]<=stamp), key=sort_stage)
        distributed = taken = meeting = request = closed_at = None
        previous = None
        closed = lead["semantic"] in ("S","F")
        for move in history:
            title, at = norm(move.get("stage")), move["ts"]
            if title=="распределенные":
                distributed = distributed or at
            elif previous=="распределенные" and title:
                taken = taken or at
            if title=="переговоры о встрече":
                meeting = meeting or at
            if title in ("запросили ткп","запрос ткп"):
                request = request or at
            if closed and move.get("semantic")==lead["semantic"]:
                closed_at=at
            previous=title
        if closed and not closed_at:
            closed_at=lead.get("closed_at")
        # A stage change is not proof of an assignment. A recorded attempt by a
        # previous manager still prevents "closed with no contact".
        recorded = sorted((x for x in (assignments or {}).get(lid, [])
                           if lead["created"][:16] <= x["at"][:16] <= stamp[:16]),
                          key=lambda x:x["at"])
        raw = touches.get(lid)
        unknown = raw is None or any(e.get("unknown") for e in raw)
        observed = [a for a in raw or [] if not a.get("unknown") and
                    a["owner"] != str(uid) and lead["created"]<=a["at"]<=min(stamp,closed_at or stamp)]
        first = min(observed, key=lambda x:(x["at"], int(x["id"])),default=None)
        elapsed = exact = None
        assigned = recorded[0] if recorded else None
        if first:
            first = dict(first, name=names.get(first["owner"]) or "Менеджер Б24 №"+first["owner"])
            if distributed and distributed<=first["at"] and not unknown:
                elapsed = int((dt.datetime.fromisoformat(first["at"])-dt.datetime.fromisoformat(distributed)).total_seconds())
            # Use only the most recent explicit hand-over before that manager's first contact.
            before = [x for x in recorded if x["at"]<=first["at"]]
            assigned = before[-1] if before else None
            if assigned and assigned["owner"]==first["owner"] and not unknown:
                right = dt.datetime.fromisoformat(first["at"])
                if assigned.get("precision")=="minute":
                    right = right.replace(second=0)
                exact = int((right-dt.datetime.fromisoformat(assigned["at"])).total_seconds())
        owner = str(lead["owner"])
        out[lid] = dict(id=lid, title=lead.get("title") or "Лид №"+lid, tags=tags,
            created=lead["created"],owner=owner,manager=names.get(owner) or "Сотрудник Б24 №"+owner,
            company=lead.get("company"), status=lead["status"],semantic=lead["semantic"],closed_at=closed_at,
            distributed=distributed,taken=taken if first else None,meeting=meeting,request=request,
            assignment=assigned,first=first,seconds=elapsed,exact_seconds=exact,no_touch=bool(closed and not unknown and not first),
            unknown_touch=bool(closed and unknown and not first))
    cache_deals(out.values(),deals,stamp)
    return list(out.values())


def _resolve_deals(rows, excluded):
    """Decide once per deal across all marketing leads, before narrowing the viewer's slice."""
    # report() reads the archive first. A refreshed direct link supersedes an older one.
    direct={d["id"]:(r["id"],d) for r in rows for d in r["deals"]}
    candidates={d["id"]:d for r in rows for d in r["check"]
                if d["id"] not in direct and not d["lead"] and d["company"]}
    companies=defaultdict(dict)
    for r in rows:
        if r["company"] and str(r["owner"]) not in excluded:
            companies[r["company"]][r["id"]]=r["created"]
    linked, pending = defaultdict(list), defaultdict(list)
    for lid,d in direct.values():
        linked[lid].append(d)
    for d in candidates.values():
        earlier=[lid for lid,created in companies[d["company"]].items() if created<d["created"]]
        if len(earlier)==1:
            linked[earlier[0]].append(dict(d,via_company=True))
        elif len(earlier)>1:
            for lid in earlier:
                pending[lid].append(d)
    for r in rows:
        yield dict(r,deals=linked.get(r["id"],[]),check=pending.get(r["id"],[]))


def _deal_details(con, rows, stamp):
    """Use the local history for reached stages, including deals that since moved on."""
    deals=[d for r in rows for key in ("deals","check") for d in r[key]]
    if not deals:
        return
    ids={"deal"+d["id"] for d in deals}
    facts={rid:(amount,stage_id,stage,since) for rid,amount,stage_id,stage,since in con.execute(
        "SELECT id,amount,stage_id,stage,stage_since FROM fact_records WHERE entity='deal'") if rid in ids}
    closing=dict(con.execute("""SELECT rid,min(ts) FROM stage_moves
        WHERE entity='deal' AND (stage_id=? OR stage=?) AND ts<=? GROUP BY rid""",
        (_CLOSING_STAGE,_CLOSING_NAME,stamp)))
    for d in deals:
        rid="deal"+d["id"]
        amount,stage_id,stage,since=facts.get(rid,(None,None,None,None))
        # Older marketing snapshots relied on the dashboard's ruble-valued deal records.
        if "amount" not in d:
            d.update(amount=amount,currency="RUB")
        if d.get("stage_id"):
            if d["stage_id"]!=stage_id:
                stage=None
            stage_id=d["stage_id"]
            since=d.get("stage_since") or since
        at=closing.get(rid)
        if at and at<d["created"]:
            at=None
        current=(stage_id==_CLOSING_STAGE or stage==_CLOSING_NAME) and (not since or since<=stamp)
        if current and since and since>=d["created"]:
            at=min(at,since) if at else since
        d.update(stage=stage,closing_at=at,reached_closing=bool(at or current),crm_won=d["won"],
                 won=bool(d["won"] or at or current))


def _deal_totals(deals):
    """Sum each visible deal once, separately per currency, preserving unknown amounts."""
    sums=defaultdict(Decimal)
    missing=0
    for deal in deals.values():
        currency=str(deal.get("currency") or "").upper()
        try:
            price=Decimal(str(deal.get("amount")))
            if not price.is_finite() or not re.fullmatch("[A-Z]{3}",currency):
                raise InvalidOperation
            sums[currency]+=price.quantize(Decimal("0.01"),rounding=ROUND_HALF_UP)
        except InvalidOperation:
            missing+=1
    return {unit:format(value,".2f") for unit,value in sorted(sums.items())},missing


def summarize(raw, cfg, *, permitted=None, managers=None, tag="", start="", end="", department=None):
    """Apply the access boundary before totals, filters, conversions or employee details."""
    rows, times, managers_seen, tags = [], defaultdict(list), {}, set()
    exact_times = defaultdict(list)
    from .section_access import department_key
    departments = {str(e["b24_user_id"]):department_key(e.get("department"))
                   for e in cfg.get("employees",[]) if e.get("b24_user_id")}
    by_department, manager_counts, tag_counts = defaultdict(int), defaultdict(int), defaultdict(int)
    chosen_tags = set(tag) if isinstance(tag,(list,tuple)) else ({tag} if tag else set())
    excluded=excluded_managers(cfg)
    for r in _resolve_deals(raw,excluded):
        if str(r["owner"]) in excluded:
            continue
        if permitted is not None and r["owner"] not in permitted:
            continue
        day=r["created"][:10]
        if (start and day<start) or (end and day>end):
            continue
        dep = departments.get(r["owner"], "")
        by_department[dep]+=1
        if department is not None and dep!=department:
            continue
        tags.update(r["tags"])
        for label in set(r["tags"]):
            tag_counts[label]+=1
        managers_seen[r["owner"]]=r["manager"]
        manager_counts[r["owner"]]+=1
        if (managers and r["owner"] not in managers) or (chosen_tags and not chosen_tags.intersection(r["tags"])):
            continue
        item = dict(r,url=object_url(cfg,"lead",r["id"]),
                    company_url=object_url(cfg,"company",r["company"]))
        item.pop("company_confirmed",None)
        for key in ("deals","check"):
            item[key]=[dict(d,url=object_url(cfg,"deal",d["id"]),
                            owner=None if str(d["owner"]) in excluded else d["owner"]) for d in r[key]
                       if permitted is None or d["owner"] in permitted]
        assignment=r.get("assignment")
        if assignment and (str(assignment["owner"]) in excluded or
                           (permitted is not None and assignment["owner"] not in permitted)):
            item["assignment"]=None
        first=r["first"]
        # Historical rows saved under the former stage-only rule can have a transition without an attempt.
        if not first or r["no_touch"]:
            item["taken"]=None
        if first:
            # Keep the actual attempt, without attributing its time to a different person.
            if str(first["owner"]) in excluded or (permitted is not None and first["owner"] not in permitted):
                item["first"] = dict(name="Другой сотрудник",kind="Касание",at=None)
                item["seconds"] = item["exact_seconds"] = None
            else:
                item["first"]=dict(first,url=object_url(cfg,"activity",first["id"]))
                if r.get("exact_seconds") is not None:
                    exact_times[(first["owner"],first["name"])].append(r["exact_seconds"])
                if r["seconds"] is not None:
                    times[(first["owner"],first["name"])].append(r["seconds"])
        rows.append(item)
    rows.sort(key=lambda r:(r["created"],int(r["id"])),reverse=True)
    deals = {d["id"]:d for r in rows for d in r["deals"]}
    wins = {key:d for key,d in deals.items() if d["won"]}
    created_amounts,created_missing=_deal_totals(deals)
    won_amounts,won_missing=_deal_totals(wins)
    pending_ids = {d["id"] for r in rows for d in r["check"]}
    total=len(rows)
    created=sum(bool(r["deals"]) for r in rows)
    won=sum(any(d["won"] for d in r["deals"]) for r in rows)
    steps=dict(total=total,taken=0,meeting=0,request=0,created=len(deals),won=len(wins))
    for k in ("taken","meeting","request"):
        steps[k]=sum(bool(r[k]) for r in rows)
    def pct(n):
        return round(n*100/total,2) if total else None
    return dict(steps=steps,created_leads=created,won_leads=won,created_pct=pct(created),won_pct=pct(won),
                created_amounts=created_amounts,won_amounts=won_amounts,
                created_missing_amount=created_missing,won_missing_amount=won_missing,
                no_touch=sum(r["no_touch"] for r in rows),unknown_touch=sum(r["unknown_touch"] for r in rows),
                unmatched=len(pending_ids),missing_assignment=sum(not r["distributed"] for r in rows),
                assignments=sum(bool(r.get("assignment")) for r in rows),
                exact_managers=[dict(id=k[0],name=k[1],count=len(t),seconds=round(sum(t)/len(t))) for k,t in
                                sorted(exact_times.items(),key=lambda entry:entry[0][1].casefold())],
                managers=[dict(id=k[0],name=k[1],count=len(t),seconds=round(sum(t)/len(t))) for k,t in
                          sorted(times.items(),key=lambda entry:entry[0][1].casefold())],
                filters=dict(tags=sorted(tags),tag_counts=dict(tag_counts),
                             departments=[dict(id=k,name=k or "Без отдела",count=c) for k,c in sorted(by_department.items())],
                             managers=[dict(id=i,name=n,count=manager_counts[i]) for i,n in
                    sorted(managers_seen.items(),key=lambda m:m[1].casefold())]),rows=rows)


def save(con, person, months, stamp, *, archive=None):
    """Only monthly evidence can affect payroll. The older funnel has a separate cache."""
    def encode(data):
        return json.dumps(data,ensure_ascii=False,separators=(",",":"),allow_nan=False)
    identity=(person["login"],str(person["b24_user_id"]))
    payloads=[]
    for month, (funnel, evidence) in months.items():
        if (not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) or evidence.get("month") != month
                or not isinstance(evidence.get("items"), dict)):
            raise ValueError("Некорректный отчёт маркетолога за месяц")
        if any(not x["tags"] or x["created"][:7]!=month for x in funnel):
            raise ValueError("Состав воронки не совпадает с периодом")
        payloads.append((*identity,month,stamp,encode(funnel),encode(evidence)))
    if archive is not None:
        before,older=archive["before"],archive["rows"]
        if (not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])",before) or not months or before>min(months)
                or any(not r["tags"] or not r["created"] or r["created"][:7]>=before for r in older)
                or len({r["id"] for r in older})!=len(older)):
            raise ValueError("Некорректная история маркетинговых лидов")
        history=(*identity,before,stamp,encode(older))
    with common.db_lock(), con:
        con.executemany("""INSERT INTO marketing_months(login,author,month,updated,funnel,trial)
            VALUES(?,?,?,?,?,?) ON CONFLICT(login,author,month) DO UPDATE SET
            updated=excluded.updated,funnel=excluded.funnel,trial=excluded.trial
            WHERE excluded.updated>=marketing_months.updated""",payloads)
        if archive is not None:
            con.execute("""INSERT INTO marketing_funnel_history(login,author,before_month,updated,funnel)
                VALUES(?,?,?,?,?) ON CONFLICT(login,author) DO UPDATE SET
                before_month=excluded.before_month,updated=excluded.updated,funnel=excluded.funnel
                WHERE excluded.updated>=marketing_funnel_history.updated""",history)


def read_snapshot(con, config, login, month):
    """Read the author's evidence for exactly one month, including pre-launch snapshots."""
    who=author(config)
    if not who or who["login"]!=login:
        return None
    item=con.execute("""SELECT trial FROM marketing_months
                          WHERE login=? AND author=? AND month=?""",
                     (login,str(who["b24_user_id"]),month)).fetchone()
    if not item:
        return None
    data = json.loads(item[0])
    if data.get("month") != month or not isinstance(data.get("items"), dict):
        return None
    return data


# The original pre-launch cards and the live calculation use the same local evidence.
read_trial = read_snapshot


def report(con, config, *, start="", end="", tag="", managers=None, people=None, department=None):
    who=author(config)
    if not who:
        return {"available":False,"message":"Не определён автор маркетинговых лидов."}
    roster=None
    if people is not None:
        # Use the same employee / department boundary as the other funnels, including ambiguous IDs.
        allowed={e["login"] for e in people}
        other={str(e["b24_user_id"]) for e in config["employees"] if e.get("b24_user_id") and e["login"] not in allowed}
        roster={str(e["b24_user_id"]) for e in people if e.get("b24_user_id")}-other
    identity=(who["login"],str(who["b24_user_id"]))
    months=con.execute("""SELECT month,updated,funnel FROM marketing_months
                          WHERE login=? AND author=? ORDER BY month""",identity).fetchall()
    if not months:
        return {"available":False,"message":"Данные воронки ещё не загружены."}
    archive=con.execute("""SELECT before_month,updated,funnel FROM marketing_funnel_history
                           WHERE login=? AND author=?""",identity).fetchone()
    stamp=max(r[1] for r in months)
    history_updated=archive[1] if archive else None
    timeline={}
    if archive:
        for item in json.loads(archive[2]):
            timeline[item["id"]]=item
    for month, _, packed in months:
        if archive and month<archive[0]:
            continue
        for item in json.loads(packed):
            timeline[item["id"]]=item
    excluded=excluded_managers(config)
    rows=[r for r in timeline.values() if str(r["owner"]) not in excluded
          and (roster is None or r["owner"] in roster)]
    periods={r["created"][:7] for r in rows}
    periods.update(r[0] for r in months if not archive or r[0]>=archive[0])
    available=sorted(periods)
    if not start and not end:
        start=min((r["created"][:10] for r in rows),default=available[0]+"-01")
        end=stamp[:10]
    selected=[month for month in available if (not start or month>=start[:7]) and (not end or month<=end[:7])]
    _deal_details(con,timeline.values(),stamp)
    result=summarize(timeline.values(),config,permitted=roster,managers=managers,tag=tag,start=start,end=end,
                     department=department)
    result.update(available=True,months=available,selected=selected,
                  author=who["name"],stamp=stamp,history_complete=history_updated==stamp,
                  history_updated=history_updated,start=start,end=end)
    return result


def assemble(con, cfg, person, evidence, deals, touches, people):
    """Use the locally synced B24 history, including closed leads and repeated entries."""
    from . import marketing_kpi
    pack = evidence["leads"]
    if str(pack["uid"])!=str(person["b24_user_id"]):
        raise ValueError("Неверный автор")
    stamp=pack["stamp"][:19]
    leads=[dict(r) for r in pack["leads"] if r.get("tags") and r["author"]==str(pack["uid"])]
    ids={r["id"]:r for r in leads}
    names={str(p.get("b24_user_id")):p["name"] for p in people if p.get("b24_user_id")}
    stages=defaultdict(list)
    for item in con.execute("""SELECT id,title,responsible_id,responsible,stage_since,stage_id
                             FROM fact_records WHERE entity='lead'"""):
        lead=ids.get(item["id"].removeprefix("lead"))
        if not lead:
            continue
        lead["title"]=item["title"]
        if item["responsible_id"] and item["responsible"]:
            names.setdefault(str(item["responsible_id"]),item["responsible"])
        if item["stage_id"]==lead["stage_id"] and lead["semantic"] in ("S","F"):
            lead["closed_at"]=item["stage_since"]
    for row in con.execute("SELECT id,rid,stage,stage_id,semantic,ts FROM stage_moves WHERE entity='lead'"):
        key=row["rid"].removeprefix("lead")
        if key in ids:
            stages[key].append(dict(row))
    values=enrich(leads,pack["uid"],stages,touches,deals,names,stamp,evidence.get("assignments"))
    output={}
    for offset in (-1,0):
        month=common.month_add(stamp[:7],offset)
        output[month]=([r for r in values if r["created"][:7]==month],
            marketing_kpi.build(con,cfg,person,month,evidence,people))
    return output


def collect_archive(con, cfg, person, people, reader, first, stamp):
    """Previous cohorts for the funnel only, without retrieving older KPI comments or task data."""
    from . import marketing_source as source
    uid=person["b24_user_id"]
    leads=source.lead_rows(reader,uid,None,first)
    if not leads:
        return {"before":first[:7],"rows":[]}
    names={str(p["b24_user_id"]):p["name"] for p in people if p.get("b24_user_id")}
    ids={r["id"] for r in leads}
    for ref,owner,name in con.execute("SELECT id,responsible_id,responsible FROM fact_records WHERE entity='lead'"):
        if ref.removeprefix('lead') in ids and owner and name:
            names.setdefault(str(owner),name)
    # The common fact import does not cover the beginning of every lead's journey.
    # Never infer a stage from a current status, a company or a contact.
    stages=source.lead_movements(reader,leads)
    attempts=source.contacts(reader,leads)
    if any(attempts.get(key) is None for key in ids):
        raise ValueError("Не все попытки связи по архивным лидам загружены")
    deals=source.deal_links(reader,leads)
    assignments=source.assignment_file(cfg,leads)
    rows=enrich(leads,uid,stages,attempts,deals,names,stamp,assignments)
    if len(rows)!=len(leads):
        raise ValueError("Неполная история маркетинговых лидов")
    return {"before":first[:7],"rows":rows}


def refresh(con, cfg):
    """The scheduled importer calls only explicitly allowlisted reads; HTTP pages use the cache."""
    from . import marketing_source as source
    person=author(cfg)
    if not person:
        raise ValueError("Нужен один профиль сотрудника с должностью маркетолога")
    uid=person["b24_user_id"]
    now=dt.datetime.now(source.LOCAL)
    first=common.month_add(now.strftime("%Y-%m"),-1)+"-01T00:00:00+05:00"
    until=now.isoformat(timespec="seconds")
    people=[dict(r) for r in con.execute("SELECT login,name,department,position,b24_user_id FROM employees")]
    ids=[r[0] for r in con.execute("""SELECT id FROM task_ledger WHERE uid=?
        AND (deadline>=? OR closed>=? OR closed IS NULL)""",(uid,first[:10],first[:10]))]
    parents={str(r[0]) for r in con.execute("SELECT DISTINCT parent FROM task_ledger WHERE parent<>''")}
    departments={p["b24_user_id"]:p["department"] for p in people if p.get("b24_user_id")}
    evidence=source.get_evidence(cfg,person,first,until,ids,parents,departments)
    tagged=[r for r in evidence["leads"]["leads"] if r.get("tags") and r["author"]==str(uid)]
    reader=source.Reader(cfg["bitrix24"])
    evidence["assignments"]=source.assignment_file(cfg,tagged)
    links=source.deal_links(reader,tagged)
    touches=source.contacts(reader,tagged)
    if any(v is None for v in touches.values()):
        raise ValueError("Не все попытки связи загружены")
    snapshot=assemble(con,cfg,person,evidence,links,touches,people)
    archive=None
    if cfg.get("marketing",{}).get("full_history") is True:
        try:
            archive=collect_archive(con,cfg,person,people,reader,first,until[:19])
        except Exception as exc:
            # Never replace older cohorts with zeroes or lose a valid monthly KPI update.
            print("Маркетинг · сохранена предыдущая история воронки",type(exc).__name__,flush=True)
    current=con.execute("SELECT position,b24_user_id FROM employees WHERE login=?", (person["login"],)).fetchone()
    if not current or current[0]!="marketing" or str(current[1])!=str(uid):
        raise ValueError("Профиль маркетолога изменился")
    save(con,person,snapshot,until[:19],archive=archive)


def start_refresh(con, config):
    """Collect after the main hourly transaction without blocking ordinary synchronization."""
    from pathlib import Path
    from contextlib import closing
    import sqlite3
    if config.get("mode")!="live" or (config.get("marketing") or {}).get("enabled") is not True:
        return
    filename=con.execute("PRAGMA database_list").fetchone()[2]
    if not filename or not author(config) or not _refresh_lock.acquire(blocking=False):
        return
    cfg={**config,"employees":[dict(e) for e in config["employees"]]}
    def run():
        try:
            with closing(sqlite3.connect(Path(filename).resolve().as_uri()+"?mode=rw",uri=True,timeout=25)) as data:
                data.row_factory=sqlite3.Row
                refresh(data,cfg)
            print("Маркетинг · показатели обновлены",flush=True)
        except Exception as exc:
            print("Маркетинг · сохранён предыдущий отчёт",type(exc).__name__,flush=True)
        finally:
            _refresh_lock.release()
    try:
        threading.Thread(target=run,name="marketing-refresh",daemon=True).start()
    except Exception:
        _refresh_lock.release()
        raise


def indicators(trial):
    """Ratios for pre-launch months only. Live results come from the standard engine."""
    items=trial.get("items") or {}
    scores={}
    for code in ("marketing_companies", "marketing_investments"):
        v=items.get(code)
        scores[code]=min(1.0, v["candidates"]/v["goal"]) if v and v.get("goal") else None
    overdue=inbound_overdue(items.get("marketing_inbound"))
    scores["marketing_inbound"]=None if overdue is None else float(overdue==0)
    # Neither a company quality check nor a count of tagged tasks establishes plan acceptance.
    scores["marketing_crm"]=None
    scores["marketing_materials"]=None
    v=items.get("marketing_discipline")
    scores["marketing_discipline"]=min(1.0,v["ontime"]/v["due"]/.95) if v and v.get("due") else None
    return scores


def trend(con, config, login, *, before=None):
    """Keep live months (including manual corrections) out of historical trial charts."""
    who=author(config)
    if not who or who["login"]!=login:
        return []
    rows=con.execute("""SELECT month, trial FROM marketing_months
                       WHERE login=? AND author=? ORDER BY month""",(login,str(who["b24_user_id"])))
    return [{"month":r[0],"scores":indicators(json.loads(r[1]))}
            for r in rows if not before or r[0] < before]


def with_trial_overview(con, config, result):
    who=author(config)
    if not who:
        return result
    for group in result.get("groups",[]):
        if group["position"]!="marketing":
            continue
        for employee in group["employees"]:
            if employee["login"]!=who["login"] or not employee.get("draft"):
                continue
            trial=read_trial(con,config,who["login"],result["month"])
            if trial:
                employee["trial_scores"]=indicators(trial)
                group["trial"]=True
    return result

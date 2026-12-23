"""Read the published ZUP state and timesheet registers, then atomically replace local periods.

Directory identifiers and names are used only during the read. The staff editor remains
the owner of employees.absences. Never replace those rows with imported intervals.
"""
from collections import defaultdict
import datetime as dt
import hashlib
import json
import re

from . import common, zup, zup_hr
from .hr_trial import LOCAL

STAFF = zup_hr.STAFF
STATES = "InformationRegister_ДанныеСостоянийСотрудников_RecordType"
TIMES = "AccumulationRegister_ДанныеТабельногоУчетаРабочегоВремениСотрудников_RecordType"
KINDS = "Catalog_ВидыИспользованияРабочегоВремени"
DAY = dt.timedelta(days=1)
ZERO = "00000000-0000-0000-0000-000000000000"


class Reader(zup_hr.Reader):
    # Reuse the exact ZUP host, direct GET, projection, pagination and no-redirect checks.
    projections = {
        STAFF: "Ref_Key,Description,ФизическоеЛицо_Key,DeletionMark",
        STATES: "Active,Сотрудник_Key,Состояние,Начало,Окончание,ОкончаниеПредположительно,"
                "Сторно,Recorder,ДокументОснование,LineNumber",
        TIMES: "Period,Active,Сотрудник_Key,ВидУчетаВремени_Key,Дни,LineNumber",
        KINDS: "Ref_Key,БуквенныйКод,РабочееВремя",
    }
    orders = {STATES:"Начало,Сотрудник_Key,LineNumber", TIMES:"Period,Сотрудник_Key,LineNumber"}


def office_date():
    return dt.datetime.now(LOCAL).date()


def enabled(config):
    settings = (config.get("zup") or {}).get("absences")
    return config.get("mode") == "live" and isinstance(settings, dict) and settings.get("enabled") is True


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _profile(person):
    return _digest(person["login"], person.get("name"), person.get("onec_manager") or "",
                   person.get("b24_user_id"))


def _source(config):
    zup = config["zup"]
    return _digest(zup.get("base_url", "").rstrip("/"), zup["absences"])


def _words(name):
    return tuple(re.findall(r"[а-яa-z]+", (name or "").casefold().replace("ё", "е")))


def match_people(employees, directory):
    """Match complete names first. A second card of the same physical person is not a namesake."""
    by_full, by_pair, refs = defaultdict(set), defaultdict(set), defaultdict(set)
    for row in directory:
        if row.get("DeletionMark") is not False:
            raise ValueError("Unfiltered staff data")
        employee = zup_hr._guid(row["Ref_Key"])
        key = row.get("ФизическоеЛицо_Key")
        identity = zup_hr._guid(key) if key and key != ZERO else "card:" + employee
        name = _words(row.get("Description"))
        if len(name) < 2:
            continue
        by_full[name].add(identity)
        by_pair[tuple(sorted(name[:2]))].add(identity)
        refs[identity].add(employee)
    # Different logins must not silently share an employee.
    owners = defaultdict(list)
    result = {e["login"]:[] for e in employees}
    for e in employees:
        complete = _words(e.get("onec_manager"))
        pair = tuple(sorted(_words(e.get("name"))[:2]))
        exact = by_full.get(complete, set()) if len(complete) >= 3 else set()
        short = by_pair.get(pair, set())
        if exact:
            if len(exact) != 1 or (short and not exact.intersection(short)):
                continue
            identity = next(iter(exact))
        elif len(short) == 1:
            identity = next(iter(short))
            if len(complete) >= 3:
                # The UT surname may be outdated. Require both the given name and the patronymic.
                if not any(identity in group and tuple(sorted(name[:2])) == pair
                           and name[1:] == complete[1:] for name,group in by_full.items()):
                    continue
        else:
            continue
        owners[identity].append(e["login"])
    for identity, logins in owners.items():
        if len(logins) == 1:
            result[logins[0]] = sorted(refs[identity])
    return result


# A positive code is required. In particular НН is not ПР. Work or dismissal is never leave.
LABELS = {"vacation":"Отпуск", "unpaid":"Отпуск без сохранения зарплаты", "sick":"Больничный",
          "maternity":"Декрет", "leave":"Освобождение от работы", "truancy":"Прогул",
          "travel":"Командировка", "unclear":"Неявка по невыясненной причине",
          "study":"Учебный отпуск"}
CODES = {"ОТ":"vacation", "ОД":"vacation", "У":"study", "УД":"study",
         "ДБ":"unpaid", "ДО":"unpaid", "ОЗ":"unpaid", "Б":"sick", "Т":"sick",
         "Р":"maternity", "ОЖ":"maternity", "К":"travel", "ПР":"truancy", "НН":"unclear",
         "ОВ":"leave", "НВ":"leave", "Я":"work", "В":"weekend"}
STATE_KINDS = {
    "ОтпускОсновной":"vacation", "ОтпускДополнительный":"vacation",
    "ОтпускНаОбучение":"study", "ОтпускНаОбучениеНеоплачиваемый":"study",
    "ОтпускПоУходуЗаРебенком":"maternity", "ОтпускПоБеременностиИРодам":"maternity",
    "ОтпускНеоплачиваемыйПоРазрешениюРаботодателя":"unpaid",
    "ОтпускНеоплачиваемыйПоЗаконодательству":"unpaid",
    "Болезнь":"sick", "БолезньБезОплаты":"sick", "Командировка":"travel",
    "НеявкиПоНевыясненнымПричинам":"unclear", "Прогул":"truancy", "Прогулы":"truancy",
    "Отгул":"leave", "Работа":"work", "Увольнение":"dismissed",
}
PRIORITY = {"vacation":1, "study":2, "unpaid":3, "leave":4, "travel":5, "unclear":6,
            "truancy":7, "maternity":8, "sick":9}


def _date(value):
    if not value or value[:10] == "0001-01-01":
        return None
    return dt.datetime.fromisoformat(value).date()


def _read_register(reader, entity, ids, where):
    # Bound query length on the office publication. Long URLs can return 404 from IIS.
    grouped = defaultdict(list)
    for start in range(0,len(ids),4):
        keys = ids[start:start+4]
        predicate = " or ".join(f"Сотрудник_Key eq guid'{k}'" for k in keys)
        for row in reader.rows(entity, f"Active eq true and {where} and ({predicate})"):
            key = zup_hr._guid(row["Сотрудник_Key"])
            if key not in keys or row["Active"] is not True:
                raise ValueError("Ignored staff filter")
            grouped[key].append(row)
    return grouped


def _days(first, last):
    while first <= last:
        yield first
        first += DAY


def _state_days(rows, first, last, observed):
    """Reverse only the matching original episode, not the replacement on its corrected order."""
    episodes, returns, cancelled = [], [], set()
    warnings = 0
    for row in rows:
        start = _date(row["Начало"])
        end = _date(row["Окончание"])
        if not start or start > last or (end and (end < start or end < first)):
            raise ValueError("Invalid employee interval")
        if type(row["Сторно"]) is not bool:
            raise ValueError("Unknown reversal")
        if row["Сторно"]:
            cancelled.add((row["ДокументОснование"], start, end, row["Состояние"]))
            continue
        episodes.append((row,start,end))
    valid = []
    for row,start,end in episodes:
        if (row["Recorder"],start,end,row["Состояние"]) in cancelled:
            continue
        kind = STATE_KINDS.get(row["Состояние"])
        if kind in ("work","dismissed"):
            returns.append(start if kind == "work" else start+DAY)
        elif kind:
            valid.append((start,end,kind,_date(row.get("ОкончаниеПредположительно"))))
        else:
            warnings += 1
    result = {}
    for start,end,kind,estimate in valid:
        stop = end or estimate or observed
        if not end:
            stop = min([stop] + [d-DAY for d in returns if d>start])
        for day in _days(max(start,first),min(stop,last)):
            if day not in result or PRIORITY[kind] > PRIORITY[result[day][0]]:
                result[day] = (kind, end is None)
    return result,warnings


def _timesheet(days, rows, kinds, first, last):
    """Use actual full-day time codes. Do not turn hours or ambiguous rows into a day off."""
    marks = defaultdict(set)
    warnings = 0
    for row in rows:
        day = _date(row["Period"])
        if not day or not first <= day <= last:
            raise ValueError("Ignored dates in timesheet")
        kind = kinds.get(zup_hr._guid(row["ВидУчетаВремени_Key"]))
        units = row["Дни"]
        if type(units) not in (int,float) or units != 1 or not kind:
            if units != 0 or kind not in ("work","weekend"):
                # An hourly/unknown code cannot justify a full-day reduction from a wider order.
                marks[day].add("check")
            continue
        marks[day].add(kind)
    for day, entries in marks.items():
        entries.discard("weekend")  # Keep the original calendar span, including intervening rest days.
        if "check" in entries or len(entries) > 1:
            warnings += 1
            days.pop(day,None)
        elif entries:
            kind = next(iter(entries))
            if kind == "work":
                days.pop(day,None)
            elif day not in days or days[day][0] != kind:
                days[day] = (kind,False)
    return warnings


def _periods(days, travel):
    periods = []
    previous = None
    for day, (kind,estimated) in sorted(days.items()):
        if kind == "travel" and travel == "ignore":
            continue
        if previous == (day-DAY,kind,estimated):
            periods[-1]["to"] = day.isoformat()
        else:
            row = {"kind":kind, "from":day.isoformat(), "to":day.isoformat()}
            if estimated:
                row["estimated"] = True
            if kind == "unclear" or (kind == "travel" and travel != "excused"):
                row["informational"] = True
            periods.append(row)
        previous = day,kind,estimated
    return periods


def collect(reader, people, settings, observed):
    first = dt.date.fromisoformat(settings["from_month"]+"-01")
    travel = settings.get("travel","excused")
    if first > observed or travel not in ("display","excused","ignore"):
        raise ValueError("Invalid absence settings")
    current = observed.strftime("%Y-%m")
    end = common.month_bounds(common.month_add(current,12))[1]
    sheet_end = common.month_bounds(current)[1]
    directory = reader.rows(STAFF, "DeletionMark eq false")
    matches = match_people(people, directory)
    ids = sorted({key for refs in matches.values() for key in refs})
    if not ids:
        raise ValueError("No matching profiles in the roster")
    types = reader.rows(KINDS,"DeletionMark eq false")
    kinds = {}
    for item in types:
        code = str(item.get("БуквенныйКод") or "").upper().strip()
        kind = CODES.get(code)
        if not kind and item.get("РабочееВремя") is True:
            kind = "work"
        kinds[zup_hr._guid(item["Ref_Key"])] = kind
    if not kinds:
        raise ValueError("Empty time directory")
    window = (f"Начало lt datetime'{end+DAY}T00:00:00' and "
              f"(Окончание ge datetime'{first}T00:00:00' or Окончание eq datetime'0001-01-01T00:00:00')")
    states = _read_register(reader,STATES,ids,window)
    times = _read_register(reader,TIMES,ids,zup_hr._range("Period",first,sheet_end+DAY))
    if not states and not times:
        raise ValueError("No data in either time register")
    profiles = {}
    for login, refs in matches.items():
        days, warnings = {}, 0
        for key in refs:
            local, count = _state_days(states[key],first,end,observed)
            warnings += count + _timesheet(local,times[key],kinds,first,sheet_end)
            for day, entry in local.items():
                if day not in days or PRIORITY[entry[0]] > PRIORITY[days[day][0]]:
                    days[day] = entry
        profiles[login] = dict(status="matched" if refs else "unmatched",
                               periods=_periods(days,travel), warnings=warnings)
    info = dict(start=first.isoformat(), through=end.isoformat(), asof=observed.isoformat(),
                timesheet=max((r["Period"][:10] for batch in times.values() for r in batch),default=None),
                matched=sum(bool(v) for v in matches.values()), total=len(matches),
                periods=sum(len(r["periods"]) for r in profiles.values()),
                warnings=sum(r["warnings"] for r in profiles.values()), travel=travel)
    return profiles,info


def _merge(manual, imported):
    """Keep local edits intact. Split automatic ranges only at the dates already covered."""
    effective = []
    overlap = 0
    ordered = sorted(manual,key=lambda r:r["from"])
    for automatic in imported:
        left, right = automatic["from"], automatic["to"]
        cursor = left
        for row in ordered:
            start,end = row["from"],row.get("to") or right
            if start > right or end < cursor:
                continue
            if start > cursor:
                effective.append({**automatic,"from":cursor,"to":(_date(start)-DAY).isoformat(),
                                  "source":"zup"})
            overlap += (_date(min(end,right)) - _date(max(cursor,start))).days + 1
            if end >= right:
                cursor = None
                break
            cursor = (_date(end)+DAY).isoformat()
        if cursor:
            effective.append({**automatic,"from":cursor,"source":"zup"})
    return effective,overlap


def apply(con, config, people, *, editor=False):
    """Called under the dashboard lock. The editor sends only the manual rows back on save."""
    if not enabled(config):
        return None
    state = con.execute("SELECT * FROM zup_absence_sync WHERE id=1").fetchone()
    if not state or state["source"] != _source(config):
        return {"updated":None,"error":None}
    meta = json.loads(state["info"] or "{}")
    meta.update(checked=state["checked"], updated=state["updated"], error=state["error"])
    stored = {r["login"]:r for r in con.execute("SELECT * FROM zup_absence_profiles")}
    for person in people:
        record = stored.get(person["login"])
        data = {"status":"pending","periods":[],"warnings":0}
        if record and record["profile"] == _profile(person):
            data = json.loads(record["payload"])
        manual = person.get("absences") or []
        imported, overlap = _merge(manual,data["periods"])
        if editor:
            person["zup_absences"] = dict(data,overlap_days=overlap)
        elif imported:
            person["absences"] = sorted(manual+imported,key=lambda a:a["from"])
    return meta


def refresh(con, config, rules, *, today=None):
    """Read outside the DB lock. Only complete snapshots of the same roster can be published."""
    if not enabled(config):
        return False
    from . import employees
    stamp = dt.datetime.now(LOCAL).isoformat(timespec="microseconds")
    identity = _source(config)
    def roster():
        return {r["login"]:_profile(dict(r)) for r in con.execute(
            "SELECT login,name,onec_manager,b24_user_id FROM employees")}
    with common.db_lock():
        people = list(config["employees"])
        profiles = {e["login"]:_profile(e) for e in people}
    try:
        reader = Reader(config["zup"])
        data,info = collect(reader,people,config["zup"]["absences"],today or office_date())
        payloads = [(login,profiles[login],json.dumps(v,ensure_ascii=False)) for login,v in data.items()]
    except Exception as exc:
        # Never put raw OData responses, addresses, identifiers or employee details in the log.
        error = "Не удалось загрузить отсутствия из ЗУП."
        if isinstance(exc, zup.ZupError):
            match = re.search(r"HTTP [0-9]{3}",str(exc))
            if match:
                error += " " + match.group()
        with common.db_lock(), con:
            con.execute("""INSERT INTO zup_absence_sync(id,source,checked,error) VALUES(1,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET checked=excluded.checked,error=excluded.error
                           WHERE excluded.checked>=zup_absence_sync.checked AND source=excluded.source""",
                        (identity,stamp,error))
        return False
    with common.db_lock():
        with con:
            previous = con.execute("SELECT checked FROM zup_absence_sync WHERE id=1").fetchone()
            if (previous and previous[0] > stamp) or roster() != profiles or identity != _source(config):
                return False
            con.execute("DELETE FROM zup_absence_profiles")
            con.executemany("INSERT INTO zup_absence_profiles(login,profile,payload) VALUES(?,?,?)",payloads)
            con.execute("""INSERT OR REPLACE INTO zup_absence_sync(id,source,checked,updated,info)
                           VALUES(1,?,?,?,?)""",(identity,stamp,stamp,json.dumps(info)))
        employees.apply(con,config,rules)
    return True

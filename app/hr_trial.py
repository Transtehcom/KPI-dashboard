"""Read-only HR data. Keep the public aggregate separate from the protected roster."""
import calendar
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import re

from . import common, task_efficiency

LOCAL = timezone(timedelta(hours=5))


@dataclass(frozen=True)
class Hire:
    org: str
    person: str
    day: date
    duration: float | None
    position: str = ""
    name: str = ""


@dataclass(frozen=True)
class Leave:
    org: str
    person: str
    day: date
    cause: str


def shift(day, months):
    year, m = divmod(day.year*12 + day.month - 1 + months, 12)
    return date(year, m+1, min(day.day, calendar.monthrange(year, m+1)[1]))


def month_of(day):
    return day.isoformat()[:7]


def _periods(hires, exits, asof):
    """Match episodes within one employer. Duplicated postings must not add people."""
    events = defaultdict(dict)
    for row in [*hires, *exits]:
        if row.day > asof:
            continue
        key = (row.day, isinstance(row, Leave))
        personal = events[row.org, row.person]
        if personal.setdefault(key, row) != row:
            raise ValueError("Inconsistent duplicate event")
    for dates in events.values():
        opened = None
        for key in sorted(dates):
            event = dates[key]
            if isinstance(event, Hire):
                if opened is not None:
                    raise ValueError("Two active hiring periods")
                opened = event
            else:
                # The last hire can be outside the three-month lookback.
                yield opened, event
                opened = None
        if opened is not None:
            yield opened, None


def aggregate(months, asof, hires, exits):
    """Separate exits by effective month from turnover in the actual hiring cohort."""
    counts = defaultdict(Counter)
    origins = defaultdict(Counter)
    observed = {}
    for hire, leave in _periods(hires, exits, asof):
        if leave:
            counts[month_of(leave.day)]["left"] += 1
        if not hire:
            continue
        key = month_of(hire.day)
        c = counts[key]
        c["hired"] += 1
        boundary = shift(hire.day, 3)
        if leave and leave.day < boundary:
            dest = month_of(leave.day)
            if leave.cause == "included":
                c["lost"] += 1
                counts[dest]["early"] += 1
                origins[dest][key] += 1
            elif leave.cause == "excluded":
                counts[dest]["excluded_early"] += 1
            else:
                c["unknown_reason"] += 1
                counts[dest]["unknown_early"] += 1
        elif asof < boundary:
            c["observing"] += 1
            observed[key] = max(observed.get(key, ""), month_of(boundary))

        # This cohort summary stays informational. Payment uses the outcome month in hr_quality.
        term = hire.duration
        if term == 0:
            c["no_trial"] += 1
        elif term is None or term < 0 or term > 120 or not float(term).is_integer():
            c["unknown_trial"] += 1
        else:
            due = shift(hire.day, int(term))
            if leave and leave.day < due:
                c["on_trial_exit"] += 1
            elif asof < due:
                c["ongoing"] += 1
            else:
                c["elapsed"] += 1

    def summary(month):
        c = counts[month]
        denominator = c["hired"]
        rate = round(c["lost"]*100/denominator, 1) if denominator and not c["unknown_reason"] else None
        return dict(month=month, hired=denominator, lost=c["lost"], turnover=rate,
                    observing=c["observing"], observing_until=observed.get(month),
                    unknown_reason=c["unknown_reason"])

    rows = []
    for month in months:
        c = counts[month]
        rows.append(dict(summary(month), left=c["left"], early=c["early"],
                         excluded_early=c["excluded_early"], unknown_early=c["unknown_early"],
                         origins=dict(sorted(origins[month].items())), ongoing=c["ongoing"],
                         no_trial=c["no_trial"], elapsed=c["elapsed"], on_trial_exit=c["on_trial_exit"],
                         unknown_trial=c["unknown_trial"], passed=None))
    related = sorted({key for month in months for key in origins[month]} - set(months))
    return dict(months=rows, context=[summary(k) for k in related], asof=asof.isoformat())


def enabled(config):
    settings = (config.get("zup") or {}).get("hr_trial")
    return config.get("mode") == "live" and isinstance(settings,dict) and settings.get("enabled") is True


def periods(options, today=None):
    months = options.get("months")
    if (not isinstance(months,list) or not 1<=len(months)<=12 or
            not all(isinstance(m,str) and re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])",m) for m in months)
            or any(common.month_add(a,1)!=b for a,b in zip(months,months[1:]))):
        raise ValueError("Invalid HR period")
    # Keep the hiring month and three subsequent months in the live observation window.
    if today and month_of(today) > months[-1]:
        current = month_of(today)
        return [m for m in (common.month_add(current, n) for n in range(-3, 1)) if m >= months[0]]
    return months


def refresh(con, config):
    """Run on the existing refresh cycle. Remote reads finish before the short local transaction."""
    from . import zup, zup_hr
    if not enabled(config):
        return False
    settings = config["zup"]
    started = datetime.now(LOCAL)
    stamp = started.isoformat(timespec="seconds")
    error = None
    payload = None
    try:
        months = periods(settings["hr_trial"], started.date())
        reader = zup_hr.Reader(settings)
        day, hires, exits = zup_hr.fetch(reader, months, started.date())
        result = aggregate(months, day, hires, exits)
        from .hr_quality import snapshots
        staff=snapshots(months,day,hires,exits,config)
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",",":"))
    except zup.ZupError as exc:
        error = str(exc)
    except Exception:
        # Never log a body, a URL, a record or credentials.
        error = "Не удалось получить согласованные данные из ЗУП. Проверьте подключение и период."
    with common.db_lock(), con:
        if payload:
            from .hr_hiring import store_hires
            options = settings["hr_trial"]
            previous = con.execute("SELECT checked FROM hr_trial_report WHERE id=1").fetchone()
            if previous and previous[0] > stamp:
                return False
            store_hires(con, months, hires, day)
            con.executemany("""INSERT INTO hr_probation_months(month,updated,payload) VALUES(?,?,?)
                ON CONFLICT(month) DO UPDATE SET updated=excluded.updated,payload=excluded.payload
                WHERE excluded.updated>=hr_probation_months.updated""",
                [(m,stamp,json.dumps(rows,ensure_ascii=False,allow_nan=False)) for m,rows in staff.items()])
            # Before a month leaves the rolling source, retain its latest ledger figures.
            try:
                task_stamp, task_rows = _task_totals(con, options, months, details=True)
            except (TypeError, KeyError, ValueError, IndexError):
                task_stamp, task_rows = None, {}
            for row in result["months"]:
                saved = json.dumps(row, ensure_ascii=False, allow_nan=False)
                tasks = task_rows.get(row["month"])
                con.execute("""INSERT INTO hr_kpi_months(month,updated,observed,payload,task_owner,tasks_asof,tasks)
                               VALUES(?,?,?,?,?,?,?)
                               ON CONFLICT(month) DO UPDATE SET updated=excluded.updated,observed=excluded.observed,
                               payload=excluded.payload,task_owner=coalesce(excluded.task_owner,hr_kpi_months.task_owner),
                               tasks_asof=coalesce(excluded.tasks_asof,hr_kpi_months.tasks_asof),
                               tasks=coalesce(excluded.tasks,hr_kpi_months.tasks)
                               WHERE excluded.updated>=hr_kpi_months.updated""",
                            (row["month"], stamp, result["asof"], saved,
                             options.get("hr_user_id") if tasks else None, task_stamp if tasks else None,
                             json.dumps(tasks) if tasks else None))
        con.execute("""INSERT INTO hr_trial_report(id, checked, updated, error, payload)
                       VALUES (1, ?, ?, ?, ?)
                       ON CONFLICT(id) DO UPDATE SET checked=excluded.checked, error=excluded.error,
                       updated=coalesce(excluded.updated,hr_trial_report.updated),
                       payload=coalesce(excluded.payload,hr_trial_report.payload)
                       WHERE excluded.checked >= hr_trial_report.checked""",
                    (stamp, stamp if payload else None, error, payload))
    return payload is not None


def _task_totals(con, options, months, *, details=False):
    """Only tasks delegated by designated supervisors, from the existing B24 ledger."""
    employee = options.get("hr_user_id")
    supervisors = options.get("supervisor_ids")
    if (type(employee) is not int or employee<=0 or not isinstance(supervisors,list)
            or not supervisors or not all(type(v) is int and v>0 and v!=employee for v in supervisors)):
        return None, {}
    latest = con.execute("""SELECT started FROM sync_log WHERE status='ok'
                            AND instr(message,'task_ledger')>0 ORDER BY id DESC LIMIT 1""").fetchone()
    if not latest:
        return None, {}
    now = datetime.fromisoformat(latest[0])
    rows = []
    for r in con.execute("""SELECT id, uid AS responsible_id, creator AS creator_id, status,
                                   created, deadline, closed, history
                            FROM task_ledger WHERE uid=? AND creator<>uid""",(employee,)):
        if r["creator_id"] not in supervisors:
            continue
        row = dict(r)
        # Workload history additionally records the editor as its fifth field.
        changes = json.loads(row.get("history") or "[]")
        row["history"] = json.dumps([change[:4] for change in changes])
        rows.append(row)
    result = {}
    for month in months:
        if now.date() < common.month_bounds(month)[0]:
            continue
        stats = task_efficiency.calculate(rows,employee,month,now=now)
        result[month] = {k:stats[k] for k in ("total","completed","violations")}
        result[month]["efficiency"] = stats["percent"] if stats["total"] else None
        if details:
            result[month]["rows"] = [dict(id=str(t["id"]), completed=t["completed"],
                                          violations=len(t["violations"])) for t in stats["rows"]]
    return latest[0], result


def report(con, config, *, details=False):
    if not enabled(config):
        return {"available":False}
    entry = con.execute("SELECT checked,updated,error,payload FROM hr_trial_report WHERE id=1").fetchone()
    result = {"available":False, "checked":None, "updated":None, "error":None}
    if not entry:
        return result
    checked,updated,error,payload = entry
    result.update(checked=checked, updated=updated, error=error)
    if not payload:
        return result
    settings = config["zup"]["hr_trial"]
    data = json.loads(payload)
    try:
        months = [r["month"] for r in data["months"]]
        initial = periods(settings)
        if not months or months[0] < initial[0] or months != periods({"months":months}):
            return result
    except ValueError:
        return result
    try:
        task_time, tasks = _task_totals(con, settings, months, details=details)
    except (TypeError, KeyError, ValueError, IndexError):
        task_time, tasks = None, {}
    for row in data["months"]:
        row["tasks"] = tasks.get(row["month"])
    return dict(result, **data, available=True, tasks_asof=task_time)

"""Shared snapshots for the hh.ru dashboard. Data is normalized in the browser first."""
import datetime as dt
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1] / "web" / "personnel"
MAX_BODY = 8 * 1024 * 1024
COUNTERS = frozenset("""views responses calls progress invites unread interviews offers hires
    refused rejected lost unknown discard suitable""".split())
SUMMARY = frozenset("""active archive drafts unique opened answered delay politeness connections
    expenses calls unread""".split())
TEXT = re.compile(r"[\x00-\x1f<>@]|(?:https?://|www\.|/resume/)|(?:\+?7|8)[ ()-]*\d(?:[ ()-]*\d){9}", re.I)


def allowed(user):
    return user.get("role") == "manager" or user.get("view_personnel") is True


class Conflict(ValueError):
    pass


def app_script():
    """Only serve this module after the same permission check as for reports."""
    def read(name):
        return (ROOT / name).read_text(encoding="utf-8-sig")

    constants = {name: json.loads(read(name + ".json")) for name in ("catalog", "sources", "example")}
    constants["css"] = read("personnel.css")
    code = read("app.js").replace("/* HH_READER */", read("reader.js")).replace("/* HH_IMPORT */", read("importer.js"))
    return code.replace("/* HH_RESOURCES */", json.dumps(constants, ensure_ascii=False)).encode()


def text(value, limit, label):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or TEXT.search(value):
        raise ValueError(f"{label}. Укажите текст без контактов, ссылок и данных соискателей.")
    return " ".join(value.split())


def metrics(values, summary=False):
    result = {}
    for key, value in values.items():
        if value is None:
            continue
        maximum = 100 if key in {"opened", "answered", "politeness"} else (10**12 if key == "expenses" else 10**9)
        fraction = summary and key in {"expenses", "delay", "opened", "answered", "politeness"}
        if (type(value) not in (int, float) or not 0 <= value <= maximum
                or not math.isfinite(value) or (not fraction and int(value) != value)):
            raise ValueError("Проверьте значения показателей. Количество должно быть целым, проценты — от 0 до 100.")
        result[key] = value if fraction else int(value)
    return result


def normalize(data):
    if set(data) - {"title", "rows", "summary", "slot", "revision", "base_id"}:
        raise ValueError("Допустимы только сводные показатели подбора.")
    title = text(data.get("title"), 70, "Период отчёта")
    summary = data.get("summary", {})
    if not isinstance(summary, dict) or set(summary) - SUMMARY:
        raise ValueError("В сводке есть недопустимые поля.")
    summary = metrics(summary, True)
    source = data.get("rows")
    if not isinstance(source, list) or not 1 <= len(source) <= 8000:
        raise ValueError("Допустимо от 1 до 8 000 вакансий за период.")
    rows, seen = [], set()
    for i, row in enumerate(source, 1):
        if not isinstance(row, dict) or set(row) - COUNTERS - {"name", "city", "id"}:
            raise ValueError(f"В позиции {i} есть посторонние поля. Загружайте только статистику вакансий.")
        values = metrics({k: v for k, v in row.items() if k in COUNTERS})
        if not values:
            raise ValueError(f"У вакансии {i} нет показателей.")
        values["name"] = text(row.get("name"), 200, f"Название вакансии {i}")
        if row.get("city") not in (None, ""):
            values["city"] = text(row["city"], 75, f"Регион вакансии {i}")
        code = row.get("id")
        if code not in (None, ""):
            if (not isinstance(code, str) or TEXT.search(code)
                    or not re.fullmatch(r"[a-zA-Zа-яА-ЯёЁ0-9._-]{1,36}", code)):
                raise ValueError(f"Проверьте ID вакансии {i}.")
            if code.casefold() in seen:
                raise ValueError("ID вакансии повторяется. Нужна одна строка на вакансию.")
            seen.add(code.casefold())
            values["id"] = code
        rows.append(values)
    return title, rows, summary


def version(con):
    return con.execute("SELECT COALESCE(max(id),0) FROM personnel_reports").fetchone()[0]


def report(con, ident):
    if not re.fullmatch(r"[1-9]\d{0,16}", str(ident)):
        raise ValueError("Некорректный номер отчёта.")
    row = con.execute("SELECT id,title,payload FROM personnel_reports WHERE id=?", (int(ident),)).fetchone()
    if not row:
        raise ValueError("Отчёт не найден. Обновите список периодов.")
    return {"id": row["id"], "title": row["title"], "source": "shared", **json.loads(row["payload"])}


def listing(con):
    rows = con.execute("SELECT id,title,created,row_count,base_id,is_previous FROM personnel_reports ORDER BY id DESC").fetchall()
    result = {"revision": 0, "reports": [], "current": None, "previous": None}
    if not rows:
        return result
    result["reports"] = [{k: row[k] for k in ("id", "title", "created", "row_count")} for row in rows]
    latest = rows[0]
    result["revision"] = latest["id"]
    key = "previous" if latest["is_previous"] else "current"
    result[key] = report(con, latest["id"])
    if latest["base_id"]:
        result["current" if key == "previous" else "previous"] = report(con, latest["base_id"])
    return result


def save(con, data, *, hh_stats=None, observed_at=None):
    title, rows, summary = normalize(data)
    if type(data.get("revision")) is not int or data["revision"] != version(con):
        raise Conflict("Отчёты уже обновлены другим сотрудником. Обновите список и повторите сохранение.")
    slot = data.get("slot")
    base_id = data.get("base_id")
    if slot not in ("current", "previous") or (slot == "previous" and not base_id):
        raise ValueError("Сначала сохраните основной период.")
    if base_id is not None:
        if type(base_id) is not int or report(con, base_id)["title"].casefold() == title.casefold():
            raise ValueError("Для сравнения выберите разные периоды.")
    record = {"rows": rows, "summary": summary}
    # This value is supplied by the server, never by the generic upload endpoint.
    if hh_stats is not None:
        quality = hh_stats.get("quality")
        if quality is not None:
            if not isinstance(quality, dict) or set(quality) - {"opened", "answered", "delay", "politeness", "received"}:
                raise ValueError("Недопустимые поля статистики hh.ru.")
            quality = metrics(quality, True)
        record["source"] = "hh-demo" if hh_stats["demo"] else "hh"
        record["quality30"] = quality
    payload = json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    with con:
        con.execute("""INSERT INTO personnel_reports(title,created,row_count,payload,base_id,is_previous)
                     VALUES(?,?,?,?,?,?)""", (title, (observed_at or dt.datetime.now()).replace(tzinfo=None).isoformat(timespec="seconds"),
                                               len(rows), payload, base_id, int(slot == "previous")))
    return listing(con)


# Calendar views are projections. The original reports and optimistic revision check
# remain available for imports, manual comparisons and the hourly collector.
FIRST_MONTH = "2026-12"
MONTH_NAMES = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()


def archive_version(con):
    return con.execute("SELECT COALESCE(max(sequence),0) FROM personnel_archived").fetchone()[0]


def record_archive(con, entries):
    """Keep closure facts separate from original uploads, without archiving raw HH records."""
    existing={(r[0],r[1]):(r[2],r[3]) for r in con.execute(
        "SELECT vacancy, closed, published, payload FROM personnel_archived")}
    changes=[]
    for record in entries:
        source=record["row"]
        code=str(source["id"])
        if not re.fullmatch(r"[1-9]\d{0,16}",code):
            raise ValueError("Проверьте номер архивной вакансии.")
        published=dt.datetime.fromisoformat(record["published"]).isoformat(timespec="seconds")
        closed=dt.datetime.fromisoformat(record["closed"]).isoformat(timespec="seconds")
        if published>closed:
            raise ValueError("Некорректные даты архивной вакансии.")
        # Older IDs prevent misclassifying a historic vacancy in a later manual upload.
        keep={"id":code}
        if closed[:7]>=FIRST_MONTH:
            keep["name"]=text(source.get("name"),200,"Название вакансии")
            if source.get("city"):
                keep["city"]=text(source["city"],75,"Регион вакансии")
            keep.update(metrics({k:v for k,v in source.items() if k in COUNTERS}))
        payload=json.dumps(keep,ensure_ascii=False,sort_keys=True,separators=(",",":"))
        if existing.get((code,closed))!=(published,payload):
            changes.append((code,published,closed,payload))
    if changes:
        with con:
            con.executemany("""INSERT OR REPLACE INTO personnel_archived
                (vacancy,published,closed,payload) VALUES(?,?,?,?)""",changes)
    return len(changes)


def manual_month(title):
    """Only explicit monthly headings. A file saved in December may cover November."""
    title = " ".join(title.casefold().split())
    for i, label in enumerate(MONTH_NAMES, 1):
        m = re.fullmatch(re.escape(label.casefold()) + r"\s+([0-9]{4})(?:\s+г\.?)?", title)
        if m:
            return f"{m[1]}-{i:02d}"
    m = re.fullmatch(r"([0-9]{4})[-.](0[1-9]|1[0-2])",title)
    if m:
        return m[1]+"-"+m[2]
    m = re.fullmatch(r"(0[1-9]|1[0-2])[.-]([0-9]{4})",title)
    if m:
        return m[2]+"-"+m[1]
    return None


def _point(period):
    rows = period["rows"]
    point = dict(month=period["month"], count=len(rows), at=period["asof"])
    for key in ("views", "responses", "calls", "invites", "interviews", "offers", "hires"):
        point[key] = sum(row[key] for row in rows) if rows and all(key in r for r in rows) else None
    point["conversion"] = (round(100*point["responses"]/point["views"],2)
                           if point["views"] and point["responses"] is not None else None)
    return point


class MonthlyReports:
    """One index per dashboard connection. Caller holds the usual app database lock."""
    def __init__(self):
        self.revision = 0
        self.archive_serial = 0
        self.closed = {}
        self.buckets = {}
        self.cache = {}

    def _index(self, con):
        revision = version(con)
        if revision < self.revision:
            self.__init__()
        if revision == self.revision:
            return
        for row in con.execute("""SELECT id,title,created,payload FROM personnel_reports
                                  WHERE id>? AND id<=? ORDER BY id""",(self.revision,revision)):
            rid, title, created, raw = row
            data = json.loads(raw)
            source = data.get("source","shared")
            if source not in ("hh","shared"):
                continue
            month = created[:7] if source=="hh" else manual_month(title)
            if not month or month<FIRST_MONTH:
                continue
            bucket = self.buckets.setdefault(month,{"known":{}})
            if source=="hh":
                # Keep the last reading even if the vacancy subsequently disappears
                # from the list of active vacancies in the same calendar month.
                for r in data["rows"]:
                    if r.get("id"):
                        bucket["known"][r["id"].casefold()] = (created, r)
                bucket["active"] = (rid,created,data)
            else:
                # Preserve prior identified vacancies, even if a later file is a partial update.
                uploads=bucket.setdefault("uploads",{})
                for key in list(uploads):
                    if isinstance(key,tuple):
                        del uploads[key]
                for n,r in enumerate(data["rows"]):
                    key=r["id"].casefold() if r.get("id") else ("manual",n)
                    uploads[key]=(created,r)
                bucket["manual"] = (rid,created,data)
            self.cache.pop(month,None)
        self.revision = revision

    def _archived(self, con):
        serial=archive_version(con)
        if serial==self.archive_serial:
            return
        self.cache.clear()
        self.closed = {}
        for bucket in self.buckets.values():
            bucket.pop("closed",None)
        for key,published,closed,raw in con.execute(
                "SELECT vacancy,published,closed,payload FROM personnel_archived ORDER BY closed"):
            self.closed[key]=closed
            month=closed[:7]
            if month>=FIRST_MONTH:
                bucket=self.buckets.setdefault(month,{"known":{}})
                bucket.setdefault("closed",{})[key]=(closed,json.loads(raw))
        self.archive_serial=serial

    def _month(self, month, scope):
        cached=self.cache.setdefault(month,{})
        if scope in cached:
            return cached[scope]
        bucket=self.buckets[month]
        manual=bucket.get("manual") if scope!="active" else None
        active=bucket.get("active") if scope!="manual" else None
        archived=bucket.get("closed",{}) if scope=="all" else {}
        sources=[v for v in (manual,active) if v]
        if not sources and not archived:
            return None
        latest=max(sources,key=lambda v:v[0],default=(None,"",{}))
        closed_ids=set()
        excluded=0
        if scope!="all":
            rows=latest[2]["rows"]
        else:
            indexed={}
            def combine(key, at, row):
                previous=indexed.get(key)
                if previous:
                    prior_at, prior_row = previous
                    row = {**prior_row,**row} if at>=prior_at else {**row,**prior_row}
                    at=max(prior_at,at)
                indexed[key]=(at,row)
            if manual:
                for key,(at,r) in bucket["uploads"].items():
                    if (key not in bucket["known"] and key not in archived and
                            key in self.closed and self.closed[key][:7]<month):
                        excluded+=1
                        continue
                    combine(key,at,r)
            for key, (at,r) in bucket["known"].items():
                combine(key,at,r)
            for key, (at,r) in archived.items():
                combine(key,at,r)
                if key not in bucket["known"] or bucket["known"][key][0]<=at:
                    closed_ids.add(key)
            rows=[r for _,r in indexed.values()]
        if not rows:
            return None
        summary=dict(manual[2].get("summary",{})) if manual else {}
        if active:
            summary.update(active[2].get("summary",{}))
        label=MONTH_NAMES[int(month[5:])-1]+" "+month[:4]
        asof=max([latest[1]]+[at for at,_ in archived.values()])
        result=dict(id=latest[0],title=label,month=month,asof=asof,source="monthly",
                    rows=rows,summary=summary,has_hh=bool(active or archived),has_manual=bool(manual),
                    closed_ids=sorted(closed_ids),excluded=excluded,
                    quality30=active[2].get("quality30") if active else None)
        cached[scope]=(result,_point(result))
        return cached[scope]

    def view(self,con,query):
        self._index(con)
        self._archived(con)
        scope=query.get("scope") or "all"
        if scope not in ("all","active","manual"):
            raise ValueError("Неизвестный состав вакансий.")
        calendar={k:p for k in sorted(self.buckets) if (p:=self._month(k,scope))}
        chosen=query.get("month") or (max(calendar) if calendar else "")
        if chosen and chosen not in calendar:
            raise ValueError("Нет данных за выбранный месяц.")
        compare=query.get("compare")
        if not compare:
            compare=common_previous(chosen) if chosen else None
            if compare not in calendar:
                compare=None
        elif compare=="none":
            compare=None
        elif compare not in calendar or compare==chosen:
            raise ValueError("Для сравнения выберите другой доступный месяц.")
        modes=["all"]+[key for key in ("active","manual") if any(key in v for v in self.buckets.values())]
        scope_months={key:[month for month,bucket in self.buckets.items() if key=="all" or key in bucket]
                      for key in modes}
        return dict(revision=self.revision,archive_revision=self.archive_serial,scope=scope,scopes=modes,scope_months=scope_months,
                    months=[v[1] for v in calendar.values()],
                    reports=[dict(id=k,title=v[0]["title"]) for k,v in reversed(calendar.items())],
                    current=calendar[chosen][0] if chosen else None,
                    previous=calendar[compare][0] if compare else None)


def common_previous(month):
    year,num=map(int,month.split("-"))
    return f"{year}-{num-1:02d}" if num>1 else f"{year-1}-12"

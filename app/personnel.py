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


def save(con, data, *, hh_stats=None):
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
                     VALUES(?,?,?,?,?,?)""", (title, dt.datetime.now().isoformat(timespec="seconds"),
                                               len(rows), payload, base_id, int(slot == "previous")))
    return listing(con)

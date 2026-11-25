"""One production pilot. 'init' takes a baseline; scheduled 'tick' runs one poll."""
import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from .bitrix24 import Bitrix24
from .common import load_config
from .crm_exchange_links import bind, database_file, open_links, read_links, scope
from .crm_exchange_pilot import payload, write_item
from .crm_exchange_preview import (
    LOGISTICS, NOTICE, NUMBER, PREPARED, SALE, company_name, load_snapshot, plan_matches,
)
from .onec import OneC
from .onec_operations import DOCUMENTS, _pages


TASK = "TTK-CRM-One-Deal-Pilot"
REPORT = "crm-one-deal-pilot.html"
TERMINAL = {"done", "review"}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def schema(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS pilot_run (
            id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL, phase TEXT NOT NULL,
            started TEXT NOT NULL, last_poll TEXT, kind TEXT, ref TEXT, number TEXT,
            company INTEGER, fields TEXT, deal INTEGER, checks INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS pilot_seen (
            kind TEXT, ref TEXT, state TEXT NOT NULL, PRIMARY KEY(kind,ref));
        CREATE TABLE IF NOT EXISTS pilot_log (
            id INTEGER PRIMARY KEY, at TEXT NOT NULL, message TEXT NOT NULL);
    """)


def event(con, message):
    con.execute("INSERT INTO pilot_log(at,message) VALUES (?,?)", (now(), message))


def documents(cfg):
    onec = OneC(cfg["onec"])
    result = {}
    for kind in ("kp", "tender"):
        for d in _pages(onec, DOCUMENTS[kind], {"$select": "Ref_Key,Date,DeletionMark,Number"}, page_size=1000):
            result[kind, d["Ref_Key"]] = d
    return result


def initialize(con, cfg):
    if con.execute("SELECT 1 FROM pilot_run").fetchone():
        raise ValueError("Пилот уже инициализирован")
    docs = documents(cfg)
    with con:
        con.execute("INSERT INTO pilot_run(id,scope,phase,started) VALUES(1,?,'waiting',?)", (scope(cfg), now()))
        con.executemany("INSERT INTO pilot_seen VALUES(?,?,'baseline')", docs.keys())
        event(con, f"Зафиксированы существующие документы: {len(docs)}.")


def company_ids(api, doc):
    client = company_name((doc.get("Клиент") or {}).get("Description"))
    if not client:
        return []
    rows = api.list_all("crm.company.list", {"filter": {"%TITLE": max(client, key=len)}, "select": ["ID", "TITLE"]})
    return [int(r["ID"]) for r in rows if company_name(r["TITLE"]) == client]


def reserve(con, kind, doc, company, fields):
    with con:
        changed = con.execute("""UPDATE pilot_run SET phase='reserved',kind=?,ref=?,number=?,company=?,fields=?
                    WHERE id=1 AND phase='waiting'""", (kind, doc["Ref_Key"], doc["Number"].strip(), company,
                                                       json.dumps(fields, ensure_ascii=False))).rowcount
        if changed:
            event(con, f"Выбран документ {doc['Number'].strip()}. Разрешена одна попытка создания.")
    return bool(changed)


def equivalent(field, actual, expected):
    if field in (SALE, LOGISTICS):
        try:
            return float(actual) == float(expected)
        except (ValueError, TypeError):
            return False
    return str(actual or "").strip() == str(expected or "").strip()


def verify(con, api, row, replay=None):
    """Read-only remote reconciliation, even if add succeeded before a crash."""
    expected = json.loads(row["fields"])
    origin = {"=ORIGINATOR_ID": expected["originatorId"], "=ORIGIN_ID": expected["originId"]}
    hits = api.list_all("crm.deal.list", {"filter": origin, "select": ["ID","ORIGIN_ID","ORIGINATOR_ID"]})
    checks = row["checks"] + 1
    with con:
        con.execute("UPDATE pilot_run SET checks=? WHERE id=1", (checks,))
        if len(hits) != 1:
            event(con, f"По внешнему ID найдено сделок: {len(hits)}. Повторное создание заблокировано.")
            if hits or checks >= 3:
                con.execute("UPDATE pilot_run SET phase='review' WHERE id=1")
            return
        hit = hits[0]
        deal_id = int(hit["ID"])
        if (row["deal"] and row["deal"] != deal_id) or hit.get("ORIGIN_ID") != expected["originId"] or hit.get("ORIGINATOR_ID") != "TTK_1C":
            con.execute("UPDATE pilot_run SET phase='review' WHERE id=1")
            event(con, "Ответ CRM не соответствует внешнему ID или сохранённой карточке.")
            return
        card = api.call("crm.deal.get", {"id": deal_id})["result"]
        names = {"title":"TITLE", "companyId":"COMPANY_ID", "categoryId":"CATEGORY_ID",
                 "stageId":"STAGE_ID", "originId":"ORIGIN_ID", "originatorId":"ORIGINATOR_ID"}
        differences = [field for field, value in expected.items()
                       if not equivalent(field, card.get(names.get(field, field)), value)]
        # Also detect a second card bearing this document number without our origin.
        peers = api.list_all("crm.deal.list", {"filter": {"=COMPANY_ID": row["company"], "="+NUMBER: row["number"]},
                                               "select": ["ID", "DATE_CREATE"]})
        same_year = {int(d["ID"]) for d in peers if d["DATE_CREATE"][:4] == card["DATE_CREATE"][:4]}
        event(con, f"Сделка №{deal_id}. Стадия {card['STAGE_ID']}. По внешнему ID: 1; "
                   f"по номеру и компании за год создания карточки: {len(same_year)}. "
                   + ("Расхождения: " + ", ".join(differences) if differences else "Все переданные поля совпали."))
        bind(con, row["scope"], row["kind"], row["ref"], deal_id, "pilot")
        phase = "checked" if row["phase"] == "reserved" else "done"
        if same_year != {deal_id} or differences:
            # Still capture a second independent poll after the first observation.
            phase = "checked" if row["phase"] == "reserved" else "review"
        if replay is not None:
            ok, detail = replay(deal_id)
            event(con, detail)
            if not ok:
                phase = "review"
        con.execute("UPDATE pilot_run SET phase=?,deal=? WHERE id=1", (phase, deal_id))


def tick(con, cfg):
    row = con.execute("SELECT * FROM pilot_run WHERE id=1").fetchone()
    if not row or row["scope"] != scope(cfg):
        raise ValueError("Отсутствует базовый снимок для этого подключения")
    if row["phase"] in TERMINAL:
        return
    with con:
        con.execute("UPDATE pilot_run SET last_poll=? WHERE id=1", (now(),))
    api = Bitrix24({**cfg["bitrix24"], "request_attempts": 1})
    if row["phase"] != "waiting":
        def replay(deal_id):
            source = OneC(cfg["onec"])._odata(DOCUMENTS[row["kind"]], {
                "$select":"Date,DeletionMark", "$filter":f"Ref_Key eq guid'{row['ref']}'", "$format":"json"})
            if len(source) != 1 or source[0]["DeletionMark"]:
                return False, "Повторная обработка: документ 1С недоступен или помечен на удаление."
            day = dt.date.fromisoformat(source[0]["Date"][:10])
            snap = load_snapshot(cfg, day, day)
            matches = [m for m in plan_matches(snap, read_links(cfg))
                       if m[0] == row["kind"] and m[1]["Ref_Key"] == row["ref"]]
            if len(matches) != 1 or matches[0][2] != "Связать" or [int(d["ID"]) for d in matches[0][3]] != [deal_id]:
                return False, "Повторная обработка: однозначная связь не подтвердилась. Записей: 0."
            changes = payload(matches[0][1], snap[1].get(row["ref"], []), matches[0][3][0], snap[4], snap[5][5])
            return not changes, ("Повторная обработка: найдена та же сделка. Записей: 0. " +
                                 ("Новые расхождения: "+", ".join(changes) if changes else "Изменений не требуется."))
        verify(con, api, row, replay if row["phase"] == "checked" else None)
        return
    docs = documents(cfg)
    seen = {(r[0], r[1]): r[2] for r in con.execute("SELECT kind,ref,state FROM pilot_seen")}
    fresh = [(k, d) for k, d in docs.items() if seen.get(k) not in ("baseline", "skip") and not d["DeletionMark"]]
    snapshots = {}
    for (kind, ref), header in sorted(fresh, key=lambda item: (item[1]["Date"], item[0])):
        day = dt.date.fromisoformat(header["Date"][:10])
        if (kind, ref) not in seen:
            with con:
                con.execute("INSERT OR IGNORE INTO pilot_seen VALUES(?,?,'new')", (kind, ref))
                event(con, f"Впервые замечен {header['Number'].strip()}.")
        if day not in snapshots:
            s = load_snapshot(cfg, day, day)
            matches = {(m[0], m[1]["Ref_Key"]): m for m in plan_matches(s, read_links(cfg))}
            snapshots[day] = s, matches
        s, matches = snapshots[day]
        if (kind, ref) not in matches:
            continue
        _, doc, action, candidates, reason = matches[kind, ref]
        if action != "Создать" or candidates:
            with con:
                con.execute("UPDATE pilot_seen SET state='skip' WHERE kind=? AND ref=?", (kind, ref))
                event(con, f"{header['Number'].strip()}: пропущен. {reason}")
            continue
        companies = company_ids(api, doc)
        if len(companies) != 1:
            if seen.get((kind, ref)) != "company":
                with con:
                    event(con, f"{doc['Number'].strip()}: однозначная компания пока не найдена.")
                    con.execute("UPDATE pilot_seen SET state='company' WHERE kind=? AND ref=?", (kind, ref))
            continue
        company = companies[0]
        fields = payload(doc, s[1].get(ref, []), None, s[4], s[5][5])
        fields.update(companyId=company, categoryId=5, stageId=PREPARED,
                      title=doc["Number"].strip() + " · " + doc["Клиент"]["Description"],
                      originatorId="TTK_1C", originId=row["scope"].split("/",1)[1]+":"+kind+":"+ref)
        if doc.get("НомерИзвещения"):
            fields[NOTICE] = doc["НомерИзвещения"].strip()
        # Narrow, fresh identification reads just before the single add.
        filters = [{"=ORIGIN_ID": fields["originId"]}, {"="+NUMBER: doc["Number"].strip()},
                   {"%TITLE": doc["Number"].strip()}]
        if NOTICE in fields:
            filters += [{"="+NOTICE: fields[NOTICE]}, {"%TITLE": fields[NOTICE]}]
        if any(api.call("crm.deal.list", {"filter": f, "select": ["ID"]})["result"] for f in filters):
            with con:
                con.execute("UPDATE pilot_seen SET state='skip' WHERE kind=? AND ref=?", (kind, ref))
                event(con, f"{doc['Number'].strip()}: при повторной проверке найдена возможная сделка.")
            continue
        if not reserve(con, kind, doc, company, fields):
            return
        deal = write_item(api, "crm.item.add", fields)
        with con:
            con.execute("UPDATE pilot_run SET deal=? WHERE id=1", (deal,))
            event(con, f"Б24 вернул созданную сделку №{deal}.")
        verify(con, api, con.execute("SELECT * FROM pilot_run WHERE id=1").fetchone())
        return


def publish(con, cfg):
    row = con.execute("SELECT * FROM pilot_run WHERE id=1").fetchone()
    phase = {"waiting":"Ожидается новый документ", "reserved":"Проверяется результат попытки",
             "checked":"Ожидается повторная сверка", "done":"Пилот завершён", "review":"Требуется проверка результата"}
    host = urlsplit(cfg["bitrix24"]["webhook"]).hostname
    body = ["<!doctype html><html lang=ru><meta charset=utf-8><title>Пилот 1С → Б24</title>",
            "<style>body{max-width:60em;margin:3em auto;padding:0 1em;font:16px/1.5 system-ui}time{color:#526076}</style>",
            "<h1>Пилот 1С → Б24</h1>", "<h2>"+phase[row["phase"]]+"</h2>",
            "<p>Последняя проверка: "+html.escape(row["last_poll"] or row["started"])+"</p>"]
    if row["deal"]:
        body.append(f'<a href="https://{html.escape(host)}/crm/deal/details/{row["deal"]}/">Сделка №{row["deal"]}</a>')
    for at, message in con.execute("SELECT at,message FROM pilot_log ORDER BY id DESC"):
        body.append(f"<p><time>{html.escape(at)}</time> · {html.escape(message)}</p>")
    path = database_file(cfg).with_name(REPORT)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        f.write("\n".join(body)+"</html>")
    os.replace(f.name, path)
    return row["phase"]


def main():
    import sqlite3
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init","tick"])
    parser.add_argument("--scheduled", action="store_true")
    args = parser.parse_args()
    cfg = load_config()
    with closing(open_links(database_file(cfg))) as con:
        con.row_factory = sqlite3.Row
        schema(con)
        if args.command == "init":
            initialize(con, cfg)
        else:
            try:
                tick(con, cfg)
            except Exception as exc:
                # API errors may contain webhook URLs; retain only diagnostic codes.
                code = re.search(r"HTTP \d{3}|ACCESS_DENIED|INVALID_CREDENTIALS", str(exc))
                with con:
                    event(con, "Ошибка проверки: "+type(exc).__name__+(" "+code[0] if code else ""))
                if con.execute("SELECT 1 FROM pilot_run").fetchone():
                    publish(con, cfg)
                raise SystemExit(1) from None
        phase = publish(con, cfg)
    if args.scheduled and phase in TERMINAL:
        subprocess.run(["schtasks.exe", "/Change", "/TN", TASK, "/Disable"], check=True)


if __name__ == "__main__":
    main()

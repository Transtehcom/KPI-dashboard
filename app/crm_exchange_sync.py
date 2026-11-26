"""Continuous first-save exchange. Initialize once, then schedule tick every five minutes."""
import argparse
import datetime as dt
import html
import json
import os
import sqlite3
import tempfile
from contextlib import closing

from .bitrix24 import Bitrix24
from .common import load_config
from .crm_exchange_links import bind, database_file, open_links, scope
from .crm_exchange_pilot import payload, write_item
from .crm_exchange_preview import NOTICE, NUMBER, PREPARED, load_snapshot, plan_matches
from .crm_exchange_watch import company_ids, documents, equivalent, now


CARD_KEYS = {"stageId": "STAGE_ID", "categoryId": "CATEGORY_ID", "title": "TITLE",
             "companyId": "COMPANY_ID", "originId": "ORIGIN_ID", "originatorId": "ORIGINATOR_ID"}
REPORT = "crm-exchange-live.html"


def initialize(con, cfg):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS sync_run (
            id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL, started TEXT NOT NULL,
            checked TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS sync_docs (
            kind TEXT NOT NULL, ref TEXT NOT NULL, number TEXT NOT NULL, state TEXT NOT NULL,
            changed TEXT, deal INTEGER, expected TEXT, note TEXT, PRIMARY KEY(kind,ref));
    """)
    if con.execute("SELECT 1 FROM sync_run").fetchone():
        raise ValueError("Стартовый снимок уже существует")
    rows = documents(cfg)
    if {kind for kind, _ in rows} != {"kp", "tender"} or rows.keys() != documents(cfg).keys():
        raise ValueError("Стартовая выборка неполная или изменилась. Повторите инициализацию")
    with con:
        con.execute("INSERT INTO sync_run(id,scope,started) VALUES(1,?,?)", (scope(cfg), now()))
        con.executemany("INSERT INTO sync_docs(kind,ref,number,state) VALUES(?,?,?,'baseline')",
                        ((kind, ref, doc["Number"].strip()) for (kind, ref), doc in rows.items()))


def lookup(con, key):
    return con.execute("SELECT * FROM sync_docs WHERE kind=? AND ref=?", key).fetchone()


def review(con, key, reason, previous):
    with con:
        con.execute("UPDATE sync_docs SET state='review',changed=?,note=? WHERE kind=? AND ref=? AND state=?",
                    (now(), reason, *key, previous))


def prepare(con, cfg, api, key, header, namespace):
    day = dt.date.fromisoformat(header["Date"][:10])
    snapshot = load_snapshot(cfg, day, day)
    links = {(k, ref): (deal, source) for k, ref, deal, source in
             con.execute("SELECT kind,ref,deal,origin FROM links WHERE scope=?", (namespace,))}
    match = next((m for m in plan_matches(snapshot, links) if (m[0], m[1]["Ref_Key"]) == key), None)
    if match is None:
        return  # Document date or deletion mark may have changed during the read.
    kind, doc, action, candidates, reason = match
    if action == "Проверить":
        review(con, key, reason, "new")
        return
    number = doc["Number"].strip()
    if not number or NUMBER not in snapshot[5][5] or "STAGE_ID" not in snapshot[5][5]:
        review(con, key, "Проверьте номер документа и поля номера и стадии в форме Б24", "new")
        return
    ref = key[1]
    target = None
    if action == "Связать" and len(candidates) == 1:
        selected = candidates[0]
        target = int(selected["ID"])
        card = api.call("crm.deal.get", {"id": target})["result"]
        if any(card.get(f) != selected.get(f) for f in ("ID", "TITLE", "CATEGORY_ID", "COMPANY_ID", NUMBER, NOTICE)):
            return  # Match changed. Reevaluate against a fresh snapshot next poll.
        fields = payload(doc, snapshot[1].get(ref, []), card, snapshot[4], snapshot[5][5])
        # First-save matching only fills the identity and advances the intake stage.
        # A pre-existing card may already contain manager-entered commercial figures.
        fields = {k: v for k, v in fields.items() if k in (NUMBER, "stageId")}
    elif action == "Создать" and not candidates:
        companies = company_ids(api, doc)
        if len(companies) != 1:
            review(con, key, f"Совпадений компании по клиенту 1С: {len(companies)}", "new")
            return
        external = namespace.split("/", 1)[1] + ":" + kind + ":" + ref
        filters = [{"=ORIGIN_ID": external}, {"="+NUMBER: number}, {"%TITLE": number}]
        notice = (doc.get("НомерИзвещения") or "").strip()
        if notice:
            filters.extend([{"="+NOTICE: notice}, {"%TITLE": notice}])
        if any(api.list_all("crm.deal.list", {"filter": f, "select": ["ID"]}) for f in filters):
            review(con, key, "При контрольном поиске найдена возможная сделка", "new")
            return
        fields = payload(doc, snapshot[1].get(ref, []), None, snapshot[4], snapshot[5][5])
        fields.update(categoryId=5, stageId=PREPARED, companyId=companies[0],
                      title=number + " · " + doc["Клиент"]["Description"], originatorId="TTK_1C", originId=external)
        if notice:
            fields[NOTICE] = notice
    else:
        review(con, key, "Неоднозначное решение по карточке", "new")
        return

    # Commit the intended operation before contacting CRM. A restarted worker can only read
    # back this operation; it cannot repeat an add with an unknown outcome.
    with con:
        con.execute("BEGIN IMMEDIATE")
        if lookup(con, key)["state"] != "new":
            return
        if target is None:
            con.execute("INSERT INTO links VALUES (?,?,?,NULL,'pending')", (namespace, *key))
        else:
            bind(con, namespace, *key, target, "sync")
        con.execute("UPDATE sync_docs SET state='verify',expected=?,deal=?,changed=?,note=? WHERE kind=? AND ref=?",
                    (json.dumps(fields, ensure_ascii=False), target, now(),
                     "Создание" if target is None else "Сопоставление", *key))
    if fields:
        result = write_item(api, "crm.item.add" if target is None else "crm.item.update", fields, target)
        with con:
            con.execute("UPDATE sync_docs SET deal=? WHERE kind=? AND ref=?", (result, *key))


def verify(con, api, key, namespace):
    row = lookup(con, key)
    fields = json.loads(row["expected"])
    target = row["deal"]
    if "originId" in fields:
        hits = api.list_all("crm.deal.list", {"filter": {"=ORIGINATOR_ID": "TTK_1C", "=ORIGIN_ID": fields["originId"]},
                                             "select": ["ID"]})
        if len(hits) != 1 or (target and target != int(hits[0]["ID"])):
            review(con, key, f"После попытки создания найдено карточек по внешнему ID: {len(hits)}", "verify")
            return
        target = int(hits[0]["ID"])
    card = api.call("crm.deal.get", {"id": target})["result"]
    expected = {NUMBER: row["number"], "categoryId": 5, **fields}
    differences = [k for k, v in expected.items() if not equivalent(k, card.get(CARD_KEYS.get(k, k)), v)]
    if differences or int(card["ID"]) != target:
        review(con, key, "Расхождение при чтении из Б24: " + ", ".join(differences or ["ID"]), "verify")
        return
    if "originId" in fields:
        peers = api.list_all("crm.deal.list", {"filter": {"=COMPANY_ID": fields["companyId"], "="+NUMBER: row["number"]},
                                               "select": ["ID", "DATE_CREATE"]})
        same_year = {int(d["ID"]) for d in peers if d["DATE_CREATE"][:4] == card["DATE_CREATE"][:4]}
        if same_year != {target}:
            review(con, key, "Контроль по компании, номеру и году создания выявил расхождение", "verify")
            return
    with con:
        bind(con, namespace, *key, target, "sync")
        con.execute("UPDATE sync_docs SET state='done',deal=?,changed=? WHERE kind=? AND ref=?", (target, now(), *key))


def tick(con, cfg):
    namespace = scope(cfg)
    run = con.execute("SELECT scope FROM sync_run WHERE id=1").fetchone()
    if not run or run[0] != namespace:
        raise ValueError("Для этого подключения нет стартового снимка")
    headers = documents(cfg)
    if {k for k, _ in headers} != {"kp", "tender"}:
        raise ValueError("Неполная выборка документов 1С")
    known = set((r[0], r[1]) for r in con.execute("SELECT kind,ref FROM sync_docs"))
    with con:
        con.executemany("INSERT OR IGNORE INTO sync_docs(kind,ref,number,state,changed) VALUES(?,?,?,'new',?)",
                        ((*key, d["Number"].strip(), now()) for key, d in headers.items() if key not in known))
    api = Bitrix24({**cfg["bitrix24"], "request_attempts": 1})
    errors = []
    for kind, ref, state in con.execute("SELECT kind,ref,state FROM sync_docs WHERE state IN ('verify','new') ORDER BY rowid").fetchall():
        key = (kind, ref)
        try:
            if state == "new":
                header = headers.get(key)
                if not header or header["DeletionMark"]:
                    review(con, key, "Документ отсутствует или помечен на удаление", "new")
                    continue
                prepare(con, cfg, api, key, header, namespace)
            if lookup(con, key)["state"] == "verify":
                verify(con, api, key, namespace)
        except sqlite3.IntegrityError:
            review(con, key, "Конфликт сохранённой связи документа или сделки", lookup(con, key)["state"])
        except Exception as exc:
            errors.append(f"{kind} {headers.get(key, {}).get('Number', '')}: {type(exc).__name__}")
    with con:
        con.execute("UPDATE sync_run SET checked=?,error=? WHERE id=1", (now(), ", ".join(errors) or None))
    return not errors


def publish(con, cfg):
    row = con.execute("SELECT * FROM sync_run WHERE id=1").fetchone()
    counts = dict(con.execute("SELECT state,count(*) FROM sync_docs GROUP BY state").fetchall())
    lines = ["<!doctype html><html lang=ru><meta charset=utf-8><title>Обмен 1С → Б24</title>",
             "<style>body{max-width:70em;margin:3em auto;padding:0 1em;font:16px/1.5 system-ui}</style>",
             "<h1>КП и тендеры из 1С в Битрикс24</h1>", "<p>Включено " + html.escape(row["started"]),
             " · Последний опрос " + html.escape(row["checked"] or "ожидается") + "</p>",
             f"<p>В стартовом снимке {counts.get('baseline', 0)} · Обработано {counts.get('done', 0)}"
             f" · На сверке {counts.get('review', 0)} · В очереди {counts.get('verify', 0)+counts.get('new', 0)}</p>"]
    if row["error"]:
        lines.append("<p>Ошибка последней проверки: " + html.escape(row["error"]) + "</p>")
    for r in con.execute("SELECT * FROM sync_docs WHERE state!='baseline' ORDER BY changed DESC"):
        label = {"new": "В очереди", "verify": "Проверка записи", "review": "На сверке", "done": "Проверено"}[r["state"]]
        deal = f' · <a href="https://{html.escape(row["scope"].split("/")[0])}/crm/deal/details/{r["deal"]}/">№{r["deal"]}</a>' if r["deal"] else ""
        lines.append(f'<p>{html.escape(r["number"])} · {label}{deal} · {html.escape(r["note"] or "")}</p>')
    path = database_file(cfg).with_name(REPORT)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "</html>")
    os.replace(f.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["init", "tick"])
    args = parser.parse_args()
    cfg = load_config()
    with closing(open_links(database_file(cfg))) as con:
        con.row_factory = sqlite3.Row
        if args.command == "init":
            initialize(con, cfg)
        else:
            try:
                ok = tick(con, cfg)
            except Exception as exc:
                with con:
                    con.execute("UPDATE sync_run SET error=? WHERE id=1", (type(exc).__name__,))
                publish(con, cfg)
                raise SystemExit(1) from None
            publish(con, cfg)
            return 0 if ok else 1
        publish(con, cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

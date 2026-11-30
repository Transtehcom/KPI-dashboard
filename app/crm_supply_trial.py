"""Five-minute supply-stage trial, permanently limited to one existing deal per installation."""
import datetime as dt
import json
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from .bitrix24 import Bitrix24
from .common import load_config
from .crm_exchange_links import database_file, read_links, scope
from .crm_exchange_pilot import write_item
from .crm_exchange_preview import (
    CARRIER, LOGISTICS, LOGISTICS_COMMENT, NOTICE, NUMBER, PREPARED, company_name, in_title, load_snapshot,
    logistics_total, plan_matches,
)
from .crm_exchange_watch import company_ids, now
from .onec import OneC
from .onec_operations import DOCUMENTS, EMPTY, TYPES, _pages


CALCULATED = "C5:PREPAYMENT_INVOICE"
LOGISTICS_CALCULATED = "C5:EXECUTING"
OFFER_PREPARED = "C5:FINAL_INVOICE"
OFFER_SUBMITTED = "C5:UC_39RB33"
PROCESSED_REQUEST_STATUS = "Отработана"
COST = "UF_CRM_1791189254"
SUPPLIERS = "UF_CRM_1791189003"
COMMENT = "UF_CRM_1791190249"
PARENT = "ДокументОснования"
MANAGER = {"kp": "Менеджер_Key", "tender": "ВедущийМенеджер_Key"}


def read_one(onec, entity, ref, columns=None):
    query = {"$format": "json", "$filter": f"Ref_Key eq guid'{UUID(ref)}' and DeletionMark eq false"}
    if columns:
        query["$select"] = columns
    rows = onec._odata(entity, query)
    return rows[0] if len(rows) == 1 else {}


def same_source(req, kind, root):
    return (bool(root) and TYPES.get(req.get(PARENT + "_Type")) == kind and req.get(PARENT) == root["Ref_Key"]
            and req.get("Менеджер_Key") not in (None, "", EMPTY)
            and req["Менеджер_Key"] in (root.get(MANAGER[kind]), root.get("Автор_Key")))


def candidate(cfg, api, onec):
    deals = api.list_all("crm.deal.list", {"filter": {"=CATEGORY_ID": 5, "=STAGE_ID": PREPARED},
                                          "select": ["ID", "TITLE", NOTICE, NUMBER]})
    if not deals:
        return None
    links = read_links(cfg)
    eligible_ids = {int(d["ID"]) for d in deals}
    headers = _pages(onec, DOCUMENTS["supply"], {"$select": "Ref_Key,Date,СтатусЗаявки,ДокументОснования,"
                     "ДокументОснования_Type,Менеджер_Key", "$filter": "DeletionMark eq false"}, page_size=1000)
    daily = {}
    for h in sorted(headers, key=lambda r: (r["Date"], r["Ref_Key"])):
        kind = TYPES.get(h[PARENT + "_Type"])
        if h["СтатусЗаявки"] != PROCESSED_REQUEST_STATUS or kind not in MANAGER:
            continue
        key = (kind, h[PARENT])
        root = read_one(onec, DOCUMENTS[kind], key[1])
        if not same_source(h, kind, root):
            continue
        number = root["Number"].strip()
        notice = (root.get("НомерИзвещения") or "").strip()
        if links.get(key, (None,))[0] not in eligible_ids and not any(
            (d.get(NUMBER) or "").strip() == number or in_title(number, d["TITLE"])
            or (notice and notice == (d.get(NOTICE) or "").strip()) for d in deals
        ):
            continue
        day = dt.date.fromisoformat(root["Date"][:10])
        if day not in daily:
            daily[day] = list(plan_matches(load_snapshot(cfg, day, day, include_related=False), links))
        for doc_kind, doc, action, matches, _ in daily[day]:
            if (doc_kind, doc["Ref_Key"]) == key and action == "Связать" and len(matches) == 1:
                deal = matches[0]
                if deal["STAGE_ID"] == PREPARED and int(deal["ID"]) in eligible_ids:
                    return kind, root, h["Ref_Key"], int(deal["ID"])
    return None


def gross_cost(lines):
    net_total = Decimal(0)
    for line in lines:
        amount = line.get("СуммаТекущегоПоставщика")
        if amount in (None, ""):
            return None
        net_total += Decimal(str(amount))
    if net_total <= 0:
        return None
    total = (net_total * Decimal("1.22")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(total, ".2f")


def supplier_refs(onec, api, req):
    refs = []
    unresolved = []
    for i in range(1, 11):
        key = req.get(f"Поставщик{i}_Key")
        if key in (None, "", EMPTY):
            continue
        partner = read_one(onec, "Catalog_Партнеры", key, "Description")
        title = partner.get("Description")
        accounts = _pages(onec, "Catalog_Контрагенты", {"$select": "Ref_Key,ИНН",
                          "$filter": f"Партнер_Key eq guid'{UUID(key)}' and DeletionMark eq false"})
        ids = set()
        inns = {a["ИНН"].strip() for a in accounts if (a.get("ИНН") or "").strip()}
        for inn in inns:
            hits = api.list_all("crm.requisite.list", {"filter": {"ENTITY_TYPE_ID": 4, "=RQ_INN": inn},
                                                       "select": ["ENTITY_ID", "RQ_INN"]})
            ids.update(int(h["ENTITY_ID"]) for h in hits if str(h.get("RQ_INN") or "").strip() == inn)
        if not ids and title:
            names = company_ids(api, {"Клиент": partner})
            if len(names) == 1:
                existing = api.list_all("crm.requisite.list", {"filter": {"ENTITY_TYPE_ID": 4, "ENTITY_ID": names[0]},
                                                               "select": ["RQ_INN"]}) if inns else []
                other = {str(h["RQ_INN"]).strip() for h in existing if h.get("RQ_INN")}
                if not other or other & inns:
                    ids.update(names)
        if len(ids) == 1:
            ref = f"CO_{ids.pop()}"
            if ref not in refs:
                refs.append(ref)
        else:
            unresolved.append(title or f"Поставщик {i}")
    return refs, unresolved


def transport_carriers(api, transport, previous):
    names = {}
    for line in transport.get("РезультатыРасчета") or []:
        if not line.get("Флаг"):
            continue
        title = (line.get("ТранспортнаяКомпания") or "").strip()
        words = company_name(title)
        if not words:
            return None, "Перевозчик: в отмеченной строке отсутствует название компании"
        names.setdefault("".join(words), (title, words[0]))
    if not names and not previous:
        return None, ""

    fields = api.list_all("crm.deal.userfield.list", {"filter": {"FIELD_NAME": CARRIER}})
    if (len(fields) != 1 or fields[0].get("USER_TYPE_ID") != "crm" or fields[0].get("MULTIPLE") != "Y"
            or not all(fields[0].get("SETTINGS", {}).get(kind) == "Y" for kind in ("COMPANY", "CONTACT"))):
        titles = ", ".join(title for title, _ in names.values())
        return None, f"Перевозчик: требуется множественное поле для компаний и контактов. Выбрано в 1С: {titles}"
    refs = []
    for key, (title, first_word) in names.items():
        # A short substring also finds CRM names with different word spacing.
        hits = api.list_all("crm.company.list", {"filter": {"%TITLE": first_word[:5]}, "select": ["ID", "TITLE"]})
        ids = {hit["ID"] for hit in hits if "".join(company_name(hit["TITLE"])) == key}
        if len(ids) != 1:
            return None, f"Перевозчик на сверке: {title}, совпадений в Б24 — {len(ids)}"
        refs.append(f"CO_{ids.pop()}")
    return refs, ""


def comparable(field, value):
    if value is False or value in (None, "", []):
        return None
    if field in (COST, LOGISTICS):
        return Decimal(str(value))
    if field == SUPPLIERS or (field == CARRIER and isinstance(value, list)):
        return tuple(sorted(value))
    return str(value).replace("\r\n", "\n")


def processed_transports(onec, trial):
    bases = ("ДокументОснование", "ДокументОснование2")
    supply = f"cast(guid'{UUID(trial['ref'])}', '{DOCUMENTS['supply']}')"
    by_supply = " or ".join(f"{base} eq {supply}" for base in bases)
    columns = [name for base in bases for name in (base, base + "_Type")]
    rows = _pages(onec, DOCUMENTS["transport"], {
        "$select": ",".join(["Ref_Key", "Статус", "Комментарий", "РезультатыРасчета", *columns]),
        "$filter": f"DeletionMark eq false and ({by_supply})",
    })
    expected = {(trial["kind"], trial["parent"]), ("supply", trial["ref"])}
    matched = []
    for row in rows:
        parents = {(TYPES.get(row.get(base + "_Type")), row.get(base)) for base in bases}
        if parents == expected and row["Статус"] == PROCESSED_REQUEST_STATUS:
            matched.append(row)
    return matched


def enrich(con, trial, req, api, onec, transports):
    last = json.loads(trial["sent"])
    notes = []
    values = {}
    if len(transports) == 1:
        transport = transports[0]
        try:
            carriers, note = transport_carriers(api, transport, last.get(CARRIER))
            if carriers is not None:
                values[CARRIER] = carriers
            if note:
                notes.append(note)
        except Exception as exc:
            notes.append("Перевозчик: " + type(exc).__name__)
        if (transport.get("Комментарий") or "").strip():
            values[LOGISTICS_COMMENT] = transport["Комментарий"]
        total = logistics_total(transport)
        if total is not None:
            values[LOGISTICS] = format(total, ".2f")
        else:
            notes.append("Стоимость логистики: нет однозначной суммы в результатах расчёта")
    elif transports:
        notes.append("Данные логистики: несколько отработанных заявок, требуется сверка")
    if req.get("СтатусЗаявки") == PROCESSED_REQUEST_STATUS:
        if (req.get("Комментарий") or "").strip():
            values[COMMENT] = req["Комментарий"]
        try:
            cost = gross_cost(req.get("ТаблицаТовары") or [])
            if cost:
                values[COST] = cost
        except Exception as exc:
            notes.append("Стоимость: " + type(exc).__name__)
        try:
            refs, unresolved = supplier_refs(onec, api, req)
            if refs:
                values[SUPPLIERS] = refs
            if unresolved:
                notes.append("Поставщики на сверке: " + ", ".join(unresolved))
        except Exception as exc:
            notes.append("Поставщики: " + type(exc).__name__)
    card = api.call("crm.deal.get", {"id": trial["deal"]})["result"]
    if str(card["CATEGORY_ID"]) != "5" or card["STAGE_ID"] not in (CALCULATED, LOGISTICS_CALCULATED):
        return "Карточка вне стадий расчёта стоимости и логистики"
    fields = {}
    for field, value in values.items():
        actual = comparable(field, card.get(field))
        previous = comparable(field, last.get(field))
        if field == CARRIER:
            current_refs = card.get(field) or []
            contacts = [ref for ref in current_refs if ref.startswith("C_")]
            value = [*contacts, *value]
            # Contacts are entered by employees; only compare companies for manual overrides.
            previous = comparable(field, [*contacts, *(r for r in last.get(field, []) if r.startswith("CO_"))])
        if field == SUPPLIERS:
            value = list(dict.fromkeys([*(card.get(field) or []), *value]))
        if actual == comparable(field, value):
            continue
        if field != SUPPLIERS and actual is not None and actual != previous:
            label = {COST: "стоимость закупа", LOGISTICS: "стоимость логистики",
                     COMMENT: "комментарий закупки", LOGISTICS_COMMENT: "комментарий отдела логистики",
                     CARRIER: "перевозчик"}[field]
            notes.append("Вручную заполнено: " + label)
            continue
        fields[field] = value
    if fields:
        # Save intent before the call. A lost reply is reconciled from the card on the next poll.
        with con:
            con.execute("UPDATE trial SET pending=? WHERE id=1", (json.dumps(fields, ensure_ascii=False),))
        write_item(api, "crm.item.update", fields, trial["deal"])
        card = api.call("crm.deal.get", {"id": trial["deal"]})["result"]
        reconcile_fields(con, card, last, fields)
    return " · ".join(notes) or "Проверено"


def reconcile_fields(con, card, last, pending):
    last.update({k: v for k, v in pending.items() if comparable(k, card.get(k)) == comparable(k, v)})
    with con:
        con.execute("UPDATE trial SET sent=?,pending='{}' WHERE id=1", (json.dumps(last, ensure_ascii=False),))


def offer_transition(onec, trial, stage):
    kind = trial["kind"]
    columns = "Статус"
    if stage == LOGISTICS_CALCULATED:
        columns += ",СуммаДокумента" if kind == "kp" else ",Товары"
    root = read_one(onec, DOCUMENTS[kind], trial["parent"], columns)
    status = root.get("Статус")
    if status == "Действует":
        return OFFER_SUBMITTED, "КП направлено/лот подан"
    if stage == OFFER_PREPARED or not (status == "Черновик" or (kind == "kp" and status == "Подготавливается")):
        return None
    if kind == "kp":
        gross = Decimal(str(root.get("СуммаДокумента") or 0))
    else:
        gross = sum(Decimal(str(line.get("СуммаСНДС") or 0)) for line in root.get("Товары") or []
                    if not line.get("Отменено"))
    if gross > 0:
        return OFFER_PREPARED, "Подготовлено КП"
    return None


def tick(con, cfg, api, onec):
    namespace = scope(cfg)
    trial = con.execute("SELECT * FROM trial WHERE id=1").fetchone()
    if not trial:
        choice = candidate(cfg, api, onec)
        if not choice:
            return f"Ожидается связанная заявка в отдел снабжения со значением «{PROCESSED_REQUEST_STATUS}» в поле «Статус заявки»"
        kind, root, ref, deal = choice
        req = read_one(onec, DOCUMENTS["supply"], ref, "Number,СтатусЗаявки,ДокументОснования,"
                       "ДокументОснования_Type,Менеджер_Key")
        card = api.call("crm.deal.get", {"id": deal})["result"]
        if (req.get("СтатусЗаявки") != PROCESSED_REQUEST_STATUS or not same_source(req, kind, root)
                or str(card["CATEGORY_ID"]) != "5" or card["STAGE_ID"] != PREPARED):
            return "Изменились условия перехода"
        with con:
            claimed = con.execute("""INSERT OR IGNORE INTO trial(id,scope,deal,kind,parent,ref,number)
                                     VALUES(1,?,?,?,?,?,?)""", (namespace, deal, kind, root["Ref_Key"], ref,
                                                               req["Number"].strip())).rowcount
        if not claimed:
            return "Карточка уже выбрана"
        write_item(api, "crm.item.update", {"stageId": CALCULATED}, deal)
        trial = con.execute("SELECT * FROM trial WHERE id=1").fetchone()
    if trial["scope"] != namespace:
        raise ValueError("Изменилось подключение")
    card = api.call("crm.deal.get", {"id": trial["deal"]})["result"]
    if not trial["moved"]:
        if card["STAGE_ID"] != CALCULATED or str(card["CATEGORY_ID"]) != "5":
            return "Переход не подтверждён. Требуется сверка"
        with con:
            con.execute("UPDATE trial SET moved=1 WHERE id=1")
    if str(card["CATEGORY_ID"]) == "5" and card["STAGE_ID"] == OFFER_SUBMITTED:
        return "Карточка на стадии «КП направлено/лот подан»"
    stage = card["STAGE_ID"]
    if stage not in (CALCULATED, LOGISTICS_CALCULATED, OFFER_PREPARED) or str(card["CATEGORY_ID"]) != "5":
        return "Карточка вне стадий расчёта и подготовки КП"
    pending = json.loads(trial["pending"])
    if pending:
        reconcile_fields(con, card, json.loads(trial["sent"]), pending)
        trial = con.execute("SELECT * FROM trial WHERE id=1").fetchone()
    message = "Проверено"
    if stage != OFFER_PREPARED:
        req = read_one(onec, DOCUMENTS["supply"], trial["ref"])
        if req.get(PARENT) != trial["parent"] or TYPES.get(req.get(PARENT + "_Type")) != trial["kind"]:
            return "Проверьте связь заявки с документом-основанием"
        transports = processed_transports(onec, trial) if req.get("СтатусЗаявки") == PROCESSED_REQUEST_STATUS else []
        message = enrich(con, trial, req, api, onec, transports)
        if stage == CALCULATED and not transports:
            return message
    if stage == CALCULATED:
        target, label = LOGISTICS_CALCULATED, "Рассчитана логистика"
    else:
        transition = offer_transition(onec, trial, stage)
        if not transition:
            return message
        target, label = transition
    with con:
        con.execute("BEGIN IMMEDIATE")
        current = api.call("crm.deal.get", {"id": trial["deal"]})["result"]
        if str(current["CATEGORY_ID"]) != "5" or current["STAGE_ID"] != card["STAGE_ID"]:
            return message
        write_item(api, "crm.item.update", {"stageId": target}, trial["deal"])
    return f"Переход на стадию «{label}». " + message


def schema(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS trial(id INTEGER PRIMARY KEY CHECK(id=1), scope TEXT NOT NULL,
            deal INTEGER NOT NULL, kind TEXT NOT NULL, parent TEXT NOT NULL, ref TEXT NOT NULL,
            number TEXT NOT NULL, moved INTEGER DEFAULT 0, sent TEXT DEFAULT '{}', pending TEXT DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS poll(id INTEGER PRIMARY KEY CHECK(id=1), checked TEXT, message TEXT);
    """)


def main():
    cfg = load_config()
    path = database_file(cfg).with_name("crm-supply-trial.sqlite")
    api = Bitrix24({**cfg["bitrix24"], "request_attempts": 1})
    with closing(sqlite3.connect(path, timeout=30)) as con:
        con.row_factory = sqlite3.Row
        schema(con)
        try:
            message = tick(con, cfg, api, OneC(cfg["onec"]))
            code = 0
        except Exception as exc:
            message = "Ошибка обмена: " + type(exc).__name__
            code = 1
        with con:
            con.execute("INSERT OR REPLACE INTO poll VALUES(1,?,?)", (now(), message))
        print(message)
    return code


if __name__ == "__main__":
    raise SystemExit(main())

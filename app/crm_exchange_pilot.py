"""Single-document pilot. Default is preview; --apply permits a Bitrix write."""
import argparse
import datetime as dt
import re
from contextlib import closing
from uuid import UUID

from .bitrix24 import Bitrix24
from .common import load_config
from .crm_exchange_links import bind, database_file, open_links, read_links, scope
from .crm_exchange_preview import (
    MANAGER_FIELD, NOTICE, NUMBER, PREPARED, company_name, load_snapshot, offer_fields, plan_matches, proposed_values,
)


class IntakeReview(ValueError):
    """The intake cannot be applied without choosing a business value."""


AMOUNT_ITEM_KEYS = {"OPPORTUNITY": "opportunity", "CURRENCY_ID": "currencyId",
                    "IS_MANUAL_OPPORTUNITY": "isManualOpportunity"}


def amount_update(kind, doc, card):
    return {AMOUNT_ITEM_KEYS.get(key, key): value for key, value in offer_fields(kind, doc, card).items()}


def company_ids(api, doc):
    client = company_name((doc.get("Клиент") or {}).get("Description"))
    if not client:
        return []
    rows = api.list_all("crm.company.list", {"filter": {"%TITLE": max(client, key=len)}, "select": ["ID", "TITLE"]})
    return [int(r["ID"]) for r in rows if company_name(r["TITLE"]) == client]


def manager_id(api, kind, doc):
    name = (doc.get(MANAGER_FIELD[kind]) or {}).get("Description") or ""
    parts = name.casefold().split()
    if len(parts) < 2:
        raise IntakeReview("В 1С не указано полное имя менеджера документа")
    users = api.list_all("user.get", {"filter": {"LAST_NAME": name.split()[0], "ACTIVE": True}})
    matches = set()
    for user in users:
        if user.get("ACTIVE") not in (True, "Y", "1"):
            continue
        full = " ".join(user.get(key) or "" for key in ("LAST_NAME", "NAME", "SECOND_NAME")).casefold().split()
        if (full[:2] if len(parts) == 2 else full) == parts:
            matches.add(int(user["ID"]))
    if len(matches) != 1:
        raise IntakeReview(f"Менеджер 1С «{name}»: совпадений среди активных сотрудников Б24 — {len(matches)}")
    return matches.pop()


def payload(api, kind, doc, group, deal, definitions, visible):
    changes, notes = proposed_values(kind, doc, deal, definitions, visible)
    if notes:
        raise IntakeReview(" ".join(notes))
    item_keys = {"STAGE_ID": "stageId", "BEGINDATE": "begindate", **AMOUNT_ITEM_KEYS}
    fields = {item_keys.get(key, key): value for key, _, value in changes}
    current = deal or {}
    company = doc.get("crm_company_id")
    existing = str(current.get("COMPANY_ID") or "0")
    if company and existing == "0":
        fields["companyId"] = company
    elif company and existing != str(company):
        raise IntakeReview("Компания в сделке отличается от выбранной по документу 1С")
    if deal is not None:
        return fields
    number = doc["Number"].strip()
    if kind == "tender":
        lot = (doc.get("Наименование") or "").strip()
        if not re.fullmatch(r"Т-[0-9]{6}", number, re.I) or not lot:
            raise IntakeReview("Для названия сделки нужны номер тендера Т-хххххх и заполненный лот")
        fields["title"] = f"т{number[-3:]} - {lot}"
    else:
        fields["title"] = number
    fields["assignedById"] = manager_id(api, kind, doc)
    return fields


def write_item(api, method, fields, deal_id=None):
    params = {"entityTypeId": 2, "useOriginalUfNames": "Y", "fields": fields}
    if deal_id:
        params["id"] = deal_id
    item = api.call(method, params)["result"]["item"]
    if not item.get("id") or (deal_id and int(item["id"]) != deal_id):
        raise ValueError("Требуется сверка ответа Б24")
    return int(item["id"])


def apply_one(api, con, namespace, match, group, definitions, visible, *, expected_deal=None, company_id=None,
              create_without_company=False):
    kind, doc, action, candidates, _ = match
    key = (namespace, kind, doc["Ref_Key"])
    if company_id is not None and company_id != doc.get("crm_company_id"):
        raise IntakeReview(doc.get("company_review") or "Выбранная компания не совпадает с реквизитами и филиалом из 1С")
    if sum((expected_deal is not None, company_id is not None, create_without_company)) != 1:
        raise ValueError("Выберите один вариант сопоставления или создания сделки")
    if create_without_company and doc.get("crm_company_id"):
        raise IntakeReview("По документу 1С уже найдена компания")
    with con:
        con.execute("BEGIN IMMEDIATE")
        saved = con.execute("SELECT deal,origin FROM links WHERE scope=? AND kind=? AND ref=?", key).fetchone()
        if expected_deal is None:
            external = namespace.split("/", 1)[-1] + ":" + kind + ":" + doc["Ref_Key"]
            existing = api.list_all("crm.deal.list", {"filter": {"=ORIGINATOR_ID": "TTK_1C", "=ORIGIN_ID": external},
                                                  "select": ["ID", "COMPANY_ID", "ORIGIN_ID", "ORIGINATOR_ID"]})
            if existing:
                if (len(existing) != 1 or (company_id is not None and
                        str(existing[0].get("COMPANY_ID") or "0") not in ("0", str(company_id)))
                        or existing[0].get("ORIGIN_ID") != external or existing[0].get("ORIGINATOR_ID") != "TTK_1C"):
                    raise ValueError("Конфликт внешнего идентификатора")
                expected_deal = int(existing[0]["ID"])
                bind(con, *key, expected_deal, "pilot")
            elif saved or action != "Создать" or candidates:
                raise ValueError("Создание заблокировано: требуется сверка существующей или ожидаемой связи")
            else:
                fields = payload(api, kind, doc, group, None, definitions, visible)
                fields.update(categoryId=5, stageId=PREPARED, originId=external, originatorId="TTK_1C")
                # Commit reservation before the remote call. On timeout a second
                # worker may reconcile its result but cannot send another add.
                con.execute("INSERT INTO links VALUES (?,?,?,NULL,'pending')", key)
                con.commit()
                new_id = write_item(api, "crm.item.add", fields)
                con.execute("BEGIN IMMEDIATE")
                bind(con, *key, new_id, "pilot")
                return new_id, "Создана"
        elif action != "Связать" or [int(d["ID"]) for d in candidates] != [expected_deal]:
            raise ValueError("Выбранная сделка не соответствует сверке")
        current = api.call("crm.deal.get", {"id": expected_deal})["result"]
        if (int(current["ID"]) != expected_deal or str(current["CATEGORY_ID"]) != "5"
                or (current.get(NUMBER) or "").strip().casefold() not in ("", doc["Number"].strip().casefold())):
            raise ValueError("Карточка изменилась, обновите сверку")
        if candidates and not saved:
            old = candidates[0]
            if any(current.get(k) != old.get(k) for k in ("TITLE", "COMPANY_ID", NOTICE)):
                raise ValueError("Изменились данные сопоставления, обновите сверку")
        bind(con, *key, expected_deal, "pilot")
        fields = payload(api, kind, doc, group, current, definitions, visible)
        if fields:
            write_item(api, "crm.item.update", fields, expected_deal)
        return expected_deal, "Обновлена" if fields else "Уже совпадает"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True, type=dt.date.fromisoformat)
    parser.add_argument("--ref", required=True, type=UUID)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--deal", type=int, help="ID существующей сделки")
    target.add_argument("--create-for-company", type=int, help="ID компании Б24 для новой сделки")
    target.add_argument("--create-without-company", action="store_true", help="Создать сделку для ручного выбора компании")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    cfg = load_config()
    snapshot = load_snapshot(cfg, args.date, args.date)
    matches = [m for m in plan_matches(snapshot, read_links(cfg)) if m[1]["Ref_Key"] == str(args.ref)]
    if len(matches) != 1:
        parser.error("Документ не найден однозначно за указанную дату")
    match = matches[0]
    if not args.apply:
        print(match[1]["Number"].strip(), match[2], match[4])
        return
    # The transport's normal network-error retries are appropriate for reads only.
    api = Bitrix24({**cfg["bitrix24"], "request_attempts": 1})
    with closing(open_links(database_file(cfg))) as con:
        deal_id, state = apply_one(api, con, scope(cfg), match, snapshot[1].get(str(args.ref), []),
                                   snapshot[4], snapshot[5][5], expected_deal=args.deal,
                                   company_id=args.create_for_company, create_without_company=args.create_without_company)
    print(f"№{deal_id} · {state}")


if __name__ == "__main__":
    main()

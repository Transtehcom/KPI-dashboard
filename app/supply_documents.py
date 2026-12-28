"""Документооборот снабжения — доля заказов с договором или его файлом."""
import json
import re

from .onec_supply import _when, order_requests, supply_request_context
from .onec_operations import _pages


CONTRACT_NAME = re.compile(r"договор|(?<![а-яёa-z])дог(?![а-яёa-z])", re.I)
ORDER_TYPE = "StandardODATA.Document_ЗаказПоставщику"
ORDER_FILES = "Catalog_ЗаказПоставщикуПрисоединенныеФайлы"
CONTRACT_FIELD_FROM = "2026-12-01"
EMPTY_KEY = "00000000-0000-0000-0000-000000000000"
CONTRACT_TYPE = "StandardODATA.Catalog_ДоговорыКонтрагентов"
FORWARDER_TYPE = "StandardODATA.Document_ПоручениеЭкспедитору"
FORWARDER_FILES = "Catalog_ПоручениеЭкспедиторуПрисоединенныеФайлы"


def contract_files(onec, include_contracts=True, file_entity='Catalog_Файлы', *, include_other=False):
    """Индекс подходящих файлов по типу и ссылке владельца, без загрузки содержимого."""
    attached = _pages(onec, "Catalog_ДоговорыКонтрагентовПрисоединенныеФайлы", {
        "$format": "json", "$filter": "DeletionMark eq false and IsFolder eq false",
        "$select": "Ref_Key,Description,ВладелецФайла_Key,Расширение,DeletionMark,IsFolder"}) if include_contracts else []
    attachments = [(CONTRACT_TYPE, file.get("ВладелецФайла_Key"), file) for file in attached]
    if file_entity == FORWARDER_FILES:
        forwarder_files = _pages(onec, file_entity, {
            "$filter": "DeletionMark eq false",
            "$select": "Ref_Key,Description,ВладелецФайла_Key,Расширение,DeletionMark"})
        attachments.extend((FORWARDER_TYPE, file["ВладелецФайла_Key"], file) for file in forwarder_files)
    else:
        generic = _pages(onec, file_entity, {
            "$filter": "DeletionMark eq false",
            "$select": "Ref_Key,Description,ВладелецФайла,ВладелецФайла_Type,Расширение,DeletionMark"})
        attachments.extend((file.get("ВладелецФайла_Type"), file.get("ВладелецФайла"), file) for file in generic)
    return _file_index(attachments, include_other)


def _file_index(attachments, include_other):
    files = {}
    for owner_type, owner_key, file in attachments:
        if not owner_key or owner_key == EMPTY_KEY or file.get("DeletionMark") or file.get("IsFolder"):
            continue
        name = (file.get("Description") or "").strip()
        if not name:
            continue
        extension = (file.get("Расширение") or "").strip().lstrip(".")
        name = name if not extension or name.lower().endswith("." + extension.lower()) else name + "." + extension
        if include_other or CONTRACT_NAME.search(name):
            files.setdefault((owner_type, owner_key), {})[file["Ref_Key"]] = name
    return files


def fetch(onec, ds, managers, first, last):
    context = supply_request_context(onec, ds, first)
    orders = onec._odata("Document_ЗаказПоставщику", {
        "$format": "json", "$expand": "Контрагент",
        "$filter": f"Posted eq true and DeletionMark eq false and Date ge datetime'{_when(first)}' "
                   f"and Date le datetime'{last.isoformat()}T23:59:59'",
        "$select": "Ref_Key,Number,Date,Договор_Key,ТТК_ЗаказКлиента_Key,ДокументОснование,Контрагент/Description"})
    contracts = {r["Ref_Key"]: r for r in onec._odata("Catalog_ДоговорыКонтрагентов", {
        "$format": "json", "$select": "Ref_Key,Description,DeletionMark"})}
    files = contract_files(onec, include_other=True)
    order_files = {}
    if last.isoformat() >= CONTRACT_FIELD_FROM:
        attached = _pages(onec, ORDER_FILES, {
            "$filter": "DeletionMark eq false and IsFolder eq false",
            "$select": "Ref_Key,Description,ВладелецФайла_Key,Расширение,DeletionMark,IsFolder"}, page_size=500)
        order_files = _file_index(((ORDER_TYPE, f["ВладелецФайла_Key"], f) for f in attached), True)
    rows = {}
    for order in orders:
        requests = order_requests(order, context)
        owners = {(r.get("ОтветственныйСнабжение") or {}).get("Description") for r in requests} - {None, ""}
        owner = next(iter(owners)) if len(owners) == 1 else ""
        contract = order.get("Договор_Key")
        day = order["Date"][:10]
        current = day >= CONTRACT_FIELD_FROM
        card = contracts.get(contract)
        contract_name = (card or {}).get("Description")
        # A reference to a deleted or missing card is not evidence that a contract was selected.
        if current:
            valid = contract and contract != EMPTY_KEY and card and not card.get("DeletionMark") and not card.get("IsFolder")
            contract_name = ((contract_name or "").strip() or "Без названия") if valid else None
        order_owner = (ORDER_TYPE, order["Ref_Key"])
        attached_files = dict(files.get((CONTRACT_TYPE, contract), {}))
        attached_files.update(files.get(order_owner, {}))
        if current:
            attached_files.update(order_files.get(order_owner, {}))
        # Keep the original file-only rule and attachment sources in closed months.
        names = [name for name in attached_files.values() if current or CONTRACT_NAME.search(name)]
        has_contract = (current and bool(contract_name)) or any(CONTRACT_NAME.search(name) for name in names)
        rows[order["Ref_Key"]] = {
            "id": order["Ref_Key"], "emp": managers.get(owner.strip().lower(), "1c:" + owner),
            "doc": order["Number"].strip(), "dt": day,
            "supplier": (order.get("Контрагент") or {}).get("Description"),
            "request_docs": ", ".join(sorted({r.get("Number") or r["Ref_Key"] for r in requests})),
            "contract_name": contract_name, "contract_key": contract,
            "files": json.dumps(names, ensure_ascii=False), "has_contract": int(has_contract)}
    return list(rows.values())


def fetch_forwarder_contracts(onec, managers, first, last, file_entity=None):
    if not file_entity:
        raise ValueError('Источник прикреплённых файлов поручений экспедитору не настроен: требуется проверка публикации OData')
    orders = _pages(onec, 'Document_ПоручениеЭкспедитору', {
        '$format': 'json', '$expand': 'ТТК_ОтветственныйЛогист,ТТК_ТранспортнаяКомпания',
        '$filter': f"DeletionMark eq false and Date ge datetime'{_when(first)}' "
                   f"and Date le datetime'{last.isoformat()}T23:59:59'",
        '$select': 'Ref_Key,Number,Date,DeletionMark,ТТК_ОтветственныйЛогист/Description,'
                   'ТТК_ТранспортнаяКомпания/Description'})
    files = contract_files(onec, include_contracts=False, file_entity=file_entity)
    rows = []
    for order in orders:
        if order.get('DeletionMark'):
            continue
        owner = (order.get('ТТК_ОтветственныйЛогист') or {}).get('Description') or ''
        matched = list(files.get((FORWARDER_TYPE, order['Ref_Key']), {}).values())
        rows.append({'id': order['Ref_Key'], 'emp': managers.get(owner.strip().lower(), '1c:' + owner),
                     'dt': order['Date'][:10], 'doc': (order.get('Number') or '').strip(),
                     'carrier': (order.get('ТТК_ТранспортнаяКомпания') or {}).get('Description'),
                     'files': json.dumps(matched, ensure_ascii=False), 'has_contract': int(bool(matched))})
    return rows


def report(con, emp, first, last, asof, table='supply_contracts'):
    if table not in ('supply_contracts', 'forwarder_contracts'):
        raise ValueError('Неизвестный источник документооборота')
    marker = con.execute('SELECT * FROM dataset_state WHERE dataset=?', (table,)).fetchone()
    required_end = min(last, asof).isoformat()
    known = bool(marker and marker["date_from"] <= first.isoformat() <= required_end <= marker["date_to"])
    rows = [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE emp=? AND dt BETWEEN ? AND ? ORDER BY dt,doc,id",
                                       (emp, first.isoformat(), last.isoformat()))]
    matched = sum(r["has_contract"] for r in rows)
    if table == 'supply_contracts':
        for row in rows:
            names = json.loads(row["files"] or "[]")
            reference = row["dt"] >= CONTRACT_FIELD_FROM and row["contract_name"]
            attachment = any(CONTRACT_NAME.search(name) for name in names)
            row["file_names"] = ", ".join(names) or "—"
            row["contract_basis"] = ("Поле и файл" if reference and attachment else "Поле «Договор»" if reference
                                     else "Файл договора" if attachment else "—")
    return {"known": known, "total": len(rows), "matched": matched,
            "percent": matched / len(rows) * 100 if known and rows else None, "rows": rows}

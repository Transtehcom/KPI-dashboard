"""Read-only 1C → Bitrix deal preview. Run python -m app.crm_exchange_preview --help."""
import argparse
import collections
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
import html
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .bitrix24 import Bitrix24
from .common import load_config
from .crm_exchange_company import COMMENTS, identify_companies
from .crm_exchange_links import read_links
from .onec import OneC
from .onec_operations import DOCUMENTS, TYPES, _catalog, _pages
from .onec_report import _period


NUMBER = "UF_CRM_1770975229"
NOTICE = "UF_CRM_TP_11"
STATUS = "UF_CRM_1791188930853"
LOGISTICS = "UF_CRM_1791189298"
LOGISTICS_COMMENT = "UF_CRM_1791190267"
CARRIER = "UF_CRM_TTK_CARRIERS"
SALE = "UF_CRM_1792067012"
UNIT_COST = "UF_CRM_1792066997"
ORDER = "UF_CRM_1792392492045"
PREPARED = "C5:PREPARATION"
LABEL = {"kp": "КП", "tender": "Тендер", "supply": "Заявка ОС",
         "transport": "Расчёт ТР", "order": "Заказ клиента"}
MANAGER_FIELD = {"tender": "ВедущийМенеджер", "kp": "Менеджер"}
OFFER_COLUMNS = {"kp": "СуммаДокумента,ЦенаВключаетНДС,Товары", "tender": "Товары"}


def offer_gross(kind, doc):
    if kind == "kp":
        return Decimal(str(doc.get("СуммаДокумента") or 0))
    return sum((Decimal(str(line.get("СуммаСНДС") or 0)) for line in doc.get("Товары") or []
                if not line.get("Отменено")), Decimal(0))


def offer_amount_fields(gross, card):
    if gross <= 0:
        return {}
    if (Decimal(str(card.get("OPPORTUNITY") or 0)) == gross and card.get("CURRENCY_ID") == "RUB"
            and card.get("IS_MANUAL_OPPORTUNITY") == "Y"):
        return {}
    return {"OPPORTUNITY": format(gross, ".2f"), "CURRENCY_ID": "RUB", "IS_MANUAL_OPPORTUNITY": "Y"}


def load_offer_vat_rates(onec, kind, docs):
    inclusive = [doc for doc in docs if kind == "kp" and doc.get("ЦенаВключаетНДС")]
    if inclusive:
        rates = {row["Ref_Key"]: Decimal(str(row["Ставка"])) for row in _pages(
            onec, "Catalog_СтавкиНДС", {"$select": "Ref_Key,Ставка"}) if row.get("Ставка") is not None}
        for doc in inclusive:
            doc["_vat_rates"] = rates


def offer_fields(kind, doc, card):
    fields = offer_amount_fields(offer_gross(kind, doc), card)
    lines = [line for line in doc.get("Товары") or [] if not line.get("Отменено")]
    for key, column in ((SALE, "Цена"), (UNIT_COST, "ЦенаЗакупа")):
        prices = set()
        for line in lines:
            price = Decimal(str(line.get(column) or 0))
            if price <= 0:
                break
            if key == SALE and kind == "kp" and doc.get("ЦенаВключаетНДС"):
                rate = doc.get("_vat_rates", {}).get(line.get("СтавкаНДС"))
                if rate is None:
                    break
                price = price / (1 + rate / 100)
            prices.add(price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        else:
            if len(prices) == 1:
                price = prices.pop()
                if price > 0 and Decimal(str(card.get(key) or 0)) != price:
                    fields[key] = format(price, ".2f")
    return fields


def company_name(value):
    return tuple(w for w in re.findall(r"[а-яёa-z0-9]+", (value or "").casefold())
                 if w not in ("ооо", "ао", "пао", "оао", "зао"))


def in_title(token, title):
    return bool(token and re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", title, re.I))


def match_document(doc, deals, companies):
    number = doc["Number"].strip()
    notice = (doc.get("НомерИзвещения") or "").strip()
    year = doc["Date"][:4]
    client_id = doc.get("crm_company_id")
    tender = "НомерИзвещения" in doc
    short = re.fullmatch(r"Т-0*(\d+)", number, re.I) if tender else None
    candidates = []
    evidence = []
    verified = False
    for deal in deals:
        title = deal["TITLE"]
        stored = (deal.get(NUMBER) or "").strip()
        exact = bool(notice and notice.casefold() == (deal.get(NOTICE) or "").strip().casefold())
        numbered = stored.casefold() == number.casefold() or in_title(number, title)
        secondary = in_title(notice, title) or bool(short and (
            in_title("Т" + short[1], title) or in_title("т" + number[-3:], title)))
        if not (exact or numbered or secondary):
            continue
        client_ok = bool(client_id and str(client_id) == str(deal.get("COMPANY_ID")))
        year_ok = deal["DATE_CREATE"][:4] == year
        reason = []
        if exact:
            reason.append("совпал номер извещения в поле")
        if numbered:
            reason.append("совпал полный номер документа")
        if secondary:
            reason.append("совпадение в заголовке")
        if not tender:
            reason.append("год совпал" if year_ok else "год отличается")
            reason.append("клиент совпал" if client_ok else "клиент требует сверки")
        conflict = bool(stored and stored.casefold() != number.casefold())
        if conflict:
            reason.append("в поле уже другой документ")
        category = str(deal["CATEGORY_ID"])
        if category != "5":
            reason.append("другая воронка")
        verified = (exact if tender else numbered and year_ok and client_ok) and not conflict and category == "5"
        candidates.append(deal)
        evidence.append("№" + str(deal["ID"]) + " — " + ", ".join(reason))
    if not candidates:
        # Several existing cards only carry the project title. The date window
        # yields manual candidates, never an automatic assignment.
        for deal in deals:
            if (not client_id or str(deal["CATEGORY_ID"]) != "5" or deal.get(NUMBER)
                    or deal.get(NOTICE) or re.search(r"00ЦБ-\d+|(?<!\w)Т-?\d{3,}", deal["TITLE"], re.I)):
                continue
            if str(deal.get("COMPANY_ID")) != str(client_id):
                continue
            gap = dt.date.fromisoformat(deal["DATE_CREATE"][:10]) - dt.date.fromisoformat(doc["Date"][:10])
            if abs(gap.days) <= 7:
                candidates.append(deal)
        if candidates:
            return "Проверить", candidates, "Компания совпала; карточка в пределах недели без номера. Связь не подтверждена"
        return "Создать", [], "Совпадений по идентификаторам среди доступных сделок нет"
    action = "Связать" if len(candidates) == 1 and verified else "Проверить"
    return action, candidates, "; ".join(evidence)


def linked_documents(onec, roots):
    """Look up typed parent references across periods, including transport via supply."""
    parents = {(kind, row["Ref_Key"]): {row["Ref_Key"]} for kind, row in roots}
    grouped = collections.defaultdict(list)
    for kind, bases, fields in (
        ("order", ["ДокументОснование"], ["СуммаДокумента", "ТТК_КонечнаяДатаПоставки", "Договор_Key"]),
        ("supply", ["ДокументОснования"], ["СтатусЗаявки"]),
        ("transport", ["ДокументОснование", "ДокументОснование2"], ["Статус"]),
    ):
        select = ["Ref_Key", "Number", "Date", *fields, *bases, *(b + "_Type" for b in bases)]
        rows = _pages(onec, DOCUMENTS[kind], {"$select": ",".join(select), "$filter": "DeletionMark eq false"})
        for row in rows:
            refs = set()
            for base in bases:
                refs.update(parents.get((TYPES.get(row[base + "_Type"]), row[base]), ()))
            if refs:
                parents[kind, row["Ref_Key"]] = refs
                for ref in refs:
                    grouped[ref].append((kind, row))
        table = {"supply": "ТаблицаТовары", "transport": "РезультатыРасчета"}.get(kind)
        if table:
            by_id = {row["Ref_Key"]: row for row in rows if (kind, row["Ref_Key"]) in parents}
            ids = list(by_id)
            for i in range(0, len(ids), 16):
                clause = " or ".join(f"Ref_Key eq guid'{key}'" for key in ids[i:i + 16])
                for row in _pages(onec, DOCUMENTS[kind], {"$select": "Ref_Key," + table, "$filter": clause}):
                    by_id[row["Ref_Key"]][table] = row[table]
    items = [line for group in grouped.values() for kind, row in group if kind == "supply"
             for line in row.get("ТаблицаТовары", [])]
    errors = {}
    catalog = _catalog(onec, "Catalog_Номенклатура", {i.get("Номенклатура_Key") for i in items}, errors)
    if errors:
        raise RuntimeError("Не удалось прочитать наименования номенклатуры из 1С")
    for item in items:
        key = item.get("Номенклатура_Key")
        item["item_label"] = catalog.get(key, key)
    return grouped


def load_snapshot(cfg, start, end, *, include_related=True):
    onec = OneC(cfg["onec"])
    b24 = Bitrix24(cfg["bitrix24"])
    roots = []
    for kind in ("kp", "tender"):
        select = "Ref_Key,Number,Date,Статус,Клиент/Description,Валюта/Code," + OFFER_COLUMNS[kind]
        manager = MANAGER_FIELD[kind]
        select += f",{manager}/Description,Контрагент/ИНН,Контрагент/КПП,{COMMENTS[kind]}"
        if kind == "tender":
            select += ",НомерИзвещения,Наименование,СуммаДокумента"
        rows = _pages(onec, DOCUMENTS[kind], {"$select": select, "$expand": f"Клиент,Валюта,{manager},Контрагент",
                       "$filter": "DeletionMark eq false and " + _period(start, end)})
        load_offer_vat_rates(onec, kind, rows)
        roots.extend((kind, row) for row in rows)
    definitions = b24.call("crm.deal.fields")["result"]
    layouts = {}
    for category in (5, 6, 0):
        layout = b24.call("crm.deal.details.configuration.get", {"scope": "C", "extras": {"dealCategoryId": category}})["result"]
        layouts[category] = {field["name"] for section in layout for field in section.get("elements", [])}
    fields = ["ID", "TITLE", "ASSIGNED_BY_ID", "CATEGORY_ID", "STAGE_ID", "COMPANY_ID", "DATE_CREATE",
              "OPPORTUNITY", "CURRENCY_ID", "IS_MANUAL_OPPORTUNITY", NUMBER, NOTICE, STATUS, LOGISTICS, SALE, UNIT_COST, ORDER]
    deals = b24.list_all("crm.deal.list", {"select": fields, "order": {"ID": "ASC"}})
    companies = {}
    identify_companies(b24, roots, companies)
    host = urlsplit(cfg["bitrix24"]["webhook"]).hostname
    related = linked_documents(onec, roots) if include_related else {}
    return roots, related, deals, companies, definitions, layouts, host


def logistics_total(row):
    lines = row.get("РезультатыРасчета") or []
    chosen = [line for line in lines if line.get("Флаг")] or (lines if len(lines) == 1 else [])
    if chosen and all(line.get("СтоимостьСНДС") is not None for line in chosen):
        return sum(Decimal(str(line["СтоимостьСНДС"])) for line in chosen)
    return None


def proposed_values(kind, doc, deal, definitions, visible):
    if deal and deal["STAGE_ID"] not in ("C5:NEW", PREPARED):
        return [], ["Сделка уже на другой стадии"]
    number = (doc.get("Number") or "").strip()
    if not number:
        return [], ["В документе 1С отсутствует номер"]
    number_field = definitions.get(NUMBER, {})
    if number_field.get("type") != "string" or number_field.get("isMultiple") or number_field.get("isReadOnly"):
        return [], ["Проверьте доступность текстового поля «Тендер/№ КП» для записи"]
    saved_number = ((deal or {}).get(NUMBER) or "").strip()
    if saved_number and saved_number.casefold() != number.casefold():
        return [], ["В поле «Тендер/№ КП» указан другой номер — требуется сверка"]
    field = definitions.get(STATUS, {})
    if STATUS not in visible or field.get("type") != "enumeration" or field.get("isMultiple"):
        return [], ["Проверьте доступность поля «Статус 1С» и тип одиночного списка"]
    ids = [str(item["ID"]) for item in field.get("items", []) if item.get("VALUE") == "Черновик" and item.get("ID")]
    if len(ids) != 1:
        return [], ["В списке «Статус 1С» нужен один вариант «Черновик»"]
    current = str((deal or {}).get(STATUS) or "")
    if current and current != ids[0] and deal["STAGE_ID"] == PREPARED:
        return [], ["На стадии «Заявка обработана» уже выбран другой «Статус 1С» — требуется сверка"]
    changes = [] if current == ids[0] else [(STATUS, current or None, ids[0])]
    if not saved_number:
        changes.append((NUMBER, None, number))
    card = deal or {}
    for key, value in offer_fields(kind, doc, card).items():
        changes.append((key, card.get(key), value))
    if deal is None:
        try:
            start_date = dt.datetime.fromisoformat(doc.get("Date") or "").date()
        except (TypeError, ValueError):
            start_date = None
        if not start_date or start_date == dt.date.min:
            return [], ["Проверьте дату документа в 1С для заполнения поля «Дата начала»"]
        changes.append(("BEGINDATE", None, start_date.isoformat()))
        if kind == "tender":
            notice = (doc.get("НомерИзвещения") or "").strip()
            if notice:
                field = definitions.get(NOTICE, {})
                if field.get("type") != "string" or field.get("isMultiple") or field.get("isReadOnly"):
                    return [], ["Проверьте доступность текстового поля «Номер тендера» для записи"]
                changes.append((NOTICE, None, notice))
    if not deal or deal["STAGE_ID"] == "C5:NEW":
        changes.append(("STAGE_ID", (deal or {}).get("STAGE_ID"), PREPARED))
    return changes, []


def proposed_fields(kind, doc, deal, definitions, visible):
    raw, notes = proposed_values(kind, doc, deal, definitions, visible)
    changes = []
    for key, old, new in raw:
        label = definitions[key].get("formLabel") or definitions[key]["title"]
        labels = {str(v["ID"]): v["VALUE"] for v in definitions[key].get("items", [])}
        if key == "STAGE_ID":
            labels = {"C5:NEW": "Обработка заявки", PREPARED: "Заявка обработана"}
        changes.append((label, labels.get(str(old), old), labels.get(str(new), new)))
    return changes, notes


# The sales funnel attachment on the Holst board distinguishes manual fields from
# integration fields. A plausible label is insufficient to approve a conversion.
FIELD_MAP = [
    ("Сумма и валюта", "Сумма с НДС в КП или тендере", "OPPORTUNITY / CURRENCY_ID",
     "Положительная сумма документа передаётся в рублях при появлении и обновляется при изменении в 1С."),
    ("Дата начала", "Дата КП или дата создания тендера", "BEGINDATE",
     "При создании сделки передаётся календарная дата из 1С. При переходе сделки Тендерплана сохраняется её дата начала."),
    ("Первое сохранение КП или тендера", "Ref_Key", "",
     "Ref_Key связывает документ со сделкой. На стадии «Заявка обработана» статус передаётся по ID варианта списка."),
    ("Тендер/№ КП", "Number", NUMBER,
     "Полный номер документа 1С при первом сохранении, включая черновик. Расхождение с уже заполненным номером — на сверку."),
    ("Номер тендера", "Тендер → Номер извещения", NOTICE,
     "Заполняется при создании новой сделки по тендеру, если в 1С указан номер извещения."),
    ("Статус 1С", "Начальное значение при создании или переходе", STATUS,
     "При входе на стадию «Заявка обработана» выбирается вариант списка «Черновик»."),
    ("Номенклатура и количество", "Заявка ОС → ТаблицаТовары → Номенклатура_Key, Количество", "",
     "Товарные строки. Требуется сопоставление товаров и единиц 1С с каталогом CRM."),
    ("Цена и срок по позиции", "ТаблицаТовары → ЦенаТекущегоПоставщика, СрокТекущегоПоставщика", "",
     "В 1С цена без НДС и срок в днях. Поле CRM «Срок поставки» имеет тип дата. Правило преобразования не подтверждено."),
    ("Комментарий отдела Закупки", "Заявка в отдел снабжения → Комментарий", "UF_CRM_1791190249",
     "Текст из отработанной заявки переносится целиком с сохранением абзацев."),
    ("Общая стоимость закупа (с НДС)", "ТаблицаТовары → СуммаТекущегоПоставщика", "UF_CRM_1791189254",
     "Для отработанной заявки итог без НДС умножается на 1,22 и округляется до копеек."),
    ("Перевозчик", "Заявка на расчёт ТР → отмеченные строки → Транспортная компания", CARRIER,
     "Уникальные компании из отмеченных строк. Множественное поле CRM также поддерживает контакты."),
    ("Комментарий отдела логистики", "Заявка на расчёт ТР → Комментарий", LOGISTICS_COMMENT,
     "Текст из отработанной заявки переносится с сохранением переносов строк."),
    ("Стоимость логистики (с НДС)", "Заявка на расчёт ТР → РезультатыРасчета → СтоимостьСНДС", LOGISTICS,
     "Отработанная заявка. Отмеченные строки суммируются, единственная строка однозначна. Несколько вариантов без отметки — на сверку."),
    ("Цена продажи", "КП или тендер → Товары → Цена (без НДС)", SALE, "Цена за единицу товара."),
    ("Себестоимость", "КП или тендер → Товары → Цена закупа", UNIT_COST, "Закупочная цена за единицу товара."),
    ("Согласовано клиентом", "Событие согласования клиента; для тендера дополнительно результат площадки", STATUS,
     "Поле CRM поддерживает значение. Источник факта согласования и результат площадки требуют проверки."),
    ("Реквизиты договора", "ЗаказКлиента.Договор_Key", "",
     "Ссылка на договор есть в 1С. Поля для отдельных реквизитов и версия договора требуют сверки."),
    ("Спецификация, подписанный комплект", "Присоединённые файлы договора и спецификации", "UF_CRM_1791190784",
     "Поле итоговой редакции принимает файл. Признаки наличия сканов не заменяют файл. Нужна подтверждённая связь с подписанной версией."),
    ("Сумма и графики", "Сумма и этапы платежей по договору; ЗаказКлиента.ЭтапыГрафикаОплаты", "UF_CRM_1791189751",
     "Сумма договора может охватывать несколько заказов. Поле «График платежей» UF_CRM_1791190703 — список; требуется соответствие вариантов графику."),
    ("Номер заказа клиента", "ЗаказКлиента.Number по ссылке ДокументОснование", ORDER,
     "Один связанный заказ. Несколько заказов на одно поле — на сверку."),
    ("Сумма заказа", "ЗаказКлиента.СуммаДокумента и Валюта_Key", "UF_CRM_1791960375",
     "Кандидат в реализации — «Бюджет заказа». Нужно подтвердить назначение. Сумма договора и сумма заказа могут отличаться."),
    ("Конечная дата доставки", "ЗаказКлиента.ТТК_КонечнаяДатаПоставки", "",
     "Обещанная дата заказа и фактическая дата доставки имеют разный смысл. Целевое поле CRM требует подтверждения."),
]

EXECUTION_MAP = [
    ("Оплата и производство", "Заказ поставщику → связанные списания; статус производства", "UF_CRM_1791960600",
     "Переход требует и оплаты, и статуса «В производстве». Назначение платежа и доля оплаты сверяются по заказу."),
    ("Готовность по партиям", "ЗаказПоставщику.ТТК_ДатаГотовностиСкорректированная / ТТК_ДатаГотовностиПлановая",
     "UF_CRM_1791960622", "Для плановой даты также UF_CRM_1791960512. Разные партии сохраняются отдельно."),
    ("Отгрузка", "ПоручениеЭкспедитору.ТТК_ДФО", "UF_CRM_1791960827",
     "Фактическая отгрузка конкретной перевозки. Частичная отгрузка не закрывает заказ."),
    ("Доставка", "ПоручениеЭкспедитору.ТТК_ДФП", "UF_CRM_1791962428",
     "Факт доставки по перевозке. Подтверждение приёмки — отдельное событие."),
    ("Поступления и частичная оплата", "ПоступлениеБезналичныхДенежныхСредств.ДатаПроведенияБанком; распределение по заказам",
     "UF_CRM_1791961303", "Каждое поступление сверяется с заказом. Для нескольких платежей нельзя вместить всю историю в одно поле даты."),
    ("Дебиторская задолженность", "Остаток по заказу и фактические поступления", "UF_CRM_1791961372",
     "Поле содержит даты поступлений. Сам остаток в это поле не передаётся. Автопереход в ДЗ в схеме ещё в работе."),
    ("Отдельная перевозка", "ПоручениеЭкспедитору.Ref_Key, ТТК_ЗаказКлиента_Key, ТТК_ТранспортнаяКомпания_Key",
     "UF_CRM_1793251924", "Одно поручение — одна карточка в логистике. Для перевозчика нужен ID компании Б24; название из 1С служит для сверки."),
]


def display(value):
    return "—" if value is None or value == "" else str(value)


def table(headers, rows):
    def cells(row, tag):
        return "<tr>" + "".join(f"<{tag}>{html.escape(display(v))}</{tag}>" for v in row) + "</tr>"
    return ("<table><thead>" + cells(headers, "th") + "</thead><tbody>" +
            "".join(cells(row, "td") for row in rows) + "</tbody></table>")


def related_details(group):
    lines = []
    for kind, row in group:
        details = ""
        if kind == "supply":
            items = row.get("ТаблицаТовары") or []
            amounts = [i.get("СуммаТекущегоПоставщика") for i in items]
            if amounts and None not in amounts:
                details = f"{len(items)} поз., сумма текущих поставщиков без НДС {sum(amounts):,.2f}"
        if kind == "transport":
            details = "По выбранному расчёту с НДС: " + display(logistics_total(row))
        if kind == "order":
            deadline = row.get("ТТК_КонечнаяДатаПоставки") or ""
            date_text = deadline[:10] if deadline and not deadline.startswith("0001") else "—"
            details = f"Сумма {row['СуммаДокумента']}, конечная дата {date_text}"
        lines.append((LABEL[kind], row["Number"].strip(), row["Date"][:10], details))
    return lines


def plan_matches(snapshot, links):
    roots, related, deals, companies, definitions, layouts, host = snapshot
    by_id = {int(d["ID"]): d for d in deals}
    owners = {deal: key for key, (deal, _) in links.items() if deal}
    matches = []
    for kind, doc in roots:
        key = (kind, doc["Ref_Key"])
        if key in links:
            deal_id, origin = links[key]
            deal = by_id.get(deal_id)
            if deal is None:
                result = ("Проверить", [], "Ожидается проверка создания или связанная карточка недоступна")
            elif (str(deal["CATEGORY_ID"]) != "5" or (deal.get(NUMBER) or "").strip().casefold()
                  not in ("", doc["Number"].strip().casefold())):
                result = ("Проверить", [deal], "Изменилась воронка или номер документа в связанной карточке")
            else:
                reason = "Связь подтверждена вручную" if origin == "manual" else "Сохранённая связь с документом 1С"
                result = ("Связать", [deal], reason)
        else:
            action, candidates, reason = match_document(doc, deals, companies)
            if any(int(d["ID"]) in owners for d in candidates):
                action, reason = "Проверить", reason + ". Карточка уже привязана к другому документу"
            result = action, candidates, reason
        matches.append((kind, doc, *result))
    referenced = collections.Counter(str(d["ID"]) for _, _, _, ds, _ in matches for d in ds)
    notices = collections.Counter(str(doc.get("НомерИзвещения") or "").strip().casefold()
                                  for kind, doc in roots if kind == "tender")
    for kind, doc, action, candidates, reason in sorted(matches, key=lambda m: (m[1]["Date"], m[1]["Number"])):
        notice = (doc.get("НомерИзвещения") or "").strip().casefold()
        if (kind, doc["Ref_Key"]) not in links and (any(referenced[str(d["ID"])] > 1 for d in candidates) or (notice and notices[notice] > 1)):
            action = "Проверить"
            reason += ". Пересечение между документами выборки"
        if action == "Создать" and kind == "tender" and not notice:
            action = "Проверить"
            reason += ". Номер извещения пуст"
        if doc.get("company_review"):
            if action == "Создать":
                reason += ". Компания будет заполнена вручную. " + doc["company_review"]
            elif action == "Связать" and (kind, doc["Ref_Key"]) in links:
                reason += ". Компания остаётся на усмотрение сотрудника. " + doc["company_review"]
            else:
                action, reason = "Проверить", doc["company_review"] + ". " + reason
        elif action == "Связать" and candidates:
            existing = str(candidates[0].get("COMPANY_ID") or "0")
            if existing not in ("0", str(doc.get("crm_company_id"))):
                action, reason = "Проверить", "Компания в сделке отличается от выбранной по документу 1С"
        yield kind, doc, action, candidates, reason


def report(snapshot, start, end, links=None):
    roots, related, deals, companies, definitions, layouts, host = snapshot
    visible = layouts[5]
    matches = list(plan_matches(snapshot, links or {}))
    totals = collections.Counter()
    detail = []
    for kind, doc, action, candidates, reason in matches:
        totals[action] += 1
        label = LABEL[kind] + " " + doc["Number"].strip()
        deal_ids = ", ".join("№" + str(d["ID"]) for d in candidates)
        summary = f"{doc['Date'][:10]} · {label} · {action} {deal_ids}"
        detail.append('<details class="document" data-action="' + html.escape(action) + '"><summary>' + html.escape(summary) + "</summary><p>" +
                      html.escape(reason) + "</p>")
        client = (doc.get("Клиент") or {}).get("Description")
        if doc.get("crm_company_id"):
            company = str(doc["crm_company_id"])
            detail.append("<p>Компания Б24: " + html.escape(companies.get(company) or company) + " · №" + company + "</p>")
        detail.append(table(["Клиент 1С", "Статус", "Извещение", "ID 1С"],
                            [(client, doc["Статус"], doc.get("НомерИзвещения"), doc["Ref_Key"])]))
        if candidates:
            detail.append(table(["Сделка", "Название", "Стадия"], [(d["ID"], d["TITLE"], d["STAGE_ID"]) for d in candidates]))
            for d in candidates:
                deal_id = int(d["ID"])
                detail.append(f'<a href="https://{html.escape(host)}/crm/deal/details/{deal_id}/">Открыть сделку №{deal_id}</a> ')
        group = related.get(doc["Ref_Key"], [])
        if group:
            detail.append(table(["Связанный документ", "Номер", "Дата", "Значение из 1С"], related_details(group)))
            items = [(row["Number"].strip(), item.get("item_label"), item.get("Количество"),
                      item.get("ЦенаТекущегоПоставщика"), item.get("СуммаТекущегоПоставщика"),
                      item.get("СрокТекущегоПоставщика"))
                     for child, row in group if child == "supply" for item in row.get("ТаблицаТовары", [])]
            if items:
                detail.append("<details><summary>Позиции снабжения по текущим поставщикам</summary>" +
                              table(["Заявка ОС", "Номенклатура", "Количество", "Цена без НДС",
                                     "Сумма без НДС", "Срок, дней"], items) + "</details>")
        if action != "Проверить":
            changes, notes = proposed_fields(kind, doc, candidates[0] if candidates else None, definitions, visible)
            detail.append(table(["Поле", "Сейчас в Б24", "После обмена"], changes) if changes else "<p>Расхождений по проверенным полям нет.</p>")
            for note in notes:
                detail.append("<p>" + html.escape(note) + "</p>")
        detail.append("</details>")
    mapping = []
    for title, source, key, note in FIELD_MAP + EXECUTION_MAP:
        definition = definitions.get(key, {})
        target = ((definition.get("formLabel") or definition.get("title") or "Поле отсутствует") +
                  f" ({key})") if key else ""
        placement = ", ".join(name for category, name in ((5, "Преддоговорная"), (6, "Реализация"), (0, "Логистика"))
                              if key in layouts[category])
        mapping.append((title, source, target, placement, note))
    summary = " · ".join(f"{k}: {totals[k]}" for k in ("Связать", "Создать", "Проверить"))
    page = """<!doctype html><html lang="ru"><meta charset="utf-8"><title>Предпросмотр обмена 1С и Б24</title>
<style>body{max-width:1350px;margin:2rem auto;padding:0 1rem;font:16px/1.5 system-ui;color:#19243a}
summary{cursor:pointer;padding:.65rem 0;font-weight:600}details{border-bottom:1px solid #ccc}
table{border-collapse:collapse;width:100%;margin:.7rem 0}td,th{border:1px solid #cbd6dd;padding:.4rem;text-align:left}
th{background:#e6f2f4}td{overflow-wrap:anywhere}</style><h1>Предпросмотр обмена 1С и Б24</h1>"""
    page += f"<p>Документы от {start:%d.%m.%Y} по {end:%d.%m.%Y}. Текущее состояние связанных документов и CRM на момент сверки. Всего: {len(matches)}.</p>"
    page += "<p>«Создать» — предложение по документам без найденной карточки. Для исторических документов это не команда на массовый импорт.</p>"
    page += "<p>" + summary + ' · <a href="#mapping">Карта полей</a></p><h2>КП и тендеры</h2>'
    page += """<label>Показать <select id="action"><option value="">Все документы</option><option>Связать</option>
<option>Создать</option><option>Проверить</option></select></label>
<script>document.querySelector('#action').addEventListener('change', event => {
  for (const doc of document.querySelectorAll('.document')) {
    doc.hidden = Boolean(event.target.value && doc.dataset.action !== event.target.value);
  }
});</script>""" + "".join(detail)
    page += '<h2 id="mapping">Карта полей по материалам Holst</h2>' + table(
        ["Отметка схемы", "Источник в 1С", "Поле Б24", "Общие формы", "Правило и ограничения"], mapping)
    return page + "</html>", summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--end", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.end < args.start or args.output.suffix.lower() != ".html":
        parser.error("Укажите корректный период и выходной файл .html")
    cfg = load_config()
    page, summary = report(load_snapshot(cfg, args.start, args.end), args.start, args.end, read_links(cfg))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=args.output.parent, delete=False) as temp:
        name = temp.name
        try:
            temp.write(page)
            temp.close()
            os.replace(name, args.output)
        finally:
            Path(name).unlink(missing_ok=True)
    print(summary)


if __name__ == "__main__":
    main()

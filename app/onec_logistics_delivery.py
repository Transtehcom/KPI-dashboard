"""Customer delivery dates, MP delivery costs and explicit logistics links, read-only."""
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from .onec_logistics import EMPTY, _date, _when

TYPES = {
    "StandardODATA.Document_ЗаказКлиента": "order",
    "StandardODATA.Document_КоммерческоеПредложениеКлиенту": "kp",
    "StandardODATA.Document_ТТК_Тендер": "tender",
    "StandardODATA.Document_ТТК_ЗаявкаВОтделСнабжения": "supply",
}


def delivery_costs(onec, suppliers, customer_keys):
    """Reconstruct the MP gross delivery amount from supplier-order settlement objects.

    The first goods line identifies transport orders; their whole settlement amount
    includes associated charges such as insurance. Reconstructed against customer
    amounts 000151, 000152, 000144 and 000133. Contract settlement objects
    are excluded by the 1C form, even when the supplier order has a delivery amount.
    """
    costs = {key: {"amount": Decimal(0), "sources": [], "issue": None} for key in customer_keys}
    related = [row for row in suppliers if not row.get("DeletionMark")
               and row.get("ТТК_ЗаказКлиента_Key") in costs and row.get("Товары")]
    if not related:
        return costs
    try:
        items = onec._odata("Catalog_Номенклатура", {"$format": "json",
            "$filter": "Description eq 'Транспортные расходы'", "$select": "Ref_Key"})
        transport_items = {row["Ref_Key"] for row in items}
        if not transport_items:
            raise ValueError("Не найдена номенклатура транспортных расходов")
        transport = []
        for row in related:
            try:
                numbers = [int(line["LineNumber"]) for line in row["Товары"]]
                if min(numbers) < 1 or len(set(numbers)) != len(numbers):
                    raise ValueError("Неоднозначный порядок строк")
            except (KeyError, TypeError, ValueError):
                costs[row["ТТК_ЗаказКлиента_Key"]]["issue"] = "Не определён порядок номенклатурных строк заказа " + (row.get("Number") or "")
                continue
            first = row["Товары"][numbers.index(min(numbers))]
            if first.get("Номенклатура_Key") in transport_items:
                transport.append(row)
        if not transport:
            return costs
        objects = onec._odata("Catalog_ОбъектыРасчетов", {"$format": "json",
            "$select": "Ref_Key,Объект,Объект_Type,Сумма,DeletionMark"})
    except (OSError, ValueError):
        for row in related:
            costs[row["ТТК_ЗаказКлиента_Key"]]["issue"] = "Не удалось прочитать номенклатуру доставки или объекты расчётов 1С"
        return costs
    objects = {row["Ref_Key"]: row for row in objects if not row.get("DeletionMark")}
    for row in transport:
        cost = costs[row["ТТК_ЗаказКлиента_Key"]]
        obj = objects.get(row.get("ОбъектРасчетов_Key"), {})
        source = {"doc": (row.get("Number") or "").strip(), "included": False, "amount": None, "reason": ""}
        kind = obj.get("Объект_Type")
        if kind == "StandardODATA.Catalog_ДоговорыКонтрагентов":
            source["reason"] = "Расчёты по договору — исключён из МП 1С"
        elif kind == "StandardODATA.Document_ЗаказПоставщику" and obj.get("Объект") == row["Ref_Key"]:
            try:
                amount = Decimal(str(obj.get("Сумма")))
                if not amount.is_finite():
                    raise InvalidOperation()
                amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                cost["amount"] += amount
                source.update({"included": True, "amount": float(amount)})
            except (InvalidOperation, ValueError, TypeError):
                source["reason"] = "Не заполнена сумма объекта расчётов"
                cost["issue"] = source["reason"]
        else:
            source["reason"] = "Отсутствует или не соответствует заказу объект расчётов"
            cost["issue"] = source["reason"]
        cost["sources"].append(source)
    return costs


def shipment_filter(date_to):
    return ("Active eq true and Сумма ne 0 and ХозяйственнаяОперация eq 'РеализацияКлиенту' "
            "and ПродажаПоЗаказу_Type eq 'StandardODATA.Document_ЗаказКлиента' "
            f"and Period le datetime'{date_to}T23:59:59'")


def shipment_percentages(onec, customers, date_to):
    """Order-linked realization amounts divided by the gross customer-order amount."""
    totals = {key: Decimal(0) for key in customers}
    invalid = set()
    try:
        rows = onec._odata("AccumulationRegister_РасчетыСКлиентами_RecordType", {"$format": "json",
            "$filter": shipment_filter(date_to.isoformat()),
            "$select": "RecordType,Сумма,ПродажаПоЗаказу,ПродажаПоЗаказу_Type,ХозяйственнаяОперация"})
    except (OSError, ValueError):
        return dict.fromkeys(customers)
    for row in rows:
        key = row.get("ПродажаПоЗаказу")
        if key not in customers or row.get("ПродажаПоЗаказу_Type") != "StandardODATA.Document_ЗаказКлиента" or row.get("ХозяйственнаяОперация") != "РеализацияКлиенту":
            continue
        try:
            amount = Decimal(str(row.get("Сумма")))
            if not amount.is_finite() or row.get("RecordType") not in ("Receipt", "Expense"):
                raise ValueError("Некорректное движение отгрузки")
            totals[key] += amount if row["RecordType"] == "Receipt" else -amount
        except (InvalidOperation, TypeError, ValueError):
            invalid.add(key)
    result = {}
    for key, order in customers.items():
        try:
            amount = Decimal(str(order.get("СуммаДокумента")))
            if key in invalid or not amount.is_finite() or amount <= 0:
                raise ValueError("Не определена сумма отгрузки или заказа")
            # Partial shipment stays below 100 even if its display would round up.
            result[key] = min(100, max(0, int(totals[key] / amount * 100)))
        except (InvalidOperation, TypeError, ValueError):
            result[key] = None
    return result


def fetch_customer_deliveries(onec, ds, date_from, date_to):
    def read(entity, fields, **params):
        return onec._odata(entity, {"$format": "json", "$select": fields, **params})

    customers = read("Document_ЗаказКлиента",
        "Ref_Key,Number,Date,DeletionMark,Статус,СуммаДокумента,ДокументОснование,ДокументОснование_Type,"
        "ТТК_КонечнаяДатаПоставки,ТТК_ФактическаяДатаПоставки,ТТК_СуммаДоставки,ТТК_СуммаДоставкиБезНДС,"
        "Партнер/Description", **{"$expand": "Партнер"})
    proposals = read("Document_КоммерческоеПредложениеКлиенту",
        "Ref_Key,ДокументОснование,ДокументОснование_Type")
    requests = read("Document_ТТК_ЗаявкаВОтделСнабжения",
        "Ref_Key,ДокументОснования,ДокументОснования_Type")
    suppliers = read("Document_ЗаказПоставщику",
        "Ref_Key,Number,DeletionMark,ТТК_ЗаказКлиента_Key,ДокументОснование,ДокументОснование_Type,"
        "ОбъектРасчетов_Key,Товары/LineNumber,Товары/Номенклатура_Key")
    customers = {row["Ref_Key"]: row for row in customers if not row.get("DeletionMark")}
    costs = delivery_costs(onec, suppliers, customers)
    shipments = shipment_percentages(onec, customers, date_to)
    edges = {}
    for kind, rows in (("order", customers.values()), ("kp", proposals), ("supply", requests)):
        for row in rows:
            links = []
            for field in ("ДокументОснование", "ДокументОснования"):
                target = TYPES.get(row.get(field + "_Type"))
                if target and row.get(field) and row[field] != EMPTY:
                    links.append((target, row[field]))
            edges[(kind, row["Ref_Key"])] = links

    def ancestors(keys):
        seen, pending = set(), list(keys)
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            pending.extend(edges.get(key, []))
        return seen

    by_basis, supplier_customers = {}, {}
    for ref in customers:
        for basis in ancestors([("order", ref)]):
            by_basis.setdefault(basis, set()).add(ref)
    for supplier in suppliers:
        customer = supplier.get("ТТК_ЗаказКлиента_Key")
        if supplier.get("DeletionMark") or customer not in customers:
            continue
        supplier_customers[supplier["Ref_Key"]] = customer
        basis = ("supply", supplier.get("ДокументОснование"))
        if basis in edges:
            for anchor in ancestors([basis]):
                by_basis.setdefault(anchor, set()).add(customer)

    def related_orders(bases):
        # A specific supply request takes precedence over a shared commercial basis.
        for kind in ("order", "supply", "kp", "tender"):
            pending = [base for base in bases if base[0] == kind]
            explicit_order = kind == "order" and bool(pending)
            seen, matches = set(), set()
            while pending:
                base = pending.pop()
                if base in seen:
                    continue
                seen.add(base)
                if base[0] == "order":
                    if base[1] in customers:
                        matches.add(base[1])
                    continue
                resolved = by_basis.get(base)
                if resolved:
                    matches.update(resolved)
                else:
                    pending.extend(edges.get(base, []))
            if matches or explicit_order:
                return matches
        return set()

    window = f"Date ge datetime'{_when(date_from)}' and Date le datetime'{date_to.isoformat()}T23:59:59'"
    sources = [
        ("forwarder", "Document_ПоручениеЭкспедитору", "ТТК_ОтветственныйЛогист",
         "ТТК_ЗаказКлиента_Key,ТТК_ЗаказПоставщику_Key,Основания"),
        ("transport", "Document_ТТК_ЗаявкаНаРасчетТранспортныхРасходов", "ОтветственныйЛогист",
         "ДокументОснование,ДокументОснование_Type,ДокументОснование2,ДокументОснование2_Type"),
    ]
    records = []
    for kind, entity, owner, links in sources:
        rows = read(entity, f"Ref_Key,Number,Date,DeletionMark,{owner}/Description,{links}",
                    **{"$expand": owner, "$filter": window})
        for row in rows:
            if row.get("DeletionMark"):
                continue
            linked = set()
            if kind == "forwarder":
                direct = row.get("ТТК_ЗаказКлиента_Key")
                if direct in customers:
                    linked.add(direct)
                elif not direct or direct == EMPTY:
                    supplier_refs = [row.get("ТТК_ЗаказПоставщику_Key")]
                    supplier_refs += [base.get("Основание") for base in row.get("Основания") or []
                                      if base.get("Основание_Type") == "StandardODATA.Document_ЗаказПоставщику"]
                    linked.update(supplier_customers[ref] for ref in supplier_refs if ref in supplier_customers)
            else:
                bases = [(TYPES[row[field + "_Type"]], row[field]) for field in ("ДокументОснование", "ДокументОснование2")
                         if row.get(field + "_Type") in TYPES and row.get(field)]
                linked.update(related_orders(bases))
            record = {"kind": kind, "key": row["Ref_Key"], "doc": (row.get("Number") or "").strip(),
                      "date": row["Date"][:19], "manager": (row.get(owner) or {}).get("Description"),
                      "linked": sorted(linked)}
            records.append(record)

    result = []
    for record in records:
        day = record["date"][:10]
        if not date_from.isoformat() <= day <= date_to.isoformat():
            continue
        for ref in record["linked"] or [None]:
            customer = customers.get(ref, {})
            cost = costs.get(ref, {})
            result.append({"id": f"{record['kind']}:{record['key']}:{ref or 'unlinked'}",
                "manager": record["manager"], "dt": day,
                "source_kind": record["kind"], "source_key": record["key"], "source_doc": record["doc"],
                "order_key": ref, "order_doc": (customer.get("Number") or "").strip(),
                "order_date": _date(customer.get("Date")), "client": (customer.get("Партнер") or {}).get("Description"),
                "planned_date": _date(customer.get("ТТК_КонечнаяДатаПоставки")),
                "actual_date": _date(customer.get("ТТК_ФактическаяДатаПоставки")),
                "order_status": customer.get("Статус"),
                "shipment_pct": shipments.get(ref),
                "expected_delivery_novat": customer.get("ТТК_СуммаДоставкиБезНДС"),
                "expected_delivery_vat": customer.get("ТТК_СуммаДоставки"),
                "actual_delivery_vat": float(cost["amount"]) if cost and not cost["issue"] else None,
                "delivery_cost_sources": json.dumps(cost.get("sources", []), ensure_ascii=False),
                "delivery_cost_issue": cost.get("issue")})
    return result

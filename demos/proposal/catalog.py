"""Fictional approved revisions used only by the local demo."""
from html import escape


def revision(number):
    if number not in (1, 2):
        raise ValueError("Неизвестная редакция")
    return {
        "revision": number, "reference": "ТК-024", "customer": "Учебный завод «Север»",
        "project": "Площадки обслуживания", "site": "Участок водоподготовки, корпус 2",
        "days": 35 if number == 1 else 28,
        "terms": "50% аванс, 50% перед отгрузкой",
        "delivery": "Доставка до площадки заказчика включена. Разгрузка силами заказчика.",
        "items": [
            ["Площадка П-1 с решётчатым настилом", "компл.", 2, 185000 if number == 1 else 192000],
            ["Лестничный марш ЛМ-1", "шт.", 2, 68000],
            ["Ограждение перильное ОП-1", "м", 24, 4500],
        ],
        "vat": 22, "manager": "Анна Соколова",
    }


def rub(value):
    return f"{value:,.0f}".replace(",", " ") + " ₽"


def total(offer):
    return sum(quantity * price for _, _, quantity, price in offer["items"])


def spec_table(offer):
    rows = "".join(
        f"<tr><td>{escape(name)}</td><td>{count} {escape(unit)}</td>"
        f"<td>{rub(price)}</td><td>{rub(count * price)}</td></tr>"
        for name, unit, count, price in offer["items"]
    )
    return ('<table><thead><tr><th>Наименование</th><th>Кол-во</th>'
            '<th>Цена с НДС</th><th>Сумма</th></tr></thead><tbody>'
            + rows + '</tbody></table>')

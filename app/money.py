"""Вкладка «Деньги» по «вкладка _Деньги_.xlsx» и «Краткому ТЗ»: платёжный календарь за выбранный период, кто должен и когда ждём
деньги, плановые выплаты. В таблицу должников входят только положительные неоплаченные остатки за отгрузки
и ручные строки с положительным долгом. Этапы плановых платежей используются для календаря.

Все суммы приходят из 1С (app/onec_money.py при синхронизации и по кнопке): остатки по счетам и кассам, долги за
отгрузки (таблица receivables), авансы клиентов, заявки на расходование и план оплаты поставщикам. Вручную вводятся
только то, чего в 1С нет: обещанная клиентом дата, перенос плановой даты, согласование, недоступные средства (вычитаются
из остатка) и дополнительные строки. Договорная дата при переносе не меняется.
Календарь — рубли: остаток на начало + поступления по дате «Ожидаем» − согласованные выплаты по «Плану оплаты».
Платежи без даты и несогласованные в календарь не входят и выводятся отдельно с суммами; другие валюты — отдельно.
"""
import datetime as dt
import json

DAYS = 8
IN_TYPES = ["Отгрузка", "Аванс"]
OUT_TYPES = ["Аванс", "Изготовление", "Фин. платёж", "Доставка", "Монтаж", "Сводно", "Прочее"]
APPROVALS = ["Согласовано", "Не согласовано"]
PRIORITIES = ["Обязательный", "Отложить"]


def _date(v):
    try:
        return dt.date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None


def _clean_date(v, what):
    v = (v or "").strip() if isinstance(v, str) else v
    if not v:
        return None
    if _date(v) is None:
        raise ValueError(f"«{v}» — не дата ({what})")
    return str(v)[:10]


def _num(v, what, required=False):
    if v in (None, ""):
        if required:
            raise ValueError(f"укажите сумму ({what})")
        return None
    try:
        return round(float(str(v).replace(",", ".").replace(" ", "")), 2)
    except ValueError:
        raise ValueError(f"«{v}» — не число ({what})")


def settings(con):
    s = {r[0]: r[1] for r in con.execute("SELECT key, value FROM money_settings")}
    return {"adjust": float(s["adjust"]) if s.get("adjust") not in (None, "") else 0.0, "asof": s.get("asof") or None,
            "synced_at": s.get("synced_at") or None, "error": s.get("error") or None,
            "client_debt": float(s["client_debt"]) if s.get("client_debt") else None,
            "client_debt_orders": int(s["client_debt_orders"]) if s.get("client_debt_orders") else 0}


def save_settings(con, b):
    asof = _clean_date(b.get("asof"), "дата среза")
    adjust = _num(b.get("adjust"), "недоступные средства") or 0.0
    con.execute("INSERT OR REPLACE INTO money_settings VALUES ('adjust', ?)", (str(adjust),))
    con.execute("INSERT OR REPLACE INTO money_settings VALUES ('asof', ?)", (asof or "",))


def save_override(con, line_id, plan, approval):
    """Перенос плановой даты и согласование строки из 1С; пустые значения — вернуть данные 1С."""
    plan = _clean_date(plan, "план оплаты")
    if approval and approval not in APPROVALS:
        raise ValueError("недопустимое согласование")
    if plan or approval:
        con.execute("INSERT OR REPLACE INTO money_override VALUES (?, ?, ?)", (str(line_id), plan, approval or None))
    else:
        con.execute("DELETE FROM money_override WHERE id = ?", (str(line_id),))


def save_item(con, b, login):
    kind = b.get("kind")
    if kind not in ("in", "out"):
        raise ValueError("неизвестный вид строки")
    if not (b.get("party") or "").strip():
        raise ValueError("укажите клиента" if kind == "in" else "укажите получателя")
    typ = (b.get("type") or "").strip() or None
    if typ and typ not in (IN_TYPES if kind == "in" else OUT_TYPES):
        raise ValueError(f"«{typ}» — недопустимый вид")
    if kind == "out":
        if b.get("approval") and b["approval"] not in APPROVALS:
            raise ValueError("недопустимое согласование")
        if b.get("priority") and b["priority"] not in PRIORITIES:
            raise ValueError("недопустимый приоритет")
    row = (kind, b["party"].strip(), (b.get("basis") or "").strip() or None, typ, _num(b.get("amount"), "к получению / к оплате", True),
           _num(b.get("owed"), "долг за отгрузку") if kind == "in" else None, _clean_date(b.get("contract"), "по договору"),
           _clean_date(b.get("plan"), "ожидаем" if kind == "in" else "план оплаты"),
           (b.get("approval") or None) if kind == "out" else None, (b.get("priority") or None) if kind == "out" else None,
           login, dt.datetime.now().isoformat(timespec="seconds"))
    cols = "kind, party, basis, type, amount, owed, contract, plan, approval, priority, updated_by, updated_at"
    if b.get("id"):
        con.execute(f"UPDATE money_items SET ({cols}) = ({','.join('?' * 12)}) WHERE id = ?", (*row, int(b["id"])))
    else:
        con.execute(f"INSERT INTO money_items ({cols}) VALUES ({','.join('?' * 12)})", row)


def delete_item(con, item_id):
    con.execute("DELETE FROM money_items WHERE id = ?", (int(item_id),))


def save_expect(con, rec_id, expected):
    expected = _clean_date(expected, "ожидаем")
    if expected:
        con.execute("INSERT OR REPLACE INTO money_expect VALUES (?, ?)", (str(rec_id), expected))
    else:
        con.execute("DELETE FROM money_expect WHERE rec_id = ?", (str(rec_id),))


def build(con, today=None, date_from=None, date_to=None):
    st = settings(con)
    requested_from, requested_to = _date(date_from), _date(date_to)
    if (date_from and requested_from is None) or (date_to and requested_to is None):
        raise ValueError("период указывается датами ГГГГ-ММ-ДД")
    if requested_from and requested_to and requested_from > requested_to:
        requested_from, requested_to = requested_to, requested_from
    asof = requested_from or _date(st["asof"]) or today or dt.date.today()
    end = requested_to or (asof + dt.timedelta(days=DAYS - 1))
    if (end - asof).days > 366:
        raise ValueError("период платёжного календаря не может быть больше 367 дней")
    iso0 = asof.isoformat()
    days = [asof + dt.timedelta(days=i) for i in range((end - asof).days + 1)]
    last_day = days[-1].isoformat()
    promises = {r[0]: r[1] for r in con.execute("SELECT rec_id, expected FROM money_expect")}
    over = {r[0]: (r[1], r[2]) for r in con.execute("SELECT id, plan, approval FROM money_override")}
    cash = [dict(r) for r in con.execute("SELECT account, currency, amount, last FROM money_cash ORDER BY ABS(amount) DESC")]
    rub = lambda c: (c or "руб.") == "руб."

    owe = []  # кто должен: долги за отгрузки из 1С, авансы клиентов, ручные строки
    hidden_orders = {row[0] for row in con.execute("SELECT order_id FROM money_hidden_debtor_orders")}
    for r in con.execute("SELECT id, client, doc, amount, due_date FROM receivables WHERE (paid_date IS NULL OR paid_date = '') "
                         "AND amount > 0 ORDER BY due_date, client"):
        # У каждого этапа оплаты идентификатор заказа общий, отличается последний суффикс — номер этапа.
        if r["id"].rpartition("-")[0] in hidden_orders:
            continue
        due = _date(r["due_date"])
        exp = promises.get(r["id"]) or (r["due_date"] if due else None)  # «Ожидаем» — обещание клиента, иначе «Дата платежа» из правил оплаты заказа
        owe.append({"id": r["id"], "src": "1c", "party": r["client"], "basis": r["doc"], "type": "Отгрузка", "amount": r["amount"],
                    "owed": r["amount"], "contract": r["due_date"], "plan": exp, "promised": r["id"] in promises, "currency": "руб.",
                    "plan_source": "receivable",
                    "detail": "Дебиторская задолженность: неоплаченный этап графика оплаты заказа " + (r["doc"] or "")})
    for r in con.execute("SELECT * FROM money_plan WHERE kind = 'in' ORDER BY plan, party"):
        plan = promises.get(r["id"]) or r["plan"]
        owe.append({"id": r["id"], "src": "1c", "party": r["party"], "basis": r["basis"], "type": "Аванс", "amount": r["amount"],
                    "owed": 0, "contract": r["contract"], "plan": plan, "promised": r["id"] in promises,
                    "currency": r["currency"] or "руб.", "plan_source": r["source"], "detail": r["detail"]})
    for r in con.execute("SELECT * FROM money_items WHERE kind = 'in' ORDER BY plan, id"):
        owe.append({"id": r["id"], "src": "manual", "party": r["party"], "basis": r["basis"], "type": r["type"], "amount": r["amount"],
                    "owed": r["owed"] or 0, "contract": r["contract"], "plan": r["plan"], "currency": "руб.",
                    "promised": bool(r["plan"] and r["plan"] != r["contract"]), "plan_source": "manual", "detail": "Введено вручную"})
    for o in owe:
        due = _date(o["contract"])
        o["late_days"] = max(0, (asof - due).days) if o["owed"] and due else 0
        o["status"] = "Обещание" if o["promised"] else "По договору" if o["plan"] else "Не обещано"

    pay = []  # плановые выплаты: заявки из 1С в трёх статусах и ручные строки
    for r in con.execute("SELECT * FROM money_plan WHERE kind = 'out' ORDER BY plan, party"):
        plan, approval = over.get(r["id"], (None, None))
        pay.append({"id": r["id"], "src": "1c", "party": r["party"], "basis": r["basis"], "type": r["purpose"], "amount": r["amount"],
                    "contract": r["contract"], "plan": plan or r["plan"], "approval": approval or r["approval"],
                    "priority": r["priority"], "currency": r["currency"] or "руб.", "moved": bool(plan or approval),
                    "plan_source": r["source"],
                    "detail": f"{r['detail'] or ''} · документ {r['doc'] or '—'}" + (f" от {r['doc_date']}" if r["doc_date"] else "")})
    for r in con.execute("SELECT * FROM money_items WHERE kind = 'out' ORDER BY plan, id"):
        pay.append({"id": r["id"], "src": "manual", "party": r["party"], "basis": r["basis"], "type": r["type"], "amount": r["amount"],
                    "contract": r["contract"], "plan": r["plan"], "approval": r["approval"], "priority": r["priority"],
                    "currency": "руб.", "moved": False, "plan_source": "manual", "detail": "Введено вручную"})
    for p in pay:
        eligible = p["plan_source"] == "request" or p["approval"] == "Согласовано"
        p["in_cal"] = bool(eligible and p["plan"] and rub(p["currency"]) and iso0 <= p["plan"] <= last_day)
    pay_main = [p for p in pay if p["plan"] and (p["plan_source"] == "request" or p["approval"] == "Согласовано")]
    pay_other = [p for p in pay if p not in pay_main]

    actual = [dict(r) for r in con.execute("SELECT * FROM money_actual WHERE dt>=? AND dt<=?", (iso0, last_day))]
    actual_in = [r for r in actual if r["kind"] == "in" and rub(r["currency"])]
    actual_out = [r for r in actual if r["kind"] == "out" and rub(r["currency"])]

    cash_rub = round(sum(c["amount"] for c in cash if rub(c["currency"])), 2)
    start = round(cash_rub - st["adjust"], 2)
    cal, bal = [], start
    calendar_rows = {}
    for d in days:
        iso = d.isoformat()
        incoming = [o for o in owe if o["plan_source"] in {"customer_plan", "manual"} and o["plan"] == iso and rub(o["currency"])]
        outgoing = [p for p in pay_main if p["plan"] == iso and rub(p["currency"])]
        calendar_rows[iso] = {"in": incoming, "out": outgoing}
        inc = round(sum(o["amount"] for o in incoming), 2)
        out = round(sum(p["amount"] for p in outgoing), 2)
        cal.append({"date": iso, "begin": round(bal, 2), "in": inc, "out": out, "end": round(bal + inc - out, 2)})
        bal += inc - out
    low = min(c["end"] for c in cal)
    foreign = {}
    for rows, key, field in ((cash, "cash", "amount"), (owe, "in", "amount"), (pay, "out", "amount")):
        for x in rows:
            if not rub(x["currency"]):
                f = foreign.setdefault(x["currency"], {"currency": x["currency"], "cash": 0.0, "in": 0.0, "out": 0.0})
                f[key] += x[field]
    debtors = [o for o in owe if o["owed"] > 0]
    debt_rows = con.execute("SELECT value FROM money_settings WHERE key='client_debt_rows'").fetchone()
    return {"asof": iso0, "asof_manual": st["asof"], "adjust": st["adjust"], "cash": cash, "cash_rub": cash_rub, "calendar": cal,
            "sync": {"at": st["synced_at"], "error": st["error"], "last_move": max((c["last"] for c in cash), default=None)},
            "tiles": {"start": start, "in": round(sum(r["amount"] for r in actual_in), 2),
                      "out": round(sum(r["amount"] for r in actual_out), 2),
                      "plan_out": round(sum(c["out"] for c in cal), 2),
                      "in_count": len(actual_in),
                      "out_count": len(actual_out),
                      "low": low, "shortfall": max(0.0, -low), "low_date": next(c["date"] for c in cal if c["end"] == low)},
            "client_debt": st["client_debt"], "client_debt_orders": st["client_debt_orders"],
            "sources": {"debt": json.loads(debt_rows[0]) if debt_rows else None,
                        "in": actual_in, "out": actual_out, "calendar": calendar_rows},
            "owe": debtors, "owe_total": round(sum(o["owed"] for o in debtors), 2),
            "owe_late": round(sum(o["owed"] for o in debtors if o["late_days"] > 0), 2),
            "owe_advance": round(sum(o["amount"] for o in debtors if o["type"] == "Аванс"), 2),
            "pay": pay_main, "pay_total": round(sum(p["amount"] for p in pay_main if rub(p["currency"])), 2),
            "pay_beyond": round(sum(p["amount"] for p in pay_main if rub(p["currency"]) and p["plan"] > last_day), 2),
            "pay_other": pay_other, "pay_other_total": round(sum(p["amount"] for p in pay_other if rub(p["currency"])), 2),
            "foreign": [{**f, "cash": round(f["cash"], 2), "in": round(f["in"], 2), "out": round(f["out"], 2)} for f in foreign.values()],
            "options": {"in_types": IN_TYPES, "out_types": OUT_TYPES, "approvals": APPROVALS, "priorities": PRIORITIES}}

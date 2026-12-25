"""The active KPI and the administrator's per-employee recycle bin use the same local exclusions."""
from datetime import datetime, timezone

from . import hr_quality, manual


KINDS = {
    "hire":"Приём", "trial":"Испытательный срок", "productivity":"Адаптация",
    "it_task":"Задача автоматизации", "assignment":"Поручение", "company":"Клиент",
    "incoming":"Входящий лид", "converted":"Сконвертированный лид", "rejected":"Забракованный лид",
    "instructions":"Инструкции", "crm":"CRM-процессы", "materials":"Материалы",
    "discipline":"Дисциплина", "leads":"Лид", "clients":"Компания", "calls":"Звонок",
    "touch_calls":"Касание · звонок", "touch_meetings":"Касание · встреча", "meetings":"Встреча",
    "kp":"КП или письмо", "tasks":"Задача", "docs_score":"Документооборот",
    "penalty":"Штраф", "contract_return":"Возврат по контракту", "application_return":"Возврат по заявке",
    "customer_order":"Заказ клиента", "supplier_order":"Заказ поставщику", "purchase":"Закупка",
    "order":"Заказ", "sale":"Реализация", "receivable":"Дебиторская задолженность",
    "sale_due":"Срок оплаты", "payment_on_time":"Оплата", "supply_contracts":"Договор",
    "tenders":"Тендер", "tender":"Тендер", "transport_request":"Заявка на перевозку",
    "forwarder_order":"Поручение экспедитору",
}
HR_KINDS = {"hire","trial","productivity"}


def _key(code,kind,ref):
    # The legacy PM payment and delay criteria share a single invoice and a single undo.
    if code == "receivables_pm" and kind in ("payment_on_time","sale_due"):
        kind = "sale_due"
    return code,kind,str(ref)


def _records(con,login,month):
    records = {}
    for r in con.execute("""SELECT code,kind,ref,updated,author,label FROM kpi_exclusions
                            WHERE emp=? AND month=? ORDER BY updated DESC,code,ref,kind""",(login,month)):
        records.setdefault(_key(r["code"],r["kind"],r["ref"]),r)
    return records


def count(con,login,month):
    return len(_records(con,login,month))


def _time(stamp):
    try:
        instant = datetime.fromisoformat(stamp)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)  # legacy SQLite datetime('now')
        return instant.astimezone().isoformat(timespec="seconds")
    except (ValueError,TypeError):
        return None


def listing(engine,login,month):
    """Only the manager endpoint calls this. Keep names in the existing protected HR data."""
    deleted = _records(engine.con,login,month)
    if not deleted:
        return []
    card = engine.compute(login,month)
    items = {i["code"]:i for i in card["items"]}
    original = {_key(code,r["kind"],r["ref"]):r for code,i in items.items()
                for r in i.get("review_rows",()) if r.get("excluded")}
    names = {p["login"]:p["name"] for p in engine.config.get("employees",())}
    staff = {}
    if card.get("position") == "hr" and any(k[1] in HR_KINDS for k in deleted):
        data = hr_quality.read(engine.con,month) or {}
        staff = {r["event"]:r for r in data.get("rows",[])+data.get("adaptation_only",[])}
    result = []
    for key, stored in deleted.items():
        code,kind,ref = key
        item = items.get(code,{})
        row = original.get(key,{})
        category = KINDS.get(kind,"Недельная оценка" if kind.endswith("_week") else "Запись")
        label = stored["label"] or row.get("label")
        if kind in HR_KINDS:
            person = staff.get(ref)
            if person:
                hire = ".".join(person["hire"].split("-")[::-1])
                label = " · ".join(filter(None,[person.get("name"),person.get("position"),"приём "+hire]))
            elif not label:
                label = category+" · "+ref[:8]
        result.append(dict(code=code,kind=stored["kind"],ref=ref,n=item.get("n"),
                           title=item.get("title","Показатель прежнего регламента"),category=category,
                           label=label or f"{category} · {ref}",author=names.get(stored["author"],stored["author"]),
                           revision=stored["updated"],removed_at=_time(stored["updated"]),available=key in original))
    return result


def update(engine,emp,month,code,kind,ref,body,author,*,exclusion):
    """Validate both directions, including old records removed upstream after the exclusion."""
    value=body["value"]
    saved=engine.con.execute("""SELECT updated FROM kpi_exclusions
                                WHERE emp=? AND month=? AND code=? AND kind=? AND ref=?""",
                             (emp,month,code,kind,ref)).fetchone()
    if saved and exclusion and value is False:
        if "revision" in body and body["revision"]!=saved[0]:
            raise ValueError("Список изменился. Откройте удалённые записи заново.")
        manual.set_kpi_exclusion(engine.con,emp,month,code,kind,ref,False,author)
        return
    if saved:
        raise ValueError("Запись удалена из KPI. Сначала восстановите её.")
    if "revision" in body:
        raise ValueError("Эта запись уже восстановлена. Обновите список.")
    item=next((i for i in engine.compute(emp,month)["items"] if i["code"]==code),{})
    record=next((r for r in item.get("review_rows",()) if r["kind"]==kind and str(r["ref"])==ref),None)
    if not record:
        raise ValueError("Запись не входит в этот KPI сотрудника за выбранный месяц")
    if exclusion:
        label=None if kind in HR_KINDS else str(record.get("label") or "")[:512]
        manual.set_kpi_exclusion(engine.con,emp,month,code,kind,ref,value,author,label=label)
    else:
        if code=="hr_productivity" and value==1 and not record.get("dated"):
            raise ValueError("Сначала укажите и сохраните дату прохождения адаптации.")
        manual.set_kpi_decision(engine.con,emp,month,code,kind,ref,value,author)


def active_item(item):
    """Filter the copy sent to the browser. The engine retains the reviews for validation and undo."""
    if "review_rows" not in item:
        return
    removed = {(row["kind"], row["ref"]) for row in item["review_rows"] if row.get("excluded")}
    if not removed:
        return
    item["review_rows"] = [row for row in item["review_rows"] if not row.get("excluded")]
    if "penalties" in item:
        for field, prefix in (("rows", "manual:"), ("onec_rows", "1c:")):
            item["penalties"][field] = [row for row in item["penalties"][field]
                                        if ("penalty", prefix + str(row["id"])) not in removed]
    weeks = item.get("manual", {}).get("weeks", {})
    for criterion, scores in weeks.items():
        # Keep calendar indexes stable when just one criterion of a week is removed.
        weeks[criterion] = [None if (criterion + "_week", value["week"]) in removed else value
                            for value in scores]


def active_marketing(evidence, items):
    """The marketing client builds its own lead details independently of the KPI totals."""
    for item in items:
        code = item["code"]
        if code not in ("marketing_companies","marketing_investments"):
            continue
        data = evidence["items"].get(code)
        if not data or not data.get("rows"):
            continue
        visible = {r["ref"] for r in item.get("review_rows",()) if r["kind"]=="leads"}
        rows = [r for r in data["rows"] if str(r["id"]) in visible]
        if len(rows) == len(data["rows"]):
            continue
        candidates = sum(row.get("strict")=="review" for row in rows)
        data.update(rows=rows, total=len(rows), eligible=sum(r.get("reason")!="non_target" for r in rows),
                    candidates=candidates,percent=round(100*min(1,candidates/data["goal"]),1) if data.get("goal") else None)

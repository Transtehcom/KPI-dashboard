"""Apply per-record decisions only to a newly read monthly snapshot. Never rewrite a source."""
from .crm_links import object_url
from .kpi_review import RecordReview

FIELDS = {"name":"наименование", "inn":"ИНН", "region":"регион", "company_type":"тип компании",
          "source":"источник", "format":"формат названия", "duplicate":"возможный дубль"}
GROUPS = {"instructions":"Инструкции", "crm":"CRM-процессы", "materials":"Материалы",
          "discipline":"Дисциплина"}


def _inbound(data, reviewer):
    review = reviewer("incoming")
    full = "rows" in data
    # In older snapshots only overdue records were individually available.
    rows = data.pop("rows", data["overdue"])
    overdue, recent = [], 0 if full else data.get("recent", 0)
    for row in rows:
        ref = str(row.get("id") or "")
        if not ref:
            overdue.append(row)
            continue
        days = row.get("days")
        label = f"Входящий лид № {ref}" + (f" · {days} раб. дн." if days is not None else "")
        ok = review.apply(ref, label, full and days is not None and days <= 2)
        review.rows[-1]["url"] = row.get("url")
        if ref in review.excluded:
            if "total" in data:
                data["total"] -= 1
        elif ok:
            recent += 1
        else:
            overdue.append(row)
    data.update(overdue=sorted(overdue, key=lambda x:x.get("created") or ""), recent=recent)
    processed = data.get("processed")
    if processed:
        for key, title in (("converted", "Сконвертирован"), ("rejected", "Забракован")):
            decisions = reviewer(key)
            processed[key] = [r for r in processed[key]
                              if decisions.apply(r["id"], f"{title} · лид № {r['id']} · справочно", True)]
        processed["total"] = len(processed["converted"]) + len(processed["rejected"])


def _clients(data, reviewer, config):
    review = reviewer("company")
    issues = {str(r["id"]): r for r in data["issues"]}
    ids = data.pop("client_ids", [])
    if data["audit"].get("total") is None:
        return
    effective = []
    for ref in dict.fromkeys([*issues, *map(str, ids)]):
        row = issues.get(ref)
        reason = ", ".join(FIELDS.get(k, k) for k in (row or {}).get("missing", []))
        ok = review.apply(ref, "Клиент № " + ref + (" · " + reason if reason else ""), row is None)
        review.rows[-1]["url"] = object_url(config, "company", ref)
        if ref in review.excluded:
            data["audit"]["total"] -= 1
        elif not ok:
            effective.append(row or dict(id=ref, missing=["manual"], url=object_url(config,"company",ref)))
    data["issues"] = effective


def _tasks(group, reviewer, kind):
    if not group or not group.get("rows"):
        return
    review = reviewer(kind)
    active = []
    for row in group["rows"]:
        ref, status = str(row["id"]), row["status"]
        title = str(row.get("title") or "").strip()
        label = GROUPS[kind] + " · № " + ref + (" · " + title if title else "")
        auto = None if status == "future" else status == "ok"
        ok = review.apply(ref, label, auto)
        review.rows[-1]["url"] = row.get("url")
        if ref in review.excluded:
            continue
        if status != "future" and bool(ok) != auto:
            row["source_status"] = status
            row["status"] = "ok" if ok else "declined"
        active.append(row)
    due = sum(r["status"] != "future" for r in active)
    good = sum(r["status"] == "ok" for r in active)
    group.update(rows=active, total=len(active), due=due, ontime=good,
                 late=sum(r["status"] == "late" for r in active),
                 open=sum(r["status"] == "open" for r in active),
                 declined=sum(r["status"] == "declined" for r in active),
                 future=len(active)-due, rate=round(100*good/due,1) if due else None,
                 done=sum(bool(r.get("delivered")) for r in active),
                 brief=sum(bool(r.get("brief")) for r in active))


def apply(con, config, login, month, snapshot):
    """The same decisions drive the score, explanatory counts and drill-downs."""
    groups = {}
    if not snapshot:
        return groups
    for code, data in snapshot["items"].items():
        if not data:
            continue
        def reviewer(kind):
            review = RecordReview(con, login, month, code, kind)
            groups.setdefault(code, []).append(review)
            return review
        if code == "marketing_inbound":
            if (not isinstance(data, dict) or not isinstance(data.get("overdue"), list)
                    or ("rows" in data and not isinstance(data["rows"], list))
                    or ("rows" not in data and "recent" not in data)):
                snapshot["items"][code] = None
                continue
            _inbound(data, reviewer)
        elif code == "marketing_crm":
            for key in ("instructions", "crm"):
                _tasks(data.get(key), reviewer, key)
            _clients(data, reviewer, config)
        elif code in ("marketing_materials", "marketing_discipline"):
            _tasks(data, reviewer, code.removeprefix("marketing_"))
    return {code:[r for review in reviews for r in review.rows] for code,reviews in groups.items()}

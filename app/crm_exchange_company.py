"""Resolve a deal's customer from the requisites of its own 1C counterparty."""
import re
from collections import defaultdict


COMMENTS = {"kp": "Комментарий", "tender": "КомментарийВнутренний"}
STATION = re.compile(r"\b(?:тэц|грэс|гаэс|гэс|аэс|гтэс)\b")


def normalized(text):
    text = re.sub(r"(?<=[а-яё])(?=\d)", " ", text.casefold().replace("ё", "е"))
    return " ".join(re.findall(r"[а-яa-z0-9]+", text))


def station_match(title, comment):
    # Company titles usually contain the station followed by ", филиал ООО ...".
    for part in re.split(r"[,;()]|\s+[-–—]\s+|\bфилиал\b", title, flags=re.I):
        name = normalized(part)
        if not STATION.search(name) or not re.search(r"[а-яa-z]{2,}", STATION.sub("", name)):
            continue
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w| \d)", comment):
            return True
    return False


def choose_company(candidates, titles, comment):
    if not candidates:
        return None, "В Б24 нет компании с парой ИНН и КПП контрагента документа"
    if not all(titles.get(str(i)) for i in candidates):
        return None, "В Б24 недоступна карточка компании из найденных реквизитов"
    if len(candidates) == 1:
        return next(iter(candidates)), ""
    reason = f"Компаний с этим ИНН и КПП: {len(candidates)}. Филиал по комментарию не определён однозначно"
    matched = set()
    # Check every station mentioned, including stations outside the candidate set.
    for clause in re.split(r"[.;!?]+", comment):
        words = normalized(clause)
        if not STATION.search(words):
            continue
        if (len(STATION.findall(words)) != 1 or
                re.search(r"\b(?:достав\w*|отгруз\w*|грузополучател\w*|не|кроме|либо|или)\b|\d+ и \d+", words)):
            return None, reason
        matches = [i for i in candidates if station_match(titles[str(i)], words)]
        if len(matches) != 1:
            return None, reason
        matched.update(matches)
    return (matched.pop(), "") if len(matched) == 1 else (None, reason)


def identify_companies(api, roots, titles):
    by_pair = defaultdict(set)
    pairs = []
    for kind, doc in roots:
        account = doc.get("Контрагент") or {}
        pair = tuple(str(account.get(k) or "").strip() for k in ("ИНН", "КПП"))
        pairs.append(pair)
    inns = sorted({inn for inn, kpp in pairs if inn and kpp})
    for offset in range(0, len(inns), 50):
        rows = api.list_all("crm.requisite.list", {"filter": {"ENTITY_TYPE_ID": 4, "@RQ_INN": inns[offset:offset+50]},
                                                   "select": ["ENTITY_ID", "RQ_INN", "RQ_KPP"]})
        for row in rows:
            pair = tuple(str(row.get(k) or "").strip() for k in ("RQ_INN", "RQ_KPP"))
            by_pair[pair].add(int(row["ENTITY_ID"]))

    missing = sorted({str(i) for pair in set(pairs) for i in by_pair[pair] if str(i) not in titles})
    for offset in range(0, len(missing), 50):
        rows = api.list_all("crm.company.list", {"filter": {"@ID": missing[offset:offset+50]}, "select": ["ID", "TITLE"]})
        titles.update({str(row["ID"]): row["TITLE"] for row in rows})
    for (kind, doc), pair in zip(roots, pairs):
        if all(pair):
            company, reason = choose_company(by_pair[pair], titles, doc.get(COMMENTS[kind]) or "")
        else:
            company, reason = None, "У контрагента документа 1С отсутствует ИНН или КПП"
        doc["crm_company_id"] = company
        doc["company_review"] = reason

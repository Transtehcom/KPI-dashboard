"""Black-box filter parity on a throwaway copy of the isolated dashboard.

Run from rust-dashboard, e.g.
  python -B tests/filter_matrix.py --data ../data/private-rust --diagnose-fact-order

Only fixed scenario names, counts, public field names and timings are printed.
The optional equal-order diagnostic runs AFTER the original, unmodified oracle.
It cannot turn a failed original comparison into a pass.
"""
import argparse
from collections import Counter
import contextlib
import datetime as dt
import io
import os
from pathlib import Path
import sys
from urllib.parse import urlencode

from compare import differences, fixed_fact_order, login, measure, pair
from app import funnel
from app.crm_directions import DIRECTIONS, normalize_tags


PUBLIC_FIELDS = set("""
    total total_amount sections deals by_stage by_responsible filters categories
    departments directions responsibles applied count amount stage sort name
    responsible responsible_url category title client url client_url id days
    avg_days_on_stage share_of_first share_of_prev share_of_total other_stages
    source available steps created rate tag_counts manager managers rows
    items item partner list history price last chosen priced best requests bought
    alternatives dynamics month meta tiles growth qty term value date doc kind
    panel actions objects group groups queue selected orders registry records
    events people current status length missing reference code labels
""".split())


def safe_field(path):
    return "/".join(t if t in PUBLIC_FIELDS or t.isdecimal() else "*"
                    for t in path.replace(" missing", "/missing").split("/") if t)


def window(end, days):
    return {"date_from": (end - dt.timedelta(days=days - 1)).isoformat(),
            "date_to": end.isoformat()}


def leaders(rows, key="value", n=2):
    return [str(r[key]) for r in sorted(rows, key=lambda x: -x["count"])
            if r.get(key) not in ("", None) and r["count"] > 0][:n]


def volume(data):
    if "total" in data:
        return data["total"]
    if "panel" in data:
        return data["panel"]["objects"]
    for field in ("alternatives", "history", "list", "rows", "registry", "orders",
                  "records", "people", "items"):
        if isinstance(data.get(field), list):
            return len(data[field])
    return 0


def fact_detail(left, right):
    """Distinguish a tie permutation from a different top-300 boundary or totals."""
    a, b = left.get("sections", []), right.get("sections", [])
    controls = ("key", "count", "amount", "avg_days_on_stage", "share_of_total")
    totals = (left.get("total") == right.get("total")
              and left.get("total_amount") == right.get("total_amount")
              and [[s.get(k) for k in controls] for s in a] == [[s.get(k) for k in controls] for s in b])
    ties = cutoff = changed_amounts = cent_changes = day_changes = 0
    for x, y in zip(a, b):
        # A sum may vary below one kopek when SQL and Python visit rows in
        # different orders. Keep the primary comparison entirely unrounded.
        for field, keys in (("by_stage", ("category", "stage")), ("by_responsible", ("value",))):
            def amounts(section):
                return {tuple(row[k] for k in keys): row["amount"] for row in section[field]}
            l, r = amounts(x), amounts(y)
            for key in l.keys() & r.keys():
                changed_amounts += l[key] != r[key]
                cent_changes += round(l[key], 2) != round(r[key], 2)
        x, y = x["deals"], y["deals"]
        day_changes += sum(p["id"] == q["id"] and p["days"] != q["days"] for p, q in zip(x,y))
        if ([d["id"] for d in x] != [d["id"] for d in y] and
                [d["amount"] or 0 for d in x] == [d["amount"] or 0 for d in y]):
            ties += 1
            cutoff += len(x) == 300 and {d["id"] for d in x} != {d["id"] for d in y}
    print("fact-detail", "totals-equal", totals, "sections-with-ties", ties,
          "different-300-boundaries", cutoff, "subtotals-different", changed_amounts,
          "subtotals-different-at-kopeks", cent_changes, "same-id-days", day_changes, flush=True)


class Matrix:
    def __init__(self, app, password, reference, native):
        self.db = app.con
        self.cfg = app.config
        self.end = dt.date.fromisoformat(app.config["captured_at"][:10])
        manager = next(e["login"] for e in app.config["employees"] if e["role"] == "manager")
        self.clients = [(port, login(port, manager, password)) for port in (reference, native)]
        self.phase = "original"
        self.facts = []
        self.counts = Counter()
        self.misses = []

    def check(self, label, route, **params):
        if route == "funnel" and params.get("mode") == "fact" and self.phase == "original":
            self.facts.append((label, route, params))
        # A fresh URL avoids reusing a previous response while the reference
        # has already moved past the 24-hour boundary for a deal's age.
        fields = list(params.items())
        if self.phase != "original":
            fields.reverse()
        url = "/api/" + route + "?" + urlencode(fields)
        before, after = [measure(port, cookie, url) for port, cookie in self.clients]
        left, right = before[4], after[4]
        issue = [safe_field(k) for k in differences(left, right)]
        if before[0] != 200 or after[0] != 200:
            issue.append(f"http-{before[0]}-{after[0]}")
        if self.phase != "original" and after[2] == "hit":
            issue.append("diagnostic-cache-hit")
        if after[1] != "rust":
            issue.append("not-native")
        if route == "funnel" and after[0] == 200 and params.get("kind") != "marketing":
            applied = right["applied"]
            department = params.get("department")
            directions = params["directions"]
            expected_directions = (None if directions == "all" else list(DIRECTIONS)
                                   if directions == "tagged" else directions.split(","))
            if (applied["logins"] != sorted(x for x in params["login"].split(",") if x)
                    or applied["date_from"] != params.get("date_from", "")
                    or applied["date_to"] != params.get("date_to", "")
                    or applied["date_field"] != params.get("date_field", "created")
                    or applied["category"] != params["category"]
                    or applied["departments"] != ([] if not department else ["" if department == "_none" else department])
                    or applied["directions"] != expected_directions
                    or right["mode"] != params["mode"]):
                issue.append("filters-not-applied")
        if route == "funnel" and params.get("kind") == "marketing":
            tags = set(params.get("tag", "").split("|")) - {""}
            managers = set(params.get("manager", "").split(",")) - {""}
            if any((tags and not tags.intersection(r["tags"])) or
                   (managers and str(r["owner"]) not in managers) for r in right.get("rows", [])):
                issue.append("marketing-filter")
        self.counts[self.phase, "requests"] += 1
        self.counts[self.phase, "exact"] += not issue and left == right
        self.counts[self.phase, "match"] += not issue
        self.counts[self.phase, "nonempty"] += volume(left) > 0
        if issue:
            self.misses.append((self.phase, label))
        print(self.phase, label, "DIFF" if issue else "OK" if left == right else "CLOCK",
              "rows", volume(left), volume(right), "ms", before[3], after[3],
              "fields", issue[:4], flush=True)
        if issue and params.get("mode") == "fact" and before[0] == after[0] == 200:
            fact_detail(left, right)
            if all(field.endswith("/days") for field in issue):
                # Check both sides of a possible 24-hour boundary. Preserve
                # the original mismatch even if the second oracle agrees.
                ref_port, ref_cookie = self.clients[0]
                later = measure(ref_port, ref_cookie, url)
                print("CLOCK-RECHECK", label, "later-reference-matches",
                      later[0] == 200 and later[4] == right, flush=True)
        return left

    def funnels(self):
        roster = funnel.sales_staff(self.db)
        staff_ids = {str(r["b24_user_id"]) for r in roster if r["b24_user_id"]}
        logins = {r["login"] for r in roster}
        for kind in ("leads", "deals"):
            entity, config_key = funnel.KINDS[kind]
            period = {**window(self.end, 90), "date_field": "created"}
            for mode in ("date", "fact"):
                # Prefer two directions with actual, non-overlapping rows visible
                # to the sales roster, rather than inactive tags from the whole CRM.
                if mode == "fact":
                    rows, _ = funnel._fact_rows(self.db, entity, period["date_from"], period["date_to"])
                else:
                    rows = self.db.execute("""SELECT tags,responsible_id,emp FROM crm_deals
                        WHERE coalesce(entity,'deal')=? AND substr(created,1,10) BETWEEN ? AND ?
                        AND (? OR coalesce(semantic,'') NOT IN ('S','F'))""",
                        (entity,period["date_from"],period["date_to"],
                         bool(self.cfg.get(config_key, {}).get("include_closed"))))
                visible = [set(normalize_tags(r["tags"])) for r in rows
                           if (str(r["responsible_id"]) in staff_ids if r["responsible_id"] else r["emp"] in logins)]
                first = max(DIRECTIONS, key=lambda code: sum(DIRECTIONS[code] in tags for tags in visible))
                second = max((key for key in DIRECTIONS if key != first), key=lambda code:
                             sum(DIRECTIONS[code] in tags and DIRECTIONS[first] not in tags for tags in visible))
                prefix = f"{kind}-{mode}"
                def query(label, **extra):
                    base = {"kind": kind, "mode": mode, "login": "", "category": "", "directions": "all"}
                    return self.check(prefix + "-" + label, "funnel", **{**base, **extra})
                initial = query("period", **period)
                menu = initial["filters"]
                query("all-dates")
                if mode == "date":
                    query("stage-date", **window(self.end, 30), date_field="stage")
                query("tagged", **period, directions="tagged")
                query("direction", **period, directions=first)
                query("directions", **period, directions=first + "," + second)
                departments = leaders(menu["departments"], n=1)
                department = departments[0] if departments else "_none"
                scoped = query("department", **period, department=department)
                people = leaders(scoped["filters"]["responsibles"])
                scope = {"department": department}
                if len(people) < 2:
                    scope = {}
                    people = leaders(menu["responsibles"])
                if len(people) == 2:
                    selected = ",".join(people)
                    query("two-owners", **period, **scope, login=selected)
                    query("combined", **period, **scope, login=selected, directions="tagged")
                    if mode == "date" and kind == "deals":
                        self.check("calls-two-owners", "call-funnel", login=selected, **window(self.end, 90))
                else:
                    self.unavailable(prefix + "-two-owners")
                if kind == "deals":
                    cats = leaders(menu["categories"], n=1)
                    if cats:
                        query("category", **period, category=cats[0])
                    else:
                        self.unavailable(prefix + "-category")

    def marketing(self):
        def query(label, **filters):
            return self.check("marketing-" + label, "funnel", kind="marketing", **filters)
        data = query("all", date_from="", date_to="")
        if not data.get("available") or not data.get("rows"):
            self.unavailable("marketing-options")
            return
        end = dt.date.fromisoformat(data["rows"][0]["created"][:10])
        period = window(end, 90)
        menu = query("period", **period)["filters"]
        department = max(menu["departments"], key=lambda d: d["count"])["id"] or "_none"
        scoped = query("department", **period, department=department)["filters"]
        tags = sorted(scoped["tags"], key=lambda tag: -scoped["tag_counts"][tag])
        owners = leaders(scoped["managers"], "id")
        query("tag", **period, tag=tags[0])
        query("tags", **period, tag="|".join(tags[:2]))
        query("owners", **period, manager=",".join(leaders(menu["managers"], "id")))
        query("combined", **period, department=department, tag="|".join(tags[:2]), manager=",".join(owners))

    def suppliers(self):
        for requests in (False, True):
            prefix = "quotes" if requests else "purchases"
            table, field = ("supplier_quotes", "req_date") if requests else ("supplier_lines", "doc_date")
            condition = "price IS NOT NULL" if requests else "currency='руб.' AND kind='in'"
            period = window(self.end, 365)
            def query(label, **params):
                mode = {"mode": "requests"} if requests else {}
                return self.check(prefix + "-" + label, "suppliers", **{**period, **mode, **params})
            listing = query("period")["list"]
            query("recent", **window(self.end, 30))
            if requests:
                unbought = query("not-bought", not_bought="1")["list"]
                if any(r["bought"] for r in unbought):
                    raise AssertionError("not-bought")
                print("quote-status-counts", {flag: sum(bool(r[flag]) for r in listing)
                      for flag in ("bought", "priced", "best", "chosen")}, flush=True)
                if unbought:
                    query("not-bought-card", not_bought="1", partner=unbought[0]["key"])
            # Select an actual item with same-unit offers from multiple partners.
            sample = self.db.execute(f"""
                WITH items AS (
                  SELECT partner_key,item_key,unit,MAX(item) title,COUNT(*) n,
                         COUNT(DISTINCT substr({field},1,7)) months
                  FROM {table} WHERE {condition} AND {field} BETWEEN ? AND ?
                    AND partner_key<>'' AND item_key<>'' AND unit IS NOT NULL
                  GROUP BY partner_key,item_key,unit
                ), candidates AS (
                  SELECT *,COUNT(*) OVER(PARTITION BY item_key,unit) alternatives FROM items
                ) SELECT partner_key,item_key,title FROM candidates WHERE alternatives>1
                  ORDER BY months DESC,n DESC,alternatives DESC,item_key,partner_key LIMIT 1
                """, (period["date_from"], period["date_to"])).fetchone()
            if not sample:
                self.unavailable(prefix + "-comparison")
                continue
            partner, item, title = sample
            record = next(r for r in listing if r["key"] == partner)
            if record["inn"]:
                query("tax-id", inn=record["inn"])
            query("search", search=" ".join((title or record["name"]).split()[:2]))
            query("partner", partner=partner)
            detail = query("item-comparison", partner=partner, item=item)
            if not detail.get("item") or not detail["history"] or not detail["alternatives"]:
                self.unavailable(prefix + "-visible-alternatives")
                continue
            print(prefix, "history", len(detail["history"]), "months", len(detail["dynamics"]),
                  "alternatives", len(detail["alternatives"]), flush=True)
            query("alternative-partner", partner=detail["alternatives"][0]["key"])
            query("history-period", partner=partner, item=item, **window(
                dt.date.fromisoformat(detail["history"][0]["date"][:10]), 31))

    def metrics(self):
        for kind in ("supply", "logistics"):
            anchor = self.end
            if kind == "logistics":
                dt_value = self.db.execute("""SELECT MAX(dt) FROM transport_requests
                    WHERE NOT deleted AND dt<=?""", (self.end.isoformat(),)).fetchone()[0]
                if dt_value:
                    anchor = dt.date.fromisoformat(dt_value[:10])
            for days in (1, 30, 90):
                self.check(f"{kind}-{days}d", "metrics", kind=kind, **window(anchor, days))
        sales = self.check("sales-all", "metrics", kind="sales", channel="Все", emp="Все")
        for idx, channel in enumerate(("Прямые", "Тендеры"), 1):
            q = {"kind":"sales", "channel":channel, "emp":"Все"}
            panel = self.check(f"sales-channel-{idx}", "metrics", **q)
            by_emp = Counter(o["emp"] for o in panel["objects"] if o["selected"] and o["emp"] in sales["team"])
            if by_emp:
                q["emp"] = by_emp.most_common(1)[0][0]
                self.check(f"sales-owner-channel-{idx}", "metrics", **q)
            else:
                self.unavailable(f"sales-owner-channel-{idx}")

    def operations(self):
        # A completed period fixes cutoff and source ages across sequential requests.
        period = window(self.end - dt.timedelta(days=1), 7)
        for kind in ("sales", "supply"):
            q = dict(kind=kind, emp="Все", channel="Все", **period)
            data = self.check(kind + "-operations", "operations", **q)
            allowed = {e["login"] for e in data["employees"]}
            people = [r for r in data["people"] if r["login"] in allowed]
            if people:
                q["emp"] = max(people, key=lambda r:r["open"]+r["events"]+r["created"])["login"]
                if kind == "sales":
                    q["channel"] = "Прямые"
                self.check(kind + "-operations-owner", "operations", **q)
            else:
                self.unavailable(kind + "-operations-owner")
            if kind == "supply":
                matches = [r for r in data["records"] if r.get("has_price_pair")]
                if matches:
                    self.check("supply-prior-prices","operations/price-comparison",
                               request_id=matches[0]["id"], date_to=period["date_to"])

    def unavailable(self, label):
        print("NO-OPTIONS", label, flush=True)
        self.misses.append(("unavailable", label))

    def diagnostic(self):
        # The second pass changes only Python's initial set traversal for equal-price ties.
        original = funnel._fact_rows
        try:
            fixed_fact_order()
            self.phase = "diagnostic-equal-id-order"
            print("DIAGNOSTIC ONLY - equal Python input order, original verdict retained", flush=True)
            for label, route, params in self.facts:
                self.check(label, route, **params)
        finally:
            funnel._fact_rows = original

    def summary(self):
        for phase in ("original", "diagnostic-equal-id-order"):
            n = self.counts[phase, "requests"]
            if n:
                print("SUMMARY",phase,"requests",n,"matches",self.counts[phase,"match"],
                      "exact",self.counts[phase,"exact"],"nonempty",self.counts[phase,"nonempty"],flush=True)
        print("UNMATCHED", self.misses, flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data",type=Path,required=True)
    parser.add_argument("--area",choices=("all","funnels","marketing","suppliers","metrics","operations"),default="all")
    parser.add_argument("--diagnose-fact-order",action="store_true")
    args = parser.parse_args()
    source = args.data.resolve(strict=True)
    if not __debug__ or (source / "dashboard.sqlite").resolve(strict=True).parent != source:
        raise ValueError("isolated fixture required")
    os.environ.setdefault("TTK_PROFILE", "release")
    with contextlib.redirect_stderr(io.StringIO()), pair(source, native_only=True) as (app, secret, oracle, port):
        active = Path(app.con.execute("PRAGMA database_list").fetchone()[2]).resolve()
        if active.parent == source or not active.parent.name.startswith("rust-compare-"):
            raise ValueError("temporary copy required")
        suite = Matrix(app, secret, oracle, port)
        for section in ("funnels","marketing","suppliers","metrics","operations"):
            if args.area in ("all",section):
                print("BLOCK", section, flush=True)
                getattr(suite, section)()
        if args.diagnose_fact_order and suite.facts:
            suite.diagnostic()
        suite.summary()
        return int(bool(suite.misses))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        # Never echo URLs, session values or customer data on failure.
        line = exc.__traceback__
        while line.tb_next:
            line = line.tb_next
        print("MATRIX ERROR",type(exc).__name__,Path(line.tb_frame.f_code.co_filename).name,line.tb_lineno)
        sys.exit(2)

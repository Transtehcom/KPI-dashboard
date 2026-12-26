"""Differential HTTP checks on two disposable copies. No business API may be contacted.

Run with TTK_PROFILE=release and Python -B tests/card_corrections.py.
--data can name a detached test snapshot for a second, independent run.
"""
from __future__ import annotations

import argparse
from collections import Counter
import contextlib
from copy import deepcopy
import datetime as dt
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from urllib.parse import urlencode, urlsplit

from compare import create_fixture, login, pair
from test_http import ROOT, common, send, server, snapshot
from rust_kpi_employee_reference import edge_data

READ = {"/api/employee", "/api/overview", "/api/kpi-deleted", "/api/employee-trend"}
WRITE = {"/api/login", "/api/staff", "/api/kpi-decision", "/api/kpi-exclusion", "/api/month-score"}
LIVE = "2026-12"
MONTHS = ("2026-09", "2026-10", "2026-11", LIVE, "2027-01")
ROLES = ("hr", "marketing", "pm", "tender", "tender_lead", "supply", "logistics")
FIELDS = frozenset("""
    items trend month share payout totals fund absent draft outside_fund absence days truancy_days periods
    salary kpi_bonus working_days working_days_elapsed components extra hr_summary hr_controls hr_note hr_state
    title label counted available review_rows manual comment scores score value auto ref fact target pct status
    groups employees alerts warnings rows details records total data members checks manual_fields penalties
    marketing_evidence marketing_trial marketing_scores marketing_trend controls weeks deleted_count summary
    time url name hiring adaptation productivity quality automation links approved amount count
""".split())


def local_only(event, args):
    if event in ("socket.connect", "socket.bind") and args[1][0] != "127.0.0.1":
        raise RuntimeError("only loopback is allowed")
    if event == "socket.getaddrinfo" and args[0] != "127.0.0.1":
        raise RuntimeError("external resolution disabled")


def demo(root):
    db_path = root / "synthetic.sqlite"
    cfg = {"mode": "demo", "database_path": db_path.name, "marketing": {"author_id": 888},
           "zup": {"hr_trial": {"enabled": False, "hr_user_id": 889}},
           "holidays": ["2026-11-04", "2026-12-31"], "workdays": ["2026-12-12"]}
    rules = common.load_rules()
    with contextlib.closing(common.connect(str(db_path))) as db:
        people = edge_data(db, cfg)
        for role, uid in (("marketing", 888), ("hr", 889)):
            people.append(dict(login=role, name="Test " + role, position=role, role="employee",
                               visible=True, b24_user_id=uid, department="Test"))
        with db:
            for n, p in enumerate(people):
                db.execute("INSERT INTO employees(login,name,position,admin,visible,sort,absences,department,"
                           "b24_user_id,view_dept_kpi) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (p["login"], p["name"], p.get("position"), int(p["role"] == "manager"),
                            int(p.get("visible", False)), n, json.dumps(p.get("absences", [])),
                            p.get("department", "Test"), p.get("b24_user_id"), int(p.get("view_dept_kpi", False))))
            trial = {"month": LIVE, "asof": "2026-12-24", "cutoff": "2026-12-24", "items": {
                "marketing_companies": {"goal": 3, "total": 3, "candidates": 2, "eligible": 3, "rows": [
                    {"id": "401", "strict": "review", "company": "7", "stage": "Test"},
                    {"id": "402", "strict": "review", "company": "7", "stage": "Test"},
                    {"id": "403", "strict": "skip", "company": "8", "stage": "Test"}]},
                "marketing_investments": {"goal": 2, "total": 1, "eligible": 1, "candidates": 1,
                                          "rows": [{"id": "404", "strict": "review", "company": "9"}]},
                "marketing_inbound": {"rows": [{"id": "405", "days": 3}, {"id": "406", "days": 1}],
                                      "total": 2, "sales": 0, "recent": 1, "overdue": [], "unknown": 0},
                "marketing_crm": {"audit": {"total": 2}, "issues": [{"id": "9", "missing": ["inn"]}],
                                  "client_ids": ["9", "10"]},
                "marketing_materials": {"rows": [{"id": "407", "status": "ok"}]},
                "marketing_discipline": {"due": 2, "ontime": 1, "rows": [
                    {"id": "408", "status": "late"}, {"id": "409", "status": "ok"}]},
            }}
            for month in ("2026-11", LIVE):
                db.execute("INSERT INTO marketing_months VALUES(?,?,?,?,?,?)",
                           ("marketing", "888", month, "2026-12-24", "{}",
                            json.dumps({**trial, "month": month}, ensure_ascii=False)))
            project = next(i["params"]["project_id"] for i in rules["positions"]["hr"]["items"]
                           if i["code"] == "hr_automation")
            tasks = [dict(id=str(n), creator=889, uid=100, title="Synthetic", created="2026-12-08",
                          status="5", closed="2026-12-11", deadline=due, parent=None, history=[])
                     for n, due in [(710, "2026-12-14"), (711, "2026-12-09"), (712, None)]]
            db.execute("INSERT INTO hr_project_feeds VALUES(?,?,?)",
                       (str(project), "2026-12-22T14:00:00", json.dumps(tasks)))
    cfg.pop("employees")
    (root / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    stage = root / "preview"
    snapshot.make(root, stage)
    return stage


@contextlib.contextmanager
def oracle_copy(source):
    """The existing pair's oracle shares its DB with Rust and denies edits.
    Use a second file and the real handler to apply each POST independently.
    """
    with tempfile.TemporaryDirectory(prefix="card-oracle-", dir=source.parent) as tmp:
        target = Path(tmp)
        cfg, password = create_fixture(source, target, as_employee="hr")
        with contextlib.closing(sqlite3.connect(target / "dashboard.sqlite", check_same_thread=False)) as db:
            db.row_factory = sqlite3.Row

            class Oracle(server.Handler):
                app = server.App(con=db, config=cfg)
                app.refresh_money = app.refresh_suppliers = app.refresh_supplier_directory = lambda: False

                def do_POST(self):
                    if urlsplit(self.path).path not in WRITE:
                        return self.send_error(403)
                    return super().do_POST()

                def do_GET(self):
                    if urlsplit(self.path).path not in READ:
                        return self.send_error(403)
                    return super().do_GET()

            with server.DashboardHTTPServer(("127.0.0.1", 0), Oracle) as http:
                t = threading.Thread(target=http.serve_forever, daemon=True)
                t.start()
                try:
                    yield Oracle.app, http.server_port, password
                finally:
                    http.shutdown()
                    t.join(5)


def differences(a, b, where="", limit=6):
    """Keep dynamic object keys, row values, logins and URL parameters out of diagnostics."""
    if a == b:
        return []
    delta = []
    if isinstance(a, dict) and isinstance(b, dict):
        for index, key in enumerate(dict.fromkeys([*a, *b])):
            if len(delta) >= limit:
                break
            public = key if key in FIELDS else f"field_{index}"
            path = f"{where}/{public}"
            if key not in a or key not in b:
                delta.append(path + "/missing")
            else:
                delta.extend(differences(a[key], b[key], path, limit - len(delta)))
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            delta.append(where + "/length")
        for index, (left, right) in enumerate(zip(a, b)):
            if len(delta) >= limit:
                break
            delta.extend(differences(left, right, f"{where}/{index}", limit - len(delta)))
    else:
        delta.append(where)
    return delta


def check(ok, label):
    if not ok:
        raise AssertionError(label)


class Run:
    def __init__(self, source, app, native_app, ports, secrets):
        self.source = source
        self.app, self.ports, self.secrets = app, ports, secrets
        self.counts = Counter()
        self.failures = []
        self.roles = {}
        dbpaths = [Path(owner.con.execute("PRAGMA database_list").fetchone()[2]).resolve()
                   for owner in (app, native_app)]
        check(len(set(dbpaths + [(source / "dashboard.sqlite").resolve()])) == 3, "databases must be independent")
        for person in app.config["employees"]:
            if person.get("position") in ROLES and person.get("visible"):
                self.roles.setdefault(person["position"], person["login"])
        manager = next(p["login"] for p in app.config["employees"]
                       if p["role"] == "manager" and p.get("position") not in ROLES)
        self.cookies = {"manager": self.signin(manager)}

    def signin(self, user):
        return tuple(login(port, user, key) for port, key in zip(self.ports, self.secrets))

    def request(self, tag, route, query=None, body=None, actor="manager", expected=200, native_body=None):
        path = "/api/" + route
        check(path in (READ if body is None else WRITE), "unexpected endpoint")
        if actor not in self.cookies:
            self.cookies[actor] = self.signin(self.roles[actor])
        if query:
            path += "?" + urlencode(query)
        a, b = [send(port, path, payload, cookie) for port, payload, cookie in zip(
            self.ports, (body, body if native_body is None else native_body), self.cookies[actor])]
        self.counts[route] += 1
        check(b[1].get("x-ttk-engine") == "rust", tag + " non-native response")
        check(a[0] == b[0] == expected, f"{tag} {route} http {a[0]} {b[0]} expected {expected}")
        left, right = json.loads(a[2]), json.loads(b[2])
        if route == "staff":
            # The two local servers issue their own presence IDs and timestamps.
            left_compare, right_compare = deepcopy(left), deepcopy(right)
            for page in (left_compare, right_compare):
                for person in page["employees"]:
                    presence = person.get("presence") or {}
                    for field in ("id", "last_login", "last_seen"):
                        if field in presence:
                            presence[field] = presence[field] is not None
        elif route == "kpi-deleted":
            for page in (left, right):
                for record in page["records"]:
                    check(record["revision"] and record["removed_at"], "missing deletion metadata")
            left_compare, right_compare = [
                [{k: v for k, v in r.items() if k not in ("revision", "removed_at")} for r in page["records"]]
                for page in (left, right)]
        else:
            left_compare, right_compare = left, right
        delta = differences(left_compare, right_compare)
        if delta:
            self.failures.append((tag, route, delta))
            if len(self.failures) <= 10:
                print("DIFF", tag, route, delta, flush=True)
        return left, right

    def card(self, tag, role, month=LIVE, actor="manager"):
        current, _ = self.request(tag, "employee", {"login": self.roles[role], "month": month}, actor=actor)
        check(current.get("month") == month and current.get("position") == role, "wrong employee context")
        return current

    def overview(self, tag, month=LIVE):
        return self.request(tag, "overview", {"month": month})[0]

    def readback(self, tag, role, month=LIVE):
        card = self.card(tag, role, month)
        overview = self.overview(tag, month)
        row = next(person for group in overview["groups"] for person in group["employees"]
                   if person["login"] == self.roles[role])
        for key in ("payout", "share", "absent", "draft", "met_count"):
            check(card[key] == row[key], tag + " matrix/card mismatch")
        if month <= dt.date.today().strftime("%Y-%m"):
            point = card["trend"][int(month[5:7]) - 1]
            check(point["payout"] == card["payout"] and point["share"] == card["share"], tag + " graph mismatch")
        return card

    def profile(self, role):
        row = dict(self.app.con.execute(
            "SELECT login,name,department,title,position,b24_user_id,onec_manager,visible,admin,listen_dept,"
            "view_dept_kpi,view_personnel,absences FROM employees WHERE login=?", (self.roles[role],)).fetchone())
        row["absences"] = json.loads(row["absences"] or "[]")
        row["b24_user_id"] = str(row["b24_user_id"] or "")
        for field in ("visible", "admin", "listen_dept", "view_dept_kpi", "view_personnel"):
            row[field] = bool(row[field])
        return dict(row, action="update")

    def historical(self):
        codes = {}
        for month in MONTHS:
            self.overview("history-" + month, month)
            for role in self.roles:
                card = self.card("history-" + role + "-" + month, role, month)
                codes[(role, month)] = {item["code"] for item in card["items"]}
                if role == "marketing" and month in ("2026-11", LIVE):
                    check(card["draft"] == (month < LIVE), "marketing start month")
                if role == "hr" and month in ("2026-11", LIVE):
                    check(bool(card.get("outside_fund")) == (month < LIVE), "HR fund start month")
        for role, before, after in (("tender", "conversion_tender", "conversion_kp_tenders"),
                                    ("pm", "receivables_pm", "receivables_overdue")):
            check(before in codes[(role, "2026-09")] and after in codes[(role, "2026-10")],
                  "historical transition " + role)
        print("CHECKED history", len(self.roles), "roles", len(MONTHS), "months", flush=True)

    def absences(self):
        role = "pm"
        original = self.profile(role)
        self.request("no-manual-leave", "staff", body=dict(original, absences=[]))
        base = self.readback("no-manual-leave", role)
        ranges = [{"from": "2026-11-30", "to": "2026-12-03", "kind": "vacation", "reason": "A"},
                  {"from": "2026-12-02", "to": "2026-12-04", "kind": "sick", "reason": "B"},
                  {"from": "2026-12-10", "to": "2026-12-10", "kind": "truancy", "reason": "C"}]
        self.request("overlap", "staff", body=dict(original, absences=ranges))
        partial = self.readback("overlap", role)
        check(partial["absence"]["days"] >= 4 and partial["absence"]["truancy_days"] >= 1, "overlap not reflected")
        self.readback("cross-month", role, "2026-11")
        self.request("full-leave", "staff", body=dict(original, absences=[
            {"from": "2026-12-01", "to": "2026-12-31", "kind": "sick"}]))
        full = self.readback("full-leave", role)
        check(full["absent"] and full["payout"] == 0 and all(i["status"] == "absent" for i in full["items"]),
              "full-month absence did not suppress payment")
        self.request("leave-revoked", "staff", body=dict(original, absences=[]))
        after = self.readback("leave-revoked", role)
        check(after == base, "revoked absences did not return original card")
        self.request("leave-original", "staff", body=original)
        self.readback("leave-original", role)
        print("CHECKED absences", flush=True)

    def corrections(self):
        def item(card, code):
            return next(i for i in card["items"] if i["code"] == code)

        def rows(card, code):
            return item(card, code).get("review_rows") or []

        def grade(code, value, comment):
            self.request("monthly-" + code, "month-score",
                         body=dict(emp=self.roles["marketing"], month=LIVE, criterion=code, score=value, comment=comment))
            return self.readback("grade-" + code, "marketing")

        profile = self.profile("marketing")
        if profile["admin"]:
            self.request("marketing-self-permissions", "staff", body=dict(profile, admin=False))
        original = {role: self.readback("start-" + role, role) for role in ("marketing", "hr")}
        current = dict(original)
        before_grades = {}
        for code, value in (("marketing_crm", 83), ("marketing_materials", 26)):
            before_grades[code] = item(original["marketing"], code)["manual"]["scores"][code]
            current["marketing"] = grade(code, value, "QA isolated")
            check(item(current["marketing"], code)["manual"]["scores"][code]["score"] == value, "grade missing")

        held = None
        for role, priorities in [
            ("hr", ("hr_automation", "hr_discipline", "hr_probation", "hr_vacancy_time")),
            ("marketing", ("marketing_companies", "marketing_discipline", "marketing_investments", "marketing_inbound")),
        ]:
            candidates = [(code, r) for code in priorities for r in rows(current[role], code)
                          if r.get("ref") and r.get("value") is None]
            check(candidates, "no review candidates " + role)
            code, row = candidates[0]
            key = dict(emp=self.roles[role], month=LIVE, code=code, kind=row["kind"], ref=row["ref"])
            lookup = lambda card: next((r for r in rows(card, code)
                                         if r["kind"] == key["kind"] and r["ref"] == key["ref"]), None)

            def decision(value, stage):
                self.request(stage, "kpi-decision", body=dict(key, value=value))
                card = self.readback(stage, role)
                check(lookup(card)["value"] == value, stage + " decision missing")
                return card

            current[role] = decision(0, "decline-" + role)
            current[role] = decision(1, "approve-" + role)
            if role == "marketing" and held:
                # Keep the HR approval active while the marketing decision
                # and both manual grades also contribute to the same fund.
                simultaneous = self.readback("mixed-approval", "hr")
                check(simultaneous == current["hr"], "marketing changed the HR card")
            self.request("remove-" + role, "kpi-exclusion", body=dict(key, value=True))
            deleted = self.readback("removed-" + role, role)
            check(lookup(deleted) is None, "excluded source still visible")
            self.request("blocked-" + role, "kpi-decision", body=dict(key, value=0), expected=400)
            self.request("stale-" + role, "kpi-exclusion", body=dict(key, value=False, revision="stale"), expected=400)
            listings = self.request("deleted-" + role, "kpi-deleted", {"login": self.roles[role], "month": LIVE})
            stamps = [next(r["revision"] for r in page["records"] if r["code"] == code and
                           r["kind"] == key["kind"] and r["ref"] == key["ref"]) for page in listings]
            self.request("restore-" + role, "kpi-exclusion",
                         body=dict(key, value=False, revision=stamps[0]),
                         native_body=dict(key, value=False, revision=stamps[1]))
            restored = self.readback("restored-" + role, role)
            check(lookup(restored)["value"] == 1, "restore lost the saved decision")
            self.request("repeat-" + role, "kpi-exclusion", body=dict(key, value=False, revision=stamps[0]),
                         native_body=dict(key, value=False, revision=stamps[1]), expected=400)
            if role == "hr":
                held = dict(key, value=None)
                current[role] = restored
            else:
                current[role] = decision(None, "auto-" + role)
            own_card = self.card("self-" + role, role, actor=role)
            check("deleted_count" not in own_card, "employee still has manager privileges")
            self.request("self-denied-" + role, "kpi-decision", body=dict(key, value=0), actor=role, expected=403)
            print("CHECKED decisions", role, code, flush=True)

        self.request("auto-hr", "kpi-decision", body=held)
        check(self.readback("auto-hr", "hr") == original["hr"], "reset did not restore HR card")
        for code, prior in before_grades.items():
            current["marketing"] = grade(code, prior["score"], prior.get("comment") or "")
        check(current["marketing"] == original["marketing"], "monthly reset did not restore full card")
        for role in ("marketing", "hr"):
            self.request("trend-" + role, "employee-trend", {"login": self.roles[role], "year": "2026"})
        print("CHECKED grades and annual trends", flush=True)


def run(source, label):
    config = json.loads((source / "snapshot.json").read_text(encoding="utf-8"))
    check(config.get("test_snapshot") == 1 and config.get("sellbird_drafts_only") is True, "not a detached snapshot")
    with oracle_copy(source) as (app, pyport, pykey):
        with pair(source, native_only=True, as_employee="hr") as (native_app, rustkey, _, rustport):
            runner = Run(source, app, native_app, (pyport, rustport), (pykey, rustkey))
            print("START", label, flush=True)
            runner.historical()
            runner.absences()
            runner.corrections()
            print("RESULT", label, "comparisons", sum(runner.counts.values()),
                  "differences", len(runner.failures), dict(runner.counts), flush=True)
            return not runner.failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path)
    parser.add_argument("--only-snapshot", action="store_true")
    args = parser.parse_args()
    sys.addaudithook(local_only)
    success = True
    with contextlib.redirect_stderr(io.StringIO()):
        if not args.only_snapshot:
            with tempfile.TemporaryDirectory(prefix="card-demo-", dir=ROOT.parent / "data") as temp:
                success = run(demo(Path(temp)), "synthetic")
        if args.data:
            success = run(args.data.resolve(), "snapshot") and success
        elif args.only_snapshot:
            raise ValueError("missing detached data")
    return 0 if success else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Only static route/stage names and source locations belong in test logs.
        import traceback
        print("ERROR", type(exc).__name__, str(exc) if isinstance(exc, AssertionError) else "",
              [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-4:]], flush=True)
        raise SystemExit(2)

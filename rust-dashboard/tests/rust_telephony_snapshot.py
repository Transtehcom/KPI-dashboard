"""Compare read-only projections on the detached copy, returning only digests.

No record identifiers, phone numbers, transcript text or names cross the pipe.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import types

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
FOLDER = ROOT / "data" / "private-rust"
URI = (FOLDER / "dashboard.sqlite").as_uri() + "?mode=ro"


def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.bind"):
        raise AssertionError("no network in read-only comparison")
    if event == "sqlite3.connect" and args[0] != URI:
        raise AssertionError("unexpected database")


sys.addaudithook(offline)
from app import call_analysis, call_jobs, call_records, common, daily_calls, section_access, server, transcripts


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def compare(db):
    cfg = json.loads((FOLDER / "snapshot.json").read_text(encoding="utf-8"))
    assert cfg.get("test_snapshot") == 1 and cfg.get("sellbird_drafts_only") is True
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    captured, revision = db.execute("SELECT captured_at, staff_rev FROM ttk_rust_snapshot WHERE id=1").fetchone()
    assert captured == cfg["captured_at"]
    current = dt.datetime.fromisoformat(captured).date()

    class Date(dt.date):
        @classmethod
        def today(cls):
            return current

    call_records.dt = types.SimpleNamespace(**vars(dt))
    call_records.dt.date = Date
    app = server.App(config=cfg, con=db)
    cases = []

    def add(index, path, query, result, **extra):
        entries = result.get("calls", [])
        cases.append(dict(index=index, path=path, query=query, **extra,
                          fields={key: digest(value) for key, value in result.items()},
                          rows=[digest(row) for row in entries]))

    first, last = map(str, common.month_bounds(captured[:7]))
    admin = None
    for i, subject in enumerate(cfg["employees"]):
        manager = subject["role"] == "manager"
        if manager:
            admin = i
        if not manager and "calls" not in section_access.visible(db, subject.get("department")):
            cases.append(dict(index=i, path="/api/calls", query={}, denied=True))
            continue
        result = app.calls(subject, manager, {}, first, last)
        add(i, "/api/calls", {}, result)

    assert admin is not None
    me = cfg["employees"][admin]
    for params in ({"all": "1"}, {"all": "1", "feedback": "pending"}):
        add(admin, "/api/calls", params, app.calls(me, True, params, None, None))
    start = (current - dt.timedelta(days=30)).isoformat()
    end = current.isoformat()
    journal = call_records.listen_journal(db, start, end, config=cfg)
    names = {p["login"]: p["name"] for p in cfg["employees"]}
    for row in journal:
        row["name"] = names.get(row["login"], row["login"])
        row["emp_name"] = names.get(row["emp"], row["emp"])
    add(admin, "/api/listen-log", {}, dict(date_from=start, date_to=end, rows=journal))
    settings = daily_calls.get_settings(db)
    add(admin, "/api/calls-auto", {}, settings)
    queue = call_jobs.JobQueue(db, cfg, recover=False)
    add(admin, "/api/calls-job", {}, dict(queue.listing(), auto=settings, busy=False))

    ids = db.execute("SELECT c.id FROM call_records c JOIN call_transcripts t ON t.id=c.id "
                     "WHERE t.engine IS NOT NULL AND t.engine<>'' ORDER BY c.dt DESC,c.id LIMIT 12")
    for slot, (key,) in enumerate(ids):
        tr = transcripts.get(db, key)
        analysis = call_analysis.get(db, key)
        lines = call_analysis.sentences(tr["segments"])
        roles = analysis.pop("roles", "") if analysis else ""
        if len(roles) != len(lines):
            roles = ""
        result = dict(id=key, segments=tr["segments"], duration=tr["duration"],
                      sentences=[[t, roles[j].replace("-", "") if roles else "", text]
                                 for j, (t, text) in enumerate(lines)], analysis=analysis)
        add(admin, "/api/call-transcript", {}, result, slot=slot)
    assert db.total_changes == 0
    return dict(revision=revision, cases=cases)


if __name__ == "__main__":
    with sqlite3.connect(URI, uri=True) as db:
        print(json.dumps(compare(db)))

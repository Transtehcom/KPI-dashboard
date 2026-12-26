"""Create a detached, local-only KPI snapshot. Never run sync or the office server."""
import argparse
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from contextlib import closing

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from app import common, crm_links, employees, onec_workload, zup_absences
from app.engine import CRITERIA_TITLES

# No live sessions, personal mail integration, messages, one-time tickets or bot queues.
DROP_CONTENT = {
    "sessions", "bitrix_task_drafts", "help_deliveries", "workmail_purge_queue",
    "workmail_migrations", "workmail_accounts", "call_processing_jobs", "sellbird_templates",
}
PRIVATE_PREFIX = ("bitrix_app_", "bitrix_bot_", "tg_", "bot_", "gpt_")

def _subset(source, keys):
    return {k:source[k] for k in keys if k in source}

def settings(src, project):
    out=_subset(src,("mode","timezone","holidays","workdays","deal_funnel","lead_funnel","metrics"))
    out["test_snapshot"]=1
    # Historical KPI rules switch the source by presence of a URL.
    # Preserve the flag without retaining the document identifier or link.
    registry=src.get("letters_sheet") or {}
    out["letters_sheet"]={"url":"offline:registry" if registry.get("url") else ""}
    if isinstance(registry.get("topics"),list):
        out["letters_sheet"]["topics"]=[t for t in registry["topics"] if isinstance(t,str)]
    out["captured_at"]=dt.datetime.now().isoformat(timespec="seconds")
    out["server"]={"host":"127.0.0.1","trust_proxy":False,"open_browser":False,"secure_cookie":False,
                   "session_hours":src.get("server",{}).get("session_hours",12)}
    out["portal_origin"]=crm_links.portal_origin(src)
    out["bitrix24"]=_subset(src.get("bitrix24",{}),("sales_category_id","tender_category_id",
        "secretary_posts","min_call_seconds","kp_email_keywords","tender_stages","deal_failures","legacy_tenders","fields"))
    if out["portal_origin"]:
        # For local links only. The bridge independently denies outbound network access.
        out["bitrix24"]["webhook"]=out["portal_origin"]+"/"
    out["workload"]=_subset(src.get("workload",{}),("day_hours","weeks","include_b24_ids","director_b24_id","block_tags","help_tags"))
    out["workload"]["author_only"]=sorted(onec_workload.AUTHOR_ONLY)
    out["sync"]=dict(interval_minutes=0,months_back=src.get("sync",{}).get("months_back",6))
    out["operations"]={"enabled":bool(src.get("operations",{}).get("enabled"))}
    out["marketing"]=_subset(src.get("marketing",{}),("funnel_excluded_ids","full_history",
        "processed_leads","inbound_excluded_ids","author_id","enabled"))
    zup=src.get("zup",{})
    out["zup"]=_subset(zup,("absences","hr_trial"))
    if zup_absences.enabled(src):
        out["zup_absence_source"]=zup_absences._source(out)
    calls=src.get("call_records",{})
    out["call_records"]=_subset(calls,("listen_own","keep_months","purge_day","keep_days","download_days","max_per_run","analysis_workers"))
    out["call_records"]["dir"]=str((project/calls.get("dir","data/records")).resolve())
    out["hh"]={"enabled":False}
    out["sellbird_drafts_only"]=True
    out["sellbird_external_mail"]=False
    out["sync_running"]=False
    return out

def revisions(db):
    """Version the local report inputs, never the source. Session pings don't flush the reports."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(ttk_rust_snapshot)")}
    if not columns:
        raise ValueError("Missing test marker")
    with db:
        for column in ("content_rev","staff_rev"):
            if column not in columns:
                db.execute(f"ALTER TABLE ttk_rust_snapshot ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        for (table,) in list(db.execute("SELECT name FROM sqlite_master WHERE type='table'")):
            if (not table.isidentifier() or table in {"ttk_rust_snapshot","sessions","employee_presence"}
                    or table.startswith(("sqlite_",*PRIVATE_PREFIX))):
                continue
            staff = ",staff_rev=staff_rev+1" if table in {
                "employees","department_section_access","zup_absence_profiles","zup_absence_sync",
                "help_recipient","users","retired_logins","workmail_accounts"} else ""
            for op in ("INSERT","UPDATE","DELETE"):
                event=op
                if table=="employees" and op=="UPDATE":
                    # The first visit to Sellbird lazily allocates a local workspace.
                    # Only permission/profile edits invalidate the roster during that visit.
                    cols=sorted(k for k in common.table_columns(db,table) if k!="sellbird_workspace" and k.isidentifier())
                    event="UPDATE OF "+",".join(f'"{c}"' for c in cols)
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS "rust_rev_{table}_{op}" AFTER {event} ON "{table}"
                     BEGIN UPDATE ttk_rust_snapshot SET content_rev=content_rev+1{staff} WHERE id=1; END""")


def native_roster(stage,db,settings):
    from app.kpi_deleted import KINDS
    native=dict(settings, criteria_titles=CRITERIA_TITLES, review_kinds=KINDS)
    employees.apply(db,native,common.load_rules())
    native["staff_rev"]=db.execute("SELECT staff_rev FROM ttk_rust_snapshot WHERE id=1").fetchone()[0]
    (stage/"roster.json").write_text(json.dumps(native,ensure_ascii=False),encoding="utf-8")


def make(project, target):
    project, target = project.resolve(), target.resolve()
    cfg=json.loads((project/"config.json").read_text(encoding="utf-8-sig"))
    path=(project/(cfg.get("database_path") or "data/kpi.sqlite")).resolve(strict=True)
    if target.exists():
        raise FileExistsError("Use a new private directory. Existing previews are never overwritten.")
    web_roots=((project/"web").resolve(), (HERE.parent/"web").resolve())
    if (not target.parent.is_dir() or target==path.parent or target.name.lower() in ("web","assets")
            or any(target.is_relative_to(folder) for folder in web_roots)):
        raise ValueError("Invalid snapshot directory")
    sanitized=settings(cfg,project)
    with tempfile.TemporaryDirectory(prefix="rust-snapshot-",dir=target.parent) as tmp:
        stage=Path(tmp)/"stand"
        stage.mkdir(mode=0o700)
        dest=stage/"dashboard.sqlite"
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=30)) as src:
            src.execute("PRAGMA query_only=ON")
            # Online backup releases the source lock between short batches of pages.
            with closing(sqlite3.connect(dest)) as db:
                src.backup(db,pages=1024,sleep=.1)
                db.execute("PRAGMA secure_delete=ON")
                tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                with db:
                    for name in sorted(tables):
                        if name in DROP_CONTENT or name.startswith(PRIVATE_PREFIX):
                            db.execute('DELETE FROM "' + name.replace('"','""') + '"')
                    if "zup_absence_sync" in tables and zup_absences.enabled(cfg):
                        # Preserve the match or mismatch, without retaining credentials or the 1C address.
                        db.execute("UPDATE zup_absence_sync SET source=? WHERE source=?",
                                   (sanitized["zup_absence_source"],zup_absences._source(cfg)))
                    if "call_records" in tables and "record_url" in common.table_columns(db,"call_records"):
                        db.execute("UPDATE call_records SET record_url=NULL WHERE record_url IS NOT NULL")
                    if "sellbird_workspace" in common.table_columns(db,"employees"):
                        db.execute("UPDATE employees SET sellbird_workspace=NULL,sellbird_mail_revision=NULL")
                    # An isolated local session must not light up a working employee's indicator.
                    if "employee_presence" in tables:
                        db.execute("DELETE FROM employee_presence")
                assert not src.total_changes
        with closing(common.connect(str(dest))) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                raise ValueError("SQLite snapshot is inconsistent")
            if db.execute("SELECT count(*) FROM sessions").fetchone()[0]:
                raise ValueError("Snapshot still has active sessions")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("CREATE TABLE ttk_rust_snapshot (id INTEGER PRIMARY KEY CHECK(id=1), captured_at TEXT NOT NULL)")
                db.execute("INSERT INTO ttk_rust_snapshot VALUES(1,?)",(sanitized["captured_at"],))
            revisions(db)
            native_roster(stage,db,sanitized)
        (stage/"snapshot.json").write_text(json.dumps(sanitized,ensure_ascii=False),encoding="utf-8")
        stage.rename(target)
    return sanitized["captured_at"]

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--source",type=Path,required=True)
    p.add_argument("--target",type=Path,required=True)
    args=p.parse_args()
    print("Isolated snapshot",make(args.source,args.target))

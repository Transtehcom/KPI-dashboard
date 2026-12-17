"""Prepare an independent preview of the dashboard on the same computer."""
import json
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "data" / "compose-preview"


def snapshot(source, target):
    if target.exists():
        return  # Preserve changes made in the preview.
    temp = target.with_suffix(".building")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(temp)) as dst:
            src.backup(dst, pages=512)
            dst.execute("PRAGMA secure_delete=ON")
            tables = {row[0] for row in dst.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            for table in ("sessions", "bitrix_app_installation", "bitrix_app_activation_tickets",
                          "bitrix_app_credentials", "tg_ticket", "tg_binding", "gpt_codex_sessions"):
                if table in tables:
                    dst.execute(f"DELETE FROM {table}")
            dst.commit()
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Snapshot failed SQLite quick_check")
            dst.execute("PRAGMA journal_mode=DELETE")
    temp.rename(target)


def main():
    (PREVIEW / "data").mkdir(parents=True, exist_ok=True)
    files = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "app", "web/assets", "web/personnel", "web/index.html", "kpi_rules.json"], cwd=ROOT
    ).decode().split("\0")
    for name in filter(None, files):
        target = PREVIEW / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    shutil.copy2(Path(__file__).with_name("preview_server.py"), PREVIEW / "preview_server.py")
    shutil.copy2(Path(__file__).with_name("Dockerfile"), PREVIEW / "Dockerfile")
    shutil.copy2(Path(__file__).with_name("Dockerfile.dockerignore"), PREVIEW / ".dockerignore")
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    preview_config = {k: config[k] for k in ("timezone", "holidays", "workdays", "deal_funnel", "lead_funnel",
                                             "workload") if k in config}
    bitrix = config.get("bitrix24", {})
    preview_config.update(preview=True, mode="live", employees=[], onec={}, server={},
                          operations={"enabled": config.get("operations", {}).get("enabled", False)},
                          bitrix24={k: bitrix[k] for k in ("sales_category_id", "tender_category_id", "tender_stages",
                                    "fields", "secretary_posts", "kp_email_keywords", "min_call_seconds",
                                    "deal_failures", "legacy_tenders") if k in bitrix})
    (PREVIEW / "config.json").write_text(json.dumps(preview_config, ensure_ascii=False), encoding="utf-8")
    source = ROOT / (config.get("database_path") or "data/kpi.sqlite")
    snapshot(source.resolve(), PREVIEW / "data" / "kpi.sqlite")
    print(PREVIEW)


if __name__ == "__main__":
    main()

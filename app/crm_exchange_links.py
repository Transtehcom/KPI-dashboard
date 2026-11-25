"""Local deal bindings, separate from the live dashboard database."""
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from .common import DB_PATH
from .onec import OneC
from .onec_operations import identity


def database_file(cfg):
    return Path(cfg.get("database_path") or DB_PATH).with_name("crm-exchange.sqlite")


def scope(cfg):
    portal = urlsplit(cfg["bitrix24"]["webhook"]).netloc.lower()
    # Reuse the existing 1C database fingerprint used by the operations report.
    example = identity(OneC(cfg["onec"]), "kp", "00000000-0000-0000-0000-000000000001")
    return portal + "/" + example.rsplit(":", 2)[0]


def open_links(path):
    con = sqlite3.connect(path, timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS links (
        scope TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, deal INTEGER,
        origin TEXT NOT NULL, PRIMARY KEY(scope,kind,ref), UNIQUE(scope,deal))""")
    return con


def bind(con, namespace, kind, ref, deal_id, origin):
    row = con.execute("SELECT deal FROM links WHERE scope=? AND kind=? AND ref=?",
                      (namespace, kind, ref)).fetchone()
    if row is None:
        con.execute("INSERT INTO links VALUES (?,?,?,?,?)", (namespace, kind, ref, deal_id, origin))
    elif row[0] is None:
        con.execute("UPDATE links SET deal=?, origin=? WHERE scope=? AND kind=? AND ref=?",
                    (deal_id, origin, namespace, kind, ref))
    elif row[0] != deal_id:
        raise ValueError("Документ уже связан с другой сделкой")


def read_links(cfg):
    path = database_file(cfg)
    if not path.is_file():
        return {}
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as con:
        return {(kind, ref): (deal, origin) for kind, ref, deal, origin in con.execute(
            "SELECT kind,ref,deal,origin FROM links WHERE scope=?", (scope(cfg),))}

"""Anonymous, fixed-target office reachability test. No access to dashboard sessions."""
import base64
import hashlib
import json
from pathlib import Path
import re
import secrets
import sqlite3
import time
from contextlib import closing
from functools import lru_cache
from urllib.parse import parse_qs

from .common import DATA_DIR, ROOT

DATABASE = Path(DATA_DIR) / "routecheck.sqlite"
ORIGIN = "https://kpi.transtehcom.ru"
LIFE = 48 * 3600
STATES = ("response", "timeout", "error", "policy", "unexpected")
TARGETS = {"website", "crm", "kpi", "backup"}
TIMINGS = {"dns","tcp","tls","wait","total","kpiConnect","kpiTLS","kpiWait",
           "backupConnect","backupTLS","backupWait"}


def _db():
    DATABASE.parent.mkdir(exist_ok=True,parents=True)
    db = sqlite3.connect(DATABASE,timeout=3)
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("""CREATE TABLE IF NOT EXISTS visits (
        visit TEXT PRIMARY KEY, issued INTEGER NOT NULL, device TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS checks (
        visit TEXT NOT NULL REFERENCES visits(visit) ON DELETE CASCADE,
        seq INTEGER NOT NULL, kpi_seen INTEGER, backup_seen INTEGER, received INTEGER, result TEXT,
        PRIMARY KEY(visit,seq))""")
    return db


def _device(ua):
    ua = ua.lower()
    for item in ("iphone","ipad","android","macintosh","windows"):
        if item in ua:
            return item
    return "other"


def _origins(h):
    name = h.headers.get_all("Host") or []
    if len(name) != 1:
        return set()
    host = name[0].lower()
    if host in ("kpi.transtehcom.ru","kpi.transtehcom.ru:443","kpi.transtehcom.ru:8443"):
        return {ORIGIN, ORIGIN+":8443"}
    if host in {f"{local}:{h.server.server_port}" for local in ("localhost","127.0.0.1")}:
        return {"http://"+host}
    return set()


def _visit(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:16]


@lru_cache(maxsize=1)
def _page():
    base = Path(__file__).parent
    template = (base/"routecheck.html").read_bytes()
    logo = base64.b64encode((Path(ROOT)/"web"/"assets"/"icon-180.png").read_bytes())
    return (template.replace(b"__MARK__",logo)
            .replace(b"__CSS__",(base/"routecheck.css").read_bytes())
            .replace(b"__SCRIPT__",(base/"routecheck.js").read_bytes()))


def _respond(h, payload, ctype, nonce="", origin=""):
    h.send_dashboard_response(200)
    h.send_header("Content-Type",ctype)
    h.send_header("Cache-Control","private, no-store, max-age=0")
    h.send_header("X-Robots-Tag","noindex, nofollow, noarchive")
    if nonce:
        h.send_header("Content-Security-Policy",
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src data:; connect-src 'self' https://kpi.transtehcom.ru https://kpi.transtehcom.ru:8443 "
            "https://crm.transtehcom.ru https://transtehcom.ru; form-action 'none'; "
            "base-uri 'none'; frame-ancestors 'none'")
        h.send_header("Permissions-Policy","camera=(), microphone=(), geolocation=()")
    if origin:
        h.send_header("Access-Control-Allow-Origin",origin)
        h.send_header("Timing-Allow-Origin",origin)
        h.send_header("Vary","Origin")
    body = h.encode_body(payload)
    h.send_header("Content-Length",str(len(body)))
    h.end_headers()
    h.wfile.write(body)


def _open(h):
    ticket = secrets.token_urlsafe(24)
    visit = _visit(ticket)
    nonce = secrets.token_urlsafe(18)
    now = int(time.time())
    with closing(_db()) as db, db:
        db.execute("DELETE FROM visits WHERE issued<?",(now-LIFE,))
        db.execute("""DELETE FROM visits WHERE visit IN
            (SELECT visit FROM visits ORDER BY issued DESC,rowid DESC LIMIT -1 OFFSET 499)""")
        db.execute("INSERT INTO visits VALUES(?,?,?)",(visit,now,_device(h.headers.get("User-Agent",""))))
    data = (_page().replace(b"__VISIT__",visit.encode()).replace(b"__TOKEN__",ticket.encode())
            .replace(b"__NONCE__",nonce.encode()))
    return _respond(h,data,"text/html; charset=utf-8",nonce=nonce)


def _number(value,maximum):
    return type(value) is int and 0 <= value <= maximum


def _valid(row):
    if not isinstance(row, dict) or set(row)!={"visit","token","seq","results","timing","elapsed","started"}:
        return False
    if not (isinstance(row["visit"],str) and re.fullmatch(r"[a-f0-9]{16}",row["visit"])
            and isinstance(row["token"],str) and re.fullmatch(r"[a-zA-Z0-9_-]{32}",row["token"])
            and _number(row["seq"],16) and row["seq"]>0
            and _number(row["started"],9999999999999) and _number(row["elapsed"],180000)):
        return False
    if not isinstance(row["timing"],dict) or not set(row["timing"]) <= TIMINGS:
        return False
    if not all(_number(v,180000) for v in row["timing"].values()):
        return False
    if not isinstance(row["results"],dict) or set(row["results"])!=TARGETS:
        return False
    for sample in row["results"].values():
        if not (isinstance(sample,dict) and set(sample)=={"status","ms"}
                and sample["status"] in STATES and _number(sample["ms"],180000)):
            return False
    return True


def _exists(db,visit,now):
    return db.execute("SELECT 1 FROM visits WHERE visit=? AND issued>=?",(visit,now-LIFE)).fetchone()


def _fail(h, code):
    h.close_connection = True
    h.send_json({"ok":False},code)


def _echo(h, url, origins):
    try:
        args=parse_qs(url.query,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
    except ValueError:
        return _fail(h,400)
    if set(args)!={"visit","seq","target"}:
        return _fail(h,400)
    visit,seq,target=(args[key][0] for key in ("visit","seq","target"))
    if not (re.fullmatch(r"[a-f0-9]{16}",visit) and re.fullmatch(r"([1-9]|1[0-6])",seq)
            and target in ("kpi","backup")):
        return _fail(h,400)
    origin=h.headers.get("Origin","")
    if origin and origin not in origins:
        return _fail(h,403)
    now=int(time.time())
    with closing(_db()) as db,db:
        if not _exists(db, visit, now):
            return _fail(h,403)
        # Which of the two test requests reached the application, even if the response was lost?
        field="kpi_seen" if target=="kpi" else "backup_seen"
        db.execute(f"""INSERT INTO checks(visit,seq,{field}) VALUES (?,?,?)
                   ON CONFLICT(visit,seq) DO UPDATE SET {field}=coalesce({field},excluded.{field})""",
                   (visit,int(seq),now))
    return _respond(h,b"ok","text/plain; charset=utf-8",origin=origin)


def _record(h, origins):
    if (h.headers.get("Origin") not in origins or len(h.headers.get_all("Origin") or [])!=1
            or h.headers.get("Sec-Fetch-Site","same-origin")!="same-origin"):
        return _fail(h,403)
    if h.headers.get_content_type()!="application/json":
        return _fail(h,415)
    sizes=h.headers.get_all("Content-Length") or []
    if len(sizes)!=1 or "Transfer-Encoding" in h.headers or not re.fullmatch(r"[0-9]{1,6}",sizes[0]):
        return _fail(h,400)
    if int(sizes[0])>3072:
        return _fail(h,413)
    try:
        row=json.loads(h.rfile.read(int(sizes[0])).decode("utf-8"))
    except (ValueError, RecursionError):
        return _fail(h,400)
    if not _valid(row):
        return _fail(h,400)
    visit,seq=row.pop("visit"), row.pop("seq")
    if not secrets.compare_digest(_visit(row.pop("token")),visit):
        return _fail(h,403)
    payload=json.dumps(row,sort_keys=True,separators=(",",":"))
    now=int(time.time())
    with closing(_db()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if not _exists(db,visit,now):
            return _fail(h,403)
        saved=db.execute("SELECT result FROM checks WHERE visit=? AND seq=?",(visit,seq)).fetchone()
        if saved and saved[0] and saved[0]!=payload:
            return _fail(h,409)
        db.execute("""INSERT INTO checks(visit,seq,received,result) VALUES (?,?,?,?)
            ON CONFLICT(visit,seq) DO UPDATE SET received=coalesce(received,excluded.received),
            result=excluded.result""",(visit,seq,now,payload))
    h.send_json({"ok":True})


def serve(h,url):
    origins=_origins(h)
    if not origins:
        return _fail(h,403)
    try:
        if h.command=="GET":
            if url.path in ("/routecheck","/routecheck/"):
                return _open(h)
            if url.path=="/routecheck/ping":
                return _echo(h,url,origins)
        if h.command=="POST" and url.path=="/routecheck/report" and not url.query:
            return _record(h,origins)
        return _fail(h,404)
    except (sqlite3.Error,FileNotFoundError):
        return _fail(h,503)

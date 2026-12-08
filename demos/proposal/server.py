"""Local manager and customer sites. Both listeners accept loopback traffic only."""
import argparse
import datetime as dt
import hmac
import json
import re
import secrets
import sqlite3
import threading
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from catalog import revision
from documents import build_pdf
from views import manager_page, offer_page, specification

ROOT = Path(__file__).resolve().parent
FORM_KEY = secrets.token_bytes(32)
LABELS = {"page": "Открыта страница КП", "spec": "Открыта спецификация",
          "pdf": "Запрошен PDF предложения", "drawing": "Запрошен чертёж",
          "question": "Вопрос заказчика", "published": "Создана клиентская ссылка"}


@contextmanager
def database(path):
    with closing(sqlite3.connect(path, timeout=10)) as con, con:
        con.row_factory = sqlite3.Row
        yield con


def initialize(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with database(path) as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS versions (
                revision INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, snapshot TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, kind TEXT NOT NULL,
                at TEXT NOT NULL, detail TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS daily_opens ON events(revision, substr(at,1,10))
                WHERE kind='page';
        """)


def record(con, number, kind, detail=""):
    con.execute("INSERT OR IGNORE INTO events(revision,kind,at,detail) VALUES(?,?,?,?)",
                (number, kind, dt.datetime.now().isoformat(" ", timespec="seconds"), detail))


def form_token(path):
    return hmac.digest(FORM_KEY, path.encode(), "sha256").hex()


class Handler(BaseHTTPRequestHandler):
    def log_request(self, *args):
        pass  # The local console does not need customer URLs.

    def reply(self, body, mime="text/html; charset=utf-8", filename=None):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.end_headers()

    def local_request(self):
        hosts = [f"{name}:{self.server.server_port}" for name in ("127.0.0.1", "localhost")]
        if self.headers.get("Host") not in hosts:
            self.send_error(403)
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        url = urlsplit(self.path)
        if url.path == "/style.css":
            return self.reply((ROOT / "style.css").read_bytes(), "text/css")
        with database(self.server.db_path) as con:
            if self.server.manager:
                if url.path == "/":
                    versions = con.execute("SELECT * FROM versions ORDER BY revision DESC").fetchall()
                    events = [dict(row, label=LABELS[row["kind"]]) for row in con.execute(
                        "SELECT * FROM events ORDER BY id DESC")]
                    return self.reply(manager_page(versions, events, self.server.customer_url))
                if url.path == "/preview":
                    number = parse_qs(url.query).get("rev", [""])[0]
                    if number in ("1", "2"):
                        return self.redirect("/preview/" + number)
                match = re.fullmatch(r"/preview/([12])(?:/(spec|pdf|drawing))?", url.path)
                if match:
                    return self.resource(revision(int(match[1])), "/preview/" + match[1], match[2], True)
            else:
                match = re.fullmatch(r"/p/([A-Za-z0-9_-]+)(?:/(spec|pdf|drawing))?", url.path)
                if match:
                    row = con.execute("SELECT * FROM versions WHERE token=?", (match[1],)).fetchone()
                    if row:
                        record(con, row["revision"], match[2] or "page")
                        con.commit()
                        return self.resource(json.loads(row["snapshot"]), "/p/" + match[1], match[2], False,
                                             "Вопрос передан менеджеру сделки." if url.query == "sent=1" else "")
        self.send_error(404)

    def resource(self, offer, base, part, preview, note=""):
        if part in ("pdf", "drawing"):
            return self.reply(build_pdf(offer, drawing=part == "drawing"), "application/pdf",
                              f"TK-024-v{offer['revision']}-{part}.pdf")
        if part == "spec":
            return self.reply(specification(offer, base, preview))
        action = f"/publish/{offer['revision']}" if preview else base + "/question"
        return self.reply(offer_page(offer, base, preview, form_token(action), note))

    def do_POST(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or not 0 < int(length) <= 32000:
            return self.send_error(400)
        form = parse_qs(self.rfile.read(int(length)).decode("ascii", errors="replace"))
        supplied = form.get("form_key", [""])[0]
        if not secrets.compare_digest(supplied.encode(), form_token(path).encode()):
            return self.send_error(403)
        with database(self.server.db_path) as con:
            if self.server.manager:
                match = re.fullmatch("/publish/([12])", path)
                if match:
                    number = int(match[1])
                    result = con.execute("INSERT INTO versions VALUES(?,?,?) ON CONFLICT(revision) DO NOTHING",
                                         (number, secrets.token_urlsafe(24), json.dumps(revision(number))))
                    if result.rowcount:
                        record(con, number, "published")
                    con.commit()
                    return self.redirect("/")
            else:
                match = re.fullmatch(r"/p/([A-Za-z0-9_-]+)/question", path)
                if match:
                    row = con.execute("SELECT revision FROM versions WHERE token=?", (match[1],)).fetchone()
                    if row:
                        message = form.get("message", [""])[0].strip()
                        topic = form.get("topic", [""])[0]
                        if not 0 < len(message) <= 1500 or topic not in (
                                "Спецификация", "Срок поставки", "Условия оплаты", "Другой вопрос"):
                            return self.send_error(400)
                        record(con, row["revision"], "question", topic + " — " + message)
                        con.commit()
                        return self.redirect("/p/" + match[1] + "?sent=1")
        self.send_error(404)


def serve(args):
    initialize(args.db)
    with ThreadingHTTPServer(("127.0.0.1", args.manager_port), Handler) as manager, \
            ThreadingHTTPServer(("127.0.0.1", args.customer_port), Handler) as customer:
        for server in (manager, customer):
            server.db_path = args.db
            server.manager = server is manager
        manager.customer_url = f"http://127.0.0.1:{customer.server_port}"
        print(f"Manager: http://127.0.0.1:{manager.server_port}", flush=True)
        threading.Thread(target=customer.serve_forever, daemon=True).start()
        try:
            manager.serve_forever()
        finally:
            customer.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "demo.sqlite")
    parser.add_argument("--manager-port", type=int, default=18864)
    parser.add_argument("--customer-port", type=int, default=18865)
    serve(parser.parse_args())

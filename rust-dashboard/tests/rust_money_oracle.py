"""Compare synthetic payment data through the original handler, with 1C disabled."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.server import App, Handler


def main():
    request = json.load(sys.stdin)
    stamp = request["now"]

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(stamp).replace(tzinfo=tz)

    class Today(dt.date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(stamp[:10])

    dt.datetime, dt.date = Clock, Today
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(request["sql"])
    app = App.__new__(App)
    app.con, app.config, app.rules = con, {}, {}
    app.money_busy = threading.Lock()
    app.lock = threading.RLock()
    app.refresh_money = lambda: False
    handler = Handler.__new__(Handler)
    handler.app, handler.token = app, lambda: "fixture"
    replies = []
    for case in request["cases"]:
        app.session_user = lambda _: case["me"]
        handler.body = lambda: case.get("body", {})
        result = handler.api_response(case["method"], "/api/money", case.get("q", {}))
        replies.append([result.code, result.data])
    state = {name:[dict(row) for row in con.execute("SELECT * FROM " + name + " ORDER BY rowid")]
             for name in ("money_items", "money_settings", "money_expect", "money_override")}
    con.close()
    json.dump(dict(replies=replies, state=state),sys.stdout,ensure_ascii=False,allow_nan=False)


if __name__ == "__main__":
    main()

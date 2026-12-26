"""Run the repository's original dashboard handler in memory under a fixed clock."""
import datetime as dt
import json
from pathlib import Path
import sqlite3
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app import workload
from app.server import App, Handler


def main():
    request = json.load(sys.stdin)
    clock = dt.datetime.fromisoformat(request["now"])
    ekb = dt.timezone(dt.timedelta(hours=5))

    class FixedClock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            instant = cls.fromisoformat(clock.isoformat())
            return instant.replace(tzinfo=ekb).astimezone(tz) if tz else instant

    class FixedDate(dt.date):
        @classmethod
        def today(cls):
            return cls(clock.year, clock.month, clock.day)

    dt.date, dt.datetime = FixedDate, FixedClock
    config = request['cfg']
    workload.AUTHOR_ONLY = set(config.get('workload', {}).get('author_only', []))
    if config.get("portal_origin"):
        config["bitrix24"] = {"webhook": config["portal_origin"] + "/"}
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(request["schema"])
    con.executescript(request["sql"])
    app = App.__new__(App)
    app.con, app.config, app.rules = con, config, request["rules"]
    app.lock = threading.RLock()
    app.operations_lock = threading.Lock()
    handler = Handler.__new__(Handler)
    handler.app, handler.token = app, lambda: "fixture"
    responses = []
    for case in request["cases"]:
        user = next(row for row in config["employees"] if row["login"] == case['login'])
        app.session_user = lambda _: user
        handler.body = lambda: case.get("body", {})
        result = handler.api_response(case.get('method', 'GET'), case["path"], case.get('q', {}))
        responses.append([result.code, result.data])
    con.close()
    json.dump(responses, sys.stdout, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()

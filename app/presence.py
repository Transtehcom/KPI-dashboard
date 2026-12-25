"""Last dashboard sign-in and visible page heartbeat. All calls are under db_lock."""
import datetime as dt
import secrets
import time

from . import call_records, section_access

ONLINE_SECONDS = 90
WRITE_INTERVAL = 20


def now():
    return int(time.time())


class Presence:
    """Only store the most recent timestamps. Active sessions are local to the web process."""

    def __init__(self):
        self.active = {}
        self.refs = {}

    def touch(self, con, login, token, *, signed_in=False):
        stamp = now()
        self.active = {t:seen for t,seen in self.active.items() if stamp - seen < ONLINE_SECONDS}
        self.active[token] = stamp
        if signed_in:
            con.execute("""INSERT INTO employee_presence(login,last_login,last_seen) VALUES (?,?,?)
                           ON CONFLICT(login) DO UPDATE SET last_login=excluded.last_login,
                              last_seen=excluded.last_seen""", (login, stamp, stamp))
        else:
            # Several open tabs can report the same session simultaneously.
            con.execute("""INSERT INTO employee_presence(login,last_seen) VALUES (?,?)
                           ON CONFLICT(login) DO UPDATE SET last_seen=excluded.last_seen
                           WHERE employee_presence.last_seen <= ?""",
                        (login, stamp, stamp - WRITE_INTERVAL))

    def leave(self, con, login, token):
        self.active.pop(token, None)
        con.execute("UPDATE employee_presence SET last_seen=? WHERE login=?", (now(), login))

    def snapshot(self, app, viewer):
        """Use call listening scope only for department listeners, never for a basic caller."""
        if viewer.get("role") != "manager":
            dept = viewer.get("department")
            if not (viewer.get("listen_dept") and (dept or "").strip()
                    and "staff" in section_access.visible(app.con, dept)):
                return {}
        allowed = call_records.audible_logins(app.config, viewer)
        if allowed is not None:
            allowed = set(allowed)
        stamp = now()
        live = {}
        # A revoked session, including a password reset, stops counting immediately.
        for token, login in app.con.execute("SELECT token,login FROM sessions WHERE expires>?",
                                             (dt.datetime.now().isoformat(),)):
            seen = self.active.get(token)
            if seen is not None and 0 <= stamp - seen < ONLINE_SECONDS:
                live[login] = max(live.get(login, 0), seen)
        result = {}
        for login, entered, seen in app.con.execute("""SELECT e.login,p.last_login,p.last_seen
                FROM employees e LEFT JOIN employee_presence p ON p.login=e.login"""):
            if allowed is not None and login not in allowed:
                continue
            if login not in self.refs:
                self.refs[login] = secrets.token_urlsafe(12)
            result[login] = dict(id=self.refs[login], online=login in live, last_login=entered,
                                 last_seen=max(seen or 0, live.get(login, 0)) or None)
        return result

    def annotate(self, app, viewer, directory, *, expose_login=False):
        status = self.snapshot(app, viewer)
        for row in directory["employees"]:
            login = row["login"] if expose_login else row.pop("login")
            if login in status:
                row["presence"] = status[login]
        return directory

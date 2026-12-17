"""A server-held Sellbird pane session. KPI checks the individual user on each request."""
import http.client
import json
import re
import threading
import time
from pathlib import Path

TOKEN = re.compile(r"[A-Za-z0-9_-]{43,128}")
WSL_HOME = Path(r"\\wsl.localhost\Sellbird-Ubuntu\home\sellbird")


class PanelUnavailable(Exception):
    pass


def panel_object(data):
    value = json.loads(data)
    if not isinstance(value, dict):
        raise PanelUnavailable
    return value


class PanelConnection:
    def __init__(self, mode):
        self.port = 5555 if mode == "live" else 5556
        self.data = WSL_HOME / ("app" if mode == "live" else "kpi-sellbird-preview") / "data"
        self.lock = threading.Lock()
        self.instance = self.token = ""
        self.expires = 0

    def connect(self):
        info = panel_object((self.data / "dashboard.json").read_bytes())
        if (info.get("host") != "127.0.0.1" or info.get("port") != self.port
                or not re.fullmatch(r"[a-f0-9]{32}", str(info.get("instance", "")))):
            raise PanelUnavailable
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=180)
        try:
            conn.request("GET", "/api/instance")
            res = conn.getresponse()
            body = res.read(4096)
            if res.status != 200 or panel_object(body).get("instance") != info["instance"] or not conn.sock:
                raise PanelUnavailable
            # Send credentials only on the connection that answered the instance check.
            conn.auto_open = False
            return conn, info["instance"]
        except Exception:
            conn.close()
            raise

    @staticmethod
    def _exchange(conn, path, body, bearer=None):
        headers = {"Content-Type": "application/json"}
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        conn.request("POST", path, json.dumps(body), headers)
        res = conn.getresponse()
        data = res.read(8192)
        if res.status != 200:
            raise PanelUnavailable
        return panel_object(data)

    def credential(self, conn, instance):
        # Reuse a single delegated session for this private workspace.
        with self.lock:
            if self.instance == instance and self.token and time.monotonic() < self.expires:
                return self.token
            issuer = (self.data / "dashboard-token").read_text(encoding="ascii").strip()
            if not TOKEN.fullmatch(issuer):
                raise PanelUnavailable
            # The owner credential is used exclusively to issue a delegated pane.
            code = self._exchange(conn, "/api/pane/code", {}, issuer).get("code", "")
            if not isinstance(code, str) or not TOKEN.fullmatch(code):
                raise PanelUnavailable
            session = self._exchange(conn, "/api/pane/redeem", {"code": code})
            token = session.get("token", "")
            if not isinstance(token, str) or not TOKEN.fullmatch(token):
                raise PanelUnavailable
            try:
                self.expires = time.monotonic() + int(session["expires_in"]) - 30
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise PanelUnavailable from exc
            self.instance, self.token = instance, token
            return token

    def invalidate(self, rejected):
        with self.lock:
            if rejected == self.token:
                self.token = ""

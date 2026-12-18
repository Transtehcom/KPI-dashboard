"""Private Sellbird homes in the test dashboard's shared WSL installation."""
import base64
import functools
import json
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import mail_credentials
from .sellbird_session import PanelConnection, PanelUnavailable, WSL_HOME, panel_object

WORKER = Path(__file__).with_name("sellbird_workspace_worker.py").resolve()


def workspace_key(con, login):
    row = con.execute("SELECT sellbird_workspace FROM employees WHERE login=?", (login,)).fetchone()
    if not row:
        raise PanelUnavailable
    key = row[0]
    if key is None:
        with con:
            con.execute("UPDATE employees SET sellbird_workspace=? WHERE login=? AND sellbird_workspace IS NULL",
                        (uuid.uuid4().hex, login))
        key = con.execute("SELECT sellbird_workspace FROM employees WHERE login=?", (login,)).fetchone()[0]
    if (not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) or
            con.execute("SELECT 1 FROM employees WHERE sellbird_workspace=? AND login<>?", (key, login)).fetchone()):
        raise PanelUnavailable
    return key


def pilot_accounts_ready(app, *logins):
    if app.config.get("mode") != "demo":
        return True
    managers = {e["login"] for e in app.config["employees"] if e["role"] == "manager"}
    return all(not app.check_password(login, "demo") for login in managers.union(logins))


def sender_for(app, me, *, password=False):
    binding = mail_credentials.binding_for(app.con, me["login"])
    grant = app.con.execute("SELECT sellbird_mail_revision FROM employees WHERE login=?", (me["login"],)).fetchone()
    demo = app.config.get("mode", "demo") == "demo"
    external = not demo or app.config.get("sellbird_external_mail") is True
    address = binding["mailbox"] if binding else ""
    if not external or (demo and not binding):
        return {"address": address or me["login"] + "@example.test", "name": me["name"], "preview": True}
    if not binding or not grant or not grant[0] or grant[0] != binding["revision"]:
        return {"address": "", "name": me["name"], "preview": False}
    account = {"address": address, "name": me["name"], "preview": False}
    if password:
        if not pilot_accounts_ready(app, me["login"]):
            raise PermissionError("Замените стандартные пароли тестового сотрудника и администраторов перед отправкой.")
        account["password"] = mail_credentials.credential(binding)
        if not account["password"]:
            raise PermissionError("Подключите рабочую почту в карточке сотрудника.")
    return account


def transport_header(account):
    return base64.b64encode(json.dumps(account, ensure_ascii=True).encode()).decode("ascii")


class PersonalPanel(PanelConnection):
    def __init__(self, mode, key):
        super().__init__(mode)
        self.data = WSL_HOME / "kpi-workspaces" / mode / key / "data"
        self.key, self.mode = key, mode
        self.start_lock = threading.Lock()
        self.process = None

    def _open(self):
        info = panel_object((self.data / "dashboard.json").read_bytes())
        port = info.get("port")
        if type(port) is not int or not 1 <= port <= 65535:
            raise PanelUnavailable
        self.port = port
        return super().connect()

    def connect(self):
        with self.start_lock:
            try:
                return self._open()
            except (OSError, ValueError, PanelUnavailable):
                pass
            if self.process is None or self.process.poll() is not None:
                script = "/mnt/" + WORKER.drive[0].lower() + WORKER.as_posix()[2:]
                python = Path(sys.executable).resolve()
                win_python = "/mnt/" + python.drive[0].lower() + python.as_posix()[2:]
                self.process = subprocess.Popen(
                    ["wsl.exe", "-d", "Sellbird-Ubuntu", "-u", "sellbird", "--cd", "/tmp", "--",
                     "env", "-i", "PATH=/usr/local/bin:/usr/bin:/bin", "TTK_WINDOWS_PYTHON=" + win_python,
                     "/home/sellbird/app/.venv/bin/python", "-I",
                     script, self.key, self.mode], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic() + 16
            while time.monotonic() < deadline:
                try:
                    return self._open()
                except (OSError, ValueError, PanelUnavailable):
                    time.sleep(.15)
            raise PanelUnavailable


@functools.lru_cache(maxsize=256)
def personal_panel(mode, key):
    return PersonalPanel(mode, key)

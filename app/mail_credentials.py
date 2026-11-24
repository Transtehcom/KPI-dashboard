"""Локальная привязка почты и пароль приложения в диспетчере учётных данных Windows."""
import ctypes
from ctypes import wintypes
import hashlib
import imaplib
import json
import os
import re
from pathlib import Path
import ssl
import uuid
import webbrowser

from .common import DATA_DIR, load_config
from .common import db_lock


BINDING = Path(DATA_DIR) / "vk-workmail.json"


def account():
    if BINDING.is_file():
        return json.loads(BINDING.read_text(encoding="utf-8"))
    return {}


def migrate_pilot(con):
    """Import the original desktop binding once, keeping the same credential and archive."""
    with db_lock(), con:
        if con.execute("SELECT 1 FROM workmail_migrations WHERE name='pilot'").fetchone():
            return
        binding = account()
        if binding:
            con.execute("""INSERT OR IGNORE INTO workmail_accounts
                           SELECT login, ?, 'pilot' FROM employees WHERE login=?""",
                        (binding["mailbox"], binding["login"]))
        con.execute("INSERT INTO workmail_migrations VALUES ('pilot')")


def accounts(con):
    with db_lock():
        return [dict(r) for r in con.execute("""
            SELECT e.login,e.name,a.mailbox,a.revision FROM workmail_accounts a
            JOIN employees e ON e.login=a.login ORDER BY e.name,e.login""")]


def validate(mailbox, password):
    if not isinstance(mailbox, str) or len(mailbox)>254 or not re.fullmatch(r"[\w.+%-]+@[\w.-]+\.[a-zA-Z]{2,}", mailbox, re.ASCII):
        raise ValueError("Укажите рабочий адрес электронной почты.")
    if not isinstance(password, str) or not 1 <= len(password) <= 256 or not password.isascii() or not password.isprintable():
        raise ValueError("Введите пароль приложения VK Workspace.")
    try:
        with imaplib.IMAP4_SSL("imap.mail.ru", 993, ssl_context=ssl.create_default_context(), timeout=20) as client:
            client.login(mailbox, password)
            if client.select("INBOX", readonly=True)[0] != "OK":
                raise ValueError("Нет доступа к папке входящих писем.")
    except imaplib.IMAP4.error:
        raise ValueError("VK Workspace отклонил подключение. Проверьте адрес, пароль приложения и доступ по IMAP.") from None
    except OSError:
        raise ValueError("Почтовый сервер недоступен. Повторите попытку позже.") from None


def save(con, login, mailbox, password):
    # Caller holds db_lock and has rechecked the debugger assignment after IMAP validation.
    if not con.execute("SELECT 1 FROM employees WHERE login=?", (login,)).fetchone():
        raise ValueError("Сотрудник не найден.")
    if con.execute("SELECT 1 FROM workmail_accounts WHERE mailbox=? AND login<>?", (mailbox,login)).fetchone():
        raise ValueError("Этот ящик уже привязан к другому сотруднику.")
    if con.execute("SELECT 1 FROM workmail_purge_queue WHERE login=? AND mailbox=?", (login,mailbox)).fetchone():
        raise ValueError("Ещё удаляется история этого ящика. Повторите подключение после удаления.")
    revision = uuid.uuid4().hex
    with con:
        con.execute("""INSERT INTO workmail_accounts VALUES(?,?,?)
                       ON CONFLICT(login) DO UPDATE SET mailbox=excluded.mailbox,revision=excluded.revision""",
                    (login,mailbox,revision))
        credential({"login":login,"mailbox":mailbox},password)
    return revision


def binding_for(con, login):
    return con.execute("SELECT login,mailbox,revision FROM workmail_accounts WHERE login=?", (login,)).fetchone()


def disconnect(con, binding):
    with con:
        con.execute("DELETE FROM workmail_accounts WHERE login=? AND revision=?", (binding["login"],binding["revision"]))
        con.execute("INSERT INTO workmail_purge_queue(login,mailbox) VALUES(?,?)", (binding["login"],binding["mailbox"]))
        forget_credential(binding)


class Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("kind", wintypes.DWORD), ("target", wintypes.LPWSTR),
        ("comment", wintypes.LPWSTR), ("written", wintypes.FILETIME),
        ("size", wintypes.DWORD), ("blob", ctypes.c_void_p), ("persist", wintypes.DWORD),
        ("attribute_count", wintypes.DWORD), ("attributes", ctypes.c_void_p),
        ("alias", wintypes.LPWSTR), ("username", wintypes.LPWSTR),
    ]


def credential_target(binding):
    if os.name != "nt":
        raise RuntimeError("Для этого подключения требуется диспетчер учётных данных Windows.")
    scope = hashlib.sha256(str(BINDING.resolve()).casefold().encode()).hexdigest()[:16]
    return f"TTK-Dashboard/WorkMail/{scope}/{binding['login']}/{binding['mailbox']}"


def forget_credential(binding):
    name = credential_target(binding)
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    if not api.CredDeleteW(name, 1, 0) and ctypes.get_last_error() != 1168:
        raise ctypes.WinError(ctypes.get_last_error())


def credential(binding, password=None):
    name = credential_target(binding)
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    if password is None:
        pointer = ctypes.POINTER(Credential)()
        if not api.CredReadW(name, 1, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == 1168:
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(pointer.contents.blob, pointer.contents.size).decode("utf-16-le")
        finally:
            api.CredFree(pointer)
    encoded = password.encode("utf-16-le")
    blob = ctypes.create_string_buffer(encoded)
    entry = Credential(kind=1, target=name, size=len(encoded), blob=ctypes.cast(blob, ctypes.c_void_p),
                       persist=2, username=binding["mailbox"])
    if not api.CredWriteW(ctypes.byref(entry), 0):
        raise ctypes.WinError(ctypes.get_last_error())


def main():
    port = int(load_config().get("server", {}).get("port",8080))
    print("Войдите как отладчик ttkGPT, откройте «Сотрудники» и выберите строку сотрудника для подключения почты.")
    webbrowser.open(f"http://localhost:{port}/#staff")


if __name__ == "__main__":
    main()

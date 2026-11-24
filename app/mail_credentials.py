"""Локальная привязка почты и пароль приложения в диспетчере учётных данных Windows."""
import ctypes
from ctypes import wintypes
import getpass
import hashlib
import imaplib
import json
import os
from pathlib import Path
import ssl
import sys

from .common import DATA_DIR, load_config


BINDING = Path(DATA_DIR) / "vk-workmail.json"


def account():
    if BINDING.is_file():
        return json.loads(BINDING.read_text(encoding="utf-8"))
    return {}


class Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("kind", wintypes.DWORD), ("target", wintypes.LPWSTR),
        ("comment", wintypes.LPWSTR), ("written", wintypes.FILETIME),
        ("size", wintypes.DWORD), ("blob", ctypes.c_void_p), ("persist", wintypes.DWORD),
        ("attribute_count", wintypes.DWORD), ("attributes", ctypes.c_void_p),
        ("alias", wintypes.LPWSTR), ("username", wintypes.LPWSTR),
    ]


def credential(binding, password=None):
    if os.name != "nt":
        raise RuntimeError("Для этого подключения требуется диспетчер учётных данных Windows.")
    scope = hashlib.sha256(str(BINDING.resolve()).casefold().encode()).hexdigest()[:16]
    name = f"TTK-Dashboard/WorkMail/{scope}/{binding['login']}/{binding['mailbox']}"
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
    if not sys.stdin.isatty():
        sys.exit("Запустите подключение в локальном окне терминала.")
    binding = account()
    first_setup = not binding
    if first_setup:
        binding = {"login": input("Логин сотрудника в дашборде: ").strip(),
                   "mailbox": input("Адрес рабочего ящика VK Workspace: ").strip().lower()}
    if binding.get("login") not in {e["login"] for e in load_config()["employees"]} or "@" not in binding.get("mailbox", ""):
        sys.exit("Проверьте логин сотрудника и адрес рабочего ящика.")
    print("Автозагрузка почты:", binding["mailbox"])
    password = getpass.getpass("Пароль внешнего приложения VK Workspace (ввод скрыт): ")
    try:
        with imaplib.IMAP4_SSL("imap.mail.ru", 993, ssl_context=ssl.create_default_context(), timeout=30) as client:
            client.login(binding["mailbox"], password)
        credential(binding, password)
        if first_setup:
            BINDING.parent.mkdir(parents=True, exist_ok=True)
            with BINDING.open("x", encoding="utf-8") as output:
                json.dump(binding, output, ensure_ascii=False)
    except (imaplib.IMAP4.error, OSError):
        sys.exit("Подключение не сохранено. Проверьте сеть, пароль приложения и доступ к IMAP.")
    print("Подключение сохранено в Windows.")
    print("Перезапустите дашборд для первой загрузки." if first_setup else "Дашборд начнёт загрузку автоматически.")


if __name__ == "__main__":
    main()

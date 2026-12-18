"""Per-user Windows protection. Application settings and optional hourly grant are separate."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import tempfile

from app import hh_connector as hh


def path():
    return Path(os.environ["LOCALAPPDATA"]) / "TTK-HH-Pilot" / "developer-v1.dpapi"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(payload, *, decrypt=False):
    """Use only the current Windows user's DPAPI context, with no system dialog."""
    if os.name != "nt":
        raise OSError("Windows required")
    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    release = ctypes.WinDLL("kernel32").LocalFree
    release.argtypes = [ctypes.c_void_p]
    release.restype = ctypes.c_void_p
    call = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
    call.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    call.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(payload)
    source = _Blob(len(payload), ctypes.addressof(buf))
    out = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN. Never use CRYPTPROTECT_LOCAL_MACHINE.
        if not call(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if out.data:
            ctypes.memset(out.data, 0, out.size)
            release(out.data)


def hourly_path():
    return path().with_name("statistics-hourly-v1.dpapi")


def write_protected(target, values):
    protected = _dpapi(json.dumps(values, allow_nan=False).encode("utf-8"))
    target.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            pending = Path(tmp.name)
            tmp.write(protected)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(pending, target)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def read_protected(target):
    if target.stat().st_size > 32768:
        raise ValueError("Invalid encrypted settings size")
    return json.loads(_dpapi(target.read_bytes(), decrypt=True))


def forget():
    path().unlink(missing_ok=True)


def connect(values, *, remember=False):
    if (not isinstance(values, (list, tuple)) or len(values) != 3
            or not all(isinstance(item, str) for item in values)):
        raise hh.HhError("Проверьте настройки приложения.")
    contact, client, secret = (value.strip() for value in values)
    if not contact or len(contact) > 254:
        raise hh.HhError("Укажите контактную почту разработчика.")
    for name, value in (("Client ID", client), ("Client Secret", secret)):
        if not value or len(value) > 1024 or any(c.isspace() or not c.isprintable() for c in value):
            raise hh.HhError(f"Проверьте поле {name}. Вставьте одно значение без пробелов.")
    link = hh.HhSession(client, secret, hh.Transport(contact))
    if remember:
        write_protected(path(), (contact, client, secret))
    return link


def load():
    if not path().is_file():
        return None
    return connect(read_protected(path()))

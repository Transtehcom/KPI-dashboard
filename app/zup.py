"""Check the dedicated 1C ZUP connection. Do not query personnel records or touch UT."""
import base64
import getpass
import http.client
import json
import ssl
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

from .common import ROOT


class ZupError(Exception):
    """Only fixed, non-sensitive messages may be displayed by the launcher."""


def endpoint(value):
    """Accept the published database, its standard OData root or its metadata URL."""
    invalid = "Проверьте base_url в блоке zup. Нужен адрес базы или OData без пароля и параметров."
    if not isinstance(value, str) or any(c in value for c in ("?", "#", "\\", "\r", "\n", "\t")):
        raise ZupError(invalid)
    try:
        url = urlsplit(value.strip())
        port = url.port
        path = unquote(url.path, errors="strict").rstrip("/")
    except ValueError:
        raise ZupError(invalid) from None
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or port == 0 or any(c.isspace() for c in url.netloc) or "%" in url.netloc
            or any(c in path for c in ("\\", "?", "#", "\x00", "\r", "\n"))
            or any(part in (".", "..") for part in path.split("/"))):
        raise ZupError(invalid)
    if path.lower().endswith("/$metadata"):
        path = path[:-len("/$metadata")]
    if path.lower().endswith("/odata/standard.odata"):
        path = path[:-len("/odata/standard.odata")]
    elif path.lower().endswith("/odata"):
        path = path[:-len("/odata")]
    elif "/odata/" in path.lower() or path.lower().endswith(".odata"):
        raise ZupError(invalid)
    return url.scheme, url.hostname, port, quote(path, safe="/") + "/odata/standard.odata/"


def check(settings, *, allow_http=False):
    """A single direct request. No proxies, redirects, retries or fallback to another account."""
    scheme, host, port, path = endpoint(settings.get("base_url"))
    user, password = settings.get("user"), settings.get("password")
    if not isinstance(user, str) or not user.strip() or ":" in user:
        raise ZupError("Укажите логин ЗУП в поле zup.user.")
    if not isinstance(password, str) or not password:
        raise ZupError("Не указан пароль ЗУП. Заполните zup.password или запустите проверку вручную.")
    if scheme == "http" and not allow_http:
        raise ZupError("Адрес ЗУП использует HTTP. Пароль не отправлен.")
    # Also constrain the projection and predicate in case a server ignores $top=0.
    params = urlencode({"$format": "json", "$select": "DeletionMark", "$top": 0,
                        "$filter": "DeletionMark eq true and DeletionMark eq false"},
                       safe="$", quote_via=quote)
    path += quote("Catalog_Сотрудники") + "?" + params
    auth = base64.b64encode((user.strip() + ":" + password).encode("utf-8")).decode("ascii")
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    try:
        with closing(connection(host, port, timeout=15)) as conn:
            conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close",
                                               "Authorization": "Basic " + auth})
            response = conn.getresponse()
            status = response.status
            if status != 200:
                reason = {
                    401: "ЗУП не приняла авторизацию. Проверьте логин и пароль от этой базы.",
                    403: "Нет доступа к справочнику сотрудников. Уточните права у администратора 1С.",
                    404: "Проверьте адрес публикации и доступность справочника в OData.",
                }.get(status, "Проверьте публикацию OData и права на чтение.")
                if 300 <= status < 400:
                    reason = "Перенаправление не выполнено. Укажите конечный адрес ЗУП."
                raise ZupError(f"HTTP {status}. {reason}")
            payload = response.read(65537)
    except ssl.SSLCertVerificationError:
        raise ZupError("Не удалось проверить сертификат ЗУП. Уточните HTTPS-адрес у администратора.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise ZupError("Нет ответа от ЗУП. Проверьте адрес, порт и подключение к офисной сети.") from None
    try:
        result = json.loads(payload) if len(payload) <= 65536 else None
    except (ValueError, RecursionError):
        result = None
    if not isinstance(result, dict) or result.get("value") != []:
        raise ZupError("OData не подтвердила проверку без строк. Содержимое ответа не выведено.")


def main():
    try:
        config = json.loads((Path(ROOT) / "config.json").read_text(encoding="utf-8-sig"))
        settings = config.get("zup") if isinstance(config, dict) else None
        if not isinstance(settings, dict):
            raise ZupError("Добавьте в config.json отдельный блок zup по образцу config.example.json.")
        scheme, host, port, _ = endpoint(settings.get("base_url"))
        if not settings.get("user"):
            raise ZupError("Заполните поле zup.user в config.json.")
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        if interactive and not settings.get("password"):
            settings["password"] = getpass.getpass("Пароль ЗУП на одну проверку (не сохраняется): ")
        allow_http = False
        if interactive and scheme == "http" and settings.get("password"):
            print(f"ЗУП на {host}:{port or 80} использует HTTP. Соединение не шифруется.")
            allow_http = input("Для разовой проверки по HTTP введите ДА, иначе нажмите Enter: ").strip().lower() == "да"
        check(settings, allow_http=allow_http)
    except json.JSONDecodeError as exc:
        print(f"Ошибка формата config.json в строке {exc.lineno}, столбце {exc.colno}.")
        return 1
    except ZupError as exc:
        print(exc)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("Проверка отменена.")
        return 1
    except (OSError, UnicodeError):
        print("Проверьте доступ к config.json и кодировку UTF-8.")
        return 1
    print("ЗУП ответила на запрос к справочнику сотрудников. Получено 0 строк. Данные не изменялись.")
    return 0

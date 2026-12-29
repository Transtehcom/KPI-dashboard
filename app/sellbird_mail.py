"""Narrow transport for a single reviewed message. No inbox import or queue draining."""
from contextlib import contextmanager, suppress
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
import mimetypes
from pathlib import Path
import re
import smtplib
import ssl
from urllib.parse import parse_qs, urlsplit
import urllib.request

from .sellbird_letters import LetterError, address, text
from .sellbird_sources import NoRedirect
from .sellbird_registration import EXTENSIONS


MAX_FILES_BYTES = 48 * 1024 * 1024  # Leaves room for MIME Base64 and the body within 70 MiB.
PORTAL = "crm.transtehcom.ru"


class Uncertain(Exception):
    """SMTP acceptance cannot be ruled out. Never repeat a delivery in this state."""


def sender_address(crm):
    result = crm._call("user.get", {"filter": {"ID": crm.uid}, "select": ["ID", "EMAIL", "ACTIVE"]})["result"]
    if (len(result) != 1 or str(result[0].get("ID")) != str(crm.uid)
            or result[0].get("ACTIVE") not in (True, "Y", "1")):
        raise LetterError("Не удалось подтвердить действующую учётную запись Б24.", 403)
    sender = address(result[0].get("EMAIL"))
    if not sender.endswith("@transtehcom.ru"):
        raise LetterError("В Б24 нужен ваш рабочий адрес @transtehcom.ru.", 409)
    return sender


def file_ids(card):
    apps = card.get("ufCrm7Attach") or []
    if not isinstance(apps, list) or len(apps) > 32:
        raise LetterError("Проверьте состав приложений в Б24.", 409)
    ids = []
    for f in [card.get("ufCrm7Letter"), *apps]:
        if not isinstance(f, dict) or not re.fullmatch(r"[1-9]\d{0,15}",str(f.get("id"))):
            raise LetterError("Нет готового PDF или файла приложения в Б24.", 409)
        ids.append(str(f["id"]))
    if len(set(ids)) != len(ids):
        raise LetterError("В Б24 повторяется файл приложения.", 409)
    return ids


def _file_url(crm, f):
    # Never follow a link from an email, a browser or another portal's webhook.
    raw = f.get("urlMachine")
    if isinstance(raw, str) and len(raw) < 8192 and not re.search(r"[\x00-\x20\\#]", raw):
        url, base = urlsplit(raw), urlsplit(crm.api.url)
        args = parse_qs(url.query, keep_blank_values=True)
        if (url.scheme == base.scheme == "https" and url.netloc == base.netloc == PORTAL
                and re.fullmatch(r"/rest/[1-9]\d*/[a-zA-Z0-9_-]+/", base.path)
                and url.path == base.path + "crm.controller.item.getFile/"
                and set(args) == {"token"} and len(args["token"]) == 1 and args["token"][0]):
            return raw
    raise LetterError("Б24 не подтвердил ссылку на вложение. Проверьте карточку.", 409)


def downloads(crm, card, download=None):
    file_ids(card)
    urls = [_file_url(crm, f) for f in [card["ufCrm7Letter"], *(card.get("ufCrm7Attach") or [])]]
    if download is None:
        download = urllib.request.build_opener(NoRedirect()).open
    files = []
    remaining = MAX_FILES_BYTES
    for i, url in enumerate(urls):
        try:
            with download(url, timeout=40) as r:
                if r.status != 200 or r.headers.get_content_type() in ("text/html", "application/json"):
                    raise LetterError("Портал не передал файл. Повторите проверку позже.", 502)
                length = r.headers.get("Content-Length")
                if length and int(length) > remaining:
                    raise LetterError("PDF и приложения вместе превышают 48 МБ.", 413)
                data = r.read(remaining + 1)
                if not data or (length and len(data) != int(length)):
                    raise LetterError("Файл из Б24 получен не полностью.", 502)
                if len(data) > remaining:
                    raise LetterError("PDF и приложения вместе превышают 48 МБ.", 413)
                remaining -= len(data)
                name = r.headers.get_filename() or ""
        except LetterError:
            raise
        except Exception:
            raise LetterError("Не удалось получить вложение из Б24. Письмо не отправлено.", 502) from None
        if i == 0:
            if not data.startswith(b"%PDF-"):
                raise LetterError("Б24 вернул файл вместо ожидаемого PDF. Проверьте карточку.", 409)
            if not name.lower().endswith(".pdf"):
                name = "Исх. № " + str(int(card["ufCrm7Outnum"])) + ".pdf"
        if (not name or len(name) > 255 or re.search(r'[\\/:*?"<>|\x00-\x1f]',name)
                or Path(name).suffix.lower()[1:] not in EXTENSIONS):
            raise LetterError("Проверьте формат и название файла в Б24.", 409)
        files.append((name, data))
    return files


def compose(sender, name, recipient, subject, body, files):
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = Address(display_name=text(name, 250, "Отправитель", line=True), addr_spec=address(sender))
    message["To"] = address(recipient)
    message["Subject"] = text(subject, 250, "Тема", line=True)
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="transtehcom.ru")
    message.set_content(text(body, 33000, "Текст письма"), charset="utf-8", cte="base64")
    for filename, data in files:
        kind = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        message.add_attachment(data, maintype=kind.split("/")[0], subtype=kind.split("/")[1],
                               filename=filename)
    return message


@contextmanager
def connection(sender, password):
    if not password:
        raise LetterError("Подключите рабочий ящик в Sellbird.", 409)
    client = None
    try:
        try:
            client = smtplib.SMTP_SSL("smtp.mail.ru", 465, timeout=40,
                                      local_hostname="localhost", context=ssl.create_default_context())
            client.login(sender, password)
        except smtplib.SMTPAuthenticationError:
            raise LetterError("VK WorkSpace отклонил вход. Проверьте пароль приложения для почты.", 409) from None
        except (OSError, ValueError):
            raise LetterError("Не удалось подключиться к почтовому серверу. Повторите позже.", 502) from None
        yield client
    finally:
        if client is not None:
            # A failed QUIT cannot undo acceptance of DATA.
            with suppress(Exception):
                client.quit()
            with suppress(Exception):
                client.close()


def submit(client, message):
    try:
        refused = client.send_message(message, from_addr=message["From"].addresses[0].addr_spec,
                                      to_addrs=[message["To"].addresses[0].addr_spec])
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        raise LetterError("Почтовый сервер отклонил письмо. Проверьте адрес и вложения.", 409) from None
    except Exception:
        raise Uncertain() from None
    if refused:
        raise LetterError("Сервер отклонил адрес получателя.", 409)

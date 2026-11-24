"""Проверка полноты почты VK Workspace через IMAP. Сохраняется только сводка."""
import argparse
import base64
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesHeaderParser
from email.utils import getaddresses, parsedate_to_datetime
import getpass
import hashlib
import imaplib
import json
import os
from pathlib import Path
import re
import ssl
import sys
import tempfile

from .common import DATA_DIR


ZONE = timezone(timedelta(hours=5))
MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
HEADERS = '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES SUBJECT FROM DATE)])'
SKIP = {b'\\noselect', b'\\trash', b'\\junk', b'\\drafts', b'\\all', b'\\flagged'}
NONWORK = {'trash', 'junk', 'spam', 'drafts', 'корзина', 'спам', 'черновики'}


def imap_date(day):
    return f'{day.day:02d}-{MONTHS[day.month-1]}-{day.year}'


def folder_info(line):
    match = re.fullmatch(rb'\(([^)]*)\)\s+(?:"(?:\\.|[^"])*"|NIL)\s+(.+)', line)
    if not match:
        raise ValueError('Не удалось прочитать список папок IMAP.')
    flags = set(match[1].lower().split())
    wire = match[2]
    raw = wire[1:-1] if wire.startswith(b'"') and wire.endswith(b'"') else wire

    def decode_fragment(m):
        part = m[1].replace(',', '/')
        return base64.b64decode(part + '=' * (-len(part) % 4)).decode('utf-16be') if part else '&'

    name = re.sub(r'&([A-Za-z0-9+,]*)-', decode_fragment, raw.decode('ascii')).casefold()
    return wire, bool(flags & SKIP or name in NONWORK), b'\\sent' in flags or name in {'sent', 'sent items', 'отправленные'}


@dataclass
class Message:
    message_id: str
    parent: str
    direction: str
    sent_at: datetime | None
    subject: str


def parse_header(raw, mailbox, sent_folder):
    headers = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    sender = {addr.casefold() for _, addr in getaddresses(headers.get_all('From', []))}
    is_out = sent_folder or mailbox.casefold() in sender
    parent = re.findall(r'<[^<>\s]+>', str(headers.get('In-Reply-To', '')))
    if not parent:
        parent = re.findall(r'<[^<>\s]+>', str(headers.get('References', '')))[-1:]
    try:
        stamp = parsedate_to_datetime(str(headers.get('Date', '')))
        stamp = stamp.astimezone(ZONE) if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        stamp = None
    return Message(str(headers.get('Message-ID', '')).strip(), parent[0] if len(parent) == 1 else '',
                   'out' if is_out else 'in', stamp, str(headers.get('Subject', '')))


def checked(result, action):
    status, data = result
    if status != 'OK':
        raise RuntimeError(f'Сервер не выполнил операцию «{action}».')
    return data


def read_headers(client, mailbox, start, end):
    messages, seen = [], set()
    folders_read = 0
    for line in checked(client.list(), 'список папок'):
        folder, skip, sent = folder_info(line)
        if skip:
            continue
        checked(client.select(folder, readonly=True), 'открыть папку для чтения')
        folders_read += 1
        found = checked(client.uid('SEARCH', None, 'SINCE', imap_date(start),
                                   'BEFORE', imap_date(end + timedelta(days=1))), 'поиск писем')
        uids = found[0].split()
        for pos in range(0, len(uids), 100):
            batch = b','.join(uids[pos:pos + 100])
            entries = checked(client.uid('FETCH', batch, HEADERS), 'прочитать заголовки')
            for item in entries:
                if not isinstance(item, tuple):
                    continue
                msg = parse_header(item[1], mailbox, sent)
                if msg.message_id:
                    if msg.message_id in seen:
                        continue
                    seen.add(msg.message_id)
                messages.append(msg)
    if not folders_read:
        raise ValueError('Не найдено доступных рабочих папок.')
    return folders_read, messages


def summary(messages, subject):
    incoming = {m.message_id: m for m in messages if m.direction == 'in' and m.message_id}
    pairs = {m.parent for m in messages if m.direction == 'out' and m.parent in incoming}
    counts = Counter(m.direction for m in messages)
    result = {'Входящих': counts['in'], 'Исходящих': counts['out'],
              'Входящих с подтверждённым ответом в выборке': len(pairs)}
    if subject:
        def base(value):
            return re.sub(r'^(?:(?:re|fw|fwd|ответ)\s*:\s*)+', '', value.strip(), flags=re.I).strip().casefold()

        result['Контрольная переписка'] = [
            {'Направление': 'Исходящее' if m.direction == 'out' else 'Входящее',
             'Время UTC+5': m.sent_at.isoformat(timespec='minutes') if m.sent_at else None,
             'Ответ на входящее из выборки': m.direction == 'out' and m.parent in incoming}
            for m in messages if base(m.subject) == base(subject)]
    return result


def save_report(mailbox, report):
    folder = Path(DATA_DIR) / 'mail-pilot'
    folder.mkdir(parents=True, exist_ok=True)
    identity = hashlib.sha256(mailbox.casefold().encode()).hexdigest()[:24]
    path = folder / f'{identity}.json'
    with tempfile.NamedTemporaryFile(dir=folder, mode='w', encoding='utf8', delete=False) as temp:
        json.dump(report, temp, ensure_ascii=False, indent=2)
    os.replace(temp.name, path)
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', type=int, default=7)
    args = parser.parse_args()
    if not 1 <= args.days <= 366:
        parser.error('Период — от 1 до 366 дней.')
    if not sys.stdin.isatty():
        parser.exit(1, 'Запустите проверку в локальном окне терминала.\n')
    mailbox = input('Рабочий адрес VK Workspace: ').strip()
    if mailbox.count('@') != 1 or any(c.isspace() for c in mailbox):
        parser.error('Укажите полный рабочий адрес.')
    subject = input('Тема контрольного письма (можно пропустить): ').strip()
    end = datetime.now(ZONE).date()
    start = end - timedelta(days=args.days - 1)
    try:
        with imaplib.IMAP4_SSL('imap.mail.ru', 993, ssl_context=ssl.create_default_context(), timeout=30) as client:
            client.login(mailbox, getpass.getpass('Пароль внешнего приложения (ввод скрыт): '))
            folders, messages = read_headers(client, mailbox, start, end)
        report = {'Период по дате помещения письма в папку': [start.isoformat(), end.isoformat()],
                  'Проверено папок': folders, **summary(messages, subject)}
        print(json.dumps(report, indent=2, ensure_ascii=False))
        print('Сводка сохранена:', save_report(mailbox, report))
    except imaplib.IMAP4.error:
        parser.exit(1, 'VK WorkSpace отклонил вход или команду IMAP. Проверьте адрес, пароль приложения и разрешение на IMAP.\n')
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f'Проверка не завершена: {exc}\n')


if __name__ == '__main__':
    main()

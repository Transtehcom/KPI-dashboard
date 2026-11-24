"""Read-only IMAP import. Only fetch the selected text MIME part, never its attachments."""
from email import policy
from email.parser import BytesHeaderParser
from email.message import Message
from email.utils import getaddresses
import hashlib
import re

from .anonymize import Pseudonymizer
from .gpt_office import _HTMLText
from .gpt_privacy import PrivacyContext
from .mail_pilot import checked, folder_info, imap_date, parse_header


HEADER_QUERY = '(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO REFERENCES SUBJECT FROM TO CC DATE)])'
TOKEN = re.compile(rb'\s*(\(|\)|"(?:\\.|[^"\\])*"|\{(\d+)\}\r\n|[^()\s]+)')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def structure(data):
    # imaplib returns literal strings separately from the surrounding response.
    raw = b' '.join(x[0] + b'\r\n' + x[1] if isinstance(x, tuple) else x for x in data if x)
    start = re.search(rb'\bBODYSTRUCTURE\s+(?=\()', raw, re.I)
    if not start:
        raise ValueError('Нет MIME-структуры письма')
    pos = start.end()
    stack = []
    while pos < len(raw):
        match = TOKEN.match(raw, pos)
        if not match:
            break
        tok = match[1]
        pos = match.end()
        if tok == b'(':
            stack.append([])
        elif tok == b')':
            value = stack.pop()
            if not stack:
                return value
            stack[-1].append(value)
        else:
            if match[2]:
                size = int(match[2])
                tok = raw[pos:pos+size]
                pos += size
            elif tok.startswith(b'"'):
                tok = re.sub(rb'\\(.)', rb'\1', tok[1:-1])
            stack[-1].append(tok.decode('ascii', 'replace'))
    raise ValueError('Неполная MIME-структура')


def text_parts(node, path=''):
    if not node:
        return
    if isinstance(node[0], list):
        parts = []
        for child in node:
            if not isinstance(child, list):
                break
            parts.append(child)
        # A multipart attachment may itself contain a text/plain part.
        disposition = node[len(parts)+2:len(parts)+3]
        if disposition and isinstance(disposition[0], list) and disposition[0][0].lower() == 'attachment':
            return
        for index, child in enumerate(parts, 1):
            yield from text_parts(child, f'{path}.{index}' if path else str(index))
        return
    if len(node) < 8 or node[0].lower() != 'text' or node[1].lower() not in ('plain','html'):
        return
    params = node[2] if isinstance(node[2], list) else []
    attrs = dict(zip((v.lower() for v in params[::2]), params[1::2]))
    disp = node[9] if len(node) > 9 else None
    if 'name' in attrs or (isinstance(disp, list) and disp[0].lower() == 'attachment'):
        return
    yield (node[1].lower(), path or '1', attrs.get('charset','utf-8'), node[5], int(node[6]))


def read_text(client, uid):
    tree = structure(checked(client.uid('FETCH', uid, '(BODYSTRUCTURE)'), 'структура письма'))
    choices = sorted(text_parts(tree), key=lambda p: p[0] != 'plain')
    if not choices:
        return '', 'нет текстовой части'
    kind, section, charset, encoding, size = choices[0]
    limit = 96000
    response = checked(client.uid('FETCH', uid, f'(BODY.PEEK[{section}]<0.{limit}>)'), 'текст письма')
    literal = next((x[1] for x in response if isinstance(x,tuple)), None)
    if literal is None and size:
        raise ValueError('Не получен текст письма')
    mime = Message()
    mime['Content-Transfer-Encoding'] = encoding
    mime.set_payload(literal or b'')
    decoded = mime.get_payload(decode=True)
    try:
        text = decoded.decode(charset, 'replace')
    except LookupError:
        text = decoded.decode('utf-8', 'replace')
    if kind == 'html':
        parser = _HTMLText()
        parser.feed(text)
        parser.close()
        text = ''.join(parser.parts)
    return text[:12000], 'текст сокращён' if size > limit or len(text) > 12000 else ''


def mask_content(subject, body, names, privacy):
    masker = Pseudonymizer()
    def clean(value):
        value = privacy.redact_secrets(value)
        value = re.sub(r'https?://[^\s<>"]+', '[ССЫЛКА]', value, flags=re.I)
        for name in sorted(set(names), key=len, reverse=True):
            if len(name.strip()) > 1:
                value = re.sub(re.escape(name.strip()), '[УЧАСТНИК]', value, flags=re.I)
        return masker.mask(value) if value.strip() else ''
    return clean(subject), clean(body)


def messages(client, mailbox, since, known, config):
    privacy = PrivacyContext()
    privacy.config_secrets(config)
    employee_names = [e['name'] for e in config.get('employees',[]) if e.get('name')]
    for line in checked(client.list(), 'список папок'):
        folder, skip, sent = folder_info(line)
        if skip:
            continue
        checked(client.select(folder, readonly=True), 'чтение папки')
        ids = checked(client.uid('SEARCH', None, 'SINCE', imap_date(since)), 'поиск писем')[0].split()
        for start in range(0, len(ids), 50):
            group = b','.join(ids[start:start+50])
            fetched = checked(client.uid('FETCH', group, HEADER_QUERY), 'заголовки')
            for index,item in enumerate(fetched):
                if not isinstance(item, tuple):
                    continue
                metadata, raw = item
                tail = fetched[index+1] if index+1<len(fetched) else None
                uid_match = re.search(rb'\bUID\s+(\d+)', metadata + (tail if isinstance(tail,bytes) else b''), re.I)
                if not uid_match:
                    raise ValueError('Заголовок без UID')
                uid = uid_match[1]
                msg = parse_header(raw, mailbox, sent)
                key = digest(msg.message_id) if msg.message_id else hashlib.sha256(b'headers\0'+raw).hexdigest()
                if key in known:
                    continue
                headers = BytesHeaderParser(policy=policy.default).parsebytes(raw)
                refs = re.findall(r'<[^<>\s]+>', str(headers.get('References','')))
                names = [n for n, _ in getaddresses([str(headers.get(k,'')) for k in ('From','To','Cc')]) if n]
                body, note = read_text(client, uid)
                title, body = mask_content(msg.subject, body, names + employee_names, privacy)
                yield {'id':key, 'parent':digest(msg.parent) if msg.parent else '',
                       'refs':[digest(ref) for ref in refs], 'direction':msg.direction,
                       'stamp':msg.sent_at.isoformat(timespec='seconds') if msg.sent_at else '',
                       'subject':title, 'body':body, 'note':note}
                known.add(key)

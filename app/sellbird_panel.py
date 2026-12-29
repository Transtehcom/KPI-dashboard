"""Mount the local Sellbird UI under the KPI origin, using the employee’s existing KPI session."""
import http.client
import sqlite3
import json
from contextlib import closing
import re
from urllib.parse import unquote
from pathlib import Path

from .sellbird_session import PanelUnavailable
from . import sellbird_profiles, mail_credentials, workmail

from . import section_access, sellbird_desk, sellbird_registration, sellbird_delivery

PREFIX = "/sellbird"
COMPOSE_FORM = Path(__file__).with_name("sellbird_compose.html")
LETTER_DESK = Path(__file__).with_name("sellbird_letters.html")
LETTER_ASSETS = Path(__file__).resolve().parents[1] / "web" / "assets"
AUTH_SCRIPT = Path(__file__).with_name("sellbird_auth.js")
PANEL_SCRIPT = Path(__file__).with_name("sellbird_summary.js")
PUBLIC_ORIGIN = "https://kpi.transtehcom.ru"
STATIC_REFS = re.compile(rb"""(?P<quote>["'`(])/(?=static/)""")
PANEL_PAGE = re.compile(r"/sellbird(?:/[a-f0-9]{32})?/?")

# Static UI expressions only. Never run these substitutions on API payloads or user input.
APP_CAPTIONS = (
    ("case 'outbox_edited': return 'You edited a draft'", "case 'outbox_edited': return 'Вы отредактировали черновик'"),
    ("<h2>What ' + escHtml(agentName()) + ' did here</h2>", "<h2>История действий</h2>"),
    ("title.textContent = 'What ' + agentName() + ' did'", "title.textContent = 'История действий'"),
    ('class="desk-edit-body" aria-label="Email"', 'class="desk-edit-body" aria-label="Текст письма"'),
    (">Review ' + plural(c.proposed, 'signal', 'signals')", ">Проверить признаки: ' + Number(c.proposed)"),
    ("Sending mode and keys", "Отправка писем"),
    ("Approval or autopilot, your email provider, and the keys for checking addresses",
     "Личный ящик и согласование писем в KPI"),
    ("Opened the dashboard in its browser pane", "Панель открыта в браузере"),
    ("(' + e.times + ' times)", "(всего: ' + e.times + ')"),
    ("name + (n > 0 ? ', ' + n + ' waiting' : '')", "window.sellbirdRu.translate(name) + (n > 0 ? ', ожидают: ' + n : '')"),
    ("plural(sig.proposed, 'signal', 'signals') + ' to confirm'", "'Признаков на проверке: ' + Number(sig.proposed)"),
    ("function sourceName(key) {", "function sourceName(key) { if (key === 'cold_email') return 'Первичное письмо';"),
    ("const SOURCE_LABELS = {", "const SOURCE_LABELS = { manual: 'Вручную',"),
    ("'score ' + escHtml(String(p.score))", "'оценка ' + escHtml(String(p.score))"),
    ("relTime(p.created_at)].filter", "window.sellbirdRu.translate(relTime(p.created_at))].filter"),
    ("rows.length + ' of ' + _prospects.length + ' people'", "'Контактов: ' + rows.length + ' из ' + _prospects.length"),
    ("Up from none in the ' + days + ' days before", "За предыдущие ' + days + ' дн. было 0"),
    ("None in the ' + days + ' days before either", "За предыдущие ' + days + ' дн. тоже 0"),
    ("'% of ' + escHtml(f[i - 1].label.toLowerCase())", "'% от предыдущего этапа'"),
    ("% of the step before", "% от предыдущего этапа"),
)


def mounted_content(path, data, prefix, *, drafts_only=False, registration=False,delivery=False):
    if path == "/" or path in ("/static/auth.js", "/static/app.js", "/static/app.css", "/static/ru.js"):
        data = STATIC_REFS.sub(lambda m: m["quote"] + prefix.encode() + b"/", data)
    if path == "/":
        data = data.replace(b'<html lang="en">', b'<html lang="ru">', 1)
        # The standalone panel's owner-token form has no place in a KPI session.
        data = re.sub(rb'<div id="lock-screen".*?(?=<div class="frame" id="frame">)', b"", data, count=1, flags=re.S)
        settings = ('<div id="settings" class="section"><div class="section-head"><div>'
                    '<h1 tabindex="-1">Отправка писем</h1>'
                    '<p>Рабочий ящик и разрешение на отправку назначает администратор в карточке сотрудника KPI.</p>'
                    '</div></div><div class="card"><h2>Личный ящик</h2>'
                    '<p id="personal-settings" translate="no"></p>'
                    '<p>Проверьте письмо в разделе «Исходящие» и согласуйте его перед отправкой.</p>'
                    '<a class="btn btn-primary" href="#outbox">Открыть исходящие</a></div></div>')
        if delivery:
            settings = ('<div id="settings" class="section" translate="no"><div class="section-head"><div>'
                        '<h1 tabindex="-1">Мой ящик</h1><p>Рабочий адрес из Б24 · VK WorkSpace</p></div></div>'
                        '<div class="card"><p id="personal-settings"></p>'
                        '<button type="button" class="btn btn-primary" data-sbl-open="mailbox">Настроить ящик</button>'
                        '<a class="btn" href="#outbox">Открыть исходящие</a></div></div>')
        data = re.sub(rb'<div id="settings" class="section">.*?(?=<!-- Controls -->)', settings.encode(),
                      data, count=1, flags=re.S)
        # The dashboard caches public assets for a day. Keep open workspaces on matching files.
        def asset(ext):
            name = "sellbird-letters." + ext
            stat = (LETTER_ASSETS / name).stat()
            return f"/assets/{name}?v={stat.st_mtime_ns}-{stat.st_size}"

        editor = (f'<link rel="stylesheet" href="{asset("css")}">'
                  f'<script defer src="{asset("js")}"></script></head>')
        data = data.replace(b"</head>", editor.encode(), 1)
        form = LETTER_DESK.read_bytes() + COMPOSE_FORM.read_bytes()
        if registration:
            form = form.replace(b'id="personal-draft"',b'id="personal-draft" data-register="1"',1)
            form = form.replace(b'id="sbl"',b'id="sbl" data-register="1"',1)
            form = form.replace("Один получатель на черновик".encode(),"Одно письмо — одна карточка Б24".encode())
            if delivery:
                form=form.replace(b'data-register="1"',b'data-register="1" data-delivery="1"')
                form=form.replace("Отправка отключена.".encode(),"Отправка только после проверки и подтверждения.".encode())
                form=form.replace("Письма клиентам не отправляются.".encode(),
                                  "Отметьте готовые письма для проверки перед отправкой.".encode())
        if drafts_only:
            form = re.sub(rb'<button [^>]*id="personal-dispatch"[^>]*>.*?</button>', b"", form)
            data = data.replace(b'<h1 tabindex="-1">Your agent</h1>',
                                '<h1 tabindex="-1">Подготовка писем</h1>'.encode(), 1)
            data = re.sub(rb"<p>Your coding agent works Sellbird for you through its own key\..*?</p>",
                          b"", data, count=1)
            data = data.replace(b'id="control-label">Stopped', 'id="control-label">Рассылки выключены'.encode())
            data = data.replace(b"Start and stop Sellbird's heartbeat loop, and watch what it is doing.",
                                "В личном кабинете доступна подготовка черновиков.".encode())
            data = data.replace(b"No logs yet. Start Sellbird to see activity.",
                                "Событий рассылки пока нет.".encode())
            data = data.replace(b'<span class="lbl">Your agent</span>',
                                '<span class="lbl">Проверяем Codex…</span>'.encode(), 1)
            form = (b'<p hidden id="kpi-drafts-only"></p>' if delivery else
                    '<p hidden id="kpi-drafts-only">Только черновики. Отправка отключена.</p>'.encode()) + form
            data = data.replace("Проверьте письмо в разделе «Исходящие» и согласуйте его перед отправкой.".encode(),
                                "Сохранённые письма доступны в разделе «Исходящие».".encode())
            data = data.replace(b"Emails waiting for you. Read one, decide, move on.",
                                "Только черновики. Отправка отключена.".encode())
            if registration:
                data=data.replace("Только черновики. Отправка отключена.".encode(),
                                  "Новые письма регистрируются в Б24. Отправка отключена.".encode())
            if delivery:
                data=data.replace("Отправка отключена.".encode(),"Отправка только после подтверждения.".encode())
        data = data.replace(b'<div id="outbox-banner">', form + b'<div id="outbox-banner">', 1)
        marker = b'<div id="conversations" class="section">'
        inbox = '<details class="sec" id="personal-inbox"><summary>Письма из моей рабочей почты</summary><div translate="no"></div></details>'
        data = data.replace(marker, marker + inbox.encode(), 1)
    if path == "/static/app.js":
        # A partial page can omit the open draft. Guard before Sellbird replaces the list.
        data = data.replace(b"_desk.items = pending;", b"if (!kpiUpdateDeskItems(pending)) return false;", 1)
        # Install the adapters before the first tab loads, including direct #settings links.
        init = b"document.body.classList.add('first-load');"
        data = data.replace(init, PANEL_SCRIPT.read_bytes() + b"\n" + init, 1)
        # Both failed reads normally resolve to undefined, just like a successful refresh.
        data = re.sub(rb"(if \(!data\) \{ desk\.innerHTML = offlineState\(\); list\.innerHTML = ''; )return;"
                      rb"(\s*}\s*if \(data\.error\) \{[^}]*?list\.innerHTML = '';\s*)return;",
                      rb"if ((!data || data.error) && _desk.editing) return false;\n  \1return false;\2return false;",
                      data, count=1)
        pending = "Черновиков" if drafts_only else "На согласовании"
        data = data.replace(b"stats.outbox_pending + ' to approve'", f"'{pending}: ' + stats.outbox_pending".encode())
        data = data.replace(b"stats.needs_human + ' handed to you'", "'Передано вам: ' + stats.needs_human".encode())
        data = re.sub(rb"setAnswer\('prospects', toneBadge\([^;]+?'People'\);",
                      b"kpiContactsAnswer(data.length, companies, talking);", data, count=1)
        data = re.sub(rb"setAnswer\('calendar', toneBadge\([^;]+?'Calendar'\);",
                      b"kpiCalendarAnswer(_calView, meetings, scheduled, waiting);", data, count=1)
        for original, caption in APP_CAPTIONS:
            data = data.replace(original.encode(), caption.encode())
        notice = ("Для отправки отметьте готовые письма в разделе «Оформление в Б24»." if delivery else
                  "Новые письма регистрируются в Б24. Отправка отключена." if registration else
                  "Только черновики. Отправка отключена." if drafts_only else
                  "Перед отправкой согласуйте письмо в разделе «Исходящие».")
        data = data.replace(b"Nothing sends until you approve it, unless you turned on autopilot.", notice.encode())
        if drafts_only:
            # The personal panel has no campaign loop. Keep the actual engine flag intact.
            for old, new in (("headerText.textContent = running ? 'Running' : 'Stopped';",
                              "headerText.textContent = running ? 'Running' : 'Только черновики';"),
                             ("label.textContent = running ? 'Running' : 'Stopped';",
                              "label.textContent = running ? 'Running' : 'Рассылки выключены';"),
                             ("Sellbird is stopped. Open the engine controls.",
                              "Личный кабинет работает в режиме черновиков."),
                             ("Sellbird wakes every few minutes, does what needs doing, and sleeps.",
                              "Подготовка писем доступна в исходящих. Автоотправка отключена.")):
                data = data.replace(old.encode(), new.encode())
            data = data.replace(b"engine ? (running ? 'Running' : 'Stopped') : ''",
                                "engine ? (running ? 'Работает' : 'Рассылки выключены') : ''".encode())
            data = data.replace(b"return raw || 'today';", b"return raw || 'outbox';", 1)
            data = data.replace(b"pill: 'Waiting for you'", "pill: 'Мои черновики'".encode(), 1)
            data = data.replace(b"(st.outbox_pending || 0) + (st.needs_human || 0) + (st.social_waiting || 0)",
                                b"st.outbox_pending || 0")
            data = data.replace(b"card('outbox', 'Waiting on you', waiting, '', waitNote)",
                                "card('outbox', 'Мои черновики', stats.outbox_pending || 0, '', 'Открыть исходящие')".encode())
            data = data.replace(b"<kbd>A</kbd> approve, <kbd>E</kbd> edit, <kbd>R</kbd> skip.",
                                "<kbd>E</kbd> редактировать.".encode())
            data = data.replace(b"else if (k === 'a' && cur) { e.preventDefault(); outboxAct(cur.id, 'approve'); }", b"")
            data = data.replace(b"else if (k === 'r' && cur) { e.preventDefault(); outboxAct(cur.id, 'reject'); }", b"")
            data = data.replace(b"Nothing to review", "Черновиков пока нет".encode())
            data = data.replace(b"Autopilot is on, so Sellbird sends on its own. Anything it holds for you shows up here.",
                                "Черновики появятся здесь после сохранения.".encode())
            data = data.replace(b"Every draft Sellbird writes lands here first. Approve one and it sends on schedule.",
                                "Черновики появятся здесь после сохранения.".encode())
    if path == "/static/app.css" and drafts_only:
        data += b"""
#kpi-codex-box {padding: 16px; margin: 0 0 16px; border: 1px solid currentColor; border-radius: 12px;}
#kpi-codex-box[hidden], #kpi-proposal[hidden] {display: none !important;}
#kpi-codex-box .form-input {width: 100%; margin-top: 6px;}
#kpi-codex-status {margin: 8px 0; display: block; font-size: 13px;}
#kpi-proposal {margin-top: 12px; padding-top: 8px; border-top: 1px solid currentColor;}
#kpi-proposed-text {white-space: pre-wrap; overflow-wrap: anywhere;}
#header-dot.stopped, #control-dot.stopped {background: #6678b5;}
#control-label.stopped {color: inherit;}
#outbox-banner, #today-needs, #outbox .only-you, #outbox-actions,
#events-test, #btn-start, button[onclick^="openInGmail"], button[onclick^="limitsToggle"],
button[onclick^="socialAct"][onclick*="approve"], button[onclick^="textAct"][onclick*="approve"],
button[onclick^="inboxAction"][onclick*="resume"], button[onclick^="setSendingMode"] {
  display: none !important;
}
"""
    if path == "/static/auth.js":
        return AUTH_SCRIPT.read_bytes()
    return data


def panel_error(handler, url, message, status=502):
    if handler.command == "GET" and PANEL_PAGE.fullmatch(url.path) and "text/html" in handler.headers.get("Accept", ""):
        data = ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Sellbird</title>'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                f'<main><h1>Sellbird</h1><p>{message}</p><p><a href="/sellbird/">Повторить</a></p>'
                '<a href="/">Вернуться в KPI</a></main></html>').encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        return handler.wfile.write(data)
    body = {"error": message, "message": message}
    if status == 403:
        body["code"] = "kpi_session_changed"
    return handler.send_json(body, status)


def serve(handler, url):
    local_port = handler.server.server_address[1]
    mode = handler.app.config.get("mode", "demo")
    if mode not in ("live", "demo"):
        return handler.send_json({"error": "Sellbird не настроен"}, 502)
    origins = { f"http://127.0.0.1:{local_port}", f"http://localhost:{local_port}"}
    if mode == "live":
        origins.update((PUBLIC_ORIGIN, PUBLIC_ORIGIN + ":8443"))
    elif handler.server.server_address[0] != "127.0.0.1" or handler.client_address[0] != "127.0.0.1":
        return handler.send_json({"error": "Демонстрационная панель доступна локально"}, 403)
    host = handler.headers.get_all("Host") or []
    # Browsers omit :443 from Origin even when a proxy retained it in Host.
    if mode == "live" and host == [PUBLIC_ORIGIN.split("//", 1)[1] + ":443"]:
        host = [PUBLIC_ORIGIN.split("//", 1)[1]]
    valid_origins = {origin for origin in origins if host == [origin.split("//", 1)[1]]}
    origins_sent = handler.headers.get_all("Origin") or []
    if (not valid_origins or (origins_sent and (len(origins_sent) != 1 or origins_sent[0] not in valid_origins))
            or handler.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")
            or (handler.command != "GET" and not origins_sent)):
        # A browser navigating to the public entry may have come through the other KPI port.
        # Restart at the fixed dashboard URL before reading any session or private path.
        if (mode == "live" and handler.command == "GET" and url.path in (PREFIX, PREFIX + "/")
                and not (url.params or url.query or url.fragment) and valid_origins
                and host[0] in ("kpi.transtehcom.ru", "kpi.transtehcom.ru:8443")
                and handler.headers.get("Sec-Fetch-Mode") == "navigate"
                and handler.headers.get("Sec-Fetch-Dest") == "document"
                and (not origins_sent or origins_sent in ([PUBLIC_ORIGIN], [PUBLIC_ORIGIN + ":8443"], ["null"]))):
            handler.send_response(303)
            handler.send_header("Location", PUBLIC_ORIGIN + "/#sellbird")
            handler.send_header("Cache-Control", "no-store")
            handler.send_header("Referrer-Policy", "no-referrer")
            handler.end_headers()
            return
        return handler.send_json({"error": "Недопустимый источник запроса"}, 403)
    try:
        with handler.app.lock:
            me = handler.app.session_user(handler.token())
            allowed = me and (me.get("role") == "manager" or
                              "sellbird" in section_access.visible(handler.app.con, me.get("department")))
            if allowed:
                key = sellbird_profiles.workspace_key(handler.app.con, me["login"])
    except PanelUnavailable:
        return panel_error(handler, url, "Не удалось определить личный кабинет. Обратитесь к администратору KPI.")
    if not me:
        if handler.command == "GET" and PANEL_PAGE.fullmatch(url.path):
            handler.send_response(303)
            handler.send_header("Location", "/#sellbird")
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            return
        return handler.send_json({"error": "Требуется вход в KPI"}, 401)
    if not allowed:
        return panel_error(handler, url, "Нет доступа к Sellbird", 403)

    prefix = PREFIX + "/" + key
    if url.path in (PREFIX, PREFIX + "/", prefix) and handler.command == "GET":
        handler.send_response(303)
        handler.send_header("Location", prefix + "/")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        return
    if not url.path.startswith(prefix + "/"):
        return panel_error(handler, url, "Нет доступа к кабинету", 403)
    clients = getattr(handler.app,"sellbird_clients",None)
    pilot = mode=="demo" and clients is not None
    panel = sellbird_profiles.personal_panel("pilot" if pilot else mode, key)
    path = url.path[len(prefix):]
    decoded = unquote(path)
    if (url.params or "\\" in decoded or "%" in decoded or "//" in decoded or
            any(part in (".", "..") for part in decoded.split("/")) or
            not (path == "/" or path.startswith(("/api/", "/static/")))):
        return handler.send_json({"error": "Путь не найден"}, 404)
    route = decoded.rstrip("/")
    if route!=path and path.startswith("/api/"):
        return handler.send_json({"error":"Проверьте адрес."},400)
    if clients is not None:
        if path in ("/api/directory/page","/api/directory/find","/api/kpi-letters/crm-companies",
                    "/api/kpi-letters/crm-contacts","/api/kpi-letters/crm-new"):
            return clients.directory_api(handler,key,me,path,url)
    if pilot:
        if handler.command!="GET" and not (
                path=="/api/personal/draft" or re.fullmatch(r"/api/outbox/[A-Za-z0-9_-]+/edit",path) or
                re.fullmatch(r"/api/kpi-letters/(library|template-save|template-remove|directory|pending|one|preview|create|update)",path)):
            return handler.send_json({"error":"Тестовый кабинет. Доступны только черновики."},403)
    if route == "/api/personal/letterbook":
        return handler.send_json({"error":"Внутренний маршрут кабинета."},403)
    registration=sellbird_registration.enabled(handler.app.config)
    delivery=bool(sellbird_delivery.enabled(handler.app.config) and
                  getattr(getattr(handler.app,"sellbird_registration",None),"delivery",None))
    single=registration and path=="/api/personal/draft"
    edit=re.fullmatch(r"/api/outbox/([A-Za-z0-9_-]+)/edit",route)
    if registration and edit and handler.command!="GET":
        queue=getattr(handler.app,"sellbird_registration",None)
        if queue is None or queue.protected(key,edit[1]):
            return handler.send_json({"error":"Письмо передано на регистрацию. Перейдите к карточке Б24."},409)
    if path.startswith("/api/kpi-letters/") or single:
        try:
            length = int(handler.headers.get("Content-Length",0))
        except ValueError:
            length = -1
        if handler.headers.get("Transfer-Encoding"):
            return handler.send_json({"error":"Проверьте формат запроса."},400)
        action="register-single" if single else path[len("/api/kpi-letters/"):]
        return sellbird_desk.handle(handler,url,panel,key,me,action,length)
    # Going live must not, by itself, enable dispatch, approvals or campaign actions.
    drafts_only = registration or handler.app.config.get("sellbird_drafts_only", mode == "live") is not False
    suggest = path == "/api/personal/suggest" and mode == "live" and handler.command == "POST"
    if drafts_only and handler.command != "GET" and not (
            handler.command == "POST" and (path == "/api/personal/draft" or suggest or
                                           re.fullmatch(r"/api/outbox/[A-Za-z0-9_-]+/edit", path))):
        return handler.send_json({"error": "Только черновики. Отправка отключена."}, 403)
    if handler.command != "GET" and (decoded.startswith("/api/inboxes/connect/")
            or route in ("/api/inboxes/main/connect", "/api/settings/env", "/api/trulyinbox/connect", "/api/trulyinbox/other")):
        return handler.send_json({"error": "Рабочий ящик назначается в карточке сотрудника"}, 403)
    if decoded.startswith("/api/pane/"):
        return handler.send_json({"error": "Сессией управляет KPI"}, 403)
    try:
        size = int(handler.headers.get("Content-Length", 0))
    except ValueError:
        size = -1
    if not 0 <= size <= 8 * 1024 * 1024 or handler.headers.get("Transfer-Encoding"):
        return handler.send_json({"error": "Недопустимый размер запроса"}, 413)
    headers = {key: handler.headers[key] for key in ("Content-Type", "Accept", "Sec-Fetch-Site")
               if key in handler.headers}
    if path == "/api/personal/account" and handler.command == "GET":
        if delivery:
            return handler.send_json({"name":me.get("name",me["login"]),"delivery":True})
        with handler.app.lock:
            return handler.send_json(sellbird_profiles.sender_for(handler.app, me))
    if path == "/api/personal/inbox" and handler.command == "GET":
        with handler.app.lock:
            owner = mail_credentials.binding_for(handler.app.con, me["login"])
            if not owner:
                return handler.send_json({"messages": []})
            if not sellbird_profiles.pilot_accounts_ready(handler.app, me["login"]):
                return handler.send_json({"error": "Смените стандартные пароли перед просмотром рабочей почты."}, 403)
            archive = workmail.archive_path(handler.app.config, owner)
            if not archive.is_file():
                return handler.send_json({"messages": []})
            with closing(sqlite3.connect(archive.as_uri() + "?mode=ro", uri=True)) as db:
                rows = db.execute("""SELECT payload FROM messages
                    WHERE json_extract(payload,'$.direction')='in'
                    ORDER BY json_extract(payload,'$.stamp') DESC LIMIT 50""")
                messages = [json.loads(row[0]) for row in rows]
            return handler.send_json({"messages": [{k:m.get(k,"") for k in ("stamp","subject","body")} for m in messages]})
    deliver = path == "/api/personal/dispatch" or re.fullmatch(r"/api/outbox/(?:approve-all|[^/]+/approve)", path)
    if handler.command == "POST" and deliver:
        try:
            with handler.app.lock:
                sender = sellbird_profiles.sender_for(handler.app, me, password=True)
            if not sender["address"]:
                raise PermissionError("Администратор должен разрешить отправку с рабочего ящика сотрудника.")
            headers["X-KPI-Transport"] = sellbird_profiles.transport_header(sender)
        except (OSError, RuntimeError) as exc:
            message = str(exc) if isinstance(exc, PermissionError) else "Пароль рабочего ящика недоступен."
            return handler.send_json({"error": message, "message": message}, 403)
    if suggest and (not 0 < size <= 16384 or url.query or
                    handler.headers.get("Content-Type","").split(";",1)[0].strip().lower() != "application/json"):
        return handler.send_json({"error": "Проверьте описание письма."}, 400)
    body = handler.rfile.read(size) if size else None
    if suggest:
        try:
            from .sellbird_writer import prompt
            prompt(json.loads(body))
        except (ValueError,TypeError):
            return handler.send_json({"error":"Проверьте задание. Уберите адреса, телефоны и секреты."},400)
    if handler.command != "GET" and route == "/api/sending-mode":
        try:
            if json.loads(body or b"{}") != {"mode": "approval"}:
                raise ValueError
        except ValueError:
            return handler.send_json({"error": "Для отправки из KPI требуется согласование письма."}, 403)
    target = path + ("?" + url.query if url.query else "")
    api = path.startswith("/api/")
    try:
        for attempt in range(2):
            conn, instance = panel.connect()
            try:
                if origins_sent:
                    headers["Origin"] = f"http://127.0.0.1:{panel.port}"
                if api:
                    credential = panel.credential(conn, instance)
                    headers["Authorization"] = "Bearer " + credential
                conn.request(handler.command, target, body, headers)
                res = conn.getresponse()
                data = res.read()
            finally:
                conn.close()
            if not api or res.status != 401:
                break
            panel.invalidate(credential)
            if handler.command != "GET" or attempt:
                raise PanelUnavailable
        if suggest:
            with handler.app.lock:
                current = handler.app.session_user(handler.token())
                if (not current or current.get("login")!=me["login"] or
                        (current.get("role")!="manager" and
                         "sellbird" not in section_access.visible(handler.app.con,current.get("department"))) or
                        sellbird_profiles.workspace_key(handler.app.con,current["login"])!=key):
                    return handler.send_json({"error":"Доступ к кабинету изменился.","code":"kpi_session_changed"},403)
        if res.status >= 500:
            raise PanelUnavailable
        if res.status == 200:
            data = mounted_content(path, data, prefix, drafts_only=drafts_only,registration=registration,delivery=delivery)
            if clients is not None:
                from .sellbird_clients import mount_directory
                data=mount_directory(path,data,pilot=pilot)
    except (PanelUnavailable, OSError, ValueError, KeyError, http.client.HTTPException):
        return panel_error(handler, url, "Панель Sellbird временно недоступна. Повторите попытку позже.")
    handler.send_response(res.status)
    for name in ("Content-Type", "Content-Disposition", "Content-Security-Policy", "X-Content-Type-Options",
                 "X-Frame-Options", "Cross-Origin-Opener-Policy", "Cross-Origin-Resource-Policy",
                 "Referrer-Policy"):
        if res.getheader(name):
            handler.send_header(name, res.getheader(name))
    handler.send_header("Cache-Control", "no-store")
    if path.startswith("/static/") and res.status == 200:
        data = handler.encode_body(data)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)

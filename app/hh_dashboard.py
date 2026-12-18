"""Employer statistics inside Personnel. Configuration is shared, grants are not."""
from dataclasses import dataclass
import datetime as dt
import hashlib
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import hh_connector as hh, hh_settings, personnel

PREFIX = "/api/personnel/hh/"
CALLBACK = urlsplit(hh.CALLBACK)
PUBLIC = "https://" + CALLBACK.netloc


def identity(handler):
    token = handler.token()
    return hashlib.sha256(token.encode()).hexdigest() if token else None


def manager(handler):
    app = handler.app
    with app.lock:
        if (app.session_user(handler.token()) or {}).get("role") != "manager":
            raise hh.HhError("Подключение доступно только администратору.", 403)


@dataclass
class Login:
    client: hh.HhSession
    used: float
    notice: str = ""
    state: str = ""


class PersonnelHH:
    """A bounded map keyed by the exact login. Network calls never take the database lock."""
    def __init__(self, *, local_origin=None, clock=time.monotonic):
        self.local = local_origin
        self.clock = clock
        self.lock = threading.RLock()
        self.users = {}
        self.warning = ""
        try:
            self.template = hh_settings.load()
        except (OSError, ValueError, hh.HhError):
            self.template = None
            self.warning = "Не удалось открыть сохранённые настройки. Введите их заново."

    def _expire(self):
        stale = [k for k, user in self.users.items() if user.used + 7200 <= self.clock()]
        for key in stale:
            self.users.pop(key, None)

    def clear(self, owner):
        with self.lock:
            self.users.pop(owner, None)

    def status(self, owner, *, take_notice=False):
        with self.lock:
            self._expire()
            u = self.users.get(owner)
            notice = u.notice if u else ""
            if take_notice and u:
                u.notice = ""
            configured = self.template is not None
        return dict(configured=configured, demo=False, trial=bool(self.local),
                    connected=bool(u and u.client.status(owner)["connected"]),
                    notice=notice or self.warning)

    def settings(self, owner, data):
        with self.lock:
            if data is None:
                hh_settings.forget()
                self.template = None
            else:
                if set(data) != {"contact","client","secret","remember"} or type(data["remember"]) is not bool:
                    raise hh.HhError("Проверьте поля настроек.")
                if self.template:
                    raise hh.HhError("Приложение уже настроено. Обновите страницу.", 409)
                self.template = hh_settings.connect([data[k] for k in ("contact","client","secret")],
                                                    remember=data["remember"])
            self.users.clear()
            self.warning = ""
            return self.status(owner)

    def begin(self, owner):
        with self.lock:
            self._expire()
            if not self.template:
                raise hh.HhError("Сначала укажите данные приложения hh.ru.", 409)
            if owner not in self.users and len(self.users) >= 64:
                raise hh.HhError("Слишком много одновременных подключений.", 429)
            user = Login(self.template.new_login(), self.clock())
            url = user.client.begin(owner)
            user.state = parse_qs(urlsplit(url).query)["state"][0]
            self.users[owner] = user
            return {"url":url}

    def stage_return(self, state, code):
        # The local test relay does not receive session cookies.
        with self.lock:
            self._expire()
            user = next((u for u in self.users.values() if u.state == state and state), None)
        if not user or not self.local:
            raise hh.HhError("Повторите вход с этой вкладки.", 403)
        return user.client.stage_return(state, code)

    def session(self, owner):
        with self.lock:
            self._expire()
            user = self.users.get(owner)
            if not user:
                raise hh.HhError("Войдите как работодатель.", 403)
            user.used = self.clock()
            return user

    def callback(self, handler, *, ticket):
        target = urlsplit(handler.path)
        host = urlsplit(self.local).netloc if self.local else CALLBACK.netloc
        if (ticket != bool(self.local) or handler.headers.get_all("Host") != [host] or
                len(target.query)>6000 or target.netloc or target.scheme or target.fragment):
            return handler.send_json({"error":"Адрес возврата недоступен."},403)
        owner = identity(handler)
        try:
            manager(handler)
            user = self.session(owner)
        except hh.HhError:
            return handler.send_json({"error":"Начните подключение в той же вкладке «Персонала»."},403)
        try:
            args = parse_qs(target.query, strict_parsing=True, keep_blank_values=True, max_num_fields=10)
            if any(len(v)!=1 for v in args.values()) or "error" in args:
                raise hh.HhError("Подключение не подтверждено. Повторите вход.")
            if ticket:
                if set(args) != {"ticket"}:
                    raise ValueError
                user.client.redeem_return(owner, args["ticket"][0])
            else:
                user.client.finish(owner, args.get("state",[""])[0], args.get("code",[""])[0])
            manager(handler)
            user.state = ""
            user.notice = "Работодатель подтверждён. Загрузите показатели для проверки."
        except (ValueError, hh.HhError) as err:
            user.notice = str(err) if isinstance(err,hh.HhError) else "Проверьте адрес возврата."
        handler.send_response(303)
        handler.send_header("Location","/#personnel")
        handler.send_header("Cache-Control","no-store")
        handler.send_header("Referrer-Policy","no-referrer")
        handler.send_header("Content-Length","0")
        handler.end_headers()

    def api(self, handler, method, path, query):
        from .server import JsonResponse
        try:
            return JsonResponse(self._api(handler, method, path.removeprefix(PREFIX), query))
        except hh.HhError as exc:
            return JsonResponse({"error":str(exc)}, 403 if exc.status == 401 else exc.status)
        except personnel.Conflict as exc:
            return JsonResponse({"error":str(exc)},409)
        except (ValueError, OSError):
            return JsonResponse({"error":"Не удалось проверить данные или сохранить настройки. Проверьте поля."},400)

    def _api(self, handler, method, action, query):
        app = handler.app
        manager(handler)
        owner = identity(handler)
        if query or action not in ("status","configure","forget","begin","disconnect","preview","save"):
            raise hh.HhError("Неизвестный запрос.",404)
        if action == "status" and method == "GET":
            return self.status(owner)
        if method != "POST" or action == "status":
            raise hh.HhError("Метод недоступен.",405)
        body = handler.body()
        allowed = [self.local] if self.local else [PUBLIC, PUBLIC+":8443"]
        origins = handler.headers.get_all("Origin",[])
        if (len(origins)!=1 or origins[0] not in allowed or
                handler.headers.get_all("Host") != [urlsplit(origins[0]).netloc]):
            raise hh.HhError("Откройте «Персонал» в окне дашборда.",403)
        manager(handler)
        if action == "configure":
            return self.settings(owner, body)
        if action != "save" and body:
            raise hh.HhError("Лишние данные в запросе.")
        if action == "forget":
            return self.settings(owner, None)
        if action == "begin":
            return self.begin(owner)
        if action == "disconnect":
            self.clear(owner)
            return self.status(owner)
        user = self.session(owner)
        if action == "preview":
            with app.lock:
                version = personnel.version(app.con)
            data = user.client.preview(owner, version)
            manager(handler)
            if self.session(owner) is not user:
                raise hh.HhError("Сеанс подключения изменился.",409)
            if data["rows"]:
                personnel.normalize({"title":"Снимок","rows":data["rows"],"summary":data["summary"]})
            return data
        if set(body)!={"key"} or not isinstance(body["key"],str):
            raise hh.HhError("Сохранить можно только проверенный снимок.")
        record = user.client.consume(owner,body["key"])
        stamp = dt.datetime.fromisoformat(record["stamp"]).strftime("%d.%m.%Y %H:%M:%S")
        title = "Срез hh.ru · "+stamp
        with app.lock, self.lock:
            manager(handler)
            if self.users.get(owner) is not user:
                raise hh.HhError("Сеанс подключения изменился.",409)
            previous = personnel.listing(app.con)["current"]
            base = previous["id"] if previous and previous.get("source")=="hh" and previous["title"]!=title else None
            data = dict(title=title,rows=record["rows"],summary=record["summary"],slot="current",
                        revision=record["revision"],base_id=base)
            saved = personnel.save(app.con, data, hh_stats={"demo":False,"quality":record["quality"]})
        saved["hh"] = self.status(owner)
        return saved

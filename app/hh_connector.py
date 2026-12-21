"""Read-only employer metrics. No negotiation or resume endpoints.

Only the OAuth token exchange uses POST. Manual logins are process-local.
A separate opt-in hourly grant is protected by Windows, never stored in a report.
"""
import base64
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import math
import re
import secrets
import threading
import time
from urllib import error, parse, request

EMPLOYER = "8923114"
CALLBACK = "https://kpi.transtehcom.ru/api/hh/callback"
AUTHORIZE = "https://hh.ru/oauth/authorize"
API = "https://api.hh.ru"
ACTIVE = f"/employers/{EMPLOYER}/vacancies/active"
ARCHIVE = f"/employers/{EMPLOYER}/vacancies/archived"
QUALITY = f"/employers/{EMPLOYER}/negotiations_statistics"
READ = frozenset({"/me", ACTIVE, ARCHIVE, QUALITY})
LOCAL = dt.timezone(dt.timedelta(hours=5))


class HhError(Exception):
    def __init__(self, message, status=400, *, expired=False):
        super().__init__(message)
        self.status = status
        self.expired = expired


def _auth_error(response):
    """Recognize documented error identifiers, never expose an HTTP body."""
    try:
        data = json.loads(response.read(16384))
        if not isinstance(data, dict):
            return ""
        codes = [data.get("error"), data.get("description"), data.get("error_description")]
        if isinstance(data.get("errors"), list):
            codes.extend(i.get("value") for i in data["errors"] if isinstance(i, dict))
        labels = {s.replace("-", "_") for s in codes if isinstance(s, str)}
        if labels & {"token_revoked", "bad_authorization", "invalid_grant"}:
            return "revoked"
        if "token_expired" in labels:
            return "expired"
    except (OSError, ValueError, UnicodeError):
        pass
    return ""


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise HhError("hh.ru перенаправил запрос. Повторите подключение.", 502)


class Transport:
    """Fixed origin and routes. Never include remote bodies, auth fields or URLs in errors."""
    def __init__(self, contact):
        if not re.fullmatch(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", contact or ""):
            raise HhError("Укажите контактный e-mail разработчика для заголовка hh.ru.")
        self.agent = "TTKDashboard/1.0 (" + contact + ")"
        self.opener = request.build_opener(NoRedirect)

    def request(self, method, path, params, bearer=None):
        headers = {"User-Agent": self.agent, "HH-User-Agent": self.agent, "Accept": "application/json"}
        data = None
        url = API + path
        if method == "POST" and path == "/token" and not bearer and params.get("grant_type") in {
            "authorization_code", "refresh_token"
        }:
            data = parse.urlencode(params).encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif method == "GET" and path in READ and bearer:
            headers["Authorization"] = "Bearer " + bearer
            if params:
                url += "?" + parse.urlencode(params)
        else:
            raise HhError("Запрос за пределами доступа к статистике запрещён.", 403)
        try:
            req = request.Request(url, data=data, headers=headers, method=method)
            with self.opener.open(req, timeout=15) as response:
                raw = response.read(4_000_001)
                if len(raw) > 4_000_000:
                    raise HhError("Ответ hh.ru превышает лимит.", 502)
                result = json.loads(raw.decode("utf-8"))
        except error.HTTPError as ex:
            code = ex.code
            try:
                reason = _auth_error(ex) if code in (400, 401, 403) else ""
            finally:
                ex.close()
            if code == 429:
                raise HhError("Превышен лимит hh.ru. Попробуйте позже.", 429) from None
            if code >= 500 or code == 408:
                raise HhError("Сервис hh.ru временно недоступен.", 502) from None
            if reason:
                raise HhError("Разрешение hh.ru требует обновления.", 401,
                              expired=reason=="expired") from None
            if path == "/token":
                raise HhError("Не удалось получить доступ. Проверьте настройки приложения и войдите повторно.", 403) from None
            if code in (401, 403):
                raise HhError("hh.ru отклонил запрос. Проверьте права менеджера и войдите заново.", code) from None
            raise HhError("Для этой учётной записи отчёт hh.ru недоступен.", 502) from None
        except (ValueError, OSError, UnicodeError):
            raise HhError("Сервис hh.ru временно недоступен или прислал некорректный ответ.", 502) from None
        if not isinstance(result, dict):
            raise HhError("Неожиданный формат ответа hh.ru.", 502)
        return result


def numeric(value, *, fraction=False, high=1_000_000_000):
    if (type(value) not in (int, float) or not 0 <= value <= high or not math.isfinite(value)
            or (not fraction and int(value) != value)):
        raise HhError("В отчёте hh.ru есть недопустимое числовое значение.", 502)
    return value if fraction else int(value)


def vacancy_row(raw):
    if not isinstance(raw,dict) or not isinstance(raw.get("counters"),dict):
        raise HhError("В ответе нет счётчиков вакансии. Проверьте роль менеджера.", 403)
    ident = str(raw.get("id",""))
    if not re.fullmatch(r"[1-9]\d{0,16}",ident) or not isinstance(raw.get("name"),str):
        raise HhError("Не получены название или ID вакансии.",502)
    owner = raw.get("employer")
    if owner is not None and (not isinstance(owner,dict) or str(owner.get("id")) != EMPLOYER):
        raise HhError("Вакансия другой организации исключена. Импорт остановлен.",403)
    row={"id":ident,"name":raw["name"].strip()}
    if not row["name"]:
        raise HhError("Название вакансии отсутствует.",502)
    if isinstance(raw.get("area"),dict) and isinstance(raw["area"].get("name"),str):
        row["city"]=raw["area"]["name"].strip()
    for key,source in (("views","views"),("responses","responses"),("invites","invitations"),
                       ("progress","resumes_in_progress"),("unread","unread_responses"),("calls","calls")):
        val=raw["counters"].get(source)
        if val is not None:
            row[key]=numeric(val)
    if "views" not in row or "responses" not in row:
        raise HhError("Нет просмотров или откликов. Неполная загрузка не сохранена.",502)
    return row


def quality_snapshot(raw):
    fields=raw.get("employer_statistics")
    if not isinstance(fields,dict) or fields.get("received") is None:
        raise HhError("Нет сводки работодателя.",502)
    quality={"received": numeric(fields["received"])}
    for dest, key in (("answered","replied_percent"),("opened","viewed_percent"),("delay","average_reply_time")):
        if fields.get(key) is not None:
            quality[dest]=numeric(fields[key],fraction=True,high=1_000_000 if dest=="delay" else 100)
    politeness=fields.get("politeness")
    if isinstance(politeness,dict) and politeness.get("index") is not None:
        quality["politeness"]=numeric(politeness["index"],fraction=True,high=100)
    return quality


def publication_stamp(raw, field):
    """Publication timestamps are local to the same calendar as ZUP hire dates."""
    try:
        value = dt.datetime.fromisoformat(raw[field])
        if value.tzinfo is None:
            raise ValueError()
        return value.astimezone(LOCAL).replace(tzinfo=None).isoformat(timespec="seconds")
    except (KeyError, ValueError, TypeError):
        return None


def archived_vacancies(get):
    """Read employer archive dates and only the counters the archive actually supplies."""
    result = []
    seen = set()
    first = None
    for page in range(100):
        batch=get(ARCHIVE,{"page":page,"per_page":50})
        found=numeric(batch.get("found"),high=5000)
        if "items" not in batch and "pages" not in batch:
            return found, []
        pages=numeric(batch.get("pages"),high=100)
        if first is None:
            first=found,pages
        if (first!=(found,pages) or batch.get("page")!=page or not isinstance(batch.get("items"),list)):
            raise HhError("Архив изменился во время загрузки. Повторите проверку.",409)
        for raw in batch["items"]:
            code=str(raw.get("id",""))
            if not re.fullmatch(r"[1-9]\d{0,16}",code) or code in seen:
                raise HhError("Не удалось однозначно определить вакансию в архиве.",409)
            seen.add(code)
            employer=raw.get("employer")
            if employer is not None and (not isinstance(employer,dict) or str(employer.get("id"))!=EMPLOYER):
                raise HhError("В архиве есть вакансии другого работодателя.",403)
            start=publication_stamp(raw,"published_at")
            finish=publication_stamp(raw,"archived_at")
            if not start or not finish:
                raise HhError("У архивной вакансии не определена дата.",502)
            if finish<start:
                raise HhError("Проверьте даты публикации и закрытия вакансии.",502)
            name=str(raw.get("name") or "").strip()
            if not name:
                raise HhError("Название архивной вакансии отсутствует.",502)
            row={"id":code,"name":name}
            if isinstance(raw.get("area"),dict) and raw["area"].get("name"):
                row["city"]=str(raw["area"]["name"])
            counters=raw.get("counters") or {}
            for key,source in (("views","views"),("responses","responses"),("invites","invitations"),
                               ("progress","resumes_in_progress"),("unread","unread_responses"),("calls","calls")):
                if isinstance(counters,dict) and counters.get(source) is not None:
                    row[key]=numeric(counters[source])
            result.append({"published":start,"closed":finish,"row":row})
        if page+1>=pages:
            break
    if len(seen)!=found:
        raise HhError("Не все архивные вакансии были получены.",409)
    return found,result


def statistics(get, *, include_archive=False):
    seen=set()
    rows=[]
    active_publications=[]
    initial=None
    for page in range(100):
        batch=get(ACTIVE,{"all_accessible":"true","per_page":50,"page":page})
        found=numeric(batch.get("found"),high=5000)
        pages=numeric(batch.get("pages"),high=100)
        if not initial:
            initial=found,pages
        if (initial!=(found,pages) or batch.get("page")!=page
                or not isinstance(batch.get("items"),list)):
            raise HhError("Состав вакансий изменился при загрузке. Обновите сводку.",409)
        for obj in batch["items"]:
            r=vacancy_row(obj)
            if r["id"] in seen:
                raise HhError("Вакансия встречается дважды. Повторите чтение.",409)
            seen.add(r["id"])
            rows.append(r)
            if include_archive:
                published = publication_stamp(obj,"published_at")
                if published:
                    active_publications.append({"published":published, "closed":None, "row":r})
        if page+1>=pages:
            break
    if len(rows)!=found:
        raise HhError("Получены не все вакансии. Данные не сохранены.",409)
    summary={"active":len(rows)}
    notices=[]
    history=[]
    try:
        if include_archive:
            summary["archive"],history=archived_vacancies(get)
        else:
            archived=get(ARCHIVE,{"page":0,"per_page":1})
            summary["archive"]=numeric(archived.get("found"))
    except HhError as e:
        if e.status in (401,429):
            raise
        notices.append("Количество архивных вакансий недоступно.")
    quality=None
    try:
        quality=quality_snapshot(get(QUALITY,{}))
    except HhError as e:
        if e.status in (401,429):
            raise
        notices.append("Статистика работодателя за 30 дней недоступна.")
    result={"rows":rows,"summary":summary,"quality":quality,"notices":notices}
    if include_archive:
        result["archived"]=history
        # The personnel counters schema is unchanged. The HR calculation needs only
        # vacancy identity, title, region and the actual publication day.
        if len(active_publications)==len(rows):
            result["publications"]=active_publications+history
    return result


@dataclass(frozen=True, repr=False)
class Grant:
    access: str
    refresh: str
    expires: float

    def __post_init__(self):
        if not all(isinstance(s, str) and re.fullmatch(r"[!-~]{1,4096}", s)
                   for s in (self.access, self.refresh)):
            raise HhError("Требуется вход пользователя с ролью работодателя.", 403)
        if type(self.expires) not in (int,float) or not math.isfinite(self.expires):
            raise HhError("Некорректный срок авторизации.", 403)


def issue(transport, data, clock):
    raw = transport.request("POST", "/token", data)
    seconds = numeric(raw.get("expires_in"))
    if seconds <= 0:
        raise HhError("Срок действия авторизации истёк.", 403)
    return Grant(raw.get("access_token"), raw.get("refresh_token"), clock()+seconds)


def require_employer(me):
    company = me.get("employer")
    if (me.get("auth_type")!="employer" or me.get("is_employer") is not True
            or not isinstance(company,dict) or str(company.get("id"))!=EMPLOYER):
        raise HhError("Выберите профиль менеджера работодателя «Транстехком».", 403)


class HhSession:
    """One employer login, bound to the exact KPI session. No background requests."""
    def __init__(self,client_id,client_secret,transport,clock=time.monotonic):
        if not all(isinstance(s,str) and 1<=len(s.strip())<=1024 and not re.search(r"\s",s)
                   for s in (client_id,client_secret)):
            raise HhError("Не заполнены настройки приложения.")
        self._client=client_id
        self._secret=client_secret
        self._http=transport
        self._clock=clock
        self._lock=threading.RLock()
        self._attempt=self._grant=self._pending=self._return=None
        self._owner=None

    def new_login(self):
        """Share only application settings, never authorizations or previews."""
        return type(self)(self._client, self._secret, self._http, clock=self._clock)

    def _expire(self):
        if self._attempt and self._clock()>=self._attempt[2]:
            self._attempt=None
        if self._return and self._clock()>=self._return[3]:
            self._return=self._attempt=None
        if self._pending and self._clock()>=self._pending[0]:
            self._pending=None

    def status(self,owner):
        with self._lock:
            self._expire()
            return {"connected":bool(owner and owner==self._owner and self._grant)}

    def clear(self,owner):
        with self._lock:
            if owner==self._owner:
                self._attempt=self._pending=self._grant=self._owner=self._return=None

    def begin(self,owner):
        if not owner:
            raise HhError("Требуется вход администратора.",403)
        with self._lock:
            self._owner=owner
            self._pending=self._grant=self._return=None
            state=secrets.token_urlsafe(32)
            verifier=secrets.token_urlsafe(64)
            challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=")
            self._attempt=state,verifier,self._clock()+600
            return AUTHORIZE+"?"+parse.urlencode(dict(response_type="code",client_id=self._client,role="employer",
                redirect_uri=CALLBACK,state=state,code_challenge=challenge.decode("ascii"),code_challenge_method="S256"))

    def _receive(self,data):
        pair=issue(self._http, data, self._clock)
        require_employer(self._http.request("GET","/me",{},pair.access))
        self._grant=pair

    @property
    def app_tag(self):
        return hashlib.sha256((EMPLOYER + ":" + self._client).encode()).hexdigest()

    @property
    def transport(self):
        return self._http

    def transfer(self, owner, accept, clock):
        """Move this login to one durable consumer, only after secure storage succeeds."""
        with self._lock:
            if not self.status(owner)["connected"]:
                raise HhError("Подтвердите доступ работодателя на hh.ru.",403)
            pair = self._grant
            accept(Grant(pair.access,pair.refresh,clock()+(pair.expires-self._clock())))
            self.clear(owner)

    def stage_return(self, state, code):
        """Keep the one-time authorization response server-side for up to 90 seconds."""
        with self._lock:
            self._expire()
            pending=self._attempt
            if (not pending or self._return or not isinstance(state,str) or not state.isascii()
                    or not secrets.compare_digest(pending[0],state)
                    or not isinstance(code,str) or not code or len(code)>4096):
                raise HhError("Ответ не относится к текущему запросу.",403)
            ticket=secrets.token_urlsafe(32)
            self._return=ticket,state,code,min(self._clock()+90,pending[2])
            return ticket

    def redeem_return(self, owner, ticket):
        """Require the original dashboard login. A return URL alone cannot grant access."""
        with self._lock:
            self._expire()
            info=self._return
            if (not info or not owner or self._owner!=owner or not isinstance(ticket,str)
                    or not ticket.isascii() or not secrets.compare_digest(ticket,info[0])):
                raise HhError("Вернитесь в тот же сеанс тестового дашборда и начните вход заново.",403)
            self._return=None
            self.finish(owner,info[1],info[2])

    def finish(self,owner,state,code):
        with self._lock:
            self._expire()
            pending=self._attempt
            if (not pending or self._return or not owner or self._owner!=owner or not isinstance(state,str)
                    or not state.isascii() or not secrets.compare_digest(pending[0],state)):
                raise HhError("Запрос истёк или открыт в другом сеансе. Начните заново.",403)
            self._attempt=None
            if not isinstance(code,str) or not 0<len(code)<=4096:
                raise HhError("Разрешение не получено.",403)
            self._receive(dict(grant_type="authorization_code",client_id=self._client,
                              client_secret=self._secret,redirect_uri=CALLBACK,code=code,code_verifier=pending[1]))

    def _get(self,path,params):
        if self._clock()>=self._grant.expires:
            self._receive({"grant_type":"refresh_token","refresh_token":self._grant.refresh})
        access=self._grant.access
        try:
            return self._http.request("GET",path,params,access)
        except HhError as exc:
            if exc.status==401:
                self._grant=None
            raise

    def preview(self,owner,revision):
        with self._lock:
            if not self.status(owner)['connected']:
                raise HhError("Нужно подключить профиль работодателя.",403)
            self._pending=None
            data=statistics(self._get)
            data.update(key=secrets.token_urlsafe(24),revision=revision,
                        stamp=dt.datetime.now(LOCAL).isoformat(timespec='seconds'))
            self._pending=self._clock()+600,data
            return data

    def consume(self,owner,key):
        with self._lock:
            self._expire()
            if not owner or owner!=self._owner or not self._pending or self._pending[1]['key']!=key:
                raise HhError("Сначала обновите предварительный просмотр.",409)
            data=self._pending[1]
            self._pending=None
            return data

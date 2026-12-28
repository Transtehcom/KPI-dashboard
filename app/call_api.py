"""OpenAI Batch transport for scheduled calls. No key in SQLite, HTTP routes or CLI arguments."""
import http.client
import json
import os
from pathlib import Path
import re
import uuid
from urllib import error, parse, request

from .common import ROOT
from .hh_settings import read_protected, write_protected

MODEL = "gpt-6.3-astra"
ENDPOINT = "/v1/responses"
HOST = "https://api.openai.com"
CREDIT_ERRORS = frozenset({
    "credit_balance_exhausted", "insufficient_quota", "billing_hard_limit_reached",
    "organization_usage_limit_exceeded", "organization_spend_limit_exceeded",
    "project_spend_limit_exceeded", "api_key_spend_limit_exceeded",
})
MAX_BYTES = 64 * 1024 * 1024


class ApiError(Exception):
    """Only non-sensitive error categories may reach logs or the dashboard."""
    def __init__(self, kind, *, status=None):
        self.kind = kind
        self.status = status
        super().__init__(kind)


def classify(status, payload):
    detail = payload.get("error", payload) if isinstance(payload, dict) else {}
    if isinstance(detail, dict):
        if any(str(detail.get(k) or "").lower() in CREDIT_ERRORS for k in ("code", "type")):
            return "credit"
    if status in (401, 403, 404):
        return "access"
    if status in (408, 429) or (isinstance(status, int) and status >= 500):
        return "transient"
    return "invalid"


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _ident(value, prefix):
    if not isinstance(value, str) or not re.fullmatch(prefix + r'[_-][A-Za-z0-9_-]{1,190}', value):
        raise ApiError("invalid")
    return value


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class Client:
    def __init__(self, key, *, organization="", opener=None):
        if not isinstance(key, str) or not re.fullmatch(r"sk-[A-Za-z0-9_-]{30,600}", key) or key.startswith("sk-admin-"):
            raise ValueError("Нужен секретный ключ проекта OpenAI.")
        if organization and not re.fullmatch(r"org-[A-Za-z0-9_-]{5,120}", organization):
            raise ValueError("Некорректный ID организации.")
        self._key = key
        self._organization = organization
        self._opener = opener or request.build_opener(_NoRedirect)

    def _send(self, method, path, *, body=None, raw=False, content_type="application/json"):
        headers = {"Authorization": "Bearer " + self._key, "Content-Type": content_type}
        if self._organization:
            headers["OpenAI-Organization"] = self._organization
        req = request.Request(HOST + path, data=body, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=60) as response:
                limit = MAX_BYTES if raw else 4 * 1024 * 1024
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ApiError("invalid")
                if raw:
                    return data
                result = json.loads(data)
                if not isinstance(result, dict):
                    raise ApiError("invalid")
                return result
        except error.HTTPError as exc:
            with exc:
                try:
                    detail = json.loads(exc.read(65536))
                except (ValueError, OSError, http.client.HTTPException):
                    detail = {}
            raise ApiError(classify(exc.code, detail), status=exc.code) from None
        except (OSError, http.client.HTTPException, ValueError):
            raise ApiError("transient") from None

    def check(self):
        data = self._send("GET", "/v1/models/" + MODEL)
        if data.get("id") != MODEL:
            raise ApiError("access")
        if not isinstance(self._send("GET", "/v1/batches?limit=1").get("data"), list):
            raise ApiError("access")

    def upload(self, content):
        if not content or len(content) > MAX_BYTES:
            raise ApiError("size")
        boundary = uuid.uuid4().hex
        header = ("--" + boundary + "\r\nContent-Disposition: form-data; ").encode()
        parts = []
        for field, value in (("purpose","batch"), ("expires_after[anchor]","created_at"),
                             ("expires_after[seconds]","172800")):
            parts.extend((header, f'name="{field}"\r\n\r\n{value}\r\n'.encode()))
        parts.extend((header,b'name="file"; filename="requests.jsonl"\r\nContent-Type: application/jsonl\r\n\r\n',
                      content, f"\r\n--{boundary}--\r\n".encode()))
        response = self._send("POST", "/v1/files", body=b"".join(parts),
                              content_type=f"multipart/form-data; boundary={boundary}")
        return _ident(response.get("id"), "file")

    def submit(self, file_id, job_id):
        return self._send("POST", "/v1/batches", body=encode({
            "input_file_id": _ident(file_id, "file"), "endpoint": ENDPOINT, "completion_window":"24h",
            "metadata":{"call_job":job_id}, "output_expires_after":{"anchor":"created_at","seconds":172800}
        }))

    def find_batch(self, file_id, job_id):
        """Reconcile a lost acknowledgement instead of submitting a second paid job."""
        after = ""
        for _ in range(10):
            page = self._send("GET", "/v1/batches?limit=100" + after)
            for batch in page.get("data") or []:
                if batch.get("input_file_id") == file_id and (batch.get("metadata") or {}).get("call_job") == job_id:
                    return batch
            if not page.get("has_more"):
                break
            after = "&after=" + parse.quote(_ident(page.get("last_id"),"batch"))
        return None

    def get_batch(self, batch_id):
        return self._send("GET", "/v1/batches/" + _ident(batch_id, "batch"))

    def cancel(self, batch_id):
        return self._send("POST", "/v1/batches/" + _ident(batch_id, "batch") + "/cancel", body=b"")

    def content(self, file_id):
        return self._send("GET", "/v1/files/" + _ident(file_id, "file") + "/content", raw=True)

    def discard(self, file_id):
        try:
            self._send("DELETE", "/v1/files/" + _ident(file_id, "file"))
        except ApiError:
            pass  # Files also expire automatically after 48 hours.


def path():
    return Path(os.environ["LOCALAPPDATA"]) / "TTK-Dashboard" / "call-batch-v1.dpapi"


def _binding(cfg):
    value = cfg.get("database_path") or "data/kpi.sqlite"
    if (cfg.get("mode") != "live" or cfg.get("test_snapshot") or value == ":memory:" or
            not os.environ.get("LOCALAPPDATA") or os.name != "nt"):
        return None
    return os.path.normcase(str((Path(ROOT)/value).resolve()))


def configured(cfg):
    return bool(_binding(cfg) and path().is_file())


def connect(cfg, key, *, confirmed, organization=""):
    db = _binding(cfg)
    if not db or confirmed is not True:
        raise ValueError("Подтвердите использование только бонусного баланса в рабочей установке.")
    key = key.strip()
    client = Client(key, organization=organization)
    client.check()
    write_protected(path(), {"key":key, "org":organization, "database":db, "bonus_only":True, "active":True})


def client_for(cfg, *, pending=False):
    if not configured(cfg):
        return None
    try:
        secret = read_protected(path())
        if (secret.get("database") == _binding(cfg) and secret.get("bonus_only") is True
                and (pending or secret.get("active") is True)):
            return Client(secret["key"], organization=secret.get("org",""))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def disable(cfg):
    secret = read_protected(path())
    if not _binding(cfg) or secret.get("database") != _binding(cfg):
        raise ValueError("Другая установка.")
    secret["active"] = False
    write_protected(path(), secret)

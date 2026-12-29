"""Загрузка данных из 1С: HTTP-сервис (рекомендуется), стандартный OData-интерфейс или CSV-выгрузка.

Каждый набор данных приводится к полям таблицы дашборда. Ответственный сотрудник указывается
в поле manager (ФИО или GUID из 1С) и сопоставляется с onec_manager в config.json.
"""
import base64
import csv
import datetime as dt
import http.client
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import ROOT, table_columns

# набор данных → таблица дашборда, поле даты для окна синхронизации
DATASETS = {
    "sales": ("sales", "dt"),
    "kp": ("kp", "dt"),
    "receivables": ("receivables", "ship_date"),
    "guarantees": ("guarantees", None),
    "penalties": ("penalties", "dt"),
    "supplier_orders": ("supplier_orders", "dt"),
    "supply_funnel": ("supply_funnel", "dt"),
    "tenders_1c": ("tenders_1c", "dt"),
    "conversion_orders": ("conversion_orders", "dt"),
    "transport_requests": ("transport_requests", "dt"),
    "forwarder_orders": ("forwarder_orders", "dt"),
    "logistics_deliveries": ("logistics_deliveries", "dt"),
}
# таблицы, где нужен весь отдел (раздел «Метрики»): строки с ответственным не из дашборда сохраняются
# с emp = «1c:ФИО» — KPI их не видит, он выбирает строки по логину сотрудника
KEEP_UNMAPPED = {"supply_funnel", "supplier_orders", "transport_requests", "forwarder_orders", "receivables", "logistics_deliveries"}  # В KPI выбираются записи конкретного сотрудника.
UNMAPPED = "1c:"
BOOL_FIELDS = {"ordered", "signed", "out_of_tender", "confirmed", "complete", "defect", "mis_sort", "relevant", "evidence",
               "affiliated", "single_source", "emergency", "justified", "posted", "deleted"}
NUM_FIELDS = {"plan_sum", "fact_sum", "revenue", "cost", "amount", "amount_novat", "deferred_share", "deferral_days", "kp_count", "suppliers", "delivery_novat", "comparison_amount", "expected_delivery_novat", "actual_delivery_novat", "expected_delivery_vat", "actual_delivery_vat", "shipment_pct"}
DATE_FIELDS = {"ship_date", "delivery_date", "dt", "signed_date", "ship_date", "due_date", "paid_date", "acts_date", "unblock_date", "return_date", "planned_date", "actual_date", "customer_order_date", "customer_actual_date", "quote_date", "comparison_date"}


def _get_path(obj, path):
    for part in path.split("/"):
        if obj is None:
            return None
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def _to_bool(v):
    if isinstance(v, bool):
        return int(v)
    s = str(v or "").strip().lower()
    return 0 if s in ("", "0", "false", "нет", "ложь", "n") else 1


def _to_date(v):
    if not v:
        return None
    s = str(v)
    if s.startswith("0001-01-01"):
        return None  # пустая дата в 1С
    if len(s) >= 10 and s[2] == "." and s[5] == ".":  # 31.12.2026
        return f"{s[6:10]}-{s[3:5]}-{s[0:2]}"
    return s[:10]


def _to_num(v):
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(" ", "").replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def supplier_date_from(con, date_from):
    """Refresh all retained supplier orders, including copied customer dates on older rows."""
    first = con.execute("SELECT min(dt) FROM supplier_orders WHERE id LIKE '1c-supplier_orders-%'").fetchone()[0]
    return min(date_from, dt.date.fromisoformat(first[:10])) if first else date_from


class ResponseTooLarge(ValueError):
    pass


class _NoOfficeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OneC:
    def __init__(self, cfg, log=print, *, opener=None):
        self.opener = opener
        self.cfg = cfg
        self.base = cfg.get("base_url", "").rstrip("/") + "/"
        self.log = log
        self.ctx = None if cfg.get("verify_ssl", True) else ssl._create_unverified_context()
        # Scope the proxy bypass to the office UT publication. Keep injected transports intact.
        self._office = opener is None and self.base.lower() in (
            "http://192.168.10.20/ut/", "https://192.168.10.20/ut/")
        if self._office:
            self.opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), _NoOfficeRedirect(),
                urllib.request.HTTPSHandler(context=self.ctx))

    def _read(self, url, accept="application/json", limit=None):
        if self._office and not url.startswith(self.base):
            raise ValueError("Запрос за пределами публикации 1С")
        req = urllib.request.Request(url, headers={"Accept": accept})
        if self.cfg.get("user"):
            tok = base64.b64encode(f"{self.cfg['user']}:{self.cfg.get('password', '')}".encode("utf-8")).decode()
            req.add_header("Authorization", "Basic " + tok)
        timeout = self.cfg.get("request_timeout_seconds",120)
        for attempt in range(2):
            try:
                response = (self.opener.open(req, timeout=timeout) if self.opener is not None else
                            urllib.request.urlopen(req, timeout=timeout, context=self.ctx))
                with response as r:
                    data = r.read(limit + 1) if limit is not None else r.read()
                break
            except (OSError, http.client.IncompleteRead) as exc:
                cause = getattr(exc, "reason", exc)
                if (not self._office or attempt or isinstance(exc, urllib.error.HTTPError)
                        or not isinstance(cause, (ConnectionError, http.client.IncompleteRead))):
                    raise
                # Retry only this interrupted GET, never the entire sync or a rejected login.
                time.sleep(0.5)
        if limit is not None and len(data) > limit:
            raise ResponseTooLarge("Ответ 1С превышает допустимый размер")
        return data

    def _get(self, url):
        return json.loads(self._read(url,limit=self.cfg.get("response_limit_bytes")).decode("utf-8-sig"))

    def metadata(self):
        return self._read(self.base + "odata/standard.odata/$metadata", "application/xml", 24 * 1024 * 1024)

    def _odata_url(self, entity, params):
        return self.base + "odata/standard.odata/" + urllib.parse.quote(entity) + "?" + \
            urllib.parse.urlencode(params, quote_via=urllib.parse.quote)

    def _odata(self, entity, params):
        return self._get(self._odata_url(entity, params)).get("value", [])

    def odata_snapshot(self, entity, params, limit):
        configured = self.cfg.get("response_limit_bytes")
        if configured is not None:
            limit = min(limit, configured)
        url = self._odata_url(entity, {**params, "$inlinecount": "allpages", "$format": "json"})
        return json.loads(self._read(url, limit=limit).decode("utf-8-sig"))

    def _sum_from(self, rows, cfg, date_from, date_to):
        """Суммы из другого объекта OData (обычно регистра) по ссылке на документ: например, выручка без НДС
        из регистра ВыручкаИСебестоимостьПродаж по полю Recorder = Ref_Key реализации."""
        params = {"$format": "json", "$select": ",".join([cfg["key"]] + list(cfg["fields"].values()))}
        if cfg.get("filter"):
            params["$filter"] = cfg["filter"].format(date_from=date_from.isoformat(), date_to=date_to.isoformat())
        totals = {}
        for r in self._odata(cfg["entity"], params):
            acc = totals.setdefault(r.get(cfg["key"]), dict.fromkeys(cfg["fields"], 0.0))
            for k, v in cfg["fields"].items():
                acc[k] += _to_num(r.get(v)) or 0.0
        for row in rows:
            row.update(totals.get(row.get("id"), {}))

    def _load(self, ds, date_from, date_to):
        src = ds.get("source", "http")
        if src == "http":
            q = urllib.parse.urlencode({"date_from": date_from.isoformat(), "date_to": date_to.isoformat()})
            data = self._get(self.base + ds["path"].lstrip("/") + "?" + q)
            return data.get("rows", data) if isinstance(data, dict) else data
        if src == "odata":
            params = {"$format": "json"}
            if ds.get("filter"):
                params["$filter"] = ds["filter"].format(date_from=date_from.isoformat(), date_to=date_to.isoformat())
            if ds.get("expand"):
                params["$expand"] = ds["expand"]
            if ds.get("select"):
                params["$select"] = ds["select"]
            rows = self._odata(ds["entity"], params)
            m = ds.get("map", {})
            out = [{k: _get_path(r, v) for k, v in m.items()} for r in rows]
            if ds.get("sum_from"):
                self._sum_from(out, ds["sum_from"], date_from, date_to)
            return out
        if src == "sales_by_lead":  # реализации с ведущим менеджером тендера (УТ 11, ТТК)
            from .onec_sales import fetch_sales
            return fetch_sales(self, ds, date_from, date_to)
        if src == "supply_requests":  # заказы поставщикам с ответственным из заявок в снабжение (УТ 11, ТТК)
            from .onec_supply import fetch_supplier_orders
            return fetch_supplier_orders(self, ds, date_from, date_to)
        if src == "supply_request_funnel":  # заявки в отдел снабжения → заказы клиентов (УТ 11, ТТК)
            from .onec_supply import fetch_supply_funnel
            return fetch_supply_funnel(self, ds, date_from, date_to)
        if src == "order_payments":  # дебиторка по заказам клиентов: правила оплаты и расчёты с клиентами (УТ 11)
            from .onec_receivables import fetch_receivables
            return fetch_receivables(self, ds, date_from, date_to)
        if src == "transport_requests":  # заявки на расчёт транспортных расходов (ТТК) — «Метрики → Логистика»
            from .onec_logistics import fetch_transport_requests
            return fetch_transport_requests(self, ds, date_from, date_to)
        if src == "forwarder_orders":  # поручения экспедитору (ТТК) — «Метрики → Логистика», подготовка отгрузки
            from .onec_logistics import fetch_forwarder_orders
            return fetch_forwarder_orders(self, ds, date_from, date_to)
        if src == "logistics_deliveries":
            from .onec_logistics_delivery import fetch_customer_deliveries
            return fetch_customer_deliveries(self, ds, date_from, date_to)
        if src == "kp_orders":  # КП с признаком «есть заказ клиента» (Отчёт ОП, ТТК)
            from .onec_report import fetch_kp
            return fetch_kp(self, ds, date_from, date_to)
        if src == "tender_status":  # тендеры с ведущим менеджером и статусом (Отчёт ОП, ТТК)
            from .onec_report import fetch_tenders
            return fetch_tenders(self, ds, date_from, date_to)
        if src == "conversion_orders":
            from .onec_conversions import fetch_conversion_orders
            return fetch_conversion_orders(self, ds, date_from, date_to)
        if src == "csv":
            path = ds["file"] if os.path.isabs(ds["file"]) else os.path.join(ROOT, ds["file"])
            with open(path, encoding=ds.get("encoding", "utf-8-sig"), newline="") as f:
                return list(csv.DictReader(f, delimiter=ds.get("delimiter", ";")))
        raise ValueError(f"Неизвестный источник {src}")

    def fetch(self, con, managers, date_from, date_to):
        """managers: {ФИО или GUID в 1С (в нижнем регистре): login}."""
        out = {}
        for name, ds in self.cfg.get("datasets", {}).items():
            if name.startswith("_") or name not in DATASETS:
                continue
            table, _ = DATASETS[name]
            self.log(f"1С: {name}")
            source_from = supplier_date_from(con, date_from) if name == "supplier_orders" and ds.get("source") == "supply_requests" else date_from
            raw = self._load(ds, source_from, date_to)
            cols = set(table_columns(con, table))
            rows = []
            for i, r in enumerate(raw):
                who = str(r.get("manager") or r.get("emp") or "").strip()
                login = managers.get(who.lower())
                if not login and table in KEEP_UNMAPPED:
                    login = UNMAPPED + who
                if not login:
                    continue
                row = {"emp": login}
                for k, v in r.items():
                    if k not in cols or k == "emp":
                        continue
                    if k in BOOL_FIELDS:
                        v = _to_bool(v)
                    elif k in NUM_FIELDS:
                        v = _to_num(v)
                    elif k in DATE_FIELDS:
                        v = _to_date(v)
                    row[k] = v
                row["id"] = f"1c-{name}-{r.get('id') or r.get('doc') or i}"
                rows.append(row)
            out[table] = rows
        return out

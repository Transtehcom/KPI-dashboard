"""Hourly employer statistics. Only the serving process starts this worker."""
import datetime as dt
import sqlite3
import threading
import time

from . import hh_connector as hh, hh_settings as settings, personnel

HOUR = 3600
RETRY = (300, 900, 1800, HOUR)
STATES = {"pending", "updated", "unchanged", "empty", "retry", "denied", "reauth", "partial"}


class Cancelled(Exception):
    pass


class Reauthorize(Exception):
    pass


def store_snapshot(con, data, revision, now):
    """Called under the app's DB lock after network I/O. Never create identical copies."""
    if revision != personnel.version(con):
        raise personnel.Conflict("Набор отчётов изменился.")
    if data["notices"]:
        return "partial"
    if data.get("archived"):
        personnel.record_archive(con, data["archived"])
    if data.get("publications") is not None:
        from .hr_hiring import store_publications
        with con:
            store_publications(con, data["publications"],dt.datetime.fromtimestamp(now,hh.LOCAL).date())
    if not data["rows"]:
        return "empty"
    observed = dt.datetime.fromtimestamp(now, hh.LOCAL)
    stamp = observed.strftime("%d.%m.%Y %H:%M:%S")
    form = dict(title="Срез hh.ru · "+stamp, rows=data["rows"], summary=data["summary"],
                slot="current", revision=revision)
    _, rows, summary = personnel.normalize(form)
    last = personnel.report(con, revision) if revision else None
    if last and last.get("source") == "hh":
        def indexed(items):
            return {r.get("id"): r for r in items}
        saved=con.execute("SELECT created FROM personnel_reports WHERE id=?",(revision,)).fetchone()[0]
        if (saved[:7]==observed.strftime("%Y-%m") and indexed(rows) == indexed(last["rows"]) and summary == last["summary"]
                and data["quality"] == last.get("quality30")):
            return "unchanged"
        if last["title"] == form["title"]:
            raise personnel.Conflict("Подождите завершения текущего сохранения.")
        form["base_id"] = last["id"]
    personnel.save(con, form, hh_stats={"demo":False, "quality":data["quality"]},observed_at=observed)
    return "updated"


class Hourly:
    def __init__(self, app, template, *, clock=time.time):
        self.app = app
        self.clock = clock
        self.template = template
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.stopping = threading.Event()
        self.thread = None
        self.busy = False
        self.generation = 0
        self._reset()
        if template:
            self._restore()

    def _reset(self):
        self.generation += 1
        self.grant = None
        self.state = "off"
        self.last = self.due = self.attempt = None
        self.failures = 0

    def _restore(self):
        try:
            path = settings.hourly_path()
            if not path.is_file():
                return
            record = settings.read_protected(path)
            if (not isinstance(record,dict) or record["version"] != 1
                    or record["app"] != self.template.app_tag or record["state"] not in STATES):
                raise ValueError
            for key in ("last","attempt","due"):
                if record[key] is not None and (type(record[key]) is not int or not 0 <= record[key] < 2**38):
                    raise ValueError
            if record["state"] != "reauth":
                self.grant = hh.Grant(**record["grant"])
            self.state = record["state"]
            self.last, self.attempt = record["last"], record["attempt"]
            if self.grant:
                self.due = min(record["due"] or 0, int(self.clock()) + HOUR)
        except (OSError, ValueError, KeyError, TypeError, hh.HhError):
            self._reset()
            self.state = "reauth"

    def _persist(self):
        grant = self.grant
        settings.write_protected(settings.hourly_path(), {
            "version":1, "app":self.template.app_tag, "state":self.state,
            "last":self.last, "attempt":self.attempt, "due":self.due,
            "grant":dict(access=grant.access, refresh=grant.refresh, expires=grant.expires) if grant else None,
        })

    def status(self):
        with self.lock:
            return dict(available=self.template is not None, enabled=bool(self.grant),
                        running=self.busy and bool(self.grant), state=self.state,
                        last_success=self.last, last_attempt=self.attempt, next=self.due)

    def enable(self, client, owner):
        def accept(grant):
            with self.lock:
                if not self.template or self.template.app_tag != client.app_tag:
                    raise hh.HhError("Сохраните настройки приложения в профиле сервера.",409)
                if self.grant:
                    raise hh.HhError("Автозагрузка уже включена.",409)
                self._reset()
                self.grant, self.due, self.state = grant, int(self.clock()), "pending"
                try:
                    self._persist()
                except OSError:
                    self._reset()
                    raise hh.HhError("Не удалось защитить ключи. Автозагрузка не включена.",503) from None
                self.wake.set()
        client.transfer(owner, accept, self.clock)

    def configure(self, template):
        with self.lock:
            self.disable()
            self.template = template

    def disable(self):
        with self.lock:
            settings.hourly_path().unlink(missing_ok=True)
            self._reset()
            self.wake.set()

    def request_now(self):
        with self.lock:
            if not self.grant:
                raise hh.HhError("Подключите автозагрузку.",409)
            if not self.busy:
                self.state, self.due = "pending", int(self.clock())
                self.wake.set()

    def _check(self, generation):
        if self.generation != generation or self.stopping.is_set():
            raise Cancelled

    def _read(self, generation, transport, pair):
        rotated = False

        def renew():
            nonlocal pair, rotated
            self._check(generation)
            try:
                pair = hh.issue(transport, {"grant_type":"refresh_token",
                                            "refresh_token":pair.refresh}, self.clock)
            except hh.HhError as exc:
                if exc.status in (401,403):
                    raise Reauthorize from None
                raise
            with self.lock:
                self._check(generation)
                self.grant = pair
                # A refresh token is single-use. Save the replacement before any further calls.
                self._persist()
            rotated = True

        def get(path, params):
            self._check(generation)
            if self.clock() >= pair.expires:
                renew()
                if path != "/me":
                    verify()
            try:
                return transport.request("GET",path,params,pair.access)
            except hh.HhError as exc:
                if not exc.expired or rotated:
                    raise
            # The provider may report expiry before the local wall clock does.
            renew()
            if path != "/me":
                verify()
            self._check(generation)
            return transport.request("GET",path,params,pair.access)

        def verify():
            try:
                hh.require_employer(get("/me",{}))
            except hh.HhError as exc:
                if exc.status in (401,403):
                    raise Reauthorize from None
                raise
        verify()
        return hh.statistics(get, include_archive=True)

    def _finish(self, outcome, started):
        now = int(self.clock())
        if outcome == "reauth":
            self.grant = self.due = None
        elif outcome in ("retry","partial"):
            self.due = now + RETRY[min(self.failures,len(RETRY)-1)]
            self.failures += 1
        else:
            if outcome in ("updated","unchanged","empty"):
                self.last = now
            self.due = max(started+HOUR,now+1)
            self.failures = 0
        self.state = outcome
        try:
            self._persist()
        except OSError:
            self.state = "storage"
            if self.grant:
                self.due = now + RETRY[0]
        print("hh.ru hourly", dt.datetime.fromtimestamp(now,hh.LOCAL).isoformat(),
              self.state, flush=True)

    def run_due(self):
        with self.lock:
            started = int(self.clock())
            if (self.busy or self.stopping.is_set() or not self.grant
                    or self.due is None or self.due > started):
                return False
            generation, transport, pair = self.generation, self.template.transport, self.grant
            self.busy, self.attempt = True, started
        outcome = "retry"
        try:
            with self.app.lock:
                revision = personnel.version(self.app.con)
            data = self._read(generation, transport, pair)
            with self.app.lock, self.lock:
                self._check(generation)
                outcome = store_snapshot(self.app.con, data, revision, self.clock())
        except Cancelled:
            pass
        except Reauthorize:
            outcome = "reauth"
        except hh.HhError as exc:
            outcome = "reauth" if exc.status==401 else "denied" if exc.status==403 else "retry"
        except (OSError, sqlite3.Error, ValueError, personnel.Conflict):
            outcome = "retry"
        except Exception:
            # Never include provider responses or authorization material in the service log.
            outcome = "retry"
        finally:
            with self.lock:
                self.busy = False
                if generation == self.generation:
                    self._finish(outcome, started)
        return True

    def _loop(self):
        while not self.stopping.is_set():
            self.wake.clear()
            try:
                self.run_due()
                with self.lock:
                    delay = max(0, min(60, self.due-self.clock())) if self.grant else None
            except Exception:
                delay = 60
            if not self.stopping.is_set():
                self.wake.wait(delay)

    def start(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name="hh-hourly", daemon=True)
                self.thread.start()
                print("hh.ru hourly scheduler started", self.state, flush=True)

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=3)

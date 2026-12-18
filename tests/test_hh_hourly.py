"""Clock-controlled recruitment updates. No network or real credentials."""
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch
from urllib import error
from urllib.parse import parse_qs, urlsplit

from app import common, hh_connector as hh, hh_settings, hh_sync, personnel
from tests.test_hh_connector import Fixture


class HourlyTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=home))
        if os.name != 'nt':
            stack.enter_context(patch.object(hh_settings, '_dpapi',
                                             lambda b, decrypt=False: b[::-1]))
        self.now = 1800000000
        self.http = Fixture()
        self.app = SimpleNamespace(con=common.connect(":memory:"), lock=threading.RLock())
        stack.callback(self.app.con.close)
        self.template = hh.HhSession("app", "private-app", self.http)
        self.worker = self.make()

    def make(self):
        return hh_sync.Hourly(self.app, self.template, clock=lambda:self.now)

    def enroll(self):
        cli = self.template.new_login()
        state = parse_qs(urlsplit(cli.begin("login")).query)["state"][0]
        cli.finish("login", state, "code")
        self.worker.enable(cli,"login")
        self.assertFalse(cli.status("login")["connected"])

    def current(self):
        return personnel.listing(self.app.con)

    def test_one_hour_interval_restart_and_no_duplicate(self):
        self.assertFalse(self.worker.run_due())
        self.enroll()
        self.assertTrue(self.worker.run_due())
        self.assertEqual(self.current()["revision"],1)
        self.assertEqual(self.worker.status()["next"],self.now+3600)
        data = hh_settings.hourly_path().read_bytes()
        for value in (b'private-access-fixture', b'private-refresh-fixture',b'private-app'):
            self.assertNotIn(value,data)
            self.assertNotIn(value,json.dumps(self.worker.status()).encode())
            self.assertNotIn(value,json.dumps(self.current()).encode())
        self.worker = self.make()
        self.now += 3599
        self.assertFalse(self.worker.run_due())
        self.now += 1
        self.assertTrue(self.worker.run_due())
        self.assertEqual(self.worker.status()["state"],"unchanged")
        self.assertEqual(self.current()["revision"],1)
        self.assertEqual([x[2]["grant_type"] for x in self.http.calls if x[1]=="/token"],
                         ["authorization_code","refresh_token"])
        self.http.next_page=3
        self.now += 7200
        self.assertTrue(self.make().run_due())
        self.assertFalse(self.make().run_due())
        self.assertEqual(self.current()["revision"],2)
        self.assertEqual(self.current()["previous"]["id"],1)

    def test_revoke_and_disable_persist_across_restart(self):
        self.enroll()
        self.worker.run_due()
        self.http.profile=dict(auth_type="employer",is_employer=True,employer={"id":"other"})
        self.now+=3610
        self.worker.run_due()
        self.assertFalse(self.worker.status()["enabled"])
        self.assertEqual(self.make().status()["state"],"reauth")
        self.assertFalse(self.make().run_due())
        self.assertEqual(self.current()["revision"],1)
        self.worker.disable()
        self.assertFalse(hh_settings.hourly_path().exists())
        self.assertFalse(self.make().run_due())

    def test_refresh_persisted_before_me_even_if_network_fails(self):
        self.enroll()
        self.worker.run_due()
        self.now+=3610
        send=self.http.request
        def flaky(method,path,params,bearer=None):
            if path=="/me":raise hh.HhError("TEMPORARY-DETAIL",502)
            if path=="/token":
                return dict(access_token="fresh",refresh_token="rotated",expires_in=7200)
            raise AssertionError
        with patch.object(self.http,"request",flaky):
            self.worker.run_due()
        self.assertTrue(self.worker.status()["enabled"])
        self.assertNotIn("TEMPORARY",str(self.worker.status()))
        self.worker=self.make()
        self.now+=300
        with patch.object(self.http,"request",wraps=send) as calls:
            self.worker.run_due()
        self.assertTrue(any(c.args[1]=="/me" and c.args[3]=="fresh" for c in calls.call_args_list))
        self.assertFalse(any(c.args[1]=="/token" for c in calls.call_args_list))
        self.assertEqual(self.current()["revision"],1)

    def test_network_offline_retries_no_overwrite_and_empty_snapshot(self):
        self.enroll()
        self.worker.run_due()
        original=self.current()
        self.now+=60
        self.worker.request_now()
        with patch.object(self.http,"request",side_effect=hh.HhError("private text",429)):
            self.worker.run_due()
        self.assertEqual(self.worker.status()["state"],"retry")
        self.assertEqual(self.current(),original)
        self.assertTrue(self.worker.status()["enabled"])
        self.now+=300
        send=self.http.request
        def empty(method,path,params,bearer=None):
            if path==hh.ACTIVE:return dict(items=[],pages=0,found=0,page=0)
            return send(method,path,params,bearer)
        with patch.object(self.http,"request",empty):
            self.worker.run_due()
        self.assertEqual(self.worker.status()["state"],"empty")
        self.assertEqual(self.current(),original)

    def test_busy_fetch_does_not_lock_dashboard_or_revive_after_disable(self):
        self.enroll()
        started=threading.Event()
        resume=threading.Event()
        send=self.http.request
        def wait(method,path,params,bearer=None):
            if path==hh.ACTIVE:
                started.set()
                resume.wait(4)
            return send(method,path,params,bearer)
        with patch.object(self.http,"request",wait):
            thread=threading.Thread(target=self.worker.run_due)
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(self.app.lock.acquire(timeout=.3))
                self.app.lock.release()
                self.assertFalse(self.worker.run_due())
                self.worker.disable()
            finally:
                resume.set()
                thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.make().status()["enabled"])
        self.assertIsNone(self.current()["current"])

    def test_revision_changed_and_corrupt_state_fail_closed(self):
        self.enroll()
        send=self.http.request
        def manual(method,path,params,bearer=None):
            if path==hh.QUALITY:
                personnel.save(self.app.con,dict(title="Ручной отчёт",slot="current",revision=0,
                                                rows=[dict(name="Пример",views=1)]))
            return send(method,path,params,bearer)
        with patch.object(self.http,"request",manual):
            self.worker.run_due()
        self.assertEqual(self.current()["current"]["title"],"Ручной отчёт")
        hh_settings.hourly_path().write_bytes(b"not-a-real-grant")
        restored=self.make()
        self.assertFalse(restored.status()["enabled"])
        self.assertFalse(restored.run_due())

    def test_auth_failure_is_not_a_network_outage(self):
        self.enroll()
        with patch.object(self.http,"request",side_effect=hh.HhError("revoked",401)):
            self.worker.run_due()
        self.assertEqual(self.make().status()["state"],"reauth")
        self.assertFalse(self.make().status()["enabled"])

    def test_transport_distinguishes_expired_and_transient_errors(self):
        transport=hh.Transport("dev@example.test")
        for code,raw,expected in [(503,b"service down",502),(403,b'{"description":"token_expired"}',401),
                                  (403,b'{"errors":[{"value":"token-revoked"}]}',401)]:
            err=error.HTTPError("https://example.invalid",code,"no",{},io.BytesIO(raw))
            with patch.object(transport.opener,"open",side_effect=err):
                with self.assertRaises(hh.HhError) as caught:
                    if code==503:transport.request("POST","/token",{"grant_type":"refresh_token"})
                    else:transport.request("GET","/me",{},"dummy")
                self.assertEqual(caught.exception.status,expected)

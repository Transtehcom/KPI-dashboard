"""HH connector. All HTTP responses are synthetic. No network or employer secrets."""
from contextlib import ExitStack
from http.client import HTTPConnection
import os
import tempfile
import threading
import base64
import hashlib
import json
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit, urlencode

from app import hh_connector as hh, server


def vacancy(i, count=3):
    return {'id':str(i),'name':'Разработчик '+str(i),'area':{'name':'Пермь'},
            'employer':{'id':hh.EMPLOYER},'contacts':{'email':'redacted@example.invalid'},
            'counters':{'responses':count,'views':10,'unread_responses':0,'calls':0,'invitations':2,
                        'resumes_in_progress':1,'invitations_and_responses':count+2}}


class Fixture:
    def __init__(self):
        self.calls=[]
        self.profile={'auth_type':'employer','is_employer':True,'employer':{'id':hh.EMPLOYER}}
        self.next_page=2
        self.expires=3600
        self.no_quality=False

    def request(self, method,path,params,bearer=None):
        self.calls.append((method,path,params,bearer))
        if path=='/token':
            return dict(access_token='private-access-fixture',refresh_token='private-refresh-fixture',
                        expires_in=self.expires,token_type='bearer')
        if path=='/me':
            return self.profile
        if path==hh.ACTIVE:
            page=params['page']
            return dict(items=[vacancy(1 if page==0 else self.next_page)],page=page,pages=2,found=2)
        if path==hh.ARCHIVE:
            return dict(found=42)
        if path==hh.QUALITY:
            if self.no_quality:raise hh.HhError('Нет прав',403)
            return dict(employer_statistics=dict(received=102,average_reply_time=1.5,politeness={'index':97},
                                       viewed_percent=81,replied_percent=42))
        raise AssertionError('Unexpected URL')


class HHConnectorTest(unittest.TestCase):
    def setUp(self):
        self.transport=Fixture()
        self.now=100
        self.session=hh.HhSession('public-fixture','private-fixture',self.transport,clock=lambda:self.now)

    def begin(self):
        uri=self.session.begin('alpha')
        self.assertNotIn('private-fixture',uri)
        parts=urlsplit(uri)
        self.assertEqual(parts.scheme,'https')
        self.assertEqual(parts.netloc,'hh.ru')
        self.assertEqual(parts.path,'/oauth/authorize')
        self.params=parse_qs(parts.query)
        self.assertEqual(self.params['redirect_uri'],[hh.CALLBACK])
        return self.params['state'][0]

    def connect(self):
        state=self.begin()
        self.session.finish('alpha',state,'code-fixture')

    def test_browser_state_and_verifier(self):
        state=self.begin()
        for owner,candidate in [('other',state),('alpha','wrong')]:
            with self.assertRaises(hh.HhError):
                self.session.finish(owner,candidate,'code-fixture')
        self.assertFalse(self.transport.calls)
        state=self.begin()
        self.session.finish('alpha',state,'code-fixture')
        with self.assertRaises(hh.HhError):
            self.session.finish('alpha',state,'code-fixture')
        req=self.transport.calls[0][2]
        challenge=base64.urlsafe_b64encode(hashlib.sha256(req['code_verifier'].encode()).digest()).decode().rstrip('=')
        self.assertEqual(self.params['code_challenge'],[challenge])
        self.assertEqual(req['redirect_uri'],hh.CALLBACK)
        self.assertNotIn('private',json.dumps(self.session.status('alpha')))

    def test_wrong_profile_never_imports_data(self):
        for profile in ({'auth_type':'applicant','is_applicant':True},
                        {'auth_type':'employer','is_employer':True,'employer':{'id':'other'}}):
            self.transport.profile=profile
            with self.assertRaises(hh.HhError):self.connect()
            self.assertFalse(self.session.status('alpha')['connected'])
        self.assertFalse(any(c[1]==hh.ACTIVE for c in self.transport.calls))

    def test_expired_state(self):
        state=self.begin()
        self.now+=601
        with self.assertRaises(hh.HhError):self.session.finish('alpha',state,'code')
        self.assertFalse(self.transport.calls)

    def test_preview_whitelist_and_session_binding(self):
        self.connect()
        with self.assertRaises(hh.HhError):self.session.preview('other',0)
        data=self.session.preview('alpha',15)
        self.assertEqual(data['rows'][1]['id'],'2')
        self.assertEqual(data['summary'],{'active':2,'archive':42})
        self.assertEqual(data['quality']['received'],102)
        self.assertEqual(data['quality']['politeness'],97)
        self.assertEqual(data['rows'][0]['calls'],0)
        self.assertNotIn('private',json.dumps(data))
        self.assertNotIn('contacts',json.dumps(data))
        self.assertNotIn('email',json.dumps(data))
        self.assertTrue(all(c[0]=='GET' or c[1]=='/token' for c in self.transport.calls))
        self.assertTrue(all(c[2]['all_accessible']=='true' for c in self.transport.calls if c[1]==hh.ACTIVE))
        with self.assertRaises(hh.HhError):self.session.consume('other',data['key'])
        report=self.session.consume('alpha',data['key'])
        self.assertEqual(report['revision'],15)
        with self.assertRaises(hh.HhError):self.session.consume('alpha',data['key'])
        self.session.clear('alpha')
        with self.assertRaises(hh.HhError):self.session.preview('alpha',16)

    def test_partial_pages_and_repeated_vacancies(self):
        self.connect()
        self.transport.next_page=1
        with self.assertRaises(hh.HhError):self.session.preview('alpha',0)

    def test_optional_stats_and_missing_counters(self):
        self.connect()
        self.transport.no_quality=True
        d=self.session.preview('alpha',0)
        self.assertIsNone(d['quality'])
        self.assertTrue(d['notices'])
        v=vacancy(4)
        del v['counters']['calls']
        self.assertNotIn('calls',hh.vacancy_row(v))
        v['counters']['responses']=-1
        with self.assertRaises(hh.HhError):hh.vacancy_row(v)

    def test_renew_only_after_expiry(self):
        self.connect()
        self.now+=3598
        self.session.preview('alpha',1)
        self.assertEqual(len([c for c in self.transport.calls if c[1]=='/token']),1)
        self.now+=5
        self.session.preview('alpha',1)
        self.assertEqual([x[2]['grant_type'] for x in self.transport.calls if x[1]=='/token'],
                         ['authorization_code','refresh_token'])

    def test_real_transport_cannot_write_or_read_candidates(self):
        t=hh.Transport('test@example.invalid')
        with patch('urllib.request.OpenerDirector.open') as op:
            for verb,endpoint in [('GET','/resumes'), ('GET','/negotiations'), ('GET','/me?bad=1'),
                                  ('DELETE',hh.ACTIVE),('POST',hh.QUALITY),('GET','//example.org'),('GET','/token')]:
                with self.assertRaises(hh.HhError):t.request(verb,endpoint,{},'test')
            op.assert_not_called()


class NativeCallback(unittest.TestCase):
    """The release handles the registered callback itself, without the pilot relay."""

    def setUp(self):
        from app import common, employees
        stack = ExitStack()
        self.addCleanup(stack.close)
        local = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=local))
        stack.enter_context(patch.object(hh.Transport, "request", Fixture().request))
        cfg = {"mode":"live", "hh":{"enabled":True}, "employees":[
            dict(login="boss",name="Администратор",role="manager"),
            dict(login="hr_test",name="HR",role="employee"),
            dict(login="user_test",name="Сотрудник",role="employee")]}
        self.app = server.App(config=cfg,con=common.connect(":memory:"))
        with self.app.con:
            self.app.con.execute("update employees set view_personnel=1 where login='hr_test'")
        employees.apply(self.app.con,cfg,self.app.rules)
        stack.callback(self.app.con.close)
        self.assertIsNotNone(self.app.hh)
        class Handler(server.Handler):
            pass
        Handler.app = self.app
        self.site = stack.enter_context(server.DashboardHTTPServer(("127.0.0.1",0), Handler))
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        stack.callback(self.site.shutdown)
        self.owner = self.app.new_session("boss")
        self.form = dict(contact="admin@example.test",client="testid",secret="private-fiction",remember=False)

    def call(self, uri, data=None, *, status=200, session=None, host="kpi.transtehcom.ru", origin=None):
        headers={"Host":host, "Cookie":"kpi_session="+(self.owner if session is None else session)}
        conn=HTTPConnection("127.0.0.1",self.site.server_port,timeout=4)
        if data is not None:
            headers.update({"Origin":origin or ("https://"+host),"Content-Type":"application/json"})
        if not uri.startswith("/"):
            uri="/api/personnel/hh/"+uri
        try:
            conn.request("GET" if data is None else "POST",uri,None if data is None else json.dumps(data),headers)
            res=conn.getresponse()
            raw=res.read()
            self.assertEqual(res.status,status,uri.split("?")[0])
            self.assertNotIn(b"private-fiction",raw)
            if status==303:
                self.assertEqual(res.headers["Location"],"/#personnel")
                self.assertEqual(res.headers["Referrer-Policy"],"no-referrer")
                self.assertEqual(res.headers["Cache-Control"],"no-store")
                self.assertFalse(raw)
                return
            return json.loads(raw)
        finally:
            conn.close()

    def authorize(self):
        self.call("configure",self.form)
        target=self.call("begin",{})["url"]
        values=parse_qs(urlsplit(target).query)
        self.assertEqual(values["redirect_uri"],[hh.CALLBACK])
        return "/api/hh/callback?" + urlencode({"code":"demo","state":values["state"][0]})

    def test_release_route_and_privilege_checks(self):
        self.call("configure",self.form,origin="https://other.invalid",status=403)
        self.call("configure",self.form,host="arbitrary.invalid",status=403)
        route=self.authorize()
        self.call(route,session="",status=403)
        self.call(route,session=self.app.new_session("hr_test"),status=403)
        self.call(route,host="other.invalid",status=403)
        self.call(route+"&code=repeated",status=303)
        self.assertFalse(self.call("status")["connected"])
        self.call(route,status=303)
        self.assertTrue(self.call("status")["connected"])
        self.assertFalse(self.call("status")["trial"])
        self.assertNotIn("hh",self.call("/api/personnel",session=self.app.new_session("hr_test")))
        self.call("disconnect",{})
        self.call(route,status=403)
        self.assertFalse(self.call("status")["connected"])

    def test_save_approved_data_access_and_feature_rollback(self):
        self.call(self.authorize(),status=303)
        info=self.call("preview",{})
        result=self.call("save",{"key":info["key"]})["current"]
        self.assertEqual(result["summary"]["active"],2)
        self.assertEqual(result["source"],"hh")
        viewer=self.app.new_session("hr_test")
        self.assertEqual(self.call("/api/personnel",session=viewer)["current"],result)
        self.call("preview",{},session=viewer,status=403)
        self.call("/api/personnel",session=self.app.new_session("user_test"),status=403)
        self.app.hh=None
        self.call("status",status=404)
        self.assertNotIn("hh",self.call("/api/personnel"))
        self.assertEqual(self.call("/api/personnel",session=viewer)["current"],result)

    def test_logout_eviction_and_report_revision(self):
        self.call(self.authorize(),status=303)
        info=self.call("preview",{})
        self.call("/api/personnel",dict(title="Проверка",slot="current",revision=0,
                                        rows=[dict(name="Пример",views=1)]))
        self.call("save",{"key":info["key"]},status=409)
        self.assertEqual(self.call("/api/personnel")["current"]["title"],"Проверка")
        self.call("/api/logout",{})
        self.assertFalse(self.app.hh.users)
        self.call("status",status=401)


    def test_denial_is_reliable_and_import_does_not_compare_unrelated_excel(self):
        for who, code in [("",401),(self.app.new_session("hr_test"),403)]:
            for _ in range(10):
                self.call("preview",{},session=who,status=code)
        self.call("/api/personnel",dict(title="Ручная выгрузка",slot="current",revision=0,
                                        rows=[dict(name="Пример",views=1)]))
        self.call(self.authorize(),status=303)
        approved=self.call("preview",{})
        saved=self.call("save",{"key":approved["key"]})
        self.assertIsNone(saved["previous"])
        self.assertEqual(len(saved["reports"]),2)

    def prepare_hourly(self):
        from app.hh_sync import Hourly
        self.call("configure",dict(self.form,remember=True))
        self.app.hh.hourly=Hourly(self.app,self.app.hh.template)

    @unittest.skipUnless(os.name=="nt","DPAPI")
    def test_hourly_consent_is_scoped_and_survives_logout(self):
        self.prepare_hourly()
        other=self.app.new_session("hr_test")
        status=self.call("status")
        self.assertFalse(status["hourly"]["enabled"])
        for action in ("hourly-enable","hourly-disable","hourly-now"):
            self.call(action,{},session=other,status=403)
            self.call(action,{},session="",status=401)
            self.call(action,{},origin="https://invalid.invalid",status=403)
        target=self.call("hourly-enable",{})["url"]
        values=parse_qs(urlsplit(target).query)
        self.assertFalse(self.call("status")["hourly"]["enabled"])
        route="/api/hh/callback?" + urlencode({"code":"demo","state":values["state"][0]})
        self.call(route,session=other,status=403)
        self.call(route,status=303)
        self.assertFalse(self.call("status")["connected"])
        self.assertTrue(self.call("status")["hourly"]["enabled"])
        self.call("/api/logout",{})
        self.assertTrue(self.app.hh.hourly.run_due())
        self.owner=self.app.new_session("boss")
        status=self.call("status")
        self.assertEqual(status["hourly"]["state"],"updated")
        self.assertNotIn("private-",json.dumps(status))
        self.assertNotIn("hourly",self.call("/api/personnel",session=other))
        self.assertEqual(self.call("/api/personnel",session=other)["current"]["source"],"hh")
        self.call("hourly-now",{})
        self.assertTrue(self.app.hh.hourly.run_due())
        self.assertEqual(self.call("status")["hourly"]["state"],"unchanged")
        self.call("hourly-disable",{})
        self.assertFalse(self.call("status")["hourly"]["enabled"])
        self.assertFalse(self.app.hh.hourly.run_due())
        self.assertEqual(self.call("/api/personnel")["current"]["source"],"hh")

    @unittest.skipUnless(os.name=="nt","DPAPI")
    def test_manual_does_not_opt_in_and_forget_stops_hourly(self):
        self.prepare_hourly()
        target=self.call("begin",{})["url"]
        state=parse_qs(urlsplit(target).query)["state"][0]
        self.call("/api/hh/callback?"+urlencode({"state":state,"code":"demo"}),status=303)
        self.assertFalse(self.call("status")["hourly"]["enabled"])
        self.assertTrue(self.call("hourly-enable",{})["hourly"]["enabled"])
        self.assertFalse(self.call("status")["connected"])
        self.call("forget",{})
        self.assertFalse(self.app.hh.hourly.run_due())
        self.assertFalse(self.call("status")["configured"])

    @unittest.skipUnless(os.name=="nt","DPAPI")
    def test_late_pending_authorization_cannot_reenable_after_disable(self):
        self.prepare_hourly()
        other=self.app.new_session("boss")
        def begin(session):
            target=self.call("hourly-enable",{},session=session)["url"]
            state=parse_qs(urlsplit(target).query)["state"][0]
            return "/api/hh/callback?"+urlencode({"state":state,"code":"demo"})
        first=begin(self.owner)
        second=begin(other)
        self.call(first,status=303)
        self.call("hourly-disable",{})
        self.call(second,session=other,status=403)
        self.assertFalse(self.call("status")["hourly"]["enabled"])

import json
from contextlib import closing
from datetime import date
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from app import workmail, workmail_imap
from app import common, employees, help_requests, mail_credentials
from app.server import Handler


class WorkmailTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = {'database_path':str(Path(tmp.name)/'primary.sqlite')}
        self.owner = {'mailbox':'user@example.com','login':'owner'}

    def test_load_read_only_mask_thread_and_cache(self):
        client = Mock()
        client.list.return_value = ('OK',[b'() "/" INBOX',b'(\\Sent) "/" Sent'])
        client.select.return_value = ('OK',[b'1'])
        mime = b'1 (BODYSTRUCTURE (("APPLICATION" "PDF" ("NAME" "contract.pdf") NIL NIL "BASE64" 1000 NIL ("ATTACHMENT" NIL)) ("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "8BIT" 64 2) "MIXED"))'
        def event(mid, source, time, parent=b''):
            return (b'Message-ID: <'+mid+b'>\r\nFrom: '+source+b'\r\nTo: client@host.com\r\nSubject: Test\r\n'
                    b'Date: Tue, 24 Nov 2026 15:'+time+b':00 +0500\r\n'+parent+b'\r\n')
        h1 = event(b'1@example.net',b'Client Name <client@host.com>',b'06')
        h2 = event(b'2@example.com',b'user@example.com',b'07',b'In-Reply-To: <1@example.net>\r\n')
        plain = b'Client Name: client@host.com https://private.example/path password=t0ps3cret'
        responses = [('OK',[b'10']),('OK',[(b'1 (BODY[HEADER.FIELDS] {64}',h1),b' UID 10)']),
                     ('OK',[mime]),('OK',[(b'1 (BODY[2]',plain)]) ,
                     ('OK',[b'11']),('OK',[(b'1 (UID 11 BODY[HEADER.FIELDS]',h2),b')']),
                     ('OK',[mime]),('OK',[(b'1 (BODY[2]',b'Confirmed')])]
        client.uid.side_effect = responses
        with closing(workmail.connect(self.cfg,self.owner)) as db:
            for msg in workmail_imap.messages(client,self.owner['mailbox'],date.today(),set(),self.cfg):
                db.execute('INSERT INTO messages VALUES (?,?)',(msg['id'],json.dumps(msg)))
            db.commit()
            group, = workmail.threads(db)
            self.assertEqual(group['latencies'],[60])
            with patch.object(workmail.call_analysis,'run_codex',return_value={'result':dict.fromkeys(workmail.FIELDS,'ok')}) as model:
                result = workmail.analyze(group,self.cfg)
                prompt = model.call_args.args[0]
                for secret in ('client@host.com','example.net','Client Name','private.example','t0ps3cret'):
                    self.assertNotIn(secret,prompt)
                self.assertFalse(model.call_args.args[1]['codex_web_search'])
            db.execute('INSERT INTO results VALUES (?,?)',(group['version'],json.dumps(result)))
            db.commit()
        for call in client.select.call_args_list:
            self.assertTrue(call.kwargs['readonly'])
        queries = [call.args[2] for call in client.uid.call_args_list if call.args[0]=='FETCH']
        self.assertIn('(BODY.PEEK[2]<0.96000>)',queries)
        self.assertFalse(any('BODY.PEEK[1]' in q or 'BODY.PEEK[]' in q for q in queries))
        listing = workmail.report(self.cfg,self.owner)
        self.assertEqual((listing['inbound'],listing['outbound'],listing['answered']),(1,1,1))
        self.assertTrue(listing['rows'][0]['ready'])
        self.assertNotIn('messages',listing['rows'][0])
        self.assertEqual(workmail.report(self.cfg,self.owner,group['version'])['analysis'],result)

    def test_same_subject_is_not_a_thread_and_stale_analysis_is_hidden(self):
        with closing(workmail.connect(self.cfg,self.owner)) as db:
            def add(key,parent):
                row={'id':key,'parent':parent,'refs':[],'stamp':'','subject':'Test','body':'text','direction':'in','note':''}
                db.execute('INSERT INTO messages VALUES(?,?)',(key,json.dumps(row)))
            add('a',''); add('b','')
            a,b=workmail.threads(db)
            db.execute('INSERT INTO results VALUES(?,?)',(a['version'],'{"summary":"old"}'))
            add('c',a['messages'][0]['id'])
            updated = workmail.threads(db)
            self.assertEqual(len(updated),2)
            self.assertIsNone(next(t for t in updated if len(t['messages'])==2)['analysis'])

    def handler(self):
        handler=Handler.__new__(Handler)
        handler.app=Mock()
        handler.app.config=self.cfg
        handler.app.con = common.connect(self.cfg['database_path'])
        self.addCleanup(handler.app.con.close)
        handler.app.lock=common.db_lock()
        handler.token=lambda:'test'
        handler.app.con.executemany('INSERT INTO employees(login,name,b24_user_id) VALUES(?,?,?)',
                                    [('owner','Первый',1),('other','Второй',2),('debug','Отладчик',3)])
        handler.app.con.commit()
        return handler

    def test_manager_all_employee_self_and_debugger_is_not_reader(self):
        handler=self.handler()
        with patch.object(mail_credentials,'credential'):
            for login in ('owner','other'):
                mail_credentials.save(handler.app.con, login,login+'@example.com','test')
        for owner in mail_credentials.accounts(handler.app.con):
            with closing(workmail.connect(self.cfg,owner)) as db:
                msg=dict(id='same',parent='',refs=[],stamp='',direction='in',subject=owner['login'],body='masked',note='')
                db.execute('INSERT INTO messages VALUES(?,?)',('same',json.dumps(msg)))
                db.commit()
        def get(login,role='employee',**query):
            handler.app.session_user.return_value={'login':login,'role':role}
            return handler.api_response('GET','/api/mail',query)
        all_rows=get('debug','manager').data
        self.assertEqual(all_rows['inbound'],2)
        self.assertEqual({r['login'] for r in all_rows['rows']},{'owner','other'})
        thread=all_rows['rows'][0]['version']
        self.assertEqual(get('debug','manager',**{'thread':thread}).code,400)
        self.assertEqual(get('owner').data['inbound'],1)
        handler.app.session_user.return_value={'login':'owner'}
        self.assertEqual(handler.api_response('GET','/api/mail',{'login':'other','thread':thread}).code,403)
        self.assertEqual(get('debug').code,403)
        handler.app.session_user.return_value={'login':'debug','role':'manager'}
        self.assertEqual(handler.api_response('GET','/api/mail',{'login':'other','thread':thread}).data['subject'],'other')

    def test_only_current_debugger_can_save_and_no_password_is_returned(self):
        handler=self.handler()
        con=handler.app.con
        help_requests.configure(con,'debug')
        handler.body=lambda:{'login':'owner','mailbox':'USER@example.COM','password':'secret'}
        def post():
            return handler.api_response('POST','/api/staff/workmail',{})
        with patch.object(mail_credentials,'validate') as validate, patch.object(mail_credentials,'credential') as vault:
            handler.app.session_user.return_value={'login':'other','role':'manager'}
            self.assertEqual(post().code,403)
            validate.assert_not_called()
            handler.app.session_user.return_value={'login':'debug','role':'employee'}
            saved = post().data
            self.assertTrue(saved['ok'])
            self.assertEqual(saved['revision'],mail_credentials.binding_for(con,'owner')['revision'])
            vault.assert_called_once_with({'login':'owner','mailbox':'user@example.com'},'secret')
            before=mail_credentials.accounts(con)
            self.assertNotIn('secret',str(before))
            handler.body=lambda:{'login':'other','mailbox':'user@example.com','password':'test'}
            self.assertEqual(post().code,400)
            self.assertEqual(mail_credentials.accounts(con),before)
            validate.side_effect=lambda *_: help_requests.configure(con,'other')
            self.assertEqual(post().code,403)
            self.assertEqual(vault.call_count,1)

    def test_employee_deletion_requires_disconnect_and_keeps_purge_queued(self):
        con = self.handler().app.con
        with patch.object(mail_credentials, 'credential'), patch.object(mail_credentials, 'forget_credential'):
            mail_credentials.save(con, 'owner', 'a@example.com', 'test')
            with self.assertRaises(employees.EmployeeError):
                employees.delete(con, 'owner', 'debug')
            mail_credentials.disconnect(con, mail_credentials.binding_for(con, 'owner'))
            employees.delete(con, 'owner', 'debug')
        self.assertEqual(dict(con.execute('SELECT login,mailbox FROM workmail_purge_queue')), {'owner':'a@example.com'})

    def test_password_refresh_allowed_but_new_address_requires_disconnect(self):
        handler = self.handler()
        con = handler.app.con
        help_requests.configure(con, 'debug')
        handler.app.session_user.return_value = {'login':'debug'}
        def connect(mailbox):
            handler.body = lambda: {'login':'owner','mailbox':mailbox,'password':'updated'}
            return handler.api_response('POST','/api/staff/workmail',{})
        with patch.object(mail_credentials,'validate') as validate, patch.object(mail_credentials,'credential'):
            rev = mail_credentials.save(con,'owner','a@example.com','test')
            con.execute("UPDATE employees SET sellbird_mail_revision=? WHERE login='owner'", (rev,))
            refreshed = connect(' A@EXAMPLE.COM ').data['revision']
            self.assertNotEqual(refreshed, rev)
            staff = employees.listing(con,common.load_rules())['employees']
            self.assertFalse(next(e for e in staff if e['login']=='owner')['sellbird_mail'])
            self.assertEqual(connect('b@example.com').code, 409)
            self.assertEqual(validate.call_count, 1)
            self.assertEqual(mail_credentials.binding_for(con,'owner')['revision'], refreshed)

    def test_disconnect_requires_current_debugger_and_matching_binding(self):
        handler=self.handler()
        con=handler.app.con
        help_requests.configure(con,'debug')
        with patch.object(mail_credentials,'credential'):
            rev=mail_credentials.save(con,'owner','a@example.com','test')
            mail_credentials.save(con,'other','b@example.com','test')
        body={'action':'disconnect','login':'owner','revision':rev}
        handler.body=lambda:dict(body)
        def post():
            return handler.api_response('POST','/api/staff/workmail',{})
        with patch.object(mail_credentials,'forget_credential') as forget, patch.object(mail_credentials,'validate') as validate:
            handler.app.session_user.return_value={'login':'other','role':'manager'}
            self.assertEqual(post().code,403)
            handler.app.session_user.return_value={'login':'debug'}
            body['revision']='stale'
            self.assertEqual(post().code,409)
            forget.assert_not_called()
            body['revision']=rev
            forget.side_effect=OSError()
            self.assertEqual(post().code,400)
            self.assertIsNotNone(mail_credentials.binding_for(con,'owner'))
            forget.side_effect=None
            self.assertEqual(post().code,200)
            self.assertEqual(forget.call_args.args[0]['mailbox'],'a@example.com')
            self.assertEqual(post().code,200)
            self.assertEqual([o['login'] for o in mail_credentials.accounts(con)],['other'])
            handler.app.session_user.return_value={'login':'owner'}
            self.assertEqual(handler.api_response('GET','/api/mail',{}).code,403)
            validate.assert_not_called()

    def test_windows_failure_preserves_previous_binding_and_pilot_migrates_once(self):
        con=self.handler().app.con
        with patch.object(mail_credentials,'account',return_value=self.owner):
            mail_credentials.migrate_pilot(con)
            before=mail_credentials.accounts(con)
            self.assertEqual(len(before),1)
            with patch.object(mail_credentials,'credential',side_effect=OSError), self.assertRaises(OSError):
                mail_credentials.save(con,'owner','new@example.com','test')
            self.assertEqual(mail_credentials.accounts(con),before)
            con.execute('DELETE FROM workmail_accounts')
            mail_credentials.migrate_pilot(con)
            self.assertEqual(mail_credentials.accounts(con),[])

    def test_purge_waits_for_worker_and_erases_only_removed_archive(self):
        con=self.handler().app.con
        other=dict(self.owner,login='other',mailbox='b@example.com')
        for owner in (self.owner,other):
            with closing(workmail.connect(self.cfg,owner)) as archive:
                for table in ('messages','results','state'):
                    archive.execute('INSERT INTO '+table+' VALUES(?,?)',('test','private'))
                archive.commit()
        key=(self.owner['login'],self.owner['mailbox'])
        with patch.object(mail_credentials,'credential'), patch.object(mail_credentials,'forget_credential'):
            mail_credentials.save(con,*key,'test')
            mail_credentials.disconnect(con,mail_credentials.binding_for(con,key[0]))
            workmail.purge_archives(self.cfg,con,{key})
            with self.assertRaises(ValueError):
                mail_credentials.save(con,*key,'test')
            with closing(workmail.connect(self.cfg,self.owner)) as archive:
                self.assertEqual(archive.execute('SELECT count(*) FROM results').fetchone()[0],1)
            workmail.purge_archives(self.cfg,con,set())
            mail_credentials.save(con,*key,'new')
        for owner,expected in ((self.owner,0),(other,1)):
            with closing(workmail.connect(self.cfg,owner)) as archive:
                for table in ('messages','results','state'):
                    self.assertEqual(archive.execute('SELECT count(*) FROM '+table).fetchone()[0],expected)

    def test_new_bindings_start_without_restart_and_replacement_stops_old_worker(self):
        owner = dict(self.owner,revision='first')
        other = dict(owner,login='other')
        refreshed = dict(owner,revision='updated')
        started = {key:threading.Event() for key in [('owner','first'),('other','first'),('owner','updated')]}
        old_exited = threading.Event()
        workers = {}
        def run(config, binding, signal, slot):
            key = (binding['login'],binding['revision'])
            workers[key] = threading.current_thread()
            started[key].set()
            signal.wait(5)
            if key == ('owner','first'):
                old_exited.set()
        stop = Mock()
        stop.is_set.side_effect = [False,False,False,False,True]
        waits = iter([started[('owner','first')],started[('other','first')],old_exited,started[('owner','updated')]])
        def wait(_):
            event = next(waits)
            self.assertTrue(event.wait(3))
            if event is old_exited:
                workers[('owner','first')].join(3)
        stop.wait.side_effect = wait
        with patch.object(mail_credentials,'accounts',side_effect=[[owner],[owner,other],[refreshed,other],[refreshed,other]]), patch.object(workmail,'run',side_effect=run):
            workmail.supervise(self.cfg,self.handler().app.con,stop)

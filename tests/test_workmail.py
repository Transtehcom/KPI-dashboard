import json
from contextlib import closing
from datetime import date
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from app import workmail, workmail_imap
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

    def test_denies_other_accounts_even_if_admin(self):
        handler=Handler.__new__(Handler)
        handler.app=Mock()
        handler.app.config=self.cfg
        handler.app.lock=threading.Lock()
        handler.token=lambda:'test'
        handler.app.session_user.return_value={'login':'other','role':'manager'}
        with patch.object(workmail.mail_credentials,'account',return_value=self.owner):
            self.assertEqual(handler.api_response('GET','/api/mail',{'login':'owner'}).code,403)
            handler.app.session_user.return_value={'login':'owner','role':'manager'}
            self.assertEqual(handler.api_response('GET','/api/mail',{}).code,200)
            self.assertEqual(handler.api_response('GET','/api/mail',{'thread':'stale'}).code,404)

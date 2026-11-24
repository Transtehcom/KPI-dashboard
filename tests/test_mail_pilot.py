import datetime as dt
import unittest
from unittest.mock import Mock

from app.mail_pilot import read_headers, summary


class MailPilotTest(unittest.TestCase):
    def test_reads_custom_and_sent_without_marking_seen(self):
        client = Mock()
        client.list.return_value = ('OK', [b'() "/" INBOX', b'() "/" "Client requests"',
                                           b'(\\Sent) "/" Sent', b'(\\Trash) "/" Trash'])
        incoming = b'Message-ID: <1@outside>\r\nFrom: client@example.net\r\nSubject: Test\r\n'
        outgoing = b'Message-ID: <2@corp>\r\nFrom: alias@example.com\r\nReferences: <1@outside>\r\nSubject: Re: Test\r\n'
        client.select.return_value = ('OK', [b'1'])
        client.uid.side_effect = [('OK', [b'1']), ('OK', [(b'1 FETCH', incoming)]),
                                  ('OK', [b'2']), ('OK', [(b'2 FETCH', incoming)]),
                                  ('OK', [b'3']), ('OK', [(b'3 FETCH', outgoing)])]
        n, msgs = read_headers(client, 'user@example.com', dt.date(2026, 11, 18), dt.date(2026, 11, 24))
        self.assertEqual(n, 3)
        self.assertTrue(all(c.kwargs == {'readonly': True} for c in client.select.call_args_list))
        for call in client.uid.call_args_list:
            if call.args[0] == 'FETCH':
                self.assertIn('BODY.PEEK[HEADER.FIELDS', call.args[2])
        stats = summary(msgs, 'Test')
        self.assertEqual([stats[k] for k in ('Входящих', 'Исходящих', 'Входящих с подтверждённым ответом в выборке')], [1, 1, 1])
        self.assertTrue(stats['Контрольная переписка'][1]['Ответ на входящее из выборки'])
        msgs[1].parent = ''
        self.assertEqual(summary(msgs, 'Test')['Входящих с подтверждённым ответом в выборке'], 0)

"""No real network calls or production credentials."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError,URLError

from app import call_api


class TransportTest(unittest.TestCase):
    def setUp(self):
        self.open=unittest.mock.Mock()
        self.api=call_api.Client('sk-proj-'+'x'*40,opener=self.open)

    def test_limit_feedback_distinguishes_credit_from_throttling(self):
        for code,kind in [('credit_balance_exhausted','credit'),('insufficient_quota','credit'),
                          ('api_key_spend_limit_exceeded','credit'),('project_spend_limit_exceeded','credit'),
                          ('rate_limit_exceeded','transient')]:
            with self.subTest(code=code):
                self.open.open.side_effect=HTTPError('https://api.openai.com',429,'bad',{},
                    io.BytesIO(json.dumps({'error':{'code':code,'message':'never reveal contents'}}).encode()))
                with self.assertRaises(call_api.ApiError) as err:self.api.get_batch('batch_test')
                self.assertEqual(err.exception.kind,kind)
                self.assertNotIn('reveal',str(err.exception))
                self.assertNotIn('sk-',repr(err.exception))

    def test_transport_timeout_is_not_reported_as_credit_exhaustion(self):
        self.open.open.side_effect=URLError('temporary')
        with self.assertRaises(call_api.ApiError) as err:self.api.submit('file-test','run1')
        self.assertEqual(err.exception.kind,'transient')
        self.assertEqual(self.open.open.call_count,1)
        with self.assertRaises(call_api.ApiError):self.api.get_batch('../other')
        self.assertEqual(self.open.open.call_count,1)

    def test_file_and_batch_use_official_endpoint_and_expiration(self):
        self.open.open.side_effect=[io.BytesIO(b'{"id":"file-test"}'),io.BytesIO(b'{"id":"batch_test"}')]
        self.assertEqual(self.api.upload(b'{"test":1}\n'),'file-test')
        self.api.submit('file-test','run1')
        file=self.open.open.call_args_list[0].args[0]
        self.assertEqual(file.full_url,'https://api.openai.com/v1/files')
        self.assertIn(b'name="purpose"',file.data)
        self.assertIn(b'name="expires_after[seconds]"',file.data)
        batch=self.open.open.call_args_list[1].args[0]
        self.assertEqual(batch.full_url,'https://api.openai.com/v1/batches')
        data=json.loads(batch.data)
        self.assertEqual((data['endpoint'],data['completion_window']),('/v1/responses','24h'))
        self.assertEqual(data['metadata']['call_job'],'run1')
        self.assertEqual(data['output_expires_after']['anchor'],'created_at')

    def test_no_keys_from_demo_snapshots_or_other_databases(self):
        with tempfile.TemporaryDirectory() as t, patch.object(call_api,'path',return_value=Path(t)/'key.dpapi'):
            self.assertFalse(call_api.configured({'mode':'live','database_path':str(Path(t)/'dashboard.sqlite')}))
            call_api.path().write_bytes(b'bad')
            for cfg in ({},{'mode':'demo'},{'mode':'live','test_snapshot':1}):
                self.assertIsNone(call_api.client_for(cfg))
            self.assertIsNone(call_api.client_for({'mode':'live','database_path':str(Path(t)/'kpi.sqlite')}))

    def test_confirmed_key_bound_to_the_live_database_and_not_used_after_disconnect(self):
        import os
        if os.name!="nt":
            self.skipTest("Windows DPAPI")
        with tempfile.TemporaryDirectory() as t, patch.object(call_api,'path',return_value=Path(t)/'key.dpapi'):
            cfg={'mode':'live','database_path':str(Path(t)/'main.sqlite')}
            key="sk-proj-"+"a"*64
            with patch.object(call_api.Client,'check') as check:
                call_api.connect(cfg,key,confirmed=True)
            check.assert_called_once()
            self.assertTrue(call_api.configured(cfg))
            self.assertNotIn(key.encode(),call_api.path().read_bytes())
            self.assertNotIn(key,repr(call_api.client_for(cfg)))
            self.assertIsNotNone(call_api.client_for(cfg))
            self.assertIsNone(call_api.client_for({**cfg,'test_snapshot':1}))
            self.assertIsNone(call_api.client_for({**cfg,'database_path':str(Path(t)/'other.sqlite')}))
            call_api.disable(cfg)
            self.assertIsNone(call_api.client_for(cfg))
            self.assertIsNotNone(call_api.client_for(cfg,pending=True))

    def test_invalid_key_and_other_organization_are_not_saved(self):
        cfg={'mode':'live','database_path':'data/kpi.sqlite'}
        with patch.object(call_api,'write_protected') as write,patch.object(call_api.Client,'check') as check:
            with self.assertRaises(ValueError):call_api.connect(cfg,'not-a-key',confirmed=True)
            with self.assertRaises(ValueError):call_api.connect(cfg,'sk-proj-'+'1'*64,confirmed=False)
            check.assert_not_called()
            check.side_effect=call_api.ApiError('access')
            with self.assertRaises(call_api.ApiError):call_api.connect(cfg,'sk-proj-'+'1'*64,confirmed=True)
            write.assert_not_called()

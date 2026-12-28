"""Integration checks with a local-only queue, fake API and fictitious phrases."""
import datetime as dt
import json
import threading
import unittest
from unittest.mock import patch, Mock

from app import call_api, call_analysis, common, daily_calls, transcripts
from app.call_jobs import JobQueue


def result(label="OK"):
    return {"turns":[{"from":1,"to":1,"who":"М"}],"call_type":"продажа","summary":label,
            "offer":{"made":False,"what":None,"kp_promised":False,"price_named":False,"sentences":[]},
            "agreement":{"reached":False,"what":None,"when":None,"sentences":[]},"prices":[],
            "deadlines":[],"objections":[],"tone":{"client":"нейтральный","manager":"нейтральный"},
            "secretary":False,"next_step":None}


def answered(cid,name="API"):
    return {"custom_id":cid,"response":{"status_code":200,"body":{"status":"completed",
            "output":[{"type":"reasoning"},{"type":"message","content":[
              {"type":"output_text","text":json.dumps(result(name),ensure_ascii=False)}]}],
            "usage":{"input_tokens":3400,"output_tokens":1700,"input_tokens_details":{"cached_tokens":2000}}}}}


def failed(cid,code="credit_balance_exhausted"):
    return {"custom_id":cid,"response":{"status_code":429,"body":{"error":{"code":code,"message":"never expose"}}}}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.db=common.connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg={"mode":"live","employees":[{"login":"emp","title":"Менеджер"}]}
        self.q=JobQueue(self.db,self.cfg)
        self.addCleanup(self.q.stop)
        self.api=Mock()
        self.api.upload.return_value="file-in"
        self.api.submit.return_value={"id":"batch_1","status":"validating"}
        self.api.get_batch.return_value={"id":"batch_1","status":"in_progress"}
        self.api.find_batch.return_value=None
        p=patch("app.call_api.client_for",return_value=self.api)
        self.provider=p.start()
        self.addCleanup(p.stop)
        p=patch("app.call_analysis.run_codex",side_effect=lambda *a,**kw:{"model":kw.get("model"),"result":result("subscription"),"attempts":1})
        self.cli=p.start()
        self.addCleanup(p.stop)
        p=patch("app.call_analysis.Pseudonymizer")
        self.mask=p.start()
        self.mask.return_value.mapping={"[ОРГ_1]":"EXAMPLE"}
        self.mask.return_value.mask.side_effect=lambda t:t.replace("EXAMPLE","[ОРГ_1]")
        self.addCleanup(p.stop)
        self.sel=daily_calls.set_settings(self.db,{"enabled":True,"model":"gpt-6.3-astra","effort":"medium","fast":False,"period":"today","revision":0},"manager")
        for i in ("a","b","short","done"):
            text="Алло" if i=="short" else "EXAMPLE обсуждение условий договора и поставки. "*3
            self.db.execute("INSERT INTO call_records(id,dt,duration,emp,direction,file) VALUES(?, '2026-12-24T11:35:10',120,'emp','in','only-test.mp3')",(i,))
            self.db.execute("INSERT INTO call_transcripts(id,text,segments,engine) VALUES(?,?,?,?)",(i,text,json.dumps([[0,1,text]]),transcripts.ENGINE))
        call_analysis.save(self.db,"done",result("earlier"),"М",{},{"model":"local"})

    def add(self):
        with patch("app.daily_calls.os.path.isfile",return_value=True):
            self.queued=daily_calls.enqueue(self.db,self.cfg,dt.datetime(2026,12,24,17,30),
                         selection=self.sel,scheduled_revision=self.sel["revision"])
        if self.queued["job"] is not None:
            self.job=self.queued["job"]["id"]
        return self.queued

    def work(self):
        row=dict(self.db.execute("select * from call_processing_jobs where id=?",(self.job,)).fetchone())
        self.q.update(self.job,status="running")
        self.q.work(row,threading.Event())
        return self.q.get(self.job)

    def send(self):
        self.add()
        state=self.work()
        self.assertEqual(state["status"],"queued",state)
        self.assertTrue(state["batch_pending"])
        self.assertEqual(state['done'],1)
        self.assertEqual(self.cli.call_count,0)
        data=self.api.upload.call_args.args[0]
        self.assertNotIn(b'EXAMPLE',data)
        lines=[json.loads(line) for line in data.splitlines()]
        self.assertEqual(len(lines),2)
        for row in lines:
            self.assertEqual(row["url"],"/v1/responses")
            self.assertEqual(row["body"]["model"],"gpt-6.3-astra")
            self.assertEqual(row["body"]["reasoning"],{"effort":"high"})
            self.assertNotEqual(row["body"].get("service_tier"),"priority")
            self.assertTrue(row["body"]["text"]["format"]["strict"])
            self.assertFalse(row["body"]["store"])
            self.assertNotIn(row['custom_id'],["a","b"])
        return {r['record']:r['custom_id'] for r in self.db.execute('select * from call_batch_items where custom_id is not null')}

    def finish(self, lines, errors=()):
        files={"file-out":lines,"file-err":errors}
        self.api.get_batch.return_value={"status":"completed","id":"batch_1","input_file_id":"file-in",
                                       "output_file_id":"file-out" if lines else None,"error_file_id":"file-err" if errors else None}
        self.api.content.side_effect=lambda f:b"\n".join(call_api.encode(r) for r in files[f])
        return self.work()

    def summary(self,rid):
        return json.loads(self.db.execute("select result from call_analysis where id=?",(rid,)).fetchone()[0])["summary"]

    def test_batch_result_order_usage_and_short_calls(self):
        keys=self.send()
        self.assertEqual(self.work()["status"],"queued")
        job=self.finish([answered(keys["b"],"second"),answered(keys["a"],"first")])
        self.assertEqual((job["status"],job["done"],job["failed"]),("completed",3,0))
        self.assertEqual((self.summary("a"),self.summary("b"),self.summary("done")),("first","second","earlier"))
        self.assertEqual(tuple(self.db.execute("select tokens_in,tokens_out,roles from call_analysis where id='a'").fetchone()),(3400,1700,"М--"))
        self.assertEqual(self.db.execute("select model from call_analysis where id='short'").fetchone()[0],"local")
        self.api.submit.assert_called_once()
        self.cli.assert_not_called()

    def test_credit_exhausted_before_submit_uses_subscription(self):
        self.api.upload.side_effect=call_api.ApiError("credit")
        self.add()
        job=self.work()
        self.assertEqual((job["status"],job["done"]),("completed",3))
        self.assertEqual(self.cli.call_count,2)
        self.assertEqual(self.cli.call_args.kwargs["effort"],"medium")
        self.api.submit.assert_not_called()
        self.assertEqual(self.summary("a"),"subscription")

    def test_partial_credit_fallback_only_for_missing(self):
        ids=self.send()
        job=self.finish([answered(ids['a'])],[failed(ids['b'])])
        self.assertEqual((job["status"],job["done"]),("completed",3))
        self.cli.assert_called_once()
        self.assertEqual((self.summary("a"),self.summary("b")),("API","subscription"))
        self.assertNotIn("never expose",str(job))

    def test_temporary_limit_does_not_consume_subscription(self):
        self.add()
        self.api.upload.side_effect=call_api.ApiError("transient")
        self.assertEqual(self.work()["status"],"queued")
        self.cli.assert_not_called()

    def test_no_key_or_manual_jobs_keep_subscription(self):
        self.job=self.q.create(['a'],model="gpt-6.3-astra",effort="high")['id']
        self.assertEqual(self.work()['status'],'completed')
        self.provider.return_value=None
        self.add()
        self.assertEqual(self.work()['status'],'completed')
        self.api.upload.assert_not_called()
        self.assertEqual(self.cli.call_count,2)

    def test_wait_returns_after_remote_acceptance_and_keeps_job(self):
        self.send()
        with patch("app.daily_calls.time.sleep",side_effect=AssertionError("waited for remote")),patch("builtins.print"):
            self.assertEqual(daily_calls.wait_for_jobs(self.db,self.cfg,self.queued),0)
        again=self.add()
        self.assertTrue(again['reused'])
        self.api.submit.assert_called_once()

    def test_submit_with_no_credit_falls_back_and_remembers_reason(self):
        self.api.submit.side_effect=call_api.ApiError("credit")
        self.add()
        job=self.work()
        self.assertEqual((job["done"],job["failed"],job["subscription_done"],job["local_done"]),(3,0,2,1))
        self.assertIn("подписке",job["message"])
        self.assertEqual(job["batch_reason"],"credit")
        self.api.upload.assert_called_once()
        self.api.submit.assert_called_once()

    def test_ack_loss_then_resume_finds_existing_batch(self):
        self.api.submit.side_effect=call_api.ApiError("transient")
        self.add()
        job=self.work()
        self.assertEqual((job['status'],job['batch_phase']),('queued','submitting'))
        self.q.update(self.job,status='running')
        queue=JobQueue(self.db,self.cfg)
        self.addCleanup(queue.stop)
        self.q=queue
        self.assertEqual(self.q.get(self.job)['status'],'queued')
        self.api.find_batch.return_value={"id":"batch_1","status":"in_progress","input_file_id":"file-in"}
        self.assertEqual(self.work()['batch_phase'],'waiting')
        ids={r['record']:r['custom_id'] for r in self.db.execute('select * from call_batch_items where custom_id is not null')}
        self.assertEqual(self.finish([answered(ids['a']),answered(ids['b'])])['status'],'completed')
        self.api.submit.assert_called_once()
        self.cli.assert_not_called()

    def test_completed_manual_work_not_overwritten_or_recharged(self):
        ids=self.send()
        call_analysis.save(self.db,"a",result("manually checked"),"М",{},{"model":"local"})
        job=self.finish([answered(ids["a"])],[failed(ids["b"])])
        self.assertEqual((job['skipped'],job['done'],job['failed']),(1,2,0))
        self.assertEqual(self.summary("a"),"manually checked")
        self.cli.assert_called_once()

    def test_malformed_answers_cannot_modify_kpi_and_do_not_spend_subscription(self):
        ids=self.send()
        item=answered(ids['a'])
        item['response']['body']['output'][1]['content'][0]['text']='{"secretary":true}'
        job=self.finish([item,answered('unknown')],[failed(ids['b'],'rate_limit_exceeded')])
        self.assertEqual((job["failed"],job["done"]),(2,1))
        self.assertEqual(self.db.execute("select count(*) from call_analysis where id in ('a','b')").fetchone()[0],0)
        self.cli.assert_not_called()

    def test_credit_block_on_batch_level(self):
        self.send()
        self.api.get_batch.return_value={'id':'batch_1','status':'failed','errors':{'data':[{'code':'credit_balance_exhausted'}]}}
        self.assertEqual(self.work()['subscription_done'],2)
        self.assertEqual(self.cli.call_count,2)

    def test_read_error_does_not_repeat_a_paid_submission(self):
        ids=self.send()
        self.api.get_batch.side_effect=call_api.ApiError("transient")
        state=self.work()
        self.assertEqual((state['batch_phase'],state['status']),('waiting','queued'))
        self.api.get_batch.side_effect=None
        job=self.finish([answered(i) for i in ids.values()])
        self.assertEqual((job['done'],job['batch_done']),(3,2))
        self.api.submit.assert_called_once()
        self.cli.assert_not_called()

    def test_cancel_pending_batch_prevents_subscription_fallback(self):
        self.send()
        self.q.cancel(self.job)
        self.assertEqual(self.work()['batch_phase'],'cancelling')
        self.api.cancel.assert_called_once_with("batch_1")
        self.api.get_batch.return_value={"status":"cancelled","id":"batch_1"}
        self.assertEqual(self.work()["status"],"cancelled")
        self.cli.assert_not_called()

    def test_integration_status_for_admin_never_exposes_secrets(self):
        state=daily_calls.admin_settings(self.db,self.cfg)
        self.assertTrue(state['batch'])
        self.assertEqual(state['model'],'gpt-6.3-astra')
        self.assertEqual(state['effort'],'medium')
        self.assertFalse(any(key in state for key in ('key','secret','input_file_id','org','remote_id')))

    def test_scheduled_producer_cannot_require_api_secret(self):
        with patch("app.daily_calls.call_api.client_for",side_effect=AssertionError("producer must not decrypt the key")):
            self.add()
        self.assertEqual(self.work()["batch_phase"],"waiting")
        self.api.submit.assert_called_once()

    def test_invalid_manual_batch_request_creates_nothing(self):
        with self.assertRaises(ValueError):
            self.q.create(["a"],batch=True,author="manager")
        self.assertEqual(self.db.execute("select count(*) from call_processing_jobs").fetchone()[0],0)

    def test_cancelled_reserve_never_starts_another_call(self):
        self.send()
        with self.db:
            self.db.execute("update call_api_batches set phase='fallback', reason='credit' where job=?",(self.job,))
        self.q.cancel(self.job)
        self.assertEqual(self.work()['status'],'cancelled')
        self.cli.assert_not_called()

    def test_lost_confirmation_and_failed_lookup_is_not_a_confirmed_credit_error(self):
        self.api.submit.side_effect=call_api.ApiError("transient")
        self.add()
        self.assertEqual(self.work()["batch_phase"],"submitting")
        self.api.find_batch.side_effect=call_api.ApiError("credit")
        job=self.work()
        self.assertEqual(job['status'],'queued')
        self.cli.assert_not_called()
        self.api.submit.assert_called_once()

    def test_quota_block_in_error_file_reuses_only_remaining_calls_after_restart(self):
        ids=self.send()
        self.api.get_batch.return_value={'status':'completed','id':'batch_1','output_file_id':'file-out','error_file_id':'file-err'}
        self.api.content.side_effect=[call_api.encode(answered(ids["a"])),call_api.ApiError("transient")]
        self.assertEqual(self.work()['status'],'queued')
        self.assertEqual(self.summary("a"),"API")
        self.assertEqual(self.finish([answered(ids['a'])],[failed(ids['b'])])['status'],'completed')
        self.cli.assert_called_once()
        self.api.submit.assert_called_once()
        self.assertEqual(self.summary('b'),'subscription')

    def test_fallback_stops_on_subscription_limit(self):
        self.api.upload.side_effect=call_api.ApiError('credit')
        self.cli.side_effect=RuntimeError('usage limit')
        self.add()
        job=self.work()
        self.assertEqual(job['status'],'blocked')
        self.assertIn('подписки',job['message'])
        self.cli.assert_called_once()

    def test_batch_runs_only_on_scheduled_jobs_and_releases_worker_slot(self):
        import time
        self.add()
        self.q.workers=1
        self.q.tick()
        until=time.monotonic()+10
        while self.q.active and time.monotonic()<until:
            time.sleep(.015)
        self.assertFalse(self.q.active)
        state=self.q.get(self.job)
        self.assertEqual((state['status'],state['batch_phase']),('queued','waiting'))
        self.assertNotIn('remote_id',state)
        self.assertNotIn('batch_1',str(state))
        self.assertNotIn('input_id',state)
        ids=[r[0] for r in self.db.execute("SELECT custom_id FROM call_batch_items WHERE status='pending'")]
        self.api.get_batch.return_value={'status':'completed','id':'batch_1','output_file_id':'file-out'}
        self.api.content.return_value=b"\n".join(call_api.encode(answered(k)) for k in ids)
        self.q.tick(now=dt.datetime.now()+dt.timedelta(minutes=3))
        until=time.monotonic()+10
        while self.q.active and time.monotonic()<until:
            time.sleep(.015)
        self.assertEqual(self.q.get(self.job)['status'],'completed')
        self.assertEqual(self.q.get(self.job)['batch_done'],2)
        self.api.submit.assert_called_once()
        self.assertIsNone(self.add()['job'])

    def test_noncredit_key_error_is_not_treated_as_balance_or_missing_results(self):
        self.api.upload.side_effect=call_api.ApiError("access")
        self.add()
        state=self.work()
        self.assertEqual(state["status"],"failed")
        self.assertIn("ключ",state["message"])
        self.cli.assert_not_called()

    def test_explicit_cancellation_before_send_never_dispatches_any_request(self):
        self.add()
        self.q.cancel(self.job)
        self.assertEqual(self.work()["status"],"cancelled")
        self.cli.assert_not_called()
        self.api.upload.assert_not_called()

    def test_explicit_throttle_retries_same_file_without_lookup_or_fallback(self):
        self.api.submit.side_effect=[call_api.ApiError("transient",status=429),{"id":"batch_1","status":"validating"}]
        self.add()
        self.assertEqual(self.work()["batch_phase"],"uploaded")
        self.assertEqual(self.work()["batch_phase"],"waiting")
        self.api.upload.assert_called_once()
        self.api.find_batch.assert_not_called()
        self.cli.assert_not_called()

    def test_cancelled_before_credit_reply_never_uses_reserve(self):
        self.add()
        def decline(file,jid):
            self.q.cancel(self.job)
            raise call_api.ApiError("credit")
        self.api.submit.side_effect=decline
        self.assertEqual(self.work()["status"],"cancelled")
        self.cli.assert_not_called()

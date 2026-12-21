import datetime as dt
import sqlite3
import threading
import unittest
from unittest import mock

from app import sync
from app.common import connect


class StopLoop(Exception):
    pass


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        self.con=connect(':memory:')
        self.addCleanup(self.con.close)
        self.config={'mode':'live','sync':{'interval_minutes':60}}
        self.now=dt.datetime(2026,11,3,15,53)

    def record(self,started,finished,status='ok',message='test'):
        self.con.execute('INSERT INTO sync_log(started,finished,status,message) VALUES(?,?,?,?)',
                         (started,finished,status,message))
        self.con.commit()

    def first_cycle(self,busy=False):
        waits=[]
        def sleep(seconds):
            waits.append(seconds)
            raise StopLoop()
        def fake_import(con,config):
            self.record(self.now.isoformat(),self.now.isoformat())
            return {'status':'ok'}
        with mock.patch('app.sync.threading.Thread') as thread:
            sync.start_scheduler(self.con,self.config)
            loop=thread.call_args.kwargs['target']
        with mock.patch('app.sync.dt.datetime',wraps=dt.datetime) as clock, \
             mock.patch('time.sleep',side_effect=sleep), \
             mock.patch('app.sync.is_running',return_value=busy), \
             mock.patch('app.sync.run',side_effect=fake_import):
            clock.now.return_value=self.now
            with self.assertRaises(StopLoop):
                loop()
        return waits

    def test_restart_immediately_catches_up_a_missed_hour(self):
        self.record('2026-11-03T12:09:26','2026-11-03T12:15:21')
        self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['started'],'2026-11-03T15:53:00')

    def test_no_extra_hour_is_added_to_import_duration(self):
        self.record('2026-11-03T14:50:00','2026-11-03T14:56:00')
        self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['started'],'2026-11-03T15:53:00')

    def test_recent_manual_run_is_respected_and_checked_within_30_seconds(self):
        self.record('2026-11-03T15:40:00','2026-11-03T15:46:00')
        waits=self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['started'],'2026-11-03T15:40:00')
        self.assertLessEqual(waits[0],30)

    def test_busy_run_is_not_started_again(self):
        self.record('2026-11-03T12:09:26','2026-11-03T12:15:21')
        waits=self.first_cycle(busy=True)
        self.assertEqual(sync.last_sync(self.con)['started'],'2026-11-03T12:09:26')
        self.assertLessEqual(waits[0],30)

    def test_failed_import_retries_in_five_minutes(self):
        self.record('2026-11-03T15:40:00','2026-11-03T15:47:00','error')
        self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['status'],'ok')

    def test_access_denied_uses_regular_interval_after_restart(self):
        for code in (401,403):
            with self.subTest(code=code):
                self.record('2026-11-03T15:30:00','2026-11-03T15:40:00','error',
                            f'Ошибка договоров снабжения из 1С: HTTP Error {code}: Unauthorized')
                self.first_cycle()
                self.assertEqual(sync.last_sync(self.con)['status'],'error')
                self.assertEqual(sync.last_sync(self.con)['started'],'2026-11-03T15:30:00')

    def test_access_denied_is_retried_when_regular_interval_is_due(self):
        self.record('2026-11-03T14:50:00','2026-11-03T15:00:00','error',
                    'Ошибка 1С: HTTP Error 401: Unauthorized')
        self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['status'],'ok')

    def test_temporary_server_error_keeps_fast_retry(self):
        self.record('2026-11-03T15:40:00','2026-11-03T15:47:00','error',
                    'Ошибка 1С: HTTP Error 503: Service Unavailable')
        self.first_cycle()
        self.assertEqual(sync.last_sync(self.con)['status'],'ok')

    def test_journal_commit_failure_releases_sync_lock_and_next_cycle_recovers(self):
        conn = mock.Mock(wraps=self.con)
        conn.commit.side_effect = sqlite3.DatabaseError("another row available")
        with mock.patch("app.sync._running", new=threading.Lock()), \
             mock.patch("app.sync.employees.apply"), mock.patch("app.sync.demo.generate",return_value={}):
            with self.assertRaises(sqlite3.DatabaseError):
                sync.run(conn, {"mode":"demo"})
            self.assertFalse(sync.is_running())
            self.assertFalse(self.con.in_transaction)
            self.assertEqual(sync.run(self.con, {"mode":"demo"})["status"], "ok")
            self.assertEqual(self.con.execute("SELECT COUNT(*) FROM sync_log").fetchone()[0], 1)

    def test_disabled_scheduler_has_no_background_thread(self):
        for config in ({'mode':'demo'}, {'mode':'live','sync':{'interval_minutes':0}}):
            with mock.patch('app.sync.threading.Thread') as thread:
                sync.start_scheduler(self.con,config)
            thread.assert_not_called()

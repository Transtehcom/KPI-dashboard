import datetime as dt
import json
import unittest
from unittest import mock

from app.common import connect,load_rules
from app.gpt_access import Access
from app.gpt_privacy import PrivacyContext
from app.gpt_tools import DataTools
from app import operations


class OperationsGPTTest(unittest.TestCase):
    def setUp(self):
        self.con=connect(':memory:')
        self.addCleanup(self.con.close)
        self.config={'employees':[{'login':'boss','name':'Boss','role':'manager'},
                                  {'login':'worker','name':'Worker','position':'supply','role':'employee'}]}
        self.privacy=PrivacyContext()

    def test_staff_is_denied_before_operational_report_read(self):
        tools=DataTools(self.con,self.config,load_rules(),Access(self.config,'worker'))
        with mock.patch('app.operations_views.build') as read:
            with self.assertRaises(ValueError):
                tools.execute('operations_report','{"kind":"sales"}','',None,self.privacy)
            read.assert_not_called()

    def test_admin_gets_deterministic_summary_with_sources(self):
        today=dt.date.today().isoformat()
        operations.capture(self.con,'onec',[{'id':'r','kind':'supply','owner':'worker','status':'ВРаботе','date':today}],[],today+'T08:00:00')
        tools=DataTools(self.con,self.config,load_rules(),Access(self.config,'boss'))
        result=tools.execute('operations_report','{"kind":"supply"}','',None,self.privacy)
        self.assertEqual(result['kind'],'supply')
        self.assertTrue(result['source'])
        self.assertEqual(result['total_records'],1)
        self.assertIn('coverage',result)

    def test_all_records_and_events_are_reachable_without_duplicates(self):
        tools = DataTools(self.con,self.config,load_rules(),Access(self.config,'boss'))
        report = dict.fromkeys(('kind','date_from','date_to','cutoff','history_start','coverage','results'))
        report.update(warnings=[],tiles=[],records=[{'id':f'r{i}'} for i in range(49)],
                      events=[{'id':f'e{i}'} for i in range(65)])
        with mock.patch('app.operations_views.build', return_value=report):
            first = tools.execute('operations_report','{}','',None,self.privacy)
            self.assertEqual((len(first['records']),len(first['events']),first['next_offset']), (49,65,None))
            for row in report['events']:
                row['description'] = 'a' * 1700
            offset = 0
            identities = []
            while offset is not None:
                page = tools.execute('operations_report',json.dumps({'offset':offset}),'',None,self.privacy)
                self.assertLess(len(json.dumps(page,ensure_ascii=False)),55000)
                identities.extend(self.privacy.restore(row['id']) for row in page['records']+page['events'])
                self.assertTrue(page['next_offset'] is None or page['next_offset'] > offset)
                offset = page['next_offset']
            self.assertCountEqual(identities,[row['id'] for row in report['records']+report['events']])

    def test_call_totals_and_pages_use_same_employee_and_dates(self):
        tools = DataTools(self.con,self.config,load_rules(),Access(self.config,'boss'))
        rows = [(str(i),'worker','2026-11-19T12:00:00',i) for i in range(65)]
        rows.extend([('other','boss','2026-11-19T12:00:00',120),('yesterday','worker','2026-11-18T12:00:00',42)])
        self.con.executemany('INSERT INTO call_records(id,emp,dt,duration) VALUES(?,?,?,?)',rows)
        params = dict(date_from='2026-11-19',date_to='2026-11-19',offset=0)
        ids = []
        while params['offset'] is not None:
            page = tools.execute('calls',json.dumps(params),'worker','2026-11',self.privacy)
            self.assertEqual((page['total_count'],page['total_duration_seconds']), (65,sum(range(65))))
            ids.extend(self.privacy.restore(row['id']) for row in page['calls'])
            params['offset'] = page['next_offset']
        self.assertCountEqual(ids,[str(i) for i in range(65)])


if __name__=='__main__':
    unittest.main()

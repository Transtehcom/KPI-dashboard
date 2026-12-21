"""Synthetic fixtures only. No portal or real data is required."""
import unittest
from unittest.mock import patch

from app.bitrix24 import Bitrix24
from app.marketing_source import (Reader, classify, company_audit, in_window,
                                 individual, label_set, comment_flags, lead_rows)


class ReadOnlyTrial(unittest.TestCase):
    def setUp(self):
        self.api=Reader({'webhook':'https://example.test/no-secret'})
        self.co=dict(created='2026-11-02T09:00:00',inn=True,region=True,industry=True,
                     name=True,website=True,source=True,phone=True,email=False,duplicate=False)
        self.extra={'linkdata':{}}
        self.lead=dict(id='11',created='2026-11-07T09:00:00',company='7',excluded=False,conflict=False,
                       tags=['БПЛА'],investment=False,notes={'in_month':{'nonempty':True},'own':{'nonempty':True}},
                       status='Недозвон',reassigned=True)

    def test_strict_read_list_cannot_dispatch_other_methods(self):
        with patch.object(Bitrix24,"call") as api:
            for endpoint in ['batch','crm.lead.update','crm.company.add','crm.timeline.comment.add','tasks.task.delete']:
                with self.assertRaises(PermissionError):
                    self.api.call(endpoint,{})
                with self.assertRaises(PermissionError):
                    self.api.grouped(endpoint,{'a':{'id':42}})
            api.assert_not_called()

    def test_readonly_batch_encodes_nested_values(self):
        with patch.object(Bitrix24,"call",return_value={'result':{'result':{'q0':[]}}}) as api:
            self.api.grouped('crm.timeline.comment.list',{'19':{'filter[ENTITY_ID]':'5&cmd[bad]=update'}})
            self.assertEqual(api.call_args.args[0],'batch')
            self.assertNotIn('&cmd',api.call_args.args[1]['cmd']['q0'])

    def test_age_is_inclusive_and_never_uses_absolute_difference(self):
        self.assertTrue(in_window(self.lead,self.co))
        self.assertFalse(in_window(dict(self.lead,created='2026-11-07T09:00:01'),self.co))
        self.assertEqual(classify(self.lead,dict(self.co,created='2026-11-07T09:00:01'),self.extra)['reason'],'after')
        for inv,expected in [(False,'old'),(True,'review')]:
            self.assertEqual(classify(dict(self.lead,investment=inv),dict(self.co,created='2026-01-01'),self.extra)['reason'],expected)

    def test_filters_and_comments(self):
        self.assertEqual(classify(self.lead,self.co,self.extra)['reason'],'review')
        self.assertEqual(classify(dict(self.lead,excluded=True),self.co,self.extra)['reason'],'non_target')
        self.assertEqual(classify(dict(self.lead,company=None),None,self.extra)['reason'],'no_link')
        for yes,want in [(False,'no_note'),(True,'outside')]:
            lead=dict(self.lead,notes={'in_month':{'nonempty':False},'own':{'nonempty':yes},'any':True})
            self.assertEqual(classify(lead,self.co,self.extra)['reason'],want)

    def test_company_is_enough_without_contact_phone_email_or_website(self):
        co=dict(self.co,website=False,phone=False,email=False)
        for investment in (False,True):
            self.assertEqual(classify(dict(self.lead,investment=investment),co,{})['missing'],[])
            self.assertEqual(classify(dict(self.lead,investment=investment,company=None),None,{})['reason'],'no_link')
        obj=individual([self.lead],'2026-11',False,{'7':co},self.extra,{})[0]
        self.assertEqual((obj['strict'],obj['missing']),('review',[]))
        co['region']=False
        obj=individual([self.lead],'2026-11',False,{'7':co},self.extra,{})[0]
        self.assertEqual((obj['strict'],obj['missing']),('field_issues',['region']))

    def test_deduplicate_within_month_and_separate_investment(self):
        rows=[self.lead,dict(self.lead,id='12'),dict(self.lead,id='13',tags=['Инвестиции'],investment=True),
              dict(self.lead,id='14',created='2026-12-01T10:00:00')]
        actual=individual(rows,'2026-11',False,{'7':self.co},self.extra,{})
        self.assertEqual([x['strict'] for x in actual],['review','repeat'])
        self.assertEqual(len(individual(rows,'2026-11',True,{'7':self.co},self.extra,{})),1)

    def test_duplicate_inn_and_title_with_multiple_requisites(self):
        cos=[dict(ID=i,TITLE=t,COMPANY_TYPE='CUSTOMER',DATE_CREATE='2026-11-01',HAS_PHONE='N',HAS_EMAIL='Y') for i,t in
             [(1,'АБ, ООО'),(2,'аб, ООО'),(3,'ВГ, ООО'),(4,'ВГ, ООО')]]
        req=[{'ENTITY_ID':i,'RQ_INN':'1234567890','ENTITY_TYPE_ID':4} for i in [1,1,2,3]]
        by_id,s,duplicates=company_audit(cos,req,'reg','source',client_types={'CUSTOMER'})
        self.assertEqual(duplicates,[('1','2')])
        self.assertEqual(s['missing']['inn'],1)
        self.assertNotIn('phone',by_id['1'])
        self.assertNotIn('1234567890',repr(s))
        self.assertNotIn('АБ, ООО',repr(by_id))

    def test_only_tagged_leads_and_investments_take_precedence(self):
        leads=[dict(self.lead,id=str(i),tags=tags,investment=(i==4))
               for i,tags in enumerate(([],[' ', ''],['Новая тема'],['EPC','Экспорт'],['БПЛА','Инвестиции']))]
        companies=individual(leads,'2026-11',False,{'7':self.co},self.extra,{})
        projects=individual(leads,'2026-11',True,{'7':self.co},self.extra,{})
        self.assertEqual([(r["id"],r["strict"]) for r in companies],[("2","review"),("3","repeat")])
        self.assertEqual([r["id"] for r in projects],["4"])

    def test_investment_without_a_site_or_contact_still_needs_source_and_comment(self):
        co=dict(self.co,website=False,phone=False,source=False)
        lead=dict(self.lead,investment=True,tags=['Инвестиции'],
                  notes={'in_month':{'nonempty':False},'own':{'nonempty':False}})
        row=individual([lead],'2026-11',True,{'7':co},self.extra,{})[0]
        self.assertEqual(row['missing'],['source'])
        self.assertEqual(set(row['reasons']),{'no_note','field_issues'})
        accepted=classify(dict(self.lead,investment=True),dict(self.co,website=False),self.extra)
        self.assertEqual((accepted['reason'],accepted['missing']),('review',[]))

    def test_company_age_does_not_hide_other_failed_checks(self):
        lead=dict(self.lead,notes={'in_month':{'nonempty':False},'own':{'nonempty':True}})
        obj=classify(lead,dict(self.co,inn=False,created='2026-10-01'),self.extra)
        self.assertEqual(set(obj['reasons']),{'old','outside','field_issues'})
        self.assertEqual(obj['missing'],['inn'])

    def test_task_tags_and_comment_fields(self):
        self.assertEqual(label_set({'4':{'title':'Маркетинг: инструкции'}}),{'маркетинг: инструкции'})
        self.assertEqual(label_set(['Маркетинговые материалы']),{'маркетинговые материалы'})
        self.assertFalse(comment_flags(['[b][/b]<br> '])['nonempty'])

    def test_reject_lead_not_created_by_selected_employee(self):
        with patch.object(self.api,'call',return_value={'result':{'T':{'formLabel':'Теги'}}}), \
             patch.object(self.api,'lead_statuses',return_value={'NEW':{'name':'Не обработан'},'2':{'name':'Не целевой'}}), \
             patch.object(self.api,'listing',return_value=[{'CREATED_BY_ID':8,'ASSIGNED_BY_ID':5,'T':[]}]):
            with self.assertRaisesRegex(ValueError,'авторство'):
                lead_rows(self.api,5,'2026-11-01','2026-12-01')


    def test_attachment_metadata_only(self):
        from app.marketing_source import brief_in_attachments
        replies=[{"result":{"OBJECT_ID":"19"}},{"result":{"NAME":"ТЗ_сайт.docx"}}]
        with patch.object(self.api,"call",side_effect=replies) as api:
            self.assertTrue(brief_in_attachments(self.api,["31"]))
            self.assertEqual([x.args[0] for x in api.call_args_list],["disk.attachedObject.get","disk.file.get"])
        with patch.object(self.api,"call",return_value={"result":{"NAME":"file.xlsx"}}):
            self.assertFalse(brief_in_attachments(self.api,["32"]))
        with patch.object(self.api,"call",side_effect=RuntimeError):
            self.assertIsNone(brief_in_attachments(self.api,["32"]))

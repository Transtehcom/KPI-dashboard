"""Use the office worker contract with an in-memory register. Never open a live workbook."""
import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app import sellbird_office as office


class Register:
    def __init__(self):
        self.rows={1701:["first","","",""]}
        self.lose_response=False

    def reserve(self,n,vals):
        if n in self.rows:
            return False
        self.rows[n]=vals
        if self.lose_response:
            self.lose_response=False
            raise TimeoutError("Lost Google response")
        return True

    def current(self,n):
        return self.rows.get(n)


class OfficeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path=Path(temp.name)
        for name in ("A.pdf","B.pdf"):
            (path/name).write_bytes(b"sample")
        self.state={}
        self.sheet={}
        self.reg=Register()
        self.writes=[]
        self.item={"id":21,"xmlId":"sbr1-"+"a"*32+"-1","assignedById":9,"categoryId":13,
                   "stageId":"DT1050_13:CLIENT","attach":[{"id":11}],"template":490,
                   "rcpt":"Завод","subject":"Вопрос","email":"a@example.test","ufCrm7Mailbody":"Текст",
                   "addressee":"Руководителю","greeting":"Здравствуйте!"}
        self.lost=None
        def call(method,data):
            if method=="crm.item.get":
                return {"item":copy.deepcopy(self.item)}
            self.assertEqual(method,"crm.item.update")
            fields=copy.deepcopy(data["fields"])
            self.writes.append(fields)
            self.assertNotIn("stageId",fields)
            self.assertNotIn("mode",fields)
            if "attach" in fields:
                values=fields["attach"]
                self.assertEqual(values[:-1],self.item["attach"])
                fields["attach"]=values[:-1]+[{"id":11+len(values)}]
            self.item.update(fields)
            if self.lost and self.lost in fields:
                self.lost=None
                raise TimeoutError()
        self.bx=SimpleNamespace(call=call)
        self.worker=SimpleNamespace(
            F={k:k for k in ("num","date","attach","template","letter","addressee","greeting","mode",
                              "email","rcpt","client","subject","intro","executor","mailgreet","sentat")},
            ENTITY=1050, DOC_TEMPLATE={490:21,494:22},TEMPLATES_WITH_TEXT={491,494},
            STAGE_TO_SEND="DT1050_13:CLIENT",STAGE_DRAFT="DT1050_13:NEW",
            ATTACH_BY_TEMPLATE={490:["A.pdf","B.pdf"]},ATTACH_DIR=path,
            load_state=lambda:copy.deepcopy(self.state),save_state=lambda **kv:self.state.update(copy.deepcopy(kv)),
            empty=lambda v:not v,plan=lambda item,crm:{"executor":9},
            general_recipient=lambda org:{"addressee":"Руководителю","greeting":"Здравствуйте!"},
            next_number=lambda bx,reg:max(reg.rows)+1,
            row_values=lambda item,crm:[item["date"],item["rcpt"],item["subject"],"Автор"],
            same=lambda x,y:x==y,title_for=lambda item,u:"Исх. №"+str(u.get("num",item.get("num"))),
            attach_letter=self.pdf)

    def pdf(self,bx,item,crm,dry_run):
        self.assertFalse(dry_run)
        office.applications(self.worker,bx,item,int(item["template"]))
        bx.call("crm.item.update",{"fields":{"letter":{"id":100}}})

    def cycle(self):
        office.process(self.worker,self.bx,copy.deepcopy(self.item),None,self.reg,self.sheet)

    def test_existing_user_files_survive_and_number_only_once(self):
        self.cycle()
        self.cycle()
        self.assertEqual(len(self.reg.rows),2)
        self.assertEqual(self.item["num"],1702)
        self.assertEqual(len(self.item["attach"]),3)
        self.assertEqual(self.item["attach"][0],{"id":11})
        self.assertEqual(self.item["letter"]["id"],100)
        self.assertEqual(self.state["sellbird"][self.item["xmlId"]]["status"],"ready")
        self.assertEqual(self.item["stageId"],"DT1050_13:CLIENT")

    def test_missing_sheet_never_uses_fallback_number(self):
        self.reg=None
        self.cycle()
        self.assertFalse(self.writes)
        self.assertEqual(self.state["sellbird"][self.item["xmlId"]]["status"],"waiting_registry")

    def test_restore_after_remote_number_update_or_sheet_timeout(self):
        self.reg.lose_response=True
        with self.assertRaises(TimeoutError):self.cycle()
        self.lost="num"
        with self.assertRaises(TimeoutError):self.cycle()
        self.cycle()
        self.assertEqual(len(self.reg.rows),2)
        self.assertEqual(self.item["num"],1702)

    def test_no_loss_or_repeat_of_template_files_on_uncertain_response(self):
        self.lost="attach"
        with self.assertRaises(TimeoutError):self.cycle()
        self.cycle()
        self.assertEqual(len(self.item["attach"]),3)

    def test_missing_custom_files_or_unexpected_mode_block_issuance(self):
        self.item["attach"]=[]
        self.cycle()
        self.assertFalse(self.writes)
        self.item["mode"]=500
        self.assertFalse(office.eligible(self.worker,self.item))
        self.assertFalse(office.eligible(self.worker,dict(self.item,mode=None,xmlId="ordinary")))
        self.assertFalse(office.eligible(self.worker,dict(self.item,mode=None,stageId="DT1050_13:UC_SEJVUO")))

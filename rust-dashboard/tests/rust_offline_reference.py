"""Exercise only empty local chat metadata, without model or connector calls."""
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))


def offline(event,args):
    if event in ("socket.connect","socket.getaddrinfo","socket.bind","subprocess.Popen"):
        raise AssertionError("offline fixture")
    if event=="sqlite3.connect" and args[0]!=":memory:":
        raise AssertionError("in-memory database only")


sys.addaudithook(offline)
from app import common, gpt_assistant, gpt_access, workmail


def generate(db):
    cfg=dict(test_snapshot=1,mode="live",staff_rev=0,employees=[
        dict(login="admin",role="manager",name="Администратор"),
        dict(login="staff",role="employee",name='Тест "А"',position="pm",b24_user_id=3,department="ОП"),
        dict(login="other",role="employee",name="Другой",position="tender_lead",department="ОП")])
    db.executescript("""
        CREATE TABLE ttk_rust_snapshot(id INTEGER PRIMARY KEY,staff_rev INTEGER);
        INSERT INTO ttk_rust_snapshot VALUES(1,0);
        INSERT INTO sync_log(finished,status) VALUES('now','ok');
    """)
    gpt_assistant.now=lambda:"2026-03-07T10:00:00.123000"
    service=gpt_assistant.GPTAssistant(db,cfg,{"positions":{}})
    results=[]
    output=dict(cfg=cfg,sql="\n".join(db.iterdump()),steps=results,
                mail={**workmail.overview(cfg,[]),"employees":[]})

    def call(index,op,key="",action=None,value=None,after=None):
        owner=cfg["employees"][index]["login"]
        query={"id":key}
        body={"id":key,"action":action,"value":value}
        if after is not None:
            query["after"]=after
        code=200
        try:
            if op=="chats":
                current=service.shared_chat(owner)
                result={**service.chats(owner),"shared_chat_id":current["id"]}
            elif op=="new":
                result=service.create_chat(owner,shared=True)
            elif op=="manage":
                result=service.manage_chat(owner,key,action,value)
            elif op=="chat":
                result=service.chat(owner,key,after)
            else:
                result=service.preview(owner,key,1)
        except ValueError as exc:
            code,result=400,{"error":str(exc)}
        results.append(dict(index=index,op=op,query=query,body=body,code=code,data=result,
                            scope=gpt_access.Access(cfg,owner).signature))
        return result

    first=call(1,"chats")["shared_chat_id"]
    call(1,"chat",first)
    call(1,"chat",first,after="0")
    call(1,"preview",first)
    call(1,"chat","absent")
    for action,value in (("rename","  "),("group","x"*81),("rename"," Тема "),("group","  Папка "),
                         ("clear_documents",[]),("clear_documents",["absent"]),("rollback","1"),
                         ("rollback",1),("unknown","")):
        call(1,"manage",first,action,value)
    call(1,"chats")
    second=call(1,"new")["id"]
    call(1,"chat",first,after="9")
    call(1,"chat",second,after="9")
    call(1,"chats")
    for index in (2,0):
        call(index,"chats")
        call(index,"chat",first)
        call(index,"manage",first,"delete")
    call(1,"manage",second,"delete")
    call(1,"chats")
    call(1,"manage",first,"group","")
    call(1,"manage",first,"delete")
    call(1,"chats")
    assert db.execute("SELECT COUNT(*) FROM gpt_messages").fetchone()[0]==0
    return output


if __name__=="__main__":
    with common.connect(":memory:") as db:
        print(json.dumps(generate(db),ensure_ascii=False))

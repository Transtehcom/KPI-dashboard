"""Asynchronous call batches. The existing job queue owns scheduling and retries."""
import datetime as dt
import hashlib
import json
import threading
import uuid
from contextlib import contextmanager

from . import call_analysis as analysis, call_api as api
from .common import db_lock


def request_line(custom_id, prompt):
    return api.encode({"custom_id":custom_id, "method":"POST", "url":api.ENDPOINT,
        "body":{"model":api.MODEL, "input":prompt, "store":False, "reasoning":{"effort":"high"},
                "max_output_tokens":8192, "text":{"format":{"type":"json_schema",
                    "name":"call_analysis", "strict":True, "schema":analysis.ANALYSIS_SCHEMA}}}})+b"\n"


def valid(value, spec):
    if "anyOf" in spec:
        return any(valid(value,s) for s in spec["anyOf"])
    if "enum" in spec and value not in spec["enum"]:
        return False
    kind = spec["type"]
    if kind == "object":
        fields = spec["properties"]
        return (isinstance(value,dict) and set(value) == set(fields)
                and all(valid(value[k],schema) for k,schema in fields.items()))
    if kind == "array":
        return isinstance(value,list) and all(valid(v,spec["items"]) for v in value)
    return type(value) is {"integer":int, "string":str, "boolean":bool, "null":type(None)}.get(kind)


def answer(line):
    """Only accept a completed and schema-valid result. Never log the prompt or raw response."""
    response = line.get("response") or {}
    body = response.get("body") or {}
    if line.get("error") or response.get("status_code") != 200 or body.get("error"):
        raise api.ApiError(api.classify(response.get("status_code"),line if line.get("error") else body))
    if body.get("status") != "completed":
        raise api.ApiError("invalid")
    try:
        parts = [piece["text"] for entry in body["output"] if entry["type"]=="message"
                 for piece in entry["content"] if piece["type"]=="output_text"]
        result = json.loads("".join(parts))
    except (ValueError,TypeError,KeyError):
        raise api.ApiError("invalid") from None
    if not valid(result,analysis.ANALYSIS_SCHEMA):
        raise api.ApiError("invalid")
    usage = body.get("usage") or {}
    return result, {"model":api.MODEL, "tokens_in":usage.get("input_tokens"),
                    "tokens_out":usage.get("output_tokens"), "attempts":1}


def stamp(seconds=0):
    return (dt.datetime.now()+dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


def exists(db, jid):
    with db_lock():
        return bool(db.execute("SELECT 1 FROM call_api_batches WHERE job=?", (jid,)).fetchone())


def reserved(db, rid, jid):
    with db_lock():
        return bool(db.execute("""SELECT 1 FROM call_batch_items i JOIN call_processing_jobs j ON j.id=i.job
            WHERE i.record=? AND i.job<>? AND i.status='pending' AND j.status IN ('queued','running','cancelling')""",
            (rid, jid)).fetchone())


def annotate(db, job):
    batch = db.execute("SELECT phase,reason,sent_at FROM call_api_batches WHERE job=?", (job["id"],)).fetchone()
    if batch:
        counts = dict(db.execute("SELECT status,count(*) FROM call_batch_items WHERE job=? GROUP BY status",(job["id"],)))
        job.update(batch_phase=batch["phase"],batch_reason=batch["reason"],batch_sent=batch["sent_at"],
                   batch_pending=batch["phase"] in ("submitting","waiting","cancelling","results"),
                   batch_done=counts.get("api",0),subscription_done=counts.get("subscription",0),
                   local_done=counts.get("local",0))


def _status(db, jid):
    with db_lock():
        return dict(db.execute("SELECT * FROM call_api_batches WHERE job=?", (jid,)).fetchone())


def _change(db,jid,**fields):
    with db_lock(),db:
        db.execute("UPDATE call_api_batches SET "+",".join(k+"=?" for k in fields)+" WHERE job=?",
                   (*fields.values(),jid))


def _item(db,jid,rid,state,*,cid=None,digest=None,error=None):
    db.execute("""INSERT INTO call_batch_items(job,record,status,custom_id,digest,error)
                  VALUES(?,?,?,?,?,?) ON CONFLICT(job,record) DO UPDATE SET status=excluded.status,
                  error=excluded.error,custom_id=excluded.custom_id,digest=excluded.digest""",
               (jid,rid,state,cid,digest,error))


def _counts(db,jid):
    with db_lock():
        counts=dict(db.execute("SELECT status,count(*) FROM call_batch_items WHERE job=? GROUP BY status",(jid,)))
        errors=[dict(id=r[0],message=r[1]) for r in db.execute(
            "SELECT record,error FROM call_batch_items WHERE job=? AND status='failed' LIMIT 50",(jid,))]
    return dict(done=sum(counts.get(k,0) for k in ("api","local","subscription")),
                failed=counts.get("failed",0),skipped=counts.get("skipped",0),
                errors=json.dumps(errors,ensure_ascii=False))


def _later(q,jid,message,seconds=60):
    with db_lock():
        if _status(q.con,jid)["cancel_requested"] and not q.stopped.is_set():
            seconds=min(seconds,10)
        q.update(jid,status="queued",current=None,run_at=stamp(seconds),message=message,**_counts(q.con,jid))
        q.wake.set()


def _finish(q,jid,status=None,message=None):
    with db_lock():
        counts=_counts(q.con,jid)
        state=_status(q.con,jid)
        if state["cancel_requested"]:
            status,message="cancelled","Отменено. Завершённые разборы сохранены."
        if status is None:
            status="completed"
            if counts["failed"]:
                status="completed_with_errors" if counts["done"] or counts["skipped"] else "failed"
        if not message:
            if state["reason"]=="credit":
                message="Кредиты или лимит API исчерпаны. Остаток обработан по подписке."
            else:
                message="Пакетная обработка завершена"
            if counts["failed"]:
                message+=f" · Ошибок {counts['failed']}"
        q.con.execute("UPDATE call_api_batches SET phase='finished',checked_at=? WHERE job=?",(stamp(),jid))
        q.update(jid,status=status,finished=stamp(),current=None,message=message,**counts)


@contextmanager
def _guard(q,rid):
    with db_lock():
        lock=q.call_locks.setdefault(rid,threading.Lock())
    with lock:
        yield


def _prompt(q,row):
    titles={p["login"]:p.get("title") for p in q.config.get("employees", [])}
    prompt,n,mapping=analysis.masked_prompt(json.loads(row["segments"] or "[]"),analysis.metadata(row,titles),
                                           [row["client"] or ""])
    return prompt,n,mapping


def _digest(prompt):
    return hashlib.sha256(prompt.encode()).hexdigest()


def _prepare(q,job,cancel):
    db,jid=q.con,job["id"]
    requests=[]
    with db_lock(),db:
        # A previous attempt failed before submission. Already completed items remain final.
        db.execute("DELETE FROM call_batch_items WHERE job=? AND status='pending'",(jid,))
        kept={r[0] for r in db.execute("SELECT record FROM call_batch_items WHERE job=?",(jid,))}
    for ix,rid in enumerate(json.loads(job["ids"]),1):
        if rid in kept:
            continue
        if cancel.is_set():
            break
        q.update(jid,current=rid,message=f"Подготовка пакета · {ix} из {job['total']}")
        with _guard(q,rid):
            if cancel.is_set():
                break
            q.current.error=None
            row="skipped" if reserved(db,rid,jid) else q.prepare_call(rid,False,cancel)
            if isinstance(row,str):
                if row=="cancelled":
                    break
                with db_lock(),db:
                    _item(db,jid,rid,row,error="Расшифровка недоступна" if row=="failed" else None)
                continue
            if len(row["text"] or "")<int(analysis.settings(q.config)["analyze_min_chars"]):
                analysis.analyze_row(db,q.current.config,dict(row),{})
                with db_lock(),db:
                    _item(db,jid,rid,"local")
                continue
            try:
                prompt,_,_=_prompt(q,row)
                cid=uuid.uuid4().hex
                data=request_line(cid,prompt)
            except Exception:
                with db_lock(),db:
                    _item(db,jid,rid,"failed",error="Не удалось обезличить расшифровку")
                continue
            with db_lock(),db:
                _item(db,jid,rid,"pending",cid=cid,digest=_digest(prompt))
            requests.append(data)
    return b"".join(requests)


def _fallback(q,job,cancel):
    db,jid=q.con,job["id"]
    with db_lock():
        pending=[r[0] for r in db.execute(
            "SELECT record FROM call_batch_items WHERE job=? AND status='pending' ORDER BY rowid",(jid,))]
    for ix,rid in enumerate(pending,1):
        if cancel.is_set() or _status(db,jid)["cancel_requested"]:
            break
        with _guard(q,rid):
            if cancel.is_set():
                break
            q.current.error=None
            q.update(jid,current=rid,message=f"Резерв по подписке Codex · {ix} из {len(pending)}")
            outcome=q.process_call(rid,False,cancel)
            if outcome=="cancelled":
                break
            if outcome=="limit":
                return _finish(q,jid,"blocked","Исчерпаны лимиты API и подписки Codex.")
            with db_lock(),db:
                _item(db,jid,rid,"subscription" if outcome=="ok" else outcome,
                      error="Не удалось разобрать по подписке" if outcome=="failed" else None)
            q.update(jid,**_counts(db,jid))
    if q.stopped.is_set():
        return _later(q,jid,"Ожидание запуска сервера",0)
    return _finish(q,jid)


def _store_result(q,jid,item,line):
    db=q.con
    rid=item["record"]
    result,meta=answer(line)
    with _guard(q,rid):
        with db_lock():
            if rid not in analysis.todo(db,[rid]):
                with db:
                    _item(db,jid,rid,"skipped")
                return
            row=db.execute("""SELECT c.*,t.segments,t.text FROM call_records c JOIN call_transcripts t
                      ON t.id=c.id WHERE c.id=? AND t.engine=? AND t.segments IS NOT NULL""",
                      (rid,analysis.ENGINE)).fetchone()
        if not row:
            raise api.ApiError("changed")
        prompt,n,mapping=_prompt(q,row)
        if _digest(prompt)!=item["digest"]:
            raise api.ApiError("changed")
        roles=analysis.roles_of(result.pop("turns",None),n)
        with db_lock(),db:
            if rid not in analysis.todo(db,[rid]):
                _item(db,jid,rid,"skipped")
                return
            analysis.save(db,rid,result,roles,mapping,meta,commit=False)
            _item(db,jid,rid,"api")


def _batch_credit(batch):
    errors=batch.get("errors") or {}
    return any(api.classify(0,x)=="credit" for x in errors.get("data") or [])


def _read_results(q,jid,batch,client):
    db=q.con
    with db_lock():
        pending={r["custom_id"]:dict(r) for r in db.execute(
            "SELECT * FROM call_batch_items WHERE job=? AND status='pending'", (jid,))}
    credit=_batch_credit(batch)
    failures={}
    for file in ("output_file_id","error_file_id"):
        if not batch.get(file):
            continue
        for line in client.content(batch[file]).splitlines():
            if not line.strip():
                continue
            try:
                response=json.loads(line)
                cid=response["custom_id"]
                if not isinstance(cid,str):
                    raise ValueError()
            except (ValueError,TypeError,KeyError):
                raise api.ApiError("invalid") from None
            if cid not in pending:
                continue
            item=pending[cid]
            try:
                _store_result(q,jid,item,response)
            except api.ApiError as error:
                if error.kind=="credit":
                    credit=True
                else:
                    failures[cid]=error.kind
            else:
                del pending[cid]
    with db_lock(),db:
        for cid,item in pending.items():
            if credit and cid not in failures:
                continue
            reason=failures.get(cid)
            text=("Расшифровка изменилась после отправки" if reason=="changed" else
                  "Пакет не вернул готовый разбор. Проверьте параметры Batch и повторите вручную.")
            _item(db,jid,item["record"],"failed",error=text)
    return credit


def _run(q,job,cancel):
    db,jid=q.con,job["id"]
    row=_status(db,jid)
    if row["phase"]=="fallback":
        if row["cancel_requested"]:
            return _finish(q,jid)
        return _fallback(q,job,cancel)
    if row["phase"]=="finished":
        return
    client=api.client_for(q.config,pending=row["phase"]!="prepare")
    if row["phase"]=="prepare":
        if row["cancel_requested"]:
            return _finish(q,jid)
        requests=_prepare(q,job,cancel)
        if q.stopped.is_set():
            return _later(q,jid,"Продолжим после запуска сервера",0)
        if not requests or cancel.is_set():
            return _finish(q,jid)
        if client is None:
            _change(db,jid,phase="fallback",reason="disabled")
            return _fallback(q,job,cancel)
        file=client.upload(requests)
        _change(db,jid,input_id=file,phase="uploaded",retries=0)
        row=_status(db,jid)
    if client is None:
        raise api.ApiError("access")
    if row["phase"]=="uploaded":
        if row["cancel_requested"]:
            client.discard(row["input_id"])
            return _finish(q,jid)
        # Commit before the POST. On interruption the next pass looks up this exact file.
        _change(db,jid,phase="submitting",sent_at=stamp())
        try:
            remote=client.submit(row["input_id"],jid)
        except api.ApiError as exc:
            if exc.kind=="credit" or exc.status==429:
                # A definite rejection did not create a batch. Throttling reuses the upload.
                _change(db,jid,phase="uploaded")
            raise
    elif row["phase"]=="submitting":
        remote=client.find_batch(row["input_id"],jid)
        if remote is None:
            raise api.ApiError("transient")
    else:
        remote=client.get_batch(row["remote_id"])
    remote_id=api._ident(remote.get("id"),"batch")
    if (row["remote_id"] and remote_id!=row["remote_id"] or
            remote.get("input_file_id",row["input_id"])!=row["input_id"]):
        raise api.ApiError("invalid")
    if not row["remote_id"]:
        _change(db,jid,phase="waiting",remote_id=remote_id,retries=0)
    status=remote.get("status")
    if status in ("validating","in_progress","finalizing","cancelling"):
        state=_status(db,jid)
        if state["cancel_requested"] and status not in ("cancelling","finalizing") and state["phase"]!="cancelling":
            client.cancel(remote_id)
            _change(db,jid,phase="cancelling")
        _change(db,jid,retries=0,checked_at=stamp())
        counts=remote.get("request_counts") or {}
        note="Отмена пакета" if state["cancel_requested"] else "OpenAI Batch · ожидаем результат"
        if counts.get("total"):
            note+=f" · {int(counts.get('completed',0))} из {int(counts['total'])}"
        return _later(q,jid,note)
    if status not in ("completed","expired","failed","cancelled"):
        raise api.ApiError("invalid")
    _change(db,jid,phase="results",checked_at=stamp())
    credit=_read_results(q,jid,remote,client)
    if status=="cancelled" or _status(db,jid)["cancel_requested"]:
        _change(db,jid,cancel_requested=1)
        _finish(q,jid)
    elif credit:
        _change(db,jid,phase="fallback",reason="credit")
    else:
        _finish(q,jid)
    for file in {row["input_id"],remote.get("output_file_id"),remote.get("error_file_id")} - {None}:
        client.discard(file)
    if _status(db,jid)["phase"]=="fallback":
        _fallback(q,job,cancel)


def work(q,job,cancel):
    jid,db=job["id"],q.con
    try:
        _run(q,job,cancel)
    except api.ApiError as exc:
        row=_status(db,jid)
        before_acceptance=not row["remote_id"] and row["phase"] in ("prepare","uploaded")
        if exc.kind=="credit" and before_acceptance:
            _change(db,jid,phase="fallback",reason="credit")
            if row["input_id"]:
                client=api.client_for(q.config,pending=True)
                if client:
                    client.discard(row["input_id"])
            return _fallback(q,job,cancel)
        if exc.kind in ("transient","credit") and row["retries"]<12:
            _change(db,jid,retries=row["retries"]+1)
            return _later(q,jid,"Проверяем состояние Batch без повторной отправки",min(900,60*(row["retries"]+1)))
        reason={"access":"Проверьте ключ и права проекта OpenAI.",
                "size":"Превышен допустимый размер файла.",
                "changed":"Изменилась расшифровка."}.get(exc.kind,"Не удалось подтвердить результат в OpenAI.")
        _finish(q,jid,"failed","Batch · "+reason)

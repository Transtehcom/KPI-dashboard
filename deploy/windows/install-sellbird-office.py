"""Install a narrow hook into the existing, locally managed outgoing-letter service."""
import argparse
import ast
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import time

HELPER=Path(__file__).resolve().parents[2]/"app"/"sellbird_office.py"
NAME="ttk_sellbird_office.py"
TAG="import ttk_sellbird_office as _sellbird"


def patch(text):
    if TAG in text:
        if "_sellbird.process(" not in text or "_sellbird.applications(" not in text:
            raise ValueError("Incomplete installation")
        return text

    def replace(old,new):
        nonlocal text
        if text.count(old)!=1:
            raise ValueError("Unexpected outgoing worker version: "+old[:55])
        text=text.replace(old,new)

    replace("import company_followup\n","import company_followup\n"+TAG+"\n")
    replace("    names = ATTACH_BY_TEMPLATE.get(tpl, [])",
            "    if _sellbird.marked(item):\n        return _sellbird.applications(sys.modules[__name__], bx, item, tpl)\n"
            "    names = ATTACH_BY_TEMPLATE.get(tpl, [])")
    # Keep the built-in pending id, without making later letters wait for a slow PDF.
    replace('        time.sleep(3)\n    if not doc or',
            '        if _sellbird.marked(item):\n            return\n        time.sleep(3)\n    if not doc or')
    replace('    if int(tpl) == 490 and not doc.get("pdfUrlMachine"):',
            '    if _sellbird.marked(item) and not doc.get("pdfUrlMachine"):\n'
            '        return "pdf_error"\n    if int(tpl) == 490 and not doc.get("pdfUrlMachine"):')
    replace('    for item in items:\n        if item.get("stageId") == FINAL_FAIL:',
            '    for item in sorted(items, key=_sellbird.marked):\n        if item.get("stageId") == FINAL_FAIL:')
    replace('        lead_id = item.get("parentId1")','''        if _sellbird.eligible(sys.modules[__name__], item):
            if not dry_run:
                try:
                    _sellbird.process(sys.modules[__name__], bx, item, crm, reg if sheet_ok else None, sheet)
                except Exception as exc:
                    if str(item["id"]) in load_state().get("sellbird_reservations", {}):
                        sheet_ok = False
                    log.warning("Sellbird: письмо %s, нужна повторная сверка (%s)", item["id"], type(exc).__name__)
                    _sellbird.report(sys.modules[__name__], item, "retry")
            continue
        lead_id = item.get("parentId1")''')
    replace('        if item.get("stageId") in (STAGE_DRAFT, STAGE_TO_SEND, STAGE_OFFICE):',
            '        if not _sellbird.marked(item) and item.get("stageId") in (STAGE_DRAFT, STAGE_TO_SEND, STAGE_OFFICE):')
    ast.parse(text)
    return text


def render(original):
    ending="\r\n" if b"\r\n" in original else "\n"
    text=original.decode("utf-8").replace("\r\n","\n")
    return patch(text).replace("\n",ending).encode("utf-8")


def write(path,body):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as t:
        t.write(body)
        t.flush()
        os.fsync(t.fileno())
        tmp=Path(t.name)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def locked(directory):
    import msvcrt
    with (directory/"letters_autofill.lock").open("a+b") as lock:
        end=time.monotonic()+120
        while True:
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
                break
            except OSError:
                if time.monotonic()>end:
                    raise TimeoutError("Active outgoing worker")
                time.sleep(.25)
        yield


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("directory",type=Path)
    parser.add_argument("--expected",required=True)
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--stage",type=Path)
    group.add_argument("--install",action="store_true")
    group.add_argument("--restore",type=Path)
    args=parser.parse_args()
    folder=args.directory.resolve(strict=True)
    worker=folder/"letters_autofill.py"
    if worker.is_symlink() or (folder/NAME).is_symlink():
        raise ValueError("Unexpected service path")
    raw=worker.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=args.expected.lower():
        raise ValueError("Outgoing worker changed; review its current contents first")
    helper=HELPER.read_bytes()
    compile(helper,NAME,"exec")
    if args.stage:
        stage=args.stage.resolve()
        if stage==folder or not stage.is_relative_to(Path.cwd().resolve()):
            raise ValueError("Use an isolated test directory in the checkout")
        stage.mkdir(parents=True,exist_ok=True)
        write(stage/NAME,helper)
        write(stage/worker.name,render(raw))
        return
    with locked(folder):
        if worker.read_bytes()!=raw:
            raise ValueError("Concurrent change")
        backup=folder/"sellbird-worker-backups"
        backup.mkdir(exist_ok=True)
        if args.restore:
            original=args.restore.resolve(strict=True)
            if original.parent!=backup or render(original.read_bytes())!=raw:
                raise ValueError("Backup is not the original of this install")
            write(worker,original.read_bytes())
            print("Original worker restored")
            return
        candidate=render(raw)
        compile(candidate,str(worker),"exec")
        for path in (worker,folder/NAME):
            if path.exists():
                body=path.read_bytes()
                name=path.name+"."+hashlib.sha256(body).hexdigest()[:16]+".bak"
                if not (backup/name).exists():
                    write(backup/name,body)
                if (backup/name).read_bytes()!=body:
                    raise ValueError("Backup mismatch")
        write(folder/NAME,helper)
        write(worker,candidate)
        print("Installed",hashlib.sha256(candidate).hexdigest())


if __name__=="__main__":
    main()

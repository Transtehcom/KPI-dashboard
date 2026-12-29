"""Personal CRM cards and organization-wide duplicate checks for Sellbird."""
import hashlib
import json
import re
import threading
import time
import unicodedata
import uuid
from collections import defaultdict
from urllib.parse import urlsplit


HOUR = 3600
SEARCH_TTL = 24 * HOUR
PAGE = 25
PUBLIC = set(("mail.ru inbox.ru bk.ru list.ru internet.ru mail.ua yandex.ru yandex.kz yandex.com ya.ru "
              "rambler.ru gmail.com googlemail.com outlook.com live.com hotmail.com icloud.com me.com "
              "yahoo.com proton.me protonmail.com vk.com ok.ru t.me telegram.me whatsapp.com wa.me "
              "facebook.com instagram.com linkedin.com youtube.com google.com dzen.ru 2gis.ru "
              "vk.ru avito.ru ozon.ru wildberries.ru").split())
MULTIPART = set("co.uk com.au co.nz co.jp com.cn com.ua net.ua org.ua com.kz com.uz co.in com.tr com.br com.ru net.ru org.ru pp.ru spb.ru msk.ru perm.ru".split())
FORM = re.compile(r"\b(?:ооо|пао|оао|зао|ао|ип|нко|гуп|муп|фгуп|кфх|тоо|llc|ltd|inc)\b")
EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+", re.I)


class NotReady(RuntimeError):
    pass


def folded(value):
    return unicodedata.normalize("NFKC", str(value or "")).casefold().replace("ё","е").strip()


def company_name(value):
    text = re.sub(r"[^\w]+|_", " ", folded(value))
    return "".join(FORM.sub(" ",text).split())


def domain(value):
    text = folded(value)
    try:
        p = urlsplit(text if "://" in text else "//"+text.lstrip("/"))
        host = (p.hostname or "").rstrip(".").encode("idna").decode("ascii")
        if p.username or p.scheme not in ("","http","https") or len(host)>253:
            return ""
        if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]+",host):
            return ""
        labels=host.split(".")
        root=".".join(labels[-2:])
        if root in MULTIPART:
            if len(labels)<3:
                return ""
            root=".".join(labels[-3:])
        return "" if root in PUBLIC else root
    except (UnicodeError, ValueError):
        return ""


def phone(value):
    raw = re.split(r"(?:доб\.?|ext\.?|#)", folded(value))[0]
    digits=re.sub(r"\D","",raw)
    if len(digits)==11 and digits.startswith("8"):
        digits="7"+digits[1:]
    if len(digits)==10 and not raw.startswith("+"):
        digits="7"+digits
    return digits if 7<=len(digits)<=15 and len(set(digits))>1 else ""


def identifiers(record):
    """Only company names are compared on their own. Never match different people by first name."""
    keys=set()
    def add(kind, value):
        if value:
            keys.add(kind+":"+value)
    title=company_name(record.get("name"))
    if len(title)>=2:
        add("company",title)
    for value in record.get("inn",[]):
        number=re.sub(r"[\s-]", "", str(value))
        if re.fullmatch(r"\d{8,14}",number) and len(set(number))>1:
            add("inn",number)
    for value in record.get("web",[]):
        add("site",domain(value))
    for value in record.get("emails",[]):
        for addr in EMAIL.findall(folded(value)):
            add("email",addr)
            add("site",domain(addr.rpartition("@")[2]))
    for value in record.get("phones",[]):
        for raw in re.split(r"[\n;,/]",str(value)):
            add("phone",phone(raw))
    add("external",folded(record.get("external")))
    return keys


def search_text(row):
    words=[row.get("name"),row.get("position"),row.get("city"),row.get("industry")]
    for field in ("inn","web","phones","emails"):
        words.extend(row.get(field,()))
    words.extend(phone(x) for x in row.get("phones",()))
    for link in (*row.get("contacts",()), *row.get("companies",())):
        words.extend((link.get("name"), *link.get("emails",())))
    return folded(" ".join(str(x) for x in words if x))


class Snapshot:
    """Built off-line. Foreign contacts contribute keys, never details in a colleague's card."""
    def __init__(self,users):
        self.users=frozenset(str(x) for x in users)
        self.keys=set()
        self.workspace_keys=set()
        self.firms=defaultdict(dict)
        self.people=defaultdict(dict)
        self.counts={}

    def exclude(self,record):
        self.keys.update(identifiers(record))

    def include_workspaces(self,keys):
        # A local draft creates a Sellbird prospect. It must not be mistaken for a CRM handoff.
        self.workspace_keys.update(keys)

    def company(self,key,owner,record):
        self.exclude(record)
        if str(owner) in self.users:
            self.firms[str(owner)][str(key)]=dict(record,id=str(key),contacts=[])

    def contact(self,key,owner,record,companies):
        self.exclude({k:v for k,v in record.items() if k!="name"})
        owner=str(owner)
        if owner not in self.users:
            return
        cards=[self.firms[owner][k] for k in dict.fromkeys(map(str,companies)) if k in self.firms[owner]]
        item=dict(record,id=str(key))
        for firm in cards:
            firm["contacts"].append(item)
        self.people[owner][str(key)]=dict(item,companies=[{"id":c["id"],"name":c["name"]} for c in cards])


class Directory:
    """CRM snapshots stay in memory. Persist findings and a bounded cache of public sites."""
    def __init__(self,con,clock=time.time,lock=None):
        self.con,self.clock=con,clock
        self.lock=lock or threading.RLock()
        self.snapshot=None
        self.failed_sync=False
        self.stamp=None
        with self.lock,self.con:
            self.con.execute("""CREATE TABLE IF NOT EXISTS pilot_discoveries(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, payload TEXT NOT NULL, created INTEGER NOT NULL)""")
            self.con.execute("""CREATE TABLE IF NOT EXISTS sellbird_search_sites(
                lookup TEXT PRIMARY KEY, checked INTEGER NOT NULL, hosts TEXT NOT NULL)""")
            self.con.execute("DELETE FROM sellbird_search_sites WHERE checked<=?",(self.clock()-SEARCH_TTL,))
        self.reserved=set()
        self.found=defaultdict(list)

    def _active(self):
        return self.snapshot is not None and not self.failed_sync and 0<=self.clock()-self.stamp<HOUR

    def _require(self):
        if not self._active():
            raise NotReady("Справочники обновляются или недоступны. Поиск приостановлен.")

    def publish(self,snapshot):
        from .sellbird_scout_worker import directory_domain
        with self.lock:
            reserved=set()
            found=defaultdict(list)
            for key,uid,body,created in self.con.execute(
                    "SELECT id,owner,payload,created FROM pilot_discoveries ORDER BY rowid DESC"):
                row=json.loads(body)
                keys=identifiers(row)
                # Old dictionary/directory hits stay in storage, never in the lead or draft picker.
                directory_site=any(directory_domain(str(host)) for host in row.get("web",[]))
                if not directory_site and keys.isdisjoint(snapshot.keys):
                    found[uid].append(dict(row,id=key,created=created))
                reserved.update(keys)
            self.reserved,self.found=reserved,found
            self.snapshot=snapshot
            self.stamp=int(self.clock())
            self.failed_sync=False

    def failed(self):
        with self.lock:
            self.failed_sync=True

    @staticmethod
    def _search_key(phrase,city):
        return hashlib.sha256((folded(phrase)+"\n"+folded(city)).encode()).hexdigest()

    def remember_sites(self,phrase,city,hosts):
        """Public domains only. No raw phrases, snippets, contacts, CRM keys or owner IDs."""
        hosts=list(dict.fromkeys(h for h in hosts if domain(h) and re.fullmatch(r"[a-z0-9.-]{3,253}",h)))[:20]
        if not hosts:
            return
        now=int(self.clock())
        with self.lock,self.con:
            self._require()
            self.con.execute("INSERT OR REPLACE INTO sellbird_search_sites VALUES(?,?,?)",
                             (self._search_key(phrase,city),now,json.dumps(hosts)))
            self.con.execute("""DELETE FROM sellbird_search_sites WHERE checked<=? OR rowid IN
                    (SELECT rowid FROM sellbird_search_sites ORDER BY checked DESC,rowid DESC LIMIT -1 OFFSET 64)""",
                             (now-SEARCH_TTL,))

    def recent_sites(self,phrase,city):
        with self.lock:
            self._require()
            now=self.clock()
            row=self.con.execute("""SELECT hosts FROM sellbird_search_sites
                            WHERE lookup=? AND checked>? AND checked<=?""",
                            (self._search_key(phrase,city),now-SEARCH_TTL,now)).fetchone()
            return json.loads(row[0]) if row else []

    def excluded(self,candidate):
        keys=identifiers(candidate)
        with self.lock:
            self._require()
            return (not keys or not keys.isdisjoint(self.snapshot.keys)
                    or not keys.isdisjoint(self.snapshot.workspace_keys) or not keys.isdisjoint(self.reserved))

    def accept(self,uid,candidates):
        return len(self.accepted_rows(uid,candidates))

    def accepted_rows(self,uid,candidates):
        """Recheck under the same lock as the write, including earlier rows in this batch."""
        uid=str(uid)
        with self.lock:
            self._require()
            if uid not in self.snapshot.users:
                raise PermissionError
            added=[]
            pending=set()
            with self.con:
                for row in candidates:
                    keys=identifiers(row)
                    if self.excluded(row) or not keys.isdisjoint(pending):
                        continue
                    key,now=uuid.uuid4().hex,int(self.clock())
                    self.con.execute("INSERT INTO pilot_discoveries VALUES(?,?,?,?)",
                                     (key,uid,json.dumps(row,ensure_ascii=False),now))
                    pending.update(keys)
                    added.append(dict(row,id=key,created=now))
            self.reserved.update(pending)
            self.found[uid][:0]=reversed(added)
            return added

    def page(self,uid,kind,query="",offset=0,*,limit=PAGE):
        uid=str(uid)
        if kind not in ("companies","contacts","new") or type(offset) is not int or not 0<=offset<=100000:
            raise ValueError
        with self.lock:
            active=self._active()
            state=dict(ready=active,updated=self.stamp,failed=self.failed_sync)
            if not active or uid not in self.snapshot.users:
                return dict(state,items=[],total=0,counts=dict(companies=0,contacts=0,new=0))
            views={"companies":self.snapshot.firms.get(uid,{}).values(),
                   "contacts":self.snapshot.people.get(uid,{}).values(),"new":self.found.get(uid,())}
            counts={key:len(v) for key,v in views.items()}
            rows=list(views[kind])
        if query:
            q=folded(query)
            number=phone(query) if re.fullmatch(r"[ ()+\d-]+",query) else ""
            rows=[r for r in rows if q in (s:=search_text(r)) or (number and number in s)]
        if kind!="new":
            rows.sort(key=lambda r:(folded(r["name"]),r["id"]))
        return dict(state,items=rows[offset:offset+limit],total=len(rows),counts=counts)


def workspace_keys(parent):
    """Read identity columns only. No draft bodies, mailbox settings or operator workspace."""
    import sqlite3
    from contextlib import closing
    keys=set()
    if not parent.is_dir():
        raise FileNotFoundError("Не найден каталог личных кабинетов.")
    for workspace in parent.iterdir():
        if not re.fullmatch("[a-f0-9]{32}",workspace.name):
            continue
        path=workspace/"data"/"sellbird.db"
        try:
            path.stat()
        except FileNotFoundError:
            continue
        if not path.resolve().is_relative_to(parent.resolve()) or workspace.is_symlink():
            raise ValueError("Недопустимый путь к кабинету.")
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            for name,domain_,site,number,ext in db.execute(
                    "SELECT name,domain,website,phone,external_id FROM companies"):
                keys.update(identifiers(dict(name=name,web=[domain_,site],phones=[number],external=ext)))
            for name,email,number in db.execute("SELECT company,email,phone FROM prospects"):
                keys.update(identifiers(dict(name=name,emails=[email],phones=[number])))
            fields={"address":"emails","domain":"web","phone":"phones"}
            for kind,value in db.execute("SELECT kind,value FROM suppressions"):
                if kind in fields:
                    keys.update(identifiers({fields[kind]:[value]}))
    return keys


if __name__=="__main__":
    from pathlib import Path
    print(json.dumps(sorted(workspace_keys(Path("/home/sellbird/kpi-workspaces/live")))))

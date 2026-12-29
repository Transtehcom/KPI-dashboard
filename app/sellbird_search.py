"""Sellbird discovery. Exclude before visiting a site and again before commit."""
import json
import re
import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit
from .sellbird_scout_worker import directory_domain, destination
from .sellbird_directory import NotReady, SEARCH_TTL, identifiers, domain
from .sellbird_sources import Incomplete, live_keys, wsl_script


def scout(action, payload):
    return wsl_script("sellbird_scout_worker.py",
                      json.dumps([action,payload]).encode(),timeout=65)


def codex_search(phrase,city):
    from .sellbird_operator import linux_path
    data={"phrase":phrase,"city":city,"python":linux_path(Path(sys.executable).resolve())}
    try:
        return wsl_script("sellbird_codex_search.py",json.dumps(data).encode(),timeout=120)
    except subprocess.TimeoutExpired:
        return {"status":"timeout"}
    except (OSError,Incomplete,json.JSONDecodeError):
        return {"status":"unavailable"}


def codex_hits(sites):
    """Only take candidate names and public hostnames. Contacts come from Scout."""
    hits={}
    for row in sites[:10]:
        if not isinstance(row,dict) or not isinstance(row.get("url"),str) or len(row["url"])>2048:
            continue
        url=destination(row["url"])
        if not url:
            continue
        host=urlsplit(url).hostname.encode("idna").decode("ascii").lower().removeprefix("www.")
        root=domain(host)
        if (not root or directory_domain(host) or root=="transtehcom.ru"
                or host.endswith((".local",".internal",".lan",".localhost",".home",".arpa",".onion"))):
            continue
        name=row.get("name")
        name=name.strip()[:160] if isinstance(name,str) else ""
        hits.setdefault(host,dict(web=[host],name=name))
    return list(hits.values())


def public_result(hit):
    """Only public labels and the bare domain. No contacts or internal match records."""
    host=hit["web"][0]
    root=domain(host)
    if (not root or not re.fullmatch(r"[a-z0-9.-]{3,253}",host) or root=="transtehcom.ru"
            or host.endswith((".local",".internal",".lan",".localhost",".home",".arpa",".onion"))):
        host=""
    name=" ".join(str(hit.get("name") or "").split())[:160]
    if "@" in name or "://" in name or re.search(r"(?:\d[ ()+.-]*){7}",name):
        name=""
    return {"host":host,"name":name,"status":"known"}


class Prospecting:
    def __init__(self,directory,provider=scout,peers=live_keys,*,codex=None):
        self.directory,self.provider,self.peers=directory,provider,peers
        self.codex=codex
        self.lock=threading.Lock()
        self._reports={}

    def last_report(self,uid,workspace):
        with self.directory.lock:
            now=self.directory.clock()
            report=self._reports.get((str(uid),workspace))
            if report and 0<=now-report["created"]<SEARCH_TTL:
                return report
        return None

    def _sites(self,phrase,city,authorized,known):
        statuses=set()
        unlocated=[]
        attempts=(False,True) if re.search("[а-яё]",phrase+city,re.I) else (False,)
        for ru in attempts:
            if ru:
                if not authorized():
                    raise PermissionError
                if known({"name":phrase}):
                    return [],False
            result=self.provider("search",dict(phrase=phrase,city=city,ru=ru))
            if isinstance(result,dict):
                hits=result["hits"]
                statuses.add(result["status"])
                if result["status"]=="unlocated":
                    unlocated.extend(hits)
                    continue
            else:
                hits=result
            if hits:
                if not authorized():
                    raise PermissionError
                self.directory.remember_sites(phrase,city,[h["web"][0] for h in hits
                    if not directory_domain(h["web"][0]) and not known(h)])
                return hits,False
        previous=self.directory.recent_sites(phrase,city)
        if previous:
            return [{"web":[host],"city_match":False} for host in previous],True
        if unlocated:
            return unlocated,False
        if "irrelevant" in statuses:
            raise NotReady("Сайтов компаний по этой отрасли не найдено. Уточните товар или услугу.")
        if "unavailable" in statuses:
            raise NotReady("Поисковые сервисы временно недоступны. Повторите поиск позже.")
        raise NotReady("По этому запросу нет результатов. Уточните отрасль или город.")

    def _peer_keys(self):
        try:
            return self.peers()
        except Exception as exc:
            self.directory.failed()
            raise NotReady("Не удалось проверить другие кабинеты. Поиск приостановлен.") from exc

    def find(self,uid,phrase,city,authorized,*,engine="web",workspace=None):
        if not authorized():
            raise PermissionError
        if engine not in ("web","codex") or (engine=="codex" and self.codex is None):
            raise ValueError("Поиск недоступен.")
        phrase,city=phrase.strip(),city.strip()
        if not 3<=len(phrase)<=100 or len(city)>64:
            raise ValueError("Укажите вид деятельности.")
        if not self.lock.acquire(False):
            raise NotReady("Уже идёт поиск. Повторите после его завершения.")
        try:
            with self.directory.lock:
                self.directory._require()
                if str(uid) not in self.directory.snapshot.users:
                    raise PermissionError
            peers=self._peer_keys()
            def known(row):
                return self.directory.excluded(row) or not peers.isdisjoint(identifiers(row))
            # The public search provider sees a category and city only, never a CRM list.
            if known({"name":phrase,"web":[phrase],"emails":[phrase],"inn":[phrase],"phones":[phrase]}):
                return {"added":0,"checked":0,"skipped":0}
            if not re.fullmatch(r"[\w \-–,()]+",phrase+" "+city) or re.search(r"\d{6}",phrase+city):
                raise ValueError("Для поиска укажите отрасль и город без адресов и телефонов.")
            if engine=="codex":
                if sum(c.isdigit() for c in phrase+city)>=6:
                    raise ValueError("Укажите только отрасль и город.")
                reply=self.codex(phrase,city)
                if not authorized():
                    raise PermissionError
                if reply.get("status")!="ok":
                    raise NotReady({"auth":"Администратору нужно обновить вход Codex для Sellbird.",
                                    "limit":"Лимит Codex исчерпан. Доступен обычный поиск.",
                                    "busy":"Codex занят другим запросом. Повторите позже.",
                                    "timeout":"Codex не успел завершить поиск. Доступен обычный поиск."}
                                   .get(reply.get("status"),"Веб-поиск Codex временно недоступен. Попробуйте обычный поиск."))
                hits=codex_hits(reply.get("sites",[]))
                if not hits:
                    raise NotReady("Codex не нашёл официальных сайтов. Уточните отрасль или город.")
                cached=False
            else:
                hits,cached=self._sites(phrase,city,authorized,known)
            if not hits:
                return {"added":0,"checked":0,"skipped":0}
            to_read={}
            domains=set()
            details=[]
            for hit in hits:
                detail=public_result(hit)
                details.append(detail)
                host=detail["host"]
                root=domain(host)
                if not root or directory_domain(host):
                    detail["status"]="reference"
                elif root in domains:
                    detail["status"]="repeat"
                elif not known(hit):
                    detail["status"]="unavailable"
                    to_read[host]=(hit,detail)
                    domains.add(root)
                if len(to_read)==10:
                    break
            if not authorized():
                raise PermissionError
            try:
                pages=self.provider("inspect",dict(hosts=list(to_read),phrase=phrase,city=city)) if to_read else []
            except (OSError,Incomplete,subprocess.TimeoutExpired):
                pages=[]
            if pages:
                peers=self._peer_keys()
            final=[]
            for item in pages:
                host=item["web"][0]
                if host not in to_read:
                    continue
                hit,detail=to_read[host]
                detail["name"]=detail["name"] or public_result(item)["name"]
                if known(hit) or known(item):
                    detail["status"]="known"
                    continue
                industry_ok=bool(item.get("industry_match"))
                city_ok=not city or hit.get("city_match") or item.get("city_match")
                if not (industry_ok and city_ok):
                    detail["status"]=("industry_city" if not industry_ok and not city_ok
                                      else "city" if not city_ok else "industry")
                    continue
                candidate=dict(name=item.get("name") or hit.get("name") or host,
                               industry=phrase,city=city,source="Codex" if engine=="codex" else "Sellbird")
                for k in ("web","inn","phones","emails"):
                    candidate[k]=list(dict.fromkeys(hit.get(k,[])+item.get(k,[])))
                if known(candidate):
                    detail["status"]="known"
                else:
                    detail["status"]="repeat"
                    final.append(candidate)
            with self.directory.lock:
                if not authorized():
                    raise PermissionError
                for saved in self.directory.accepted_rows(uid,final):
                    to_read[saved["web"][0]][1]["status"]="added"
                counts=Counter(r["status"] for r in details)
                now=int(self.directory.clock())
                result={"engine":engine,"checked":len(details),"added":counts["added"],
                        "skipped":len(details)-counts["added"],"cached":cached,
                        "unavailable":counts["unavailable"],"duplicates":counts["known"]+counts["repeat"],
                        "unrelated":sum(counts[k] for k in ("industry","city","industry_city")),
                        "references":counts["reference"],
                        "details":details,"phrase":phrase,"city":city,"created":now}
                if workspace:
                    self._reports={k:r for k,r in self._reports.items() if 0<=now-r["created"]<SEARCH_TTL}
                    self._reports[(str(uid),workspace)]=result
                return result
        finally:
            self.lock.release()

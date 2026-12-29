"""Sellbird discovery. Exclude before visiting a site and again before commit."""
import json
import re
import threading
from .sellbird_scout_worker import directory_domain
from .sellbird_directory import NotReady, identifiers, domain
from .sellbird_sources import live_keys, wsl_script


def scout(action, payload):
    return wsl_script("sellbird_scout_worker.py",
                      json.dumps([action,payload]).encode(),timeout=65)


class Prospecting:
    def __init__(self,directory,provider=scout,peers=live_keys):
        self.directory,self.provider,self.peers=directory,provider,peers
        self.lock=threading.Lock()

    def _sites(self,phrase,city,authorized,known):
        statuses=set()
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

    def find(self,uid,phrase,city,authorized):
        if not authorized():
            raise PermissionError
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
            hits,cached=self._sites(phrase,city,authorized,known)
            if not hits:
                return {"added":0,"checked":0,"skipped":0}
            to_read={}
            domains=set()
            checked=0
            for hit in hits:
                checked+=1
                host=hit["web"][0]
                root=domain(host)
                if root and not directory_domain(host) and root not in domains and not known(hit):
                    to_read[host]=hit
                    domains.add(root)
                if len(to_read)==10:
                    break
            if not authorized():
                raise PermissionError
            pages=self.provider("inspect",dict(hosts=list(to_read),phrase=phrase,city=city)) if to_read else []
            if to_read and not pages:
                raise NotReady("Не удалось открыть найденные сайты компаний. Повторите поиск позже.")
            if pages:
                peers=self._peer_keys()
            final=[]
            unrelated=0
            for item in pages:
                host=item["web"][0]
                if host not in to_read or known(to_read[host]) or known(item):
                    continue
                hit=to_read[host]
                if (not item.get("industry_match") or
                        (city and not (hit.get("city_match") or item.get("city_match")))):
                    unrelated+=1
                    continue
                candidate=dict(name=item.get("name") or hit.get("name") or host,
                               industry=phrase,city=city,source="Sellbird")
                for k in ("web","inn","phones","emails"):
                    candidate[k]=list(dict.fromkeys(hit.get(k,[])+item.get(k,[])))
                if not known(candidate):
                    final.append(candidate)
            with self.directory.lock:
                if not authorized():
                    raise PermissionError
                count=self.directory.accept(uid,final)
            unreachable=max(0,len(to_read)-len(pages))
            return {"checked":checked,"added":count,"skipped":checked-count,
                    "unavailable":unreachable,"unrelated":unrelated,"cached":cached,
                    "duplicates":max(0,checked-count-unreachable-unrelated)}
        finally:
            self.lock.release()

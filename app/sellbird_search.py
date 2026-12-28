"""The only discovery path exposed in the pilot. Exclude before visiting a site and again before commit."""
import json
import re
import threading
from .sellbird_directory import NotReady, identifiers, domain
from .sellbird_sources import live_keys, wsl_script


def scout(action, payload):
    return wsl_script("sellbird_scout_worker.py",
                      json.dumps([action,payload]).encode(),timeout=65)


class Prospecting:
    def __init__(self,directory,provider=scout,peers=live_keys):
        self.directory,self.provider,self.peers=directory,provider,peers
        self.lock=threading.Lock()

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
            query=(phrase+" "+city).strip()
            hits=self.provider("search",query)
            if not hits and re.search("[а-яё]",query,re.I):
                if not authorized():
                    raise PermissionError
                if known({"name":phrase}):
                    return {"added":0,"checked":0,"skipped":0}
                hits=self.provider("search",query+" site:ru")
            if not hits:
                raise NotReady("Поиск не вернул сайтов. Проверьте подключение или уточните запрос.")
            to_read={}
            for hit in hits:
                host=domain(hit["web"][0])
                if host and host not in to_read and not known(hit):
                    to_read[host]=hit
                if len(to_read)==10:
                    break
            if not authorized():
                raise PermissionError
            pages=self.provider("inspect",list(to_read)) if to_read else []
            if pages:
                peers=self._peer_keys()
            final=[]
            for item in pages:
                host=domain(item["web"][0])
                if host not in to_read or known(to_read[host]) or known(item):
                    continue
                hit=to_read[host]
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
            return {"checked":len(hits),"added":count,"skipped":len(hits)-count}
        finally:
            self.lock.release()

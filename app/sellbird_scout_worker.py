"""Isolated Sellbird Scout, launched in WSL for one user-requested search. No mailbox or sender."""
import asyncio
import base64
import json
import logging
import re
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit


def destination(url):
    """Extract the public result locally so the registry is checked before following any link."""
    try:
        page=urlsplit(url)
        if page.hostname in ("bing.com","www.bing.com") and page.path.rstrip("/")=="/ck/a":
            packed=parse_qs(page.query).get("u",[""])[0]
            if packed.startswith("a1"):
                raw=packed[2:]
                if len(raw)>6000:
                    return ""
                url=base64.b64decode(raw+"="*(-len(raw)%4),altchars=b"-_",validate=True).decode()
            else:
                url=packed
            page=urlsplit(url)
        if (page.scheme not in ("http","https") or page.username is not None
                or page.port not in (None,80,443) or not page.hostname
                or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z][a-z0-9-]+",
                                    page.hostname.encode("idna").decode("ascii"))):
            return ""
        return url
    except (ValueError,UnicodeError):
        return ""


def evidence(text):
    """Use published contact details only. Do not retain response bodies or search snippets."""
    def unique(pattern):
        return list(dict.fromkeys(re.findall(pattern,text,flags=re.I)))[:16]
    return dict(inn=unique(r"\bИНН\D{0,6}(\d{9,12})\b"),
                phones=unique(r"(?<!\d)(?:\+7|8)[ ()-]*\d{3}[ ()-]*\d{3}[ \-]*\d\d[ -]*\d\d(?!\d)"),
                emails=unique(r"[\w.+%-]{1,64}@[\w-]+(?:\.[\w-]+)+"))


async def run(action,data):
    from sellbird.agents.scout import Scout
    # No provider keys, model, state manager, scheduled campaigns or email verification.
    scout=Scout(None,None,None,SimpleNamespace())
    if action=="search":
        hits=[]
        try:
            results=await asyncio.wait_for(scout._web_search(data),28)
        except asyncio.TimeoutError:
            return []
        for url,snippet in results:
            url=destination(url)
            if not url:
                continue
            host=scout._extract_domain(url)
            if (not scout._is_candidate_domain(host) or scout._is_noise_domain(host.removeprefix("www."))
                    or not re.fullmatch(r"[\w.-]+",host) or host in {
                        "2gis.ru","rusprofile.ru","checko.ru","list-org.com","yell.ru","avito.ru",
                        "yandex.ru","ya.ru","flamp.ru","zoon.ru","vk.com","hh.ru","cian.ru"}):
                continue
            company=re.search(r'(?:ООО|АО|ОАО|ПАО|ЗАО)\s*["«“]([^"»”]{2,100})["»”]',snippet,re.I)
            hits.append(dict(web=[host],name=company[1] if company else "",**evidence(snippet)))
        return hits
    if action!="inspect" or not isinstance(data,list) or len(data)>10:
        raise ValueError()
    throttle=asyncio.Semaphore(3)
    async def inspect(host):
        if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z][a-z0-9-]+",host) or scout._is_noise_domain(host):
            return
        async with throttle:
            try:
                info=await asyncio.wait_for(scout._scrape_company_info(host),12)
            except (ValueError,OSError,TimeoutError):
                return
        html=info.get("_homepage_html")
        if not html:
            return
        soup=scout._safe_soup(html)
        if soup is None:
            return
        text=soup.get_text(" ",strip=True)[:150000]
        links=[str(a.get("href") or "") for a in soup.select("a[href]")][:500]
        text+=" "+" ".join(x for x in links if x.lower().startswith(("mailto:","tel:")))
        site=urlsplit(info.get("website") or "").hostname
        return dict(name=info.get("name",""),web=list(dict.fromkeys([host,site or host])),**evidence(text))
    return [r for r in await asyncio.gather(*(inspect(h) for h in data)) if r]


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    print(json.dumps(asyncio.run(run(*json.load(sys.stdin)))))

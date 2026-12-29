"""Isolated Sellbird Scout, launched in WSL for one user-requested search. No mailbox or sender."""
import asyncio
import base64
import json
import logging
import re
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, quote_plus, urlsplit


_DIRECTORIES = frozenset({
    "2gis.ru","rusprofile.ru","checko.ru","list-org.com","yell.ru","avito.ru",
    "yandex.ru","ya.ru","flamp.ru","zoon.ru","vk.com","hh.ru","cian.ru",
    "ruwiki.ru","wiktionary.org","wikipedia.org","kartaslov.ru","economicportal.ru",
    "fabricators.ru","soveliy.ru","gov.ru","dic.academic.ru","studfile.net",
    "duckduckgo.com","bing.com","google.com","google.ru","youtube.com",
})


def directory_domain(host):
    host=host.lower().rstrip(".")
    return any(host==d or host.endswith("."+d) for d in _DIRECTORIES)


def matches(value, text):
    """Require the subject itself, not just a generic word like 'производство'."""
    def words(s):
        return re.findall(r"[a-zа-я0-9]+",s.casefold().replace("ё","е"))
    tokens=[w for w in words(value) if len(w)>1]
    if not tokens:
        return not value.strip()
    common={"производство","изготовление","производитель","производители","поставка","поставки",
            "продажа","продажи","услуги","компания","завод","предприятия","магазин","для","ооо",
            "изделия","изделий","продукция","продукции","фабрика","фабрики"}
    subjects=[w for w in tokens if w not in common] or tokens
    corpus=set(words(text))
    def found(w):
        if w in corpus:
            return True
        if len(w)<5 or not re.fullmatch("[а-я]+",w):
            return False
        stem=w[:max(5,len(w)-3)]
        return any(word.startswith(stem) for word in corpus)
    return sum(map(found,subjects)) >= (len(subjects)+1)//2


def city_matches(value,text):
    """Match complete city words, including Russian cases and adjective endings."""
    if not value.strip():
        return True
    def words(s):
        return re.findall(r"[a-zа-я0-9]+",s.casefold().replace("ё","е"))
    parts=[w for w in words(value) if w not in ("г","город","на")]
    corpus=set(words(text))
    adjectives=r"(?:ск|инск|овск)(?:ий|ой|ая|ое|ие|ого|ом|им|их|ую|ому|ими)"
    def found(part):
        if part in corpus:
            return True
        if len(part)<4 or not re.fullmatch("[а-я]+",part):
            return False
        if part.endswith(("ий","ый","ой")):
            base=part[:-2]
            case=r"(?:ого|его|ом|ем|ому|ему|им|ым|ая|яя|ой|ей)"
        elif part.endswith(("ь","й","я","а")):
            base=part[:-1]
            case=r"(?:и|е|у|ю|я|ы|ью|ем|ой|ей|"+adjectives+r")"
        else:
            base=part
            case=r"(?:е|а|у|ом|"+adjectives+r")"
        return any(re.fullmatch(base+case,word) for word in corpus if word.startswith(base))
    return bool(parts) and all(found(w) for w in parts)


async def search_page(scout, engine, query):
    """Use Scout's public-only HTTP client. Keep titles for local relevance checks."""
    encoded=quote_plus(query)
    url,block,anchor,summary={
        "DuckDuckGo":("https://html.duckduckgo.com/html/?q="+encoded,".result",".result__a",".result__snippet"),
        "Bing":("https://www.bing.com/search?q="+encoded+"&count=20","li.b_algo","h2 a",".b_caption p"),
        "Google":("https://www.google.com/search?q="+encoded+"&num=20","div.g","a[href]","div.VwiC3b")
    }[engine]
    response=await scout._fetch(url,timeout=6,retries=1)
    if response is None:
        return None
    soup=scout._safe_soup(response.text)
    if soup is None:
        return None
    rows=[]
    for node in soup.select(block)[:20]:
        target=node.select_one(anchor)
        if not target or not target.get("href"):
            continue
        href=scout._attr_str(target.get("href"))
        try:
            parsed=urlsplit(href)
            if engine=="DuckDuckGo" and "uddg=" in href:
                href=parse_qs(parsed.query).get("uddg",[""])[0]
            if engine=="Google" and parsed.path=="/url":
                href=parse_qs(parsed.query).get("q",[""])[0]
        except ValueError:
            continue
        desc=node.select_one(summary)
        text=target.get_text(" ",strip=True)+" "+(desc.get_text(" ",strip=True) if desc else "")
        rows.append((href,text[:1600]))
    if not rows and not soup.select_one(".no-results, .b_no, #botstuff .card-section"):
        return None
    return rows


async def search_sites(scout, data):
    phrase,city=data["phrase"],data["city"]
    query=(phrase+" "+city).strip()+(" site:ru" if data.get("ru") else "")
    status="unavailable"
    unlocated={}
    for engine in ("DuckDuckGo","Bing","Google"):
        try:
            results=await asyncio.wait_for(search_page(scout,engine,query),7)
        except (TimeoutError,ValueError,OSError):
            continue
        if results is None:
            continue
        if status=="unavailable":
            status="empty"
        hits={}
        for url,snippet in results:
            status="irrelevant"
            url=destination(url)
            if not url:
                continue
            host=scout._extract_domain(url).encode("idna").decode("ascii").lower()
            if (not host or directory_domain(host) or scout._is_noise_domain(host)
                    or not matches(phrase,snippet)):
                continue
            company=re.search(r'(?:ООО|АО|ОАО|ПАО|ЗАО)\s*["«“]([^"»”]{2,100})["»”]',snippet,re.I)
            item=dict(web=[host],name=company[1] if company else "",city_match=city_matches(city,snippet),
                      **evidence(snippet))
            if host not in hits or (item["city_match"] and not hits[host]["city_match"]):
                hits[host]=item
        if any(item["city_match"] for item in hits.values()):
            ranked=sorted(hits.values(),key=lambda item:not item["city_match"])
            return {"status":"ok","hits":ranked}
        unlocated.update(hits)
    if unlocated:
        return {"status":"unlocated","hits":list(unlocated.values())[:10]}
    return {"status":status,"hits":[]}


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
        return await search_sites(scout,data)
    if action!="inspect" or not isinstance(data.get("hosts"),list) or len(data["hosts"])>10:
        raise ValueError()
    throttle=asyncio.Semaphore(3)
    async def inspect(host):
        if (not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z][a-z0-9-]+",host)
                or scout._is_noise_domain(host) or directory_domain(host)):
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
        if site and (directory_domain(site) or scout._is_noise_domain(site)):
            return
        return dict(name=info.get("name",""),web=list(dict.fromkeys([host,site or host])),
                    city_match=city_matches(data["city"],text),industry_match=matches(data["phrase"],text),
                    **evidence(text))
    return [r for r in await asyncio.gather(*(inspect(h) for h in data["hosts"])) if r]


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    print(json.dumps(asyncio.run(run(*json.load(sys.stdin)))))

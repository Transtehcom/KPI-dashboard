/* This page is self-contained so a Wi-Fi-loaded page can keep testing over cellular. */
(() => {
  "use strict";
  const main = document.querySelector("main");
  const {visit, token} = main.dataset;
  main.removeAttribute("data-token");
  const $ = id => document.getElementById(id);
  const keys = ["website","crm","kpi","backup"];
  const labels = {response:"Есть ответ", timeout:"Нет ответа", error:"Ошибка",
                  policy:"Ограничено", unexpected:"Другой ответ"};
  const prefix = "ttk.routecheck.v1.";
  const buffered = new Map(), posting = new Set();
  const elapsed = start => Math.min(180000, Math.max(0, Math.round(performance.now()-start)));
  let sequence = 0, checking = false, current = "", retryTimer, failures = 0;

  function note(head, sub, symbol, state) {
    $("title").textContent = head;
    $("subtitle").textContent = sub;
    $("ring").className = "ring " + state;
    if (symbol) {
      $("meter").textContent = symbol;
      $("dial").setAttribute("stroke-dashoffset","0");
    }
  }

  function progress(results) {
    const n = Object.keys(results).length;
    const ok = keys.filter(k=>results[k]?.status==="response").length;
    $("counter").textContent = n===4 ? "Ответили "+ok+" из 4" : "Проверено "+n+" из 4";
    $("dial").setAttribute("stroke-dashoffset", String(100-n*23));
    $("meter").textContent = n+" / 4";
    for (const key of keys) {
      const row = $(key), result = results[key];
      row.className = "status "+(result?.status || "loading");
      if (!result) { row.textContent="Проверка"; continue; }
      const line=document.createElement("span"), time=document.createElement("small");
      line.textContent=(result.status==="response"?"✓ ":"")+labels[result.status];
      time.textContent=result.ms<1000 ? result.ms+" мс" : (result.ms/1000).toFixed(1).replace(".",",")+" с";
      row.replaceChildren(line,time);
    }
  }

  function stages(entry, name, timing) {
    if (!entry) return;
    function put(key, from, to) {
      const a=entry[from], b=entry[to];
      if (a>0 && b>a && b-a<=180000) timing[key]=Math.round(b-a);
    }
    if (!name) {
      put("dns","domainLookupStart","domainLookupEnd");
      put("total","fetchStart","responseEnd");
    }
    put(name?name+"Connect":"tcp","connectStart",
        entry.secureConnectionStart>0?"secureConnectionStart":"connectEnd");
    put(name?name+"TLS":"tls","secureConnectionStart","connectEnd");
    put(name?name+"Wait":"wait","requestStart","responseStart");
  }

  function urlFor(key, seq) {
    if (key==="crm" || key==="website") {
      const host = key==="crm"?"crm.transtehcom.ru":"transtehcom.ru";
      return "https://"+host+"/favicon.ico?ioscheck=2512-web-"+visit.slice(0,6)+"-"+seq;
    }
    const test = location.hostname==="localhost" || location.hostname==="127.0.0.1";
    const host = test ? location.origin : "https://kpi.transtehcom.ru"+(key==="backup"?":8443":"");
    return host+"/routecheck/ping?visit="+visit+"&seq="+seq+"&target="+key;
  }

  async function measure(key,seq,timing) {
    const echo=key==="kpi" || key==="backup";
    const url=urlFor(key,seq), start=performance.now(), controller=new AbortController();
    let timer, denied=false;
    const policy=e=>{
      if(e.effectiveDirective==="connect-src" && e.blockedURI.startsWith(new URL(url).origin)) denied=true;
    };
    document.addEventListener("securitypolicyviolation",policy);
    try {
      const timeout=new Promise(resolve=>{
        timer=setTimeout(()=>{resolve("timeout"); controller.abort();},11000);
      });
      const attempt=(async()=>{
        try {
          const r=await fetch(url,{mode:echo?"cors":"no-cors",cache:"no-store",
            credentials:"omit",referrerPolicy:"no-referrer",signal:controller.signal});
          // Cross-origin favicons yield opaque responses; no HTTP status can be inferred.
          if (!echo) return r.type==="error"?"error":"response";
          return r.status===200 && !r.redirected && (await r.text())==="ok" ? "response":"unexpected";
        } catch {
          await new Promise(resolve=>setTimeout(resolve,60));
          return denied?"policy":controller.signal.aborted?"timeout":"error";
        }
      })();
      const status=await Promise.race([attempt,timeout]);
      const ms=elapsed(start);
      if (echo && performance.getEntriesByName) {
        const entries=performance.getEntriesByName(url);
        stages(entries[entries.length-1],key,timing);
      }
      return {status,ms};
    } finally {
      clearTimeout(timer);
      document.removeEventListener("securitypolicyviolation",policy);
    }
  }

  function remember(key,report) {
    buffered.set(key,report);
    try { localStorage.setItem(prefix+key,JSON.stringify(report)); } catch {}
  }

  function forget(key) {
    buffered.delete(key);
    try { localStorage.removeItem(prefix+key); } catch {}
  }

  function restore() {
    try {
      const names=Object.keys(localStorage).filter(k=>k.startsWith(prefix));
      for (const name of names) {
        let data;
        try { data=JSON.parse(localStorage.getItem(name)); } catch {}
        if (!data || !Number.isInteger(data.started) || Date.now()-data.started>48*3600*1000) {
          localStorage.removeItem(name);
          continue;
        }
        buffered.set(name.slice(prefix.length),data);
      }
    } catch {}
  }

  function retry() {
    clearTimeout(retryTimer);
    if (!buffered.size) return;
    retryTimer=setTimeout(flush,[1500,3000,6000,12000,30000][Math.min(4,failures++)]);
  }

  async function send(key,report) {
    if (posting.has(key)) return;
    posting.add(key);
    const controller=new AbortController();
    const timer=setTimeout(()=>controller.abort(),4200);
    try {
      const r=await fetch("/routecheck/report",{
        method:"POST",mode:"same-origin",credentials:"omit",referrerPolicy:"same-origin",
        headers:{"Content-Type":"application/json"},body:JSON.stringify(report),
        cache:"no-store",signal:controller.signal,keepalive:true
      });
      if ([400,403,409,413,415].includes(r.status)) {
        forget(key);
        if (key===current) note("Нужна новая проверка","Подключитесь к Wi‑Fi и обновите страницу.","!","pending");
        return;
      }
      if (!r.ok || (await r.json()).ok!==true) throw new Error("no acknowledgement");
      forget(key);
      if (key===current) {
        note("Отчёт передан","Спасибо! Можно закрыть страницу.","✓","success");
        $("again").hidden=sequence>=16;
      }
    } catch {
      if (key===current) {
        note("Верните Wi‑Fi","Оставьте вкладку открытой. Отчёт отправится автоматически, когда связь восстановится.","…","pending");
        $("again").hidden=true;
      }
    } finally {
      clearTimeout(timer);
      posting.delete(key);
    }
  }

  async function flush() {
    clearTimeout(retryTimer);
    await Promise.all([...buffered].map(([key,row])=>send(key,row)));
    if (buffered.size) retry();
    else failures=0;
  }

  async function run() {
    if (checking || sequence>=16 || (current && buffered.has(current))) return;
    checking=true;
    const seq=++sequence, started=Date.now(), start=performance.now();
    const timing={}, results={};
    current=visit+"-"+seq;
    $("again").hidden=true;
    $("number").textContent="Проверка № "+visit.slice(0,6).toUpperCase()+" · "+seq;
    note("Проверяем связь","Оставьте страницу открытой примерно на 15 секунд.","","");
    progress(results);
    if (seq===1 && performance.getEntriesByType) stages(performance.getEntriesByType("navigation")[0],"",timing);
    await Promise.all(keys.map(async key=>{
      try { results[key]=await measure(key,seq,timing); }
      catch { results[key]={status:"error",ms:elapsed(start)}; }
      progress(results);
    }));
    remember(current,{visit,token,seq,results,started,elapsed:elapsed(start),timing});
    note("Передаём отчёт","Ещё несколько секунд. Не закрывайте страницу.","…","pending");
    await flush();
    checking=false;
  }

  const begin=()=>{
    if (document.visibilityState==="hidden" || document.prerendering) return;
    document.removeEventListener("visibilitychange",begin);
    document.removeEventListener("prerenderingchange",begin);
    restore();
    if (buffered.size) void flush();
    void run();
  };
  $("again").addEventListener("click",run);
  window.addEventListener("online",flush);
  window.addEventListener("pageshow",()=>{ if (buffered.size) void flush(); });
  document.addEventListener("visibilitychange",()=>{
    if (!document.hidden && buffered.size) void flush();
  });
  document.addEventListener("visibilitychange",begin);
  document.addEventListener("prerenderingchange",begin);
  begin();
})();

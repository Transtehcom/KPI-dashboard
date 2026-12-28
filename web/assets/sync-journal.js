// Read-only administrator view. The header's existing poller supplies live updates.
(() => {
  "use strict";
  let current = null;
  const sourceFor = line => {
    if (/журнал.*писем|таблица исходящих писем/i.test(line)) return "Журнал писем";
    if (/ЗУП/i.test(line)) return "ЗУП";
    if (/Битрикс\s*24|Б24|crm\.|tasks\.task\.|user\.get/i.test(line)) return "Битрикс24";
    if (/1[СC]|поручений экспедитору/i.test(line)) return "1С";
    return "Дашборд";
  };
  function explanation(text) {
    if (/plain HTTP request was sent to HTTPS port/i.test(text))
      return "Сервер получил обычный HTTP-запрос на порту HTTPS.";
    if (/10061|connection refused/i.test(text))
      return "Соединение отклонено. Это может произойти на сервере или на промежуточном прокси.";
    if (/11001|name resolution|getaddrinfo/i.test(text)) return "Не удалось определить адрес сервера.";
    if (/timed? out|timeout|тайм.?аут/i.test(text)) return "Сервер не ответил за отведённое время.";
    if (/HTTP(?: Error)?\s*40[13]/i.test(text)) return "Источник отклонил запрос. Проверьте права доступа.";
    if (/HTTP(?: Error)?\s*429/i.test(text)) return "Источник временно ограничил число запросов.";
    return "";
  }
  function parse(message) {
    const entries = [];
    let html = false;
    for (const raw of String(message || "").split(/\r?\n/)) {
      const line = raw.trim();
      if (!line) continue;
      if (html && !/^(?:Б24|1[СC]|ЗУП|Журнал|Ошибка|Не завершена|Не загружены|Таблица)/i.test(line)) {
        entries.at(-1).text += "\n" + raw;
        html = !/<\/html>/i.test(line);
        continue;
      }
      html = /<html\b/i.test(line) && !/<\/html>/i.test(line);
      const problem = /ошибк|не (?:загруж|обновл|настроен|удалось|завершен|получен|выполнен)|недоступ|сохранены предыдущ|HTTP(?: Error)?\s*[45]\d\d|WinError|timeout|timed out|предупрежд|пропущен/i.test(line);
      entries.push({source:sourceFor(line), problem, text:line, number:entries.length+1});
    }
    for (const row of entries) row.hint = row.problem ? explanation(row.text) : "";
    return entries;
  }
  function duration(from, to) {
    const time = s => Date.parse(String(s).slice(0,19) + "Z");
    const sec = Math.floor((time(to)-time(from))/1000);
    if (!Number.isFinite(sec) || sec < 0) return "";
    return [sec >= 3600 && Math.floor(sec / 3600) + " ч", sec >= 60 && Math.floor(sec / 60) % 60 + " мин",
      sec % 60 + " с"].filter(Boolean).join(" ");
  }
  const stamp = s => (s || "").slice(0,19).replace("T"," ").replace(/^(\d{4})-(\d{2})-(\d{2})/,"$3.$2.$1");
  const label = run => run.running ? "Обновление идёт" : run.status === "ok" ? "Завершено" : "С ошибками";
  const runKey = run => run.running ? "live" : String(run.id ?? run.finished);
  function node(tag, name, text) {
    const el = document.createElement(tag);
    if (name) el.className = name;
    if (text != null) el.textContent = text;
    return el;
  }
  // All remote diagnostics, including HTML error pages, are rendered as text.
  function entry(row, detailed) {
    const li = node("li",row.problem ? "sj-issue" : "");
    li.append(node("span","sj-num",row.number));
    if (!detailed) {
      li.append(node("div","sj-line",row.text));
      return li;
    }
    const body = node("div","sj-body");
    const first = row.text.split("\n")[0];
    const title = first.split(/:\s/)[0].replace(/^Ошибка\s+/i,"");
    const method = first.match(/\b(?:crm|user|tasks|task|im|disk|telephony|voximplant)\.[a-z.]+/i)?.[0];
    const code = row.text.match(/WinError \d+|HTTP(?: Error)?\s*[45]\d\d/i)?.[0];
    const head = node("div","sj-headline");
    head.append(node("strong","",title === first && title.length > 110 ? row.source : title || row.source));
    if (method) head.append(node("span","sj-method",method));
    if (code) head.append(node("span","sj-code",code));
    body.append(head);
    if (row.hint) body.append(node("p","sj-hint",row.hint));
    if (row.hint || row.text.includes("\n") || first.length > 150) {
      const details = node("details");
      details.append(node("summary","","Технические подробности"),node("pre","sj-line",row.text));
      body.append(details);
    } else if (first.includes(": ")) {
      body.append(node("p","sj-hint",first.slice(first.indexOf(": ")+2)));
    }
    li.append(body);
    return li;
  }
  function open(boot, onClose) {
    if (current?.dialog.open || boot.me?.role !== "manager") return;
    const dialog = node("dialog","payment-confirm sync-journal");
    dialog.setAttribute("aria-labelledby","sj-title");
    dialog.innerHTML = `
      <div class="sj-title">
        <h2 id="sj-title">Журнал обновлений</h2>
        <button type="button" class="sj-close" aria-label="Закрыть журнал" autofocus>×</button>
      </div>
      <div class="sj-live" role="status" hidden></div>
      <div class="sj-pick">
        <select aria-label="Запуск обновления" id="sj-run"></select>
        <button type="button" class="btn" id="sj-last" hidden>Последний сбой</button>
      </div>
      <div id="sj-time" class="sj-time"></div>
      <div class="sj-options">
        <div class="sj-switch" role="group" aria-label="Показать записи">
          <button type="button" id="sj-errors">Проблемы</button>
          <button type="button" id="sj-all">Весь журнал</button>
        </div>
        <select id="sj-source" aria-label="Источник данных"></select>
        <input type="search" id="sj-search" aria-label="Поиск по журналу" placeholder="Поиск по журналу">
      </div>
      <div class="sj-alert" role="alert" hidden></div>
      <ol class="sj-list" tabindex="0" aria-label="Записи обновления"></ol>
      <div class="sj-footer"><span class="sj-count" role="status"></span>
        <button type="button" class="btn" id="sj-copy">Скопировать</button>
        <button type="button" class="btn primary" id="sj-done">Закрыть</button>
      </div>`;
    const get = selector => dialog.querySelector(selector);
    const runs=get("#sj-run"), live=get(".sj-live"), time=get("#sj-time"), last=get("#sj-last");
    const errors=get("#sj-errors"), all=get("#sj-all"), search=get("#sj-search"), source=get("#sj-source");
    const list=get(".sj-list"), count=get(".sj-count"), copy=get("#sj-copy"), alert=get(".sj-alert");
    let history=[], active=null, rows=[], shown=[], mode="auto", lastFailure=null, selected="";
    let lastText=null;
    function draw(reset=true) {
      const query=search.value.trim().toLowerCase();
      const problems=rows.filter(r=>r.problem).length;
      const onlyErrors=mode==="errors" || (mode==="auto" && problems>0);
      errors.textContent="Проблемы · "+problems;
      all.textContent="Весь журнал · "+rows.length;
      errors.setAttribute("aria-pressed",String(onlyErrors));
      all.setAttribute("aria-pressed",String(!onlyErrors));
      const match = r => (!onlyErrors || r.problem) && (!source.value || r.source===source.value)
        && (!query || (r.source+" "+r.text+" "+r.hint).toLowerCase().includes(query));
      shown=rows.filter(match);
      const scroll=reset ? 0 : list.scrollTop;
      const expanded=new Set([...list.querySelectorAll("details[open]")].map(d=>d.closest("li").dataset.n));
      const items=shown.map(r=>{
        const item=entry(r,onlyErrors);
        item.dataset.n=String(r.number);
        if (!reset && expanded.has(item.dataset.n) && item.querySelector("details")) item.querySelector("details").open=true;
        return item;
      });
      if (!shown.length) {
        const message=!active ? "Пока нет записей" : !rows.length ? "Запись не содержит подробностей" :
          !problems && onlyErrors ? "Ошибок и предупреждений нет" : "По этому фильтру ничего не найдено";
        items.push(node("li","sj-empty",message));
      }
      list.replaceChildren(...items);
      list.scrollTop=scroll;
      count.textContent="Показано "+shown.length+" из "+rows.length;
      copy.disabled=!shown.length;
    }
    function select(key,reset=true) {
      const run=history.find(r=>runKey(r)===key) || history[0] || null;
      const prev=active;
      active=run;
      runs.value=run ? runKey(run) : "";
      last.hidden=!lastFailure || lastFailure===run;
      runs.disabled=!run;
      const elapsed=run && duration(run.started,run.finished);
      time.textContent=run ? [run.id!=null && "№ "+run.id,run.started && "Начало "+stamp(run.started),
        run.finished && "Конец "+stamp(run.finished).slice(-8),elapsed].filter(Boolean).join(" · ") : "История ещё не загружена";
      const message=run?.message || "";
      if (!reset && prev && run && runKey(prev)===runKey(run) && message===lastText) return;
      lastText=message;
      rows=parse(message);
      if (reset) {mode="auto";search.value="";}
      const old=reset ? "" : source.value;
      const names=[...new Set(rows.map(r=>r.source))];
      source.replaceChildren(new Option("Все источники",""),...names.map(n=>new Option(n,n)));
      source.value=names.includes(old) ? old : "";
      draw(reset);
    }
    function update(status) {
      if (!dialog.open) return;
      alert.hidden=true;
      const saved=status.history || (status.last_sync ? [status.last_sync] : []);
      lastFailure=saved.find(r=>r.status==="error");
      live.hidden=!status.running;
      history=saved.slice();
      if (status.running) {
        const step=status.step || "Подготовка";
        live.textContent="Сейчас · "+step.split("\n")[0];
        history.unshift({running:true,started:status.started,message:status.current_log || step});
      }
      const options=history.map(r=>[runKey(r),r.running ? "Текущий запуск" :
        stamp(r.finished || r.started)+" · "+label(r)]);
      if (runs.options.length!==options.length || options.some(([id,name],i)=>runs.options[i].value!==id || runs.options[i].text!==name)) {
        runs.replaceChildren(...options.map(([id,text])=>new Option(text,id)));
      }
      // Reading an earlier failure must survive another run finishing.
      if (!selected && active?.status==="error") selected=runKey(active);
      if (selected==="live" && !status.running) selected=runKey(saved.find(r=>r.started===active?.started) || saved[0] || {});
      const preferred=selected || (status.running && saved[0]?.status==="error" ? runKey(saved[0]) : "");
      const next=history.find(r=>runKey(r)===preferred) || history[0];
      if (selected && !history.some(r=>runKey(r)===selected)) selected="";
      const finishedLive=active?.running && !next?.running && active.started && active.started===next?.started;
      select(next ? runKey(next) : "", !finishedLive && (!active || !next || runKey(active)!==runKey(next)));
    }
    function failed(reason) {
      if (!dialog.open) return;
      alert.textContent=reason || "Не удалось получить журнал. Повторяем подключение…";
      alert.hidden=false;
    }
    function choose(key) {selected=key;select(key);}
    runs.onchange=()=>choose(runs.value);
    last.onclick=()=>{if(lastFailure) choose(runKey(lastFailure));};
    errors.onclick=()=>{mode="errors";draw();};
    all.onclick=()=>{mode="all";draw();};
    source.onchange=()=>draw();
    search.oninput=()=>draw();
    copy.onclick=async()=>{
      const text=[runs.selectedOptions[0]?.text,time.textContent,"",...shown.map(r=>r.text)].join("\n");
      try {
        await navigator.clipboard.writeText(text);
        count.textContent="Скопировано записей · "+shown.length;
      } catch {
        const area=node("textarea","sj-copy-text");
        area.value=text;
        area.readOnly=true;
        area.setAttribute("aria-label","Текст для копирования");
        list.replaceChildren(area);
        area.focus();area.select();
        count.textContent="Скопируйте выделенный текст";
        area.onblur=()=>draw();
      }
    };
    get(".sj-close").onclick=get("#sj-done").onclick=()=>dialog.close();
    dialog.onclose=()=>{
      dialog.remove();
      if (current?.dialog!==dialog) return;
      current=null;
      document.getElementById("syncJournal")?.focus({preventScroll:true});
      if (onClose) onClose();
    };
    current={dialog,update,failed};
    document.body.append(dialog);
    dialog.showModal();
    update({last_sync:boot.last_sync,running:boot.sync_running,step:boot.sync_running ? "Получаем текущий этап…" : ""});
  }
  globalThis.DashboardSyncJournal={
    open,parse,duration,
    isOpen:()=>!!current?.dialog.open,
    update:status=>current?.update(status),
    failed:reason=>current?.failed(reason),
    close:()=>current?.dialog.close(),
  };
})();

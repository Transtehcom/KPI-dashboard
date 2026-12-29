/* Sellbird runs on the dashboard origin. No part of this editor approves or dispatches mail. */
(() => {
  "use strict";
  // Some office proxies remove the nonstandard port from Host. Never loosen
  // the origin check, resend a write or carry a private workspace URL across.
  if (location.origin==="https://kpi.transtehcom.ru:8443" && typeof authFetch==="function") {
    let entered=false;
    const mark=()=>{entered=true;};
    document.addEventListener?.("input",mark,true);
    authFetch("/api/kpi-letters/library",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"})
      .then(async r=>{
        if (r.status!==403 || (await r.json()).error!=="Недопустимый источник запроса") return;
        const entry="https://kpi.transtehcom.ru/sellbird/";
        if (!entered) return leaveWorkspace(entry);
        const link=document.createElement("a");
        link.href=entry;
        link.textContent="Скопируйте введённый текст и откройте Sellbird по основному адресу.";
        document.querySelector(".sbl-entry")?.prepend(link);
      })
      .catch(()=>{})
      .finally(()=>document.removeEventListener?.("input",mark,true));
  }
  const box = document.getElementById("sbl");
  if (!box || typeof authFetch !== "function") return;
  const registration = box.dataset?.register==="1";
  const delivery = registration && box.dataset?.delivery==="1";
  document.body.append(box);
  const el = key => document.getElementById("sbl-" + key);
  const all = selector => [...box.querySelectorAll(selector)];
  const modes = {fixed:"Одинаковый текст", fields:"С подстановками", codex:"С Codex"};
  const tips = {
    fixed:"У всех получателей будут одинаковые тема и текст. Codex не используется.",
    fields:"Поставьте курсор в тему или текст и выберите поле. Если значения нет, письмо будет отмечено для проверки.",
    codex:"По кнопке ниже Codex получит задание, название компании, отрасль и должность. Не указывайте контакты или секретные данные. На каждую компанию нужен отдельный запрос."
  };
  const blank = (message) => node("div",message,"sbl-blank");
  function node(tag, value="", cls="") {
    const n=document.createElement(tag);
    if (cls) n.className=cls;
    if (value) n.textContent=value;
    return n;
  }
  function button(label, fn, cls="") {
    const b=node("button",label,cls);
    b.type="button";
    b.addEventListener("click",fn);
    return b;
  }
  function option(label,value) {return new Option(label,value);}
  function group(cls,...children) {
    const div=node("div","",cls);
    div.append(...children);
    return div;
  }
  const msg = (message="",tone="") => {
    el("status").textContent=message;
    el("status").dataset.tone=tone;
  };
  async function request(path,data={}) {
    const payload=JSON.stringify(data);
    const limit=registration && path==="kpi-letters/create"?44:8;
    if (new Blob([payload]).size>limit*1024*1024) throw Error("Слишком много данных. Разделите список на две части.");
    const r=await authFetch("/api/"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:payload});
    const result=await r.json().catch(()=>null);
    if (!r.ok || !result) throw Error(result?.error || result?.detail || "Нет ответа. Обновите список перед повтором.");
    return result;
  }
  const api=(action,data)=>request("kpi-letters/"+action,data);
  let page="compose", mode="fixed", source="directory", folder="pending", book=null;
  let dir=[], offset=0, draftOffset=0, editing=null, ticket=null, processing=false;
  let stop=false, focusField=el("body"), review=[], chosen=new Map(), formDirty=false, previewDirty=false, editDirty=false;
  let dirSeq=0, draftSeq=0, manualNumber=0, activeTemplate=null, lastReview=null;
  let regSeq=0, regOffset=0, regTimer;
  const selection=new Set();
  let sender=null, mailReview=null;
  const defaultForm=registration?"Свободное письмо · текст как в email":"Только email";
  const titleOf=(item)=>book.documents[item.document]||defaultForm;
  const free = value => book.free.includes(value);
  function checkedSwitch(key,val) {
    all("[data-"+key+"]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset[key]===val)));
  }
  function refreshButton() {
    const action=el("action");
    const count=review.filter(r=>r.include&&!r.error&&!r.saved).length;
    el("review-count").textContent="К сохранению "+count+" из "+review.length;
    const label={compose:mode==="codex"?"Подготовить с Codex":"Просмотреть письма",
      library:"Новый шаблон",edit:"Сохранить в Sellbird",review:(registration?"Сохранить и оформить в Б24 · ":"Создать черновики · ")+count,
      compare:ticket?.caption,exchange:"Обновить список",
      registrations:delivery?"Проверить выбранные · "+selection.size:"Обновить статус",
      "mail-review":"Отправить · "+(mailReview?.items.length||0)}[page];
    action.textContent=label||"";
    action.hidden=!label || page==="library";
    action.disabled=processing||!book||(page==="review"&&!count)||
      (delivery&&page==="registrations"&&!selection.size)||
      (page==="mail-review"&&(!mailReview||!el("mail-agree").checked));
  }
  function show(where) {
    if(page==="registrations") stopPolling();
    if(delivery && page==="mailbox") el("mail-password").value="";
    if(delivery && page==="mail-review" && where!=="mail-review") clearMailReview();
    if (page==="compare" && where!=="compare") ticket=null;
    page=where;
    all("[data-panel]").forEach(n=>n.hidden=n.dataset.panel!==page);
    checkedSwitch("tab",page==="review"?"compose":page==="edit"||page==="compare"?"exchange":
      page==="mail-review"?"registrations":page);
    el("main").scrollTop=0;
    msg();
    refreshButton();
  }
  async function run(fn,notice) {
    if (processing) return;
    processing=true;
    el("main").inert=true;
    all("[data-tab]").forEach(b=>b.disabled=true);
    el("close").disabled=true;
    el("stop").hidden=true;
    refreshButton();
    msg(notice||"Загрузка…");
    try { await fn(); }
    catch (err) {msg(err.message||"Не удалось выполнить действие.","bad");}
    finally {
      processing=false;
      el("main").inert=false;
      all("[data-tab]").forEach(b=>b.disabled=false);
      el("close").disabled=false;
      el("stop").hidden=true;
      refreshButton();
    }
  }
  const dirtyOK = () => !editDirty || confirm("Закрыть черновик без сохранения изменений?");
  const leaveReview = () => !previewDirty || confirm("Отказаться от несохранённых вариантов писем?");
  const changeOK = () => !formDirty || confirm("Заменить текущий текст и тему?");
  function modeUI(value) {
    mode=value;
    checkedSwitch("mode",mode);
    el("mode-help").textContent=tips[mode];
    el("body-label").textContent=mode==="codex"?"Задание для Codex":"Текст email";
    el("body").maxLength=mode==="codex"?2500:30000;
    el("body").placeholder=mode==="codex"?"Предложи рассчитать стоимость поставки и попроси спецификацию.":"Вставьте утверждённый текст письма";
    el("subject").placeholder=mode==="codex"?"Оставьте пустым, чтобы тему подготовил Codex":"Например, предложение о сотрудничестве";
    el("slots").hidden=mode!=="fields";
    docUI();
    refreshButton();
  }
  function docUI() {
    const selected=el("document").value;
    el("intro-wrap").hidden=!free(selected);
    el("ai-pdf-wrap").hidden=mode!=="codex"||!free(selected);
    const generate=!el("ai-pdf-wrap").hidden&&el("ai-pdf").checked;
    el("intro-label").textContent=generate?"Отдельное задание для текста на бланке":"Текст на бланке PDF";
    el("intro").placeholder=generate?"Например, опишите предложение без цен и сроков":"Основной текст без шапки и подписи";
    el("intro").maxLength=generate?3000:30000;
    el("doc-help").textContent=!selected ? (registration ? "На бланк Б24 попадёт текст email. Для отдельного текста выберите «Свободное письмо»." : "Для переноса письма в Б24 выберите бланк.") :
      free(selected) ? "Б24 подставит этот текст в PDF отдельно от email. Шапка и подпись уже есть на бланке." :
      "Текст документа уже есть в бланке. В Sellbird меняется только сопроводительное письмо."+
      (selected==="490"?" Скрипт Б24 добавит презентацию и референс-лист при оформлении.":"");
    if (el("intro-wrap").hidden && focusField===el("intro")) focusField=el("body");
  }
  function recipe() {
    return {mode,subject:el("subject").value,body:el("body").value,document:el("document").value,
      intro:free(el("document").value)?el("intro").value:"",
      generateIntro:!el("ai-pdf-wrap").hidden&&el("ai-pdf").checked};
  }
  function chooseTemplate(item,edit=false) {
    activeTemplate=item||null;
    el("template").value=item?.id||"";
    for (const k of ["name","subject","body","document","intro"]) el(k).value=item?.[k]||"";
    el("scope").value=item?.scope==="common" && book.manager?"common":"personal";
    const writable=item&&(item.scope==="personal"||book.manager);
    el("save-template").textContent=writable?"Обновить шаблон":item?"Сохранить как личный":"Сохранить";
    el("copy-template").hidden=!writable;
    el("save-as").open=edit;
    el("ai-pdf").checked=!!item?.generateIntro;
    modeUI(item?.mode||"fixed");
    formDirty=false;
  }
  function insertSlot(name) {
    const field=focusField;
    const insert="{{"+name+"}}";
    field.setRangeText(insert,field.selectionStart,field.selectionEnd,"end");
    field.focus();
    formDirty=true;
  }
  async function library() {
    const prior=el("document").value;
    book=await api("library");
    if (!!book.registration!==registration || !!book.delivery!==delivery) throw Error("Порядок оформления писем изменился. Обновите Sellbird.");
    for (const select of all("[data-forms]")) {
      const current=select.value;
      select.replaceChildren(option(select.id==="sbl-document"?defaultForm:"Только email",""),...Object.entries(book.documents).map(([v,n])=>option(n,v)));
      select.value=current||"";
    }
    el("document").value=prior;
    el("scope").replaceChildren(option("Личная","personal"));
    if(book.manager) el("scope").add(option("Общая","common"));
    if(activeTemplate?.scope==="common"&&book.manager) el("scope").value="common";
    el("slots").replaceChildren(...book.variables.map(k=>button("+ "+k,()=>insertSlot(k))));
    el("template").replaceChildren(option("Без шаблона",""));
    el("library").replaceChildren();
    for (const [scope,name] of [["personal","Личные"],["common","Общие"]]) {
      const items=book.templates.filter(t=>t.scope===scope);
      const list=group("sbl-stack",node("h3",name+" · "+items.length));
      const opt=node("optgroup"); opt.label=name;
      if(!items.length) list.append(blank("Пока нет шаблонов"));
      for(const row of items) {
        opt.append(option(row.name,row.id));
        const select=edit=>{if(changeOK()){chooseTemplate(row,edit);navigate("compose");}};
        const actions=group("sbl-actions",button("Использовать",()=>select(false),"sbl-primary"));
        if (scope==="personal"||book.manager) {
          actions.append(button("Изменить",()=>select(true)),button("Удалить",()=>{
            if (!confirm("Удалить "+(scope==="common"?"общий ":"")+"шаблон «"+row.name+"»? Готовые письма сохранятся.")) return;
            run(async()=>{
              await api("template-remove",{id:row.id,revision:row.revision});
              if(activeTemplate?.id===row.id) {activeTemplate=null;el("copy-template").hidden=true;el("save-template").textContent="Сохранить";}
              await library();msg("Шаблон удалён.","ok");
            });
          }));
        }
        list.append(group("sbl-tile",node("strong",row.name),node("small",modes[row.mode]+" · "+titleOf(row)),
          node("p",row.subject||row.body.slice(0,160)),actions));
      }
      if(items.length) el("template").append(opt);
      el("library").append(list);
    }
    el("template").value=activeTemplate?.id||"";
    el("forms-info").hidden=!book.crm;
  }
  async function loadForms() {
    const list=el("forms-list");
    list.replaceChildren(blank("Читаем список из Б24…"));
    try {
      const {forms}=await api("crm-forms");
      list.replaceChildren();
      for (const [id,label] of Object.entries(forms)) {
        const use=button("Выбрать бланк",()=>{
          el("document").value=id;docUI();formDirty=true;navigate("compose");
        });
        list.append(group("sbl-row",group("",node("strong",label),
          node("small",free(id)?"Текст на бланке вводит автор":"Основной текст уже в бланке")),use));
      }
      if(!Object.keys(forms).length) list.append(blank("Не найдено поддерживаемых бланков Б24."));
    } catch(e) {list.replaceChildren(blank(e.message));}
  }
  function saveTemplate(copy) {
    const scope=el("scope").value;
    const existing=!copy && activeTemplate && (activeTemplate.scope==="personal"||book.manager);
    if (existing && activeTemplate.scope!==scope) return msg("Чтобы сменить библиотеку, нажмите «Как копию».","bad");
    if(scope==="common" && !confirm("Сохранить в общей библиотеке? Шаблон увидят все сотрудники с доступом к Sellbird.")) return;
    const data={...recipe(),scope,name:el("name").value};
    if(existing) Object.assign(data,{id:activeTemplate.id,revision:activeTemplate.revision});
    run(async()=>{
      const saved=await api("template-save",data);
      await library();chooseTemplate(saved);
      msg("Шаблон «"+saved.name+"» сохранён.","ok");
    },"Сохраняем шаблон…");
  }

  function counter() {
    el("count").textContent="Выбрано "+chosen.size;
    el("selected-h").hidden=!chosen.size;
    el("selected").replaceChildren();
    for(const [key,p] of chosen) {
      const rm=button("Убрать",()=>{
        chosen.delete(key);
        for (const input of all("[data-company]")) if(input.dataset.company===key) input.checked=false;
        counter();
      },"sbl-link");
      rm.setAttribute("aria-label","Убрать "+p.email);
      const text=group("",node("strong",p.company||p.email),node("small",p.email));
      el("selected").append(group("sbl-person",group("sbl-row",text,rm)));
    }
  }
  function selectRecipient(key,recipient) {
    if(!chosen.has(key)&&chosen.size>=book.batchLimit) {
      msg("В одной партии до "+book.batchLimit+" адресатов.","bad");return false;
    }
    const mail=recipient.email.trim().toLowerCase();
    if(!mail) {msg("Укажите контакт с email.","bad");return false;}
    if([...chosen].some(([k,p])=>k!==key&&p.email.toLowerCase()===mail)) {
      msg("Повтор адреса. Получатель уже в списке.","bad");return false;
    }
    chosen.set(key,{...recipient,email:mail});counter();return true;
  }
  function recipientRow(company,src) {
    const key=src+":"+company.id;
    const contacts=company.contacts||[];
    const n=node("div","","sbl-person");
    const cb=node("input");cb.type="checkbox";cb.dataset.company=key;
    cb.checked=chosen.has(key);
    const label=node("label","","sbl-check");
    label.append(cb,node("span",company.company||contacts[0]?.email||"Не указано название"));
    n.append(label);
    const select=node("select");
    select.setAttribute("aria-label","Получатель · "+(company.company||key));
    if(contacts.length>1) select.add(option("Выберите контакт",""));
    const selected=chosen.get(key);
    contacts.forEach((c,i)=>{
      const full=[c.first,c.last].filter(Boolean).join(" ");
      select.add(option([c.company,full||"Общая почта",c.position,c.email].filter(Boolean).join(" · "),String(i)));
      if(selected && selected.email===c.email.toLowerCase() && selected.contactId===c.contactId &&
         selected.companyId===c.companyId) select.value=String(i);
    });
    const recipient=()=>({company:company.company||"",industry:company.industry||"",...contacts[Number(select.value)]});
    if(!contacts.length) {
      cb.disabled=true;
      n.append(node("small","Нет email. Добавьте адрес вручную после проверки."));
    } else {
      n.append(select);
      cb.disabled=select.value==="";
      cb.addEventListener("change",()=>{
        if(cb.checked) cb.checked=selectRecipient(key,recipient());
        else {chosen.delete(key);counter();}
      });
      select.addEventListener("change",()=>{
        cb.disabled=select.value==="";
        if(cb.disabled) {cb.checked=false;chosen.delete(key);counter();return;}
        if(cb.checked&&!selectRecipient(key,recipient())) {cb.checked=false;chosen.delete(key);counter();}
      });
    }
    return n;
  }
  function pager(target,rows,offset,jump) {
    const next=rows.next??(rows.total>offset+50?offset+50:null);
    target.replaceChildren();
    if(offset>0) target.append(button("Назад",()=>jump(Math.max(offset-50,0))));
    if(offset>0||next) target.append(node("small","Страница "+(Math.floor(offset/50)+1)));
    if(next) target.append(button("Далее",()=>jump(next)));
  }
  async function recipients(start=0) {
    const seq=++dirSeq;
    offset=start;
    checkedSwitch("source",source);
    el("manual").hidden=source!=="manual";
    el("search-area").hidden=source==="manual";
    if(source==="manual") return;
    const dest=el("candidates");
    dest.replaceChildren(blank("Загружаем компании…"));
    el("all").disabled=true;
    el("pages").replaceChildren();
    try {
      const res=await api(source,{query:el("term").value.trim(),offset});
      if(seq!==dirSeq) return;
      dir=res.items;
      dest.replaceChildren(...dir.map(c=>recipientRow(c,source)));
      pager(el("pages"),res,offset,recipients);
      const hasAny=dir.length>0;
      el("all").disabled=!hasAny;
      if(!hasAny) dest.append(blank(el("term").value.trim()?"Совпадений нет. Измените запрос.":
        source==="directory"?"Личная база пока пуста. Выберите компании Б24 или добавьте получателя вручную.":
        "Нет компаний, где вы указаны ответственным. Перейдите в «Мой Sellbird» или добавьте адресата вручную."));
    } catch (e) { if(seq===dirSeq) dest.replaceChildren(blank(e.message)); }
  }
  function clearRecipients() {
    chosen.clear();
    for(const cb of all("[data-company]")) cb.checked=false;
    counter();
  }
  function line(label, value, key, record) {
    const tag=node("label",label);
    const input=node(key==="subject"?"input":"textarea");
    if (key==="subject") input.type="text";
    else input.rows=5;
    input.maxLength=key==="subject"?250:30000;
    input.value=value;
    input.addEventListener("input",()=>{record[key]=input.value;previewDirty=true;});
    tag.append(input);return tag;
  }
  function fileNames(list) {
    return list.map(f=>f.name).join(" · ")+" ("+(list.reduce((n,f)=>n+f.size,0)/1048576).toLocaleString("ru-RU",{maximumFractionDigits:2})+" МБ)";
  }
  function sharedInfo() {
    const files=[...el("shared-files").files];
    el("shared-info").textContent=files.length?fileNames(files):
      "Приложения к одному письму можно выбрать внутри него. До 25 МБ на партию.";
    el("clear-files").hidden=!files.length;
  }
  function individualFiles(entry) {
    const label=node("label","Приложения только к этому письму");
    const input=node("input"), hint=node("small");
    input.type="file";input.multiple=true;
    const clear=button("Убрать файлы",()=>{input.value="";input.onchange();});
    function render() {
      hint.textContent=entry.files?.length?fileNames(entry.files):"";
      clear.hidden=!hint.textContent;
    }
    input.onchange=()=>{entry.files=[...input.files];previewDirty=true;render();};
    label.append(input);
    render();
    return group("sbl-files",label,group("sbl-row",hint,clear));
  }
  function previewList() {
    const list=el("preview-list");
    list.replaceChildren();
    let first=true;
    for(const entry of review) {
      const row=entry.row;
      const title=[row.company,row.email].filter(Boolean).join(" · ");
      if(entry.error||entry.saved) {
        const problem=node("span",entry.error||entry.saved,entry.error?"sbl-problem":"muted");
        list.append(group("sbl-tile",node("strong",title),problem));continue;
      }
      const details=node("details"), summary=node("summary",title);
      details.append(summary);
      const cb=node("input");cb.type="checkbox";cb.checked=entry.include;
      cb.addEventListener("change",()=>{entry.include=cb.checked;refreshButton();});
      const label=node("label","","sbl-check");label.append(cb,node("span",registration?"Оформить это письмо":"Сохранить этот черновик"));
      const item=group("sbl-row",label,node("small",titleOf(row)));
      const tile=group("sbl-tile",item,details);
      list.append(tile);
      details.append(line("Тема",row.subject,"subject",row),line("Текст email",row.body,"body",row));
      if(free(row.document)) details.append(line("Текст на бланке PDF",row.intro,"intro",row));
      if(registration) details.append(individualFiles(entry));
      details.open=first;first=false;
    }
    el("retry").hidden=!review.some(row=>row.retryable);
    refreshButton();
  }
  async function prepare(again=false) {
    stop=false;
    if(!again) {
      const people=[...chosen.values()];
      if(!people.length) throw Error("Выберите хотя бы одного получателя.");
      const spec=recipe();
      const result=await api("preview",{spec,rows:people});
      if(registration) {el("shared-files").value="";sharedInfo();}
      lastReview=spec;
      review=result.rows.map(({index,error,brief,pdfBrief,...row})=>({
        row:error?people[index]:row,brief,pdfBrief,error,include:!error,retryable:!!brief
      }));
      previewDirty=false;
    }
    el("preview-list").replaceChildren();
    show("review");
    const targets=review.filter(r=>r.retryable);
    if(targets.length) {
      el("retry").hidden=true;
      el("preview-list").append(blank("Идёт подготовка писем. Тексты появятся здесь перед сохранением."));
      el("stop").hidden=false;
      for(const [i,entry] of targets.entries()) {
        if(stop||kpiLeaving) {entry.error="Генерация остановлена.";entry.include=false;continue;}
        msg("Codex готовит письмо "+(i+1)+" из "+targets.length+" · "+entry.row.company);
        try {
          const result=await request("personal/suggest",{brief:entry.brief,...(entry.pdfBrief?{pdfBrief:entry.pdfBrief}:{})});
          if(entry.pdfBrief&&!result.intro) throw Error("Нет текста для бланка. Повторите подготовку.");
          if(entry.pdfBrief) entry.row.intro=result.intro;
          if(!result.subject||!result.body) throw Error("Не удалось получить тему и текст.");
          entry.row.subject=lastReview.subject||result.subject;
          entry.row.body=result.body;
          entry.include=true;entry.retryable=false;entry.error="";
          previewDirty=true;
        } catch(e) {entry.error=e.message;entry.include=false; if(/вход|лимит|занят|готовит другое|подключени/iu.test(e.message)) stop=true;}
      }
    }
    previewList();
    const errors=review.filter(x=>x.error).length;
    msg(errors?"Требуют проверки "+errors+". Остальные письма можно сохранить.":"Проверьте письма перед сохранением.",errors?"bad":"");
  }
  async function refreshOutbox() {
    if(typeof kpiRefreshOutbox==="function") return kpiRefreshOutbox();
    return true;
  }
  async function saveReview() {
    const group=review.filter(e=>e.include&&!e.error&&!e.saved);
    if(!group.length) throw Error("Отметьте письма для сохранения.");
    const payload={rows:group.map(e=>e.row)};
    if(registration) {
      const common=[...el("shared-files").files];
      Object.assign(payload,{register:true},await sellbirdUploads(group.map(e=>[...common,...(e.files||[])])));
    }
    const result=await api("create",payload);
    if(!Array.isArray(result.rows)||result.rows.length!==group.length) throw Error("Проверьте исходящие перед повтором.");
    let n=0,dupes=0,skips=0;
    for(const [i,row] of result.rows.entries()) {
      if(row.state==="created"){group[i].saved="Черновик создан";n++;}
      else if(row.state==="duplicate"){group[i].saved="Уже есть в исходящих";dupes++;}
      else {group[i].error="Недоступный адрес или отказ от писем.";skips++;}
      group[i].include=false;
      if(group[i].saved) group[i].files=[];
    }
    previewDirty=review.some(e=>!e.saved&&!e.error);
    previewList();
    const refreshed=await refreshOutbox();
    if(registration && n && !previewDirty && !skips && !review.some(e=>e.error)) {
      el("shared-files").value="";
      sharedInfo();
      clearRecipients();
      show("registrations");
      await registrations();
    }
    msg("Создано "+n+" · Уже были "+dupes+" · Пропущено "+skips+
        (refreshed?". Ничего не отправлено.":". Обновите список исходящих."),skips?"bad":"ok");
  }

  const stages={
    saving:"Проверяем сохранение",queued:"В очереди",creating:"Проверяем карточку Б24",preparing:"Оформляем номер и PDF",
    waiting_registry:"Ждём доступа к реестру",retry:"Служба повторит оформление",
    pdf_error:"Б24 не сформировал PDF. Проверьте документ в карточке.",
    attachments:"Проверьте приложения в карточке",conflict:"Нужна сверка с реестром",
    review:"Проверьте реквизиты в карточке",ready:"PDF готов",
    error:"Не удалось оформить",uncertain:"Нужно проверить создание карточки"
  };
  const mailStages={selected:"В очереди на отправку",sending:"Передаём почтовому серверу",
    accepted:"Почта приняла письмо",sent:"Отправлено · Б24 закрыто",
    failed:"Не отправлено",uncertain:"Отправка не подтверждена"};
  function clearMailReview() {
    mailReview=null;
    el("mail-agree").checked=false;
    el("mail-review-list").replaceChildren();
    el("mail-from").textContent="";
  }
  function showMailbox(result) {
    sender=result;
    el("mail-form").hidden=false;
    el("mail-state").textContent=result.connected?"Подключён":"Не подключён";
    el("mail-address").value=result.address;
    el("mail-password").value="";
    el("mail-signature").value=result.signature||"";
    el("mail-remove").hidden=!result.connected;
    el("mail-save").textContent=result.connected?"Сохранить настройки":"Подключить ящик";
  }
  async function mailbox() {
    sender=null;
    el("mail-form").hidden=true;
    el("mail-state").textContent="Проверяем адрес в Б24…";
    try {showMailbox(await api("mailbox",{})); msg();}
    catch(e){el("mail-state").textContent="Проверьте доступ"; throw e;}
  }
  function syncChoice() {
    const options=all("[data-deliver]");
    const checked=options.filter(c=>c.checked).length;
    const every=el("mail-all");
    every.checked=checked>0 && checked===options.length;
    every.indeterminate=checked>0&&checked<options.length;
    every.disabled=!options.length;
    refreshButton();
  }
  function mailChoice(row) {
    const title=node("strong",row.company);
    if(!delivery || row.status!=="ready" || (row.delivery && row.delivery.state!=="failed")) return title;
    const label=node("label","","sbl-check"),cb=node("input");
    cb.type="checkbox";cb.dataset.deliver=row.id;
    cb.checked=selection.has(row.id);
    cb.onchange=()=>{
      if(cb.checked)selection.add(row.id);else selection.delete(row.id);
      syncChoice();
    };
    label.append(cb,title);
    return label;
  }
  function receiptLink(id) {
    const link=node("a","Б24 № "+id+" ↗");
    link.href="https://crm.transtehcom.ru/crm/type/1050/details/"+id+"/";
    link.rel="noopener noreferrer";link.target="_blank";
    return link;
  }
  async function prepareMail() {
    if(!selection.size) return;
    const state=await api("mailbox",{});
    if(!state.connected) {
      show("mailbox");showMailbox(state);
      msg("Сначала подключите свой ящик. Выбранные письма сохранятся.","bad");
      return;
    }
    const result=await api("mail-review",{ids:[...selection]});
    if(!result.ticket || !result.items?.length || result.items.length!==selection.size ||
       result.items.some(item=>!selection.has(item.id))) throw Error("Список изменился. Проверьте письма заново.");
    clearMailReview();
    mailReview=result;
    el("mail-from").textContent="Отправитель · "+result.sender+"   /   Писем · "+result.items.length;
    for(const item of result.items) {
      const top=group("sbl-row",node("strong",item.company+" · "+item.address));
      if(/^[1-9]\d*$/.test(item.letterId))top.append(receiptLink(item.letterId));
      el("mail-review-list").append(group("sbl-tile",top,node("small","Исх. № "+item.number+
        " · PDF письма · Приложений "+item.files),node("strong",item.subject),node("p",item.body)));
    }
    show("mail-review");
  }
  async function confirmMail() {
    if(!mailReview||!el("mail-agree").checked) return;
    const token=mailReview.ticket;
    clearMailReview();
    selection.clear();
    let reply,error;
    try {reply=await api("mail-confirm",{ticket:token,confirmed:true});}
    catch(e){error=e.message;}
    show("registrations");
    await registrations(regOffset);
    msg(error?error+" Сначала проверьте статусы писем.":"Передано на отправку · "+reply.selected+
      ". Результат появится у каждого письма.",error?"bad":"ok");
  }
  function registrationInfo(row) {
    const receipt=delivery&&row.delivery;
    const status=node("strong",mailStages[receipt?.state]||stages[row.status]||"Уточняем статус","sbl-reg-status");
    const details=group("sbl-actions",status);
    if(row.number) details.append(node("strong","Исх. № "+row.number+(row.date?" от "+row.date.split("-").reverse().join("."):"")));
    if(row.status==="ready") details.append(node("span","Приложений · "+row.files));
    if(/^[1-9]\d*$/.test(row.letterId)) {
      details.append(receiptLink(row.letterId));
    }
    if(["uncertain","error"].includes(row.status)) {
      details.append(button(row.status==="error"?"Повторить оформление":"Проверить без создания",()=>run(async()=>{
        await api("registration-retry",{id:row.id});
        if(page==="registrations") await registrations(regOffset);
        else await draftList(draftOffset);
        msg("Проверка запущена.");
      })));
    }
    const line=group("sbl-reg-info",details);
    line.dataset.state=receipt?.state||row.status;
    if(receipt?.accepted) line.append(node("small",receipt.sender+" · "+
      new Date(receipt.accepted).toLocaleString("ru-RU")));
    if(receipt?.note) line.append(node("small",receipt.note));
    if(receipt?.state==="accepted") details.append(button("Обновить учёт без отправки",()=>run(async()=>{
      await api("mail-reconcile",{id:row.id});
      if(page==="registrations") await registrations(regOffset);else await draftList(draftOffset);
      msg("Статус обновлён. Повторной отправки не было.","ok");
    })));
    if(row.message) line.append(node("small",row.message));
    return line;
  }
  function stopPolling() {
    regSeq++;
    if(regTimer) clearTimeout(regTimer);
    regTimer=null;
  }
  async function registrations(start=0,auto=false) {
    if(delivery && start!==regOffset) selection.clear();
    stopPolling();
    const seq=regSeq, dst=el("registrations"), pages=el("reg-pages");
    regOffset=start;
    if(!auto) {
      dst.replaceChildren(blank("Загружаем письма…"));
      pages.replaceChildren();
      el("progress").textContent="";
    }
    try {
      const result=await api("registrations",{offset:start});
      if(seq!==regSeq || page!=="registrations" || !box.open) return;
      const rows=result.items;
      if(delivery) {
        const selectable=new Set(rows.filter(r=>r.status==="ready"&&(!r.delivery||r.delivery.state==="failed")).map(r=>r.id));
        for(const id of selection) if(!selectable.has(id))selection.delete(id);
      }
      const ready=rows.filter(r=>r.status==="ready").length;
      el("progress").textContent=rows.length?"Готово на странице · "+ready+" из "+rows.length:"Нет писем";
      if(!rows.length) dst.replaceChildren(blank("Здесь появятся письма, сохранённые после подключения регистрации."));
      else {
        const tiles=rows.map(r=>group("sbl-tile",
          group("sbl-row",mailChoice(r),node("small",new Date(r.created*1000).toLocaleString("ru-RU"))),
          registrationInfo(r)));
        // Keep focus while an operator reads or opens a finished card.
        const focused=document.activeElement?.dataset?.deliver;
        if(!auto || !dst.contains(document.activeElement) || delivery) {
          dst.replaceChildren(...tiles);
          if(auto && focused) all("[data-deliver]").find(c=>c.dataset.deliver===focused)?.focus({preventScroll:true});
        }
      }
      if(delivery) syncChoice();
      if(!auto) {
        if(start) pages.append(button("Назад",()=>registrations(Math.max(0,start-100))));
        if(result.next||start) pages.append(node("small","Страница "+(1+Math.floor(start/100))));
        if(result.next) pages.append(button("Далее",()=>registrations(result.next)));
      }
      if(rows.some(r=>["saving","queued","creating","preparing","waiting_registry","retry"].includes(r.status) ||
                    ["selected","sending"].includes(r.delivery?.state)))
        regTimer=setTimeout(()=>registrations(start,true),7000);
    } catch(e) {
      if(seq!==regSeq) return;
      if(!auto) dst.replaceChildren(blank(e.message));
      else msg("Не удалось обновить статусы. Нажмите «Обновить статус».","bad");
    }
  }
  async function draftList(start=0) {
    draftOffset=start;const seq=++draftSeq;
    show("exchange");checkedSwitch("folder",folder);
    const dst=el("drafts");
    el("draft-pages").replaceChildren();
    dst.replaceChildren(blank("Загружаем письма…"));
    try {
      const result=await api(folder,{offset:start});
      if(seq!==draftSeq) return;
      dst.replaceChildren();
      if(!result.items.length) dst.append(blank(folder==="pending"?"Нет личных черновиков.":"Нет доступных черновиков Б24 на этой странице."));
      for(const row of result.items) {
        const remote=folder==="crm-cards";
        const buttons=group("sbl-actions");
        const caption=[remote?"Б24 № "+row.id:row.letterId?"Связано с Б24 № "+row.letterId:"Sellbird",
                       row.company,row.email,titleOf(row)].filter(Boolean).join(" · ");
        if(remote) buttons.append(button("Сравнить и перенести в Sellbird",()=>compare("pull","",row.id)));
        else if(row.registration) {
          buttons.append(registrationInfo(row.registration));
        } else {
          buttons.append(button("Открыть",()=>run(()=>editDraft(row.id))));
          if(book.crm) {
            if(row.letterId) buttons.append(button("Из Б24",()=>compare("pull",row.id)));
            buttons.append(button(row.letterId?"В Б24":"Сравнить с Б24",()=>compare("push",row.id)));
          }
        }
        dst.append(group("sbl-tile",node("strong",row.subject||"Без темы"),node("small",caption),buttons));
      }
      pager(el("draft-pages"),result,start,draftList);
    } catch(e) { if(seq===draftSeq) dst.replaceChildren(blank(e.message)); }
  }
  async function editDraft(id) {
    const row=await api("one",{id});
    editing=row;
    editDirty=false;
    el("edit-to").textContent=[row.company,row.email,row.letterId?"Б24 № "+row.letterId:""].filter(Boolean).join(" · ");
    for(const k of ["subject","body","document","intro"]) el("edit-"+k).value=row[k]||"";
    el("edit-intro-wrap").hidden=!free(row.document);
    show("edit");msg("Сохранение меняет только этот черновик Sellbird.");
  }
  async function updateDraft() {
    const row={};
    for (const k of ["company","email","companyId","contactId","letterId"]) row[k]=editing[k]||"";
    for (const k of ["subject","body","document","intro"]) row[k]=el("edit-"+k).value;
    if(!free(row.document)) row.intro="";
    await api("update",{id:editing.id,revision:editing.revision,row});
    editDirty=false;
    await refreshOutbox();await draftList(draftOffset);msg("Правки сохранены в Sellbird. В Б24 изменений нет.","ok");
  }
  function comparisonColumn(title,row,other) {
    const column=group("sbl-tile",node("h3",title));
    if(!row){column.append(blank("Здесь будет создан новый черновик."));return column;}
    for(const [key,name] of [["company","Компания"],["email","Кому"],["subject","Тема"],["body","Текст email"],
                             ["document","Бланк Б24"],["intro","Текст на бланке PDF"]]) {
      if(key==="intro"&&!row[key]&&!other?.[key]) continue;
      const label=key==="document"?titleOf(row):row[key];
      column.append(group("sbl-diff-item"+(other&&other[key]!==row[key]?" sbl-changed":""),
                          node("small",name),node("div",label||"—")));
    }
    return column;
  }
  function compare(direction,id,letterId="") {
    run(async()=>{
      const diff=await api("compare",{id,letterId,direction});
      const push=direction==="push";
      const cap=push?(diff.remote?"Обновить черновик Б24":"Создать черновик Б24"):
                       (diff.local?"Обновить в Sellbird":"Создать в Sellbird");
      ticket=diff.same?null:{token:diff.ticket,caption:cap};
      el("direction").textContent=push?"Из Sellbird в Битрикс24":"Из Битрикс24 в Sellbird";
      el("diff").replaceChildren(comparisonColumn("Sellbird",diff.local,diff.remote),
          comparisonColumn("Битрикс24"+(diff.remote?" · № "+diff.remote.id:""),diff.remote,diff.local));
      el("impact").textContent=diff.same?"Тексты и бланк совпадают. Изменений нет.":
        (push?"Письмо останется в «Черновике» без номера и отправки. Штатный скрипт Б24 может заполнить поля и создать контакт в CRM.":
        "Изменится только личный черновик Sellbird. В Битрикс24 ничего не запишется.")+
        (diff.unbound?" Компания не связана с Б24. Проверьте адресата в CRM перед дальнейшим оформлением.":"");
      show("compare");
      if(ticket) msg("Проверьте направление и содержание письма. Подтверждение действует 10 минут.");
    },"Сверяем обе версии…");
  }
  async function sync() {
    if(!ticket) throw Error("Откройте сравнение заново.");
    const token=ticket.token;
    ticket=null;
    const result=await api("confirm",{ticket:token,confirmed:true});
    await refreshOutbox();folder="pending";await draftList();
    msg("Черновики связаны с карточкой Б24 № "+result.letterId+". Письмо не отправлено.","ok");
  }
  async function open(where) {
    if(processing) return;
    if(typeof _desk!=="undefined"&&_desk.editing) {
      if(typeof showToast==="function") showToast("Сначала завершите редактирование открытого черновика.","error");
      return;
    }
    if(!box.open) box.showModal();
    show(where);
    run(async()=>{
      await library();
      if(!book.crm) {
        all('[data-source="crm-companies"],[data-folder="crm-cards"]').forEach(b=>b.disabled=!book.personalDirectory||!b.dataset.source);
        el("drafts").replaceChildren();
      }
      modeUI(mode);
      if(where==="exchange") await draftList();
      else if(where==="registrations") await registrations();
      else if(where==="mailbox") await mailbox();
      else if(where==="compose") await recipients(offset);
      msg();
    });
  }
  function close() {
    if(processing || !dirtyOK() || !leaveReview()) return;
    ticket=null;editDirty=false;previewDirty=false;review=[];el("preview-list").replaceChildren();
    stopPolling();
    if(registration) el("shared-files").value="";
    if(delivery){selection.clear();clearMailReview();el("mail-password").value="";}
    box.close();
  }
  function navigate(where) {
    if(processing||!dirtyOK()||!leaveReview()) return;
    editDirty=false;previewDirty=false;
    if(where==="exchange") {draftList();return;}
    show(where);
    if(where==="mailbox") {run(mailbox);return;}
    if(where==="registrations") {registrations();return;}
    if(where==="library") run(async()=>{await library();el("forms-info").open=false;msg();});
    if(where==="compose") recipients(offset);
  }
  box.addEventListener("keydown",e=>e.stopPropagation());
  box.addEventListener("cancel",e=>{e.preventDefault();close();});
  el("close").onclick=close;
  if(registration) {
    document.querySelectorAll('[data-sbl-open="registrations"],[data-tab="registrations"]').forEach(b=>b.hidden=false);
    box.querySelector(".sbl-safe").textContent=delivery?"С подтверждением":"Без отправки";
    el("review-help").textContent="При сохранении каждого нового письма Б24 создаст карточку, а служба исходящих присвоит номер, запишет его в реестр и оформит PDF. Уберите отметку у писем, которые пока не нужно регистрировать. "+
      (delivery?"Отправка потребует отдельного подтверждения.":"Отправка отключена.");
    el("shared").hidden=false;
    el("shared-files").onchange=()=>{previewDirty=true;sharedInfo();};
    el("clear-files").onclick=()=>{el("shared-files").value="";sharedInfo();};
  }
  if(delivery) {
    document.querySelectorAll('[data-sbl-open="mailbox"],[data-tab="mailbox"]').forEach(b=>b.hidden=false);
    el("mail-tools").hidden=false;
    el("mail-form").onsubmit=e=>{
      e.preventDefault();
      if(!sender||processing) return;
      run(async()=>{
        const payload={address:sender.address,revision:sender.revision,
          password:el("mail-password").value,signature:el("mail-signature").value};
        el("mail-password").value="";
        showMailbox(await api("mail-connect",payload));
        msg("Рабочий ящик подключён. Письма не отправлялись.","ok");
      },"Проверяем вход в почту…");
    };
    el("mail-remove").onclick=()=>{
      if(!sender?.connected || !confirm("Отключить этот ящик от Sellbird и удалить сохранённый пароль приложения?"))return;
      run(async()=>{
        showMailbox(await api("mail-disconnect",{revision:sender.revision}));
        msg("Ящик отключён.","ok");
      });
    };
    el("mail-all").onchange=()=>{
      for(const cb of all("[data-deliver]")) {
        cb.checked=el("mail-all").checked;
        if(cb.checked)selection.add(cb.dataset.deliver);else selection.delete(cb.dataset.deliver);
      }
      syncChoice();
    };
    el("mail-refresh").onclick=()=>run(async()=>{msg();await registrations(regOffset);});
    el("mail-go").onclick=el("mail-back").onclick=()=>{show("registrations");registrations(regOffset);};
    el("mail-agree").onchange=refreshButton;
  }
  document.querySelectorAll("[data-sbl-open]").forEach(b=>b.onclick=()=>open(b.dataset.sblOpen));
  all("[data-tab]").forEach(b=>b.onclick=()=>navigate(b.dataset.tab));
  all("[data-back]").forEach(b=>b.onclick=()=>navigate("exchange"));
  all("[data-mode]").forEach(b=>b.onclick=()=>{if(mode!==b.dataset.mode) formDirty=true;modeUI(b.dataset.mode);});
  all("[data-folder]").forEach(b=>b.onclick=()=>{folder=b.dataset.folder;draftList();});
  all("[data-source]").forEach(b=>b.onclick=()=>{
    source=b.dataset.source;el("term").value="";recipients();
  });
  for (const field of ["subject","body","intro"]) el(field).onfocus=e=>focusField=e.target;
  el("document").onchange=docUI;
  el("ai-pdf").onchange=docUI;
  el("forms-info").ontoggle=()=>{if(el("forms-info").open) loadForms();};
  el("start").onclick=()=>{if(changeOK()){chooseTemplate(null,true);navigate("compose");}};
  el("new").onclick=()=>{if(changeOK()){chooseTemplate(null);msg();}};
  el("save-template").onclick=()=>saveTemplate(false);
  el("copy-template").onclick=()=>saveTemplate(true);
  el("template").onchange=()=>{
    if(!changeOK()){el("template").value=activeTemplate?.id||"";return;}
    chooseTemplate(book.templates.find(t=>t.id===el("template").value));
    msg();
  };
  box.querySelector(".sbl-editor").addEventListener("input",e=>{if(e.target!==el("template")) formDirty=true;});
  box.querySelector('[data-panel="edit"]').addEventListener("input",()=>editDirty=true);
  el("edit-document").onchange=()=>el("edit-intro-wrap").hidden=!free(el("edit-document").value);
  el("search").onsubmit=e=>{e.preventDefault();recipients();};
  el("all").onclick=()=>{
    msg();
    for(const cb of all("[data-company]")) if(!cb.disabled&&!cb.checked) cb.click();
    if(all("[data-company]").some(cb=>cb.disabled))msg("Выбраны доступные адресаты. Если контактов несколько, выберите нужный.");
  };
  el("clear-list").onclick=clearRecipients;
  el("clear").onclick=()=>{
    for(const cb of all("[data-company]")) {cb.checked=false;chosen.delete(cb.dataset.company);}
    counter();
  };
  el("manual").onsubmit=e=>{
    e.preventDefault();
    const person=Object.fromEntries(new FormData(e.target));
    if(selectRecipient("manual:"+(++manualNumber),person)) {e.target.reset();msg("Адресат добавлен.","ok");}
  };
  el("go-back").onclick=()=>navigate("compose");
  el("stop").onclick=()=>{stop=true;msg("Остановимся после текущего письма.");};
  el("retry").onclick=()=>run(()=>prepare(true),"Повторяем подготовку…");
  el("action").onclick=()=>{
    if(page==="compose") run(()=>prepare(),"Проверяем адресатов и поля…");
    else if(page==="review") run(saveReview,registration?"Сохраняем письма и приложения…":"Сохраняем личные черновики…");
    else if(page==="registrations"&&delivery) run(prepareMail,"Сверяем ящик, адресатов и приложения с Б24…");
    else if(page==="mail-review"&&delivery) run(confirmMail,"Передаём только выбранные письма…");
    else if(page==="registrations") run(async()=>{msg();await registrations(regOffset);});
    else if(page==="compare") run(sync,"Сверяем изменения и сохраняем…");
    else if(page==="edit") run(updateDraft,"Сохраняем…");
    else if(page==="exchange") run(()=>draftList(draftOffset));
  };
  counter();
})();

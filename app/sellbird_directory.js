// The server selects the workspace and the Bitrix owner from the current KPI session.
const directoryView = (()=>{
  const modes={
    companies:["companies","Мои компании","Все компании Б24, за которые вы отвечаете."],
    prospects:["contacts","Мои контакты","Ваши контакты Б24, в том числе без компании или электронной почты."],
    discover:["new","Новые клиенты","Здесь собраны ваши находки после проверки по Б24, 1С и кабинетам Sellbird."]
  };
  const views=new Map();
  const el=(tag,cls,text)=>{
    const item=document.createElement(tag);
    if(cls)item.className=cls;
    if(text!=null)item.textContent=text;
    return item;
  };
  const button=(caption,action,cls="btn btn-sm")=>{
    const b=el("button",cls,caption);
    b.type="button";b.onclick=action;return b;
  };
  const link=(href,title)=>{
    const a=el("a","sb-link",title+" ↗");
    a.href=href;a.target="_blank";a.rel="noopener noreferrer";return a;
  };
  const site=value=>{
    try{
      const u=new URL(/^https?:\/\//i.test(value)?value:"https://"+value);
      if(!["https:","http:"].includes(u.protocol)||u.username||u.password||!u.hostname.includes("."))return null;
      return link(u.origin,u.hostname.replace(/^www\./,""));
    }catch{return null;}
  };
  function showReport(box,answer){
    box.replaceChildren();
    box.hidden=!answer?.details?.length;
    if(box.hidden)return;
    const labels={
      added:["added","Добавлено","Карточка в списке новых клиентов."],
      known:["known","Уже известна","Есть совпадение в Б24, 1С или Sellbird."],
      repeat:["known","Повтор в выдаче","Домен или реквизиты уже встречались в этом поиске."],
      city:["rejected","Не подтверждён город","Не удалось подтвердить город «"+answer.city+"»."],
      industry:["rejected","Не подтверждена отрасль","На сайте нет совпадения с запросом «"+answer.phrase+"»."],
      industry_city:["rejected","Не подтверждены отрасль и город","На сайте не нашли подтверждения ни для отрасли, ни для города."],
      reference:["rejected","Справочный ресурс","Нет подтверждённого сайта предприятия."],
      unavailable:["unavailable","Сайт не открылся","Не удалось проверить содержимое сайта."]
    };
    const when=new Date(answer.created*1000).toLocaleString("ru-RU",
      {day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"Asia/Yekaterinburg"});
    const header=el("summary","sb-report-head");
    const title=el("span","sb-title");
    title.append(el("strong","","Результаты поиска · "+answer.checked),
      el("small","sb-muted",[answer.phrase,answer.city,answer.engine==="codex"?"Codex":"Обычный поиск",when].filter(Boolean).join(" · ")));
    header.append(title,el("span","sb-badge","Добавлено "+answer.added),el("span","sb-chevron","›"));
    const filters=el("div","sb-report-filters"),rows=el("div","sb-report-rows");
    filters.setAttribute("role","group");
    filters.setAttribute("aria-label","Отбор результатов поиска");
    const records=answer.details.map(detail=>{
      const [group,status,reason]=labels[detail.status]||labels.unavailable;
      const line=el("div","sb-result"),identity=el("div","sb-title"),result=el("div","sb-title");
      line.dataset.group=group;
      if(detail.name)identity.append(el("strong","",detail.name));
      const address=detail.host&&site(detail.host);
      if(address)identity.append(address);
      if(!address&&!detail.name)identity.append(el("span","","Ссылка недоступна"));
      result.append(el("strong","sb-result-status",status),el("small","sb-muted",reason));
      line.append(identity,result);
      return {group,line};
    });
    const buttons=[];
    function select(group){
      for(const b of buttons)b.setAttribute("aria-pressed",String(b.dataset.group===group));
      rows.replaceChildren(...records.filter(r=>group==="all"||r.group===group).map(r=>r.line));
    }
    for(const [group,label] of [["all","Все"],["added","Добавлено"],["known","Уже известны"],
        ["rejected","Не подошли"],["unavailable","Не открылись"]]){
      const count=group==="all"?records.length:records.filter(r=>r.group===group).length;
      if(!count)continue;
      const b=button(label+" · "+count,()=>select(group),"btn btn-sm");
      b.dataset.group=group;buttons.push(b);filters.append(b);
    }
    select("all");
    box.append(header,filters,rows);
    box.open=true;
  }
  async function post(action,body){
    const r=await authFetch("/api/directory/"+action,{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result=await r.json();
    if(!r.ok)throw Error(result.error||"Не удалось загрузить данные.");
    return result;
  }
  async function logout(){
    const r=await fetch("/api/logout",{method:"POST",mode:"same-origin",credentials:"same-origin",
      headers:{"Content-Type":"application/json"},body:"{}"});
    if(r.ok){localStorage.setItem("kpi-session-changed",String(Date.now()));leaveWorkspace();}
  }
  function draft(email,recipient){
    const form=document.querySelector("#personal-draft");
    if(!form)return;
    const field=form.elements.to;
    if((field.value||form.elements.subject.value||form.elements.body.value)&&field.value!==email&&
       !confirm("Изменить получателя открытого черновика? Тема и текст сохранятся."))return;
    goTab("outbox");
    document.querySelector("#personal-compose").open=true;
    field.value=email;field.dispatchEvent(new Event("input",{bubbles:true}));
    if(form.dataset?.register==="1")form.dispatchEvent(new CustomEvent("sellbird-recipient",{detail:{...recipient,email}}));
    form.elements.subject.focus();form.scrollIntoView({block:"center"});
  }
  function channels(row,recipient){
    const group=el("div","sb-channels");
    for(const phone of row.phones||[])group.append(el("span","sb-tel",phone));
    for(const address of row.emails||[]){
      const part=el("div","sb-mail");
      part.append(el("span","",address));
      if(/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)){
        const write=button("Черновик",()=>draft(address,recipient));
        write.setAttribute("aria-label","Подготовить черновик для "+address);
        part.append(write);
      }
      group.append(part);
    }
    for(const url of row.web||[]){
      const a=site(url); if(a)group.append(a);
    }
    if(!group.childElementCount)group.append(el("span","sb-muted","Телефон и почта не указаны"));
    return group;
  }
  function crm(kind,r){
    return link("https://crm.transtehcom.ru/crm/"+(kind==="contacts"?"contact":"company")+
      "/details/"+encodeURIComponent(r.id)+"/","Открыть в Б24");
  }
  function card(row,kind){
    const box=el("details","sb-record");
    box.dataset.key=row.id;
    const line=el("summary","sb-line"), label=el("span","sb-title");
    const companyNames=(row.companies||[]).map(x=>x.name).join(", ");
    const hint=kind==="contacts"?[row.position,companyNames].filter(Boolean).join(" · "):
      [row.inn?.length?"ИНН "+row.inn.join(", "):"",row.city,row.industry].filter(Boolean).join(" · ");
    label.append(el("strong","",row.name),el("small","sb-muted",hint||
      (kind==="contacts"?"Нет компании в вашем списке":"Дополнительные данные не указаны")));
    const preview=el("span","sb-preview");
    preview.append(el("span","",row.phones?.[0]||""),el("span","sb-muted",row.emails?.[0]||""));
    const badge=kind==="companies"?"Контактов · "+(row.contacts?.length||0):kind==="new"?(row.source==="Codex"?"Codex":"Sellbird"):"Б24";
    line.append(label,preview,el("span","sb-badge",badge),el("span","sb-chevron","›"));
    const body=el("div","sb-body");
    const companies=kind==="companies"?[{id:row.id,name:row.name}]:row.companies||[];
    body.append(channels(row,kind==="contacts"?{contactId:row.id,companies}:
      {name:row.name,companies:kind==="new"?[]:companies}));
    if(row.kpp?.length)body.append(el("div","sb-muted","КПП "+row.kpp.join(", ")));
    if(kind!=="new")body.append(crm(kind,row));
    else body.append(el("span","sb-muted","Найдено "+new Date(row.created*1000).toLocaleString("ru-RU")));
    for(const co of row.companies||[]){
      const sub=el("div","sb-related");
      sub.append(el("strong","",co.name),crm("companies",co));body.append(sub);
    }
    for(const contact of row.contacts||[]){
      const sub=el("div","sb-related");
      sub.append(el("strong","",contact.name),el("span","sb-muted",contact.position),crm("contacts",contact));
      const info=channels(contact,{contactId:contact.id,companies});info.classList.add("sb-wide");sub.append(info);body.append(sub);
    }
    box.append(line,body);
    return box;
  }
  function makeInput(placeholder,limit){
    const field=el("input","form-input");
    field.setAttribute("aria-label",placeholder);field.placeholder=placeholder;
    field.type="search";field.maxLength=limit;field.autocomplete="off";
    return field;
  }
  function setup(id){
    const [kind,title,description]=modes[id];
    const section=document.getElementById(id);
    section.dataset.directory=kind;
    const header=section.querySelector(".section-head");
    const heading=el("div","sb-heading");
    heading.append(el("h1","",title),el("p","",description));
    heading.firstChild.tabIndex=-1;
    const sign=el("div","sb-login");
    if(document.documentElement.dataset.directoryMode==="pilot"){
      sign.append(el("span","sb-badge","Тест · Только черновики"),button("Выйти",logout));
    }else{
      if(document.getElementById("kpi-drafts-only"))sign.append(el("span","sb-badge",
        document.getElementById("personal-draft")?.dataset?.delivery?"Отправка с подтверждением":
        document.getElementById("personal-draft")?.dataset?.register?"Оформление без отправки":"Только черновики"));
      const back=el("a","btn btn-sm","В дашборд");
      back.href="/";
      sign.append(back);
    }
    header.replaceChildren(heading,sign);
    const root=el("div","sb-directory");
    root.setAttribute("translate","no");
    const bar=el("div","sb-bar");
    const term=makeInput(kind==="contacts"?"Имя, компания, телефон или почта":"Название, ИНН, сайт или телефон",100);
    const stamp=el("div","sb-stamp"),list=el("div","sb-list"),pager=el("div","sb-pager");
    const state=el("div","sb-state");state.setAttribute("role","status");
    bar.append(term,stamp);
    let offset=0,sequence=0,last="",timer,run,ai,report,reportKey="";
    const restoreReport=(answer,force=false)=>{
      if(!report)return;
      const key=answer?JSON.stringify(answer):"";
      if(!force&&key===reportKey)return;
      reportKey=key;
      showReport(report,answer);
    };
    const enableSearch=ready=>{
      if(run)run.disabled=!ready||run.dataset.busy==="yes";
      if(ai)ai.disabled=run.disabled;
    };
    const reload=async(quiet=false)=>{
      if(!section.classList.contains("active"))return;
      const ticket=++sequence;
      if(!quiet)state.textContent="Загружаем…";
      try{
        const result=await post("page",{kind,query:term.value.trim(),offset});
        if(ticket!==sequence||!section.classList.contains("active"))return;
        enableSearch(result.ready);
        if(report&&run.dataset.busy!=="yes")restoreReport(result.last_search);
        const opts={hour:"2-digit",minute:"2-digit",timeZone:"Asia/Yekaterinburg"};
        const when=ts=>new Date(ts*1000).toLocaleTimeString("ru-RU",opts);
        stamp.textContent=result.ready?"Обновлено в "+when(result.updated)+" · каждый час":
          result.failed?"Обновление не удалось":"Обновляем справочники…";
        const tabs=document.querySelectorAll("#screen-nav .pill");
        if(tabs.length===3){
          Object.values(modes).forEach(([key,name],i)=>{
            tabs[i].textContent=name+(result.ready?" · "+result.counts[key]:"");
          });
        }
        const check=[result.updated,result.ready,result.total,result.items[0]?.id,offset,term.value].join("/");
        if(quiet&&last===check)return;
        last=check;
        const open=new Set([...list.querySelectorAll("details[open]")].map(x=>x.dataset.key));
        list.replaceChildren();pager.replaceChildren();
        if(!result.ready){
          state.textContent=result.failed?
            "Поиск приостановлен. Следующая попытка обновления "+(result.next?"в "+when(result.next):"через пять минут")+".":
            "Проверяем Б24, 1С и кабинеты Sellbird. Данные появятся автоматически.";
          return;
        }
        if(!result.items.length&&offset>0){offset=0;return reload()}
        if(!result.total){
          state.textContent=term.value?"Ничего не найдено. Измените запрос.":kind==="new"?
            (reportKey?"В списке новых клиентов пока нет карточек.":"Задайте отрасль и город, чтобы найти новых клиентов."):
            "В Б24 пока нет закреплённых за вами карточек в этом разделе.";
          return;
        }
        state.textContent="Показаны "+(offset+1)+"–"+(offset+result.items.length)+" из "+result.total;
        for(const row of result.items){
          const item=card(row,kind);item.open=open.has(row.id);list.append(item);
        }
        const move=step=>{offset+=step;reload();bar.scrollIntoView({block:"start"})};
        if(offset)pager.append(button("← Назад",()=>move(-25)));
        if(offset+result.items.length<result.total)pager.append(button("Далее →",()=>move(25)));
      }catch(e){
        if(ticket===sequence){
          last="";list.replaceChildren();pager.replaceChildren();stamp.textContent="";
          restoreReport(null);
          enableSearch(false);
          state.textContent=e.message||"Не удалось получить данные.";
        }
      }
    };
    term.oninput=()=>{
      offset=0;sequence++;clearTimeout(timer);timer=setTimeout(()=>reload(),220);
    };
    if(kind==="new"){
      term.placeholder="Поиск по найденным компаниям";term.setAttribute("aria-label",term.placeholder);
      const form=el("form","sb-discover"),phrase=makeInput("Например, производство оборудования",100);
      const city=makeInput("Например, Екатеринбург",64),note=el("p","sb-muted");
      phrase.required=true;phrase.minLength=3;
      run=el("button","btn btn-primary","Найти новых");run.disabled=true;
      const actions=el("div","sb-search-actions");
      actions.append(run);
      if(document.documentElement.dataset.directoryMode==="live"){
        ai=el("button","btn","Найти с Codex");ai.disabled=true;
        actions.append(ai);
      }
      note.setAttribute("role","status");
      note.textContent="Укажите только отрасль и город, без данных клиентов."+
        (ai?" «Найти с Codex» использует лимит Sellbird.":"");
      const what=el("label","","Отрасль"),where=el("label","","Город");
      what.append(phrase);where.append(city);
      form.append(what,where,actions,note);
      form.onsubmit=async e=>{
        e.preventDefault();
        if(run.disabled)return;
        const useCodex=!!ai&&e.submitter===ai;
        const active=useCodex?ai:run,caption=active.textContent;
        run.dataset.busy="yes";enableSearch(false);active.textContent="Ищем…";
        report.open=false;
        note.textContent=useCodex?"Codex ищет сайты. Sellbird проверит их по вашим базам. Это может занять до трёх минут.":
          "Ищем сайты и проверяем найденные компании. Это может занять до двух минут.";
        try{
          const answer=await post("find",{phrase:phrase.value.trim(),city:city.value.trim(),engine:useCodex?"codex":"web"});
          restoreReport(answer,true);
          const parts=[useCodex?"Codex":"Обычный поиск","Проверено "+answer.checked,"Добавлено "+answer.added];
          if(answer.skipped)parts.push("Пропущено "+answer.skipped);
          if(answer.cached)parts.push("Использована недавняя выдача с повторной проверкой сайтов");
          note.textContent=answer.checked?parts.join(" · "):"Запрос совпал с существующей записью. Повторный поиск не запущен.";
          offset=0;term.value="";
        }catch(e){
          const hint=ai&&!useCodex&&/По этому запросу нет результатов|Сайтов компаний|Поисковые сервисы/.test(e.message||"");
          note.textContent=(e.message||"Не удалось выполнить поиск.")+(hint?" Попробуйте «Найти с Codex».":"");
        }
        finally{
          run.dataset.busy="";active.textContent=caption;await reload();
        }
      };
      report=el("details","sb-report");report.hidden=true;
      root.append(form,report,el("strong","sb-found-title","Сохранённые новые клиенты"));
    }
    root.append(bar,state,list,pager);
    section.append(root);
    return reload;
  }
  return function directoryView(id,quiet=false){
    if(!Object.hasOwn(modes,id))return false;
    if(!views.has(id))views.set(id,setup(id));
    views.get(id)(quiet);
    return true;
  };
})();
function directoryRefresh(id){return directoryView(id,true)}

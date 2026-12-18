// Dashboard module. Only the authenticated report endpoints return CRM data.
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = n => n==null ? '—' : Number(n).toLocaleString('ru-RU',{maximumFractionDigits:2});
const percent = n => n==null ? '—' : fmt(n)+'%';
const date = stamp => stamp ? stamp.slice(0,10).split('-').reverse().join('.')+(stamp.length>10?' '+stamp.slice(11,16):'') : '—';
const duration = n => {
  if(n==null)return '—';
  const d=Math.floor(n/86400),h=Math.floor(n%86400/3600),m=Math.floor(n%3600/60);
  return [d?d+' д':'' ,h?h+' ч':'',m?m+' мин':'',!d&&!h&&!m?(n%60)+' с':''].filter(Boolean).join(' ');
};
const link = (url,text) => url&&/^https?:\/\/[^/]+\//.test(url)?`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(text)} <span aria-hidden="true">↗</span></a>`:esc(text);
const chip = (key,title,value) => `<button type="button" class="mk-chip" data-group="${esc(key)}">${esc(title)} <b>${fmt(value)}</b></button>`;
const tag = t => `<span class="mk-tag">${esc(t)}</span>`;
const option = (k,title,value) => `<option value="${esc(k)}" ${k===value?'selected':''}>${esc(title)}</option>`;
const style = `<style>
.mk{display:grid;grid-template-columns:minmax(0,1fr);gap:16px;--mk:var(--teal,#31b8b2);--mk-soft:color-mix(in srgb,var(--mk) 8%,var(--surface));--mk-stroke:color-mix(in srgb,var(--mk) 34%,var(--line))}
.mk :is(h1,h2,h3,p){margin:0}.mk :is(.panel,.panel-b,.panel-h){min-width:0}.mk .panel-b{line-height:1.55}.mk .panel-h{gap:10px;flex-wrap:wrap}
.mk .head{margin:0;gap:14px;align-items:center;flex-wrap:wrap}
.mk .head .btn{text-decoration:none;color:var(--fg)}.mk .head h1 a{color:inherit;text-decoration:none}.mk .head h1 a:hover{text-decoration:underline;text-underline-offset:4px}
@media(min-width:851px){.mk.mk-trial article>.panel-h{min-height:96px;align-items:flex-start}}
.mk .sub{overflow-wrap:anywhere}.mk p{font-size:13px;color:var(--fg-2)}
.mk .mk-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:15px}
.mk .mk-tool,.mk .mk-filters,.mk .mk-chips,.mk .mk-pager{display:flex;flex-wrap:wrap;align-items:center;gap:9px}
.mk .mk-filters{gap:14px;padding:14px 18px;align-items:end}.mk .mk-filters label{display:grid;flex:1 1 152px;min-width:0;gap:5px;font-size:12px;color:var(--fg-2)}
.mk :is(select,input){width:100%;min-width:0;min-height:36px;border-radius:6px;border:1px solid var(--line-strong);padding:7px 10px;background:var(--surface);font:500 13px var(--body,Montserrat,sans-serif);color:var(--fg)}
.mk .mk-filters .mk-reset{align-self:end}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager){appearance:none;text-align:left;cursor:pointer;font:inherit;color:var(--fg);border:1px solid transparent;transition:background .16s,box-shadow .16s,transform .16s}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager):is(:hover,:focus-visible,[aria-pressed=true]){box-shadow:0 0 0 2px var(--mk) inset;outline:0}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager):active{transform:translateY(1px)}
.mk .mk-card{display:flex;align-items:center;gap:12px;justify-content:space-between;background:linear-gradient(105deg,var(--surface),var(--accent-soft));border-color:var(--line);border-radius:11px;padding:17px 20px;min-width:0}
.mk .mk-card .eyebrow{color:var(--accent);line-height:1.55}
.mk .mk-value{font:600 clamp(26px,2.4vw,36px)/1.2 Oswald,sans-serif;color:var(--accent);font-variant-numeric:tabular-nums}
.mk .mk-caption{font-size:12px;color:var(--fg-2);margin-top:5px}
.mk .mk-step{background:none;display:grid;grid-template-columns:minmax(174px,24%) 1fr minmax(46px,6%) 74px;gap:16px;align-items:center;width:100%;padding:13px;border-radius:7px}
.mk .mk-step+.mk-step{border-top:1px solid var(--line)}
.mk .mk-step b,.mk .mk-count{text-align:right;font-size:16px}
.mk .mk-step :last-child{text-align:right;font-size:12px;color:var(--fg-2)}
.mk .mk-track{height:10px;background:var(--line);border-radius:8px;overflow:hidden}
.mk .mk-track i{display:block;height:100%;border-radius:inherit;background:linear-gradient(90deg,#394a9d,#42bfba);transform-origin:left}
.mk .mk-step:is([aria-pressed=true],:hover){background:var(--mk-soft)}
.mk .mk-pairs{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:12px 0}
.mk .mk-inline{display:flex;gap:20px;justify-content:space-between;align-items:center;background:var(--mk-soft);border-color:var(--mk-stroke);padding:13px;border-radius:8px}
.mk .mk-inline span{font-size:14px;font-weight:600}.mk .mk-inline small{display:block;line-height:1.4;margin-top:3px;color:var(--fg-2);font-weight:400}.mk .mk-inline b{font-size:22px}
.mk .mk-people{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(205px,100%),1fr));margin-top:12px}
.mk .mk-manager{border-color:var(--line);border-radius:9px;background:var(--surface-2);padding:14px;display:grid;gap:5px;font-size:13px}.mk .mk-manager b{color:var(--accent);font-size:20px}
.mk .mk-info{font-size:13px;padding:12px 15px;border-radius:8px;background:var(--mk-soft);line-height:1.6;border-left:3px solid var(--mk)}
.mk .mk-detail{scroll-margin-top:114px}.mk .mk-detail .panel-h input{width:min(310px,100%)}
.mk .mk-scroll{overflow:auto;max-height:570px}
.mk table{width:100%;border-collapse:collapse;line-height:1.5;text-align:left}
.mk th{background:var(--surface);position:sticky;top:0;z-index:1;font-size:12px;color:var(--fg-2)}
.mk td,.mk th{padding:10px;border-bottom:1px solid var(--line);vertical-align:top;white-space:normal;overflow-wrap:anywhere;min-width:114px}
.mk td{font-size:12px}.mk td:first-child{min-width:170px}.mk td a{color:var(--accent);font-weight:600;text-decoration:underline;text-underline-offset:2px}.mk tr:hover td{background:var(--mk-soft)}
.mk .mk-tag,.mk .mk-chip{display:inline-flex;align-items:center;gap:6px;max-width:100%;font-size:12px;border-radius:6px;color:var(--fg);padding:6px 9px;background:var(--accent-soft)}
.mk .mk-tag{font-size:11px;padding:3px 7px;margin:3px 4px 0 0}.mk .mk-chip b{color:var(--accent);font-weight:700}
.mk .mk-pager{justify-content:flex-end;padding:12px 0 0}.mk .mk-detail:empty{display:none}
.mk article .panel-b{display:grid;gap:12px;align-content:start}.mk .mk-stat{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.mk .mk-stat small{font-size:13px;color:var(--fg-2)}
.mk .mk-cardhead{display:grid;gap:4px}.mk .mk-cardhead .eyebrow{color:var(--accent);font-size:11px}
.mk .mk-method{border-top:1px solid var(--line);padding:8px 0 0;font-size:12px;color:var(--fg-2)}.mk .mk-method summary{cursor:pointer;color:var(--accent);font-weight:600}.mk .mk-method p{margin:8px 0}
@media(min-width:1450px){.mk.mk-trial .mk-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:850px){.mk .mk-grid,.mk .mk-pairs{grid-template-columns:minmax(0,1fr)}.mk .mk-step{gap:8px;grid-template-columns:1fr 50px 66px}.mk .mk-step .mk-track{grid-row:2;grid-column:1/-1}.mk .mk-value{font-size:25px}}
@media(prefers-reduced-motion:no-preference){.mk .mk-track i{animation:mk-in .52s cubic-bezier(.15,.76,.38,1) both}@keyframes mk-in{from{transform:scaleX(0)}}}
</style>`;

function drill(root,groups){
  const block=root.querySelector('.mk-detail');
  function open(key){
    const group=groups[key]; if(!group)return;
    const {title,head,rows}=group;
    root.querySelectorAll('[data-group]').forEach(x=>x.setAttribute('aria-pressed',String(x.dataset.group===key)));
    block.innerHTML=`<div class="panel-h"><h2>${esc(title)} · ${rows.length}</h2><input type="search" placeholder="Поиск по списку" aria-label="Поиск по списку"></div>
      <div class="panel-b"><div class="mk-scroll"></div><div class="mk-pager"></div></div>`;
    const input=block.querySelector('input'),table=block.querySelector('.mk-scroll'),pager=block.querySelector('.mk-pager');
    let page=0, size=20;
    function draw(){
      const q=input.value.toLowerCase().trim();
      const filtered=q?rows.filter(cells=>cells.join(' ').replace(/<[^>]*>/g,' ').toLowerCase().includes(q)):rows;
      const first=page*size;
      table.innerHTML=filtered.length?`<table><thead><tr>${head.map(h=>' <th>'+esc(h)+'</th>').join('')}</tr></thead>
        <tbody>${filtered.slice(first,first+size).map(cells=>'<tr>'+cells.map(c=>'<td>'+c+'</td>').join('')+'</tr>').join('')}</tbody></table>`:'<p>Записей нет.</p>';
      pager.innerHTML=filtered.length>size?`<span class="small muted">${first+1}–${Math.min(first+size,filtered.length)} из ${filtered.length}</span>
        <button class="btn" data-page="-1" ${!page?'disabled':''}>← Назад</button><button class="btn" data-page="1" ${first+size>=filtered.length?'disabled':''}>Далее →</button>`:'';
      table.scrollTop=0;
    }
    input.oninput=()=>{page=0;draw()};
    pager.onclick=e=>{const b=e.target.closest('button[data-page]');if(b&&!b.disabled){page+=Number(b.dataset.page);draw()}};
    draw();
    block.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
  }
  root.addEventListener('click',e=>{const b=e.target.closest('[data-group]');if(b&&root.contains(b))open(b.dataset.group)});
}

export function funnel(container,data,filters,change){
  const root=document.createElement('div');root.className='mk';container.replaceChildren(root);
  if(!data.available){
    root.innerHTML=style+'<div class="panel panel-b">'+esc(data.message)+'</div>';return;
  }
  const {rows,steps}=data,groups=Object.create(null);
  const title={total:'Лиды маркетинга',taken:'Лиды, взятые в работу',meeting:'Переговоры о встрече',
    request:'Запрос ТКП', created:'Созданные сделки', won:'Успешные сделки',
    no_touch:'Закрыты без касаний',check:'Проверить связь со сделкой',
    createdLead:'Лиды с созданной сделкой',wonLead:'Лиды с успешной сделкой',assigned:'Назначения из истории'};
  const record=r=>link(r.url,'№ '+r.id)+'<br>'+esc(r.title)+'<br>'+r.tags.map(tag).join('');
  const first=r=>r.first?link(r.first.url,r.first.kind)+'<br>'+esc(r.first.name)+'<br>'+date(r.first.at):
    (r.unknown_touch?'Данные неполные':'Нет касания');
  const assigned=r=>r.assignment?date(r.assignment.at)+'<br><span class="muted small">'+
    esc(r.assignment.owner===r.owner?r.manager:r.assignment.owner===r.first?.owner?r.first.name:'Б24 № '+r.assignment.owner)+' · История Б24</span>':'—';
  const base=(name,items,event)=>({title:name,
    head:['Лид','Ответственный','Статус','Создание',event?title[event]:'Распределение','Назначение','Первое касание'],
    rows:items.map(r=>[record(r),esc(r.manager),esc(r.status),date(r.created),date(event?r[event]:r.distributed),assigned(r),first(r)])});
  groups.total=base(title.total,rows);
  for(const key of ['taken','meeting','request'])groups[key]=base(title[key],rows.filter(r=>r[key]),key);
  groups.assigned=base(title.assigned,rows.filter(r=>r.assignment));
  groups.no_touch=base(title.no_touch,rows.filter(r=>r.no_touch));
  groups.createdLead=base(title.createdLead,rows.filter(r=>r.deals.length));
  groups.wonLead=base(title.wonLead,rows.filter(r=>r.deals.some(d=>d.won)));
  for(const key of ['created','won','check']){
    const byId=new Map();
    for(const lead of rows)for(const d of key==='check'?lead.check:lead.deals){
      if(key==='won'&&!d.won)continue;
      if(!byId.has(d.id))byId.set(d.id,{d,leads:[]});
      byId.get(d.id).leads.push(lead);
    }
    groups[key]={title:title[key],head:['Сделка','Дата создания','Связь','Лид','Компания','Результат'],
      rows:[...byId.values()].map(({d,leads})=>[link(d.url,'№ '+d.id),date(d.created),
        key==='check'?'Только компания. В конверсию не входит.':'Прямая связь по ID лида',
        leads.map(record).join('<br>'),link(leads[0].company_url,'№ '+leads[0].company),d.won?'Успешная':'Успех не зафиксирован'])};
  }
  function conversion(key,label,pct,count){
    return `<button type="button" class="mk-card" data-group="${key}"><div><div class="eyebrow">${label}</div>
      <div class="mk-caption">Лидов с тегами · ${fmt(count)} из ${fmt(steps.total)}</div></div><b class="mk-value">${percent(pct)}</b></button>`;
  }
  function row(key){
    const value=steps[key],part=steps.total?value/steps.total:0;
    const sub=['created','won'].includes(key)?'шт.':steps.total?percent(part*100):'—';
    return `<button class="mk-step" type="button" data-group="${key}"><strong>${title[key]}</strong>
      <span class="mk-track"><i style="width:${Math.max(0,Math.min(100,part*100))}%"></i></span>
      <b>${fmt(value)}</b><span>${sub}</span></button>`;
  }
  function people(exact){
    const list=exact?data.exact_managers:data.managers;
    return list.map(m=>{
      const key=(exact?'exact':'estimate')+m.id,cl=exact?'exact_seconds':'seconds',since=exact?'Назначение':'Распределение';
      const pick=rows.filter(r=>r.first?.owner===m.id&&r[cl]!=null);
      groups[key]={title:m.name+' · '+since.toLowerCase(),head:['Лид',since,'Первое касание','Время до касания','Сейчас отвечает'],
        rows:pick.map(r=>[record(r),exact?assigned(r):date(r.distributed),first(r),duration(r[cl]),esc(r.manager)])};
      return `<button type="button" data-group="${key}" class="mk-manager"><strong>${esc(m.name)}</strong>
        <b>${duration(m.seconds)}</b><span class="muted small">Лидов с касанием · ${m.count}</span></button>`;
    }).join('');
  }
  const month=filters.month||'';
  const months=data.months.map(m=>option(m,new Date(m+'-01T12:00:00').toLocaleDateString('ru-RU',{year:'numeric',month:'long'}),month)).join('');
  const exact=people(true), approx=people(false);
  const timeBlock=`<section class="panel"><div class="panel-h"><h2>Среднее время до первого касания</h2>
      ${chip('assigned','Назначений из истории',data.assignments)}</div>
      <div class="panel-b"><p>От назначения ответственному до первой попытки связи. Недозвон учитывается. Группировка по тому, кто сделал первую попытку. Время календарное.</p>
      ${exact?'<div class="mk-people">'+exact+'</div>':'<div class="mk-info">Нет лидов, у которых подтверждены и момент назначения этому менеджеру, и первое касание после него.</div>'}
      <details class="mk-method" ${exact?'':'open'}><summary>От входа в «Распределённые» · отдельный ориентир</summary>
      <p>Переход на стадию может произойти раньше назначения. Эти интервалы не входят в среднее по назначениям.</p>
      ${approx?'<div class="mk-people">'+approx+'</div>':'<p>Нет пар «распределение и касание».</p>'}
      </details></div></section>`;
  root.innerHTML=style+`<div class="head"><div><div class="eyebrow">Воронки · Маркетинг</div><h1>Воронка маркетинговых лидов</h1>
    <div class="sub">Автор · ${esc(data.author)} · Только лиды с тегами · Данные на ${date(data.stamp)}</div></div></div>
    <section class="panel mk-filters">
      <label>Месяц создания<select id="mk-period">${option('','Весь период',month)}${months}</select></label>
      <label>С<input id="mk-from" type="date" value="${esc(data.start)}"></label>
      <label>По<input id="mk-to" type="date" value="${esc(data.end)}"></label>
      <label>Тег<select id="mk-tag">${option('','Все теги',filters.tag)}${data.filters.tags.map(t=>option(t,t,filters.tag)).join('')}</select></label>
      <label>Сейчас отвечает<select id="mk-manager">${option('','Все ответственные',filters.manager)}${data.filters.managers.map(m=>option(m.id,m.name,filters.manager)).join('')}</select></label>
      <button class="btn mk-reset" id="mk-reset" type="button">Сбросить</button>
    </section>
    ${!data.selected.length?'<p class="mk-info">За этот период данных нет. Выберите месяц из списка.</p>':''}
    <div class="mk-grid">${conversion('createdLead','Конверсия в созданные сделки',data.created_pct,data.created_leads)}
      ${conversion('wonLead','Конверсия в успешные сделки',data.won_pct,data.won_leads)}</div>
    <section class="panel"><div class="panel-h"><h2>Этапы воронки</h2><span class="muted small">По дате создания лида · ${date(data.start)} – ${date(data.end)}</span></div>
    <div class="panel-b">${['total','taken','meeting','request','created','won'].map(row).join('')}
    <div class="mk-pairs"><button type="button" class="mk-inline" data-group="no_touch"><span>Закрыты без касаний<small>Выигранные и проигранные лиды без попыток связи</small></span><b>${fmt(data.no_touch)}</b></button>
    <button type="button" class="mk-inline" data-group="check"><span>Проверить связь<small>Сделки по компаниям успешных лидов, без прямой связи</small></span><b>${fmt(data.unmatched)}</b></button></div>
    ${data.unknown_touch?'<p class="mk-info">Не удалось проверить касания у закрытых лидов · '+data.unknown_touch+'. В «Без касаний» они не вошли.</p>':''}
    <details class="mk-method"><summary>Как считаются этапы и конверсия</summary>
    <p>Отобраны лиды автора с непустыми тегами. «Взяты в работу» означает выход из «Распределённых» на любую другую стадию. Для переговоров и ТКП нужен реальный переход на соответствующий этап. Пропущенные этапы не добавляются. Повторный переход не увеличивает число лидов.</p>
    <p>В последних двух строках считаются уникальные сделки с прямой связью. В конверсии каждый лид с такой сделкой учитывается один раз. Успешный лид сам по себе сделкой не считается. События прослеживаются до даты обновления.</p></details></div></section>
    ${timeBlock}<section class="panel mk-detail"></section>`;
  const $=s=>root.querySelector(s);
  $('#mk-period').onchange=e=>{
    const v=e.target.value;
    if(!v){change({});return;}
    const [y,m]=v.split('-').map(Number);
    change({month:v,date_from:v+'-01',date_to:v+'-'+String(new Date(y,m,0).getDate()).padStart(2,'0')});
  };
  $('#mk-tag').onchange=e=>change({...filters,tag:e.target.value});
  $('#mk-manager').onchange=e=>change({...filters,manager:e.target.value});
  const dates=()=>{
    const a=$('#mk-from'),b=$('#mk-to');
    if(a.value&&b.value&&a.value>b.value){b.setCustomValidity('Окончание периода раньше начала');b.reportValidity();return;}
    b.setCustomValidity('');change({date_from:a.value,date_to:b.value});
  };
  $('#mk-from').onchange=dates;$('#mk-to').onchange=dates;
  $('#mk-reset').onclick=()=>change({});
  drill(root,groups);
}

export function trial(container,d,month,back,showFunnel){
  const root=document.createElement('div');root.className='mk mk-trial';container.replaceChildren(root);
  const t=d.marketing_trial;
  const groups=Object.create(null);
  const fields={name:'наименование',company_type:'тип компании',source:'источник',website:'сайт',contacts:'контакты',industry:'отрасль',region:'регион',inn:'ИНН',format:'формат названия',duplicate:'возможный дубль'};
  const reasons={non_target:'Не целевой',conflict:'Противоречие в связях',no_link:'Нет компании',unavailable:'Компания недоступна',
    unknown_date:'Неизвестна дата компании',after:'Компания создана позже',old:'Компания старше 5 дней',field_issues:'Заполнены не все поля',
    review:'Формальные условия выполнены',outside:'Комментарий в другом месяце',no_note:'Нет комментария автора',
    repeat:'Компания уже учтена',project_repeat:'Возможный повтор проекта'};
  const stat=(value,caption)=>`<div class="mk-stat"><b class="mk-value">${esc(value)}</b><small>${esc(caption)}</small></div>`;
  const group=(id,title,head,rows,label=title)=>{
    groups[id]={title,head,rows};return chip(id,label,rows.length);
  };
  const namesOf=values=>values.map(k=>fields[k]||k).join(', ');
  function leads(key,item){
    const projects=key==='marketing_investments';
    const head=['Лид','Дата создания','Этап','Компания','Дата компании','Проверка','Уточнить'];
    const detail=r=>[link(r.url,'Лид № '+r.id),date(r.created),esc(r.stage),
      r.company?link(r.company_url,'№ '+r.company):'—',date(r.co_created),esc(reasons[r.strict]||r.strict),
      esc([namesOf(r.missing),r.own?'Комментарий есть':'',r.company_note?'Есть запись в компании':''].filter(Boolean).join(' · ')||'—')];
    const chips=[group(key,'Все лиды автора',head,item.rows.map(detail),'Все лиды'),
      group(key+'-eligible','Без проигрыша «Не целевой»',head,item.rows.filter(r=>r.reason!=='non_target').map(detail),'После отбора')];
    for(const [code,label] of Object.entries(reasons)){
      const members=item.rows.filter(r=>r.strict===code);
      if(members.length)chips.push(group(key+code,label,head,members.map(detail),code==='review'?'На проверку':label));
    }
    return stat(item.candidates+' из '+item.goal,percent(item.percent)+' плана по формальным условиям')+
      '<div class="mk-chips">'+chips.join('')+'</div><p>'+
      (projects?'Проверить содержание комментария о проекте и повторные объекты одного заказчика.':
       'Нужно подтвердить потенциальный интерес и проверку рисков в Checko. Наличие комментария не доказывает его содержание.')+'</p>';
  }
  function tasks(id,label,v){
    const states={ok:'В срок',late:'С опозданием',open:'Не закрыта',future:'Срок впереди'};
    const head=['Задача','Срок','Закрыта','Результат','ТЗ и файлы'];
    const detail=r=>[link(r.url,'№ '+r.id+' · '+(r.title||'Задача')),date(r.deadline),date(r.delivered),
      esc(states[r.status]),r.brief_file?'ТЗ в названии файла':r.brief?'Найдено упоминание ТЗ':r.has_files?'Есть файлы, нужна проверка':'ТЗ не подтверждено'];
    const chips=[group(id,label,head,v.rows.map(detail),label)];
    for(const [code,name] of Object.entries(states)){
      const rows=v.rows.filter(r=>r.status===code);
      if(rows.length)chips.push(group(id+code,label+' · '+name,head,rows.map(detail),name));
    }
    return '<div class="mk-chips">'+chips.join('')+'</div>';
  }
  function content(i){
    const v=t.items[i.code];
    if(!v)return '<p>Нет подтверждённого среза за этот месяц.</p>';
    switch(i.code){
      case 'marketing_companies':case 'marketing_investments':return leads(i.code,v);
      case 'marketing_inbound':{
        const head=['Лид','Создан','Отдел','Рабочих дней'];
        const issues=v.overdue.map(r=>[link(r.url,'Лид № '+r.id),date(r.created),esc(r.department),fmt(r.days)]);
        return stat(issues.length,'просрочено вне отдела продаж')+
          '<div class="mk-chips">'+group('overdue','Не обработаны более двух рабочих дней',head,issues,'Просрочены')+
          tag('В пределах срока · '+v.recent)+tag('Отдел продаж · '+v.sales)+tag('Нет данных · '+v.unknown)+'</div>'+
          '<p>Очередь «Не обработан» на '+date(v.asof)+'. Просрочены лиды старше двух рабочих дней. День создания не входит в срок.</p>';
      }
      case 'marketing_crm':{
        const a=v.audit;
        const head=['Компания','Что проверить'];
        const entries=rows=>rows.map(r=>[link(r.url,'Компания № '+r.id),esc(namesOf(r.missing))]);
        return stat((a.total-v.issues.length)+' из '+a.total,'карточек без замечаний по формальным признакам')+
          '<div class="mk-chips">'+group('issues','Карточки для проверки',head,entries(v.issues),'С замечаниями')+
          Object.entries(fields).filter(([k])=>['inn','name','region','source','format','company_type','duplicate'].includes(k))
            .map(([k,name])=>group('co-'+k,'Проверить · '+name,head,entries(v.issues.filter(r=>r.missing.includes(k))),name)).join('')+'</div>'+
          '<p>Вся база на '+date(v.audit_date)+'. Сайт, телефон и e-mail учитываются при наличии. Актуальность контактов требует проверки.</p>'+
          tasks('instructions','Инструкции',v.instructions)+tasks('crm','CRM-процессы',v.crm)+
          '<p>Для общего результата нужны план и приёмка. Проверка карточек не определяет автора ошибок.</p>';
      }
      case 'marketing_materials':
        return stat(v.total?percent(v.rate):'—',v.total?'в срок · по задачам со сроком в месяце':'нет задач с тегом «Маркетинговые материалы»')+
          tasks('materials','Материалы',v)+
          (v.total?'<p>Задач с упоминанием ТЗ — '+v.brief+' из '+v.total+'. Для проверки плана нужна приёмка.</p>':
            '<p>Задачи попадут в расчёт после добавления тега. Без плана и приёмки процент не определяется.</p>');
      case 'marketing_discipline':
        return stat(percent(v.rate),v.ontime+' из '+v.due+' задач закрыты в срок · цель 95%')+
          tasks('discipline','Все задачи',v)+
          '<p>В долю входят только задачи ответственного с наступившим сроком в этом месяце.</p>';
    }
    return '';
  }
  function method(i){
    const note=i.draft_notes||{};
    const text={
      marketing_companies:'Лиды автора без тега «Инвестиции», кроме «Не целевой». Компания создана не более чем за пять суток до лида. Проверяются связь, ИНН, регион, отрасль, источник, сайт, контакты и комментарий автора. Одна компания учитывается раз за месяц.',
      marketing_investments:'Лиды автора с тегом «Инвестиции», кроме «Не целевой». Те же поля компании и комментарий автора о проекте. Срок создания компании не ограничен.',
      marketing_inbound:'Учитываются только лиды вне отдела продаж на стадии «Не обработан» старше двух рабочих дней. Для закрытого месяца используется последний успешный срез.',
      marketing_crm:'ИНН, название и его формат, тип, источник, регион. Дубли по ИНН и одинаковому названию. Для задач нужны теги «Маркетинг: инструкции» и «Маркетинг: CRM-процессы».',
      marketing_materials:'Задачи с тегом «Маркетинговые материалы». Сроки считаются по правилам исполнительской дисциплины. Признак ТЗ проверяется по названиям вложений, истории и результатам задачи.',
      marketing_discipline:'В числителе закрытые не позже срока. В знаменателе все задачи с наступившим сроком. Будущие и отменённые исключены.'
    };
    return `<details class="mk-method"><summary>Условия и вопросы к расчёту</summary><p>${esc(text[i.code])}</p>
      ${note.manual?'<p>'+esc(note.manual)+'</p>':''}${(note.questions||[]).map(q=>'<p>'+esc(q)+'</p>').join('')}</details>`;
  }
  root.innerHTML=style+`<div class="head"><div><div class="eyebrow">${esc(d.department)} · ${esc(d.position_title)}</div><h1>${link(d.url,d.name)}</h1>
    <div class="sub">${esc(month)} · Данные Битрикс24 на ${date(t.asof)}</div></div>
    <div class="mk-tool">${showFunnel?'<a class="btn" href="#funnel-marketing">Воронка маркетинга</a>':''}
    ${back?'<a class="btn" href="#team">К команде</a>':'<button class="btn" id="mk-method" type="button">Методика</button>'}</div></div>
    <div class="mk-info"><strong>Пробный расчёт.</strong> Результаты не влияют на премию, начисления и итоги команды.</div>
    <div class="mk-grid">${d.items.map(i=>`<article class="panel"><div class="panel-h"><div class="mk-cardhead"><div class="eyebrow">KPI ${i.n} · Вес ${percent(i.weight*100)}</div><h2>${esc(i.title)}</h2></div></div>
    <div class="panel-b">${content(i)}<p class="muted small">${esc(i.target_text)}</p>${method(i)}</div></article>`).join('')}</div>
    <section class="panel mk-detail"></section>`;
  drill(root,groups);
  return root;
}

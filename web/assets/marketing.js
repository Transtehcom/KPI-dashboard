// Dashboard module. Only the authenticated report endpoints return CRM data.
const esc = s => String(s ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = n => n==null ? '—' : Number(n).toLocaleString('ru-RU',{maximumFractionDigits:2});
const percent = n => n==null ? '—' : fmt(n)+'%';
const money = (value,currency) => {
  if(value==null||value===''||!Number.isFinite(Number(value))||!/^[A-Z]{3}$/.test(currency||''))return '—';
  const n=Number(value);
  return n.toLocaleString('ru-RU',{minimumFractionDigits:Number.isInteger(n)?0:2,maximumFractionDigits:2})+
    ' '+(currency==='RUB'?'₽':currency);
};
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
.mk .mk-detail :is(select,input){width:100%;min-width:0;min-height:36px;border-radius:6px;border:1px solid var(--line-strong);padding:7px 10px;background:var(--surface);font:500 13px var(--body,Montserrat,sans-serif);color:var(--fg)}
.mk .mk-filters .mk-reset{align-self:end}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager){appearance:none;text-align:left;cursor:pointer;font:inherit;color:var(--fg);border:1px solid transparent;transition:background .16s,box-shadow .16s,transform .16s}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager):is(:hover,:focus-visible,[aria-pressed=true]){box-shadow:0 0 0 2px var(--mk) inset;outline:0}
.mk :is(.mk-step,.mk-card,.mk-inline,.mk-chip,.mk-manager):active{transform:translateY(1px)}
.mk .mk-card{display:flex;align-items:center;gap:12px;justify-content:space-between;background:linear-gradient(105deg,var(--surface),var(--accent-soft));border-color:var(--line);border-radius:11px;padding:17px 20px;min-width:0}
.mk .mk-card .eyebrow{color:var(--accent);line-height:1.55}
.mk .mk-card>div{min-width:0}
.mk .mk-amount{display:block;color:var(--fg);font-size:clamp(16px,1.3vw,20px);font-weight:700;line-height:1.35;font-variant-numeric:tabular-nums;overflow-wrap:anywhere;margin-top:8px}
.mk .mk-price{white-space:nowrap;font-weight:600;font-variant-numeric:tabular-nums}
.mk .mk-value{flex-shrink:0;font:600 clamp(26px,2.4vw,36px)/1.2 Oswald,sans-serif;color:var(--accent);font-variant-numeric:tabular-nums}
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
.mk .mk-assigned{border-top:1px solid var(--line);margin-top:16px;padding-top:12px}
.mk .mk-assigned .mk-chips{justify-content:space-between;margin-bottom:6px}
.mk .mk-assigned .mk-people{grid-template-columns:repeat(auto-fill,minmax(min(205px,100%),1fr))}
@media(min-width:1450px){.mk.mk-trial .mk-grid{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media(max-width:850px){.mk .mk-grid,.mk .mk-pairs{grid-template-columns:minmax(0,1fr)}.mk .mk-step{gap:8px;grid-template-columns:1fr 50px 66px}.mk .mk-step .mk-track{grid-row:2;grid-column:1/-1}.mk .mk-value{font-size:25px}}
@media(max-width:359px){.mk .mk-card{padding:14px 12px;gap:6px}.mk .mk-amount{font-size:15px}.mk .mk-value{font-size:22px}}
@media(prefers-reduced-motion:no-preference){.mk .mk-track i{animation:mk-in .52s cubic-bezier(.15,.76,.38,1) both}@keyframes mk-in{from{transform:scaleX(0)}}}
.mk .mk-deal-stack,.mk .mk-attention{display:grid;min-width:0;gap:14px}
.mk .mk-summary{margin:0 0 16px}.mk .mk-summary .eyebrow{margin-bottom:8px}
.mk .fn-row[role=listitem]:focus-visible{outline:2px solid var(--teal);outline-offset:-2px}
.mk .filters{row-gap:8px}.mk .mk-detail .mk-scroll{max-height:420px}
@media print{.mk .no-print,.mk .mk-pager,.mk .mk-detail input{display:none!important}.mk .fn2{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>`;

function drill(root,groups,filters,scrollTo){
  const block=root.querySelector('.mk-detail');
  function open(key,scroll=true){
    const group=groups[key]; if(!group)return;
    const {title,head,rows}=group;
    filters.selected=key;
    root.querySelectorAll('[data-group]').forEach(x=>{
      x.setAttribute('aria-pressed',String(x.dataset.group===key));
      if(x.matches('.fn-row'))x.classList.toggle('sel',x.dataset.group===key);
    });
    block.innerHTML=`<div class="panel-h"><h2>${esc(title)} · ${rows.length}</h2><input type="search" placeholder="Поиск по списку" aria-label="Поиск по списку"></div>
      <div class="panel-b">${group.summary||''}<div class="mk-scroll"></div><div class="mk-pager"></div></div>`;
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
    if(scroll)scrollTo(block);
  }
  root.addEventListener('keydown',e=>{
    if((e.key==='Enter'||e.key===' ')&&e.target.matches('.fn-row[data-group]')){e.preventDefault();open(e.target.dataset.group)}
  });
  open(groups[filters.selected]?filters.selected:'total',false);
  root.addEventListener('click',e=>{const b=e.target.closest('[data-group]');if(b&&root.contains(b))open(b.dataset.group)});
}

export function funnel(container,data,filters,change,ui){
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
  const price=d=>'<span class="mk-price">'+money(d.amount,d.currency)+'</span>';
  const result=d=>{
    const reason=d.reached_closing?'Закрывающие документы'+(d.closing_at?' · '+esc(date(d.closing_at)):''):
      d.won?'Выиграна в Б24':'Успех не зафиксирован';
    const stage=d.stage&&d.stage!=='Закрывающие документы'?'<br><span class="muted small">Сейчас · '+esc(d.stage)+'</span>':'';
    return reason+stage;
  };
  for(const key of ['createdLead','wonLead']){
    const include=d=>key==='createdLead'||d.won;
    const leads=rows.filter(r=>r.deals.some(include));
    const group=base(title[key],leads);
    group.head.splice(1,0,'Сделки и суммы');
    group.rows.forEach((cells,i)=>cells.splice(1,0,leads[i].deals.filter(include)
      .map(d=>link(d.url,'№ '+d.id)+' · '+price(d)).join('<br>')));
    groups[key]=group;
  }
  for(const key of ['created','won','check']){
    const byId=new Map();
    for(const lead of rows)for(const d of key==='check'?lead.check:lead.deals){
      if(key==='won'&&!d.won)continue;
      if(!byId.has(d.id))byId.set(d.id,{d,leads:[]});
      byId.get(d.id).leads.push(lead);
    }
    groups[key]={title:title[key],head:['Сделка','Дата создания','Сумма','Связь','Лид','Компания','Результат'],
      rows:[...byId.values()].map(({d,leads})=>[link(d.url,'№ '+d.id),date(d.created),price(d),
        key==='check'?'До сделки у компании было несколько маркетинговых лидов. В конверсию не входит.':
          d.via_company?'Через компанию. Единственный маркетинговый лид до сделки.':'Прямая связь по ID лида',
        leads.map(r=>record(r)+'<br><span class="muted small">Создан '+esc(date(r.created))+'</span>').join('<br>'),
        link(leads[0].company_url,'№ '+leads[0].company),result(d)])};
  }
  function conversion(key,label,pct,count){
    const kind=key==='createdLead'?'created':'won';
    const amounts=Object.entries(data[kind+'_amounts']||{}).map(([currency,value])=>money(value,currency));
    const total=amounts.join(' · ')||(steps[kind]?'—':'0 ₽');
    const missing=data[kind+'_missing_amount']||0;
    return `<button type="button" class="mk-card" data-group="${key}"><div><div class="eyebrow">${label}</div>
      <div class="mk-caption">Лидов с тегами · ${fmt(count)} из ${fmt(steps.total)}</div>
      <span class="mk-amount">${total}</span><div class="mk-caption">Сделок · ${fmt(steps[kind])}${missing?' · без суммы или валюты · '+fmt(missing):''}</div>
      </div><b class="mk-value">${percent(pct)}</b></button>`;
  }
  const stepsByKind=[['total','taken','meeting','request'],['created','won']];
  const opts=filters.period||{mode:'all'};
  const byGroup=k=>k==='total'?rows:k==='created'?rows.filter(r=>r.deals.length):
    k==='won'?rows.filter(r=>r.deals.some(x=>x.won)):rows.filter(r=>r[k]);
  function breakdown(list,field) {
    const entries=new Map();
    for(const row of list){
      const name=row[field]||'Без ответственного';
      entries.set(name,(entries.get(name)||0)+1);
    }
    return ui.hbars([...entries].map(([name,count])=>({name,count})).sort((a,b)=>b.count-a.count),'count',r=>esc(r.name),false);
  }
  for(const key of ['total','taken','meeting','request','no_touch','createdLead','wonLead']){
    const list=byGroup(key==='createdLead'?'created':key==='wonLead'?'won':key);
    if(list.length)groups[key].summary=`<div class="split mk-summary">
      <div><div class="eyebrow">По статусам</div>${breakdown(list,'status')}</div>
      <div><div class="eyebrow">По ответственным</div>${breakdown(list,'manager')}</div></div>`;
  }
  function optionsMenu(id,label,opts,chosen=[]){
    const labels=chosen.map(s=>opts.find(x=>x.id===s)?.name||s);
    const summary=labels.length>1?'Выбрано · '+labels.length:labels[0]||'Все';
    return `<div class="msel-wrap"><span>${label}</span>
    <details class="msel" id="${id}"><summary title="${esc(labels.join(', '))}">${esc(summary)}</summary>
      <div class="msel-pop">${opts.map(x=>`<label><input type="checkbox" value="${esc(x.id)}" ${chosen.includes(x.id)?'checked':''}>
      ${esc(x.name)} <span class="muted">(${fmt(x.count)})</span></label>`).join('')}
      <button type="button" class="linkish" data-clear>Сбросить выбор</button>
      <button type="button" class="btn" data-apply>Применить</button></div></details></div>`;
  }
  const filterBar=`<div class="filters no-print">
    ${ui.periodHtml(opts,'mkf',true,data.history_complete===false?'Загруженный период':'Всё время')}
    ${optionsMenu('fDirections','Направления',data.filters.tags.map(id=>({id,name:id,count:data.filters.tag_counts?.[id]})),filters.tags)}
    <label for="mk-dept">Отдел<select id="mk-dept">${option('','Все',filters.department)}
      ${(data.filters.departments||[]).map(d=>option(d.id||'_none',d.name+' ('+d.count+')',filters.department)).join('')}</select></label>
    ${optionsMenu('fResp','Ответственные',data.filters.managers,filters.managers)}
    <nav class="tabs" aria-label="Вид"><a href="#funnel-marketing" data-mk-view="funnel">Воронка</a><a href="#funnel-marketing" data-mk-view="bars">Диаграмма</a></nav>
    <button class="btn" id="mk-print" type="button">Печать</button><button class="btn" id="mk-reset" type="button">Сбросить</button>
  </div>`;
  function paintFunnels(){
    const bars=filters.view==='bars';
    root.querySelectorAll('[data-mk-view]').forEach(x=>x.classList.toggle('on',x.dataset.mkView===(bars?'bars':'funnel')));
    const draw=(keys,kind,name,gen)=>{
      const total=steps[keys[0]];
      const sections=keys.map(group=>({group,title:title[group],count:steps[group],
        note:group==='created'?data.created_leads+' лидов со сделкой':group==='won'?data.won_leads+' лидов с успешной сделкой':'',
        share_of_total:total?steps[group]/total:null}));
      return ui.drawFunnel({kind,title:name,gen},{sections,total},bars,keys.indexOf(filters.selected||'total'));
    };
    $('#mk-graphs').innerHTML=draw(stepsByKind[0],'leads','Лиды маркетинга','лидов')+
      '<div class="mk-deal-stack">'+draw(stepsByKind[1],'deals','Сделки','сделок')+
      '<section class="panel"><div class="panel-h"><h2>Проверка лидов</h2></div><div class="panel-b mk-attention">'+
      '<button type="button" class="mk-inline" data-group="no_touch"><span>Закрыты без касаний<small>Выигранные и проигранные лиды без попыток связи</small></span><b>'+fmt(data.no_touch)+'</b></button>'+
      '<button type="button" class="mk-inline" data-group="check"><span>Проверить связь<small>У компании было несколько маркетинговых лидов до создания сделки</small></span><b>'+fmt(data.unmatched)+'</b></button>'+
      '</div></section></div>';
  }
  function people(exact){
    const list=exact?data.exact_managers:data.managers;
    return list.map(m=>{
      const key=(exact?'exact':'distributed')+m.id,cl=exact?'exact_seconds':'seconds',since=exact?'Назначение':'Вход в «Распределённые»';
      const pick=rows.filter(r=>r.first?.owner===m.id&&r[cl]!=null);
      groups[key]={title:m.name+(exact?' · от назначения':' · от входа в «Распределённые»'),head:['Лид',since,'Первое касание','Время до касания','Сейчас отвечает'],
        rows:pick.map(r=>[record(r),exact?assigned(r):date(r.distributed),first(r),duration(r[cl]),esc(r.manager)])};
      return `<button type="button" data-group="${key}" class="mk-manager"><strong>${esc(m.name)}</strong>
        <b>${duration(m.seconds)}</b><span class="muted small">Лидов с касанием · ${m.count}</span></button>`;
    }).join('');
  }
  const distributed=people(false), exact=people(true);
  const timeBlock=`<section class="panel"><div class="panel-h"><h2>Среднее время до первого касания</h2>
      <span class="muted small">Лидов в расчёте · ${fmt(data.managers.reduce((n,m)=>n+m.count,0))}</span></div>
      <div class="panel-b"><p>От первого входа в «Распределённые» до первой попытки связи, включая недозвон. Лид учитывается у менеджера, который сделал эту попытку. Время календарное.</p>
      ${distributed?'<div class="mk-people">'+distributed+'</div>':'<div class="mk-info">Нет лидов с известным временем входа в «Распределённые» и последующим касанием.</div>'}
      ${data.assignments?`<div class="mk-assigned">
        <div class="mk-chips"><strong>От назначения ответственному</strong>${chip('assigned','Назначений из истории',data.assignments)}</div>
        ${exact?'<p>Отдельное среднее по лидам, где время назначения известно и первую попытку связи сделал назначенный менеджер.</p><div class="mk-people">'+exact+'</div>':
          '<p>По этим назначениям пока нет подтверждённого первого касания назначенного менеджера.</p>'}
      </div>`:''}</div></section>`;
  const $=s=>root.querySelector(s);
  root.innerHTML=style+`<div class="head"><div><div class="eyebrow">Битрикс24 · CRM · Маркетинг</div><h1>Воронка маркетинговых лидов</h1>
    <div class="sub">По дате создания лидов с тегами · ${date(data.start)} – ${date(data.end)} · Обновлено ${date(data.stamp)}</div></div>${filterBar}</div>
    ${data.history_complete===false ? '<p class="mk-info">История загружена не полностью. '+
      (data.history_updated?'Ранние лиды показаны по состоянию на '+date(data.history_updated)+'.':'Показаны только доступные месяцы.')+'</p>' : ''}
    ${!data.selected.length?'<p class="mk-info">За этот период данных нет. Выберите другой период.</p>':''}
    <div class="mk-grid">${conversion('createdLead','Конверсия в созданные сделки',data.created_pct,data.created_leads)}
      ${conversion('wonLead','Конверсия в успешные сделки',data.won_pct,data.won_leads)}</div>
    <div class="fn-layout"><div id="mk-graphs" class="fn2"></div></div>
    ${data.unknown_touch?'<p class="mk-info">Не удалось проверить касания у закрытых лидов · '+data.unknown_touch+'. В «Без касаний» они не вошли.</p>':''}
    <section class="panel mk-detail" id="fStageDetail"></section>
    ${timeBlock}
    <details class="panel more"><summary>Как считаются этапы и конверсия</summary><div class="more-b">
    <p>Учитываем лиды с тегами, которые создал маркетолог. Пропускаем лиды, за которые отвечает сам автор или сотрудник из списка исключений. На остальных лидах касания исключённых сотрудников учитываем без имени и времени. Для привязки достаточно компании. В «Взяты в работу» входят лиды, которые вышли из «Распределённых» и по которым была хотя бы одна попытка связи, включая недозвон. Для переговоров и ТКП нужен реальный переход на соответствующий этап. Повторный переход не увеличивает число лидов.</p>
    <p>Приоритет у прямой связи с лидом в сделке. Если её нет, смотрим все маркетинговые лиды компании, созданные до сделки, независимо от стадии. Один подходящий лид получает зачёт. Если их несколько, сделка остаётся в «Проверить связь» и не влияет на конверсию.</p>
    <p>Связь определяем по всей истории до применения фильтров. В списке видны только доступные вам лиды, подходящие под фильтры.</p>
    <p>Успех засчитываем, если сделка выиграна в Б24 или хотя бы раз дошла до этапа «Закрывающие документы». При смене этапа зачёт сохраняется.</p>
    <p>Процент показывает долю лидов с подходящими сделками. Сумма складывается из сумм этих сделок в Б24. Каждый лид для процента и каждую сделку для суммы учитываем один раз. Разные валюты показываем отдельно.</p></div></details>`;
  paintFunnels();
  const apply=next=>change({...next,selected:'total'});
  let period=opts;
  ui.bindPeriod('mkf',()=>period,p=>{period=p},()=>apply({...filters,period}));
  $('#mk-dept').onchange=e=>apply({...filters,department:e.target.value,managers:[],tags:[]});
  $('#mk-reset').onclick=()=>apply({period:{mode:'all'},view:filters.view});
  $('#mk-print').onclick=()=>window.print();
  root.querySelectorAll('[data-mk-view]').forEach(el=>el.onclick=e=>{
    e.preventDefault();filters.view=el.dataset.mkView;paintFunnels();
  });
  for (const [id,field] of [['#fDirections','tags'],['#fResp','managers']]){
    const menu=$(id);
    const boxes=[...menu.querySelectorAll('input[type=checkbox]')];
    let dirty=false;
    const commit=()=>{
      menu.open=false;
      if(dirty&&menu.isConnected){
        dirty=false;apply({...filters,[field]:boxes.filter(b=>b.checked).map(b=>b.value)});
      }
    };
    menu.onchange=()=>{dirty=true};
    menu.ontoggle=()=>{if(!menu.open)commit()};
    menu.querySelector('[data-clear]').onclick=()=>{boxes.forEach(b=>b.checked=false);dirty=true;commit()};
    menu.querySelector('[data-apply]').onclick=commit;
  }
  drill(root,groups,filters,ui.showReportSection);
}

// Only historical trial cards need client-side indicators. Live scores always come from Engine.
export function trial(d) { return marketingCard(d, false); }
export function liveCard(d) { return marketingCard(d, true); }

function marketingCard(d, live) {
  const snapshot = live ? d.marketing_evidence : d.marketing_trial;
  const fields={manual:'отклонено руководителем',name:'наименование',company_type:'тип компании',source:'источник',website:'сайт',contacts:'контакты',industry:'отрасль',region:'регион',inn:'ИНН',format:'формат названия',duplicate:'возможный дубль'};
  const reasons={non_target:'Лид закрыт как «Не целевой»',conflict:'К лиду привязаны разные компании',no_link:'К лиду не привязана компания',unavailable:'Компания недоступна',
    unknown_date:'Неизвестна дата создания компании',after:'Компания создана позже лида',old:'Компания создана более чем за пять суток до лида',field_issues:'Замечания к карточке компании',
    review:live?'Засчитан автоматически':'Прошёл проверку',outside:'Комментарий автора оставлен в другом месяце',no_note:'В лиде нет комментария автора',
    repeat:'Эта компания уже учтена по другому лиду',project_repeat:'По компании уже есть проект. Нужна проверка руководителя'};
  const states={declined:'Не согласована',ok:'В срок',late:'С опозданием',open:'Не закрыта',future:'Срок впереди'};
  const crmNote=v=>v.audit.total==null?'Не удалось определить тип «Клиент» в Битрикс24. Проверка карточек временно недоступна.':
    'Проверены только клиенты на '+date(v.audit_date)+'. У филиалов пропускаем проверку формата названия. Замечания показаны для справки.';
  const namesOf=values=>(values||[]).map(k=>fields[k]||k).join(', ');
  const items=d.items.map(item=>{
    const v=snapshot.items[item.code],score=d.marketing_scores?.[item.code]??null;
    if (live && !v) return item;
    const components=[],extra=[];
    let notes=[],details=null,marketingNote;
    const component=(name,fact,target,unit='',more={})=>components.push({name,source:'Битрикс24',fact,target,unit,pct:score,...more});
    const group=(label,rows,render)=>extra.push({label,value:rows.length,members:rows.map(render)});
    const taskEntry=r=>({label:'№ '+r.id+' · '+(r.title||'Задача')+' · '+states[r.status]+' · срок '+date(r.deadline),url:r.url});
    const taskDetails=rows=>({columns:['Задача','Срок','Закрыта','Результат','ТЗ и файлы'],
      rows:rows.map(r=>['№ '+r.id+' · '+(r.title||'Задача'),date(r.deadline),date(r.delivered),states[r.status],
        r.brief_file?'ТЗ в названии файла':r.brief?'Упоминание ТЗ':r.has_files?'Есть файлы':'—']),
      links:rows.map(r=>[r.url])});
    if(v)switch(item.code){
      case 'marketing_companies':case 'marketing_investments':{
        const projects=item.code==='marketing_investments';
        component(projects?'Проекты по формальным условиям':'Компании по формальным условиям',v.candidates,v.goal);
        const decisions = new Map((item.review_rows || []).map(r => [String(r.ref), r]));
        const decision = row => decisions.get(String(row.id));
        const checks=r=>r.reasons?.length?r.reasons:[r.strict];
        const explanation=r=>{
          const entry=decision(r);
          if(entry?.excluded) return 'Исключён руководителем из расчёта';
          if(entry?.duplicate) return 'Эта компания уже учтена по другому лиду';
          if(entry?.value===0) return 'Не засчитан руководителем';
          if(entry?.value===1) return 'Засчитан руководителем';
          return checks(r).map(code=>{
            if(code!=='field_issues')return reasons[code]||'Требуется проверка';
            const missing=(r.missing||[]).filter(k=>k!=='duplicate');
            return [missing.length?'Заполните в компании '+namesOf(missing):'',
              r.missing?.includes('duplicate')?'Есть компания с таким же ИНН и названием':''].filter(Boolean).join('. ')||reasons[code];
          }).join('. ');
        };
        const info=r=>({label:['Лид № '+r.id,explanation(r),date(r.created),r.stage].filter(Boolean).join(' · '),url:r.url});
        const signals=r=>[r.own?'Комментарий есть':'',
          r.signal?(projects?'Упомянут проект':'Указан возможный интерес'):'',
          r.risk_note?'Упомянута проверка рисков':'', r.company_note?'Есть запись в компании':''];
        group(projects?'С тегом «Инвестиции»':'С тегами, кроме «Инвестиций»',v.rows,info);
        group('После исключения нецелевых',v.rows.filter(r=>r.reason!=='non_target'),info);
        if (live) {
          group('Засчитано в KPI', v.rows.filter(r => decision(r)?.counted), info);
          const rejected=v.rows.filter(r => !decision(r)?.counted);
          group('Не засчитано в KPI', rejected, info);
          marketingNote=rejected.length ? 'Нажмите «Не засчитано в KPI», чтобы увидеть причины по каждому лиду.'
            : 'Для привязки достаточно компании. Контакт и сайт необязательны.';
        }
        for(const [code,label] of Object.entries(reasons)){
          if(live && code==='review')continue;
          const members=v.rows.filter(r=>checks(r).includes(code) && (!live || !decision(r)?.counted));
          if(members.length)group(label,members,info);
        }
        details={columns:['Лид','Результат и причины','Компания','Создан','Этап','Дата компании','Комментарий'],
          rows:v.rows.map(r=>['№ '+r.id,explanation(r),r.company?'№ '+r.company:'—',date(r.created),r.stage,date(r.co_created),
            signals(r).filter(Boolean).join(' · ')||'—']),
          links:v.rows.map(r=>[r.url,null,r.company_url])};
        if (live && v.rows.length && v.rows.every(r => decision(r))) {
          details.columns.push('В расчёте', 'Решение');
          details.lead_approval = {column:details.columns.length - 1, rows:v.rows.map(decision)};
          details.rows.forEach((row,index) => {
            const entry = decision(v.rows[index]);
            const status = entry.excluded ? 'Исключён' : entry.duplicate ? 'Уже учтено' : entry.counted ? 'Да' : 'Нет';
            row.push(status, '');
          });
        }
        notes=[projects?'Лиды с тегом «Инвестиции». Содержание комментария и повторные проекты требуют проверки.':
          'Лиды с тегами, кроме «Инвестиций». Компания создана не более чем за пять суток до лида и учитывается один раз за месяц. Интерес и проверку рисков в Checko подтверждают отдельно.',
          'Для привязки достаточно компании. Контакт и сайт необязательны. Нужен комментарий автора в месяце создания лида. Проигрыш «Не целевой» исключён.'];
        break;
      }
      case 'marketing_inbound':{
        component('Просрочено вне отдела продаж',score==null?null:v.overdue.length,0,'',{op:'<='});
        group('Не обработаны более двух рабочих дней',v.overdue,r=>({label:'Лид № '+r.id+' · '+r.department+' · '+r.days+' раб. дн.',url:r.url}));
        extra.push({label:'В пределах срока',value:v.recent},{label:'Отдел продаж',value:v.sales},{label:'Не определён отдел или срок',value:v.unknown});
        if(v.excluded)extra.push({label:'Исключено по ответственному',value:v.excluded});
        if(v.processed){
          const p=v.processed;
          const show=r=>({label:'Лид № '+r.id+' · '+date(r.at)+' · '+r.department,url:r.url});
          group('Обработано за месяц вне ОП',[...p.converted,...p.rejected].sort((a,b)=>b.at.localeCompare(a.at)),show);
          group('Сконвертировано',p.converted,show);
          group('Забраковано',p.rejected,show);
          if(p.unknown)extra.push({label:'Вне подсчёта · отдел неизвестен',value:p.unknown});
        }
        details={columns:['Лид','Создан','Отдел','Рабочих дней'],rows:v.overdue.map(r=>['№ '+r.id,date(r.created),r.department,r.days]),links:v.overdue.map(r=>[r.url])};
        notes=['Очередь «Не обработан» на '+date(v.asof)+'. День создания не входит в срок. Ноль просроченных лидов вне отдела продаж означает 100% выполнения, даже если очередь пуста.'];
        break;
      }
      case 'marketing_crm':{
        const a=v.audit;
        if(a.total!=null){
          const complete=a.total-v.issues.length;
          component('Клиенты без замечаний',complete,a.total,'',{informative:true,pct:a.total?complete/a.total:null});
          const info=r=>({label:'Компания № '+r.id+' · '+namesOf(r.missing),url:r.url});
          extra.push({label:'Проверено клиентов',value:a.total});
          group('С замечаниями',v.issues,info);
          for(const k of ['name','inn','region','source','format','duplicate']){
            const label=fields[k][0].toLocaleUpperCase('ru')+fields[k].slice(1);
            group(label,v.issues.filter(r=>r.missing.includes(k)),info);
          }
        }
        group('Инструкции',v.instructions.rows,taskEntry);
        group('CRM-процессы',v.crm.rows,taskEntry);
        notes=[crmNote(v),'Для общей оценки требуются план и приёмка задач с тегами «Маркетинг: инструкции» и «Маркетинг: CRM-процессы».'];
        break;
      }
      case 'marketing_materials':case 'marketing_discipline':{
        const materials=item.code==='marketing_materials';
        if(materials)component('Выполнено и принято по плану',null,.90,'%');
        else component('Задачи, закрытые в срок',v.due?v.ontime/v.due:null,.95,'%');
        group(materials?'Маркетинговые материалы':'Задачи со сроком в месяце',v.rows,taskEntry);
        for(const [code,name] of Object.entries(states)){
          const rows=v.rows.filter(r=>r.status===code);
          if(rows.length)group(name,rows,taskEntry);
        }
        details=taskDetails(v.rows);
        notes=materials?[v.total?'Упоминание ТЗ найдено в '+v.brief+' из '+v.total+' задач. Для оценки нужны план и приёмка.':
          'Нет задач с тегом «Маркетинговые материалы». Без плана и приёмки процент не определяется.']:
          ['В срок закрыто '+v.ontime+' из '+v.due+' задач. Выполнение норматива равно доле закрытых в срок задач, делённой на 95%. Будущие сроки исключены.'];
      }
    }
    if (live) {
      if (item.code==='marketing_inbound') {
        marketingNote='Очередь на '+date(v.asof)+'. ';
        if(item.pct===1)marketingNote+='Просроченных лидов нет. KPI выполнен на 100%.';
        else if(item.pct===0)marketingNote+='Есть просроченные лиды. Норма — ноль.';
        else marketingNote+='Недостаточно данных для проверки просрочки.';
        marketingNote+=' День создания в срок не входит.';
        if(v.processed)marketingNote+=' Обработанные лиды считаются по последнему переводу в конечную стадию самим маркетологом. На премию этот счётчик не влияет.';
        if(v.processed===null)marketingNote+=' Данные об авторе перехода на конечную стадию недоступны.';
      }
      if (item.code==='marketing_crm') marketingNote=crmNote(v)+' Согласование карточек и задач меняет справочные показатели. Для выплаты используется оценка руководителя.';
      if (item.code==='marketing_materials') marketingNote='Выплату определяет оценка руководителя. При приёмке 90% плана и выше начисляется вся сумма. Согласование отдельных задач показано справочно.';
      if (item.code==='marketing_discipline') marketingNote='В срок закрыто '+v.ontime+' из '+v.due+' задач. Будущие сроки исключены.';
      return {...item, extra, details, marketingNote};
    }
    const status=score==null?'nodata':score>=1?'met':d.in_progress?'progress_fail':score>=.8?'close':'fail';
    return {...item,pct:score,components,extra,details,status,
      description:notes.join(' ')||'Нет подтверждённых данных за этот месяц.', trialNote:notes[0]||''};
  });
  return live ? {...d, items} : {...d,items,trialMode:true};
}

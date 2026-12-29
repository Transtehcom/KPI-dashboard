// Compiled with the local hh.ru table reader, importer and reference catalog by app.personnel.
export function mount(container, api, initial, current, loseAccess, offline = false, monthChart = null) {
  const bundle = /* HH_RESOURCES */;
  const {catalog: catalogRows, sources, example} = bundle;
  const root = document.createElement('div');
  root.className = 'personnel';
  const style = document.createElement('style');
  style.textContent = bundle.css;
  container.replaceChildren(style, root);
  const $ = sel => root.querySelector(sel);
  const esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;')
    .replaceAll('>','&gt;').replaceAll('"','&quot;').replaceAll("'",'&#39;');
  const nf = n => n == null ? '—' : n.toLocaleString('ru-RU', {maximumFractionDigits:2});
  const ratio = (a,b) => a != null && b ? a / b * 100 : null;
  const pct = (a,b) => ratio(a,b) == null ? '—' : ratio(a,b).toLocaleString('ru-RU',
    {minimumFractionDigits:2,maximumFractionDigits:2})+'%';
  const diff = (a,b) => a == null || b == null ? '—' : (a>b?'+':'')+nf(a-b);
  const money = n => n==null ? '—' : nf(n)+' ₽';
  const button = (attr,label,primary=false) => '<button type="button" class="btn'+(primary?' primary':'')+'" '+attr+'>'+label+'</button>';
  const panel = (label,hint,body) => '<section class="panel"><div class="panel-h"><h2>'+label+'</h2><span class="muted small">'+hint+'</span></div><div class="panel-b">'+body+'</div></section>';
  const table = (labels,rows,opts='') => '<div class="hh-scroll"><table class="matrix '+opts+'"><thead><tr>'+
    labels.map(t=>'<th>'+esc(t)+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(row=>'<tr>'+row.map((v,i)=>'<td class="'+(i?'num':'who')+'">'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';

  /* HH_READER */

  const dimensions = fields.slice(3).map(([k,l])=>[k,l]);
  const names = Object.fromEntries(dimensions);
  const reasons = ['refused','rejected','lost','unknown'];
  const stages = ['responses','invites','interviews','offers','hires'];
  const summaryLabels = {active:'Активные вакансии',archive:'В архиве',drafts:'Черновики',unique:'Уникальные соискатели',
    opened:'Просмотрено откликов, %',answered:'Получили ответ, %',delay:'Среднее время ответа, дни',
    politeness:'Индекс вежливости, %',unread:'Не просмотрены',calls:'Звонки через hh.ru',
    connections:'Соединения',expenses:'Затраты на публикации, ₽'};
  const tabNames={cards:'Подбор',detail:'Отклики',loss:'Отказы',data:'Сравнение',catalog:'Показатели',guide:'Источники'};
  if (!offline) tabNames.load='Загрузка данных';
  let hhInfo=offline?null:initial.hh,hhPreview=null,hhMessage='';
  if (hhInfo) tabNames.connection='Подключение hh.ru';
  const hand = ['name','city','id',...dimensions.map(([key])=>key)];
  const label = row=>[row.name,row.city,row.id?'№ '+row.id:''].filter(Boolean).join(' · ');
  const keyOf = row=>row.id?'id:'+row.id.toLowerCase():'name:'+norm(row.name)+'|'+norm(row.city);
  const has = (o,k) => Object.prototype.hasOwnProperty.call(o,k);
  let snapshot=initial, cur=initial.current, prev=initial.previous, sample=false;
  let tab='cards',pick=-1,to='cur',sheets=[],currentSheet=0,header=0,mapping={},pendingPreview=null;
  let topic='',kind='',query='', saving=false, versionRequest=0, page=0, changed=false;
  let periodLabel='', summaryInput={};
  const pageSize=24;
  let printing=false;
  const visibleRows=()=>printing?cur.rows:cur.rows.slice(page*pageSize,page*pageSize+pageSize);
  let choiceVersion = 0;
  if (hhInfo && (!cur || hhInfo.notice || hhInfo.demo))tab='connection';

  function demoPeriod(index) {
    const keys=['views','responses','invites','interviews','offers','hires',...reasons];
    const rows=example[index?'now':'prev'].map((values,i)=>{
      const row={name:example.roles[i],id:'sample-'+i};
      keys.forEach((key,j)=>row[key]=values[j]);
      row.progress=row.responses-row.hires-reasons.reduce((sum,key)=>sum+row[key],0);
      return row;
    });
    const data=index?[94,78,1.3,84,9,38,27,48000]:[91,81,1.1,82,6,25,20,40500];
    const summary={unique:example.uniq[index]};
    ['opened','answered','delay','politeness','unread','calls','connections','expenses'].forEach((k,i)=>summary[k]=data[i]);
    return {title:index?'01.11–30.11.2026':'02.10–31.10.2026',source:'demo',id:index?-2:-3,rows,summary};
  }

  function indexOf(period) {
    const map=new Map();
    for(const row of period?.rows||[]) {
      const key=keyOf(row);
      map.set(key,map.has(key)?null:row);
    }
    return map;
  }
  let nowIndex,oldIndex;
  function match(row) {
    const k=keyOf(row);
    return nowIndex.get(k) && oldIndex.get(k);
  }
  function aggregate(rows) {
    const total={name:"Сводка по загруженным вакансиям"};
    for (const [k] of dimensions) {
      // Only sum counters for which all vacancy rows are populated. Null is not zero.
      if(k!=='suitable' && rows.every(r=>r[k]!=null)) total[k]=rows.reduce((s,r)=>s+r[k],0);
    }
    return total;
  }
  function stat(label, value, note) {
    return '<div class="panel stat"><div class="eyebrow">'+esc(label)+'</div><div class="v">'+esc(value)+'</div><div class="h">'+esc(note)+'</div></div>';
  }
  function bars(row,keys,base=row.responses) {
    return '<div class="hh-bars">'+keys.map(k=>{
      const value=row[k],share=ratio(value,base);
      const w=share==null?0:Math.min(100,share);
      return '<div class="hh-line"><span>'+esc(names[k])+'</span><span class="hh-track"><i style="width:'+w.toFixed(2)+'%"></i></span><b>'+
        nf(value)+'</b><small>'+pct(value,base)+'</small></div>';
    }).join('')+'</div>';
  }
  function metric(title, value, delta) {
    return '<div><div class="eyebrow">'+esc(title)+'</div><strong>'+esc(value)+'</strong>'+
      (delta && delta!=='—'?'<small class="hh-delta">'+esc(delta)+'</small>':'')+'</div>';
  }
  function metricTable(row,prior,keys) {
    const before=prior?['Было','Изменение']:[];
    return table(['Показатель','Значение','Доля от откликов',...before],keys.map(k=>[
      names[k],nf(row[k]),pct(row[k],row.responses),...(prior?[nf(prior[k]),diff(row[k],prior[k])]:[])]));
  }
  function companyRows() {
    return table(['Вакансия','Просмотры','Отклики','Конверсия','Приглашения','Интервью','Офферы','Выходы'],
      visibleRows().map(r=>[label(r),nf(r.views),nf(r.responses),
        pct(r.responses,r.views),...[r.invites,r.interviews,r.offers,r.hires].map(nf)]));
  }
  function vacancy(r,j,prior) {
    const overview=tab==='cards', refusals=tab==='loss', one=pick!==-1;
    const incoming=overview?['views','responses','rate','calls']:['responses','unread'];
    const outgoing=['invites','progress'];
    const keys=refusals?reasons:[...incoming,...outgoing];
    const tiles=group=>group.map(k=>k==='rate'?metric('Конверсия',pct(r.responses,r.views),
      prior && ratio(r.responses,r.views)!=null && ratio(prior.responses,prior.views)!=null
        ?diff(ratio(r.responses,r.views),ratio(prior.responses,prior.views))+' п. п.':''):
      metric(names[k],nf(r[k]),diff(r[k],prior?.[k]))).join('');
    const flow=(direction,title,group)=>'<div class="hh-flow hh-flow-'+direction+'">'+
      '<h3>'+title+'</h3><div class="hh-nums'+(group.length===2?' hh-pair':'')+'">'+tiles(group)+'</div></div>';
    const values=refusals?'<div class="hh-nums">'+tiles(keys)+'</div>':
      flow('in','Входящий поток',incoming)+flow('out','Исходящий поток',outgoing);
    // Invitations and resumes in progress are independent of inbound responses.
    const series=overview?['interviews','offers','hires']:refusals?reasons:[...reasons,'hires'];
    const barKeys=series.filter(k=>r[k]!=null||prior?.[k]!=null);
    const heading=overview?'Этапы подбора':refusals?'Кто отказался':'Исходы откликов';
    let chart=barKeys.length?'<div class="hh-band">'+heading+' · '+nf(r.responses)+' откл.</div>'+bars(r,barKeys):'';
    if(!barKeys.length&&!overview){
      chart='<div class="hh-tip">'+(refusals?'Нет разбивки по инициатору отказа.':'В отчёте нет исходов откликов.')+'</div>';
    }
    if(refusals&&r.responses&&r.refused!=null){
      chart+='<div class="hh-tip">Доля отказов кандидатов от всех откликов — '+pct(r.refused,r.responses)+
        (prior?.responses&&prior.refused!=null?' · раньше '+pct(prior.refused,prior.responses):'')+'.</div>';
    }
    const extra=dimensions.filter(([k])=>!keys.includes(k)&&!barKeys.includes(k)&&r[k]!=null &&
      (overview||k==='discard'||k==='responses'));
    const action=j<0||cur.rows.length===1?'':button('data-i="'+j+'"',one?'Все вакансии':'Подробнее');
    const unmatched=prev&&!prior?'<p class="hh-warning">Нет однозначной пары за прошлый период. Проверьте ID или название и регион.</p>':'';
    const note=prior?'<div class="hh-tip">Изменения к периоду «'+esc(prev.title)+'»'+(j<0?'':r.id?' по ID вакансии':' по названию и региону')+'.</div>':'';
    return '<section class="panel vacancy"><div class="panel-h"><h2>'+esc(r.name)+'</h2>'+
      (cur.closed_ids?.includes(r.id)?'<span class="chip s-nodata">Закрыта</span>':'')+action+'</div><div class="panel-b">'+
      '<div class="muted small">'+esc([r.city,r.id&&r.id.toString().startsWith("sample-")?"":r.id?'№ '+r.id:'',cur.title].filter(Boolean).join(' / '))+'</div>'+
      values+chart+
      extra.map(([k,l])=>'<div class="hh-extra">'+esc(l)+'<b>'+nf(r[k])+'</b>'+(prior?'<small>'+diff(r[k],prior[k])+'</small>':'')+'</div>').join('')+
      (one&&barKeys.length?metricTable(r,prior,barKeys):'')+note+unmatched+'</div></section>';
  }
  function comparison(row,old) {
    if (!old) return panel(esc(label(row)),'Нет пары','Не удалось однозначно сопоставить вакансию. Проверьте ID, название и регион.');
    const values=dimensions.filter(([k])=>row[k]!=null||old[k]!=null).map(([k,l])=>[
      l,nf(old[k]),nf(row[k]),diff(row[k],old[k]),row[k]!=null&&old[k]?pct(row[k]-old[k],old[k]):'—']);
    const a=ratio(row.responses,row.views), b=ratio(old.responses,old.views);
    values.push(['Конверсия в отклик',pct(old.responses,old.views),pct(row.responses,row.views),
      a==null||b==null?'—':diff(a,b)+' п. п.','—']);
    if (pick===-2) for(const [k,l] of Object.entries(summaryLabels)) {
      const v=cur.summary[k],p=prev.summary[k];
      if(v!=null||p!=null)values.push([l,nf(p),nf(v),diff(v,p),v!=null&&p?pct(v-p,p):'—']);
    }
    return panel(esc(label(row)),pick===-2?'Итоги отчётов':row.id?'Связь по ID':'Связь по названию и региону',
      table(['Показатель',prev.title,cur.title,'Разница','Прирост'],values));
  }
  function companySummary() {
    const s=cur.summary;
    const list=[['active','Активные вакансии'],['archive','В архиве'],['drafts','Черновики'],['politeness','Индекс вежливости']];
    if (!list.some(([k])=>s[k]!=null)) return '';
    return panel('Сводка по компании',esc(cur.title),'<div class="hh-nums">'+list.map(([k,n])=>
      metric(n,nf(s[k])+(s[k]!=null&&k==='politeness'?'%':''))).join('')+'</div>');
  }
  function hrSummary() {
    const s=cur.summary,company=aggregate(cur.rows);
    const calls=s.calls??company.calls;
    const partial=s.active>cur.rows.length;
    const cost=den=>s.expenses!=null&&den?money(s.expenses/den):'—';
    const part=k=>s[k]==null?'—':nf(s[k])+'%';
    return '<div class="stats">'+stat('Просмотрено',part("opened"),'От всех поступивших откликов')+
      stat('Получили ответ',part('answered'),'По данным работодателя')+
      stat('Время ответа',s.delay!=null?nf(s.delay)+' дн.':'—','Среднее до сообщения')+
      stat('Индекс вежливости',part('politeness'),'По данным hh.ru')+'</div>'+
      panel("Обработка откликов и звонков",esc(cur.title),table(['Показатель','Значение','Уточнение'],[
        ['Поступило откликов',nf(company.responses),'По вакансиям отчёта'],
        ['Уникальные соискатели',nf(s.unique),'Только по сводке компании'],
        ['Не просмотрено',nf(s.unread??company.unread),'Остаток на дату среза'],
        ['Звонки',nf(calls),'Входящие и исходящие через сервис'],
        ['Соединения',nf(s.connections),s.connections!=null&&calls?pct(s.connections,calls)+' от звонков':'Нет данных для расчёта доли']]))+
      panel("Расходы на публикации",partial?"Для стоимости отклика и выхода нужны все вакансии":"По компании",table(['Показатель','Стоимость','Основание'],[
        ['Публикации',money(s.expenses),'Сумма за период'],['На один отклик',partial?'—':cost(company.responses),nf(company.responses)+' откл.'],
        ['На одного соискателя',cost(s.unique),nf(s.unique)+' чел.'],['На один выход',partial?'—':cost(company.hires),nf(company.hires)+' чел.']]))+
      panel("Границы отчёта","Без начислений","Показатели hh.ru и выходы на работу показываются отдельно от KPI. Фактический выход подтверждает HR. Если в отчёте нет показателя, отображается прочерк.");
  }

  function options(values,selected,empty) {
    return '<option value="">'+esc(empty)+'</option>'+[...new Set(values)].map(v=>'<option '+(selected===v?'selected':'')+'>'+esc(v)+'</option>').join('');
  }
  function catalog() {
    return panel('Справочник показателей',catalogRows.length+' показателя',
      '<div class="hh-tools"><input id="query" type="search" aria-label="Найти показатель" placeholder="Найти показатель" value="'+esc(query)+'">'+
      '<select aria-label="Тема" id="topic">'+options(catalogRows.map(x=>x[0]),topic,'Все темы')+'</select>'+
      '<select aria-label="Способ получения" id="kind">'+options(catalogRows.map(x=>x[2]),kind,'Все способы')+'</select>'+
      button('id="reset"','Сбросить')+'</div><div id="results"></div>');
  }
  function results() {
    const rows=catalogRows.filter(r=>(!kind||r[2]===kind)&&(!topic||r[0]===topic)&&r.join(' ').toLowerCase().includes(query.trim().toLowerCase()));
    $('#results').innerHTML='<p class="muted small">Найдено '+rows.length+' из '+catalogRows.length+'. Код открывает источник.</p>'+
      (rows.length?'<div class="hh-scroll"><table class="matrix hh-reference"><thead><tr>'+
        ['Тема','Показатель','Получение','Как считать','Что проверить','Код'].map(x=>'<th>'+x+'</th>').join('')+
        '</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.slice(0,5).map(x=>'<td>'+esc(x)+'</td>').join('')+
        '<td>'+button('data-ref="'+esc(r[5])+'"',esc(r[5]))+'</td></tr>').join('')+'</tbody></table></div>':'По запросу нет показателей.');
  }
  function guide() {
    const lines=sources.map(([id,n,p,st,l])=>{
      const url=l && (l.startsWith("https://")?l:"https://api.hh.ru/openapi/redoc#tag/"+l);
      return '<tr data-source="'+esc(id)+'"><td>'+esc(id)+'</td><td>'+(url?'<a target="_blank" rel="noopener noreferrer" href="'+esc(url)+'">'+esc(n)+'</a>':esc(n))+
        '</td><td>'+esc(p)+'</td><td>'+esc(st)+'</td></tr>';
    });
    return panel("Источники и доступ","Справка от 17.12.2026",
      '<p>Здесь собраны источники для проверки показателей. Возможность загрузки зависит от подключения и прав менеджера. Сведения о кандидатах и переписка не нужны.</p>'+
      '<div class="hh-scroll"><table class="matrix hh-reference"><thead><tr><th>Код</th><th>Источник</th><th>Метод или раздел</th><th>Ограничения</th></tr></thead><tbody>'+
      lines.join('')+'</tbody></table></div>');
  }
  function manualRow(row={}) {
    return '<tr>'+hand.map((k,i)=>'<td><input aria-label="'+esc(fields.find(f=>f[0]===k)[1])+'" '+
      (i>2?'type="number" min="0" step="1"':'type="text" maxlength="'+[200,75,36][i]+'"')+
      ' autocomplete="off" value="'+esc(row[k])+'"></td>').join('')+'</tr>';
  }
  function targetNote() {
    return to==='prev' && cur?'Сравниваем с «'+cur.title+'».':'Сохранённые периоды останутся в истории.';
  }
  function uploadForm() {
    const have=!!snapshot.current;
    return panel("1. Выберите период и данные","Файл остаётся в браузере",
      '<p>Загрузите сводку по вакансиям из hh.ru. Одна строка соответствует одной вакансии за выбранный период. Не загружайте резюме, имена и контакты кандидатов.</p>'+
      '<div class="hh-tools"><select id="target" aria-label="Назначение"><option value="cur">Основной отчёт</option><option value="prev" '+
      (to==='prev'?'selected ':'')+(have?'':'disabled')+'>Предыдущий период</option></select>'+
      '<input id="label" autocomplete="off" aria-label="Период данных" maxlength="70" placeholder="Например, декабрь 2026" value="'+esc(periodLabel)+'">'+
      '<label class="btn hh-file">Выбрать файл<input type="file" id="file" accept=".xlsx,.csv,.tsv,.txt"></label></div>'+
      '<div class="hh-tip">XLSX, CSV или TSV до 15 МБ. Для XLS скопируйте таблицу с заголовками в поле ниже. '+
      '<span id="targetNote">'+esc(targetNote())+'</span></div>'+
      '<details class="hh-input"><summary>Вставить таблицу или заполнить вручную</summary>'+
      '<textarea id="paste" autocomplete="off" aria-label="Таблица из буфера" placeholder="Название вакансии&#9;Просмотры&#9;Отклики"></textarea>'+
      button('id="pasteRead"','Разобрать вставку')+
      '<p>Заполните нужные столбцы. Если данных нет, оставьте ячейку пустой.</p>'+
      (cur && cur.rows.length<=100?button('id="useCurrent"','Заполнить из отчёта «'+esc(cur.title)+'»'):'')+
      '<div class="hh-scroll"><table class="matrix hh-hand"><thead><tr>'+hand.map(k=>'<th>'+esc(fields.find(f=>f[0]===k)[1])+'</th>').join('')+
      '</tr></thead><tbody id="manualRows">'+Array.from({length:4},()=>manualRow()).join('')+'</tbody></table></div><div class="hh-tools">'+
      button('id="addRow"','Ещё строка')+button('id="useRows"','Проверить строки')+'</div></details>'+
      '<details class="hh-input"><summary>Сводка компании и расходы · по желанию</summary><p>Укажите показатели компании за тот же период. Если сведений нет, оставьте поле пустым.</p>'+
      '<div class="fieldsMap">'+Object.entries(summaryLabels).map(([k,l])=>'<label>'+esc(l)+'<input data-summary="'+k+'" inputmode="decimal" value="'+esc(summaryInput[k])+'"></label>').join('')+
      '</div></details><div role="alert" id="notice"></div>')+
      '<div id="mapView"></div>'+
      panel("Как сохраняется статистика","Доступ по правам",
        'После подтверждения пользователи раздела увидят новый отчёт. На сервер передаются только период, название, ID, регион вакансии и агрегированные показатели. Листы Excel, строки кандидатов, резюме и файлы не сохраняются.');
  }
  function method() {
    const message = {
      cards:'Конверсия — доля откликов от просмотров. Приглашения из поиска по базе и входящие отклики могут относиться к разным группам. Один человек может откликнуться на несколько вакансий.',
      detail:'Отклики и резюме в работе могут пересекаться. Не складывайте их. Сравнивайте итоги на одинаковый день после поступления отклика.',
      loss:'Отказ кандидата, отказ компании и отсутствие связи учитываются отдельно. Общую цифру отказов не складываем с причинами. Если инициатор не указан, его нельзя определить по общему счётчику.',
      data:'Для сравнения нужны периоды равной длины с одинаковыми фильтрами. Сравнение накопительных счётчиков не равно потоку за месяц. Вакансии связываются по ID, при отсутствии ID — по уникальному сочетанию названия и региона.'
    }[tab];
    return message?panel('Как читать показатели','Методика',message+' Прочерк означает отсутствие данных или базы для расчёта.'):'';
  }
  function makePager(count) {
    if (printing||count<=pageSize) return '';
    return '<div class="hh-tools hh-pager">'+button('data-step="-1" '+(page===0?'disabled':''),'← Назад')+
      '<span>'+(page*pageSize+1)+'–'+Math.min(count,(page+1)*pageSize)+' из '+count+'</span>'+
      button('data-step="1" '+((page+1)*pageSize>=count?'disabled':''),'Далее →')+'</div>';
  }
  function hasQualitySource() {
    return cur && (cur.has_hh || cur.quality30 || ['hh','hh-demo'].includes(cur.source));
  }
  function period30(quality) {
    if(!quality)return panel('Работа HR за 30 дней','hh.ru','Нет доступа к этой сводке. Отсутствующие показатели не приняты за нулевые.');
    const part=k=>quality[k]==null?'—':nf(quality[k])+'%';
    const day={one:'день',few:'дня',many:'дней',other:'дня'};
    const delay=quality.delay==null?'нет данных':nf(quality.delay)+' '+day[new Intl.PluralRules('ru').select(quality.delay)];
    return panel('Работа HR за 30 дней','Все доступные вакансии работодателя',
      '<div class="hh-nums">'+metric('Отклики',nf(quality.received))+
      metric('Прочитано',part('opened'))+metric('Ответили',part('answered'))+
      metric('Индекс вежливости',part('politeness'))+'</div>'+
      '<p>Среднее время ответа — '+delay+
      '. Показатели работодателя рассчитаны за последние 30 дней. Счётчики активных вакансий показаны за всё время публикации.</p>');
  }

  function hhSettings() {
    function field(key, label, type, length) {
      return '<div class="hh-key"><label for="hh-'+key+'">'+label+'</label>'+
        '<div><input id="hh-'+key+'" type="'+type+'" maxlength="'+length+'" autocomplete="off" '+
        'spellcheck="false" autocapitalize="off" required>'+
        button('data-hh-paste="'+key+'" aria-label="Вставить в поле '+label+'"','Вставить')+'</div></div>';
    }
    return panel('Подключение hh.ru','Настройка администратора',
      '<div class="hh-sync-state"><b class="hh-sync-logo" aria-hidden="true">hh</b><div>'+
      '<h3>Статистика вакансий</h3><p>Введите данные одобренного приложения из '+
      '<a href="https://dev.hh.ru/admin" target="_blank" rel="noopener noreferrer">dev.hh.ru</a>. '+
      'Пароль и код входа работодателя здесь не нужны.</p></div></div>'+
      '<div class="hh-keys">'+field('contact','Почта разработчика','email',254)+
      field('client','Client ID','text',1024)+field('secret','Client Secret','password',1024)+'</div>'+
      '<label class="hh-remember"><input id="hh-remember" type="checkbox">Запомнить настройки на сервере дашборда</label>'+
      '<div class="hh-tools">'+button('data-hh="configure"','Продолжить',true)+
      '<span class="muted small">Без галочки ключи действуют до перезапуска сервера.</span></div>'+
      '<div id="hh-api-note" class="hh-tip" role="status">'+esc(hhMessage||hhInfo.notice||'')+'</div>');
  }

  async function hhPaste(key) {
    const input=$('#hh-'+key), note=$('#hh-api-note');
    if(!input||!note)return;
    input.focus();
    input.select();
    try {
      const value=(await navigator.clipboard.readText()).trim();
      if(!input.isConnected||!current())return;
      if(!value||value.length>input.maxLength||/[\r\n\t]/.test(value)) {
        note.textContent='Скопируйте одно значение и повторите вставку.';
        return;
      }
      input.value=value;
      note.textContent=key==='secret'?'Client Secret вставлен. Символы скрыты.':'Значение вставлено.';
    } catch {
      note.textContent='Вставьте значение вручную сочетанием Ctrl+V или через меню правой кнопки мыши.';
    }
  }

  function hhHourly() {
    const auto=hhInfo.hourly;
    if(!auto)return '';
    const busy=auto.running||auto.state==='pending';
    const when=value=>value?new Date(value*1000).toLocaleString('ru-RU',{
      timeZone:'Asia/Yekaterinburg',day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'
    }):'—';
    const messages={
      updated:'Сохранён новый отчёт. Предыдущие доступны в «Подборе».',
      unchanged:'Проверка завершена. Показатели не изменились.',
      empty:'Нет активных вакансий. Предыдущий отчёт сохранён.',
      partial:'Часть данных недоступна. Повторим запрос автоматически.',
      denied:'Проверьте права менеджера в hh.ru. Последний отчёт доступен.',
      retry:'Не удалось получить полный отчёт. Повторим запрос автоматически.',
      storage:'Не удалось сохранить состояние. Обратитесь к администратору сервера.',
      reauth:'Подтвердите доступ работодателя заново, чтобы возобновить загрузку.'
    };
    const warn=['retry','partial','denied','storage','reauth','empty'].includes(auto.state);
    const label=busy?'Проверяем данные…':warn?'Требует внимания':auto.enabled?'Включена':'Выключена';
    const hint=!auto.available?'Сначала сохраните настройки приложения в профиле сервера.':
      busy?'Обновляем статистику вакансий. Можно закрыть эту страницу.':
      messages[auto.state]||'Подтвердите доступ один раз. Сервер сохранит разрешение и каждый час будет проверять вакансии, даже если вы закроете браузер.';
    const tag='<span class="hh-auto-badge '+(busy?'hh-reading':warn?'warn':auto.enabled?'on':'')+'" role="status">'+label+'</span>';
    return panel('Автозагрузка каждый час',tag,
      '<div class="hh-sync-state"><b class="hh-sync-logo" aria-hidden="true">hh</b><div><h3>Статистика вакансий</h3>'+
      '<p>'+hint+'</p></div></div>'+
      (auto.enabled||auto.last_success?'<div class="hh-auto-times"><span>Успешная проверка <b>'+when(auto.last_success)+'</b></span>'+
        '<span>Следующая проверка <b>'+(busy?'после загрузки':when(auto.next))+'</b></span><span class="muted small">Екатеринбург</span></div>':'')+
      '<div class="hh-tools">'+(auto.enabled?
        button('data-hh="hourly-now"'+(busy?' disabled':''),'Обновить сейчас',true)+
        button('data-hh="hourly-disable"','Отключить автозагрузку'):
        auto.available?button('data-hh="hourly-enable"',auto.state==='reauth'?'Возобновить автозагрузку':'Включить автозагрузку',true):'')+
      (auto.enabled?button('data-section="cards"','К отчёту'):'')+'</div>');
  }

  function hhPanel() {
    if(hhInfo.configured===false)return hhSettings();
    const prompt=hhInfo.demo?'Проверить на примере':'Войти как работодатель';
    const intro=hhInfo.demo?
      'Здесь можно проверить загрузку на учебных данных. Для подключения работодателя администратор запускает Start-HH-Firefox.cmd на офисном ПК.':
      hhInfo.connected?'Загрузите показатели и проверьте их перед сохранением. Подключение действует до конца сеанса.':
      'Подтвердите доступ к статистике в кабинете работодателя «Транстехком» на hh.ru.';
    const automatic=hhInfo.hourly?.enabled;
    const info=hhHourly()+panel(hhInfo.hourly?(automatic?'Настройки приложения':'Разовая загрузка'):'Подключение к hh.ru',hhInfo.demo?'Учебные данные':hhInfo.trial?'Тестовая копия':'Только статистика',
      (automatic?'<p>Расписание действует для всей компании. Выход из дашборда его не остановит.</p>':
      '<div class="hh-sync-state"><b class="hh-sync-logo" aria-hidden="true">hh</b><div><h3>'+
      (hhInfo.connected?(hhInfo.demo?'Учебный источник готов':'Работодатель подтверждён'):'Статистика вакансий')+
      '</h3><p>'+intro+'</p></div></div>'+
      '<div class="hh-tools">'+(hhInfo.connected?
        button('data-hh="preview"',hhPreview?'Обновить показатели':'Загрузить показатели',true)+
        button('data-hh="disconnect"','Отключить сеанс'):button('data-hh="begin"',prompt,true))+
      '</div>')+
      (hhInfo.configured?'<div class="hh-tools">'+button('data-hh="forget"','Удалить настройки')+'</div>':'')+
      '<div id="hh-api-note" class="hh-tip" role="status">'+esc(hhMessage||hhInfo.notice||'')+'</div>');
    if(!hhPreview)return info+panel('Что попадёт в отчёт','Только чтение',
      '<p>Название, город, ID вакансии и доступные счётчики просмотров, откликов, приглашений и звонков. Отдельно показывается статистика работодателя за 30 дней.</p>'+
      '<p>Проверить цифры можно до сохранения. Общий снимок увидят только сотрудники с доступом к «Персоналу». Резюме и переписка не запрашиваются.</p>');
    const s=hhPreview.summary,rows=hhPreview.rows;
    const total=k=>rows.length&&rows.every(r=>r[k]!=null)?nf(rows.reduce((a,r)=>a+r[k],0)):'—';
    const view=panel('Проверка отчёта',esc(hhPreview.stamp.slice(0,10).split('-').reverse().join('.')+' '+hhPreview.stamp.slice(11,19))+' · Екатеринбург',
      '<div class="hh-nums">'+metric('Активные',nf(s.active))+metric('В архиве',nf(s.archive))+
      metric('Просмотры',total('views'))+metric('Отклики',total('responses'))+'</div>'+
      '<p>Счётчики на дату чтения по доступным вакансиям. Прочерк означает, что показатель не получен.</p>'+
      (rows.length?table(['Вакансия','Просмотры','Отклики','Приглашения','В работе','Не прочитано','Звонки'],
      rows.map(r=>[label(r),...[r.views,r.responses,r.invites,r.progress,r.unread,r.calls].map(nf)])):
      '<p>Нет доступных активных вакансий. Предыдущий отчёт сохранён без изменений.</p>')+
      (hhPreview.notices||[]).map(n=>'<p class="hh-warning">'+esc(n)+'</p>').join(''));
    return info+view+period30(hhPreview.quality)+(rows.length?panel('Сохранить в «Персонал»',hhInfo.trial||hhInfo.demo?'Тестовая база':'Общий отчёт',
      '<p>Сохранится только проверенный снимок. Исходные ответы API, ключи и данные соискателей в него не попадут.</p>'+
      '<div class="hh-tools">'+button('data-hh="save"','Сохранить общий отчёт',true)+button('data-hh="cancel"','Отменить')+'</div>'):'');
  }

  async function handleHH(action) {
    if(!hhInfo||offline||saving)return;
    if(action==='cancel') {hhPreview=null;hhMessage='Предпросмотр закрыт.';show();return;}
    if(!['configure','forget','begin','preview','save','disconnect','hourly-enable','hourly-disable','hourly-now'].includes(action))return;
    if(action==='hourly-disable'&&!confirm('Отключить ежечасную загрузку для всей компании? Уже сохранённые отчёты останутся.'))return;
    if(action==='forget'&&!confirm('Удалить настройки приложения hh.ru, отключить автозагрузку и завершить подключения всех администраторов? Сохранённые отчёты останутся.'))return;
    const data=action==='save'?{key:hhPreview?.key}:{};
    if(action==='configure'){
      if(!window.isSecureContext){$('#hh-api-note').textContent='Откройте дашборд по защищённому адресу.';return;}
      for(const key of ['contact','client','secret']){
        const field=$('#hh-'+key);
        field.value=field.value.trim();
        if(!field.reportValidity())return;
        data[key]=field.value;
      }
      data.remember=$('#hh-remember').checked;
    }
    saving=true;
    const tag=$('#hh-api-note');
    if(tag){tag.classList.add('hh-reading');tag.textContent=action==='save'?'Сохраняем отчёт…':action==='preview'?'Получаем статистику…':'Обновляем подключение…';}
    root.querySelectorAll('button').forEach(el=>el.disabled=true);
    try {
      const result=await api('/api/personnel/hh/'+action,data);
      if(!current())return;
      if(action==='begin'||(action==='hourly-enable'&&result.url)){
        const target=new URL(result.url,location.origin);
        if(hhInfo.demo?target.origin!==location.origin||target.pathname!=='/api/hh/callback':
           target.origin!=='https://hh.ru'||target.pathname!=='/oauth/authorize')throw Error('Неверный адрес входа.');
        location.assign(target.href);
        return;
      }
      if(action.startsWith('hourly-')){
        hhInfo=result;hhPreview=null;
        hhMessage=action==='hourly-disable'?'Автозагрузка отключена. Сохранённые отчёты остались в истории.':'';
      }
      if(action==='configure'||action==='forget'){
        hhInfo=result;hhPreview=null;
        hhMessage=action==='configure'?'Настройки приняты. Войдите как работодатель.':'Настройки приложения удалены.';
      }
      if(action==='disconnect'){hhInfo=result;hhPreview=null;hhMessage='Сеанс отключён. Сохранённые отчёты остались в истории.';}
      if(action==='preview'){hhPreview=result;hhMessage='Показатели загружены. Проверьте их перед сохранением.';}
      if(action==='save'){
        hhPreview=null;
        await useSavedReport(result);
        if(!current())return;
        hhMessage='Отчёт сохранён.';
        go('cards');
        $('#hh-status').textContent=hhInfo.trial||hhInfo.demo?'Отчёт сохранён в тестовой копии.':'Отчёт сохранён в «Персонале».';
        return;
      }
      show();
    } catch (e) {
      if(!current()||e.message==='auth')return;
      hhMessage=e.message;
      hhPreview=null;
      if(action==='configure'&&tag?.isConnected){
        tag.textContent=e.message;
        tag.classList.remove('hh-reading');
        root.querySelectorAll('button').forEach(el=>el.disabled=false);
        return;
      }
      try{hhInfo=await api('/api/personnel/hh/status')}catch{}
      if(current())show();
    } finally { saving=false; }
  }

  function contents() {
    if(tab==='connection'&&hhInfo)return hhPanel();
    if (tab==='catalog') return catalog();
    if (tab==='guide') return guide();
    if (tab==='load') return uploadForm();
    if (!cur) return panel('Добавьте первый отчёт','Нет сохранённых данных',
      '<p>Выберите выгрузку из hh.ru, вставьте таблицу или заполните показатели вручную. Для знакомства с разделом можно открыть пример.</p>'+
      '<div class="hh-tools">'+button('data-open="cur"','Загрузить отчёт',true)+button('id="sample"','Открыть пример')+'</div>');

    if (tab==='data'&&!prev&&monthly())return panel("Сравнение месяцев","По одному отчёту за месяц",
      snapshot.months.length>1?'<p>Выберите месяц в поле «Сравнить с».</p>':'<p>Сравнение появится, когда будут данные за второй месяц.</p>');
    if (tab==='data'&&!prev) return panel("Второй период ещё не выбран","Нужны два отчёта",
      '<p>Выберите предыдущий период или загрузите вторую таблицу по тем же вакансиям.</p>'+
      (!offline?button('data-open="prev"','Загрузить предыдущий период',true):''))+method();
    const total=pick===-2,all=pick===-1;
    // For very large reports print a compact table per group instead of thousands of charts.
    if(printing&&all&&cur.rows.length>200) {
      const shown=tab==='loss'?['responses',...reasons,'discard']:tab==='detail'?['responses','unread','progress','hires',...reasons]:
        ['views',...stages,'calls'];
      const groups=tab==='data'?[['views','responses','progress','calls','suitable','unread'],stages.slice(1),[...reasons,'discard']]:[shown];
      const sheet=(title,rows)=>groups.map(keys=>panel(esc(title),'Все вакансии',table(
        ['Вакансия',...keys.map(k=>names[k])],rows.map(r=>[label(r),...keys.map(k=>nf(r[k]))])))).join('');
      return sheet(cur.title,cur.rows)+(tab==='data'?sheet(prev.title,prev.rows):'')+method();
    }
    const rows=all?visibleRows():[total?aggregate(cur.rows):cur.rows[pick]];
    const render=rows.map((r,j)=>{
      const old=total?(prev?aggregate(prev.rows):null):match(r);
      return tab==='data'?comparison(r,old):vacancy(r,all?(printing?j:page*pageSize+j):pick,old);
    }).join('');
    const body=tab==='data'?render:'<div class="hh-cards '+(rows.length===1?'single':'')+'">'+render+'</div>';
    const missing=dimensions.filter(([k])=>rows.every(r=>r[k]==null)).map(d=>d[1].toLowerCase());
    return body+(total&&tab!=='data'?panel("Вакансии в отчёте","Сумма только по заполненным показателям",companyRows()):'')+
      (all||total?makePager(cur.rows.length):'')+(tab==='cards'?companySummary():'')+
      (tab==='cards'&&!hasQualitySource()?'<details class="hh-input"><summary>Обработка откликов и расходы за период</summary>'+hrSummary()+'</details>':'')+
      (missing.length?'<div class="hh-tip">Нет данных в показанных строках · '+esc(missing.join(', '))+'</div>':'')+method();
  }
  // Hourly snapshots remain available in the archive. The main view navigates calendar months.
  let monthMetric='responses', yearShown='', lastScope=initial.scope||'all', lastMonth=initial.current?.month||'';
  const monthly=()=>!offline&&!sample&&Array.isArray(snapshot.months);
  const scopeNames={all:'Все вакансии месяца',active:'Активные в hh.ru',manual:'Ручные отчёты'};
  const chartNames={responses:'Отклики',views:'Просмотры',conversion:'Конверсия',calls:'Звонки',
                    count:'Вакансии',invites:'Приглашения',interviews:'Интервью',offers:'Офферы',hires:'Выходы'};
  const shortDate=iso=>iso?iso.slice(0,10).split('-').reverse().join('.')+' '+iso.slice(11,16):'';
  function calendarUrl(scope='all',month='',compare=''){
    const query=new URLSearchParams({calendar:'1',scope});
    if(month)query.set('month',month);
    if(compare)query.set('compare',compare);
    return '/api/personnel?'+query;
  }
  function monthPoint(){
    return snapshot.months.find(r=>r.month===cur?.month);
  }
  function metricValue(value,key=monthMetric){
    if(value==null)return '—';
    return nf(value)+(key==='conversion'?'%':'');
  }
  function calendarPanel(){
    if(!monthly()||!cur?.month||!monthChart)return '';
    const point=monthPoint();
    if(!point)return '';
    const years=[...new Set(snapshot.months.map(p=>p.month.slice(0,4)))].sort().reverse();
    if(!years.includes(yearShown))yearShown=cur.month.slice(0,4);
    const enabled=Object.keys(chartNames).filter(k=>['count','views','responses','conversion','calls'].includes(k)||
      snapshot.months.some(p=>p[k]!=null));
    if(!enabled.includes(monthMetric))monthMetric='responses';
    const opts=(pairs,chosen)=>pairs.map(([v,title])=>'<option value="'+esc(v)+'" '+(chosen===v?'selected':'')+'>'+esc(title)+'</option>').join('');
    const source=snapshot.scopes.includes('active')?'<label>Состав<select id="hh-scope">'+
      opts(snapshot.scopes.filter(k=>k!=='manual').map(k=>[k,scopeNames[k]]),snapshot.scope)+'</select></label>':'';
    const monthOpts=snapshot.reports.map(r=>[r.id,r.title]);
    const tip=cur.has_hh?'По каждой вакансии показаны последние известные значения за месяц. Счётчики hh.ru накопительные.':'По данным загруженного отчёта за месяц.';
    return '<section class="panel hero hh-calendar"><div class="hh-month-info">'+
      '<div class="hh-tools"><label>Месяц<select id="hh-month">'+opts(monthOpts,cur.month)+'</select></label>'+source+'</div>'+
      '<div class="eyebrow">'+esc(chartNames[monthMetric])+' · '+esc(cur.title)+'</div><div class="big">'+metricValue(point[monthMetric])+'</div>'+
      '<div class="hh-measures">'+['count','views','responses','conversion','calls'].filter(k=>k!==monthMetric).map(k=>
        '<button type="button" class="hh-measure" data-metric="'+k+'"><span>'+chartNames[k]+'</span><b>'+metricValue(point[k],k)+'</b></button>').join('')+'</div>'+
      '<p class="muted small">'+tip+'</p>'+
      (cur.excluded?'<p class="muted small">Закрыты раньше этого месяца и остались в истории загрузок · '+cur.excluded+'</p>':'')+'</div>'+
      '<div class="hh-month-chart"><div class="chart-heading"><div class="eyebrow">Динамика по месяцам</div>'+
      '<div class="hh-tools"><label>Показатель<select id="hh-metric">'+opts(enabled.map(k=>[k,chartNames[k]]),monthMetric)+'</select></label>'+
      '<label>Год<select id="hh-year">'+opts(years.map(k=>[k,k]),yearShown)+'</select></label></div></div>'+
      '<div class="payout-scroll metric-scroll" role="region" aria-label="Статистика подбора по месяцам" tabindex="0"><div id="hh-chart" class="chart"></div></div></div></section>';
  }
  function paintMonthChart(){
    const chart=$('#hh-chart');
    if(!chart||!monthly()||!monthChart)return;
    const series=snapshot.months.filter(p=>p.month.startsWith(yearShown+'-')).map(p=>({month:p.month,value:p[monthMetric]}));
    monthChart(chart,series,{selected:cur.month,label:chartNames[monthMetric],
      format:v=>metricValue(v),limit:monthMetric==='conversion'?100:null,
      select:month=>{
        if(month===cur.month)moveToVacancies();
        else changeMonth(calendarUrl(snapshot.scope,month),true);
      }});
  }
  function moveToVacancies(){
    const body=$('.hh-filters')||$('.hh-content');
    body?.scrollIntoView?.({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth',block:'start'});
  }
  async function changeMonth(url,scroll=false){
    if(offline||saving)return;
    const serial=++choiceVersion;
    root.setAttribute('aria-busy','true');
    try{
      const data=await api(url);
      if(!current()||serial!==choiceVersion)return;
      switchData(data);show();
      if(scroll)moveToVacancies();
    }catch(e){
      if(current()&&serial===choiceVersion&&e.message!=='auth'){show();errorMessage(e);}
    }finally{
      if(current()&&serial===choiceVersion)root.removeAttribute('aria-busy');
    }
  }
  function switchMeasure(value){
    if(!Object.hasOwn(chartNames,value))return;
    monthMetric=value;
    show();
    $('#hh-metric')?.focus({preventScroll:true});
  }

  function periods() {
    if (sample) return [demoPeriod(1),demoPeriod(0)];
    return offline?[initial.current,initial.previous].filter(Boolean):snapshot.reports;
  }
  function selector(key,period,other) {
    const options=periods().map(r=>'<option value="'+r.id+'" '+(r.id===(period?.month||period?.id)?'selected ':'')+(r.id===(other?.month||other?.id)?'disabled':'')+'>'+
      esc(r.title)+(r.created?' · № '+r.id:'')+'</option>').join('');
    return '<label>'+(key==='cur'?'Период':'Сравнить с')+'<select data-period="'+key+'">'+
      (key==='prev'?'<option value="">Без сравнения</option>':'')+options+'</select></label>';
  }
  function tabs() {
    const navButton=key=>button('data-section="'+key+'" aria-pressed="'+(tab===key)+'"',tabNames[key]);
    const settings=['catalog','guide','load','connection'].filter(key=>has(tabNames,key));
    return ['cards','detail','loss','data'].map(navButton).join('')+
      '<details class="hh-settings" id="hh-settings">'+
        '<summary class="btn'+(settings.includes(tab)?' is-current':'')+'">Настройки</summary>'+
        '<div class="hh-settings-list" role="group" aria-label="Настройки персонала">'+
          settings.map(navButton).join('')+
        '</div></details>';
  }

  let releaseSettings=()=>{};
  function bindSettings() {
    const menu=$('#hh-settings');
    if(!menu)return;
    const toggle=menu.querySelector('summary');
    const outside=event=>{if(!menu.contains(event.target))menu.open=false;};
    const release=()=>document.removeEventListener('pointerdown',outside,true);
    const leave=event=>{
      if(event.relatedTarget&&!menu.contains(event.relatedTarget))menu.open=false;
    };
    releaseSettings=()=>{release();menu.ontoggle=null;menu.removeEventListener('focusout',leave);menu.onkeydown=null;};
    menu.ontoggle=()=>{
      if(menu.open&&menu.isConnected)document.addEventListener('pointerdown',outside,true);
      else release();
    };
    menu.addEventListener('focusout',leave);
    menu.onkeydown=event=>{
      if(event.key==='Escape'&&menu.open) {
        event.preventDefault();
        menu.open=false;
        toggle.focus();
      } else if(event.key==='ArrowDown'||event.key==='ArrowUp') {
        event.preventDefault();
        const options=[...menu.querySelectorAll('button')];
        const from=options.indexOf(event.target), step=event.key==='ArrowDown'?1:-1;
        menu.open=true;
        const to=from<0?(step===1?0:options.length-1):(from+step+options.length)%options.length;
        options[to]?.focus();
      }
    };
    if(menu.open)menu.ontoggle();
  }

  function show() {
    releaseSettings();
    nowIndex=indexOf(cur); oldIndex=indexOf(prev);
    const reportTab=!['catalog','guide','load','connection'].includes(tab);
    const controls=reportTab&&cur?
      '<div class="hh-tools hh-filters">'+(monthly()?'':selector('cur',cur,prev))+
      (!monthly()||(tab==='data'&&snapshot.months.length>1)?selector('prev',prev,cur):'')+
      (prev&&(!monthly()||tab==='data')?button('id="swap" title="Поменять периоды местами" aria-label="Поменять периоды местами"','⇄'):'')+
      '<label>Вакансия<select id="vac"><option value="-1">Все вакансии</option><option value="-2" '+(pick===-2?'selected':'')+'>Сводка компании</option>'+
      cur.rows.map((r,i)=>'<option value="'+i+'" '+(pick===i?'selected':'')+'>'+esc(label(r))+'</option>').join('')+'</select></label></div>':'';
    const quality=tab==='cards'&&hasQualitySource()?period30(cur.quality30):'';
    const schedule=hhInfo?.hourly;
    const tools= tab==='connection'?'':(!offline&&!sample&&reportTab&&snapshot.revision?
      button('id="hh-history"',monthly()?'История загрузок':'По месяцам'):'')+(schedule?.available&&reportTab&&!sample?
      button('data-section="connection"',schedule.enabled?'hh · Каждый час':schedule.state==='reauth'?'hh · Возобновить загрузку':'hh · Настроить автозагрузку'):'')+
      (tab!=='load'&&(cur||!reportTab)?button('id="print"','Печать / PDF'):'')+
      (!offline&&reportTab&&cur&&!sample?button('id="save"','Сохранить копию'):'')+
      (!offline&&cur?button('id="sample"',sample?'К общим отчётам':'Пример'):'')+
      (!offline&&tab!=='load'&&(cur||!reportTab)?button('data-open="cur"','Загрузить отчёт',true):'');
    const note=sample?'Демонстрационные данные · не входят в отчёты компании':offline?'Сохранённая копия · '+esc(cur.title):
      monthly()&&cur?esc(cur.title)+' · '+esc(scopeNames[snapshot.scope])+' · Всего '+nf(cur.rows.length)+
      (cur.closed_ids?.length?' · Из них закрыто '+nf(cur.closed_ids.length):'')+' · Данные на '+esc(shortDate(cur.asof)):
      cur?esc(cur.title)+' · Вакансий в отчёте — '+cur.rows.length+(cur.summary?.active>cur.rows.length?' из '+cur.summary.active+' активных':''):'Общие отчёты по вакансиям hh.ru';
    const markup='<div class="head"><div><div class="eyebrow">hh.ru · Аналитика подбора</div><h1>Персонал</h1><div class="sub">'+note+
      '</div></div><div class="hh-tools hh-actions">'+tools+'</div></div>'+
      '<div id="hh-status" role="status"></div><nav class="hh-tabs" aria-label="Аналитика подбора">'+
      tabs()+
      '</nav>'+(reportTab?calendarPanel():'')+controls+quality+(cur&&reportTab&&['hh','hh-demo'].includes(cur.source)?'<div class="hh-warning">'+(cur.source==='hh-demo'?'Учебные данные. ':'')+'Снимок активных вакансий на дату выгрузки. Сравнение снимков показывает изменение накопительных счётчиков.</div>':'')+(sample?'<div class="hh-warning">Пример на вымышленных вакансиях. Исход отклика показан на 14-й день. Данные не сохраняются.</div>':'')+
      '<div class="hh-content" data-current-tab="'+tab+'">'+contents()+'</div>';
    if(!offline && globalThis.DashboardUI?.patch && root.querySelector('.hh-content')?.dataset.currentTab===tab && tab!=='load'){
      DashboardUI.patch(root,markup);
    }else root.innerHTML=markup;
    bindSettings();
    paintMonthChart();
    root.removeAttribute('aria-busy');
    if(tab==='catalog')results();
    if(changed) newer();
  }
  function go(next) {
    batch++;
    tab=next;
    page=0;
    show();
    window.scrollTo(0,0);
  }
  function resetEntry() {
    batch++;sheets=[];pendingPreview=null;periodLabel='';summaryInput={};mapping={};
  }
  async function useSavedReport(data) {
    // Keep an explicit previous period or an arbitrary Excel date range available in History.
    if(monthly()&&data.current?.id===data.revision){
      try{
        const months=await api(calendarUrl());
        if(months.current?.id===data.revision)data=months;
      }catch(e){if(e.message==='auth')throw e;}
    }
    switchData(data);
  }
  function switchData(data) {
    snapshot=data;cur=data.current;prev=data.previous;pick=-1;sample=false;
    if(!offline&&data.hh)hhInfo=data.hh;
    if(data.months){lastScope=data.scope;lastMonth=data.current?.month||'';yearShown=lastMonth.slice(0,4);}
    changed=false;resetEntry();
  }
  function newer() {
    if($('#hh-status'))$('#hh-status').innerHTML='<div class="hh-warning">Появилась новая версия отчётов. '+
      button('id="refreshHH"','Обновить список')+'</div>';
  }
  function errorMessage(e) {
    if(!current())return;
    if(e.message.includes('Нет доступа'))return loseAccess();
    const box=$('#msg')||$('#notice')||$('#hh-status');
    if(box)box.textContent=e.message;
  }
  async function saveReport() {
    if (!pendingPreview||saving||offline) return;
    const title=$('#label').value.trim();
    if(!title) { notifyHH('Укажите период или дату снимка.');$('#label').focus();return; }
    const summary={};
    for (const [k,v] of Object.entries(summaryInput)) {
      if(!v.trim()) continue;
      const val=v.replace(/\s+/g,'').replace(',','.');
      if(!/^\d+(\.\d+)?$/.test(val))return notifyHH('Проверьте поле «'+summaryLabels[k]+'».');
      summary[k]=Number(val);
    }
    const different=report=>report?.id>0&&report.title.toLowerCase()!==title.toLowerCase();
    const base=different(cur)?cur.id:to==='cur'&&different(prev)?prev.id:null;
    if(to==='prev'&&!base)return notifyHH('Для сравнения выберите другой период.');
    const payload={title,rows:pendingPreview,summary,revision:snapshot.revision,slot:to==='prev'?'previous':'current',base_id:base};
    saving=true;
    const submit=$('#use');
    submit.disabled=true;submit.textContent='Сохраняем…';
    try {
      const updated=await api('/api/personnel',payload);
      if(!current())return;
      await useSavedReport(updated);
      if(!current())return;
      go(payload.slot==='previous'?'data':'cards');
      $('#hh-status').textContent='Отчёт сохранён и доступен сотрудникам с правом просмотра.';
    }catch(e) {
      if(e.message.includes("другим сотрудником")) {changed=true;newer();}
      errorMessage(e);
    }finally{saving=false;submit.disabled=false;submit.textContent='Сохранить общий отчёт';}
  }

  function fileCopy() {
    if(!cur||sample||offline)return;
    if(!confirm('Скачать копию выбранных периодов? Её можно открыть без авторизации. Храните файл внутри компании.'))return;
    const source=mount.toString().replace(/<\/script/gi,'<\\/script');
    const data=JSON.stringify({current:cur,previous:prev,reports:[]}).replaceAll('<','\\u003c').replaceAll('>','\\u003e').replaceAll('&','\\u0026');
    const common=document.querySelector('style').textContent.replace(/@font-face\s*{[^}]*}/g,'').replace(/url\([^)]*\)/g,'none');
    const html='<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'+
      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'+
      '<title>ТрансТехКом · Персонал</title><style>'+common+' body{font-family:Arial,sans-serif;--head:Arial,sans-serif;--mono:monospace}</style></head>'+
      '<body><main class="main" id="main"></main><script>('+source+')(document.querySelector("main"),null,'+data+',()=>true,()=>{},true);<\/script></body></html>';
    const address=URL.createObjectURL(new Blob([html],{type:'text/html;charset=utf-8'}));
    const a=document.createElement('a');a.download='TTK-vacancies.html';a.href=address;a.click();
    setTimeout(()=>URL.revokeObjectURL(address),2000);
  }
  /* HH_IMPORT */
  root.addEventListener('input',event=>{
    const el=event.target;
    if(el.id==='query'){query=el.value;results();}
    if(el.id==='label')periodLabel=el.value;
    if(el.dataset.summary)summaryInput[el.dataset.summary]=el.value;
    if ((el.id==='paste'||el.closest('#manualRows'))&&pendingPreview) {
      pendingPreview=null;$('#mapView').replaceChildren();notifyHH('Данные изменились. Проверьте строки ещё раз.');
    }
  });
  root.addEventListener('change',async event=>{
    const el=event.target;
    if(el.id==='hh-month')return changeMonth(calendarUrl(snapshot.scope,el.value));
    if(el.id==='hh-scope'){
      const selected=snapshot.scope_months?.[el.value]?.includes(cur.month)?cur.month:'';
      return changeMonth(calendarUrl(el.value,selected));
    }
    if(el.id==='hh-year'){yearShown=el.value;paintMonthChart();return;}
    if(el.id==='hh-metric')return switchMeasure(el.value);
    if(el.id==='topic'){topic=el.value;results();}
    if(el.id==='kind'){kind=el.value;results();}
    if(el.id==='vac'){pick=Number(el.value);page=0;show();}
    if(el.dataset.period) {
      if(monthly())return changeMonth(calendarUrl(snapshot.scope,cur.month,el.value||'none'));
      const serial=++choiceVersion;
      try{
        const id=Number(el.value);
        const selected=!id?null:(sample||offline?periods().find(r=>r.id===id):await api('/api/personnel?report='+id));
        if(serial!==choiceVersion||!current())return;
        if(el.dataset.period==='cur'){cur=selected;pick=-1;}else prev=selected;
        page=0;show();
      }catch(e){if(serial===choiceVersion&&current()){show();errorMessage(e);}}
    }
    if(el.id==='target'){
      to=el.value;
      $('#targetNote').textContent=targetNote();
    }
    if(el.id==='file')loadFile(el.files[0]);
    if(el.id==='sheet'){currentSheet=Number(el.value);header=matchHeader(sheets[currentSheet].rows).best;renderMap();}
    if(el.id==='rowNo'){header=Number(el.value);renderMap();}
    if(el.dataset.col){mapping[el.dataset.col]=Number(el.value);preview();}
  });
  root.addEventListener('click',async event=>{
    const b=event.target.closest('button');
    if(!b||saving)return;
    const data=b.dataset;
    if(data.metric)return switchMeasure(data.metric);
    if(b.id==='hh-history')return changeMonth(monthly()?'/api/personnel':calendarUrl(lastScope,lastMonth));
    if(data.hhPaste)return hhPaste(data.hhPaste);
    if(data.hh)return handleHH(data.hh);
    if (data.section||data.open||b.id==='sample'||b.id==='refreshHH') {
      if(tab==='load'&&(pendingPreview||sheets.length||periodLabel||Object.values(summaryInput).some(Boolean)||$('#paste')?.value||
        [...root.querySelectorAll('#manualRows input')].some(i=>i.value))&&!confirm('Покинуть загрузку? Несохранённые строки будут сброшены.'))return;
      ++choiceVersion;
      resetEntry();
    }
    if(data.section&&has(tabNames,data.section)) {
      if(data.section==='load'||data.section==='connection'){if(sample)switchData(snapshot);to='cur';}
      return go(data.section);
    }
    if(data.open&&!offline){
      if(sample)switchData(snapshot);
      to=data.open;return go('load');
    }
    if(data.i!=null){pick=pick===Number(data.i)?-1:Number(data.i);return go(tab);}
    if(data.step){page=Math.max(0,page+Number(data.step));show();window.scrollTo(0,0);return;}
    if(data.ref){
      go('guide');
      const el=[...root.querySelectorAll('[data-source]')].find(row=>row.dataset.source===data.ref);
      if(el){el.classList.add("hh-selected");el.scrollIntoView({block:'center'});}
      return;
    }
    if(b.id==='swap'&&prev&&monthly())return changeMonth(calendarUrl(snapshot.scope,prev.month,cur.month));
    if(b.id==='swap'&&prev){++choiceVersion;[cur,prev]=[prev,cur];pick=-1;page=0;show();return;}
    if(b.id==='print')return window.print();
    if(b.id==='reset'){query=topic=kind='';return show();}
    if(offline)return;
    if(b.id==='save')return fileCopy();
    if(b.id==='sample'){
      if(sample)switchData(snapshot);
      else {sample=true;cur=demoPeriod(1);prev=demoPeriod(0);pick=-1;}
      return go('cards');
    }
    if(b.id==='refreshHH'){
      try{
        const updated=await api(monthly()?calendarUrl(snapshot.scope):'/api/personnel');
        if(current()){switchData(updated);go('cards');}
      }catch(e){errorMessage(e);}
      return;
    }
    if(b.id==='useCurrent'&&cur) {
      const typed=[...root.querySelectorAll('#manualRows input, [data-summary]')].some(i=>i.value);
      if(typed&&!confirm('Заменить введённые строки и сводку показателями выбранного отчёта?'))return;
      ++batch;pendingPreview=null;sheets=[];$('#mapView').replaceChildren();notifyHH();
      const blank=Math.max(0,Math.min(4,cur.summary.active||4)-cur.rows.length);
      $('#manualRows').innerHTML=cur.rows.map(manualRow).join('')+Array.from({length:blank},()=>manualRow()).join('');
      summaryInput={};
      root.querySelectorAll('[data-summary]').forEach(i=>{
        const k=i.dataset.summary;
        i.value=summaryInput[k]=String(cur.summary[k]??'');
      });
      if(to==='cur'&&!periodLabel)$('#label').value=periodLabel=cur.title;
      $('#manualRows tr:last-child input').focus();
      return;
    }
    if(b.id==='addRow') {
      if($('#manualRows').rows.length>=8000)return notifyHH("Не более 8 000 строк.");
      $('#manualRows').insertAdjacentHTML('beforeend',manualRow());
      $('#manualRows tr:last-child input').focus();
    }
    if(b.id==='pasteRead'||b.id==='useRows'){
      batch++;notifyHH();$('#mapView').replaceChildren();pendingPreview=null;
      try{
        if(b.id==='pasteRead')ingest([{name:'Вставленная таблица',rows:csv($('#paste').value)}]);
        else {
          const values=[...root.querySelectorAll('#manualRows tr')].map(tr=>[...tr.querySelectorAll('input')].map(inp=>inp.value.trim())).filter(r=>r.some(Boolean));
          if(!values.length||values.some(r=>!r[0]||!r.slice(3).some(Boolean)))throw Error('Укажите название вакансии и хотя бы одно число в каждой заполненной строке.');
          ingest([{name:'Ручной ввод',rows:[hand.map(k=>fields.find(v=>v[0]===k)[1]),...values]}]);
        }
      }catch(e){notifyHH(e.message);}
    }
    if(b.id==='use')await saveReport();
  });

  function setPrintView(value) {
    if(!root.isConnected||!current())return;
    if(!cur||cur.rows.length<=pageSize||pick>=0||!['cards','detail','loss','data'].includes(tab))return;
    printing=value;
    $('.hh-content').innerHTML=contents();
  }
  const before=()=>setPrintView(true),after=()=>setPrintView(false);
  window.addEventListener('beforeprint',before);
  window.addEventListener('afterprint',after);
  if(!offline) {
    let probing=false;
    const check=async()=>{
      if(!root.isConnected||!current()) {
        releaseSettings();
        clearInterval(timer);
        clearInterval(fast);
        window.removeEventListener('focus',check);
        window.removeEventListener('beforeprint',before);
        window.removeEventListener('afterprint',after);
        return;
      }
      if(document.hidden||saving||probing)return;
      probing=true;
      try{
        const {revision,archive_revision}=await api(monthly()?'/api/personnel/version?calendar=1':'/api/personnel/version');
        const differs=revision!==snapshot.revision||(monthly()&&archive_revision!==snapshot.archive_revision);
        if(!current()||saving)return;
        if(tab==='connection'&&hhInfo?.hourly&&hhInfo.configured&&!hhPreview){
          const status=await api('/api/personnel/hh/status');
          if(!current()||saving||tab!=='connection'||hhPreview)return;
          if(differs && !sample){
            const latest=await api(monthly()?calendarUrl(snapshot.scope):'/api/personnel');
            if(!current()||saving||tab!=='connection'||hhPreview)return;
            switchData(latest);hhMessage='';show();return;
          }
          if(JSON.stringify(hhInfo.hourly)!==JSON.stringify(status.hourly)||hhInfo.configured!==status.configured){
            hhInfo=status;hhMessage='';show();
          }
        }
        if(differs&&!changed){changed=true;newer();}
      }catch(e){if(current()&&e.message.includes('Нет доступа'))loseAccess();}
      finally{probing=false;}
    };
    const timer=setInterval(check,30000);
    const fast=setInterval(()=>{
      if(tab==='connection'&&(hhInfo?.hourly?.running||hhInfo?.hourly?.state==='pending'))check();
    },3000);
    window.addEventListener('focus',check);
  }
  show();
}

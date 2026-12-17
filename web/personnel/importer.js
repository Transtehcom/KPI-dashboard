let batch=0;
const notifyHH=(t='')=>{if($('#notice'))$('#notice').textContent=t};
function ingest(book){
 sheets=book.filter(w=>w.rows.length>1);pendingPreview=null;
 if(!sheets.length)throw Error('Не найдены строки с данными и заголовки.');
 if(sheets.some(w=>w.rows.length>8050))throw Error('Нужен сводный отчёт до 8 000 строк.');
 let rating=sheets.map(s=>matchHeader(s.rows).score);
 currentSheet=rating.indexOf(Math.max(...rating));header=matchHeader(sheets[currentSheet].rows).best;renderMap();
}
function renderMap(){
 let rows=sheets[currentSheet].rows,labels=rows[header],columns=[];
 let w=Math.max(labels.length,...rows.slice(header+1,header+5).map(r=>r.length));
 for(let k=0;k<w;k++)columns.push(String(labels[k]||'Столбец '+(k+1)).slice(0,100));
 mapping={};
 for(let [k] of fields){let matched=columns.map((v,q)=>identify(v)===k?q:-1).filter(q=>q>=0);mapping[k]=matched.length===1?matched[0]:-1}
 $('#mapView').innerHTML=panel('2. Проверьте столбцы','Неотмеченные данные не попадут в отчёт',`<div class="ctrl"><label>Лист <select id="sheet">${sheets.map((v,q)=>`<option value="${q}" ${currentSheet===q?'selected':''}>${esc(v.name)}</option>`).join('')}</select></label><label>Заголовки <select id="rowNo">${rows.slice(0,50).map((r,z)=>`<option value="${z}" ${header===z?'selected':''}>${z+1}. ${esc(r.filter(Boolean).slice(0,3).join(' / ').slice(0,68))}</option>`).join('')}</select></label></div>
 <p>Проверьте соответствие полей. Например, «Просмотры резюме» не подходят для столбца «Просмотры вакансии». При необходимости выберите столбец вручную.</p>
 <div class="fieldsMap">${fields.map(([k,n])=>`<label>${n}<select data-col="${k}"><option value="-1">Нет в отчёте</option>${columns.map((l,q)=>`<option value="${q}" ${personalColumn(l)?'disabled':''} ${mapping[k]===q?'selected':''}>${q+1}. ${esc(l)}</option>`).join('')}</select></label>`).join('')}</div>
 <div id="preview"></div>`);
 preview();$('#mapView').scrollIntoView({block:'start'})
}
// Exclude candidate-specific columns even if they are selected by hand.
function personalColumn(label){
 const n=norm(label);
 return !identify(n)&&/(?:ф[. ]?и[. ]?о|^имя|фамили|отчеств|телефон|e-?mail|почт[аы]|контактные данные|резюме|кандидат|соискател|дата рождения|адрес проживания|ссылк[аи] на профиль)/i.test(n);
}
function parseRows(rows,header,mapping){
  let included=fields.filter(([k])=>mapping[k]>=0),idx=included.map(([k])=>mapping[k]);
  if(mapping.name<0||!dimensions.some(([k])=>mapping[k]>=0))throw Error('Укажите столбец с названием и хотя бы один числовой показатель.');
  if(new Set(idx).size!==idx.length)throw Error('Один столбец выбран для нескольких показателей. Проверьте соответствие.');
  if(idx.some(i=>personalColumn(rows[header][i])))throw Error('Столбцы с данными соискателей нельзя включить в отчёт.');
  let records=[],skip=0,keys=new Set(),dups=false,seenNames=new Set();
  for(let n=header+1;n<rows.length;n++){
   const line=rows[n],name=String(line[mapping.name]??'').trim();
   if(!name||/^(всего|итог|итого|сумма|total)(?:$|[\s:])/i.test(name)||norm(name)===norm(rows[header][mapping.name])){skip++;continue}
   if(name.length>200)throw Error('В строке '+(n+1)+' слишком длинное название вакансии.');
   let r={name};
   for(let [k,nm] of included){
    let raw=String(line[mapping[k]]??'').trim();
    if(k==='id'){r.id=raw.match(/vacancy\/(\d+)/)?.[1]||(/^[a-zа-я0-9._-]{1,36}$/i.test(raw)?raw:'');continue}
    if(k==='name')continue;
    if(k==='city'){if(raw.length>75)throw Error('Проверьте регион в строке '+(n+1)+'.');r.city=raw;continue}
    try{r[k]=number(raw)}catch{throw Error('Проверьте строку '+(n+1)+' и поле «'+nm+'». Нужно число без процентов или пустая ячейка.')}
   }
   if(!dimensions.some(([k])=>r[k]!=null)){skip++;continue}
   if(r.id&&keys.has(r.id.toLowerCase()))throw Error('ID '+r.id+' встречается несколько раз. Оставьте одну строку на вакансию за выбранный период, чтобы исключить повторный учёт.');
   if(r.id)keys.add(r.id.toLowerCase());else {let f=norm(name)+' '+norm(r.city);if(seenNames.has(f))dups=true;seenNames.add(f)}
   records.push(r)
  }
  if(records.length>8000)throw Error('Допустимо не более 8 000 вакансий.');
  if(!records.length)throw Error('Не нашёл строк с данными. Уточните лист и строку заголовков.');
  if(records.some(row=>[row.name,row.city,row.id].some(value=>/(?:https?:|www\.|@|\/resume\/|(?:\+?7|8)[ ()-]*\d(?:[ ()-]*\d){9})/i.test(value||''))))throw Error('В таблице есть контакты. Выберите только отчёт по вакансиям без резюме.');
  return {included,records,skip,dups};
}
function preview(){
 pendingPreview=null;
 try{
  const {included,records,skip,dups}=parseRows(sheets[currentSheet].rows,header,mapping);
  pendingPreview=records;
  $('#preview').innerHTML=`<h2>Проверка данных</h2><p>Вакансий — ${records.length}. Пропущено строк без данных, заголовков и итогов — ${skip}.</p>${dups?'<p class="warnHH">Есть совпадения названий без ID. Строки будут показаны отдельно без сравнения между периодами.</p>':''}${table(included.map(x=>x[1]),records.slice(0,12).map(r=>included.map(([k])=>r[k]??'—')))}<div class="ctrl"><button class="btn primary" id="use">Сохранить общий отчёт</button><span class="small">${records.length>12?'Показаны первые 12 строк. ':''}Сохранённые показатели увидят все сотрудники с доступом к разделу.</span></div><div role="alert" class="warnHH" id="msg"></div>`
 }catch(e){$('#preview').innerHTML='<p class="warnHH">'+esc(e.message)+'</p>'}
}
async function loadFile(f){
 if(!f)return;
 let stamp=++batch;notifyHH('Читаю таблицу…');$('#mapView').innerHTML='';pendingPreview=null;
 try{const b=await parseFile(f);if(current()&&stamp===batch&&tab==='load'){notifyHH();ingest(b)}}catch(e){if(stamp===batch)notifyHH(e.message)}
}

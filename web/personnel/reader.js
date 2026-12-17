const getText=(b)=>{try{return new TextDecoder('utf-8',{fatal:true}).decode(b)}catch{return new TextDecoder('windows-1251').decode(b)}};
function csv(t){
 if(t.length>15e6)throw Error('В таблице слишком много данных.');
 // Delimiters in quoted job titles must not override the actual column separator.
 t=t.replace(/^\uFEFF/,'');
 const counts=new Map([['\t',0],[';',0],[',',0]]);
 let quoted=false;
 for(const v of t.slice(0,6000)){
  if(v==='"')quoted=!quoted;
  else if(!quoted&&counts.has(v))counts.set(v,counts.get(v)+1);
 }
 const sep=[...counts].sort((a,b)=>b[1]-a[1])[0][0];
 let rows=[],r=[],f='',inside=false;
 for(let j=0;j<t.length;j++){let v=t[j];
  if(r.length>350||rows.length>8050)throw Error('Нужна сводная таблица до 8 000 вакансий и 351 столбца.');
  if(v==='"'){if(inside&&t[j+1]==='"'){f+='"';j++}else inside=!inside}
  else if(!inside&&v===sep){r.push(f);f=''}
  else if(!inside&&(v==='\n'||v==='\r')){if(v==='\r'&&t[j+1]==='\n')j++;r.push(f);rows.push(r);r=[];f=''}
  else f+=v;
 }
 if(inside)throw Error('Проверьте кавычки в таблице.');
 if(f||r.length)rows.push([...r,f]);return rows
}
function zipReader(bytes){
 let v=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength),u16=n=>v.getUint16(n,true),u32=n=>v.getUint32(n,true);
 let e=bytes.length-22;while(e>=0&&e>bytes.length-65560&&u32(e)!==0x06054b50)e--;
 if(e<0||u32(e)!==0x06054b50)throw Error('Файл Excel повреждён либо защищён паролем.');
 let o=u32(e+16),m=new Map(),length=0;
 for(let z=0;z<u16(e+10);z++){
  if(u32(o)!==0x02014b50)throw Error('Неверный формат XLSX.');
  let key=getText(bytes.subarray(o+46,o+46+u16(o+28))),offset=u32(o+42);
  m.set(key,[offset,u16(o+10),u32(o+20),u32(o+24)]);
  o+=46+u16(o+28)+u16(o+30)+u16(o+32)
 }
 return async key=>{
  if(!m.has(key))return null;
  let [at,method,n,size]=m.get(key);length+=size;
  if(length>36e6||size>22e6)throw Error('Выберите меньший отчёт или скопируйте только нужные строки из Excel.');
  let p=at+30+u16(at+26)+u16(at+28);
  if(p+n>bytes.length||u32(at)!==0x04034b50)throw Error('Повреждённая таблица.');
  let buf=bytes.subarray(p,p+n);
  if(method===8){
   let stream;
   try{stream=new DecompressionStream('deflate-raw')}catch{throw Error('Скопируйте таблицу из Excel в поле вставки или откройте файл в новой версии браузера.')}
   const reader=new Blob([buf]).stream().pipeThrough(stream).getReader();let result=new Uint8Array(size),k=0;
   while(true){let {value,done}=await reader.read();if(done)break;if(k+value.length>size)throw Error('Повреждённый архив.');result.set(value,k);k+=value.length}
   if(k!==size)throw Error('Неполный файл Excel.');buf=result
  }else if(method!==0||n!==size)throw Error('Неподдерживаемый тип сжатия. Скопируйте таблицу из Excel.');
  let t=getText(buf);if(/<!DOCTYPE|<!ENTITY/i.test(t))throw Error('Неподдерживаемый XML.');
  const doc=new DOMParser().parseFromString(t,'application/xml');if(doc.querySelector('parsererror'))throw Error('Повреждённая таблица.');
  return doc;
 }
}
const tags=(node,key)=>Array.from(node?.getElementsByTagNameNS('*',key)||[]),cellText=n=>tags(n,'t').map(m=>m.textContent).join('');
async function parseFile(file){
 if(file.size>15e6)throw Error('Файл больше 15 МБ. Скопируйте только нужные столбцы.');
 const b=new Uint8Array(await file.arrayBuffer());
 if(b[0]===0xd0&&b[1]===0xcf)throw Error('Формат XLS или закрытая книга. Откройте её в Excel и скопируйте таблицу с заголовками в поле вставки.');
 if(b[0]!==80||b[1]!==75){
  const t=getText(b);if(t.includes('\0')||/<html|<!doctype/i.test(t))throw Error('Скопируйте строки с заголовком из Excel.');
  return [{name:'Текст',rows:csv(t)}]
 }
 const read=zipReader(b),book=await read('xl/workbook.xml'),rels=await read('xl/_rels/workbook.xml.rels');
 const strings=tags(await read('xl/sharedStrings.xml'),'si').map(cellText);
 const urls=new Map(tags(rels,'Relationship').map(r=>[r.getAttribute('Id'),r.getAttribute('Target')]));
 let sheets=[];
 for(let sheet of tags(book,'sheet')){
  if(['hidden','veryHidden'].includes(sheet.getAttribute('state')))continue;
  const path=urls.get(sheet.getAttribute('r:id')||sheet.getAttributeNS('http://schemas.openxmlformats.org/officeDocument/2006/relationships','id'));
  if(!path)continue;const target=path.startsWith('/')?path.slice(1):'xl/'+path;
  if(!/^xl\/worksheets\/[^/]+\.xml$/.test(target))continue;
  const doc=await read(target),rows=[];
  for(const row of tags(doc,'row')){
   let cells=[];
   for(const c of tags(row,'c')){
    const name=c.getAttribute('r')?.match(/^[A-Z]+/)?.[0],x=name?[...name].reduce((a,ch)=>26*a+ch.charCodeAt(0)-64,0)-1:cells.length;
    if(x>350)continue;
    let val=tags(c,'v')[0]?.textContent??'',t=c.getAttribute('t');
    if(t==='s')val=strings[Number(val)]??'';if(t==='inlineStr')val=cellText(c);if(t==='e')val='';cells[x]=val;
   }
   if(cells.some(a=>a!==''))rows.push(cells);
   if(rows.length>8050)throw Error('Нужен сводный отчёт до 8 000 вакансий.');
  }
  if(rows.length)sheets.push({name:sheet.getAttribute('name'),rows})
 }
 return sheets
}
const fields=[
 ['name','Название вакансии',/^(название вакансии|наименование вакансии|вакансия|вакансии|позиция|должность|название|vacancy name|vacancy title|vacancy)$/],
 ['id','ID вакансии',/^(id вакансии|код вакансии hh|номер вакансии|идентификатор вакансии|vacancy id|vacancyid|id|ссылка на вакансию)$/],
 ['city','Город или регион',/^(город|регион|регион вакансии|город вакансии|город публикации|регион размещения|регион публикации|место работы|area|city)$/],
 ['views','Просмотры',/^(просмотр(ы|ов)( вакансий| вакансии| всего)?|всего просмотров|views)$/],
 ['responses','Отклики',/^(отклик(и|ов)( на вакансию| соискателей| всего)?|всего откликов|responses)$/],
 ['calls','Звонки',/^(звонк(и|ов)( всего| соискателей| по вакансии)?|всего звонков|calls)$/],
 ['progress','Резюме в работе',/^(в работе|резюме в работе|кандидат(ы|ов) в работе|отклики в работе|resumes in progress)$/],
 ['invites','Приглашения',/^(приглашени(я|й)( всего)?|всего приглашений|приглашены|invitations)$/],
 ['unread','Не просмотрены',/^(непросмотренные отклики|непрочитанные отклики|не просмотрено|не просмотрены|unread responses)$/],
 ['interviews','Прошли интервью',/^(проведено собеседований|прошли интервью|состоявшиеся интервью|прошли собеседование)$/],
 ['offers','Офферы',/^(оффер(ы|ов)|сделано предложений|направлено офферов|предложения о работе)$/],
 ['hires','Вышли на работу',/^(выходы|вышли на работу|вышло на работу|выход на работу|фактические выходы)$/],
 ['refused','Отказ кандидата',/^(отказ(ы|ов)? (кандидат(а|ов)|соискател(я|ей))|кандидат отказался|кандидаты отказались|отказались сами)$/],
 ['rejected','Отказ компании',/^(отказ(ы|ов)? (компании|работодателя)|компания отказала|отказано работодателем)$/],
 ['lost','Нет связи',/^(нет связи|не вышли на связь|нет контакта|не выходит на связь)$/],
 ['unknown','Сторона неизвестна',/^(сторона неизвестна|неизвестно|сторона не указана|причина неизвестна)$/],
 ['discard','Все отказы',/^(отказ|отказов|отказы|отказы всего|всего отказов)$/],
 ['suitable','Подходящие резюме',/^(подходящих резюме|подходящие резюме|подходящих)$/]
];
const norm=v=>String(v??'').toLowerCase().replace(/ё/g,'е').replace(/[_\r\n]+/g,' ').replace(/[ .,:]+$/g,'').trim().replace(/\s+/g,' ');
function identify(x){const n=norm(x).replace(/^(количество|кол во|кол-во|число) /,'').replace(/[, ]+(шт|ед)$/,'');return fields.find(v=>norm(v[1])===n||v[2].test(n))?.[0]||''}
function matchHeader(rows){let best=-1,score=-1;
 rows.slice(0,50).forEach((r,j)=>{let labels=new Set(r.map(identify).filter(Boolean)),v=labels.size+(labels.has('name')?4:0)+(labels.has('responses')?2:0);if(v>score){best=j;score=v}});
 return {best,score}
}
function number(v){let raw=String(v??'').trim().replace(/[\s\u2009\u202f]/g,'');if(!raw||/^[-–—]+$|^н\/д$/i.test(raw))return null;
 if(!/^\d+([.,]0+)?$/.test(raw)||Number(raw.replace(',','.'))>1e9)throw Error('Ожидалось целое число. Проверьте столбец и строку заголовков.');return Number(raw.replace(',','.'))}

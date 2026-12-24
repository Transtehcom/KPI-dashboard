// Exercise the exact client built by the personnel endpoint, with synthetic counts only.
const assert=require("node:assert/strict");
const fs=require("node:fs"),vm=require("node:vm");
const read=name=>fs.readFileSync('web/personnel/'+name,'utf8').replace(/^\uFEFF/,'');
const resources={css:read("personnel.css")};
for(const name of ["catalog","sources","example"])resources[name]=JSON.parse(read(name+".json"));
const code=read("app.js").replace("export function mount","function mount")
  .replace("/* HH_READER */",read("reader.js")).replace("/* HH_IMPORT */",read("importer.js"))
  .replace("/* HH_RESOURCES */",()=>JSON.stringify(resources));
function render({offline=false,hh=true,manual=false}={}) {
  const events={};
  const root={innerHTML:"",removeAttribute(){},addEventListener(key,fn){events[key]=fn;},querySelector(){return null;},querySelectorAll(){return [];}};
  const ctx=vm.createContext({document:{createElement:tag=>tag==="div"?root:{},addEventListener(){},removeEventListener(){}},
    window:{addEventListener(){},scrollTo(){}},setInterval(){},clearInterval(){},console});
  vm.runInContext(code,ctx);
  const cur={id:1,title:"Декабрь 2026",source:manual?"manual":"hh",summary:{active:2,opened:67},
    quality30:manual?null:{received:73,opened:97,answered:91,politeness:97,delay:1},
    rows:[{name:"Логист",id:"101",views:438,responses:15,calls:1,invites:12,progress:12},
          {name:"Менеджер",id:"102",views:17,responses:0,calls:null,invites:19,progress:0}]};
  const initial={current:cur,previous:null,reports:[cur],revision:1,hh:hh?{configured:true}:null};
  ctx.mount({replaceChildren(){}},async()=>{throw Error("unexpected request")},initial,()=>true,()=>{},offline);
  return {html:()=>root.innerHTML, pick:async n=>events.change({target:{id:"vac",value:String(n),dataset:{}}}),
          tab:async section=>events.click({target:{closest(sel){return sel==="button"?{dataset:{section}}:null;}}})};
}
(async()=>{
  const ui=render();
  const html=ui.html();
  const nav=html.match(/<nav class="hh-tabs"[\s\S]+?<\/nav>/)[0];
  assert.ok(nav.includes("Настройки"));
  assert.doesNotMatch(nav,/Работа HR|data-section="hr"/);
  const dropdown=nav.slice(nav.indexOf("<details"),nav.indexOf("</details>"));
  for (const label of ["Показатели","Источники","Загрузка данных","Подключение hh.ru"])
    assert.ok(dropdown.includes(label),label);
  for(const label of ["Подбор","Отклики","Отказы","Сравнение"])
    assert.ok(nav.slice(0,nav.indexOf("<details")).includes(label),label);
  const vacancy=html.indexOf('id="vac"'),summary=html.indexOf("Работа HR за 30 дней"),first=html.indexOf('class="panel vacancy"');
  assert.ok(vacancy!==-1 && vacancy<summary && summary<first);
  assert.equal(html.split("Работа HR за 30 дней").length-1,1);
  assert.match(html.slice(summary,first),/Среднее время ответа — 1 день\./);
  assert.doesNotMatch(html.slice(summary,first),/дн\.\./);
  assert.match(html.slice(summary,first),/Все доступные вакансии работодателя[\s\S]+73[\s\S]+97%[\s\S]+91%[\s\S]+97%/);
  const cards=html.split('class="panel vacancy"').slice(1);
  assert.equal(cards.length,2);
  const blocks=cards.map(card=>card.slice(0,card.indexOf("</section>")));
  for (const block of blocks){
    assert.match(block,/Входящий поток[\s\S]+Просмотры[\s\S]+Отклики[\s\S]+Конверсия[\s\S]+Звонки/);
    assert.match(block,/Исходящий поток[\s\S]+Приглашения[\s\S]+Резюме в работе/);
    assert.equal(block.split(">Приглашения<").length,2);
    assert.doesNotMatch(block.slice(0,block.indexOf("Исходящий поток")),/Приглашения|Резюме в работе/);
    assert.doesNotMatch(block,/80,00%/);
  }
  assert.match(blocks[0],/3,42%/);
  assert.match(blocks[1],/Звонки<\/div><strong>—<\/strong>/);
  assert.match(blocks[1],/в работе<\/div><strong>0<\/strong>/);
  await ui.pick(1);
  assert.ok(ui.html().includes("Все доступные вакансии работодателя"));
  assert.equal(ui.html().split('class="panel vacancy"').length-1,1);
  assert.match(ui.html(),/<h2>Менеджер<\/h2>/);
  await ui.tab("detail");
  assert.doesNotMatch(ui.html(),/Работа HR за 30 дней/);
  await ui.tab("cards");
  assert.match(ui.html(),/Работа HR за 30 дней/);
  const copy=render({offline:true}).html();
  assert.doesNotMatch(copy,/data-section="connection"|data-section="load"/);
  assert.match(copy,/Настройки/);
  assert.doesNotMatch(render({hh:false}).html(),/data-section="connection"/);
  const manual=render({manual:true}).html();
  assert.match(manual,/Обработка откликов и звонков/);
  assert.doesNotMatch(manual,/Работа HR за 30 дней/);
  console.log("Personnel settings, company-wide quality, flow grouping, filters and offline access OK");
})().catch(err=>{console.error(err.stack);process.exitCode=1;});

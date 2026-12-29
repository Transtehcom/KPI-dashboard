// Load the production navigation and marketing views with synthetic data.
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const html=fs.readFileSync("web/index.html","utf8");
const mod=fs.readFileSync("web/assets/marketing.js","utf8");
const ctx=vm.createContext({state:{boot:{visible_sections:["funnel"],marketing_funnel:true}},
  PREVIEW:null,METRICS:{},document:{createElement:()=>({querySelector:()=>({}),addEventListener(){}})}});
vm.runInContext(html.slice(html.indexOf("  const isFunnelHash ="),html.indexOf("  let sideCache ="))+"\nObject.assign(globalThis,{isFunnelHash,funnelMode});",ctx);
vm.runInContext(html.slice(html.indexOf("  function metricEntries("), html.indexOf("  function homeTile(")),ctx);
assert.equal(ctx.isFunnelHash("funnel-marketing"),true);
assert.equal(ctx.funnelMode("funnel-marketing"),"marketing");
assert.equal(ctx.funnelMode("funnel-fact"),"fact");
assert.deepEqual([...ctx.homeSections(false)[0].pages].map(p=>p.href),["#funnel","#funnel-fact","#funnel-marketing"]);
ctx.state.boot.marketing_funnel=false;
assert.equal(ctx.isFunnelHash("funnel-marketing"),false);
vm.runInContext(mod.replaceAll("export function ","function "),ctx);
const shapeStart=html.indexOf("  function drawFunnel(");
vm.runInContext(html.slice(shapeStart,html.indexOf("  // ---------- расписание из календаря",shapeStart)),ctx);
Object.assign(ctx,{nf:String,pct:n=>n*100+"%",esc:s=>String(s).replaceAll("<","&lt;"),funnelShape:()=>"<svg></svg>",toneColor:()=>"#fff"});
function component(){
  const children={};
  return {innerHTML:"",querySelector:k=>(children[k] ||= component()),querySelectorAll:()=>[],addEventListener(){},value:""};
}
ctx.document.createElement=component;
const box={replaceChildren(e){this.element=e}};
const data={available:true,steps:{total:0,taken:0,meeting:0,request:0,created:0,won:0},
  managers:[],exact_managers:[],rows:[],filters:{managers:[],tags:['<img src=x onerror=alert()>']},
  months:["2026-11"],selected:["2026-11"],author:'<script>bad</script>',assignments:0,
  created_pct:null,won_pct:null,created_leads:0,won_leads:0,no_touch:0,unknown_touch:0,unmatched:0};
for (const view of ["funnel","bars"]){
  ctx.funnel(box,data,{view},()=>{},{drawFunnel:ctx.drawFunnel,periodHtml:()=>"",bindPeriod(){},hbars(){return ""}});
  const graph=box.element.querySelector("#mk-graphs").innerHTML;
  assert.equal((graph.match(/class="fn-row /g)||[]).length,6);
  assert.equal((graph.match(view==="bars"?/class="fn-bar"/g:/class="fn-shape"/g)||[]).length,6);
  assert.doesNotMatch(graph+box.element.innerHTML,/<script>|<img |undefined|NaN|Infinity/);
  assert.match(graph,/Проверить связь/);
}
// Explain the company rule and show every visible candidate with the date it entered the funnel.
{
  const deal={id:"81",lead:"1",url:"/deal/81",created:"2026-12-02T10:00:00",won:false};
  const lead={id:"1",tags:["KPI"],company:"100",company_url:"/company/100",title:"Лид",manager:"Анна",created:"2026-10-07T10:07:00",
    deals:[deal,{...deal,id:"82",lead:null,via_company:true,won:true}],check:[{...deal,id:"83",lead:null}]};
  const other={...lead,id:"2",title:"Второй лид",created:"2026-11-03T11:03:00",deals:[]};
  const detail=selected=>{
    ctx.funnel(box,{...data,rows:[lead,other]},{selected},()=>{},{drawFunnel:()=>"",periodHtml:()=>"",bindPeriod(){},hbars:()=>""});
    return box.element.querySelector(".mk-detail").querySelector(".mk-scroll").innerHTML;
  };
  assert.match(detail("created"),/Прямая связь по ID лида/);
  assert.match(detail("created"),/Единственный маркетинговый лид/);
  assert.doesNotMatch(detail("won"),/Прямая связь/);
  assert.match(detail("won"),/Единственный маркетинговый лид/);
  assert.match(detail("check"),/В конверсию не входит/);
  assert.match(detail("check"),/несколько маркетинговых лидов/);
  assert.match(detail("check"),/07\.10\.2026 10:07/);
  assert.match(detail("check"),/03\.11\.2026 11:03/);
  assert.equal((detail("check").match(/№ 83/g)||[]).length,1);
}
// The two totals refer to different sets. The milestone remains visible after a stage change.
{
  const deal={id:'91',lead:'3',created:'2026-12-01T10:00:00',amount:'12345.60',currency:'RUB',
    won:true,crm_won:false,reached_closing:true,closing_at:'2026-12-08T11:00:00',stage:'Ожидает оплаты'};
  const lead={id:'3',manager:'Имя',tags:['EPC'],deals:[deal],check:[],title:'Проект',company:'100'};
  const report={...data,rows:[lead],steps:{...data.steps,total:1,created:2,won:1},created_leads:1,won_leads:1,
    created_pct:100,won_pct:100,created_amounts:{RUB:'98765.43'},won_amounts:{RUB:'12345.60'}};
  ctx.funnel(box,report,{selected:'won'},()=>{},{drawFunnel:()=>"",periodHtml:()=>"",bindPeriod(){},hbars:()=>""});
  const strip=s=>s.replace(/[\u00a0\u202f ]/g,'');
  const cards=strip(box.element.innerHTML);
  assert.match(cards,/98765,43₽/);
  assert.match(cards,/12345,60₽/);
  const detail=box.element.querySelector('.mk-detail').querySelector('.mk-scroll').innerHTML;
  assert.match(strip(detail),/12345,60₽/);
  assert.match(detail,/Закрывающие документы/);
  assert.match(detail,/08\.12\.2026/);
  assert.match(detail,/Ожидает оплаты/);
  ctx.funnel(box,{...report,created_amounts:{RUB:'0.00',USD:'5.25'},created_missing_amount:1},
    {selected:'createdLead'},()=>{},{drawFunnel:()=>"",periodHtml:()=>"",bindPeriod(){},hbars:()=>""});
  assert.match(strip(box.element.innerHTML),/0₽·5,25USD/);
  assert.match(box.element.innerHTML,/без суммы или валюты · 1/);
  const perLead=box.element.querySelector('.mk-detail').querySelector('.mk-scroll').innerHTML;
  assert.match(perLead,/Сделки и суммы/);
  assert.match(strip(perLead),/12345,60₽/);
}
// A single known assignment must not hide other managers or replace their distribution times.
{
  const first={owner:"11",name:"Анна",at:"2026-12-01T10:10:00",kind:"Попытка звонка"};
  const lead={id:"1",tags:["KPI"],deals:[],check:[],manager:"Анна",owner:"11",first,
    distributed:"2026-12-01T10:00:00",seconds:600,assignment:{owner:"11",at:"2026-12-01T10:04:00"},exact_seconds:360};
  const other={...lead,id:"2",manager:"Мария",owner:"12",first:{...first,owner:"12",name:"Мария"},
    distributed:first.at,seconds:0,assignment:null,exact_seconds:null};
  const render=(rows,selected)=>{
    const report={...data,rows,assignments:rows.filter(r=>r.assignment).length,
      managers:rows.map(r=>({id:r.owner,name:r.manager,count:1,seconds:r.seconds})),
      exact_managers:rows.filter(r=>r.assignment).map(r=>({id:r.owner,name:r.manager,count:1,seconds:r.exact_seconds}))};
    ctx.funnel(box,report,{selected},()=>{},{drawFunnel:()=>"",periodHtml:()=>"",bindPeriod(){},hbars:()=>""});
    return box.element.innerHTML.split("Среднее время до первого касания")[1].split("</section>")[0];
  };
  const block=render([lead,other]);
  const cards=[...block.matchAll(/<button[^>]+data-group="([^"]+)"[^>]*class="mk-manager"[^>]*>(.*?)<\/button>/gs)];
  assert.deepEqual(cards.map(m=>m[2].match(/<b>(.*?)<\/b>/)[1]),["10 мин","0 с","6 мин"]);
  assert.match(cards[1][2],/Мария/);
  assert.doesNotMatch(block,/<details/);
  for(const [index,stamp,duration] of [[0,"10:00","10 мин"],[2,"10:04","6 мин"]]){
    render([lead,other],cards[index][1]);
    const detail=box.element.querySelector(".mk-detail").querySelector(".mk-scroll").innerHTML;
    assert.ok(detail.includes(stamp)&&detail.includes(duration));
    assert.doesNotMatch(detail,/Мария/);
  }
  const noHistory=render([other]);
  assert.match(noHistory,/Мария/);
  assert.doesNotMatch(noHistory,/Назначений из истории|От назначения ответственному/);
}
const src={name:"Test",draft:true,marketing_trial:{items:{marketing_companies:{candidates:25,goal:50,rows:[]}}},
  marketing_scores:{marketing_companies:.5},items:[{n:1,weight:.25,code:"marketing_companies",title:"KPI",pct:null,payout:0}]};
const card=ctx.trial(src);
assert.equal(card.trialMode,true);
assert.equal(card.items[0].pct,.5);
assert.equal(card.items[0].components[0].fact,25);
assert.equal(card.items[0].components[0].target,50);
assert.equal(src.items[0].pct,null);
assert.equal(src.items[0].payout,0);
assert.ok(html.includes("module.liveCard(data) : module.trial(data)"));
const review={kind:"leads",ref:"35",value:0,auto:true,counted:false};
const paidCard=ctx.liveCard({draft:false,payout:0,marketing_evidence:{items:{
  marketing_companies:{candidates:1,goal:50,rows:[{id:"35",strict:"review",reason:"review",stage:"Новый"}]},
  marketing_materials:{rows:[],due:0,ontime:0}
}},items:[
  {code:"marketing_companies",pct:0,status:"progress_fail",payout:0,review_rows:[review],components:[{fact:0}]},
  {code:"marketing_materials",pct:null,status:"awaiting",payout:0,manual:{period:"month"},components:[]}
]});
assert.equal(paidCard.trialMode,undefined);
assert.equal(paidCard.items[0].pct,0);
assert.equal(paidCard.items[0].status,"progress_fail");
assert.equal(paidCard.items[0].components[0].fact,0);
assert.equal(paidCard.items[0].details.lead_approval.rows[0],review);
assert.equal(paidCard.items[0].details.rows[0].at(-2),"Нет");
assert.equal(paidCard.items[1].status,"awaiting");
assert.equal(paidCard.items[1].manual.period,"month");
assert.doesNotMatch(JSON.stringify(paidCard),/Пробн|Черновик|Начисление отключено/);
console.log("Shared charts, funnel views, trial card projection, missing data and escaping: OK");

const decisions=[
  {ref:"1",auto:true,value:0,counted:false},
  {ref:"2",auto:false,value:null,counted:false},
  {ref:"3",auto:true,value:null,excluded:true,counted:false},
  {ref:"4",auto:true,value:1,counted:true},
  {ref:"5",auto:false,value:null,counted:false},
  {ref:"6",auto:false,value:1,counted:true}
];
const triggers=ctx.liveCard({items:[{code:'marketing_investments',review_rows:decisions,components:[]}],
  marketing_evidence:{items:{marketing_investments:{rows:[
    {id:"1",strict:"review",missing:[]},
    {id:"2",strict:"no_note",missing:["inn","source","industry"],reasons:["field_issues","no_note"]},
    {id:"3",strict:"review"},
    {id:"4",strict:"review",own:true},
    {id:"5",strict:"project_repeat",missing:[]},
    {id:"6",strict:"project_repeat",missing:[]}
  ].map(r=>({...r,stage:'Новый',created:'2026-12-01',url:'/lead/'+r.id}))}}}
}).items[0];
const rejected=triggers.extra.find(g=>g.label==='Не засчитано в KPI');
assert.equal(rejected.value,4);
const reason=id=>rejected.members.find(r=>r.url==='/lead/'+id).label;
assert.match(reason('1'),/руководител/iu);
assert.doesNotMatch(reason('1'),/прошли автоматическую/iu);
for (const requirement of [/ИНН/u,/источник/iu,/отрасль/iu,/комментар/iu]) {
  assert.match(reason('2'),requirement);
  assert.match(triggers.details.rows[1][1],requirement);
}
assert.match(reason('3'),/исключ/iu);
assert.match(reason('5'),/проект/iu);
assert.match(triggers.details.rows[5][1],/руководител/iu);
assert.equal(triggers.details.lead_approval.rows[5],decisions[5]);
assert.doesNotMatch(JSON.stringify(rejected),/сайт|undefined|NaN/iu);
const crmCard=ctx.liveCard({items:[{code:'marketing_crm'}],marketing_evidence:{items:{marketing_crm:{
  audit:{total:3},audit_date:'2026-12-01',issues:[{id:'4',missing:['region']}],
  instructions:{rows:[]},crm:{rows:[]}}}}}).items[0];
assert.match(crmCard.marketingNote,/клиент/iu);
assert.match(crmCard.marketingNote,/филиал/iu);
assert.doesNotMatch(crmCard.marketingNote,/всей базы/iu);

const activity={total:3,converted:[{id:'14',at:'2026-12-01T10:10:00',department:'ОС',url:'/lead/14'}],
  rejected:[{id:'18',at:'2026-12-01T10:11:00',department:'ОС',url:'/lead/18'},
            {id:'20',at:'2026-12-01T10:12:00',department:'Маркетинг',url:'/lead/20'}],unknown:1};
const renderQueue=processed=>ctx.liveCard({items:[{code:'marketing_inbound',status:'met',pct:1,payout:1500}],
  marketing_evidence:{items:{marketing_inbound:{processed,overdue:[],sales:8,recent:2,unknown:0,asof:'2026-12-19'}}}
}).items[0];
const queueItem=renderQueue(activity);
assert.equal(queueItem.payout,1500);
assert.equal(queueItem.extra.find(r=>r.label.includes('Обработано')).value,3);
assert.equal(queueItem.extra.find(r=>r.label.includes('Сконвертировано')).members[0].url,'/lead/14');
assert.equal(queueItem.extra.find(r=>r.label.includes('Забраковано')).members.length,2);
assert.match(queueItem.marketingNote,/преми/iu);
assert.match(renderQueue(null).marketingNote,/недоступн|нет данных/iu);
assert.doesNotMatch(JSON.stringify(renderQueue(undefined)),/Обработано за месяц/);
const funnelUI={drawFunnel:ctx.drawFunnel,periodHtml:()=>"",bindPeriod(){},hbars(){return ""}};
ctx.funnel(box,{...data,history_complete:false,start:"2026-11-01",end:"2026-12-21"},{period:{mode:"all"}},()=>{},funnelUI);
assert.match(box.element.innerHTML,/История.*загружена не полностью/iu);
ctx.funnel(box,{...data,history_complete:true,start:"2023-02-01",end:"2026-12-21"},{period:{mode:"all"}},()=>{},funnelUI);
assert.doesNotMatch(box.element.innerHTML,/загружена не полностью/iu);
assert.match(box.element.innerHTML,/01\.02\.2023/);
assert.match(box.element.innerHTML,/попытк[ауи] связи/iu);

const mzero={code:'marketing_inbound',status:'met',pct:1,payout:1500,components:[
  {name:'Просрочено вне отдела продаж',source:'Битрикс24',fact:0,target:0,op:'<=',unit:'',pct:1}]};
const emptyEvidence={overdue:[],sales:21,recent:0,excluded:2,unknown:0,asof:'2026-12-24T10:27:13'};
const zeroQueue=ctx.liveCard({items:[mzero],marketing_evidence:{items:{marketing_inbound:emptyEvidence}}}).items[0];
assert.match(zeroQueue.marketingNote,/просроченных лидов нет/iu);
assert.equal(zeroQueue.payout,1500);
assert.equal(zeroQueue.pct,1);
const incomplete=ctx.liveCard({items:[{...mzero,pct:null,components:[{...mzero.components[0],fact:null,pct:null}]}],
  marketing_evidence:{items:{marketing_inbound:{...emptyEvidence,unknown:1}}}}).items[0];
assert.doesNotMatch(incomplete.marketingNote,/просроченных лидов нет/iu);
const part=(start)=>html.slice(html.indexOf("  function "+start+"("),html.indexOf("\n  }",html.indexOf("  function "+start+"("))+4);
vm.runInContext(["fmtVal","fmtTarget","compRow"].map(part).join("\n"),ctx);
const renderScore=(fact,pct,code="marketing_inbound")=>ctx.compRow({...mzero.components[0],fact,pct},true,code);
assert.match(renderScore(0,1),/width:100\.0%/);
assert.match(renderScore(0,1),/0 <span class="t">норма ≤ 0/);
assert.match(renderScore(1,0),/width:0\.0%/);
assert.match(renderScore(null,null),/width:0\.0%/);
assert.match(renderScore(0,1,"other"),/width:0\.0%/);

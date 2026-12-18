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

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
const box={replaceChildren(e){this.element=e}};
const data={available:true,steps:{total:0,taken:0,meeting:0,request:0,created:0,won:0},
  managers:[],exact_managers:[],rows:[],filters:{managers:[],tags:['<img src=x onerror=alert()>']},
  months:["2026-11"],selected:["2026-11"],author:'<script>bad</script>',assignments:0,
  created_pct:null,won_pct:null,created_leads:0,won_leads:0,no_touch:0,unknown_touch:0,unmatched:0};
ctx.funnel(box,data,{},()=>{});
assert.equal((box.element.innerHTML.match(/class="mk-step"/g)||[]).length,6);
assert.doesNotMatch(box.element.innerHTML,/<script>|<img |undefined|NaN|Infinity/);
assert.match(box.element.innerHTML,/Проверить связь/);
ctx.trial(box,{name:"Test",marketing_trial:{items:{}},items:[{n:1,weight:.25,code:'marketing_companies',title:'KPI'}]},'Декабрь',true,true);
assert.match(box.element.innerHTML,/Пробный расчёт/);
assert.match(box.element.innerHTML,/Нет подтверждённого среза/);
assert.match(box.element.innerHTML,/#funnel-marketing/);
console.log("Marketing navigation, missing data and escaping: OK");

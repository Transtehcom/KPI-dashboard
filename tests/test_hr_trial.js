const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const source = fs.readFileSync("web/assets/hr_trial.js", "utf8");
const profile = JSON.parse(fs.readFileSync("kpi_rules.json","utf8")).positions.hr;
const app = fs.readFileSync("web/index.html","utf8");
const ctx=vm.createContext({});
vm.runInContext(source.replaceAll("export function ","function "),ctx);
const box={querySelectorAll:()=>[]};
const base={month:"2026-11",hired:4,left:2,early:1,origins:{"2026-10":1},ongoing:4,lost:0,
  observing:4,turnover:0,tasks:{total:19,completed:5,violations:1,efficiency:95}};
const data={available:true,updated:"2026-12-21T09:10:00+05:00",tasks_asof:"2026-12-21T09:00:00",asof:"2026-12-21",
  months:[base,{...base,month:"2026-12",hired:0,left:1,ongoing:0,turnover:null,observing:0,tasks:null}],
  context:[{month:"2026-10",hired:4,lost:2,turnover:50,observing:2,observing_until:"2027-01"}]};
ctx.renderHR(box,data,profile);
const output=box.innerHTML;
assert.equal((output.match(/<article class="panel hr-card"/g)||[]).length,6);
for (const part of ["Ноябрь 2026","Декабрь 2026","Октябрь 2026","50%","0%","95%","Приёмов нет",
                    "На испытании","без начислений","Нет данных Б24","Проверить формулы"]) {
  assert.ok(output.includes(part),part);
}
assert.doesNotMatch(output,/₽|undefined|NaN|Infinity|<form|К выплате|data-month-score/);
assert.doesNotMatch(source,/fetch\(|localStorage|sessionStorage|\.submit\(/);
ctx.renderHR(box,{...data,error:"<script>alert(1)</script>"},profile);
assert.ok(box.innerHTML.includes("последней успешной"));
assert.doesNotMatch(box.innerHTML,/<script>/);
ctx.renderHR(box,{available:false},profile);
assert.match(box.innerHTML,/Пока нет полной выгрузки/);
assert.doesNotMatch(box.innerHTML,/<article/);
assert.equal(ctx.trialValue(0,"42","3"),"14 дн.");
assert.equal(ctx.trialValue(1,"3","4"),"75%");
assert.equal(ctx.trialValue(2,"60","2"),"30 раб. дн.");
assert.equal(ctx.trialValue(3,"1","2"),"50%");
assert.equal(ctx.trialValue(4,"0","12"),"0%");
for (const arr of [[4,"5","4"],[1,"4","0"],[1,"1.5","2"],[0,"-1","1"]])
  assert.equal(ctx.trialValue(...arr),"Проверьте значения");
assert.equal(ctx.trialValue(3,"","2"),"—");
const nav=vm.createContext({esc:String});
vm.runInContext(app.slice(app.indexOf("  function draftProfiles("),app.indexOf("  function showRules(")),nav);
assert.match(nav.draftProfiles({hr:profile},[],true),/href="#hr-trial"/);
assert.doesNotMatch(nav.draftProfiles({hr:profile},[],false),/href="#hr-trial"/);
assert.ok(app.includes('api("/api/hr-trial")'));
assert.ok(app.includes('view === "hr-trial" && isMgr && state.boot.hr_trial && !PREVIEW'));
console.log("HR trial comparison, empty states, access and non-persistent calculation passed");

const section = {lastElementChild:{}};
const panel = {querySelector:id=>id==="select"?null:{append(){},children:[section]}};
const boot = {me:{login:"hr",role:"manager"}, employees:[{login:"hr",name:"Тест",position:"hr"}],
  positions:{hr:profile}, current_month:"2026-12", hr_trial:true};
const drawer = {addEventListener(){}, querySelector(){return {focus(){}}}};
const context = vm.createContext({state:{boot}, PREVIEW:null, esc:String, mLabel:String,
  document:{createElement:tag=>tag==="section"?section:drawer,body:{appendChild(){}}}});
vm.runInContext(app.slice(app.indexOf("  function bindHomeStats("),app.indexOf("  function renderHome()")),context);
vm.runInContext(app.slice(app.indexOf("  function kpiRulesButton("),app.indexOf("  function renderNoKpi(")),context);
context.bindHomeStats(panel,[{key:"kpi"}]);
assert.match(section.lastElementChild.innerHTML,/href="#hr-trial"/);
context.showRules("hr");
assert.match(drawer.innerHTML,/href="#hr-trial"/);
assert.doesNotMatch(drawer.innerHTML,/Не рассчитывается|Что мешает расчёту/);
section.lastElementChild={};
boot.me.role="employee";
context.bindHomeStats(panel,[{key:"kpi"}]);
assert.equal(section.lastElementChild.innerHTML,undefined);
assert.match(section.lastElementChild.textContent,/на согласовании/);
console.log("HR trial is linked from the assigned profile and methodology only for admins");

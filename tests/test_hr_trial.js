// Production HR uses the ordinary employee and team paths, including old bookmarks.
const assert=require("node:assert/strict"), fs=require("node:fs"), vm=require("node:vm");
const app=fs.readFileSync("web/index.html","utf8");
const profile=JSON.parse(fs.readFileSync("kpi_rules.json","utf8")).positions.hr;
const slice=(a,b)=>app.slice(app.indexOf(a),app.indexOf(b,app.indexOf(a)+1));
assert.equal(profile.draft,false);
assert.ok(!app.includes("/assets/hr_trial.js"));
assert.ok(!app.includes("Пробный расчёт HR"));
assert.ok(app.includes('h === "hr" || h === "hr-trial"'));
assert.ok(app.includes("state.login = b.hr_login"));
assert.ok(app.includes('api("/api/hr-input"'));
assert.ok(app.includes('bindHRInputs(main, d); bindHRSources(main, d)'));
assert.ok(app.includes('d.position === "hr" && !d.absent ? hrSummary(d)'));

const state={boot:{me:{role:"manager"},positions:{hr:profile},current_month:"2026-12",hr_login:"hr",
   home_employees:[{login:"hr",name:"Тест",position:"hr"}]}};
const ctx=vm.createContext({state,PREVIEW:null,esc:v=>String(v??"").replaceAll("<","&lt;"),
    nf:String,rub:x=>x+" ₽",pct:x=>x*100+"%",mLabel:String,operationsMoment:String});
vm.runInContext(slice("  function hrSummary(","  function manualBlock("),ctx);
vm.runInContext(slice("  function draftProfiles(","  function showRules("),ctx);
assert.equal(ctx.draftProfiles({hr:profile},[]),"");
const data={login:"hr",month:"2026-12",share:.5,hr_summary:{updated:"2026-12-01",tasks_asof:"2026-12-02"},
    items:[{estimated_payout:2000}]};
const summary=ctx.hrSummary(data);
for (const part of ["1С ЗУП","Б24","50%","2000 ₽"]) assert.ok(summary.includes(part),part);
assert.ok(!summary.includes("Пробный"));
assert.match(ctx.hrSummary({...data,outside_fund:true}),/не входит в итог команды/);
const item={code:"hr_probation",hr_input:{labels:["Прошли","Принято"],numerator:0,denominator:4,
    comment:"<script>",fixed:true,revision:"revision"}};
const form=ctx.hrInputForm(data,item);
assert.match(form,/readonly/);
assert.match(form,/Сохранить/);
assert.match(form,/Снять оценку/);
assert.match(form,/&lt;script>/);
assert.doesNotMatch(form,/<script>/);
assert.ok(form.includes('value="0"'));
ctx.PREVIEW={};
assert.equal(ctx.hrInputForm(data,item),"");
ctx.PREVIEW=null;
state.boot.me.role="employee";
assert.equal(ctx.hrInputForm(data,item),"");

const section={lastElementChild:{}};
const panel={querySelector:id=>id==="select"?null:{append(){},children:[section]}};
const drawer={addEventListener(){},querySelector(){return {focus(){}}}};
const context=vm.createContext({state,PREVIEW:null,esc:String,mLabel:String,nf:String,rub:x=>x+" ₽",
    document:{createElement:tag=>tag==="section"?section:drawer,body:{appendChild(){}}}});
vm.runInContext(slice("  function bindHomeStats(","  function renderHome()"),context);
vm.runInContext(slice("  function kpiRulesButton(","  function renderNoKpi("),context);
state.boot.me={login:"hr",role:"manager"};
context.api=path=>{context.called=path;return Promise.resolve({trend:[]});};
context.bindHomeStats(panel,[{key:"kpi"}]);
assert.match(context.called,/employee-trend.*hr/);
context.showRules();
assert.match(drawer.innerHTML,/100000 ₽/);
assert.match(drawer.innerHTML,/10000 ₽/);
assert.equal((drawer.innerHTML.match(/2000 ₽/g)||[]).length,4);
assert.ok(!/Черновик|Расчёт отключён|Пробный расчёт/.test(drawer.innerHTML));
console.log("Live HR salary, six weights, input access, methods, summary and route OK");

ctx.dLabel=day=>day;
ctx.crmLink=title=>ctx.esc(title);
const hrLinks = {hr_controls:{hiring:{matched:0,pending:1,total:1,approved:1,missing_approvals:0,rows:[{
  date:"2026-12-01",approved_on:"2026-11-29",position:"<test-position>",status:"review",choice:"auto",auto:null,suggested:["7:2026-11-17"]}],
  offers:[{key:"7:2026-11-17",title:"<test-title>",vacancy:"7",published:"2026-11-17",closed:null},
          {key:"8:2026-12-03",title:"future",vacancy:"8",published:"2026-12-03"}]},
  automation:{project:"7",title:"Тест",since:"2026-11",plan:1,done:1,
    options:[{id:"7",name:"<script>"}],rows:[{id:"99",title:"<title>",deadline:"2026-12-02",state:"done"}]}}};
state.boot.me.role="manager";
const hiring=ctx.hrSourceControls(hrLinks,{code:"hr_vacancy_time"});
assert.match(hiring,/Найм без hh.ru/);
assert.match(hiring,/14 дн./);
assert.match(hiring,/Дата утверждения/);
assert.match(hiring,/type="date"/);
assert.match(hiring,/max="2026-12-01"/);
assert.match(hiring,/value="2026-11-29"/);
assert.match(hiring,/2 дн\./);
assert.match(hiring,/справочно/iu);
assert.match(hiring,/Сохранить/);
assert.doesNotMatch(ctx.hrSelectionText({},'external',new Map()),/не входит в среднее/);
assert.doesNotMatch(hiring,/<test-title>|<test-position>|future/);
assert.match(hiring,/&lt;test-title>/);
const project=ctx.hrSourceControls(hrLinks,{code:"hr_automation"});
assert.match(project,/Задачи плана · 1 из 1/);
assert.match(project,/Сохранить проект/);
assert.doesNotMatch(project,/<script>|<title>/);
state.boot.me.role="employee";
assert.equal(ctx.hrSourceControls(hrLinks,{code:"hr_automation"}),"");
assert.match(ctx.hrSourceControls(hrLinks,{code:"hr_vacancy_time"}),/Дата утверждения/);
ctx.PREVIEW={};
assert.equal(ctx.hrSourceControls(hrLinks,{code:"hr_vacancy_time"}),"");
console.log("Vacancy dates and projects are rendered in HR cards with restricted changes");

ctx.PREVIEW=null;
const checkEarlier=ctx.hrSourceControls({hr_controls:{hiring:{rows:[]},pending_months:[{month:"2026-11",count:4}]}},
  {code:"hr_vacancy_time"});
assert.match(checkEarlier,/data-hr-month="2026-11"/);
assert.match(checkEarlier,/даты утверждения/iu);

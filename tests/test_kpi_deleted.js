const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const page = fs.readFileSync("web/index.html","utf8");
const ctx = vm.createContext({PREVIEW:null, nf:String, mLabel:String, operationsMoment:String,
  esc:text=>String(text??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;"),
  state:{boot:{me:{role:"manager"}}}});
function pick(a,b) {const i=page.indexOf("  function "+a+"("); return page.slice(i,page.indexOf("  function "+b+"(",i+1));}
test("KPI bin is scoped to the real manager card, with no row info in the header",()=>{
  assert.ok(page.includes('function kpiDeletedButton('));
  vm.runInContext(pick("kpiDeletedButton","kpiReviewList"),ctx);
  const card={deleted_count:3,name:"Проверка",login:"demo",month:"2026-12"};
  assert.match(ctx.kpiDeletedButton(card),/Удалённые записи.*3/);
  assert.match(ctx.kpiDeletedButton({...card,deleted_count:0}),/Удалённые записи/);
  assert.equal(ctx.kpiDeletedButton({}), "");
  ctx.PREVIEW={};assert.equal(ctx.kpiDeletedButton(card),"");ctx.PREVIEW=null;
  ctx.state.boot.me.role="employee";assert.equal(ctx.kpiDeletedButton(card),"");ctx.state.boot.me.role="manager";
  const record={n:1,title:"<KPI>",category:"Приём",label:"<Сотрудник>",ref:"private-key",
      removed_at:"25.12.2026",author:"<Кто>",available:true};
  const html=ctx.kpiDeletedRow(record,4);
  assert.match(html,/&lt;Сотрудник>/);
  assert.match(html,/&lt;Кто>/);
  assert.match(html,/&lt;KPI>/);
  assert.match(html,/data-restore-record="4"/);
  assert.doesNotMatch(html,/private-key|<Сотрудник>|<Кто>|<KPI>/);
  assert.match(ctx.kpiDeletedRow({...record,available:false},5),/источник/i);
});
test("the old inline exclusion and restore placeholder is gone",()=>{
  vm.runInContext(pick("kpiDecisionControl","auditRecord"),ctx);
  for (const mgr of [true,false]) assert.equal(ctx.kpiDecisionControl({excluded:true},mgr),"");
  assert.doesNotMatch(page,/data-review-exclude="0"/);
  assert.match(ctx.kpiDecisionControl({auto:true,label:"Проверка"},true),/data-review-exclude="1"/);
  assert.doesNotMatch(ctx.kpiDecisionControl({auto:true,label:"Проверка"},false),/data-review-exclude/);
});
test("weekly approval cells retain their calendar position and removed comments stay hidden",()=>{
  ctx.dLabel=String;ctx.state.boot.criteria_titles={docs:"Документы",tasks:"Задачи"};
  vm.runInContext(pick("manualBlock","entryBlock"),ctx);
  const html=ctx.manualBlock({weeks:["one","two"]},{manual:{criteria:["docs","tasks"],
     weeks:{docs:[null,null],tasks:[null,{score:65,comment:"виден"}]}}});
  assert.doesNotMatch(html,/data-week="one"/);
  assert.match(html,/data-week="two"/);
  assert.match(html,/виден/);
});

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
assert.ok(!app.includes('api("/api/hr-input"'));
assert.ok(app.includes('bindHRSources(main, d)'));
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
assert.doesNotMatch(app,/data-hr-input|hrInputForm|bindHRInputs|Снять оценку HR/);
assert.match(profile.items[4].description,/поручени/iu);
assert.doesNotMatch(profile.items[4].description,/балл|оценк[иа] руководителя/iu);
state.boot.me.role="employee";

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
assert.match(drawer.innerHTML,/130000 ₽/);
assert.doesNotMatch(drawer.innerHTML,/100000 ₽/);
assert.match(drawer.innerHTML,/10000 ₽/);
assert.equal((drawer.innerHTML.match(/2000 ₽/g)||[]).length,2);
assert.equal((drawer.innerHTML.match(/2500 ₽/g)||[]).length,2);
assert.equal((drawer.innerHTML.match(/\b1000 ₽/g)||[]).length,1);
assert.doesNotMatch(drawer.innerHTML,/\b4000 ₽/);
assert.match(drawer.innerHTML,/Качество подбора персонала/);
assert.ok(!/Черновик|Расчёт отключён|Пробный расчёт/.test(drawer.innerHTML));
console.log("Live HR salary, five weights, input access, methods, summary and route OK");

ctx.dLabel=day=>day;
ctx.crmLink=title=>ctx.esc(title);
vm.runInContext(slice("  function kpiReviewList(","  function auditRecord("),ctx);
const hrLinks = {hr_controls:{hiring:{counted:0,unresolved:1,total:1,project:"15",project_title:"Подбор сотрудников",
  levels:{senior:{title:"Руководитель высшего звена",min:60,max:90},middle:{title:"Руководитель среднего звена",min:35,max:45},specialist:{title:"Специалист",min:21,max:35}},
  tasks:[{id:"42",start:"2026-11-29",fallback:true,title:"<script>",closed:"2026-11-30",version:"v1"},
         {id:"43",start:"2026-11-21",fallback:false,title:"Вторая задача",closed:null,version:"v2"},
         {id:"44",start:"2026-12-03",title:"future"}],
  rows:[{event:"e",name:"<name>",date:"2026-12-01",position:"<test-position>",status:"review",
    choice:"auto",auto:null,suggested:["7:2026-11-17"],
    recruitment:{choice:"42",automatic:null,selected:"42",confirmed:false,version:"v1"}}],
  offers:[{key:"7:2026-11-17",title:"<test-title>",vacancy:"7",published:"2026-11-17",closed:null},
          {key:"8:2026-12-03",title:"future",vacancy:"8",published:"2026-12-03"}]},
  quality:{at:"2026-12-21",previous:[{month:"2026-11",count:1}],rows:[
    {event:"e",name:"<name>",position:"Тест",hire:"2026-12-01",end:"2027-03-01",tenure:20,remaining:70,active:true,outcome:null},
    {event:"f",name:"<script>",position:"Тест",hire:"2026-10-01",end:"2027-01-01",tenure:62,remaining:null,left:"2026-12-02",
     b24_inactive:true,active:false,outcome:false,counted:true,passed:false}]},
  automation:{project:"19",title:"IT-отдел",plan:2,done:1,
    rows:[{id:"99",title:"<title>",created:"2026-12-01",deadline:"2026-12-02",state:"done"},
          {id:"100",title:"План",created:"2026-12-04",deadline:null,state:"no_deadline"}]}}};
state.boot.me.role="manager";
const hireItem={code:"hr_vacancy_time",review_rows:[{ref:"e",kind:"hire",auto:null,label:"Приём"}]};
const hiring=ctx.hrSourceControls(hrLinks,hireItem);
for(const expected of ["Найм без hh.ru","14 дн.","Подбор сотрудников","2 дн.","Сохранить","data-hr-task","data-hr-confirm",
  "раньше","Дата создания","data-review-kind","&lt;test-title>","&lt;name>"])assert.ok(hiring.includes(expected),expected);
assert.match(hiring,/Звено/);
for (const part of ["Руководитель высшего звена · 60–90 дней","Руководитель среднего звена · 35–45 дней","Специалист · 21–35 дней","От создания задачи"])
  assert.ok(hiring.includes(part),part);
assert.doesNotMatch(hiring,/Вакансия hh.ru · справочно/);
assert.doesNotMatch(hiring,/<test-title>|<name>|<test-position>|future|<script>/);
assert.match(hiring,/Дата утверждения/);
assert.match(hiring,/type="date"[^>]+data-hr-approved[^>]+max="2026-12-01"/);
assert.match(hiring,/Сохранить изменения/);
assert.match(ctx.hrApprovalText("2026-11-27","2026-12-01"),/4 дн/);
assert.match(ctx.hrApprovalText("2026-12-01","2026-12-01"),/0 дн/);
assert.match(ctx.hrApprovalText("2026-12-02","2026-12-01"),/позже/iu);
assert.equal(ctx.kpiReviewList("hr",hireItem),"");
const project=ctx.hrSourceControls(hrLinks,{code:"hr_automation"});
assert.match(project,/IT-отдел/);
assert.match(project,/Без срока/);
assert.doesNotMatch(project,/<script>|<title>|Сохранить проект/);
const quality=ctx.hrSourceControls(hrLinks,{code:"hr_probation"});
for(const text of ["01.03.2027","70 дн.","20 дн.","Б24","Уволен","02.12.2026","&lt;name>",'data-hr-month="2026-11"'])
  assert.ok(quality.includes(text),text);
assert.doesNotMatch(quality,/<name>|<script>/);
state.boot.me.role="employee";
assert.match(ctx.hrSourceControls(hrLinks,{code:"hr_automation"}),/Без срока/);
assert.match(ctx.hrSourceControls(hrLinks,hireItem),/data-hr-confirm/);
assert.doesNotMatch(ctx.hrSourceControls(hrLinks,hireItem),/data-review-kind/);
assert.equal(ctx.hrSourceControls({},{code:"hr_probation"}),"");
ctx.PREVIEW={};
assert.equal(ctx.hrSourceControls(hrLinks,hireItem),"");
ctx.PREVIEW=null;
const checkEarlier=ctx.hrSourceControls({hr_controls:{hiring:{rows:[]},pending_months:[{month:"2026-11",count:4}]}},hireItem);
assert.match(checkEarlier,/data-hr-month="2026-11"/);
assert.match(checkEarlier,/привязк/iu);
assert.doesNotMatch(app,/api\/hr-project/);
assert.match(ctx.hrSourceControls(hrLinks,hireItem),/data-hr-approved/);
const savedApproval=JSON.parse(JSON.stringify(hrLinks));
savedApproval.hr_controls.hiring.rows[0].approved_on="2026-11-28";
const edited=ctx.hrSourceControls(savedApproval,hireItem);
assert.match(edited,/value="2026-11-28"/);
assert.match(edited,/3 дн/);
console.log("Recruiting tasks, employee-only roster and IT task views OK");

const vacancy = {id:"101", title:"<вакансия>", start:"2026-11-03", deadline:"2026-12-30",
    url:"https://example.test/task/101", days:50, fallback:true};
const waiting = {asof:"2026-12-23",rows:[vacancy,
    {...vacancy,id:"102",title:"Вторая задача",fallback:false,deadline:null}]};
const noHires = {hr_controls:{hiring:{rows:[],open_searches:waiting}}};
for (const role of ["manager","employee"]) {
  state.boot.me.role=role;
  const html=ctx.hrSourceControls(noHires,hireItem);
  for(const text of ["Открытые задачи без привязки","23.12.2026","№ 101","&lt;вакансия>","50 дн.",
                   "03.11.2026","30.12.2026","Без срока","Дата создания","Фактический старт"])
    assert.ok(html.includes(text),text);
  assert.doesNotMatch(html,/<вакансия>|data-hr-confirm|data-review-kind|data-hr-approved/);
  assert.match(html,/data-hr-candidate/);
  assert.match(html,/Сохранить изменения/);
}
const approvedFirst=JSON.parse(JSON.stringify(noHires));
approvedFirst.hr_controls.hiring.tasks=[{...vacancy,approval_dates:["2026-11-25"]}];
const approvedHtml=ctx.hrSourceControls(approvedFirst,hireItem);
for(const expected of ["Дата утверждения","28 дн.","2026-11-25","Ещё кандидат","data-hr-candidate"])assert.ok(approvedHtml.includes(expected),expected);
assert.doesNotMatch(approvedHtml,/data-hr-approved=/);
assert.match(ctx.hrTakeButtons(["2026-12-01","2026-12-15"],"2026-12-03"),/01.12.2026/);
assert.doesNotMatch(ctx.hrTakeButtons(["2026-12-01","2026-12-15"],"2026-12-03"),/15.12.2026/);
const withBoth=ctx.hrSourceControls({hr_controls:{hiring:{...hrLinks.hr_controls.hiring,open_searches:waiting}}},hireItem);
assert.match(withBoth,/Вторая задача/);
assert.ok(withBoth.indexOf("data-hr-row") < withBoth.indexOf("Открытые задачи без привязки"));
assert.ok(withBoth.indexOf("data-hr-approved") < withBoth.indexOf("data-hr-time"));
assert.match(withBoth,/Сохранить изменения/);
assert.match(withBoth,/Открытые задачи без привязки/);
assert.equal(ctx.hrSourceControls({hr_controls:{hiring:{rows:[],open_searches:{rows:[]}}}},hireItem),"");
ctx.PREVIEW={};
assert.equal(ctx.hrSourceControls(noHires,hireItem),"");
console.log("Vacancies before candidate and payroll separation OK");

ctx.PREVIEW=null;
const track={event:"demo",name:"<Новый сотрудник>",position:"Тест",hire:"2026-10-05",
  deadline:"2027-01-05",limit:"2026-12-20",remaining:16,state:"pending",revision:""};
const pCard={hr_controls:{adaptation:{plan:4,passed:1,pending:1,expired:1,dismissed:1,
  at:"2026-12-20",previous:[],rows:[track,{...track,event:"expired",state:"expired",name:"Завершён срок"},
    {...track,event:"left",state:"dismissed",name:"Уволен",left:"2026-12-18"},
    {...track,event:"passed",state:"passed",passed_on:"2026-12-17",name:"Завершил"}]}}};
const pItem={code:"hr_productivity",review_rows:[
  {ref:"demo",label:"Тест",kind:"productivity",auto:null,value:null,dated:false}]};
for (const role of ["manager","employee"]) {
  state.boot.me.role=role;
  const html=ctx.hrSourceControls(pCard,pItem);
  for(const label of ["&lt;Новый сотрудник>","Адаптация не отмечена","Уволен","Дата прохождения",
                      "05.10.2026","05.01.2027",'min="2026-10-05"','max="2026-12-20"',
                      'value="2026-12-17"',"Сохранить даты адаптации"])
    assert.ok(html.includes(label),label);
  assert.doesNotMatch(html,/<Новый сотрудник>|Сумма рабочих дней/);
  assert.equal(html.includes("data-review-kind="),role==="manager");
}
assert.equal(ctx.kpiReviewList("hr",pItem),"");
assert.equal(ctx.hrSourceControls({},pItem),"");
assert.ok(app.includes('api("/api/hr-adaptation"'));
assert.match(ctx.hrSourceControls({hr_controls:{adaptation:{rows:[],previous:[],plan:0}}},pItem),/никого|нет сотрудников|план пуст/i);
assert.ok(!profile.items[2].description.includes("30 рабочих дней"));
assert.equal(profile.items[2].params.target,1);
ctx.PREVIEW={};
assert.equal(ctx.hrSourceControls(pCard,pItem),"");
console.log("Monthly HR adaptation roster, deadlines and editing access verified");

assert.ok(hiring.includes('id="hr-hire-e"'));
assert.ok(withBoth.includes('id="hr-search-101"'));
ctx.PREVIEW=null;
const roster=ctx.hrSourceControls(pCard,pItem);
assert.ok(roster.includes('id="hr-adaptation-demo"'));
const submitted=[];
ctx.DashboardUI={saved:(field,value,checked)=>submitted.push([field.name,value,checked])};
ctx.hrCommitted({querySelectorAll:()=>[{name:"passed",value:"2026-10-25",checked:false},
                                       {name:"confirm",value:"on",checked:true}]});
assert.deepEqual(submitted,[["passed","2026-10-25",false],["confirm","on",true]]);
for(const endpoint of ["hr-adaptation","hr-hire-link"]){
  const block=app.slice(app.indexOf('await api("/api/'+endpoint+'"'));
  assert.ok(block.includes("hrCommitted(form)") && block.indexOf("hrCommitted(form)")<block.indexOf("refreshKpi(d)"),endpoint);
}
console.log("HR date restoration cannot move a submitted date to another employee");

ctx.PREVIEW=null;
state.boot.me.role="manager";
const hhFixture=JSON.parse(JSON.stringify(hrLinks));
const hhHire=hhFixture.hr_controls.hiring.rows[0];
hhHire.date="2026-12-22";
hhHire.level="middle";
hhHire.choice="21:2026-06-24";
hhFixture.hr_controls.hiring.offers=[
  {key:"21:2026-06-24",title:"Тест",vacancy:"21",published:"2026-06-24",closed:"2026-07-24"},
  {key:"22:2026-11-18",title:"Тест",vacancy:"22",published:"2026-11-18",closed:"2026-12-18"},
  {key:"23:2026-12-22",title:"Тест",vacancy:"23",published:"2026-12-22",closed:null}
];
const hhHtml=ctx.hrSourceControls(hhFixture,hireItem);
assert.match(hhHtml,/Задача подбора[^<]*<span[^>]*>[^<]*необязательна/iu);
assert.doesNotMatch(hiring,/Задача подбора[^<]*<span[^>]*>[^<]*необязательна/iu);
const autoHire=JSON.parse(JSON.stringify(hhFixture));
Object.assign(autoHire.hr_controls.hiring.rows[0],{choice:"auto",auto:"22:2026-11-18",
  recruitment:{choice:"auto",selected:null,automatic:null,confirmed:false}});
const autoHtml=ctx.hrSourceControls(autoHire,hireItem);
assert.match(autoHtml,/необязательна/iu);
assert.match(autoHtml,/34 дн\./);
assert.doesNotMatch(autoHtml,/data-hr-confirm/);
const labelHH="От публикации на HH до приёма";
assert.ok(!hhHtml.includes(labelHH));
assert.ok(hhHtml.indexOf("data-hr-task")<hhHtml.indexOf("data-hr-approved"));
assert.ok(hhHtml.indexOf("data-hr-approved")<hhHtml.indexOf("data-hr-time"));
assert.match(hhHtml,/Срок для KPI<b data-hr-days>181 дн\./);
assert.match(hhHtml,/hh.ru · 24\.06\.2026/);
assert.match(hhHtml,/value="middle" selected/);
assert.match(hhHtml,/<option value="">Выбрать<\/option>/);
assert.match(hhHtml,/Просрочка · 136 дн\./);
assert.ok(!hhHtml.includes("14 календарных"));
assert.match(hhHtml,/data-hr-vacancy-edit[^>]*hidden/);
const hhByKey=new Map(hhFixture.hr_controls.hiring.offers.map(item=>[item.key,item]));
const duration = (choice,task=null)=>ctx.hrDuration(hhHire,task,choice,hhByKey);
assert.match(duration("22:2026-11-18"),/34 дн\./);
assert.match(duration("23:2026-12-22",{start:"2026-11-10"}),/0 дн\./);
assert.match(ctx.hrDuration({...hhHire,auto:"22:2026-11-18"},null,"auto",hhByKey),/34 дн\./);
assert.match(duration("external",{start:"2026-11-10",fallback:true}),/42 дн\..*От создания задачи/s);
assert.match(duration("review",{start:"2026-12-21"}),/1 дн\..*От старта задачи/s);
assert.match(ctx.hrDuration(hhHire,{start:"2026-11-17"},"external",hhByKey,false,{max:35}),/В срок/);
assert.match(ctx.hrDuration(hhHire,{start:"2026-11-16"},"external",hhByKey,false,{max:35}),/Просрочка · 1 дн\./);
assert.match(duration("review"),/Нужна привязка/);
console.log("HR 1 level, approval placement, hh.ru priority and task fallback verified");

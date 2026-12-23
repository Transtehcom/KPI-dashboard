// Separate read-only projection, no accidental copying into manager edits.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const page=fs.readFileSync("web/index.html","utf8");
const code=page.slice(page.indexOf("  function mailSetupFields("),page.indexOf("  function bindStaffForm("));
const state={boot:{me:{login:"boss",role:"manager"}}};
const esc=x=>String(x??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");
const main={innerHTML:"",querySelectorAll:()=>[]};
const ctx=vm.createContext({state,esc,PREVIEW:false,crmLink:esc,hrDate:d=>String(d).slice(0,10).split("-").reverse().join("."),
  operationsMoment:x=>String(x).slice(0,10),nf:String,window:{},document:{getElementById:id=>id==="main"?main:null},bindStaffForm(){}});
vm.runInContext(code,ctx);
const d={departments:[],positions:[],absence_kinds:[{key:"leave",title:"Отпросился"}],
  zup_absence_labels:{vacation:"Отпуск",travel:"Командировка",sick:"Больничный"},
  zup_absence_sync:{travel:"display",updated:"2026-12-23T12:05:00+05:00",timesheet:"2026-12-15",matched:1,total:1,periods:2,start:"2026-12-01"},
  employees:[{login:"sample",name:"Тест",absences:[{kind:"leave",from:"2026-12-02",to:"2026-12-02"}],
    zup_absences:{status:"matched",overlap_days:1,periods:[
      {kind:"sick",from:"2026-12-01",to:"2026-12-04"},
      {kind:"travel",from:"2026-12-10",to:"2026-12-11",informational:true}]}}]};
ctx.renderStaff(d,"sample");
const html=main.innerHTML;
for (const part of ["ЗУП","Табель","15.12.2026","Больничный","01.12.2026","04.12.2026","Командировка","Справочно","Вручную","Пересечение"])
  assert.ok(html.includes(part),part);
assert.equal((html.match(/data-abs>/g)||[]).length,1);
assert.doesNotMatch(html,/value="2026-12-01"/);
const person=d.employees[0];
d.zup_absence_sync.travel="excused";
person.zup_absences.periods[1].informational=false;
ctx.renderStaff(d,"sample");
assert.match(main.innerHTML,/Командировки уменьшают норму/);
assert.doesNotMatch(main.innerHTML,/Справочно/);
assert.equal((main.innerHTML.match(/Снижает норму/g)||[]).length,2);
person.zup_absences={status:"unmatched",periods:[]};
ctx.renderStaff(d,"sample");
assert.match(main.innerHTML,/сопоставить|совпадени/iu);
d.zup_absence_sync.error="Ошибка <script>";
ctx.renderStaff(d);
assert.match(main.innerHTML,/&lt;script>/);
assert.doesNotMatch(main.innerHTML,/<script>/);
state.boot.me.role="employee";
ctx.renderStaff(d,"");
assert.doesNotMatch(main.innerHTML,/ЗУП|Больничный|&lt;script>/);
state.boot.me.role="manager";
const active={from:"2000-01-01",to:"2099-12-31",kind:"vacation"};
person.absences=[];
person.zup_absences={status:"matched",periods:[active]};
assert.match(ctx.awayNow(d,person),/Отпуск/);
person.absences=[{...active,kind:"leave"}];
assert.match(ctx.awayNow(d,person),/Отпросился/);
console.log("ZUP staff sync, read-only rendering, priority and privacy verified");

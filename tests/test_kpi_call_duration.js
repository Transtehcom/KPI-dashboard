const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm"), fs = require("node:fs");
const html = fs.readFileSync("web/index.html", "utf8");
const source = html.slice(html.indexOf("  function kpiReviewList("),html.indexOf("  function hrSummary("));

async function openAudit(position,code,kind="calls",state={kpiReviewPages:{}}) {
  const rows = [29,30,31,45,59,60,60,61,null].map((duration_seconds,id)=>({
    duration_seconds,id,client:id===1?"Пример":"Компания",title:"В теме 0:44",checks:[],
    counted:[false,true,false,null,false,true,false,true,false][id],duplicate:id===6
  }));
  const data = {kind,records:rows,summary:{total:rows.length,duplicates:1},rules:[],fact:3,target:10};
  const ctx=vm.createContext({state,nf:String,esc:String,URLSearchParams,api:async()=>data});
  vm.runInContext(source,ctx);
  ctx.auditRecord=row=>"["+row.id+"]";
  const controls={},panel={querySelector:s=>(controls[s]??={value:""}),querySelectorAll:()=>[],contains:()=>true};
  const details={dataset:{kind,code},open:true,querySelector:()=>panel,addEventListener:(ev,cb)=>{details.toggle=cb}};
  ctx.bindAudits({querySelectorAll:()=>[details],contains:()=>true},{position,login:"person",month:"2026-12"});
  await details.toggle();
  return {
    html:panel.innerHTML,
    click(mode) {panel.onclick({target:{closest:()=>({dataset:{auditFilter:mode}})}})},
    search(q) {controls[".audit-search"].value=q;panel.oninput({target:{matches:()=>true}})},
    list:()=>controls["[data-audit-list]"].innerHTML
  };
}

test("duration includes both boundaries, rejected, pending and duplicate calls and combines with search",async()=>{
  for (const [position,code] of [["tender","base_development"],["pm","operational_activity"]]){
    const state={kpiReviewPages:{}};
    const panel=await openAudit(position,code,"calls",state);
    assert.match(panel.html,/data-audit-filter="short"[^>]*>00:30[-–]01:00/);
    panel.click("excluded");
    panel.click("short");
    assert.equal(panel.list(),"[1][2][3][4][5][6]");
    panel.search("пример");
    assert.equal(panel.list(),"[1]");
    const restored=await openAudit(position,code,"calls",state);
    assert.equal(restored.list(),"[1]");
    restored.search("");
    assert.equal(restored.list(),"[1][2][3][4][5][6]");
    restored.click("counted");
    assert.equal(restored.list(),"[1][5][7]");
    restored.click("all");
    assert.equal(restored.list(),"[0][1][2][3][4][5][6][7][8]");
  }
});

test("no call-duration action for other criteria or positions",async()=>{
  for (const args of [["pm","operational_activity","kp"],["tender","base_development","meetings"],
                      ["tender_lead","base_development"],["pm","base_development"]]) {
    assert.doesNotMatch((await openAudit(...args)).html,/data-audit-filter="short"/);
  }
});

const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync("app/sellbird_directory.js","utf8");

async function setup(mode,report=null) {
  const elements=[], requests=[];
  function make(tag) {
    const node={tag,children:[],dataset:{},value:"",classList:{contains:()=>true},
      append(...items){this.children.push(...items);this.firstChild=this.children[0]},
      replaceChildren(...items){this.children=items},setAttribute(k,v){this[k]=v},querySelectorAll:()=>[]};
    elements.push(node);
    return node;
  }
  const section=make("section"), head=make("header");
  section.querySelector=()=>head;
  const document={documentElement:{dataset:{directoryMode:mode}},createElement:make,
    getElementById:key=>key==="discover"?section:null,querySelectorAll:()=>[]};
  const authFetch=async (url,opts)=>{
    if(url.endsWith("/find")){
      requests.push(JSON.parse(opts.body));
      return Response.json(report||{checked:3,added:1,duplicates:1,unavailable:1,engine:requests.at(-1).engine});
    }
    return Response.json({ready:true,items:[],total:0,updated:1,last_search:report});
  };
  vm.runInNewContext(script+'\ndirectoryView("discover")',{document,authFetch,Response,URL});
  await new Promise(resolve=>setImmediate(resolve));
  const form=elements.find(n=>n.tag==="form");
  for(const n of elements.filter(e=>e.tag==="input")){
    if(n.placeholder.includes("оборудования"))n.value="Кондитерские изделия";
    if(n.placeholder.includes("Екатеринбург"))n.value="Пермь";
  }
  return {elements,requests,submit:submitter=>form.onsubmit({submitter,preventDefault(){}})};
}

test("Only a deliberate click runs Codex; both buttons lock during search",async()=>{
  const {elements,requests,submit}=await setup("live");
  const codex=elements.find(n=>n.textContent==="Найти с Codex");
  const plain=elements.find(n=>n.textContent==="Найти новых");
  assert.ok(codex&&plain);
  assert.equal(requests.length,0);
  const pending=submit(codex);
  assert.ok(codex.disabled&&plain.disabled);
  await submit(plain);
  await pending;
  assert.deepEqual(requests,[{engine:"codex",phrase:"Кондитерские изделия",city:"Пермь"}]);
  assert.ok(!codex.disabled&&!plain.disabled);
  await submit(plain);
  assert.equal(requests.at(-1).engine,"web");
});

test("Pilot cannot launch the shared Codex search",async()=>{
  const {elements}=await setup("pilot");
  assert.ok(!elements.some(n=>n.textContent==="Найти с Codex"));
});

test("A zero-added run shows both websites, separate reasons and local filters without another search",async()=>{
  const report={created:1798534800,engine:"codex",phrase:"Силикатные панели",city:"Пермь",
    checked:2,added:0,duplicates:1,unrelated:1,details:[
      {name:"Первый завод",host:"one.example",status:"known"},
      {name:"Второй завод",host:"two.example",status:"city"}]};
  const {elements,requests,submit}=await setup("live",report);
  const reportBox=elements.find(n=>n.className==="sb-report");
  assert.ok(reportBox&&reportBox.open&&!reportBox.hidden);
  const walk=n=>[n,...n.children.flatMap(walk)];
  const text=()=>walk(reportBox).filter(n=>!n.hidden).map(n=>n.textContent).join(" ");
  assert.match(text(),/Первый завод/);
  assert.match(text(),/Второй завод/);
  assert.match(text(),/Не подтверждён город/);
  assert.deepEqual(walk(reportBox).filter(n=>n.tag==="a").map(n=>n.href),
      ["https://one.example","https://two.example"]);
  const filter=walk(reportBox).find(n=>n.tag==="button"&&n.textContent.includes("Уже известны"));
  filter.onclick();
  assert.match(text(),/Первый завод/);
  assert.doesNotMatch(text(),/Второй завод/);
  assert.equal(requests.length,0);
  await submit(elements.find(n=>n.textContent==="Найти с Codex"));
  assert.equal(requests.length,1);
  assert.match(text(),/Второй завод/);
  assert.doesNotMatch(text(),/Черновик/);
});

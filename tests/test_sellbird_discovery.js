const assert = require("node:assert/strict");
const {test} = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const script = fs.readFileSync("app/sellbird_directory.js","utf8");

async function setup(mode) {
  const elements=[], requests=[];
  function make(tag) {
    const node={tag,children:[],dataset:{},value:"",classList:{contains:()=>true},
      append(...items){this.children.push(...items);this.firstChild=this.children[0]},
      replaceChildren(...items){this.children=items},setAttribute(){},querySelectorAll:()=>[]};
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
      return Response.json({checked:3,added:1,duplicates:1,unavailable:1,engine:requests.at(-1).engine});
    }
    return Response.json({ready:true,items:[],total:0,updated:1});
  };
  vm.runInNewContext(script+'\ndirectoryView("discover")',{document,authFetch,Response});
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

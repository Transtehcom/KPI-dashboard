// Isolated tests of the offline retry protocol. No browser, network or real identifiers.
const test=require("node:test");
const assert=require("node:assert/strict");
const vm=require("node:vm");
const fs=require("node:fs");
const code=fs.readFileSync("app/routecheck.js","utf8");
const step=()=>new Promise(resolve=>setImmediate(resolve));

function client({store={},offline=false,tag="a",blocked=false,hidden=false}={}) {
  const events={}, calls=[], sent=[], elements={};
  const item=key=>elements[key] ||= {
    textContent:"",className:"",dataset:{},hidden:false,
    setAttribute(){}, replaceChildren(){}, addEventListener(name,fn){this[name]=fn;}
  };
  const doc={
    hidden,visibilityState:hidden?"hidden":"visible",
    querySelector:()=>({dataset:{visit:tag.repeat(16),token:"x".repeat(32)},removeAttribute(){}}),
    getElementById:item,createElement:()=>({}),addEventListener:(event,fn)=>(events[event] ||= new Set()).add(fn),
    removeEventListener:(event,fn)=>events[event]?.delete(fn)
  };
  const storage=new Proxy(store,{get:(obj,key)=>{
    if (blocked) throw Error("Storage is disabled");
    return key==="setItem"?(k,v)=>obj[k]=v:key==="getItem"?k=>obj[k]:key==="removeItem"?k=>delete obj[k]:obj[key];
  }});
  const state={offline};
  async function fetch(url,options) {
    calls.push({url,options});
    if (url==="/routecheck/report") {
      sent.push(options.body);
      if (state.offline) throw Error("No office connection");
      return {ok:true,status:200,json:async()=>({ok:true})};
    }
    if (state.offline && !url.startsWith("https://transtehcom.ru/")) throw Error("No office connection");
    return {type:url.includes("/ping?")?"cors":"opaque",status:200,text:async()=>"ok"};
  }
  vm.runInNewContext(code,{document:doc,window:doc,localStorage:storage,fetch,
    location:{hostname:"kpi.transtehcom.ru"},performance:{now:()=>1},
    AbortController,URL,setTimeout:(fn,delay)=>{if(delay===60)setImmediate(fn);return 1},clearTimeout(){}});
  return {state,store,sent,calls,item,doc,signal(name){for(const fn of events[name]||[])fn()}};
}

test("no action on hidden preview, no credentials in probes, exact independent targets",async()=>{
  const t=client({hidden:true});await step();
  assert.equal(t.calls.length,0);
  t.doc.hidden=false;t.doc.visibilityState="visible";t.signal("visibilitychange");await step();
  assert.equal(t.sent.length,1);
  assert.ok(t.calls.every(c=>c.options.credentials==="omit"));
  assert.deepEqual(t.calls.slice(0,4).map(c=>new URL(c.url).host),[
    "transtehcom.ru","crm.transtehcom.ru","kpi.transtehcom.ru","kpi.transtehcom.ru:8443"]);
  assert.equal(t.item("title").textContent,"Отчёт передан");
  assert.equal(Object.keys(t.store).length,0);
  await t.item("again").click();
  assert.deepEqual(t.sent.map(s=>JSON.parse(s).seq),[1,2]);
});

test("reconnect uploads original failure, even with local storage disabled",async()=>{
  for (const blocked of [true,false]){
    const t=client({offline:true,blocked});await step();await step();
    assert.equal(t.item("title").textContent,"Верните Wi‑Fi");
    assert.equal(JSON.parse(t.sent[0]).results.crm.status,"error");
    assert.equal(JSON.parse(t.sent[0]).results.website.status,"response");
    assert.equal(Object.keys(t.store).length,blocked?0:1);
    t.state.offline=false;t.signal("online");await step();
    assert.equal(t.item("title").textContent,"Отчёт передан");
    assert.equal(t.sent.length,2);
    assert.equal(t.sent[1],t.sent[0]);
    assert.equal(Object.keys(t.store).length,0);
    assert.equal(t.calls.filter(c=>c.url!=="/routecheck/report").length,4);
  }
});

test("reopening the page after a failed transfer recovers the first result separately",async()=>{
  const t=client({offline:true});await step();await step();
  const next=client({store:t.store,tag:"b"});await step();await step();
  assert.ok(next.sent.includes(t.sent[0]));
  assert.equal(next.sent.length,2);
  assert.equal(Object.keys(t.store).length,0);
});
